"""Test tích hợp HIS chỉ đọc: secret_store, kiểm tra cấu hình, HisClient (kết nối giả), API /api/his/*."""
import copy
import os
from datetime import datetime

import pytest
import yaml

import his_client
import secret_store
from his_client import HisClient, HisError, HisInputError
from utils import ConfigError, ProcessedRegistry, _validate_config, hash_password

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ---------------------------------------------------------------- kết nối giả
class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self._rows = []

    def execute(self, sql, params=None):
        self.conn.executed.append((' '.join(sql.split()), params))
        self._rows = []
        for marker, rows in self.conn.responses:
            if marker in sql:
                self._rows = copy.deepcopy(rows(params) if callable(rows) else rows)
                break

    def fetchall(self):
        return self._rows


class FakeConn:
    def __init__(self, responses):
        self.responses = responses
        self.executed = []
        self.closed = 0

    def cursor(self, as_dict=False):
        assert as_dict
        return FakeCursor(self)

    def close(self):
        self.closed += 1


def order_row(**over):
    row = {
        'CLSYeuCau_Id': 3238740, 'YeuCauChiTiet_Id': 4221037, 'SoPhieuYeuCau': '26.0204.029700',
        'NgayYeuCau': datetime(2026, 11, 15), 'ThoiGianYeuCau': datetime(2026, 11, 15, 16, 10, 47),
        'TrangThaiYeuCau': 'ChuaKetQua', 'GoiPACS': None, 'BenhAn_Id': None,
        'BenhNhan_Id': 1, 'SoVaoVien': 26031473, 'TenBenhNhan': 'ĐINH THỊ THÁI THỊ ',
        'NgaySinh': datetime(1945, 1, 12), 'NamSinh': 1945, 'GioiTinh': 'G', 'DiaChi': '964/20 Nguyễn Văn Quá',
        'DichVu_Id': 2684, 'InputCode': '2684', 'TenDichVu': 'Chụp Xquang ngực thẳng',
        'MaNhomDichVu': '0204', 'TenNhomDichVu': 'X-Quang',
        'NoiYeuCau_Id': 13, 'NoiYeuCau': 'ICU Tổng hợp', 'NoiThucHien_Id': 5,
        'NoiThucHien': 'Khoa Chẩn đoán Hình ảnh', 'BacSiChiDinh': None,
    }
    row.update(over)
    return row


SETTINGS_ROWS = [{'Value': '0204;0201;;0302;2101;'}]


def make_client(responses, cfg=None):
    his_client.clear_cache()
    conn = FakeConn(responses)
    client = HisClient(cfg or {'server': 'his', 'database': 'db', 'user': 'ro'}, 'pw', connect=lambda: conn)
    return client, conn


# ---------------------------------------------------------------- secret_store
def test_secret_roundtrip_and_protect(tmp_path):
    enc = secret_store.encrypt_secret('bkris*histtsg@@', str(tmp_path))
    assert enc.startswith('enc:') and 'bkris' not in enc
    assert secret_store.decrypt_secret(enc, str(tmp_path)) == 'bkris*histtsg@@'
    assert secret_store.decrypt_secret('plain', str(tmp_path)) == 'plain'
    assert (tmp_path / '.config_key').exists()

    cfg = {'his': {'password': 'p1'}, 'pacs_hl7': {'ftp_password': 'p2'}}
    assert secret_store.protect_config_secrets(cfg, str(tmp_path)) is True
    assert secret_store.is_encrypted(cfg['his']['password'])
    first = cfg['his']['password']
    assert secret_store.protect_config_secrets(cfg, str(tmp_path)) is False  # không mã hoá 2 lần
    assert cfg['his']['password'] == first


def test_secret_mask_and_restore(tmp_path):
    cfg = {'his': {'password': 'enc:abc', 'user': 'ro'}, 'pacs_hl7': {'ftp_password': ''}}
    masked = secret_store.masked_config(cfg)
    assert masked['his']['password'] == secret_store.MASK
    assert masked['pacs_hl7']['ftp_password'] == ''  # trống thì không che (để biết chưa nhập)
    assert cfg['his']['password'] == 'enc:abc'  # bản gốc không bị đổi

    new = copy.deepcopy(masked)
    secret_store.restore_masked_secrets(new, cfg)
    assert new['his']['password'] == 'enc:abc'


