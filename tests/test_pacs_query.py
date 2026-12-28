"""PACS Query / Retrieve + gửi ảnh cho ứng dụng tích hợp (Bàn CLS ERP): PACS giả chạy trong tiến trình (pynetdicom SCP
C-FIND / C-GET / C-STORE), ảnh nội soi RGB chưa nén + ảnh siêu âm JPEG nén sẵn."""
import base64
import io
import os
import socket

import pytest
from PIL import Image
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.encaps import encapsulate
from pydicom.uid import ExplicitVRLittleEndian, JPEGBaseline8Bit, generate_uid
from pynetdicom import AE, AllStoragePresentationContexts, evt
from pynetdicom.sop_class import (
    StudyRootQueryRetrieveInformationModelFind,
    StudyRootQueryRetrieveInformationModelGet,
    UltrasoundImageStorage,
    Verification,
    VLEndoscopicImageStorage,
)

from pacs_query import PacsQuery, PacsQueryError, dataset_to_jpeg

STUDY = generate_uid()
SER_ES, SER_US = generate_uid(), generate_uid()


def _free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _img(color, size=(40, 30)):
    return Image.new('RGB', size, color)


def make_es():
    ds = Dataset()
    ds.file_meta = FileMetaDataset()
    ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds.SOPClassUID = VLEndoscopicImageStorage
    ds.SOPInstanceUID = generate_uid()
    ds.StudyInstanceUID, ds.SeriesInstanceUID = STUDY, SER_ES
    ds.PatientID, ds.PatientName, ds.AccessionNumber = '26001234', 'LE VAN C', '3238741'
    ds.StudyDate, ds.StudyTime, ds.Modality, ds.InstanceNumber, ds.SeriesNumber = '20261228', '083000', 'ES', 1, 1
    im = _img((200, 20, 20))
    ds.Rows, ds.Columns = im.height, im.width
    ds.SamplesPerPixel, ds.PhotometricInterpretation, ds.PlanarConfiguration = 3, 'RGB', 0
    ds.BitsAllocated = ds.BitsStored = 8
    ds.HighBit, ds.PixelRepresentation = 7, 0
    ds.PixelData = im.tobytes()
    return ds


def make_us_jpeg():
    ds = make_es()
    ds.file_meta.TransferSyntaxUID = JPEGBaseline8Bit
    ds.SOPClassUID = UltrasoundImageStorage
    ds.SOPInstanceUID = generate_uid()
    ds.SeriesInstanceUID, ds.Modality, ds.SeriesNumber = SER_US, 'US', 2
    ds.PhotometricInterpretation = 'YBR_FULL_422'
    buf = io.BytesIO()
    _img((20, 200, 20), (64, 48)).save(buf, 'JPEG')
    ds.Rows, ds.Columns = 48, 64
    ds.PixelData = encapsulate([buf.getvalue()])
    ds['PixelData'].is_undefined_length = True
    return ds


@pytest.fixture
def pacs():
    """PACS giả: trả 2 ảnh của 1 ca; nhận C-STORE vào danh sách ``stored``."""
    images = [make_es(), make_us_jpeg()]
    stored = []

    def match(ident, ds):
        for k in ('PatientID', 'AccessionNumber', 'StudyInstanceUID', 'SeriesInstanceUID', 'SOPInstanceUID'):
            v = getattr(ident, k, '') if k in ident else ''
            if v and str(getattr(ds, k, '')) != str(v):
                return False
        return True

    def on_find(event):
        ident = event.identifier
        level = ident.QueryRetrieveLevel
        seen = set()
        for ds in images:
            if not match(ident, ds):
                continue
            key = {'STUDY': ds.StudyInstanceUID, 'SERIES': ds.SeriesInstanceUID}.get(level, ds.SOPInstanceUID)
            if key in seen:
                continue
            seen.add(key)
            r = Dataset()
            r.QueryRetrieveLevel = level
            for k in ident.keys():
                kw = ident[k].keyword
                if kw in ds:
                    setattr(r, kw, ds.data_element(kw).value)
            if level == 'STUDY':
                r.ModalitiesInStudy = ['ES', 'US']
                r.NumberOfStudyRelatedInstances = len(images)
            yield 0xFF00, r

    def on_get(event):
        hits = [ds for ds in images if match(event.identifier, ds)]
        yield len(hits)
        for ds in hits:
            yield 0xFF00, ds

    def on_store(event):
        ds = event.dataset
        ds.file_meta = event.file_meta
        stored.append(ds)
        return 0x0000

    ae = AE(ae_title='PACSTTSG')
    ae.add_supported_context(Verification)
    ae.add_supported_context(StudyRootQueryRetrieveInformationModelFind)
    ae.add_supported_context(StudyRootQueryRetrieveInformationModelGet)
    for cx in AllStoragePresentationContexts:
        ae.add_supported_context(cx.abstract_syntax, [ExplicitVRLittleEndian, '1.2.840.10008.1.2', JPEGBaseline8Bit],
                                 scu_role=True, scp_role=True)
    port = _free_port()
    srv = ae.start_server(('127.0.0.1', port), block=False, evt_handlers=[
        (evt.EVT_C_FIND, on_find), (evt.EVT_C_GET, on_get), (evt.EVT_C_STORE, on_store)])
    yield port, images, stored
    srv.shutdown()


