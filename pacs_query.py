"""Truy vấn / lấy ảnh từ PACS (Query / Retrieve) và đổi ảnh DICOM sang JPEG cho ứng dụng tích hợp (Bàn CLS ERP).

- C-FIND Study Root: tìm ca theo mã người bệnh (PatientID) / số phiếu (AccessionNumber) / khoảng ngày / modality,
  rồi liệt kê series + ảnh của một ca.
- C-GET Study Root: lấy MỘT ảnh về ngay trong association (không cần PACS khai báo đích C-MOVE / mở cổng vào Gateway).
- ``dataset_to_jpeg``: JPEG nén sẵn (Baseline / Extended) lấy thẳng khung ảnh; ảnh chưa nén 8 bit (RGB / MONOCHROME / YBR_FULL)
  dựng bằng Pillow - không cần numpy. Định dạng khác báo lỗi rõ.

Cấu hình (config.yaml):
    pacs_qr:
      enabled: true           # công tắc - mặc định BẬT (từ v2.2.5); thiếu mục pacs_qr cũng coi là bật
      called_ae_title: ''     # trống = pacs.called_ae_title
      ip: ''                  # trống = pacs.ip
      port: 0                 # 0 = pacs.port
      timeout_sec: 20
      max_studies: 50
"""
import io
from datetime import date

from PIL import Image
from pydicom.dataset import Dataset
from pydicom.encaps import generate_pixel_data_frame
from pydicom.uid import (
    ExplicitVRLittleEndian,
    ImplicitVRLittleEndian,
    JPEGBaseline8Bit,
    JPEGExtended12Bit,
)
from pynetdicom import AE, build_role, evt
from pynetdicom.sop_class import (
    SecondaryCaptureImageStorage,
    StudyRootQueryRetrieveInformationModelFind,
    StudyRootQueryRetrieveInformationModelGet,
    UltrasoundImageStorage,
    UltrasoundMultiFrameImageStorage,
    VideoEndoscopicImageStorage,
    VLEndoscopicImageStorage,
    VLPhotographicImageStorage,
)

# Lớp ảnh nhận về khi C-GET (nội soi / siêu âm / ảnh chụp màn hình); X-quang / CT / MR không lấy ở đây.
GET_STORAGE_CLASSES = [
    VLEndoscopicImageStorage, VideoEndoscopicImageStorage, VLPhotographicImageStorage, SecondaryCaptureImageStorage,
    UltrasoundImageStorage, UltrasoundMultiFrameImageStorage,
]
GET_SYNTAXES = [ExplicitVRLittleEndian, ImplicitVRLittleEndian, JPEGBaseline8Bit, JPEGExtended12Bit]
JPEG_SYNTAXES = {str(JPEGBaseline8Bit), str(JPEGExtended12Bit)}
MAX_IMAGES_PER_STUDY = 500


class PacsQueryError(Exception):
    def __init__(self, message, code='PACS_ERROR'):
        super().__init__(message)
        self.code = code


def _s(v):
    return str(v).strip() if v is not None else ''


def _dicom_date(v):
    """'YYYY-MM-DD' / date -> 'YYYYMMDD'; sai dạng -> PacsQueryError."""
    if not v:
        return ''
    if isinstance(v, date):
        return v.strftime('%Y%m%d')
    s = str(v).strip()[:10]
    try:
        return date.fromisoformat(s).strftime('%Y%m%d')
    except ValueError as exc:
        raise PacsQueryError(f'Ngày không đúng dạng YYYY-MM-DD: {s}', 'BAD_REQUEST') from exc