def test_secret_wrong_key_raises(tmp_path):
    enc = secret_store.encrypt_secret('x', str(tmp_path / 'a'))
    with pytest.raises(secret_store.SecretError):
        secret_store.decrypt_secret(enc, str(tmp_path / 'b'))


# ---------------------------------------------------------------- cấu hình
def _default_config():
    with open(os.path.join(ROOT_DIR, 'config.default.yaml'), encoding='utf-8') as f:
        return yaml.safe_load(f)


def test_default_config_valid_and_integrations_disabled():
    cfg = _default_config()
    _validate_config(cfg)
    assert cfg['his']['enabled'] is False and cfg['pacs_hl7']['enabled'] is False
    assert cfg['his']['password'] == '' and cfg['pacs_hl7']['ftp_password'] == ''
    assert cfg['pacs_hl7']['message_id_start'] == 900000101


def test_config_validation_his_and_hl7():
    cfg = _default_config()
    cfg['his'].update(enabled=True, user='')
    with pytest.raises(ConfigError, match='his.user'):
        _validate_config(cfg)
    cfg['his']['user'] = 'report_reader'
    _validate_config(cfg)

    cfg['pacs_hl7'].update(enabled=True, ftp_user='risttsg', message_id_start=5)
    with pytest.raises(ConfigError, match='message_id_start'):
        _validate_config(cfg)
    cfg['pacs_hl7']['message_id_start'] = 900000001
    _validate_config(cfg)

    cfg['his']['enabled'] = False
    with pytest.raises(ConfigError, match='his.enabled'):
        _validate_config(cfg)


# ---------------------------------------------------------------- HisClient
def test_service_groups_from_his_settings_and_cache():
    client, conn = make_client([('Sys_AppSettings', SETTINGS_ROWS)])
    assert client.get_service_group_codes() == ['0201', '0204', '0302', '2101']
    client.get_service_group_codes()
    assert sum('Sys_AppSettings' in sql for sql, _ in conn.executed) == 1  # lần 2 lấy cache


def test_service_groups_from_config_override():
    client, conn = make_client([], {'service_groups': ['0201', ' 0204 ', ''], 'server': 's'})
    assert client.get_service_group_codes() == ['0201', '0204']
    assert not conn.executed


def test_every_query_is_read_only_and_uncommitted():
    client, conn = make_client([('Sys_AppSettings', SETTINGS_ROWS), ('FROM CLSYeuCau yc', [order_row()])])
    client.list_orders('2026-11-15', '2026-11-15')
    assert conn.executed[0][0] == 'SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED'
    for sql, _ in conn.executed:
        first = sql.split()[0].upper()
        assert first in ('SET', 'SELECT'), sql
        for verb in ('INSERT ', 'UPDATE ', 'DELETE ', 'EXEC ', 'MERGE '):
            assert verb not in sql.upper()


def test_list_orders_mapping_and_params():
    client, conn = make_client([('Sys_AppSettings', SETTINGS_ROWS), ('FROM CLSYeuCau yc', [order_row()])])
    items = client.list_orders('2026-11-15', '2026-11-15', department_id='5', group_codes=['0204', '9999'],
                               keyword='thai_thi%')
    sql, params = conn.executed[-1]
    assert 'yc.NoiThucHien_Id = %s' in sql and 'ISNULL(ct.Huy, 0) = 0' in sql
    # nhóm ngoài cấu hình bị loại; ký tự đặc biệt LIKE được escape
    assert params[:3] == ('2026-11-15', '2026-11-15', '0204') and 5 in params
    assert '%thai[_]thi[%]%' in params

    it = items[0]
    assert it['accession_number'] == '3238740' and it['patient_id'] == '26031473'
    assert it['patient_name'] == 'ĐINH THỊ THÁI THỊ'  # đã strip
    assert it['modality'] == 'CR' and it['sex'] == 'F' and it['birth_date'] == '1945-01-12'
    assert it['requested_at'] == '2026-11-15 16:10:47'
    assert it['his_sent'] is False and it['his_has_result'] is False


