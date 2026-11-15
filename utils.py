"""Hàm hỗ trợ: đọc/validate config, logging, kiểm tra file ổn định,
trích xuất metadata từ tên file, và registry chống xử lý trùng lặp."""
import functools
import hashlib
import hmac
import logging
import logging.handlers
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
from datetime import datetime

import yaml
from werkzeug.security import check_password_hash, generate_password_hash


class ConfigError(Exception):
    pass


# Mọi thao tác đọc-sửa-ghi config.yaml (Web 8 luồng, bootstrap lúc khởi động) đi qua lock này:
# tránh mất cập nhật khi hai request cùng lưu, và tránh hai luồng cùng ghi đè file.
CONFIG_LOCK = threading.RLock()


def config_mutation(func):
    """Bọc hàm sửa cấu hình trong CONFIG_LOCK (RLock nên lồng nhau an toàn)."""
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        with CONFIG_LOCK:
            return func(*args, **kwargs)
    return wrapper


def atomic_write(path, data, encoding='utf-8', retries=5):
    """Ghi file nguyên tử: ghi file tạm cùng thư mục -> fsync -> os.replace.

    Mất điện / lỗi giữa chừng không bao giờ để lại file dở dang (config.yaml hỏng thì
    service không khởi động lại được). Trên Windows os.replace có thể tạm bị từ chối khi
    antivirus/indexer đang mở file đích -> thử lại vài lần."""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    payload = data.encode(encoding) if isinstance(data, str) else data
    fd, tmp_path = tempfile.mkstemp(prefix=f'.{os.path.basename(path)}.', suffix='.tmp', dir=directory)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(retries):
            try:
                os.replace(tmp_path, path)
                return
            except PermissionError:
                if attempt == retries - 1:
                    raise
                time.sleep(0.1 * (attempt + 1))
    except BaseException:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise


def move_to_folder(src_path, dest_folder, dest_name=None):
    """Chuyển file vào thư mục (tự tạo), không ghi đè file trùng tên. Trả về đường dẫn đích."""
    os.makedirs(dest_folder, exist_ok=True)
    dest_path = dedupe_destination(os.path.join(dest_folder, dest_name or os.path.basename(src_path)))
    shutil.move(src_path, dest_path)
    return dest_path


def normalize_person_name(value) -> str:
    """Tên DICOM 'NGUYEN^VAN_A' -> 'NGUYEN VAN A' (gộp khoảng trắng)."""
    return ' '.join(str(value or '').replace('^', ' ').replace('_', ' ').split())


REQUIRED_CONFIG_KEYS = {
    'pacs': ['ip', 'port', 'called_ae_title', 'calling_ae_title'],
    'watcher': ['watch_folders', 'stability_check_interval_sec', 'stability_check_count'],
    'paths': [
        'processed_folder', 'failed_folder', 'duplicates_folder',
        'dicom_staging_folder', 'retry_queue_folder', 'registry_db',
    ],
    'filename_pattern': ['regex', 'date_format'],
    'metadata': ['default_value', 'specific_character_set'],
    'retry': ['scan_interval_sec', 'backoff_schedule_sec', 'max_attempts'],
    'logging': ['log_folder', 'level', 'retention_days'],
}


def load_config(path):
    if not os.path.exists(path):
        raise ConfigError(f"Không tìm thấy file cấu hình: {path}")
    with open(path, 'r', encoding='utf-8') as f:
        config = yaml.safe_load(f)
    if not isinstance(config, dict):
        raise ConfigError("File cấu hình rỗng hoặc sai định dạng YAML")
    _validate_config(config)
    return config


def save_config(config, path):
    """Lưu dict cấu hình vào file YAML (validate trước, ghi nguyên tử, tuần tự hoá giữa các luồng)."""
    _validate_config(config)
    text = yaml.safe_dump(config, allow_unicode=True, sort_keys=False, default_flow_style=False)
    with CONFIG_LOCK:
        atomic_write(path, text)


def get_watch_folders_list(config):
    """Chuẩn hoá watch_folders thành danh sách dict: [{'path': ..., 'modality': ...}]"""
    raw_folders = config.get('watcher', {}).get('watch_folders', [])
    result = []
    default_modality = config.get('metadata', {}).get('modality', 'OT')
    for item in raw_folders:
        if isinstance(item, str):
            result.append({'path': item, 'modality': default_modality})
        elif isinstance(item, dict):
            p = item.get('path', '')
            m = item.get('modality', default_modality)
            if p:
                result.append({'path': p, 'modality': m})
    return result


def _validate_config(config):
    missing = []
    for section, keys in REQUIRED_CONFIG_KEYS.items():
        if section not in config:
            missing.append(section)
            continue
        for key in keys:
            if key not in config[section]:
                missing.append(f"{section}.{key}")

    if 'ris' not in config:
        missing.append('ris')
    elif 'enabled' not in config['ris']:
        missing.append('ris.enabled')
    elif config['ris']['enabled']:
        for key in ('ip', 'port', 'called_ae_title', 'calling_ae_title'):
            if key not in config['ris']:
                missing.append(f"ris.{key}")

    if missing:
        raise ConfigError("Thiếu tham số cấu hình bắt buộc: " + ", ".join(missing))

    folders = get_watch_folders_list(config)
    if not folders:
        raise ConfigError("watcher.watch_folders không được rỗng")

    # Cổng sai sẽ khiến service khởi động lại mà không mở được Web -> chặn ngay khi lưu
    try:
        web_port, sc_port = get_firewall_ports(config)
    except (TypeError, ValueError):
        raise ConfigError("web_ui.port / storage_commitment.listen_port phải là số")
    for name, port in (('web_ui.port', web_port), ('pacs.storage_commitment.listen_port', sc_port)):
        if port is not None and not 1 <= port <= 65535:
            raise ConfigError(f"{name} phải trong khoảng 1-65535")
    if sc_port is not None and sc_port == web_port:
        raise ConfigError("Cổng Web và cổng Storage Commitment không được trùng nhau")
    if not config['retry']['backoff_schedule_sec']:
        raise ConfigError("retry.backoff_schedule_sec không được rỗng")

    for ae_field in ('called_ae_title', 'calling_ae_title'):
        if len(config['pacs'].get(ae_field, '')) > 16:
            raise ConfigError(f"pacs.{ae_field} '{config['pacs'][ae_field]}' không được vượt quá 16 ký tự")
        if config['ris'].get('enabled', False) and len(config['ris'].get(ae_field, '')) > 16:
            raise ConfigError(f"ris.{ae_field} '{config['ris'][ae_field]}' không được vượt quá 16 ký tự")

    try:
        re.compile(config['filename_pattern']['regex'])
    except re.error as exc:
        raise ConfigError(f"filename_pattern.regex không hợp lệ: {exc}")

    _validate_his_config(config)


