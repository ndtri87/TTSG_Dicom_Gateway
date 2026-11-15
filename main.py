"""Điểm khởi chạy: theo dõi thư mục nguồn, đóng gói DICOM và đẩy lên PACS.

Chạy nền trên Windows: script này được thiết kế để chạy vô hạn ở foreground
(vòng lặp chính chỉ chờ tín hiệu dừng). Để chạy như một Windows Service thật
sự (tự khởi động cùng hệ thống, tự restart khi crash), khuyến nghị wrap bằng
NSSM (`nssm install DicomGateway <python.exe> <đường dẫn main.py>`) thay vì
viết thêm code phụ thuộc pywin32 — đơn giản và ít rủi ro hơn khi vận hành.
"""
import json
import logging
import os
import queue
import signal
import sys
import threading
import time
from datetime import datetime, timedelta

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from dicom_builder import DicomBuildError, build_dicom_from_file
from dicom_sender import DicomSender
from retry_worker import RetryWorker
from hl7_push_store import Hl7PushStore
from pacs_hl7_service import Hl7PushService, Hl7PushWorker
from secret_store import data_dir_for, decrypt_secret, protect_config_secrets
from storage_commitment_listener import StorageCommitmentListener
from utils import (
    ConfigError,
    ProcessedRegistry,
    atomic_write,
    compute_file_hash,
    configure_firewall,
    ensure_bootstrap_admin,
    extract_metadata_from_filename,
    get_watch_folders_list,
    load_config,
    merge_ris_metadata,
    move_to_folder,
    save_config,
    setup_logging,
    wait_for_stable_file,
)
import web_server
from his_client import HisClient
from web_server import start_web_server_thread
from worklist_client import WorklistClient

SUPPORTED_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.pdf'}

if getattr(sys, 'frozen', False):
    APP_DIR = os.path.dirname(sys.executable)
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))

# Đảm bảo thư mục làm việc luôn là thư mục ứng dụng (tránh lỗi khi chạy Service từ System32)
try:
    os.chdir(APP_DIR)
except Exception:
    pass

CONFIG_PATH = os.environ.get('DICOM_GATEWAY_CONFIG', os.path.join(APP_DIR, 'config.yaml'))

# Mã thoát khi tự khởi động lại (WinSW onfailure=restart chạy lại service)
RESTART_EXIT_CODE = 3
# Thời gian tối đa chờ các luồng hoàn tất file đang xử lý trước khi buộc thoát
WORKER_JOIN_TIMEOUT_SEC = 60
FORCED_EXIT_AFTER_SEC = 120


def is_supported_file(path):
    return os.path.splitext(path)[1].lower() in SUPPORTED_EXTENSIONS


def enqueue_existing_files(watch_folders, work_queue, logger=None):
    """Đưa vào hàng đợi các file đã nằm sẵn trong thư mục theo dõi lúc khởi động.

    watchdog chỉ báo file MỚI; file thả vào lúc service tắt, hoặc còn trong hàng đợi (RAM)
    khi service khởi động lại, sẽ kẹt mãi nếu không quét lại. File cũ nhất xử lý trước."""
    found = []
    for item in watch_folders:
        folder = item['path']
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.is_file() and is_supported_file(entry.name):
                        found.append((entry.stat().st_mtime, entry.path, item.get('modality', 'OT')))
        except OSError as exc:
            if logger:
                logger.warning(f"Không quét được thư mục theo dõi {folder}: {exc}")
    found.sort()
    for _, path, modality in found:
        work_queue.put((path, modality))
    if found and logger:
        logger.info(f"Tìm thấy {len(found)} file chờ xử lý sẵn trong thư mục theo dõi, đã đưa vào hàng đợi")
    return len(found)


class InboxHandler(FileSystemEventHandler):
    """Chỉ đẩy đường dẫn file kèm modality của thư mục vào hàng đợi."""

    def __init__(self, work_queue, folder_modality='OT'):
        self.work_queue = work_queue
        self.folder_modality = folder_modality

    def on_created(self, event):
        self._maybe_enqueue(event.src_path, event.is_directory)

    def on_moved(self, event):
        self._maybe_enqueue(event.dest_path, event.is_directory)

    def _maybe_enqueue(self, path, is_directory):
        if is_directory:
            return
        if is_supported_file(path):
            self.work_queue.put((path, self.folder_modality))


