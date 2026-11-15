"""Giai đoạn 1 (hardening): ghi file nguyên tử, khoá cấu hình, pipeline watcher,
hàng đợi retry chịu lỗi, quét inbox lúc khởi động, khởi động lại êm, phân quyền modality."""
import json
import os
import queue
import threading
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
import yaml
from PIL import Image

import utils
from main import GatewayWorker, enqueue_existing_files
from retry_worker import RetryWorker
from utils import ProcessedRegistry, atomic_write, hash_password, save_config, upsert_user


def _config(tmp_path):
    paths = {k: str(tmp_path / k) for k in ('dicom_staging_folder', 'processed_folder', 'failed_folder',
                                             'duplicates_folder', 'retry_queue_folder')}
    paths['registry_db'] = str(tmp_path / 'registry.sqlite3')
    for k, v in paths.items():
        if k != 'registry_db':
            os.makedirs(v, exist_ok=True)
    return {
        'auth': {'enabled': True, 'users': [{'username': 'admin', 'password_hash': hash_password('admin-pass'),
                                             'role': 'ADMIN', 'allowed_modalities': ['*']}]},
        'pacs': {'ip': '127.0.0.1', 'port': 6002, 'called_ae_title': 'PACS', 'calling_ae_title': 'GW'},
        'ris': {'enabled': False},
        'web_ui': {'port': 5000},
        'watcher': {'watch_folders': [{'path': str(tmp_path / 'inbox'), 'modality': 'US'}],
                    'stability_check_interval_sec': 0.01, 'stability_check_count': 1},
        'paths': paths,
        'filename_pattern': {'regex': r'^(?P<patient_id>[A-Za-z0-9]+)_(?P<patient_name>[^_]+)_(?P<study_date>\d{8})',
                             'date_format': '%Y%m%d'},
        'metadata': {'default_value': 'UNKNOWN', 'specific_character_set': 'ISO_IR 192'},
        'retry': {'scan_interval_sec': 300, 'backoff_schedule_sec': [60], 'max_attempts': 2},
        'logging': {'log_folder': str(tmp_path / 'logs'), 'level': 'INFO', 'retention_days': 1},
    }