def _validate_his_config(config):
    """Các mục tích hợp HIS / đẩy HL7 là tuỳ chọn: chỉ kiểm tra khi được bật."""
    his = config.get('his') or {}
    modality_map = his.get('modality_map') or {}
    if not isinstance(modality_map, dict):
        raise ConfigError("his.modality_map phải là bảng {mã nhóm: modality}")
    for group, modality in modality_map.items():
        if not re.fullmatch(r'[A-Z0-9_]{0,16}', str(modality if modality is not None else '')):
            raise ConfigError(
                f"Modality '{modality}' của nhóm {group} không hợp lệ (chữ HOA/số, tối đa 16 ký tự, có thể để trống)"
            )
    if his.get('enabled'):
        missing = [f"his.{k}" for k in ('server', 'database', 'user') if not str(his.get(k) or '').strip()]
        if missing:
            raise ConfigError("Thiếu tham số cấu hình HIS: " + ", ".join(missing))
        for key in ('port', 'max_range_days', 'max_rows', 'login_timeout_sec', 'query_timeout_sec'):
            if key in his:
                try:
                    if int(his[key]) <= 0:
                        raise ValueError
                except (TypeError, ValueError):
                    raise ConfigError(f"his.{key} phải là số nguyên dương")
        if not isinstance(his.get('service_groups') or [], list):
            raise ConfigError("his.service_groups phải là danh sách mã nhóm dịch vụ")

    hl7 = config.get('pacs_hl7') or {}
    if hl7.get('enabled'):
        missing = [f"pacs_hl7.{k}" for k in ('ftp_host', 'ftp_user', 'ftp_folder') if not str(hl7.get(k) or '').strip()]
        if missing:
            raise ConfigError("Thiếu tham số cấu hình đẩy HL7: " + ", ".join(missing))
        if not his.get('enabled'):
            raise ConfigError("pacs_hl7 cần bật tích hợp HIS (his.enabled) để lấy dữ liệu chỉ định")
        try:
            start = int(hl7.get('message_id_start', 900000001))
        except (TypeError, ValueError):
            raise ConfigError("pacs_hl7.message_id_start phải là số nguyên")
        # PACS đọc MSH-10 như số nguyên 32-bit; chừa khoảng trống phía trên
        if not 1_000_000 <= start <= 2_000_000_000:
            raise ConfigError("pacs_hl7.message_id_start phải trong khoảng 1.000.000 - 2.000.000.000")
        for key in ('max_attempts', 'retry_interval_sec', 'ack_interval_sec', 'ack_window_hours', 'ftp_timeout_sec'):
            if key in hl7:
                try:
                    if int(hl7[key]) <= 0:
                        raise ValueError
                except (TypeError, ValueError):
                    raise ConfigError(f"pacs_hl7.{key} phải là số nguyên dương")
        inbox = str(hl7.get('ftp_folder') or '').rstrip('/')
        for key in ('ack_good_folder', 'ack_error_folder'):
            if hl7.get(key) and str(hl7[key]).rstrip('/') == inbox:
                raise ConfigError(f"pacs_hl7.{key} không được trùng thư mục nhận ftp_folder")


_STATS_CACHE_TTL_SEC = 10
_stats_cache = {'at': 0.0, 'key': None, 'value': None}
_stats_cache_lock = threading.Lock()


def get_system_stats(config):
    """Đếm số lượng file trong các thư mục chính.

    Dashboard gọi liên tục mà thư mục processed/ tăng không giới hạn, nên kết quả
    được cache ngắn hạn để không quét đĩa ở mỗi lần poll."""
    paths = config.get('paths', {})
    cache_key = tuple(sorted(paths.items()))
    with _stats_cache_lock:
        if _stats_cache['key'] == cache_key and time.monotonic() - _stats_cache['at'] < _STATS_CACHE_TTL_SEC:
            return dict(_stats_cache['value'])

    def _count_files(folder_path, ext=None):
        if not os.path.exists(folder_path):
            return 0
        count = 0
        for entry in os.scandir(folder_path):
            if entry.is_file():
                if ext is None or entry.name.lower().endswith(ext):
                    count += 1
        return count

    stats = {
        'processed_count': _count_files(paths.get('processed_folder', '')),
        'retry_count': _count_files(paths.get('retry_queue_folder', ''), ext='.dcm'),
        'failed_count': _count_files(paths.get('failed_folder', '')),
        'duplicates_count': _count_files(paths.get('duplicates_folder', '')),
    }
    with _stats_cache_lock:
        _stats_cache.update(at=time.monotonic(), key=cache_key, value=stats)
    return dict(stats)