@pytest.mark.parametrize('goi, trang_thai, sent, result', [
    ('A', 'ChuaKetQua', True, False),
    ('U', 'ChuaKetQua', True, False),
    ('C', 'ChuaKetQua', True, True),
    (None, 'CoKetQua', False, True),
    ('H', 'ChuaKetQua', False, False),
])
def test_his_status_flags(goi, trang_thai, sent, result):
    client, _ = make_client([('Sys_AppSettings', SETTINGS_ROWS),
                             ('FROM CLSYeuCau yc', [order_row(GoiPACS=goi, TrangThaiYeuCau=trang_thai)])])
    it = client.list_orders('2026-11-15', '2026-11-15')[0]
    assert (it['his_sent'], it['his_has_result']) == (sent, result)


def test_list_orders_input_validation():
    client, conn = make_client([('Sys_AppSettings', SETTINGS_ROWS)], {'max_range_days': 31})
    with pytest.raises(HisInputError):
        client.list_orders('2026-10-01', '2026-11-15')
    with pytest.raises(HisInputError):
        client.list_orders('2026-11-15', '2026-11-14')
    with pytest.raises(HisInputError):
        client.list_orders('15/11/2026', '2026-11-15')
    assert client.list_orders('2026-11-15', '2026-11-15', group_codes=['9999']) == []


@pytest.mark.parametrize('group, modality', [
    ('0204', 'CR'), ('0307', 'XC'), ('0305', 'RESP'),   # giống HIS
    ('2101', ''), ('0603', ''), ('03', ''),              # HIS để trống -> mặc định trống (gợi ý không tự áp dụng)
])
def test_default_modality_map(group, modality):
    assert HisClient({}, '').modality_map.get(group, '') == modality


def test_modality_map_can_blank_a_default():
    assert HisClient({'modality_map': {'0307': ''}}, '').modality_map['0307'] == ''


def test_modality_map_override():
    client, _ = make_client([('Sys_AppSettings', SETTINGS_ROWS),
                             ('FROM CLSYeuCau yc', [order_row(MaNhomDichVu='0307')])],
                            {'modality_map': {'0307': 'ES'}})
    assert client.list_orders('2026-11-15', '2026-11-15')[0]['modality'] == 'ES'


def hl7_row(**over):
    row = {
        'CLSYeuCau_Id': 3238740, 'YeuCauChiTiet_Id': 4221037, 'SoPhieuYeuCau': 'x',
        'ThoiGianYeuCau': datetime(2026, 11, 15, 16, 10, 47), 'TiepNhan_Id': None, 'BenhAn_Id': 71267,
        'HuyChiTiet': 0, 'HuyYeuCau': 0, 'SoVaoVien': 26031473, 'TenBenhNhanKhongDau': 'DINH THI THAI THI',
        'TenBenhNhan': 'ĐINH THỊ THÁI THỊ', 'NgaySinh': datetime(1945, 1, 12), 'NamSinh': 1945, 'GioiTinh': 'G',
        'DiaChi': 'x', 'InputCode': '2684', 'TenDichVuKhongDau': 'Chup Xquang nguc thang', 'TenDichVu': 'y',
        'MaNhomDichVu': '0204', 'NoiYeuCauKhongDau': 'ICU Tong hop', 'MaNhanVien': '101891',
        'BacSiKhongDau': None, 'ChanDoanVaoKhoa': 'Viêm phổi', 'ChanDoanSoBo': 'Ho', 'CoBenhAn': 0,
    }
    row.update(over)
    return row


def test_get_order_for_hl7():
    client, conn = make_client([('WHERE yc.CLSYeuCau_Id = %s', [hl7_row()])])
    o = client.get_order_for_hl7('3238740')
    assert conn.executed[-1][1] == (3238740,)
    assert o['patient_class'] == 'O'  # giống file HIS thật: không có bệnh án theo lần tiếp nhận
    assert o['diagnosis'] == 'Viêm phổi'  # có BenhAn_Id -> chẩn đoán vào khoa
    assert o['modality'] == 'CR' and o['patient_id'] == '26031473'

    client, _ = make_client([('WHERE yc.CLSYeuCau_Id = %s', [hl7_row(BenhAn_Id=None, CoBenhAn=1)])])
    o = client.get_order_for_hl7(3238740)
    assert o['diagnosis'] == 'Ho' and o['patient_class'] == 'I'


