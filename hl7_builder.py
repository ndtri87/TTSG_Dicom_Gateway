"""Dựng bản tin HL7 2.3.1 ORM^O01 gửi PACS — hàm thuần, không I/O.

Đầu vào là dict từ ``HisClient.get_order_for_hl7()``. Cấu trúc bản tin tái tạo đúng
file HIS FPT eHospital đang gửi (sp_RIS_MESSAGES_SEND 'GetData_ForORM' + DataCollector):

    MSH|^~\\&|HISBVTT|HISBVTT|PACSBVTT|PACSBVTT|<ThoiGianYeuCau>|CLIENT|ORM^O01|<MsgId>|P|2.3.1||||||||
    EVN|O01|<now>||||
    PID|||<SoVaoVien>^^^HISBVTT||<TEN KHONG DAU>||<yyyymmdd>|<M/F>|||<dia chi khong dau, 63>|...
    PV1||<O/I>|<Noi yeu cau khong dau>|||||<MaNV^Ten BS>|...
    ORC|<NW|XO>||||IP||^^^<now>^^^^|||||^^^||||||||||||
    OBR||<id>|<id>|^^^<InputCode>^<Ten DV>||<ThoiGianYeuCau>|||||||<chan doan>|||^^^||<id>|<id>|PACSBVTT||SCHEDULED|<MsgId>|<Modality>|...
    ZDS|<id>|||||||||

Khác HIS có chủ đích: mọi trường văn bản được lọc CR/LF và ký tự phân cách HL7
(HIS để lọt xuống dòng trong chẩn đoán OBR-13 -> PACS báo ArrayIndexOutOfBoundsException).
"""
import re
import unicodedata
from datetime import date, datetime

SEGMENT_SEPARATOR = '\r'
# File HIS kết thúc bằng "\r" của segment cuối + "\r\n" (giữ nguyên để PACS xử lý như cũ)
FILE_TRAILER = '\r\r\n'
ORDER_CONTROLS = ('NW', 'XO')

# '&' giữ nguyên như HIS (PACS vẫn nhận, vd "Tiep thi & CSKH"); chỉ bỏ ký tự làm vỡ segment/trường
_BAD_CHARS = re.compile(r'[\x00-\x1f\x7f|^~\\]+')
_SPACES = re.compile(r' {2,}')


def unaccent(text) -> str:
    """Bỏ dấu tiếng Việt (tương đương dbo.ChangeVietnameseWord của HIS).

    Xử lý cả Unicode dựng sẵn lẫn Unicode tổ hợp (dấu rời U+0300..U+0323 — gõ Unikey
    "Unicode tổ hợp"); hàm của HIS bỏ sót dạng tổ hợp nên cột TenKhongDau vẫn còn dấu.
    """
    s = str(text or '').replace('Đ', 'D').replace('đ', 'd')
    s = ''.join(ch for ch in unicodedata.normalize('NFD', s) if unicodedata.category(ch) != 'Mn')
    return unicodedata.normalize('NFC', s)


def to_ascii(text) -> str:
    """Bỏ dấu rồi loại mọi ký tự ngoài ASCII còn sót: máy chụp đọc PID-5 theo Latin-1,
    một byte UTF-8 lọt vào là tên bệnh nhân sai (vd 'THAÌ\\x89O') và máy từ chối ca chụp."""
    return unaccent(text).encode('ascii', 'ignore').decode('ascii')


def clean_field(text) -> str:
    """Giá trị an toàn cho một trường HL7: bỏ xuống dòng, tab, ký tự điều khiển và |^~\\."""
    s = _BAD_CHARS.sub(' ', str(text or ''))
    return _SPACES.sub(' ', s).strip()


def format_ts(value) -> str:
    if isinstance(value, datetime):
        return value.strftime('%Y%m%d%H%M%S')
    if isinstance(value, date):
        return value.strftime('%Y%m%d') + '000000'
    return ''


def format_birth_date(birth_date, birth_year) -> str:
    """Giống HIS: NgaySinh -> (NamSinh = 0 -> 20200101) -> NamSinh0101 -> rỗng."""
    if isinstance(birth_date, (datetime, date)):
        return birth_date.strftime('%Y%m%d')
    try:
        year = int(birth_year) if birth_year not in (None, '') else None
    except (TypeError, ValueError):
        year = None
    if year == 0:
        return '20200101'
    if year and 1800 <= year <= 2200:
        return f'{year:04d}0101'
    return ''