def cfg(port, enabled=True):
    return {'pacs': {'ip': '127.0.0.1', 'port': port, 'called_ae_title': 'PACSTTSG', 'calling_ae_title': 'DICOM_GATEWAY'},
            'pacs_qr': {'enabled': enabled, 'timeout_sec': 5}}


def test_enabled_by_default_when_section_missing():
    # Máy cài trước v2.2.4: config.yaml không có mục pacs_qr (bản vá không ghi đè config) -> mặc định BẬT
    base = {'pacs': {'ip': '127.0.0.1', 'port': 104, 'called_ae_title': 'PACSTTSG'}}
    assert PacsQuery(base).enabled
    assert PacsQuery(dict(base, pacs_qr={'timeout_sec': 5})).enabled
    assert not PacsQuery(dict(base, pacs_qr={'enabled': False})).enabled


def test_disabled_and_validation(pacs):
    port, _, _ = pacs
    with pytest.raises(PacsQueryError) as e:
        PacsQuery(cfg(port, False)).find_studies('26001234')
    assert e.value.code == 'PACS_QR_DISABLED'
    with pytest.raises(PacsQueryError) as e:
        PacsQuery(cfg(port)).find_studies('', '')
    assert e.value.code == 'BAD_REQUEST'
    with pytest.raises(PacsQueryError):
        PacsQuery(cfg(port)).find_studies('1', date_from='28/12/2026')


def test_find_studies_images_and_get(pacs):
    port, images, _ = pacs
    q = PacsQuery(cfg(port))
    st = q.find_studies('26001234', date_from='2026-12-27', date_to='2026-12-29', modalities=['ES', 'US'])
    assert len(st) == 1 and st[0]['study_uid'] == STUDY and st[0]['accession'] == '3238741' and st[0]['images'] == 2
    assert set(st[0]['modalities']) == {'ES', 'US'}
    assert q.find_studies('99999999') == []
    ims = q.find_images(STUDY)
    assert [i['modality'] for i in ims] == ['ES', 'US'] and all(i['sop_uid'] for i in ims)
    for i, src in zip(ims, images):
        ds = q.get_instance(i['study_uid'], i['series_uid'], i['sop_uid'])
        assert ds.SOPInstanceUID == src.SOPInstanceUID
        jpg = dataset_to_jpeg(ds, max_px=32)
        im = Image.open(io.BytesIO(jpg))
        assert im.format == 'JPEG' and max(im.size) == 32
    with pytest.raises(PacsQueryError) as e:
        q.get_instance(STUDY, SER_ES, generate_uid())
    assert e.value.code == 'NOT_FOUND'


def test_dataset_to_jpeg_colors_and_unsupported():
    px = Image.open(io.BytesIO(dataset_to_jpeg(make_es()))).convert('RGB').getpixel((5, 5))
    assert px[0] > 150 and px[1] < 80
    px = Image.open(io.BytesIO(dataset_to_jpeg(make_us_jpeg()))).convert('RGB').getpixel((5, 5))
    assert px[1] > 150 and px[0] < 80
    ds = make_es()
    ds.BitsAllocated = 16
    with pytest.raises(PacsQueryError) as e:
        dataset_to_jpeg(ds)
    assert e.value.code == 'UNSUPPORTED'