def test_get_order_for_hl7_missing_or_cancelled():
    client, _ = make_client([])
    with pytest.raises(HisError, match='Không tìm thấy'):
        client.get_order_for_hl7(1)
    client, _ = make_client([('WHERE yc.CLSYeuCau_Id = %s', [hl7_row(HuyChiTiet=1)])])
    with pytest.raises(HisError, match='huỷ'):
        client.get_order_for_hl7(3238740)


def test_connection_error_wrapped():
    def boom():
        raise OSError('timeout')
    client = HisClient({'server': 'his', 'database': 'db'}, 'pw', connect=boom)
    ok, msg = client.test_connection()
    assert ok is False and 'Không kết nối được HIS' in msg


# ---------------------------------------------------------------- API
@pytest.fixture
def web(tmp_path, monkeypatch):
    import web_server

    cfg = _default_config()
    cfg['paths'] = {k: str(tmp_path / k) for k in cfg['paths']}
    cfg['paths']['registry_db'] = str(tmp_path / 'registry.sqlite3')
    cfg['logging']['log_folder'] = str(tmp_path / 'logs')
    cfg['watcher']['watch_folders'] = [{'path': str(tmp_path / 'inbox'), 'modality': 'US'}]
    cfg['ris']['enabled'] = False
    cfg['his'].update(enabled=True, password='report_pw')
    cfg['auth'] = {
        'enabled': True, 'secret_key': 'k' * 40,
        'users': [
            {'username': 'admin', 'password_hash': hash_password('admin123'), 'role': 'ADMIN', 'allowed_modalities': ['*']},
            {'username': 'ktv_us', 'password_hash': hash_password('123456'), 'role': 'TECHNICIAN', 'allowed_modalities': ['US']},
        ],
    }
    cfg_path = tmp_path / 'config.yaml'
    secret_store.protect_config_secrets(cfg, secret_store.data_dir_for(str(cfg_path)))
    with open(cfg_path, 'w', encoding='utf-8') as f:
        yaml.safe_dump(cfg, f, allow_unicode=True)

    registry = ProcessedRegistry(cfg['paths']['registry_db'])
    rows = [order_row(), order_row(CLSYeuCau_Id=3238741, MaNhomDichVu='0201', GoiPACS='A', TenBenhNhan='BN SIÊU ÂM')]
    created = []

    def fake_build(his_cfg=None):
        cfg_used = dict(his_cfg if his_cfg is not None else web_server.app_config['his'])
        pw = secret_store.decrypt_secret(cfg_used.get('password'), web_server._his_secret_dir())
        created.append(pw)
        # Thứ tự khớp quan trọng: câu danh mục khoa cũng chứa 'FROM CLSYeuCau yc'
        client, _ = make_client([('Sys_AppSettings', SETTINGS_ROWS),
                                 ('GROUP BY pb.PhongBan_Id', [{'PhongBan_Id': 5, 'MaPhongBan': 'CDHA', 'TenPhongBan': 'CĐHA', 'SoChiDinh': 9}]),
                                 ('FROM DM_NhomDichVu', [{'NhomDichVu_Id': 14, 'MaNhomDichVu': '0204', 'TenNhomDichVu': 'X-Quang'},
                                                         {'NhomDichVu_Id': 13, 'MaNhomDichVu': '0201', 'TenNhomDichVu': 'Siêu âm'}]),
                                 ('FROM CLSYeuCau yc', rows),
                                 ('SUSER_NAME()', [{'db': 'db', 'login': 'ro', 'can_write': 0, 'is_owner': 0}])],
                                cfg_used)
        return client

    monkeypatch.setattr(web_server, '_build_his_client', fake_build)
    web_server.init_web_app(cfg, str(cfg_path), None, None, 1000, registry=registry)
    yield web_server.app.test_client(), registry, created, web_server
    registry.close()