def hl7_file_name(clsyeucau_id, now: datetime, order_control: str) -> str:
    return f'{int(clsyeucau_id)}_{now.strftime("%Y%m%d%H%M%S")}_{order_control}.hl7'


def _ascii(primary, fallback) -> str:
    """Ưu tiên cột 'TenKhongDau' của HIS, nếu trống thì tự bỏ dấu từ tên gốc.

    Cột 'TenKhongDau' không đáng tin (có thể còn dấu tổ hợp) nên vẫn ép ASCII lần nữa."""
    return clean_field(to_ascii(primary)) or clean_field(to_ascii(fallback))


def build_orm_segments(order: dict, message_id, now: datetime = None, order_control: str = 'NW',
                       sending_facility: str = 'HISBVTT', receiving_facility: str = 'PACSBVTT') -> list:
    if order_control not in ORDER_CONTROLS:
        raise ValueError(f'order_control phải là một trong {ORDER_CONTROLS}')
    now = now or datetime.now()
    sf = clean_field(sending_facility) or 'HISBVTT'
    rf = clean_field(receiving_facility) or 'PACSBVTT'
    idv = str(int(order['clsyeucau_id']))
    msg = str(int(message_id))
    t_req = format_ts(order.get('requested_at'))
    t_now = format_ts(now)

    name = _ascii(order.get('patient_name_ascii'), order.get('patient_name')).upper()
    address = clean_field(to_ascii(order.get('address')))[:63]
    location = _ascii(order.get('requesting_location_ascii'), order.get('requesting_location'))
    doc_code = clean_field(to_ascii(order.get('doctor_code')))
    doc_name = clean_field(to_ascii(order.get('doctor_name_ascii')))
    doctor = f'{doc_code}^{doc_name}' if doc_code and doc_name else ''
    service = _ascii(order.get('service_name_ascii'), order.get('service_name'))
    usi = ('^^^' + clean_field(order.get('service_code')) + '^' + service)[:63]
    patient_class = 'I' if order.get('patient_class') == 'I' else 'O'
    sex = 'M' if order.get('sex') == 'M' else 'F'
    modality = clean_field(order.get('modality')).upper()

    obr = (['OBR', '', idv, idv, usi, '', t_req] + [''] * 6 + [clean_field(order.get('diagnosis'))]
           + ['', '', '^^^', '', idv, idv, rf, '', 'SCHEDULED', msg, modality] + [''] * 21)
    return [
        f'MSH|^~\\&|{sf}|{sf}|{rf}|{rf}|{t_req}|CLIENT|ORM^O01|{msg}|P|2.3.1||||||||',
        f'EVN|O01|{t_now}||||',
        f"PID|||{clean_field(order.get('patient_id'))}^^^{sf}||{name}||"
        f"{format_birth_date(order.get('birth_date'), order.get('birth_year'))}|{sex}|||{address}" + '|' * 19,
        f'PV1||{patient_class}|{location}|||||{doctor}' + '|' * 44,
        f'ORC|{order_control}||||IP||^^^{t_now}^^^^|||||^^^||||||||||||',
        '|'.join(obr),
        f'ZDS|{idv}|||||||||',
    ]


def build_orm(order: dict, message_id, now: datetime = None, order_control: str = 'NW',
              sending_facility: str = 'HISBVTT', receiving_facility: str = 'PACSBVTT') -> bytes:
    """Bản tin hoàn chỉnh (bytes UTF-8, không BOM) đúng định dạng file HIS gửi PACS."""
    segs = build_orm_segments(order, message_id, now, order_control, sending_facility, receiving_facility)
    return (SEGMENT_SEPARATOR.join(segs) + FILE_TRAILER).encode('utf-8')


def parse_segments(raw) -> list:
    """Tách bản tin thành danh sách segment (chấp nhận \\r, \\n, \\r\\n)."""
    text = raw.decode('utf-8', errors='replace') if isinstance(raw, (bytes, bytearray)) else str(raw)
    return [s for s in re.split(r'\r\n|\r|\n', text) if s.strip()]