# ---------------------------------------------------------------- API (trạm ERP, X-Station-Key)
@pytest.fixture
def web(tmp_path, pacs):
    import yaml

    import secret_store
    import web_server
    from utils import ProcessedRegistry, hash_password

    port, images, stored = pacs
    c = yaml.safe_load(open(os.path.join(os.path.dirname(os.path.dirname(__file__)), 'config.default.yaml'), encoding='utf-8'))
    c['paths'] = {k: str(tmp_path / k) for k in c['paths']}
    c['paths']['registry_db'] = str(tmp_path / 'registry.sqlite3')
    c['logging']['log_folder'] = str(tmp_path / 'logs')
    c['ris']['enabled'] = False
    c['pacs'].update(ip='127.0.0.1', port=port)
    c['pacs_qr'].update(enabled=True, timeout_sec=5)
    c['auth'] = {'enabled': True, 'secret_key': 'k' * 40, 'users': [
        {'username': 'admin', 'password_hash': hash_password('admin123'), 'role': 'ADMIN', 'allowed_modalities': ['*']}]}
    c['stations'] = [{'id': 'ERP', 'name': 'ERP Bàn CLS', 'department': 'CĐHA', 'allowed_modalities': ['US', 'ES'],
                      'api_key': 'ttsg_' + 'e' * 32}]
    cfg_path = tmp_path / 'config.yaml'
    secret_store.protect_config_secrets(c, secret_store.data_dir_for(str(cfg_path)))
    registry = ProcessedRegistry(c['paths']['registry_db'])
    web_server.init_web_app(c, str(cfg_path), None, None, 1000, registry=registry)
    yield web_server.app.test_client(), {'X-Station-Key': 'ttsg_' + 'e' * 32}, web_server, stored
    registry.close()


def test_api_query_and_image(web):
    client, hdr, ws, _ = web
    assert client.get('/api/pacs/studies?patient_id=26001234').status_code == 401
    r = client.get('/api/pacs/studies?patient_id=26001234&modality=ES,US', headers=hdr).get_json()
    assert r['success'] and r['items'][0]['study_uid'] == STUDY
    assert client.get("/api/pacs/studies?patient_id=1';drop", headers=hdr).status_code == 400
    assert client.get('/api/pacs/images?study_uid=abc', headers=hdr).status_code == 400
    ims = client.get('/api/pacs/images?study_uid=' + STUDY, headers=hdr).get_json()['items']
    i = ims[0]
    resp = client.get(f"/api/pacs/image.jpg?study_uid={i['study_uid']}&series_uid={i['series_uid']}&sop_uid={i['sop_uid']}&max=20",
                      headers=hdr)
    assert resp.status_code == 200 and resp.headers['Content-Type'] == 'image/jpeg' and resp.data[:2] == b'\xff\xd8'
    ws.app_config['pacs_qr']['enabled'] = False
    r = client.get('/api/pacs/studies?patient_id=26001234', headers=hdr).get_json()
    assert not r['success'] and r['code'] == 'PACS_QR_DISABLED'


def test_api_store_image(web):
    client, hdr, ws, stored = web
    buf = io.BytesIO()
    _img((10, 10, 200), (64, 48)).save(buf, 'JPEG')
    body = {'image_b64': 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode(), 'patient_id': '26001234',
            'patient_name': 'Lê Văn C', 'patient_sex': 'NAM', 'patient_birth_date': '1990-01-02', 'accession_number': '3238741',
            'modality': 'US', 'study_description': 'Siêu âm bụng', 'instance_number': 2, 'study_instance_uid': STUDY}
    r = client.post('/api/pacs/store-image', json=body, headers=hdr).get_json()
    assert r['success'] and r['sop_instance_uid'], r
    ds = stored[-1]
    assert ds.SOPClassUID == UltrasoundImageStorage and ds.PatientID == '26001234' and ds.AccessionNumber == '3238741'
    assert ds.StudyInstanceUID == STUDY and ds.SeriesNumber == 99 and ds.InstanceNumber == 2 and ds.PatientSex == 'M'
    assert client.post('/api/pacs/store-image', json=dict(body, modality='CT'), headers=hdr).status_code == 400  # ngoài phạm vi trạm
    assert client.post('/api/pacs/store-image', json=dict(body, image_b64=base64.b64encode(b'GIF89a').decode()),
                       headers=hdr).status_code == 400
    assert client.post('/api/pacs/store-image', json=dict(body, accession_number=''), headers=hdr).status_code == 400
    assert not os.listdir(ws.app_config['paths']['dicom_staging_folder'])