def test_ris_connection(ris_config):
    """Thực hiện C-ECHO tới RIS Server để kiểm tra kết nối."""
    if not ris_config.get('enabled', False):
        return False, "RIS đang bị tắt (enabled: false)"
    from pynetdicom import AE
    from pynetdicom.sop_class import Verification
    ae = AE(ae_title=ris_config.get('calling_ae_title', 'DICOM_GATEWAY'))
    ae.add_requested_context(Verification)
    timeout = ris_config.get('connect_timeout_sec', 10)
    ae.acse_timeout = timeout
    ae.network_timeout = timeout
    ae.dimse_timeout = timeout
    try:
        assoc = ae.associate(
            ris_config['ip'],
            int(ris_config['port']),
            ae_title=ris_config['called_ae_title']
        )
        if assoc.is_established:
            status = assoc.send_c_echo()
            assoc.release()
            if status and status.Status == 0:
                return True, "Kết nối C-ECHO RIS thành công"
            return False, f"C-ECHO RIS thất bại với status code: {hex(status.Status) if status else 'None'}"
        return False, "Không thể kết nối đến RIS Server (Association rejected/timed out)"
    except Exception as exc:
        return False, f"Lỗi kết nối RIS: {exc}"



def setup_logging(config):
    log_cfg = config['logging']
    os.makedirs(log_cfg['log_folder'], exist_ok=True)
    log_path = os.path.join(log_cfg['log_folder'], 'gateway.log')

    logger = logging.getLogger('dicom_gateway')
    logger.setLevel(getattr(logging, log_cfg.get('level', 'INFO').upper(), logging.INFO))
    logger.handlers.clear()
    logger.propagate = False

    file_handler = logging.handlers.TimedRotatingFileHandler(
        log_path, when='midnight', backupCount=log_cfg.get('retention_days', 90), encoding='utf-8'
    )
    formatter = logging.Formatter('%(asctime)s [%(levelname)s] %(message)s')
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    return logger


def wait_for_stable_file(path, interval_sec, required_stable_checks, timeout_sec=300):
    """Chờ tới khi kích thước file không đổi qua `required_stable_checks` lần đo
    liên tiếp, nghĩa là thiết bị đã ghi xong. Trả về False nếu file biến mất
    hoặc không ổn định trước khi hết timeout."""
    stable_count = 0
    last_size = -1
    start = time.monotonic()
    while time.monotonic() - start < timeout_sec:
        if not os.path.exists(path):
            return False
        try:
            size = os.path.getsize(path)
        except OSError:
            stable_count = 0
            time.sleep(interval_sec)
            continue
        if size == last_size and size > 0:
            stable_count += 1
            if stable_count >= required_stable_checks:
                return True
        else:
            stable_count = 0
        last_size = size
        time.sleep(interval_sec)
    return False


def extract_metadata_from_filename(filename, pattern_config, default_value):
    """Trích metadata từ tên file theo regex cấu hình. Nếu không khớp regex chính,
    sử dụng cơ chế phân tích dự phòng theo ký tự phân cách (-/_) để cố gắng
    lấy PatientID, giúp tra cứu RIS Worklist chính xác thay vì dùng 'UNKNOWN'."""
    warnings = []
    name_without_ext = os.path.splitext(filename)[0]
    regex = pattern_config['regex']
    date_format = pattern_config['date_format']

    match = re.match(regex, name_without_ext)
    groups = match.groupdict() if match else {}
    if not match:
        warnings.append("Tên file không khớp mẫu quy định, dùng phân tích dự phòng")
        parts = [p.strip() for p in re.split(r'[-_]', name_without_ext) if p.strip()]
        if len(parts) >= 1 and any(c.isdigit() for c in parts[0]):
            groups['patient_id'] = parts[0]
            remaining = parts[1:]
            # Lấy phần đầu tiên KHÔNG phải toàn số làm PatientName — bỏ qua các mã
            # số xen giữa (VD năm sinh/mã nội bộ '1961' trong
            # '2200857_1961_Tieu Thi Van Ha_...').
            name_part = next((p for p in remaining if not p.isdigit()), None)
            if name_part:
                groups['patient_name'] = name_part
            # Chỉ nhận StudyDate nếu CHỈ CÓ ĐÚNG MỘT chuỗi 8 số trong tên file. Nếu
            # có nhiều hơn 1 (không rõ cái nào là ngày chỉ định thật, ví dụ tên file
            # có cả ngày chỉ định lẫn ngày xuất file), để trống thay vì đoán sai —
            # build_dicom_from_file sẽ tự dùng ngày hôm nay, an toàn hơn nhiều so
            # với gán nhầm StudyDate khiến ca khám "biến mất" trên PACS do lệch bộ lọc.
            date_candidates = [p for p in remaining if re.match(r'^\d{8}$', p)]
            if len(date_candidates) == 1:
                groups['study_date'] = date_candidates[0]
            elif len(date_candidates) > 1:
                warnings.append(
                    f"Tên file có nhiều chuỗi ngày mơ hồ {date_candidates}, "
                    f"không thể xác định StudyDate chắc chắn — để trống, dùng ngày hôm nay"
                )

    patient_id = groups.get('patient_id') or default_value
    if not groups.get('patient_id'):
        warnings.append("Không trích xuất được PatientID từ tên file")

    patient_name = groups.get('patient_name') or default_value
    if not groups.get('patient_name'):
        warnings.append("Không trích xuất được PatientName từ tên file")
    else:
        patient_name = normalize_person_name(patient_name)

    raw_date = groups.get('study_date')
    study_date = ''
    if raw_date:
        try:
            parsed = datetime.strptime(raw_date, date_format)
            study_date = parsed.strftime('%Y%m%d')
        except ValueError:
            warnings.append(f"StudyDate '{raw_date}' không đúng định dạng {date_format}, để trống")
    else:
        warnings.append("Không trích xuất được StudyDate từ tên file, để trống")

    metadata = {
        'patient_id': patient_id,
        'patient_name': patient_name,
        'study_date': study_date,
        'accession_number': default_value,
        'default_value': default_value,
    }
    return metadata, warnings


