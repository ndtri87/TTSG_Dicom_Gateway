"""Đọc chỉ định cận lâm sàng từ HIS FPT eHospital (SQL Server) — CHỈ ĐỌC.

Tương đương logic màn hình HIS "Danh sách bệnh nhân chuyển PACS"
(sp_RIS_ModuleChuyenPACS / sp_RIS_MESSAGES_SEND 'GetData_ForORM') nhưng viết lại
bằng câu SELECT có tham số, vì tài khoản read-only không có quyền EXECUTE
(kể cả các hàm vô hướng như dbo.ChangeVietnameseWord, dbo.DATEFROMPARTS —
phần bỏ dấu / chuẩn hoá ngày sinh do hl7_builder làm bằng Python).

Gateway KHÔNG ghi bất cứ thứ gì về HIS: trạng thái HIS (GoiPACS, TrangThai)
chỉ được đọc ra để hiển thị tham khảo.
"""
import threading
import time
from datetime import date, datetime

# Nhóm dịch vụ -> Modality (OBR-24 gửi PACS, đồng thời dùng để phân quyền KTV theo modality).
# Mặc định giống hệt CASE trong sp_RIS_MESSAGES_SEND 'GetData_ForORM' (nhóm không có trong
# bảng -> OBR-24 rỗng như HIS). Quản trị viên tự cấu hình trên Web (his.modality_map).
DEFAULT_MODALITY_MAP = {
    '0203': 'CT',
    '0206': 'MR',
    '0201': 'US',
    '0204': 'CR',
    '0302': 'ECG',
    '0170': 'RESP',
    '0305': 'RESP',
    '0307': 'XC',    # Nội soi Tai Mũi Họng
    '0308': 'EMG',
    '0303': 'EEG',
}

# Gợi ý cho các nhóm HIS để trống (dựa trên dịch vụ thực tế 08-11/2026) — chỉ hiển thị trên
# màn hình cấu hình, KHÔNG tự áp dụng.
SUGGESTED_MODALITY_MAP = {
    '2101': 'ES',    # Nội soi tiêu hoá (dạ dày, đại tràng, trực tràng)
    '0603': 'ES',    # Nội soi can thiệp (cắt polyp, nội soi niệu, tán sỏi)
    '0301': 'ECG',   # Điện tâm đồ
    '0185': 'ECG',   # Điện tim
    '0309': 'RESP',  # Thăm dò CN: chủ yếu đo chức năng hô hấp
}

# Danh sách gợi ý khi nhập modality trên Web
COMMON_MODALITIES = ['CR', 'DX', 'CT', 'MR', 'US', 'ES', 'XC', 'ECG', 'EEG', 'EMG', 'RESP', 'PFT', 'BD', 'DOC', 'OT']

# Cấu hình HIS dùng để chọn nhóm dịch vụ gửi PACS (Sys_AppSettings.Code)
APP_SETTING_SERVICE_GROUPS = 'NhomDichVuCDHA_PACS'

_CACHE_TTL_SEC = 600
_cache = {}
_cache_lock = threading.Lock()


class HisError(Exception):
    pass


class HisInputError(HisError):
    """Tham số lọc không hợp lệ (lỗi phía người dùng, không phải lỗi kết nối HIS)."""


def _cached(key, loader, ttl=_CACHE_TTL_SEC):
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    value = loader()
    with _cache_lock:
        _cache[key] = (now, value)
    return value


def clear_cache():
    with _cache_lock:
        _cache.clear()


def _to_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return datetime.strptime(str(value).strip()[:10], '%Y-%m-%d').date()
    except ValueError as exc:
        raise HisInputError(f"Ngày không hợp lệ: {value!r} (định dạng YYYY-MM-DD)") from exc


def _strip(value):
    return value.strip() if isinstance(value, str) else value