class GatewayWorker(threading.Thread):
    def __init__(self, config, work_queue, registry, sender, worklist_client, logger, license_manager=None):
        super().__init__(daemon=True, name='GatewayWorker')
        self.license_manager = license_manager
        self.config = config
        self.work_queue = work_queue
        self.registry = registry
        self.sender = sender
        self.worklist_client = worklist_client
        self.logger = logger
        self._stop_event = threading.Event()

    def stop(self):
        self._stop_event.set()

    def run(self):
        while not self._stop_event.is_set():
            try:
                item = self.work_queue.get(timeout=1)
            except queue.Empty:
                continue
            try:
                if isinstance(item, tuple):
                    path, folder_modality = item
                else:
                    path, folder_modality = item, 'OT'
                self._process(path, folder_modality)
            except Exception:
                self.logger.exception(f"Lỗi không mong đợi khi xử lý file: {item}")
            finally:
                self.work_queue.task_done()

    def _process(self, path, folder_modality='OT'):
        if not os.path.exists(path):
            # Cùng một file có thể vào hàng đợi 2 lần (sự kiện created + moved, hoặc quét lúc khởi động)
            self.logger.info(f"File không còn trong thư mục theo dõi (đã xử lý hoặc bị dời đi), bỏ qua: {path}")
            return
        watcher_cfg = self.config['watcher']
        if not wait_for_stable_file(
            path, watcher_cfg['stability_check_interval_sec'], watcher_cfg['stability_check_count']
        ):
            self.logger.error(f"File không ổn định hoặc biến mất trước khi xử lý: {path}")
            return

        try:
            file_hash = compute_file_hash(path)
        except OSError as exc:
            self.logger.error(f"Không đọc được file để tính hash, bỏ qua: {path} ({exc})")
            return

        if self.registry.is_processed(file_hash):
            self.logger.warning(f"File trùng với dữ liệu đã xử lý thành công trước đó, chuyển vào duplicates: {path}")
            self._move_original(path, self.config['paths']['duplicates_folder'])
            self.registry.record_study(os.path.basename(path), {'patient_id': 'DUPLICATE'}, 'DUPLICATE', file_hash=file_hash)
            return

        filename = os.path.basename(path)
        metadata, warnings = extract_metadata_from_filename(
            filename, self.config['filename_pattern'], self.config['metadata']['default_value']
        )
        metadata['modality'] = folder_modality
        for w in warnings:
            self.logger.warning(f"{filename}: {w}")

        if self.license_manager is not None:
            lic_ok, lic_reason = self.license_manager.check_processing_allowed(folder_modality)
            if not lic_ok:
                # Giữ file gốc trong failed/ (không mất dữ liệu); kích hoạt license rồi chép lại vào inbox
                self.logger.error(f"Từ chối xử lý {filename}: {lic_reason}")
                self._move_original(path, self.config['paths']['failed_folder'])
                self.registry.record_study(filename, metadata, 'FAILED', file_hash=file_hash, last_error=lic_reason)
                return

        if self.worklist_client is not None:
            ris_data = self.worklist_client.lookup_patient(metadata['patient_id'])
            metadata = merge_ris_metadata(metadata, ris_data)

        try:
            dicom_path, sop_uid = build_dicom_from_file(path, metadata, self.config)
        except DicomBuildError as exc:
            self.logger.error(f"Đóng gói DICOM thất bại cho {path}: {exc}")
            self._move_original(path, self.config['paths']['failed_folder'])
            self.registry.record_study(filename, metadata, 'FAILED', file_hash=file_hash, last_error=str(exc))
            return

        # File nguồn được backup ngay khi đóng gói thành công, độc lập với
        # kết quả gửi PACS (xem PRD mục 5) — tránh mất dữ liệu nếu PACS lỗi.
        self._move_original(path, self.config['paths']['processed_folder'])

        success, error = self.sender.send(dicom_path)
        if success:
            is_unknown_meta = (metadata.get('patient_id') == 'UNKNOWN') or (metadata.get('accession_number') == 'UNKNOWN')
            if is_unknown_meta:
                self.logger.warning(f"Gửi PACS thành công nhưng thiếu metadata (PatientID={metadata.get('patient_id')}, Accession={metadata.get('accession_number')}). File có thể nằm trong mục Unmatched trên PACS.")
            else:
                self.logger.info(f"Gửi PACS thành công: {filename} (SOPInstanceUID={sop_uid})")
            self.registry.mark_processed(file_hash, filename, sop_uid)
            self.registry.record_study(filename, metadata, 'SUCCESS', sop_instance_uid=sop_uid, file_hash=file_hash)
            self._archive_dicom(dicom_path)
        else:
            self.logger.warning(f"Gửi PACS thất bại cho {filename}: {error}. Chuyển vào hàng đợi retry.")
            self.registry.record_study(filename, metadata, 'RETRYING', sop_instance_uid=sop_uid, file_hash=file_hash, last_error=error)
            self._enqueue_retry(dicom_path, file_hash, filename, sop_uid, error)

    def _move_original(self, path, dest_folder):
        move_to_folder(path, dest_folder)

    def _archive_dicom(self, dicom_path):
        move_to_folder(dicom_path, self.config['paths']['processed_folder'])

    def _enqueue_retry(self, dicom_path, file_hash, filename, sop_uid, error):
        dest_dcm_path = move_to_folder(dicom_path, self.config['paths']['retry_queue_folder'])

        backoff_schedule = self.config['retry']['backoff_schedule_sec']
        sidecar = {
            'dicom_path': dest_dcm_path,
            'file_hash': file_hash,
            'original_filename': filename,
            'sop_instance_uid': sop_uid,
            'attempts': 1,
            'max_attempts': self.config['retry']['max_attempts'],
            'last_error': error,
            'next_attempt_at': (datetime.now() + timedelta(seconds=backoff_schedule[0])).isoformat(),
        }
        json_path = os.path.splitext(dest_dcm_path)[0] + '.json'
        atomic_write(json_path, json.dumps(sidecar, ensure_ascii=False, indent=2))
        self.logger.info(f"Đã xếp file vào hàng đợi retry: {dest_dcm_path}")