def merge_ris_metadata(metadata, ris_data):
    """Ghi đè metadata trích từ tên file bằng dữ liệu tra cứu được từ RIS
    (PatientName, PatientBirthDate, PatientSex, AccessionNumber, StudyInstanceUID, StudyDescription),
    vì RIS là nguồn thông tin hành chính đáng tin cậy hơn tên file. Chỉ ghi đè các
    trường RIS thực sự trả về giá trị; giữ nguyên phần còn lại nếu RIS
    không có hoặc không tìm thấy bệnh nhân."""
    if not ris_data:
        return metadata
    merged = dict(metadata)
    for key in ('patient_name', 'patient_birth_date', 'patient_sex', 'accession_number', 'study_instance_uid', 'study_description'):
        value = ris_data.get(key)
        if value:
            if key == 'patient_name':
                value = normalize_person_name(value)
            merged[key] = value
    return merged


def compute_file_hash(path, chunk_size=65536):
    hasher = hashlib.sha256()
    with open(path, 'rb') as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def dedupe_destination(dest_path):
    """Nếu dest_path đã tồn tại, sinh tên mới không trùng (thêm hậu tố _1, _2...)."""
    if not os.path.exists(dest_path):
        return dest_path
    base, ext = os.path.splitext(dest_path)
    counter = 1
    while True:
        candidate = f"{base}_{counter}{ext}"
        if not os.path.exists(candidate):
            return candidate
        counter += 1