def _login(client, user, pw):
    assert client.post('/api/auth/login', json={'username': user, 'password': pw}).get_json()['success']


def test_api_his_requires_login(web):
    client, *_ = web
    assert client.get('/api/his/orders?date_from=2026-11-15').status_code == 401


def test_api_his_orders_admin_with_dicom_enrichment(web):
    client, registry, created, _ = web
    registry.record_study('a.dcm', {'accession_number': '3238740', 'modality': 'CR'}, 'SUCCESS', sop_instance_uid='1.2')
    _login(client, 'admin', 'admin123')
    data = client.get('/api/his/orders?date_from=2026-11-15&date_to=2026-11-15').get_json()
    assert data['success'] and data['counts'] == {'total': 2, 'his_not_sent': 1, 'his_sent': 1,
                                                   'has_result': 0, 'has_dicom': 1,
                                                   'gw_sent': 0, 'gw_error': 0, 'not_sent_any': 1}
    assert all(it['gw_status'] == '' and it['gw_count'] == 0 for it in data['items'])
    by_id = {it['clsyeucau_id']: it for it in data['items']}
    assert by_id[3238740]['dicom_done'] is True and by_id[3238741]['dicom_done'] is False
    assert created[-1] == 'report_pw'  # mật khẩu được giải mã từ config đã mã hoá

    data = client.get('/api/his/orders?date_from=2026-11-15&status=HIS_NOT_SENT').get_json()
    assert [it['clsyeucau_id'] for it in data['items']] == [3238740]


def test_api_his_orders_technician_scope(web):
    client, *_ = web
    _login(client, 'ktv_us', '123456')
    data = client.get('/api/his/orders?date_from=2026-11-15').get_json()
    assert [it['modality'] for it in data['items']] == ['US']
    cats = client.get('/api/his/catalogs').get_json()
    assert [g['code'] for g in cats['service_groups']] == ['0201']
    assert cats['departments'][0]['name'] == 'CĐHA'
    assert client.post('/api/his/test').status_code == 403  # chỉ admin


def test_api_his_orders_bad_input(web):
    client, *_ = web
    _login(client, 'admin', 'admin123')
    assert client.get('/api/his/orders').status_code == 400
    assert client.get('/api/his/orders?date_from=2026-11-15&department_id=abc').status_code == 400
    res = client.get('/api/his/orders?date_from=2026-01-01&date_to=2026-11-15')
    assert res.status_code == 400 and 'tối đa' in res.get_json()['message']


def test_api_his_disabled(web):
    client, _, _, web_server = web
    web_server.app_config['his']['enabled'] = False
    _login(client, 'admin', 'admin123')
    assert client.get('/api/his/orders?date_from=2026-11-15').get_json()['code'] == 'HIS_DISABLED'


def test_api_his_test_uses_stored_password_when_masked(web):
    client, _, created, _ = web
    _login(client, 'admin', 'admin123')
    res = client.post('/api/his/test', json={'server': 'his2', 'password': secret_store.MASK}).get_json()
    assert res['success'] and '(chỉ đọc)' in res['message']
    assert created[-1] == 'report_pw'
    client.post('/api/his/test', json={'password': 'moi'})
    assert created[-1] == 'moi'


def test_api_config_masks_and_keeps_secret(web, monkeypatch):
    client, _, _, web_server = web
    monkeypatch.setattr(web_server, '_schedule_service_restart', lambda reason: False)
    _login(client, 'admin', 'admin123')
    cfg = client.get('/api/config').get_json()
    assert cfg['his']['password'] == secret_store.MASK
    stored = web_server.app_config['his']['password']

    cfg['his']['max_rows'] = 1000  # đổi mục khác, giữ nguyên mật khẩu (MASK)
    assert client.post('/api/config', json=cfg).get_json()['success']
    assert web_server.app_config['his']['password'] == stored

    cfg['his']['password'] = 'mat_khau_moi'  # đổi mật khẩu -> lưu dạng mã hoá
    assert client.post('/api/config', json=cfg).get_json()['success']
    saved = yaml.safe_load(open(web_server.config_path, encoding='utf-8'))
    assert secret_store.is_encrypted(saved['his']['password'])
    assert 'mat_khau_moi' not in open(web_server.config_path, encoding='utf-8').read()
    assert secret_store.decrypt_secret(saved['his']['password'], web_server._his_secret_dir()) == 'mat_khau_moi'