class PacsQuery:
    def __init__(self, app_config, logger=None):
        pacs = app_config.get('pacs') or {}
        qr = app_config.get('pacs_qr') or {}
        # Mặc định BẬT (v2.2.5): PACS đã cho AE của Gateway C-FIND + C-GET. Máy cài trước v2.2.4 không có mục
        # pacs_qr trong config.yaml (bản vá không ghi đè config.yaml) -> vẫn bật. Tắt: pacs_qr.enabled: false.
        self.enabled = bool(qr.get('enabled', True))
        self.ip = qr.get('ip') or pacs.get('ip')
        self.port = int(qr.get('port') or pacs.get('port') or 0)
        self.called_ae_title = qr.get('called_ae_title') or pacs.get('called_ae_title')
        self.calling_ae_title = pacs.get('calling_ae_title') or 'DICOM_GATEWAY'
        self.timeout = int(qr.get('timeout_sec') or 20)
        self.max_studies = int(qr.get('max_studies') or 50)
        self.logger = logger

    # ------------------------------------------------------------------ kết nối
    def _ae(self):
        ae = AE(ae_title=self.calling_ae_title)
        ae.acse_timeout = ae.dimse_timeout = ae.network_timeout = self.timeout
        return ae

    def _associate(self, ae, **kw):
        if not self.enabled:
            raise PacsQueryError('Truy vấn PACS đang tắt (pacs_qr.enabled trong config.yaml)', 'PACS_QR_DISABLED')
        if not self.ip or not self.port:
            raise PacsQueryError('Chưa cấu hình địa chỉ PACS', 'PACS_QR_DISABLED')
        try:
            assoc = ae.associate(self.ip, self.port, ae_title=self.called_ae_title, **kw)
        except Exception as exc:  # noqa: BLE001
            raise PacsQueryError(f'Không kết nối được PACS ({self.ip}:{self.port}): {exc}') from exc
        if not assoc.is_established:
            raise PacsQueryError(f'PACS từ chối kết nối (AE {self.called_ae_title} - kiểm tra PACS đã khai AE '
                                 f'{self.calling_ae_title} được truy vấn / lấy ảnh)')
        return assoc

    def _find(self, ds):
        ae = self._ae()
        ae.add_requested_context(StudyRootQueryRetrieveInformationModelFind)
        assoc = self._associate(ae)
        out = []
        try:
            for status, ident in assoc.send_c_find(ds, StudyRootQueryRetrieveInformationModelFind):
                if status is None:
                    raise PacsQueryError('PACS không trả lời truy vấn (hết giờ chờ)')
                if status.Status in (0xFF00, 0xFF01) and ident is not None:
                    out.append(ident)
                elif status.Status != 0x0000:
                    raise PacsQueryError(f'PACS trả lỗi truy vấn 0x{status.Status:04X}')
        finally:
            if assoc.is_alive():
                assoc.release()
        return out

    # ------------------------------------------------------------------ truy vấn
    def find_studies(self, patient_id='', accession='', date_from='', date_to='', modalities=()):
        patient_id, accession = _s(patient_id), _s(accession)
        if not patient_id and not accession:
            raise PacsQueryError('Cần mã người bệnh hoặc số phiếu để tìm ca trên PACS', 'BAD_REQUEST')
        ds = Dataset()
        ds.QueryRetrieveLevel = 'STUDY'
        ds.PatientID = patient_id
        ds.AccessionNumber = accession
        d1, d2 = _dicom_date(date_from), _dicom_date(date_to)
        ds.StudyDate = f'{d1}-{d2}' if (d1 or d2) else ''
        ds.ModalitiesInStudy = '\\'.join(m for m in modalities if m) if modalities else ''
        for k in ('StudyInstanceUID', 'StudyTime', 'StudyDescription', 'PatientName', 'PatientBirthDate', 'PatientSex',
                  'NumberOfStudyRelatedInstances', 'NumberOfStudyRelatedSeries'):
            setattr(ds, k, '')
        rows = []
        for r in self._find(ds):
            uid = _s(r.get('StudyInstanceUID'))
            if not uid:
                continue
            mods = r.get('ModalitiesInStudy')
            mods = [_s(m) for m in mods] if mods is not None and not isinstance(mods, str) else [_s(mods)]
            n = _s(r.get('NumberOfStudyRelatedInstances'))
            rows.append({
                'study_uid': uid, 'patient_id': _s(r.get('PatientID')), 'patient_name': _s(r.get('PatientName')),
                'accession': _s(r.get('AccessionNumber')), 'date': _s(r.get('StudyDate')), 'time': _s(r.get('StudyTime'))[:6],
                'description': _s(r.get('StudyDescription')), 'modalities': [m for m in mods if m],
                'images': int(n) if n.isdigit() else None,
            })
        rows.sort(key=lambda x: (x['date'], x['time']), reverse=True)
        return rows[:self.max_studies]

    def find_images(self, study_uid):
        study_uid = _s(study_uid)
        if not study_uid:
            raise PacsQueryError('Thiếu StudyInstanceUID', 'BAD_REQUEST')
        q = Dataset()
        q.QueryRetrieveLevel = 'SERIES'
        q.StudyInstanceUID = study_uid
        q.SeriesInstanceUID = q.Modality = q.SeriesNumber = q.SeriesDescription = ''
        out = []
        for s in self._find(q):
            series_uid = _s(s.get('SeriesInstanceUID'))
            if not series_uid:
                continue
            qi = Dataset()
            qi.QueryRetrieveLevel = 'IMAGE'
            qi.StudyInstanceUID = study_uid
            qi.SeriesInstanceUID = series_uid
            qi.SOPInstanceUID = qi.SOPClassUID = qi.InstanceNumber = qi.NumberOfFrames = ''
            for i in self._find(qi):
                sop = _s(i.get('SOPInstanceUID'))
                if sop:
                    num = _s(i.get('InstanceNumber'))
                    out.append({'study_uid': study_uid, 'series_uid': series_uid, 'sop_uid': sop,
                                'sop_class': _s(i.get('SOPClassUID')), 'modality': _s(s.get('Modality')),
                                'series_number': _s(s.get('SeriesNumber')), 'series_description': _s(s.get('SeriesDescription')),
                                'instance_number': int(num) if num.lstrip('-').isdigit() else 0})
                if len(out) >= MAX_IMAGES_PER_STUDY:
                    break
        out.sort(key=lambda x: (x['series_number'].zfill(6), x['instance_number']))
        return out

    # ------------------------------------------------------------------ lấy ảnh (C-GET)
    def get_instance(self, study_uid, series_uid, sop_uid):
        study_uid, series_uid, sop_uid = _s(study_uid), _s(series_uid), _s(sop_uid)
        if not (study_uid and series_uid and sop_uid):
            raise PacsQueryError('Thiếu UID ca / series / ảnh', 'BAD_REQUEST')
        got = []

        def on_store(event):
            ds = event.dataset
            ds.file_meta = event.file_meta
            got.append(ds)
            return 0x0000

        ae = self._ae()
        ae.add_requested_context(StudyRootQueryRetrieveInformationModelGet)
        roles = []
        for cx in GET_STORAGE_CLASSES:
            # mỗi cú pháp truyền một presentation context: PACS gửi ảnh theo cú pháp đang lưu (JPEG nén sẵn / chưa nén)
            for ts in GET_SYNTAXES:
                ae.add_requested_context(cx, [ts])
            roles.append(build_role(cx, scp_role=True))
        assoc = self._associate(ae, ext_neg=roles, evt_handlers=[(evt.EVT_C_STORE, on_store)])
        q = Dataset()
        q.QueryRetrieveLevel = 'IMAGE'
        q.StudyInstanceUID = study_uid
        q.SeriesInstanceUID = series_uid
        q.SOPInstanceUID = sop_uid
        last = None
        try:
            for status, _ident in assoc.send_c_get(q, StudyRootQueryRetrieveInformationModelGet):
                if status is None:
                    raise PacsQueryError('PACS không trả lời lấy ảnh (hết giờ chờ)')
                last = status.Status
        finally:
            if assoc.is_alive():
                assoc.release()
        if not got:
            raise PacsQueryError(f'PACS không gửi ảnh (trạng thái 0x{(last or 0):04X} - ảnh không thuộc loại nội soi / '
                                 'siêu âm / chụp màn hình, hoặc PACS chưa cho AE lấy ảnh bằng C-GET)', 'NOT_FOUND')
        return got[0]