class ProcessedRegistry:
    """Registry SQLite chống gửi trùng & quản lý nhật ký lịch sử ca chụp."""

    def __init__(self, db_path):
        os.makedirs(os.path.dirname(db_path) or '.', exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._init_schema()

    def _init_schema(self):
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS processed_files (
                    file_hash TEXT PRIMARY KEY,
                    original_filename TEXT NOT NULL,
                    sop_instance_uid TEXT,
                    processed_at TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS studies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_hash TEXT,
                    filename TEXT NOT NULL,
                    patient_id TEXT,
                    patient_name TEXT,
                    study_date TEXT,
                    accession_number TEXT,
                    study_description TEXT,
                    modality TEXT,
                    sop_instance_uid TEXT,
                    status TEXT NOT NULL,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            # Index cho các truy vấn Dashboard (đối soát Worklist, thống kê theo ngày, lọc trạng thái)
            # — tránh quét toàn bảng khi lịch sử ca chụp lên hàng trăm nghìn dòng.
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_studies_accession ON studies(accession_number, status)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_studies_status ON studies(status)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_studies_study_date ON studies(study_date)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_studies_created_at ON studies(created_at)")
            # RetryWorker cập nhật lại trạng thái ca RETRYING theo SOPInstanceUID
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_studies_sop ON studies(sop_instance_uid)")
            # WAL: ghi không chặn đọc, ít fsync hơn, vẫn an toàn khi mất điện
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.commit()

    def is_processed(self, file_hash):
        with self._lock:
            cur = self._conn.execute(
                "SELECT 1 FROM processed_files WHERE file_hash = ?", (file_hash,)
            )
            return cur.fetchone() is not None

    def mark_processed(self, file_hash, original_filename, sop_instance_uid):
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO processed_files "
                "(file_hash, original_filename, sop_instance_uid, processed_at) VALUES (?, ?, ?, ?)",
                (file_hash, original_filename, sop_instance_uid, datetime.now().isoformat()),
            )
            self._conn.commit()

    def record_study(self, filename, metadata, status, sop_instance_uid=None, file_hash=None, last_error=None):
        now = datetime.now().isoformat()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO studies 
                (file_hash, filename, patient_id, patient_name, study_date, accession_number, study_description, modality, sop_instance_uid, status, last_error, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    file_hash,
                    filename,
                    metadata.get('patient_id', ''),
                    metadata.get('patient_name', ''),
                    metadata.get('study_date', ''),
                    metadata.get('accession_number', ''),
                    metadata.get('study_description', ''),
                    metadata.get('modality', ''),
                    sop_instance_uid,
                    status,
                    last_error,
                    now,
                    now,
                ),
            )
            self._conn.commit()

    def update_retrying_study(self, status, sop_instance_uid=None, file_hash=None, last_error=None):
        """Chuyển ca đang RETRYING sang trạng thái cuối (SUCCESS/FAILED) sau khi gửi lại.

        Khớp theo SOPInstanceUID (duy nhất mỗi file DICOM); thiếu thì theo file_hash.
        Trả về số dòng được cập nhật."""
        if sop_instance_uid:
            where, key = "sop_instance_uid = ?", sop_instance_uid
        elif file_hash:
            where, key = "file_hash = ?", file_hash
        else:
            return 0
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE studies SET status = ?, last_error = ?, updated_at = ? WHERE status = 'RETRYING' AND {where}",
                (status, last_error, datetime.now().isoformat(), key),
            )
            self._conn.commit()
            return cur.rowcount

    def get_studies(self, status_filter=None, search_keyword=None, limit=100):
        with self._lock:
            sql = "SELECT * FROM studies WHERE 1=1"
            params = []
            if status_filter and status_filter != 'ALL':
                sql += " AND status = ?"
                params.append(status_filter)
            if search_keyword:
                kw = f"%{search_keyword}%"
                sql += " AND (patient_id LIKE ? OR patient_name LIKE ? OR accession_number LIKE ? OR filename LIKE ?)"
                params.extend([kw, kw, kw, kw])
            sql += " ORDER BY id DESC LIMIT ?"
            params.append(limit)

            cur = self._conn.execute(sql, params)
            rows = cur.fetchall()
            return [dict(row) for row in rows]

    def get_completed_accessions(self, accessions=None, date_str=None):
        """Trả về dict map accession_number -> thông tin ca chụp thành công (status='SUCCESS').
        Dùng để đối soát với RIS Worklist và ẩn/phân loại các ca đã thực hiện đẩy PACS."""
        with self._lock:
            sql = """
                SELECT accession_number, patient_id, patient_name, study_date, modality, sop_instance_uid, created_at 
                FROM studies 
                WHERE status = 'SUCCESS' AND accession_number IS NOT NULL AND TRIM(accession_number) != ''
            """
            params = []
            if accessions:
                clean_accs = [str(a).strip() for a in accessions if a and str(a).strip()]
                if not clean_accs:
                    return {}
                placeholders = ','.join(['?'] * len(clean_accs))
                sql += f" AND accession_number IN ({placeholders})"
                params.extend(clean_accs)
            elif date_str:
                clean_date = str(date_str).replace('-', '').strip()
                sql += " AND (study_date = ? OR created_at LIKE ?)"
                params.extend([clean_date, f"{date_str}%"])

            sql += " ORDER BY id DESC"
            cur = self._conn.execute(sql, params)
            rows = cur.fetchall()
            completed_map = {}
            for r in rows:
                acc = str(r['accession_number']).strip()
                if acc and acc not in completed_map:
                    completed_map[acc] = dict(r)
            return completed_map

    def get_modality_stats(self, date_str=None):
        """Tổng hợp thống kê theo từng Modality (tổng ca, thành công, retry, lỗi, lần hoạt động cuối)."""
        if not date_str:
            today_date = datetime.now().strftime('%Y%m%d')
            today_iso = datetime.now().strftime('%Y-%m-%d')
        else:
            clean_date = re.sub(r'\D', '', str(date_str))
            today_date = clean_date if len(clean_date) == 8 else date_str
            today_iso = f"{clean_date[:4]}-{clean_date[4:6]}-{clean_date[6:8]}" if len(clean_date) == 8 else date_str

        with self._lock:
            # Lấy thống kê hôm nay
            sql_today = """
                SELECT 
                    COALESCE(NULLIF(UPPER(TRIM(modality)), ''), 'OT') as mod_code,
                    status,
                    COUNT(*) as count,
                    MAX(created_at) as last_seen
                FROM studies
                WHERE study_date = ? OR created_at LIKE ?
                GROUP BY mod_code, status
            """
            cur = self._conn.execute(sql_today, (today_date, f"{today_iso}%"))
            rows_today = cur.fetchall()

            # Lấy thống kê toàn thời gian (All-Time)
            sql_all = """
                SELECT 
                    COALESCE(NULLIF(UPPER(TRIM(modality)), ''), 'OT') as mod_code,
                    status,
                    COUNT(*) as count,
                    MAX(created_at) as last_seen
                FROM studies
                GROUP BY mod_code, status
            """
            cur = self._conn.execute(sql_all)
            rows_all = cur.fetchall()

            # Lấy ca chụp gần nhất của từng modality
            sql_recent = """
                SELECT 
                    s1.id, s1.modality, s1.patient_id, s1.patient_name, s1.accession_number,
                    s1.study_description, s1.status, s1.created_at
                FROM studies s1
                INNER JOIN (
                    SELECT COALESCE(NULLIF(UPPER(TRIM(modality)), ''), 'OT') as mod_code, MAX(id) as max_id
                    FROM studies
                    GROUP BY mod_code
                ) s2 ON s1.id = s2.max_id
            """
            cur = self._conn.execute(sql_recent)
            rows_recent = cur.fetchall()

            stats = {}

            def _get_entry(code):
                if code not in stats:
                    stats[code] = {
                        'modality': code,
                        'today': {'total': 0, 'success': 0, 'retrying': 0, 'failed': 0, 'duplicate': 0},
                        'all_time': {'total': 0, 'success': 0, 'retrying': 0, 'failed': 0, 'duplicate': 0},
                        'last_activity': None,
                        'last_patient': None,
                    }
                return stats[code]

            for bucket, rows in (('today', rows_today), ('all_time', rows_all)):
                for r in rows:
                    entry = _get_entry(r['mod_code'])
                    counters = entry[bucket]
                    counters['total'] += r['count']
                    status_key = str(r['status']).lower()
                    if status_key in counters and status_key != 'total':
                        counters[status_key] += r['count']
                    if r['last_seen'] and (not entry['last_activity'] or r['last_seen'] > entry['last_activity']):
                        entry['last_activity'] = r['last_seen']

            for r in rows_recent:
                code = (r['modality'] or 'OT').strip().upper() or 'OT'
                entry = _get_entry(code)
                entry['last_patient'] = {
                    'patient_id': r['patient_id'],
                    'patient_name': r['patient_name'],
                    'accession_number': r['accession_number'],
                    'study_description': r['study_description'],
                    'status': r['status'],
                    'created_at': r['created_at'],
                }

            return stats

    def close(self):
        with self._lock:
            self._conn.close()


FIREWALL_RULE_WEB = 'TTSG DICOM Gateway Web UI'
FIREWALL_RULE_SC = 'TTSG DICOM Storage Commitment'

# Các mục cấu hình mà tiến trình nền (watcher, retry, RIS, listener, web server) chỉ đọc
# lúc khởi động — đổi các mục này phải khởi động lại service mới có hiệu lực đồng bộ.
RESTART_REQUIRED_SECTIONS = ('pacs', 'ris', 'watcher', 'paths', 'retry', 'web_ui',
                             'logging', 'filename_pattern', 'metadata')


