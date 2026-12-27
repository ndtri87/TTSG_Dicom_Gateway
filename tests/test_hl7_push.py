"""Giai đoạn 2-4: dựng HL7 ORM, cấp MSH-10, đẩy FTP (máy chủ FTP giả pyftpdlib), đối chiếu PACS, API."""
import os
import threading
from datetime import datetime

import pytest
from urllib.parse import quote

from hl7_builder import build_orm, build_orm_segments, clean_field, format_birth_date, hl7_file_name, unaccent
from hl7_push_store import Hl7PushStore
from pacs_hl7_service import Hl7PushError, Hl7PushService, extract_pacs_error

# File HIS thật 3238740_20261115161411_NW.hl7 (OBR-13 gốc chứa "\r\n\r\n" -> làm vỡ segment)
REAL_HIS_FILE = (
    'MSH|^~\\&|HISBVTT|HISBVTT|PACSBVTT|PACSBVTT|20261115161047|CLIENT|ORM^O01|295870|P|2.3.1||||||||\r'
    'EVN|O01|20261115161412||||\r'
    'PID|||26031473^^^HISBVTT||DINH THI THAI THI||19450112|F|||964/20 Nguyen Van Qua, Phuong Dong Hung Thuan, '
    'Thanh pho Ho Chi|||||||||||||||||||\r'
    'PV1||O|ICU Tong hop|||||||||||||||||||||||||||||||||||||||||||||||||\r'
    'ORC|NW||||IP||^^^20261115161410^^^^|||||^^^||||||||||||\r'
    'OBR||3238740|3238740|^^^2684^Chup Xquang nguc thang||20261115161047|||||||\r\n\r\n|||^^^||3238740|3238740|'
    'PACSBVTT||SCHEDULED|295870|CR|||||||||||||||||||||\r'
    'ZDS|3238740|||||||||\r\r\n'
)


def his_order(**over):
    order = {
        'clsyeucau_id': 3238740, 'yeucauchitiet_id': 4221037, 'requested_at': datetime(2026, 11, 15, 16, 10, 47),
        'patient_id': '26031473', 'patient_name_ascii': 'Dinh Thi Thai Thi', 'patient_name': 'ĐINH THỊ THÁI THỊ',
        'birth_date': datetime(1945, 1, 12), 'birth_year': 1945, 'sex': 'F',
        'address': '964/20 Nguyễn Văn Quá, Phường Đông Hưng Thuận, Thành phố Hồ Chí Minh',
        'patient_class': 'O', 'requesting_location_ascii': 'ICU Tong hop', 'requesting_location': 'ICU Tổng hợp',
        'doctor_code': '', 'doctor_name_ascii': '', 'service_code': '2684',
        'service_name_ascii': 'Chup Xquang nguc thang', 'service_name': 'Chụp Xquang ngực thẳng',
        'group_code': '0204', 'modality': 'CR', 'diagnosis': '\r\n\r\n', 'his_goi_pacs': '',
    }
    order.update(over)
    return order


# ---------------------------------------------------------------- hl7_builder
def test_build_matches_real_his_file_except_broken_diagnosis():
    now = datetime(2026, 11, 15, 16, 14, 10)
    ours = build_orm(his_order(), 295870, now, 'NW')
    assert ours.endswith(b'\r\r\n') and not ours.startswith(b'\xef\xbb\xbf')
    # HIS: EVN lệch ORC 2 giây và OBR-13 có CR/LF -> chuẩn hoá 2 điểm này rồi so cả file
    expected = REAL_HIS_FILE.replace('EVN|O01|20261115161412', 'EVN|O01|20261115161410').replace('|||||||\r\n\r\n|||^^^', '||||||||||^^^')
    assert ours.decode('utf-8') == expected


