"""Tiến trình nền quét hàng đợi retry và gửi lại các file DICOM thất bại
trước đó, áp dụng backoff tăng dần và giới hạn số lần thử tối đa."""
import json
import os
import threading
from datetime import datetime, timedelta

from utils import atomic_write, move_to_folder

# Sidecar không đọc/không hiểu được -> cách ly tại đây để không chặn các mục còn lại
QUARANTINE_SUBFOLDER = 'bad'
REQUIRED_SIDECAR_KEYS = ('dicom_path', 'next_attempt_at', 'attempts')


class SidecarError(ValueError):
    """Sidecar retry hỏng / thiếu trường bắt buộc."""


def read_sidecar(sidecar_path):
    """Đọc và kiểm tra sidecar retry. Raise SidecarError nếu hỏng."""
    try:
        with open(sidecar_path, 'r', encoding='utf-8') as f:
            meta = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        raise SidecarError(f"không đọc được JSON: {exc}") from exc
    if not isinstance(meta, dict):
        raise SidecarError("nội dung không phải object JSON")
    missing = [k for k in REQUIRED_SIDECAR_KEYS if k not in meta]
    if missing:
        raise SidecarError(f"thiếu trường {', '.join(missing)}")
    try:
        meta['_next_attempt_at'] = datetime.fromisoformat(str(meta['next_attempt_at']))
        meta['attempts'] = int(meta['attempts'])
    except (TypeError, ValueError) as exc:
        raise SidecarError(f"giá trị không hợp lệ: {exc}") from exc
    return meta


def write_sidecar(sidecar_path, meta):
    data = {k: v for k, v in meta.items() if not k.startswith('_')}
    atomic_write(sidecar_path, json.dumps(data, ensure_ascii=False, indent=2))


class RetryWorker(threading.Thread):
    def __init__(self, config, sender, registry, logger):
        super().__init__(daemon=True, name='RetryWorker')
        self.retry_folder = config['paths']['retry_queue_folder']
        self.processed_folder = config['paths']['processed_folder']
        self.failed_folder = config['paths']['failed_folder']
        self.scan_interval = config['retry']['scan_interval_sec']
        self.backoff_schedule = config['retry']['backoff_schedule_sec']
        self.max_attempts = config['retry']['max_attempts']
        self.sender = sender
        self.registry = registry
        self.logger = logger
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()

    def stop(self):
        self._stop_event.set()
        self._wake_event.set()

    def trigger_immediate_scan(self):
        """Web "Thử lại ngay": quét hàng đợi ngay, không chờ hết scan_interval."""
        self._wake_event.set()

    def run(self):
        while not self._stop_event.is_set():
            try:
                self._scan_once()
            except Exception:
                self.logger.exception("Lỗi không mong đợi trong retry worker")
            self._wake_event.wait(self.scan_interval)
            self._wake_event.clear()

    def _scan_once(self):
        if not os.path.isdir(self.retry_folder):
            return
        for name in sorted(os.listdir(self.retry_folder)):
            if self._stop_event.is_set():
                return
            if not name.endswith('.json'):
                continue
            sidecar_path = os.path.join(self.retry_folder, name)
            try:
                self._process_item(sidecar_path)
            except Exception:
                # Lỗi ở một mục không được làm dừng cả vòng quét
                self.logger.exception(f"Lỗi khi xử lý mục retry {sidecar_path}")

    def _process_item(self, sidecar_path):
        try:
            meta = read_sidecar(sidecar_path)
        except SidecarError as exc:
            self._quarantine(sidecar_path, str(exc))
            return

        if datetime.now() < meta['_next_attempt_at']:
            return

        dcm_path = meta['dicom_path']
        if not os.path.exists(dcm_path):
            self.logger.error(f"File DICOM trong hàng đợi retry bị thiếu, bỏ sidecar: {dcm_path}")
            os.remove(sidecar_path)
            return

        success, error = self.sender.send(dcm_path)
        if success:
            self.logger.info(f"Gửi lại thành công: {dcm_path}")
            if meta.get('file_hash'):
                self.registry.mark_processed(
                    meta['file_hash'], meta.get('original_filename', os.path.basename(dcm_path)),
                    meta.get('sop_instance_uid'),
                )
            self.registry.update_retrying_study(
                'SUCCESS', sop_instance_uid=meta.get('sop_instance_uid'), file_hash=meta.get('file_hash'),
            )
            move_to_folder(dcm_path, self.processed_folder)
            os.remove(sidecar_path)
            return

        meta['attempts'] += 1
        meta['last_error'] = error
        if meta['attempts'] >= self.max_attempts:
            self.logger.error(
                f"Vượt quá số lần thử lại tối đa ({self.max_attempts}), chuyển sang failed: {dcm_path} ({error})"
            )
            self.registry.update_retrying_study(
                'FAILED', sop_instance_uid=meta.get('sop_instance_uid'), file_hash=meta.get('file_hash'),
                last_error=error,
            )
            self._move_to_failed(dcm_path, sidecar_path)
            return

        idx = min(meta['attempts'] - 1, len(self.backoff_schedule) - 1)
        delay = self.backoff_schedule[idx]
        meta['next_attempt_at'] = (datetime.now() + timedelta(seconds=delay)).isoformat()
        write_sidecar(sidecar_path, meta)
        self.logger.warning(
            f"Gửi lại thất bại ({meta['attempts']}/{self.max_attempts}), thử lại sau {delay}s: {dcm_path} ({error})"
        )

    def _move_to_failed(self, dcm_path, sidecar_path):
        try:
            move_to_folder(dcm_path, self.failed_folder)
        except OSError as exc:
            self.logger.error(f"Không di chuyển được file vào failed: {dcm_path} ({exc})")
        os.remove(sidecar_path)

    def _quarantine(self, sidecar_path, reason):
        """Chuyển sidecar hỏng (và file .dcm cùng tên nếu có) vào retry/bad/ để người vận hành xem."""
        bad_folder = os.path.join(self.retry_folder, QUARANTINE_SUBFOLDER)
        self.logger.error(f"Sidecar retry hỏng ({reason}), cách ly vào {bad_folder}: {sidecar_path}")
        dcm_guess = os.path.splitext(sidecar_path)[0] + '.dcm'
        for path in (dcm_guess, sidecar_path):
            if os.path.exists(path):
                try:
                    move_to_folder(path, bad_folder)
                except OSError as exc:
                    self.logger.error(f"Không cách ly được {path}: {exc}")