def config_changes_require_restart(old_config: dict, new_config: dict) -> list[str]:
    """Trả về danh sách mục cấu hình đã đổi cần khởi động lại service."""
    return [s for s in RESTART_REQUIRED_SECTIONS if (old_config or {}).get(s) != (new_config or {}).get(s)]


def get_firewall_ports(config: dict) -> tuple[int, int | None]:
    """Port Web UI và port Storage Commitment (None nếu tắt) theo cấu hình."""
    web_port = int(config.get('web_ui', {}).get('port', 5000))
    sc_cfg = (config.get('pacs', {}) or {}).get('storage_commitment', {}) or {}
    sc_port = int(sc_cfg.get('listen_port', 105)) if sc_cfg.get('enabled') else None
    return web_port, sc_port


def configure_firewall(config: dict, logger=None) -> bool:
    """Đồng bộ Windows Firewall theo port trong config.yaml (xóa rule cũ, mở port hiện tại).

    Cần quyền Administrator/LocalSystem (service WinSW chạy bằng LocalSystem)."""
    if os.name != 'nt':
        return False
    web_port, sc_port = get_firewall_ports(config)
    commands = [
        ['netsh', 'advfirewall', 'firewall', 'delete', 'rule', f'name={FIREWALL_RULE_WEB}'],
        ['netsh', 'advfirewall', 'firewall', 'delete', 'rule', f'name={FIREWALL_RULE_SC}'],
        ['netsh', 'advfirewall', 'firewall', 'add', 'rule', f'name={FIREWALL_RULE_WEB}',
         'dir=in', 'action=allow', 'protocol=TCP', f'localport={web_port}'],
    ]
    if sc_port:
        commands.append(['netsh', 'advfirewall', 'firewall', 'add', 'rule', f'name={FIREWALL_RULE_SC}',
                         'dir=in', 'action=allow', 'protocol=TCP', f'localport={sc_port}'])
    ok = True
    for i, cmd in enumerate(commands):
        res = subprocess.run(cmd, capture_output=True, timeout=15,
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if i >= 2 and res.returncode != 0:  # lỗi "rule không tồn tại" khi xóa là bình thường
            ok = False
    if logger:
        if ok:
            logger.info(f"Windows Firewall: đã mở TCP {web_port} (Web)" + (f", {sc_port} (Storage Commitment)" if sc_port else ""))
        else:
            logger.warning("Không cấu hình được Windows Firewall (cần quyền Administrator). Hãy chạy service_install.bat bằng quyền Admin.")
    return ok


MIN_PASSWORD_LENGTH = 6
INITIAL_ADMIN_PASSWORD_FILE = 'initial_admin_password.txt'


@config_mutation
def ensure_bootstrap_admin(config: dict, config_path: str, data_dir: str, logger=None) -> str | None:
    """Lần chạy đầu tại site mới (auth bật nhưng chưa có tài khoản nào): tạo tài khoản 'admin'
    với mật khẩu ngẫu nhiên riêng cho từng máy, ghi vào data/initial_admin_password.txt.

    Tránh việc bộ cài mang theo mật khẩu mẫu giống nhau ở mọi bệnh viện. Trả về mật khẩu nếu vừa tạo."""
    auth = config.get('auth')
    if not isinstance(auth, dict) or not auth.get('enabled', True) or auth.get('users'):
        return None

    password = secrets.token_urlsafe(9)
    auth['users'] = [{
        'username': 'admin',
        'password_hash': hash_password(password),
        'full_name': 'Quản Trị Viên Hệ Thống',
        'department': 'Công nghệ thông tin',
        'role': 'ADMIN',
        'allowed_modalities': ['*'],
    }]
    save_config(config, config_path)

    os.makedirs(data_dir, exist_ok=True)
    pwd_file = os.path.join(data_dir, INITIAL_ADMIN_PASSWORD_FILE)
    with open(pwd_file, 'w', encoding='utf-8') as f:
        f.write(
            "TTSG DICOM Gateway - Mat khau quan tri ban dau\n"
            f"Tai khoan: admin\nMat khau : {password}\n\n"
            "Dang nhap http://localhost:5000 va DOI MAT KHAU NGAY. File nay tu xoa sau khi doi mat khau.\n"
        )
    if logger:
        logger.warning(f"Đã tạo tài khoản quản trị ban đầu 'admin'. Mật khẩu lưu tại: {os.path.abspath(pwd_file)}")
    return password


def remove_initial_admin_password_file(data_dir: str):
    """Xóa file mật khẩu ban đầu khi admin đã đổi mật khẩu."""
    try:
        os.remove(os.path.join(data_dir, INITIAL_ADMIN_PASSWORD_FILE))
    except FileNotFoundError:
        pass


def hash_password(password: str) -> str:
    """Tạo chuỗi băm mật khẩu an toàn."""
    return generate_password_hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Kiểm tra mật khẩu nhập vào khớp với password_hash."""
    if not password_hash or not password:
        return False
    return check_password_hash(password_hash, password)


def get_auth_config(config: dict) -> dict:
    """Lấy cấu hình auth, tự khởi tạo nếu chưa có."""
    if not config:
        return {'enabled': False, 'users': []}
    return config.get('auth', {'enabled': False, 'users': []})


def get_user_by_username(config: dict, username: str) -> dict | None:
    """Tìm thông tin tài khoản theo username."""
    auth = get_auth_config(config)
    users = auth.get('users', [])
    for u in users:
        if u.get('username', '').lower() == (username or '').strip().lower():
            return u
    return None


def authenticate_user(config: dict, username: str, password: str) -> dict | None:
    """Xác thực tài khoản và mật khẩu, trả về thông tin an toàn (bỏ hash)."""
    user = get_user_by_username(config, username)
    if not user:
        return None
    if not verify_password(password, user.get('password_hash', '')):
        return None
    return {
        'username': user.get('username'),
        'full_name': user.get('full_name', user.get('username')),
        'department': user.get('department', ''),
        'role': user.get('role', 'TECHNICIAN'),
        'allowed_modalities': user.get('allowed_modalities', []),
    }


def list_users(config: dict) -> list[dict]:
    """Trả về danh sách tất cả người dùng (không bao gồm password_hash)."""
    auth = get_auth_config(config)
    users = auth.get('users', [])
    clean_list = []
    for u in users:
        clean_list.append({
            'username': u.get('username'),
            'full_name': u.get('full_name', ''),
            'department': u.get('department', ''),
            'role': u.get('role', 'TECHNICIAN'),
            'allowed_modalities': u.get('allowed_modalities', []),
        })
    return clean_list


@config_mutation
def update_user_password(config: dict, config_path: str, username: str, new_password: str) -> bool:
    """Cập nhật mật khẩu mới cho tài khoản."""
    user = get_user_by_username(config, username)
    if not user:
        return False
    user['password_hash'] = hash_password(new_password)
    save_config(config, config_path)
    return True


@config_mutation
def upsert_user(config: dict, config_path: str, user_data: dict) -> dict:
    """Thêm mới hoặc cập nhật thông tin tài khoản."""
    if 'auth' not in config:
        config['auth'] = {'enabled': True, 'users': []}
    if 'users' not in config['auth']:
        config['auth']['users'] = []

    username = (user_data.get('username') or '').strip()
    if not username:
        raise ValueError("Tên đăng nhập (username) không được để trống")

    existing = get_user_by_username(config, username)
    if existing:
        if user_data.get('full_name') is not None:
            existing['full_name'] = user_data['full_name']
        if user_data.get('department') is not None:
            existing['department'] = user_data['department']
        if user_data.get('role') is not None:
            existing['role'] = user_data['role']
        if user_data.get('allowed_modalities') is not None:
            existing['allowed_modalities'] = user_data['allowed_modalities']
        if user_data.get('password'):
            if len(user_data['password']) < MIN_PASSWORD_LENGTH:
                raise ValueError(f"Mật khẩu phải có tối thiểu {MIN_PASSWORD_LENGTH} ký tự")
            existing['password_hash'] = hash_password(user_data['password'])
    else:
        password = user_data.get('password') or ''
        if len(password) < MIN_PASSWORD_LENGTH:
            raise ValueError(f"Tài khoản mới bắt buộc có mật khẩu tối thiểu {MIN_PASSWORD_LENGTH} ký tự")
        new_u = {
            'username': username,
            'password_hash': hash_password(password),
            'full_name': user_data.get('full_name', username),
            'department': user_data.get('department', ''),
            'role': user_data.get('role', 'TECHNICIAN'),
            'allowed_modalities': user_data.get('allowed_modalities', []),
        }
        config['auth']['users'].append(new_u)

    save_config(config, config_path)
    return get_user_by_username(config, username)


@config_mutation
def delete_user(config: dict, config_path: str, username: str) -> bool:
    """Xóa tài khoản khỏi danh sách (chặn xóa tài khoản admin cuối cùng)."""
    auth = get_auth_config(config)
    users = auth.get('users', [])
    target = None
    admin_count = 0
    for u in users:
        if u.get('role') == 'ADMIN':
            admin_count += 1
        if u.get('username', '').lower() == (username or '').strip().lower():
            target = u

    if not target:
        return False
    if target.get('role') == 'ADMIN' and admin_count <= 1:
        raise ValueError("Không thể xóa tài khoản Admin duy nhất của hệ thống")

    users.remove(target)
    save_config(config, config_path)
    return True


DEFAULT_STATIONS = [
    {
        'id': 'US_01',
        'name': 'Phòng Siêu âm 01 (Tổng quát)',
        'department': 'Khoa Chẩn đoán hình ảnh',
        'allowed_modalities': ['US'],
        'default_modality': 'US',
        'icon': '🩺',
    },
    {
        'id': 'US_02',
        'name': 'Phòng Siêu âm 02 (Tim mạch & Mạch máu)',
        'department': 'Khoa Chẩn đoán hình ảnh',
        'allowed_modalities': ['US'],
        'default_modality': 'US',
        'icon': '❤️',
    },
    {
        'id': 'ES_01',
        'name': 'Phòng Nội soi Tiêu hóa',
        'department': 'Khoa Thăm dò chức năng',
        'allowed_modalities': ['ES'],
        'default_modality': 'ES',
        'icon': '🔬',
    },
    {
        'id': 'ECG_EEG',
        'name': 'Phòng Điện tâm đồ & Thần kinh (ECG/EEG/EMG)',
        'department': 'Khoa Thăm dò chức năng',
        'allowed_modalities': ['ECG', 'EEG', 'EMG'],
        'default_modality': 'ECG',
        'icon': '⚡',
    },
    {
        'id': 'BD_01',
        'name': 'Phòng Đo loãng xương (DEXA)',
        'department': 'Khoa Chẩn đoán hình ảnh',
        'allowed_modalities': ['BD'],
        'default_modality': 'BD',
        'icon': '🦴',
    },
    {
        'id': 'PFT_01',
        'name': 'Phòng Đo chức năng hô hấp',
        'department': 'Khoa Thăm dò chức năng',
        'allowed_modalities': ['PFT', 'DOC'],
        'default_modality': 'PFT',
        'icon': '💨',
    },
    {
        'id': 'XRAY_01',
        'name': 'Phòng X-quang Kỹ thuật số (DR/CR)',
        'department': 'Khoa Chẩn đoán hình ảnh',
        'allowed_modalities': ['DR', 'CR'],
        'default_modality': 'DR',
        'icon': '📷',
    },
]


def get_stations_config(config: dict) -> list[dict]:
    """Lấy danh sách các trạm thực hiện từ config, khởi tạo mặc định nếu chưa có."""
    if not config:
        return [dict(st) for st in DEFAULT_STATIONS]
    if 'stations' not in config or not isinstance(config['stations'], list) or len(config['stations']) == 0:
        config['stations'] = [dict(st) for st in DEFAULT_STATIONS]
    return config['stations']


def list_stations(config: dict, include_api_key: bool = False) -> list[dict]:
    """Trả về danh sách trạm thực hiện chuẩn hóa.

    Danh sách công khai (màn hình đăng nhập) KHÔNG BAO GIỜ chứa api_key; chỉ trang
    quản trị mới truyền include_api_key=True."""
    stations = get_stations_config(config)
    result = []
    for s in stations:
        item = {
            'id': s.get('id', ''),
            'name': s.get('name', ''),
            'department': s.get('department', ''),
            'allowed_modalities': s.get('allowed_modalities', []),
            'default_modality': s.get('default_modality', ''),
            'icon': s.get('icon', '🏢'),
        }
        if include_api_key:
            item['api_key'] = s.get('api_key') or ''
        result.append(item)
    return result


@config_mutation
def generate_station_api_key(config: dict, config_path: str, station_id: str) -> str:
    """Sinh (hoặc sinh lại, vô hiệu khóa cũ) mã kết nối Client Agent cho một trạm."""
    station = get_station_by_id(config, station_id)
    if not station:
        raise ValueError(f"Không tìm thấy nơi thực hiện [{station_id}]")
    station['api_key'] = 'ttsg_' + secrets.token_urlsafe(24)
    save_config(config, config_path)
    return station['api_key']


def get_station_by_api_key(config: dict, api_key: str) -> dict | None:
    """Tìm trạm theo mã kết nối Client Agent (so sánh hằng thời gian)."""
    key = (api_key or '').strip()
    if len(key) < 16:
        return None
    for s in get_stations_config(config):
        st_key = s.get('api_key') or ''
        if st_key and hmac.compare_digest(st_key.encode('utf-8'), key.encode('utf-8')):
            return s
    return None


def get_station_by_id(config: dict, station_id: str) -> dict | None:
    """Tìm thông tin trạm thực hiện theo ID."""
    stations = get_stations_config(config)
    clean_id = (station_id or '').strip().upper()
    for s in stations:
        if s.get('id', '').strip().upper() == clean_id:
            return s
    return None


@config_mutation
def upsert_station(config: dict, config_path: str, station_data: dict) -> dict:
    """Thêm mới hoặc cập nhật thông tin trạm thực hiện."""
    stations = get_stations_config(config)
    st_id = (station_data.get('id') or '').strip().upper()
    if not st_id:
        raise ValueError("Mã nơi thực hiện (id) không được để trống")

    st_name = (station_data.get('name') or '').strip()
    if not st_name:
        raise ValueError("Tên nơi thực hiện (name) không được để trống")

    existing = get_station_by_id(config, st_id)
    if existing:
        existing['name'] = st_name
        if station_data.get('department') is not None:
            existing['department'] = station_data['department']
        if station_data.get('allowed_modalities') is not None:
            existing['allowed_modalities'] = station_data['allowed_modalities']
        if station_data.get('default_modality') is not None:
            existing['default_modality'] = station_data['default_modality']
        if station_data.get('icon') is not None:
            existing['icon'] = station_data['icon']
    else:
        new_st = {
            'id': st_id,
            'name': st_name,
            'department': station_data.get('department', 'Khoa Thăm dò chức năng'),
            'allowed_modalities': station_data.get('allowed_modalities', ['OT']),
            'default_modality': station_data.get('default_modality', station_data.get('allowed_modalities', ['OT'])[0] if station_data.get('allowed_modalities') else 'OT'),
            'icon': station_data.get('icon', '🏢'),
        }
        stations.append(new_st)

    save_config(config, config_path)
    return get_station_by_id(config, st_id)


@config_mutation
def delete_station(config: dict, config_path: str, station_id: str) -> bool:
    """Xóa trạm thực hiện khỏi danh sách."""
    stations = get_stations_config(config)
    target = get_station_by_id(config, station_id)
    if not target:
        return False
    if len(stations) <= 1:
        raise ValueError("Không thể xóa nơi thực hiện duy nhất còn lại trong hệ thống")

    stations.remove(target)
    save_config(config, config_path)
    return True


def get_or_create_secret_key(data_dir: str = './data', explicit_key: str = None) -> str:
    """Lấy secret_key từ tham số hoặc tự sinh khóa ngẫu nhiên 32-bytes an toàn."""
    if explicit_key and str(explicit_key).strip() and explicit_key != 'TTSG_DICOM_GATEWAY_SUPER_SECRET_KEY_2026':
        return str(explicit_key).strip()

    os.makedirs(data_dir, exist_ok=True)
    key_file = os.path.join(data_dir, '.secret_key')
    if os.path.exists(key_file):
        try:
            with open(key_file, 'r', encoding='utf-8') as f:
                k = f.read().strip()
                if len(k) >= 32:
                    return k
        except Exception:
            pass

    new_key = secrets.token_hex(32)
    try:
        with open(key_file, 'w', encoding='utf-8') as f:
            f.write(new_key)
    except Exception:
        pass
    return new_key