def _png(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    Image.new('RGB', (8, 8), color='white').save(path)
    return path


def _files(folder, ext=None):
    if not os.path.isdir(folder):
        return []
    return sorted(n for n in os.listdir(folder)
                  if os.path.isfile(os.path.join(folder, n)) and (ext is None or n.endswith(ext)))


# --------------------------------------------------------------- ghi file / cấu hình
def test_atomic_write_keeps_original_when_replace_fails(tmp_path):
    target = tmp_path / 'config.yaml'
    target.write_text('old: 1\n', encoding='utf-8')
    with patch('utils.os.replace', side_effect=OSError('disk error')):
        with pytest.raises(OSError):
            atomic_write(str(target), 'new: 2\n')
    assert target.read_text(encoding='utf-8') == 'old: 1\n'
    assert not [n for n in os.listdir(tmp_path) if n.endswith('.tmp')]  # không để lại file tạm


def test_save_config_invalid_config_does_not_touch_file(tmp_path):
    cfg = _config(tmp_path)
    path = str(tmp_path / 'config.yaml')
    save_config(cfg, path)
    before = open(path, encoding='utf-8').read()
    bad = dict(cfg, retry={**cfg['retry'], 'backoff_schedule_sec': []})
    with pytest.raises(utils.ConfigError):
        save_config(bad, path)
    assert open(path, encoding='utf-8').read() == before


def test_concurrent_user_upserts_are_all_persisted(tmp_path):
    cfg = _config(tmp_path)
    path = str(tmp_path / 'config.yaml')
    save_config(cfg, path)
    errors = []

    def add(i):
        try:
            upsert_user(cfg, path, {'username': f'ktv{i}', 'password': 'secret123', 'role': 'TECHNICIAN'})
        except Exception as exc:  # pragma: no cover - chỉ để báo lỗi rõ
            errors.append(exc)

    threads = [threading.Thread(target=add, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    saved = yaml.safe_load(open(path, encoding='utf-8'))
    names = {u['username'] for u in saved['auth']['users']}
    assert names == {'admin', *(f'ktv{i}' for i in range(8))}


# --------------------------------------------------------------- pipeline watcher
@pytest.fixture
def worker_env(tmp_path):
    cfg = _config(tmp_path)
    registry = ProcessedRegistry(cfg['paths']['registry_db'])
    sender = MagicMock()
    logger = MagicMock()
    worker = GatewayWorker(cfg, queue.Queue(), registry, sender, None, logger)
    yield cfg, registry, sender, worker
    registry.close()


def test_worker_success_archives_original_and_dicom(worker_env, tmp_path):
    cfg, registry, sender, worker = worker_env
    sender.send.return_value = (True, None)
    src = _png(str(tmp_path / 'inbox' / 'BN001_NguyenVanA_20260811.png'))

    worker._process(src, 'US')

    assert not os.path.exists(src)
    assert _files(cfg['paths']['processed_folder'], '.png') == ['BN001_NguyenVanA_20260811.png']
    assert len(_files(cfg['paths']['processed_folder'], '.dcm')) == 1
    assert _files(cfg['paths']['dicom_staging_folder']) == []
    [study] = registry.get_studies()
    assert (study['status'], study['patient_id'], study['modality']) == ('SUCCESS', 'BN001', 'US')


def test_worker_duplicate_goes_to_duplicates(worker_env, tmp_path):
    cfg, registry, sender, worker = worker_env
    sender.send.return_value = (True, None)
    worker._process(_png(str(tmp_path / 'inbox' / 'BN001_A_20260811.png')), 'US')
    dup = _png(str(tmp_path / 'inbox' / 'BN001_A_20260811.png'))

    worker._process(dup, 'US')

    assert _files(cfg['paths']['duplicates_folder']) == ['BN001_A_20260811.png']
    assert sender.send.call_count == 1


def test_worker_send_failure_queues_retry(worker_env, tmp_path):
    cfg, registry, sender, worker = worker_env
    sender.send.return_value = (False, 'PACS offline')
    worker._process(_png(str(tmp_path / 'inbox' / 'BN002_B_20260811.png')), 'US')

    retry = cfg['paths']['retry_queue_folder']
    [sidecar_name] = _files(retry, '.json')
    sidecar = json.load(open(os.path.join(retry, sidecar_name), encoding='utf-8'))
    assert sidecar['attempts'] == 1 and sidecar['last_error'] == 'PACS offline'
    assert os.path.exists(sidecar['dicom_path'])
    assert registry.get_studies()[0]['status'] == 'RETRYING'


def test_worker_ignores_vanished_file(worker_env, tmp_path):
    _, registry, sender, worker = worker_env
    worker._process(str(tmp_path / 'inbox' / 'gone.png'), 'US')
    sender.send.assert_not_called()
    assert registry.get_studies() == []
    worker.logger.error.assert_not_called()


def test_enqueue_existing_files_oldest_first(tmp_path):
    inbox = tmp_path / 'inbox'
    old = _png(str(inbox / 'old.png'))
    new = _png(str(inbox / 'new.jpg'))
    (inbox / 'notes.txt').write_text('x')
    os.makedirs(inbox / 'sub')
    os.utime(old, (1_000_000, 1_000_000))
    q = queue.Queue()

    count = enqueue_existing_files([{'path': str(inbox), 'modality': 'ES'},
                                    {'path': str(tmp_path / 'missing'), 'modality': 'US'}], q, MagicMock())

    assert count == 2
    assert [q.get_nowait(), q.get_nowait()] == [(old, 'ES'), (new, 'ES')]


# --------------------------------------------------------------- retry worker
def _retry_item(cfg, registry, name='BN003_X_001', sop='1.2.3.4', attempts=1):
    retry = cfg['paths']['retry_queue_folder']
    dcm = os.path.join(retry, f'{name}.dcm')
    open(dcm, 'wb').write(b'DICM')
    registry.record_study(f'{name}.png', {'patient_id': 'BN003', 'modality': 'US'}, 'RETRYING',
                          sop_instance_uid=sop, file_hash=f'hash-{name}')
    meta = {'dicom_path': dcm, 'file_hash': f'hash-{name}', 'original_filename': f'{name}.png',
            'sop_instance_uid': sop, 'attempts': attempts, 'max_attempts': 2, 'last_error': 'x',
            'next_attempt_at': (datetime.now() - timedelta(seconds=1)).isoformat()}
    with open(os.path.join(retry, f'{name}.json'), 'w', encoding='utf-8') as f:
        json.dump(meta, f)
    return dcm


@pytest.fixture
def retry_env(tmp_path):
    cfg = _config(tmp_path)
    registry = ProcessedRegistry(cfg['paths']['registry_db'])
    sender = MagicMock()
    worker = RetryWorker(cfg, sender, registry, MagicMock())
    yield cfg, registry, sender, worker
    registry.close()


def test_retry_success_marks_study_success(retry_env):
    cfg, registry, sender, worker = retry_env
    sender.send.return_value = (True, None)
    _retry_item(cfg, registry)

    worker._scan_once()

    assert registry.get_studies()[0]['status'] == 'SUCCESS'
    assert registry.is_processed('hash-BN003_X_001')
    assert _files(cfg['paths']['retry_queue_folder']) == []
    assert _files(cfg['paths']['processed_folder']) == ['BN003_X_001.dcm']


def test_retry_exhausted_marks_study_failed(retry_env):
    cfg, registry, sender, worker = retry_env
    sender.send.return_value = (False, 'still down')
    _retry_item(cfg, registry, attempts=1)  # max_attempts = 2

    worker._scan_once()

    study = registry.get_studies()[0]
    assert (study['status'], study['last_error']) == ('FAILED', 'still down')
    assert _files(cfg['paths']['failed_folder']) == ['BN003_X_001.dcm']


def test_retry_corrupt_sidecar_is_quarantined_and_does_not_block_queue(retry_env):
    cfg, registry, sender, worker = retry_env
    sender.send.return_value = (True, None)
    retry = cfg['paths']['retry_queue_folder']
    open(os.path.join(retry, 'AAA_bad.dcm'), 'wb').write(b'DICM')
    with open(os.path.join(retry, 'AAA_bad.json'), 'w', encoding='utf-8') as f:
        json.dump({'dicom_path': 'x', 'attempts': 1, 'next_attempt_at': 'not-a-date'}, f)
    _retry_item(cfg, registry, name='ZZZ_good')  # sắp xếp sau mục hỏng

    worker._scan_once()

    assert _files(os.path.join(retry, 'bad')) == ['AAA_bad.dcm', 'AAA_bad.json']
    assert sender.send.call_count == 1
    assert registry.get_studies()[0]['status'] == 'SUCCESS'


def test_retry_failure_rewrites_sidecar_with_backoff(retry_env):
    cfg, registry, sender, worker = retry_env
    cfg_retry = cfg['retry']
    worker.max_attempts = 5
    sender.send.return_value = (False, 'timeout')
    _retry_item(cfg, registry, attempts=1)

    worker._scan_once()

    meta = json.load(open(os.path.join(cfg['paths']['retry_queue_folder'], 'BN003_X_001.json'), encoding='utf-8'))
    assert meta['attempts'] == 2 and meta['last_error'] == 'timeout'
    assert datetime.fromisoformat(meta['next_attempt_at']) > datetime.now() + timedelta(
        seconds=cfg_retry['backoff_schedule_sec'][0] - 5)
    assert registry.get_studies()[0]['status'] == 'RETRYING'


def test_retry_trigger_immediate_scan_wakes_worker(retry_env):
    _, _, _, worker = retry_env
    scans = []
    worker._scan_once = lambda: scans.append(1)
    worker.start()
    try:
        for _ in range(50):
            if scans:
                break
            threading.Event().wait(0.02)
        worker.trigger_immediate_scan()
        for _ in range(50):
            if len(scans) >= 2:
                break
            threading.Event().wait(0.02)
        assert len(scans) >= 2  # scan_interval = 300s nhưng được đánh thức ngay
    finally:
        worker.stop()
        worker.join(timeout=2)
    assert not worker.is_alive()


# --------------------------------------------------------------- web
def test_restart_uses_registered_graceful_handler():
    import web_server
    handler = MagicMock()
    web_server.set_restart_handler(handler)
    try:
        with patch('threading.Timer') as timer, patch.object(web_server.sys, 'frozen', True, create=True):
            assert web_server._schedule_service_restart('test') is True
        assert timer.call_args.args[1] is handler
    finally:
        web_server.set_restart_handler(None)


def test_modality_scope_is_case_insensitive(tmp_path):
    from web_server import app, init_web_app
    cfg = _config(tmp_path)
    cfg['auth']['users'].append({'username': 'ktv', 'password_hash': hash_password('ktv-pass'),
                                 'role': 'TECHNICIAN', 'allowed_modalities': ['us']})
    registry = ProcessedRegistry(cfg['paths']['registry_db'])
    try:
        registry.record_study('a.png', {'patient_id': '1', 'modality': 'US'}, 'SUCCESS')
        registry.record_study('b.png', {'patient_id': '2', 'modality': 'ES'}, 'SUCCESS')
        init_web_app(cfg, str(tmp_path / 'config.yaml'), None, None, 0, registry)
        client = app.test_client()
        assert client.post('/api/auth/login', json={'username': 'ktv', 'password': 'ktv-pass'}).get_json()['success']

        studies = client.get('/api/studies').get_json()['studies']

        assert [s['filename'] for s in studies] == ['a.png']
    finally:
        registry.close()