# ---------------------------------------------------------------------------------------------- DICOM -> JPEG
def dataset_to_jpeg(ds, max_px=0, quality=90, frame=0):
    """Một khung ảnh của dataset -> JPEG bytes. ``max_px`` > 0: thu nhỏ cạnh dài (hình thu nhỏ)."""
    if 'PixelData' not in ds:
        raise PacsQueryError('Ảnh DICOM không có dữ liệu điểm ảnh', 'UNSUPPORTED')
    ts = str(getattr(getattr(ds, 'file_meta', None), 'TransferSyntaxUID', '') or '')
    rows, cols = int(ds.Rows), int(ds.Columns)
    spp = int(getattr(ds, 'SamplesPerPixel', 1) or 1)
    bits = int(getattr(ds, 'BitsAllocated', 8) or 8)
    nframes = int(getattr(ds, 'NumberOfFrames', 1) or 1)
    frame = max(0, min(int(frame or 0), nframes - 1))
    if ts in JPEG_SYNTAXES:
        gen = generate_pixel_data_frame(ds.PixelData, nframes)
        data = None
        for i, fr in enumerate(gen):
            if i == frame:
                data = fr
                break
        img = Image.open(io.BytesIO(data))
        img.load()
    elif ts in ('', str(ExplicitVRLittleEndian), str(ImplicitVRLittleEndian)) and bits == 8:
        photo = _s(getattr(ds, 'PhotometricInterpretation', '')).upper()
        size = rows * cols * spp
        raw = bytes(ds.PixelData)[frame * size:(frame + 1) * size]
        if len(raw) < size:
            raise PacsQueryError('Dữ liệu điểm ảnh thiếu', 'UNSUPPORTED')
        if spp == 1:
            img = Image.frombytes('L', (cols, rows), raw)
            if photo == 'MONOCHROME1':
                from PIL import ImageOps
                img = ImageOps.invert(img)
        elif spp == 3:
            if int(getattr(ds, 'PlanarConfiguration', 0) or 0) == 1:
                n = rows * cols
                bands = [Image.frombytes('L', (cols, rows), raw[i * n:(i + 1) * n]) for i in range(3)]
                img = Image.merge('YCbCr' if photo.startswith('YBR') else 'RGB', bands)
            else:
                img = Image.frombytes('YCbCr' if photo == 'YBR_FULL' else 'RGB', (cols, rows), raw)
            img = img.convert('RGB')
        else:
            raise PacsQueryError(f'Ảnh {spp} kênh màu chưa hỗ trợ', 'UNSUPPORTED')
    else:
        raise PacsQueryError(f'Định dạng ảnh PACS chưa hỗ trợ (transfer syntax {ts or "?"}, {bits} bit) - '
                             'cần ảnh nội soi / siêu âm 8 bit hoặc JPEG', 'UNSUPPORTED')
    if img.mode not in ('RGB', 'L'):
        img = img.convert('RGB')
    if max_px and max(img.size) > max_px:
        img.thumbnail((max_px, max_px))
    buf = io.BytesIO()
    img.save(buf, 'JPEG', quality=quality)
    return buf.getvalue()