def test_segment_field_counts_and_positions():
    segs = build_orm_segments(his_order(), 900000001, datetime(2026, 11, 15, 16, 14, 10), 'XO')
    by = {s[:3]: s.split('|') for s in segs}
    assert [s[:3] for s in segs] == ['MSH', 'EVN', 'PID', 'PV1', 'ORC', 'OBR', 'ZDS']
    assert len(by['OBR']) == 46 and len(by['PV1']) == 53
    assert by['ORC'][1] == 'XO'
    assert by['MSH'][9] == '900000001' and by['OBR'][23] == '900000001'
    assert by['OBR'][24] == 'CR' and by['OBR'][2] == by['OBR'][3] == by['OBR'][18] == '3238740'


def test_text_fields_cannot_break_segments():
    order = his_order(diagnosis='Viêm phổi\r\nTD lao | ^~&\\ phải', address='A\nB|C',
                      patient_name_ascii='', patient_name='Lê Văn Đức')
    raw = build_orm(order, 1, datetime(2026, 1, 1), 'NW').decode('utf-8')
    segs = raw.split('\r')[:-2]
    assert len(segs) == 7 and all(s[:3] in ('MSH', 'EVN', 'PID', 'PV1', 'ORC', 'OBR', 'ZDS') for s in segs)
    obr = segs[5].split('|')
    assert obr[13] == 'Viêm phổi TD lao & phải' and len(obr) == 46
    pid = segs[2].split('|')
    assert pid[5] == 'LE VAN DUC' and pid[11] == 'A B C'


def test_his_ascii_column_with_combining_marks_is_forced_ascii():
    # HIS TenKhongDau còn dấu tổ hợp (vd 'THA' + dấu hỏi rời U+0309)
    # -> máy MRI đọc thành 'THAÌ\x89O' và từ chối ca chụp
    order = his_order(patient_name_ascii='TRAN THI THẢO', patient_name='TRẦN THỊ THẢO',
                      requesting_location_ascii='PK01 - Nội tổng quát',
                      doctor_code='NV01', doctor_name_ascii='Nguyễn Văn A',
                      service_name_ascii='Chụp MRI', address='1 Trường Sa')
    raw = build_orm(order, 1, datetime(2026, 1, 1, 8, 0, 0), 'XO')
    header = raw.split(b'OBR|')[0]
    assert header.isascii()
    pid = raw.decode('ascii', 'ignore').split('\r')[2].split('|')
    assert pid[5] == 'TRAN THI THAO' and pid[11] == '1 Truong Sa'
    assert raw.decode().split('\r')[3].split('|')[8] == 'NV01^Nguyen Van A'


def test_doctor_only_when_code_and_name():
    segs = build_orm_segments(his_order(doctor_code='NV01', doctor_name_ascii='Nguyen Van A'), 1, datetime.now())
    assert segs[3].split('|')[8] == 'NV01^Nguyen Van A'
    segs = build_orm_segments(his_order(doctor_code='NV01', doctor_name_ascii=''), 1, datetime.now())
    assert segs[3].split('|')[8] == ''


def test_address_and_service_truncated_to_63():
    order = his_order(address='Đ' * 100, service_name_ascii='X' * 100)
    segs = build_orm_segments(order, 1, datetime.now())
    assert segs[2].split('|')[11] == 'D' * 63
    assert len(segs[5].split('|')[4]) == 63


@pytest.mark.parametrize('bd,by,expected', [
    (datetime(1990, 5, 6), 1990, '19900506'), (None, 1980, '19800101'), (None, 0, '20200101'), (None, None, ''),
])
def test_birth_date_rules(bd, by, expected):
    assert format_birth_date(bd, by) == expected


def test_helpers():
    assert unaccent('Đặng Thị Ữ') == 'Dang Thi U'
    assert clean_field(' a\r\n\tb  |c ') == 'a b c'
    assert hl7_file_name(5, datetime(2026, 1, 2, 3, 4, 5), 'XO') == '5_20260102030405_XO.hl7'
    with pytest.raises(ValueError):
        build_orm(his_order(), 1, order_control='CA')


def test_extract_pacs_error():
    raw = (REAL_HIS_FILE + 'java.lang.ArrayIndexOutOfBoundsException: 18\n\tat ca.uhn.hl7v2.Parser').encode()
    assert 'ArrayIndexOutOfBoundsException: 18' in extract_pacs_error(raw)