class HisClient:
    def __init__(self, his_cfg: dict, password: str, logger=None, connect=None):
        self.cfg = his_cfg or {}
        self.server = self.cfg.get('server', '')
        self.port = int(self.cfg.get('port', 1433))
        self.database = self.cfg.get('database', '')
        self.user = self.cfg.get('user', '')
        self.password = password or ''
        self.login_timeout = int(self.cfg.get('login_timeout_sec', 10))
        self.query_timeout = int(self.cfg.get('query_timeout_sec', 60))
        self.max_range_days = int(self.cfg.get('max_range_days', 31))
        self.max_rows = int(self.cfg.get('max_rows', 3000))
        self.logger = logger
        self._connect_fn = connect  # cho phép test thay bằng kết nối giả

        self.modality_map = dict(DEFAULT_MODALITY_MAP)
        self.modality_map.update({str(k): str(v or '') for k, v in (self.cfg.get('modality_map') or {}).items()})

    # ------------------------------------------------------------------ kết nối
    def _connect(self):
        if self._connect_fn:
            return self._connect_fn()
        import pymssql  # import muộn: máy không bật tích hợp HIS không cần thư viện này
        return pymssql.connect(
            server=self.server, port=self.port, user=self.user, password=self.password,
            database=self.database, login_timeout=self.login_timeout, timeout=self.query_timeout,
            charset='UTF-8', appname='TTSG_DicomGateway',
        )

    def _query(self, sql, params=()):
        try:
            conn = self._connect()
        except Exception as exc:
            raise HisError(f"Không kết nối được HIS SQL {self.server}:{self.port}/{self.database}: {exc}") from exc
        try:
            cur = conn.cursor(as_dict=True)
            # Tương đương WITH (NOLOCK) của HIS: không giữ khoá đọc trên bảng nghiệp vụ đang chạy
            cur.execute('SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED')
            cur.execute(sql, tuple(params) if params else None)
            return [{k: _strip(v) for k, v in row.items()} for row in cur.fetchall()]
        except HisError:
            raise
        except Exception as exc:
            raise HisError(f"Lỗi truy vấn HIS: {exc}") from exc
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _cache_key(self, name):
        return (self.server, self.port, self.database, name)

    def test_connection(self):
        """Trả về (ok, message). Cảnh báo nếu tài khoản có quyền ghi (nên dùng read-only)."""
        try:
            rows = self._query(
                "SELECT DB_NAME() AS db, SUSER_NAME() AS login, "
                "IS_ROLEMEMBER('db_datawriter') AS can_write, IS_ROLEMEMBER('db_owner') AS is_owner"
            )
        except HisError as exc:
            return False, str(exc)
        r = rows[0] if rows else {}
        msg = f"Kết nối HIS THÀNH CÔNG: CSDL {r.get('db')} — tài khoản {r.get('login')}"
        if r.get('can_write') or r.get('is_owner'):
            msg += ' — CẢNH BÁO: tài khoản đang có quyền GHI, nên dùng tài khoản chỉ đọc'
        else:
            msg += ' (chỉ đọc)'
        return True, msg

    # ---------------------------------------------------------------- danh mục
    def get_service_group_codes(self):
        """Danh sách mã nhóm dịch vụ gửi PACS: his.service_groups, hoặc đọc từ cấu hình HIS."""
        configured = [str(c).strip() for c in (self.cfg.get('service_groups') or []) if str(c).strip()]
        if configured:
            return sorted(set(configured))

        def load():
            rows = self._query(
                "SELECT TOP 1 Value FROM Sys_AppSettings WHERE Code = %s ORDER BY CASE WHEN Language_Id = 'VI' THEN 0 ELSE 1 END",
                (APP_SETTING_SERVICE_GROUPS,),
            )
            raw = (rows[0].get('Value') if rows else '') or ''
            return sorted({p.strip() for p in raw.split(';') if p.strip()})

        codes = _cached(self._cache_key('service_groups'), load)
        if not codes:
            raise HisError(f"HIS chưa cấu hình {APP_SETTING_SERVICE_GROUPS} và config.yaml chưa khai báo his.service_groups")
        return codes

    def get_catalogs(self):
        """Danh mục cho bộ lọc: nhóm dịch vụ (kèm modality) và khoa/phòng thực hiện."""
        codes = self.get_service_group_codes()
        ph = ','.join(['%s'] * len(codes))

        def load_groups():
            return self._query(
                f"SELECT NhomDichVu_Id, MaNhomDichVu, TenNhomDichVu FROM DM_NhomDichVu "
                f"WHERE MaNhomDichVu IN ({ph}) ORDER BY MaNhomDichVu", codes,
            )

        def load_departments():
            # Chỉ các phòng thực sự có chỉ định thuộc nhóm gửi PACS trong 90 ngày gần nhất
            return self._query(
                f"""
                SELECT pb.PhongBan_Id, pb.MaPhongBan, pb.TenPhongBan, COUNT(*) AS SoChiDinh
                FROM CLSYeuCau yc
                JOIN CLSYeuCauChiTiet ct ON ct.CLSYeuCau_Id = yc.CLSYeuCau_Id
                JOIN DM_DichVu dv ON dv.DichVu_Id = ct.DichVu_Id
                JOIN DM_NhomDichVu ndv ON ndv.NhomDichVu_Id = dv.NhomDichVu_Id
                JOIN DM_PhongBan pb ON pb.PhongBan_Id = yc.NoiThucHien_Id
                WHERE yc.NgayYeuCau >= DATEADD(day, -90, CAST(GETDATE() AS date))
                  AND ndv.MaNhomDichVu IN ({ph})
                GROUP BY pb.PhongBan_Id, pb.MaPhongBan, pb.TenPhongBan
                ORDER BY pb.TenPhongBan
                """, codes,
            )

        groups = _cached(self._cache_key(('groups', tuple(codes))), load_groups)
        departments = _cached(self._cache_key(('departments', tuple(codes))), load_departments, ttl=3600)
        return {
            'service_groups': [
                {
                    'id': g['NhomDichVu_Id'],
                    'code': g['MaNhomDichVu'],
                    'name': g['TenNhomDichVu'],
                    'modality': self.modality_map.get(g['MaNhomDichVu'], ''),
                }
                for g in groups
            ],
            'departments': [
                {'id': d['PhongBan_Id'], 'code': d['MaPhongBan'], 'name': d['TenPhongBan'], 'count': d['SoChiDinh']}
                for d in departments
            ],
        }

    # --------------------------------------------------------------- danh sách
    def list_orders(self, date_from, date_to, department_id=None, group_codes=None, keyword=None):
        """Danh sách chỉ định (mỗi phiếu CLSYeuCau = 1 dòng; dữ liệu thực tế 1 phiếu chỉ có 1 dịch vụ)."""
        d_from, d_to = _to_date(date_from), _to_date(date_to)
        if d_to < d_from:
            raise HisInputError('"Đến ngày" phải lớn hơn hoặc bằng "Từ ngày"')
        if (d_to - d_from).days + 1 > self.max_range_days:
            raise HisInputError(f"Khoảng ngày tối đa {self.max_range_days} ngày")

        allowed = self.get_service_group_codes()
        codes = [c for c in (group_codes or allowed) if c in allowed]
        if not codes:
            return []

        params = [d_from.isoformat(), d_to.isoformat(), *codes]
        where = [
            'yc.NgayYeuCau BETWEEN %s AND %s',
            'ct.DuocPhepThucHien = 1',
            'ISNULL(ct.Huy, 0) = 0',
            'ISNULL(yc.HuyYeuCau, 0) = 0',
            f"ndv.MaNhomDichVu IN ({','.join(['%s'] * len(codes))})",
        ]
        if department_id not in (None, ''):
            where.append('yc.NoiThucHien_Id = %s')
            params.append(int(department_id))
        kw = (keyword or '').strip()
        if kw:
            where.append(
                "(bn.SoVaoVien = %s OR yc.SoPhieuYeuCau = %s OR CAST(yc.CLSYeuCau_Id AS varchar(20)) = %s "
                "OR bn.TenBenhNhan LIKE %s OR bn.TenKhongDau LIKE %s)"
            )
            like = f"%{kw.replace('[', '[[]').replace('%', '[%]').replace('_', '[_]')}%"
            params.extend([kw, kw, kw, like, like])

        sql = f"""
            SELECT TOP ({self.max_rows})
                yc.CLSYeuCau_Id, ct.YeuCauChiTiet_Id, yc.SoPhieuYeuCau, yc.NgayYeuCau, yc.ThoiGianYeuCau,
                yc.TrangThai AS TrangThaiYeuCau, ct.GoiPACS, yc.BenhAn_Id,
                bn.BenhNhan_Id, bn.SoVaoVien, bn.TenBenhNhan, bn.NgaySinh, bn.NamSinh, bn.GioiTinh, bn.DiaChi,
                dv.DichVu_Id, dv.InputCode, dv.TenDichVu, ndv.MaNhomDichVu, ndv.TenNhomDichVu,
                yc.NoiYeuCau_Id, nyc.TenPhongBan AS NoiYeuCau,
                yc.NoiThucHien_Id, nth.TenPhongBan AS NoiThucHien,
                nv.TenNhanVien AS BacSiChiDinh
            FROM CLSYeuCau yc
            JOIN CLSYeuCauChiTiet ct ON ct.CLSYeuCau_Id = yc.CLSYeuCau_Id
            JOIN DM_DichVu dv ON dv.DichVu_Id = ct.DichVu_Id
            JOIN DM_NhomDichVu ndv ON ndv.NhomDichVu_Id = dv.NhomDichVu_Id
            JOIN DM_BenhNhan bn ON bn.BenhNhan_Id = yc.BenhNhan_Id
            LEFT JOIN DM_PhongBan nyc ON nyc.PhongBan_Id = yc.NoiYeuCau_Id
            LEFT JOIN DM_PhongBan nth ON nth.PhongBan_Id = yc.NoiThucHien_Id
            LEFT JOIN vw_NhanVien nv ON nv.NhanVien_Id = yc.BacSiChiDinh_Id
            WHERE {' AND '.join(where)}
            ORDER BY yc.ThoiGianYeuCau DESC, yc.CLSYeuCau_Id DESC
        """
        return [self._order_row(r) for r in self._query(sql, params)]

    def _order_row(self, r):
        goi = (r.get('GoiPACS') or '').upper()
        has_result = (r.get('TrangThaiYeuCau') == 'CoKetQua') or goi in ('C', 'B')
        return {
            'clsyeucau_id': r['CLSYeuCau_Id'],
            'yeucauchitiet_id': r['YeuCauChiTiet_Id'],
            'accession_number': str(r['CLSYeuCau_Id']),
            'so_phieu': r.get('SoPhieuYeuCau') or '',
            'request_date': r['NgayYeuCau'].date().isoformat() if r.get('NgayYeuCau') else '',
            'requested_at': r['ThoiGianYeuCau'].isoformat(sep=' ', timespec='seconds') if r.get('ThoiGianYeuCau') else '',
            'patient_id': str(r.get('SoVaoVien') or ''),
            'patient_name': r.get('TenBenhNhan') or '',
            'birth_date': r['NgaySinh'].date().isoformat() if r.get('NgaySinh') else '',
            'birth_year': r.get('NamSinh') or None,
            'sex': 'M' if r.get('GioiTinh') == 'T' else 'F',
            'address': r.get('DiaChi') or '',
            'service_code': str(r.get('InputCode') or ''),
            'service_name': r.get('TenDichVu') or '',
            'group_code': r.get('MaNhomDichVu') or '',
            'group_name': r.get('TenNhomDichVu') or '',
            'modality': self.modality_map.get(r.get('MaNhomDichVu') or '', ''),
            'inpatient': r.get('BenhAn_Id') is not None,
            'requesting_department': r.get('NoiYeuCau') or '',
            'performing_department_id': r.get('NoiThucHien_Id'),
            'performing_department': r.get('NoiThucHien') or '',
            'doctor': r.get('BacSiChiDinh') or '',
            # Trạng thái phía HIS — chỉ để tham khảo, Gateway không ghi ngược
            'his_goi_pacs': goi,
            'his_sent': goi in ('A', 'U', 'C', 'B'),
            'his_has_result': has_result,
        }

    # ------------------------------------------------------------ dữ liệu ORM
    def get_order_for_hl7(self, clsyeucau_id):
        """Dữ liệu dựng HL7 ORM^O01 (tương đương sp_RIS_MESSAGES_SEND 'GetData_ForORM')."""
        rows = self._query(
            """
            SELECT TOP 1
                yc.CLSYeuCau_Id, ct.YeuCauChiTiet_Id, yc.SoPhieuYeuCau, yc.ThoiGianYeuCau, yc.TiepNhan_Id, yc.BenhAn_Id,
                ct.GoiPACS, ISNULL(ct.Huy, 0) AS HuyChiTiet, ISNULL(yc.HuyYeuCau, 0) AS HuyYeuCau,
                bn.SoVaoVien, bn.TenKhongDau AS TenBenhNhanKhongDau, bn.TenBenhNhan,
                bn.NgaySinh, bn.NamSinh, bn.GioiTinh, bn.DiaChi,
                dv.InputCode, dv.TenKhongDau AS TenDichVuKhongDau, dv.TenDichVu, ndv.MaNhomDichVu,
                pb1.TenKhongDau AS NoiYeuCauKhongDau, pb1.TenPhongBan AS NoiYeuCau,
                nv.MaNhanVien, nv.TenKhongDau AS BacSiKhongDau,
                ba.ChanDoanVaoKhoa,
                (SELECT TOP 1 kb.ChanDoanSoBo FROM KhamBenh kb
                  WHERE kb.TiepNhan_Id = yc.TiepNhan_Id AND kb.BenhNhan_Id = yc.BenhNhan_Id
                  ORDER BY kb.KhamBenh_Id DESC) AS ChanDoanSoBo,
                CASE WHEN EXISTS (SELECT 1 FROM BenhAn b WHERE b.TiepNhan_Id = yc.TiepNhan_Id) THEN 1 ELSE 0 END AS CoBenhAn
            FROM CLSYeuCau yc
            JOIN CLSYeuCauChiTiet ct ON ct.CLSYeuCau_Id = yc.CLSYeuCau_Id
            JOIN DM_BenhNhan bn ON bn.BenhNhan_Id = yc.BenhNhan_Id
            LEFT JOIN DM_DichVu dv ON dv.DichVu_Id = ct.DichVu_Id
            LEFT JOIN DM_NhomDichVu ndv ON ndv.NhomDichVu_Id = dv.NhomDichVu_Id
            LEFT JOIN DM_PhongBan pb1 ON pb1.PhongBan_Id = yc.NoiYeuCau_Id
            LEFT JOIN vw_NhanVien nv ON nv.NhanVien_Id = yc.BacSiChiDinh_Id
            LEFT JOIN BenhAn ba ON ba.BenhAn_Id = yc.BenhAn_Id
            WHERE yc.CLSYeuCau_Id = %s
            ORDER BY ct.YeuCauChiTiet_Id
            """,
            (int(clsyeucau_id),),
        )
        if not rows:
            raise HisError(f"Không tìm thấy chỉ định {clsyeucau_id} trong HIS")
        r = rows[0]
        if r['HuyChiTiet'] or r['HuyYeuCau']:
            raise HisError(f"Chỉ định {clsyeucau_id} đã bị huỷ trên HIS")
        group = r.get('MaNhomDichVu') or ''
        return {
            'clsyeucau_id': r['CLSYeuCau_Id'],
            'yeucauchitiet_id': r['YeuCauChiTiet_Id'],
            'requested_at': r.get('ThoiGianYeuCau'),
            'patient_id': str(r.get('SoVaoVien') or ''),
            'patient_name_ascii': r.get('TenBenhNhanKhongDau') or '',
            'patient_name': r.get('TenBenhNhan') or '',
            'birth_date': r.get('NgaySinh'),
            'birth_year': r.get('NamSinh'),
            'sex': 'M' if r.get('GioiTinh') == 'T' else 'F',
            'address': r.get('DiaChi') or '',
            # HIS: có bệnh án gắn với lần tiếp nhận -> nội trú (I), ngược lại ngoại trú (O)
            'patient_class': 'I' if r.get('CoBenhAn') else 'O',
            'requesting_location_ascii': r.get('NoiYeuCauKhongDau') or '',
            'requesting_location': r.get('NoiYeuCau') or '',
            'doctor_code': r.get('MaNhanVien') or '',
            'doctor_name_ascii': r.get('BacSiKhongDau') or '',
            'service_code': str(r.get('InputCode') or ''),
            'service_name_ascii': r.get('TenDichVuKhongDau') or '',
            'service_name': r.get('TenDichVu') or '',
            'group_code': group,
            'his_goi_pacs': (r.get('GoiPACS') or '').upper(),
            'modality': self.modality_map.get(group, ''),
            # Chẩn đoán: ngoại trú -> chẩn đoán sơ bộ lần khám gần nhất; nội trú -> chẩn đoán vào khoa
            'diagnosis': (r.get('ChanDoanSoBo') if r.get('BenhAn_Id') is None else r.get('ChanDoanVaoKhoa')) or '',
        }