def test_config_validation_modality_values():
    cfg = _default_config()
    cfg['his']['modality_map'] = {'2101': 'ES', '03': ''}
    _validate_config(cfg)
    for bad in ('es', 'E S', 'X' * 17, 'ES|1'):
        cfg['his']['modality_map'] = {'2101': bad}
        with pytest.raises(ConfigError, match='Modality'):
            _validate_config(cfg)


def test_api_modality_map_rows(web):
    client, _, _, web_server = web
    web_server.app_config['his']['modality_map'] = {'0204': 'DX', '2101': 'ES'}
    _login(client, 'admin', 'admin123')
    data = client.get('/api/his/modality-map').get_json()
    assert data['success'] and data['his_error'] == '' and 'ES' in data['common_modalities']
    rows = {r['code']: r for r in data['rows']}
    assert set(rows) == {'0201', '0204', '0302', '2101'}  # theo cấu hình HIS NhomDichVuCDHA_PACS
    assert rows['0204'] == {'code': '0204', 'name': 'X-Quang', 'his_default': 'CR', 'suggested': '',
                            'configured': 'DX', 'effective': 'DX'}
    assert rows['2101']['his_default'] == '' and rows['2101']['suggested'] == 'ES' and rows['2101']['effective'] == 'ES'
    assert rows['0201']['configured'] is None and rows['0201']['effective'] == 'US'


def test_api_modality_map_when_his_disabled(web):
    client, _, _, web_server = web
    web_server.app_config['his']['enabled'] = False
    _login(client, 'admin', 'admin123')
    data = client.get('/api/his/modality-map').get_json()
    codes = {r['code'] for r in data['rows']}
    assert data['his_error'] and {'0204', '2101', '0309'} <= codes  # nhóm mặc định HIS + gợi ý


def test_api_modality_map_admin_only(web):
    client, *_ = web
    _login(client, 'ktv_us', '123456')
    assert client.get('/api/his/modality-map').status_code == 403
    assert client.post('/api/pacs-hl7/test').status_code == 403


class FakeFTP:
    calls = []
    fail_login = False

    def __init__(self, timeout=None):
        self.encoding = None

    def connect(self, host, port):
        FakeFTP.calls.append(('connect', host, port))

    def login(self, user, password):
        FakeFTP.calls.append(('login', user, password))
        if FakeFTP.fail_login:
            raise Exception('530 Login incorrect.')

    def set_pasv(self, value):
        FakeFTP.calls.append(('pasv', value))

    def cwd(self, folder):
        FakeFTP.calls.append(('cwd', folder))

    def nlst(self):
        return []

    def storbinary(self, *a, **k):  # không bao giờ được gọi khi kiểm tra kết nối
        raise AssertionError('Kiểm tra kết nối không được upload file')

    def quit(self):
        pass

    def close(self):
        pass


def test_api_pacs_hl7_test_uses_stored_password_and_never_uploads(web, monkeypatch):
    import ftplib
    client, _, _, web_server = web
    web_server.app_config['pacs_hl7'].update(
        ftp_user='risttsg',
        ftp_password=secret_store.encrypt_secret('ftp_pw', web_server._his_secret_dir()))
    monkeypatch.setattr(ftplib, 'FTP', FakeFTP)
    FakeFTP.calls, FakeFTP.fail_login = [], False
    _login(client, 'admin', 'admin123')

    res = client.post('/api/pacs-hl7/test', json={'ftp_host': '10.0.0.5', 'ftp_password': secret_store.MASK}).get_json()
    assert res['success'] and '0 file' in res['message']
    assert ('connect', '10.0.0.5', 21) in FakeFTP.calls and ('login', 'risttsg', 'ftp_pw') in FakeFTP.calls
    assert ('cwd', '/hl7') in FakeFTP.calls

    FakeFTP.fail_login = True
    res = client.post('/api/pacs-hl7/test', json={}).get_json()
    assert res['success'] is False and '530' in res['message']