# ---------------------------------------------------------------- store
def test_message_id_monotonic_and_unique(tmp_path):
    store = Hl7PushStore(str(tmp_path / 'r.sqlite3'))
    assert store.peek_message_id(900000001) == 900000001
    assert store.next_message_id(900000001) == 900000001
    assert store.next_message_id(900000001) == 900000002
    # nâng dải bắt đầu -> nhảy lên; hạ xuống -> không bao giờ quay lại số cũ
    assert store.next_message_id(950000000) == 950000000
    assert store.next_message_id(900000001) == 950000001
    got, lock = [], threading.Lock()

    def take():
        for _ in range(50):
            v = store.next_message_id(1)
            with lock:
                got.append(v)

    threads = [threading.Thread(target=take) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(set(got)) == 200
    store.close()


# ---------------------------------------------------------------- FTP giả
@pytest.fixture
def ftp_server(tmp_path):
    pytest.importorskip('pyftpdlib')
    from pyftpdlib.authorizers import DummyAuthorizer
    from pyftpdlib.handlers import FTPHandler
    from pyftpdlib.servers import ThreadedFTPServer

    root = tmp_path / 'ftproot'
    for d in ('hl7', 'hl7good', 'hl7error'):
        (root / d).mkdir(parents=True)
    auth = DummyAuthorizer()
    auth.add_user('risttsg', 'secret', str(root), perm='elradfmw')
    handler = type('H', (FTPHandler,), {'authorizer': auth, 'passive_ports': range(60000, 60200)})
    server = ThreadedFTPServer(('127.0.0.1', 0), handler)
    port = server.socket.getsockname()[1]
    t = threading.Thread(target=server.serve_forever, kwargs={'timeout': 0.2}, daemon=True)
    t.start()
    yield root, port
    server.close_all()


class FakeHis:
    def __init__(self):
        self.orders = {3238740: his_order(), 3238741: his_order(clsyeucau_id=3238741, modality='US', group_code='0201')}
        self.calls = []

    def get_order_for_hl7(self, cid):
        self.calls.append(cid)
        from his_client import HisError
        if cid not in self.orders:
            raise HisError(f'Không tìm thấy chỉ định {cid} trong HIS')
        return dict(self.orders[cid])


def make_service(tmp_path, port, **cfg_over):
    cfg = {
        'pacs_hl7': {'enabled': True, 'ftp_host': '127.0.0.1', 'ftp_port': port, 'ftp_user': 'risttsg',
                     'ftp_folder': '/hl7', 'ftp_passive': True, 'ftp_timeout_sec': 5, 'message_id_start': 900000001,
                     'max_attempts': 3, **cfg_over},
        'retry': {'backoff_schedule_sec': [0, 0, 0]},
    }
    store = Hl7PushStore(str(tmp_path / 'r.sqlite3'))
    his = FakeHis()
    svc = Hl7PushService(store, lambda: cfg, lambda: 'secret', lambda: his, str(tmp_path / 'hl7_sent'))
    return svc, cfg, his


def test_push_uploads_archives_and_records(tmp_path, ftp_server):
    root, port = ftp_server
    svc, _, _ = make_service(tmp_path, port)
    [res] = svc.push_many([3238740], 'admin')
    assert res['success'] and res['status'] == 'SENT' and res['order_control'] == 'NW'
    assert res['message_id'] == 900000001
    uploaded = os.listdir(root / 'hl7')
    assert uploaded == [res['file_name']]
    data = (root / 'hl7' / res['file_name']).read_bytes()
    assert b'|ORM^O01|900000001|' in data and b'|SCHEDULED|900000001|CR|' in data
    row = svc.store.get(res['push_id'])
    assert row['sent_by'] == 'admin' and open(row['archive_path'], 'rb').read() == data
    # lần sau cùng chỉ định -> XO, MSH-10 mới
    [res2] = svc.push_many([3238740], 'admin')
    assert res2['order_control'] == 'XO' and res2['message_id'] == 900000002


def test_atomic_rename_leaves_no_tmp(tmp_path, ftp_server):
    root, port = ftp_server
    svc, _, _ = make_service(tmp_path, port, ftp_atomic_rename=True)
    [res] = svc.push_many([3238740], 'admin')
    assert res['success'] and os.listdir(root / 'hl7') == [res['file_name']]


def test_scope_and_missing_order(tmp_path, ftp_server):
    root, port = ftp_server
    svc, _, _ = make_service(tmp_path, port)
    res = svc.push_many([3238740, 3238741, 999], 'ktv', scope={'US'})
    assert [r['success'] for r in res] == [False, True, False]
    assert res[0]['code'] == 'FORBIDDEN' and 'Không tìm thấy' in res[2]['message']
    assert len(os.listdir(root / 'hl7')) == 1


def test_disabled_raises(tmp_path, ftp_server):
    _, port = ftp_server
    svc, cfg, _ = make_service(tmp_path, port)
    cfg['pacs_hl7']['enabled'] = False
    with pytest.raises(Hl7PushError):
        svc.push_many([3238740], 'admin')


def test_ftp_down_queues_then_retry_then_fail(tmp_path, ftp_server):
    root, port = ftp_server
    svc, cfg, _ = make_service(tmp_path, port)
    svc._password = lambda: 'wrong'
    [res] = svc.push_many([3238740], 'admin')
    assert not res['success'] and res['status'] == 'QUEUED'
    # chỉ định đang chờ -> không cho đẩy thêm bản mới
    [dup] = svc.push_many([3238740], 'admin')
    assert dup['code'] == 'PENDING'
    svc._password = lambda: 'secret'
    assert svc.run_retry_cycle() == 1
    row = svc.store.get(res['push_id'])
    assert row['status'] == 'SENT' and row['attempts'] == 2
    assert os.listdir(root / 'hl7') == [row['file_name']]

    svc._password = lambda: 'wrong'
    [res] = svc.push_many([3238741], 'admin')
    svc.run_retry_cycle()
    svc.run_retry_cycle()
    row = svc.store.get(res['push_id'])
    assert row['status'] == 'FAILED' and row['attempts'] == 3
    assert svc.run_retry_cycle() == 0


def test_resend_and_cancel(tmp_path, ftp_server):
    root, port = ftp_server
    svc, _, _ = make_service(tmp_path, port)
    svc._password = lambda: 'wrong'
    [res] = svc.push_many([3238740], 'admin')
    svc._password = lambda: 'secret'
    with pytest.raises(Hl7PushError):
        svc.resend(res['push_id'], 'ktv', scope={'US'})
    row = svc.resend(res['push_id'], 'admin')
    assert row['status'] == 'SENT'
    with pytest.raises(Hl7PushError):
        svc.resend(res['push_id'], 'admin')
    svc._password = lambda: 'wrong'
    [res2] = svc.push_many([3238741], 'admin')
    assert svc.cancel(res2['push_id'], 'admin')['status'] == 'CANCELLED'
    assert svc.run_retry_cycle() == 0


def test_ack_cycle_good_and_error(tmp_path, ftp_server):
    root, port = ftp_server
    svc, _, _ = make_service(tmp_path, port)
    [a, b] = svc.push_many([3238740, 3238741], 'admin')
    # PACS xử lý: chuyển cả 2 sang hl7good/<giờ>, file b còn có bản lỗi
    sent = datetime.fromisoformat(svc.store.get(a['push_id'])['sent_at'])
    good = root / 'hl7good' / sent.strftime('%Y') / sent.strftime('%m') / sent.strftime('%d') / sent.strftime('%H')
    good.mkdir(parents=True)
    for r in (a, b):
        os.replace(root / 'hl7' / r['file_name'], good / r['file_name'])
    (root / 'hl7error' / b['file_name']).write_bytes(
        (good / b['file_name']).read_bytes() + b'java.lang.ArrayIndexOutOfBoundsException: 18')
    assert svc.run_ack_cycle() == 2
    ra, rb = svc.store.get(a['push_id']), svc.store.get(b['push_id'])
    assert ra['status'] == 'PACS_OK' and ra['ack_at']
    assert rb['status'] == 'PACS_ERROR' and 'ArrayIndexOutOfBounds' in rb['pacs_error']
    summary = svc.store.summary_for_orders([3238740, 3238741, 1])
    assert summary[3238740]['status'] == 'PACS_OK' and summary[3238741]['delivered'] and 1 not in summary


def test_preview_does_not_consume_message_id(tmp_path, ftp_server):
    root, port = ftp_server
    svc, _, _ = make_service(tmp_path, port)
    p = svc.preview(3238740)
    assert p['message_id'] == 900000001 and p['order_control'] == 'NW' and len(p['segments']) == 7
    assert svc.preview(3238740)['message_id'] == 900000001
    assert os.listdir(root / 'hl7') == []
    with pytest.raises(Hl7PushError):
        svc.preview(3238740, scope={'US'})


# ---------------------------------------------------------------- API
@pytest.fixture
def web_push(tmp_path, monkeypatch, ftp_server):
    import yaml

    import secret_store
    import web_server
    from utils import ProcessedRegistry, hash_password

    root, port = ftp_server
    cfg = yaml.safe_load(open(os.path.join(os.path.dirname(os.path.dirname(__file__)), 'config.default.yaml'), encoding='utf-8'))
    cfg['paths'] = {k: str(tmp_path / k) for k in cfg['paths']}
    cfg['paths']['registry_db'] = str(tmp_path / 'registry.sqlite3')
    cfg['logging']['log_folder'] = str(tmp_path / 'logs')
    cfg['ris']['enabled'] = False
    cfg['his'].update(enabled=True, password='pw')
    cfg['pacs_hl7'].update(enabled=True, ftp_host='127.0.0.1', ftp_port=port, ftp_user='risttsg', ftp_password='secret')
    cfg['auth'] = {'enabled': True, 'secret_key': 'k' * 40, 'users': [
        {'username': 'admin', 'password_hash': hash_password('admin123'), 'role': 'ADMIN', 'allowed_modalities': ['*']},
        {'username': 'ktv_us', 'password_hash': hash_password('123456'), 'role': 'TECHNICIAN', 'allowed_modalities': ['US']},
    ]}
    cfg_path = tmp_path / 'config.yaml'
    secret_store.protect_config_secrets(cfg, secret_store.data_dir_for(str(cfg_path)))
    his = FakeHis()
    monkeypatch.setattr(web_server, '_build_his_client', lambda his_cfg=None: his)
    registry = ProcessedRegistry(cfg['paths']['registry_db'])
    web_server.init_web_app(cfg, str(cfg_path), None, None, 1000, registry=registry)
    yield web_server.app.test_client(), root, web_server
    web_server._push_service().store.close()
    registry.close()


def _login(client, user, pw):
    assert client.post('/api/auth/login', json={'username': user, 'password': pw}).get_json()['success']


def test_api_push_flow(web_push):
    client, root, _ = web_push
    assert client.post('/api/his/push', json={'ids': [3238740]}).status_code == 401
    _login(client, 'admin', 'admin123')
    r = client.get('/api/his/hl7-preview?id=3238740').get_json()
    assert r['success'] and r['segments'][0].startswith('MSH|')
    r = client.post('/api/his/push', json={'ids': [3238740, '3238740']}).get_json()
    assert r['success'] and len(r['results']) == 1
    assert len(os.listdir(root / 'hl7')) == 1
    log = client.get('/api/his/push-log').get_json()
    assert log['items'][0]['status'] == 'SENT' and 'archive_path' not in log['items'][0]
    assert log['items'][0]['sent_by'].startswith('admin')
    f = client.get(f"/api/his/push-log/{log['items'][0]['id']}/file").get_json()
    assert f['success'] and f['segments'][4].startswith('ORC|NW')
    # đã gửi -> gửi lại không áp dụng cho bản SENT
    assert client.post(f"/api/his/push-log/{log['items'][0]['id']}/resend").status_code == 409


def test_api_push_validation_and_scope(web_push):
    client, root, _ = web_push
    _login(client, 'ktv_us', '123456')
    assert client.post('/api/his/push', json={'ids': []}).status_code == 400
    assert client.post('/api/his/push', json={'ids': ['1; drop']}).status_code == 400
    assert client.post('/api/his/push', json={'ids': [1], 'order_control': 'CA'}).status_code == 400
    r = client.post('/api/his/push', json={'ids': [3238740, 3238741]}).get_json()
    assert r['partial'] and [x['success'] for x in r['results']] == [False, True]
    assert client.get('/api/his/hl7-preview?id=3238740').status_code == 403
    items = client.get('/api/his/push-log').get_json()['items']
    assert [i['modality'] for i in items] == ['US']


# ---------------------------------------------------------------- ứng dụng tích hợp (Bàn CLS ERP) - 28/12/2026
def _erp_station(web_server, modalities):
    """Trạm 'ERP' có mã kết nối (như Quản trị tạo ở Cài đặt > Nơi thực hiện) -> header X-Station-Key."""
    web_server.app_config['stations'] = [{'id': 'ERP', 'name': 'ERP Bàn CLS', 'department': 'CĐHA',
                                          'allowed_modalities': modalities, 'api_key': 'ttsg_' + 'e' * 32}]
    return {'X-Station-Key': 'ttsg_' + 'e' * 32}


def test_api_erp_station_push_with_actor_and_status(web_push):
    client, root, web_server = web_push
    hdr = _erp_station(web_server, ['*'])
    # X-Actor không có tác dụng khi đăng nhập thường (chỉ nhận với mã kết nối trạm)
    r = client.post('/api/his/push', json={'ids': [3238740]},
                    headers=dict(hdr, **{'X-Actor': quote('BS Nguyễn Văn A (bs.a)\r\nchèn dòng')})).get_json()
    assert r['success'], r
    log = client.get('/api/his/push-log', headers=hdr).get_json()['items']
    assert log[0]['sent_by'] == 'agent_erp (Client Agent - ERP Bàn CLS) - BS Nguyễn Văn A (bs.a) chèn dòng'
    st = client.get('/api/his/push-status?ids=3238740,3238741', headers=hdr).get_json()
    assert st['success'] and st['push_enabled'] and list(st['items']) == ['3238740']
    it = st['items']['3238740']
    assert it['status'] == 'SENT' and it['delivered'] and it['order_control'] == 'NW' and it['modality'] == 'CR'
    assert 'archive_path' not in it
    # gửi lại cùng chỉ định -> XO (PACS cập nhật ca, không tạo ca mới)
    r = client.post('/api/his/push', json={'ids': [3238740]}, headers=hdr).get_json()
    assert r['results'][0]['order_control'] == 'XO'
    assert client.get('/api/his/push-status?ids=3238740', headers=hdr).get_json()['items']['3238740']['count'] == 2


def test_api_push_status_validation_scope_and_auth(web_push):
    client, root, web_server = web_push
    assert client.get('/api/his/push-status?ids=1').status_code == 401
    assert client.get('/api/his/push-status?ids=1', headers={'X-Station-Key': 'ttsg_' + 'x' * 32}).status_code == 401
    hdr = _erp_station(web_server, ['US'])
    assert client.get('/api/his/push-status?ids=1;drop', headers=hdr).status_code == 400
    assert client.get('/api/his/push-status?ids=' + ','.join(['1'] * 501), headers=hdr).status_code == 400
    client.post('/api/his/push', json={'ids': [3238740, 3238741]}, headers=hdr)  # CR ngoài phạm vi, US được
    items = client.get('/api/his/push-status?ids=3238740,3238741', headers=hdr).get_json()['items']
    assert list(items) == ['3238741']
    assert client.get('/api/his/push-status?ids=', headers=hdr).get_json()['items'] == {}