def main():
    start_time = time.time()
    try:
        config = load_config(CONFIG_PATH)
    except ConfigError as exc:
        print(f"[FATAL] Lỗi cấu hình: {exc}", file=sys.stderr)
        sys.exit(1)

    if '--configure-firewall' in sys.argv:
        # Gọi từ bộ cài / service_install.bat: chỉ mở firewall theo port trong config.yaml rồi thoát
        sys.exit(0 if configure_firewall(config) else 1)

    logger = setup_logging(config)
    logger.info("Khởi động DICOM Gateway Service")
    try:
        # Mật khẩu HIS/FTP nhập dạng rõ trong config.yaml -> mã hoá ngay khi khởi động
        if protect_config_secrets(config, data_dir_for(CONFIG_PATH)):
            save_config(config, CONFIG_PATH)
            logger.info("Đã mã hoá mật khẩu kết nối (HIS/FTP) trong config.yaml")
    except Exception as exc:
        logger.warning(f"Không mã hoá được mật khẩu trong config.yaml: {exc}")
    if getattr(sys, 'frozen', False):
        # Bản cài chạy dưới quyền LocalSystem: đổi port trong config.yaml -> firewall tự khớp sau khi khởi động lại
        configure_firewall(config, logger)
    ensure_bootstrap_admin(config, CONFIG_PATH, os.path.join(os.path.dirname(os.path.abspath(CONFIG_PATH)), 'data'), logger)

    watch_folders_list = get_watch_folders_list(config)
    folder_paths = [f['path'] for f in watch_folders_list]

    for folder in (
        config['paths']['processed_folder'],
        config['paths']['failed_folder'],
        config['paths']['duplicates_folder'],
        config['paths']['dicom_staging_folder'],
        config['paths']['retry_queue_folder'],
        *folder_paths,
    ):
        os.makedirs(folder, exist_ok=True)

    registry = ProcessedRegistry(config['paths']['registry_db'])
    sender = DicomSender(config['pacs'], logger)
    retry_sender = DicomSender(config['pacs'], logger)
    worklist_client = WorklistClient(config['ris'], logger) if config['ris']['enabled'] else None
    if worklist_client is not None:
        logger.info(f"Tra cứu metadata qua RIS Worklist: {config['ris']['ip']}:{config['ris']['port']}")

    # Khởi tạo License Manager
    from license_manager import LicenseManager
    lic_path = os.path.join(os.path.dirname(os.path.abspath(CONFIG_PATH)), 'data', 'license.key')
    license_manager = LicenseManager(license_path=lic_path)
    lic_summary = license_manager.get_summary()
    logger.info(f"[Bản Quyền] Trạng thái: {lic_summary.get('status')} | Gói: {lic_summary.get('plan_name')} | Khách hàng: {lic_summary.get('customer_name')} (Hardware ID: {lic_summary.get('hardware_id')})")

    work_queue = queue.Queue()
    worker = GatewayWorker(config, work_queue, registry, sender, worklist_client, logger, license_manager)
    worker.start()

    retry_worker = RetryWorker(config, retry_sender, registry, logger)
    retry_worker.start()

    storage_commitment_listener = StorageCommitmentListener(config, logger)
    storage_commitment_listener.start()

    observer = Observer()
    for item in watch_folders_list:
        handler = InboxHandler(work_queue, folder_modality=item.get('modality', 'OT'))
        observer.schedule(handler, item['path'], recursive=False)
    observer.start()
    logger.info(f"Đang theo dõi các thư mục: {watch_folders_list}")
    # Quét SAU khi observer chạy: file đến trong lúc quét không bị lọt (trùng thì worker tự bỏ qua)
    enqueue_existing_files(watch_folders_list, work_queue, logger)

    # Đẩy chỉ định HL7 lên FTP PACS: cấu hình đọc lại mỗi vòng (lưu trên Web có hiệu lực ngay)
    secret_dir = data_dir_for(CONFIG_PATH)
    current_config = lambda: web_server.app_config or config  # noqa: E731

    def his_client_factory():
        his_cfg = dict(current_config().get('his') or {})
        return HisClient(his_cfg, decrypt_secret(his_cfg.get('password'), secret_dir), logger)

    push_store = Hl7PushStore(config['paths']['registry_db'])
    push_service = Hl7PushService(
        push_store, current_config,
        lambda: decrypt_secret((current_config().get('pacs_hl7') or {}).get('ftp_password'), secret_dir),
        his_client_factory, os.path.join(secret_dir, 'hl7_sent'), logger,
    )
    push_worker = Hl7PushWorker(push_service, logger)
    push_worker.start()

    # Khởi chạy Web Control Panel
    start_web_server_thread(config, CONFIG_PATH, retry_worker, logger, start_time, registry, license_manager,
                            push_service)

    stop_event = threading.Event()
    exit_code = 0

    def _handle_signal(signum, frame):
        logger.info(f"Nhận tín hiệu dừng ({signum}), đang tắt service...")
        stop_event.set()

    def _request_restart():
        # Web lưu cấu hình / áp bản vá: dừng êm (xong file đang gửi) rồi thoát mã 3 để WinSW chạy lại.
        nonlocal exit_code
        exit_code = RESTART_EXIT_CODE
        logger.info("Đang dừng các tiến trình để khởi động lại dịch vụ...")
        stop_event.set()
        # Lưới an toàn: nếu có luồng treo, vẫn buộc thoát để service không đứng im
        forced = threading.Timer(FORCED_EXIT_AFTER_SEC, lambda: os._exit(RESTART_EXIT_CODE))
        forced.daemon = True
        forced.start()

    web_server.set_restart_handler(_request_restart)

    signal.signal(signal.SIGINT, _handle_signal)
    try:
        signal.signal(signal.SIGTERM, _handle_signal)
    except (AttributeError, ValueError):
        pass

    try:
        while not stop_event.is_set():
            stop_event.wait(1)
    finally:
        observer.stop()
        observer.join(timeout=10)
        background = (worker, retry_worker, push_worker)
        for thread in background:
            thread.stop()
        storage_commitment_listener.stop()
        for thread in background:
            thread.join(timeout=WORKER_JOIN_TIMEOUT_SEC)
            if thread.is_alive():
                logger.warning(f"Luồng {thread.name} chưa dừng sau {WORKER_JOIN_TIMEOUT_SEC}s, vẫn tiếp tục tắt")
        registry.close()
        push_store.close()
        logger.info("DICOM Gateway Service đã dừng.")
        if exit_code:
            logging.shutdown()
            os._exit(exit_code)


if __name__ == '__main__':
    main()
