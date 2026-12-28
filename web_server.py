"""Web Control Panel REST API Server cho DICOM Gateway Service.

Cung cấp giao diện Web và REST API quản lý cấu hình, kiểm tra kết nối C-ECHO PACS/RIS,
xem thống kê, nhật ký log thời gian thực và theo dõi hoạt động của hệ thống.
"""
import ftplib
import os
import re
import sys
import threading
import time
from collections import deque
from datetime import timedelta
from functools import wraps
from urllib.parse import unquote

from flask import (
    Flask,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from pydicom.uid import generate_uid

import patch_builder
from dicom_builder import DicomBuildError, build_dicom_from_file, generate_deterministic_uid
from dicom_sender import DicomSender
from his_client import (
    COMMON_MODALITIES,
    DEFAULT_MODALITY_MAP,
    SUGGESTED_MODALITY_MAP,
    HisClient,
    HisError,
    HisInputError,
)
from hl7_builder import parse_segments
from hl7_push_store import STATUSES as HL7_PUSH_STATUSES
from hl7_push_store import Hl7PushStore
from license_manager import LicenseManager
from pacs_hl7_service import Hl7PushError, Hl7PushService
from pacs_query import PacsQuery, PacsQueryError, dataset_to_jpeg
from secret_store import (
    MASK,
    SecretError,
    data_dir_for,
    decrypt_secret,
    masked_config,
    protect_config_secrets,
    restore_masked_secrets,
)
from utils import (
    CONFIG_LOCK,
    MIN_PASSWORD_LENGTH,
    ConfigError,
    authenticate_user,
    config_changes_require_restart,
    dedupe_destination,
    delete_station,
    delete_user,
    extract_metadata_from_filename,
    generate_station_api_key,
    get_auth_config,
    get_or_create_secret_key,
    get_station_by_api_key,
    get_station_by_id,
    get_system_stats,
    get_user_by_username,
    get_watch_folders_list,
    list_stations,
    list_users,
    move_to_folder,
    remove_initial_admin_password_file,
    save_config,
    test_ris_connection,
    update_user_password,
    upsert_station,
    upsert_user,
)
from worklist_client import WorklistClient

if getattr(sys, 'frozen', False):
    _base_dir = getattr(sys, '_MEIPASS', os.path.dirname(sys.executable))
else:
    _base_dir = os.path.dirname(os.path.abspath(__file__))

_template_dir = os.path.join(_base_dir, 'templates')
_static_dir = os.path.join(_base_dir, 'static')

app = Flask(__name__, template_folder=_template_dir, static_folder=_static_dir)
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'

# Global references set by main.py
app_config = None
config_path = None
retry_worker_ref = None
logger_ref = None
start_time = None
registry_ref = None
license_manager_ref = None
push_service_ref = None


class AuthRateLimiter:
    """Kiểm soát tần suất đăng nhập và khóa tài khoản khi bị dò mật khẩu (Brute-Force Protection)."""

    def __init__(self, max_attempts: int = 5, lockout_seconds: int = 300):
        self.max_attempts = max_attempts
        self.lockout_seconds = lockout_seconds
        self._lock = threading.Lock()
        self._records = {}

    def _get_key(self, ip: str, username: str = None) -> str:
        clean_ip = (ip or 'unknown').strip()
        clean_user = (username or '').strip().lower()
        return f"{clean_ip}:{clean_user}" if clean_user else clean_ip

    def is_locked(self, ip: str, username: str = None) -> tuple[bool, int]:
        """Kiểm tra IP/User có đang bị khóa hay không. Trả về (is_locked, remaining_seconds)."""
        key = self._get_key(ip, username)
        now = time.time()
        with self._lock:
            rec = self._records.get(key)
            if not rec:
                return False, 0
            if rec.get('locked_until', 0) > now:
                remaining = int(rec['locked_until'] - now)
                return True, remaining
            if rec.get('locked_until', 0) > 0 and rec.get('locked_until', 0) <= now:
                del self._records[key]
            return False, 0

    def record_failure(self, ip: str, username: str = None) -> tuple[bool, int]:
        """Ghi nhận 1 lần đăng nhập thất bại. Trả về (is_locked, remaining_seconds)."""
        key = self._get_key(ip, username)
        now = time.time()
        with self._lock:
            rec = self._records.setdefault(key, {'attempts': 0, 'locked_until': 0, 'last_attempt': now})
            rec['attempts'] += 1
            rec['last_attempt'] = now
            if rec['attempts'] >= self.max_attempts:
                rec['locked_until'] = now + self.lockout_seconds
                return True, self.lockout_seconds
            return False, 0

    def record_success(self, ip: str, username: str = None):
        """Xóa lịch sử khi đăng nhập thành công."""
        key = self._get_key(ip, username)
        with self._lock:
            self._records.pop(key, None)


auth_rate_limiter = AuthRateLimiter(max_attempts=5, lockout_seconds=300)

STATION_KEY_HEADER = 'X-Station-Key'


# Khi tắt đăng nhập (auth.enabled: false — chỉ dùng nội bộ / thử nghiệm): mọi request là quản trị viên
NO_AUTH_USER = {
    'username': 'admin',
    'full_name': 'Quản trị viên (không đăng nhập)',
    'department': 'Công nghệ thông tin',
    'role': 'ADMIN',
    'allowed_modalities': ['*'],
    'is_station': False,
}


def _data_dir():
    """Thư mục data/ của bản cài (cạnh config.yaml)."""
    base = os.path.dirname(os.path.abspath(config_path)) if config_path else '.'
    return os.path.join(base, 'data')


def init_web_app(config, cfg_path, retry_worker=None, logger=None, app_start_time=None, registry=None, license_mgr=None,
                 push_service=None):
    global app_config, config_path, retry_worker_ref, logger_ref, start_time, registry_ref, license_manager_ref, push_service_ref
    push_service_ref = push_service
    app_config = config
    config_path = cfg_path
    retry_worker_ref = retry_worker
    logger_ref = logger
    start_time = app_start_time
    registry_ref = registry
    auth_rate_limiter._records.clear()

    # Khởi tạo License Manager (cùng vị trí data/license.key với main.py)
    license_manager_ref = license_mgr or LicenseManager(license_path=os.path.join(_data_dir(), 'license.key'))

    auth_cfg = get_auth_config(config)
    data_dir = os.path.dirname(os.path.abspath(cfg_path)) if cfg_path else './data'
    app.secret_key = get_or_create_secret_key(data_dir, auth_cfg.get('secret_key'))
    lifetime_days = int(auth_cfg.get('session_lifetime_days', 30))
    app.permanent_session_lifetime = timedelta(days=lifetime_days)


def get_current_user():
    """Lấy thông tin người dùng hiện tại từ session (hỗ trợ User login và Station login)."""
    if not app_config:
        return None
    auth_cfg = get_auth_config(app_config)
    if not auth_cfg.get('enabled', True):
        return dict(NO_AUTH_USER)

    # 0. Client Agent máy trạm: xác thực bằng mã kết nối của trạm (header X-Station-Key)
    station_key = request.headers.get(STATION_KEY_HEADER)
    if station_key:
        st = get_station_by_api_key(app_config, station_key)
        if not st:
            return None
        return {
            'is_station': True,
            'is_agent': True,
            'station_id': st['id'],
            'station_name': st['name'],
            'username': f"agent_{st['id'].lower()}",
            'full_name': f"Client Agent - {st['name']}",
            'technician_name': '',
            'department': st.get('department', ''),
            'role': 'TECHNICIAN',
            'allowed_modalities': st.get('allowed_modalities', []),
            'default_modality': st.get('default_modality', ''),
            'icon': st.get('icon', '🏢'),
        }

    # 1. Kiểm tra nếu đăng nhập theo Nơi thực hiện / Trạm máy (Station Login)
    station_id = session.get('station_id')
    if station_id:
        st = get_station_by_id(app_config, station_id)
        if st:
            tech_name = session.get('technician_name') or ''
            return {
                'is_station': True,
                'station_id': st['id'],
                'station_name': st['name'],
                'username': f"station_{st['id'].lower()}",
                'full_name': f"{st['name']}" + (f" ({tech_name})" if tech_name else ""),
                'technician_name': tech_name,
                'department': st.get('department', ''),
                'role': 'TECHNICIAN',
                'allowed_modalities': st.get('allowed_modalities', []),
                'default_modality': st.get('default_modality', ''),
                'icon': st.get('icon', '🏢'),
            }

    # 2. Kiểm tra nếu đăng nhập theo Tài khoản User / Super Admin (User Login)
    username = session.get('username')
    if not username:
        return None
    user = get_user_by_username(app_config, username)
    if not user:
        return None
    return {
        'is_station': False,
        'username': user.get('username'),
        'full_name': user.get('full_name', user.get('username')),
        'department': user.get('department', ''),
        'role': user.get('role', 'TECHNICIAN'),
        'allowed_modalities': user.get('allowed_modalities', []),
    }


def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not app_config:
            return f(*args, **kwargs)
        auth_cfg = get_auth_config(app_config)
        if not auth_cfg.get('enabled', True):
            return f(*args, **kwargs)

        user = get_current_user()
        if not user:
            if request.path.startswith('/api/'):
                return jsonify({'success': False, 'message': 'Vui lòng đăng nhập để tiếp tục', 'code': 'UNAUTHORIZED'}), 401
            return redirect(url_for('login_page'))
        return f(*args, **kwargs)
    return decorated_function


def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not app_config:
            return f(*args, **kwargs)
        auth_cfg = get_auth_config(app_config)
        if not auth_cfg.get('enabled', True):
            return f(*args, **kwargs)

        user = get_current_user()
        if not user:
            if request.path.startswith('/api/'):
                return jsonify({'success': False, 'message': 'Vui lòng đăng nhập', 'code': 'UNAUTHORIZED'}), 401
            return redirect(url_for('login_page'))
        if user.get('role') != 'ADMIN':
            return jsonify({'success': False, 'message': 'Chức năng chỉ dành riêng cho Super Admin', 'code': 'FORBIDDEN'}), 403
        return f(*args, **kwargs)
    return decorated_function


def _user_allowed_modalities():
    """Modality người dùng hiện tại được phép (CHỮ HOA, giữ thứ tự cấu hình).

    None = không giới hạn (Admin, quyền '*', hoặc chưa bật đăng nhập)."""
    user = get_current_user()
    if not user or user.get('role') == 'ADMIN':
        return None
    allowed = [str(m).strip().upper() for m in (user.get('allowed_modalities') or [])]
    return None if '*' in allowed else allowed


def _user_modality_scope():
    """None = xem tất cả; ngược lại là tập modality được phép (KTV / trạm máy)."""
    allowed = _user_allowed_modalities()
    return None if allowed is None else set(allowed)


def config_write(f):
    """Route sửa config.yaml: đọc app_config và ghi file trong cùng CONFIG_LOCK
    (tránh 2 request ghi đè thay đổi của nhau)."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        with CONFIG_LOCK:
            return f(*args, **kwargs)
    return decorated_function


@app.after_request
def add_no_cache_header(response):
    response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Expires'] = '0'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'SAMEORIGIN'
    return response


_restart_handler = None


def set_restart_handler(handler):
    """main.py đăng ký hàm dừng êm (xong file đang gửi, đóng CSDL) rồi thoát mã 3."""
    global _restart_handler
    _restart_handler = handler


def _schedule_service_restart(reason: str) -> bool:
    """Khởi động lại service sau khi kịp trả response.

    Chỉ áp dụng cho bản cài (exe chạy dưới WinSW): thoát với mã lỗi, WinSW (TTSG_Service.xml,
    onfailure=restart) tự chạy lại sau ~5 giây. Khi chạy từ mã nguồn thì trả về False."""
    if not getattr(sys, 'frozen', False):
        return False
    if logger_ref:
        logger_ref.info(f"Khởi động lại dịch vụ để {reason}...")
    threading.Timer(2.0, _restart_handler or (lambda: os._exit(3))).start()
    return True


def _restart_note(restarting: bool) -> str:
    if restarting:
        return ' Dịch vụ đang tự khởi động lại, vui lòng tải lại trang sau khoảng 10 giây.'
    return ' ⚠️ Cần khởi động lại dịch vụ (hoặc run.bat) để thay đổi có hiệu lực đầy đủ.'


def _safe_upload_name(raw_name: str) -> str:
    """Chỉ giữ phần tên file (chặn path traversal kiểu '../../x.pdf'), vẫn giữ tiếng Việt có dấu."""
    name = os.path.basename((raw_name or '').replace('\\', '/')).strip()
    name = ''.join(ch for ch in name if ch not in '<>:"|?*' and ord(ch) >= 32)
    return name.lstrip('.') or 'upload'


@app.route('/login')
def login_page():
    if get_current_user():
        return redirect(url_for('index'))
    return render_template('login.html')


@app.route('/')
@login_required
def index():
    return render_template('index.html')


@app.route('/docs')
def docs_page():
    """Phục vụ trang tài liệu kỹ thuật, hướng dẫn triển khai và SDK API (chuẩn Microlink)."""
    docs_path = os.path.join(_base_dir, 'docs', 'index.html')
    if os.path.exists(docs_path):
        return send_file(docs_path)
    return "Tài liệu kỹ thuật đang được cập nhật.", 404


@app.route('/api/stations', methods=['GET'])
def api_list_stations():
    """Lấy danh sách các trạm thực hiện (công khai cho màn hình đăng nhập)."""
    if not app_config:
        return jsonify({'success': False, 'stations': []})
    return jsonify({'success': True, 'stations': list_stations(app_config)})


@app.route('/api/auth/station-login', methods=['POST'])
def api_auth_station_login():
    """Đăng nhập trực tiếp theo Nơi thực hiện / Trạm máy mà không cần mật khẩu."""
    if not app_config:
        return jsonify({'success': False, 'message': 'Hệ thống chưa sẵn sàng'}), 500
    data = request.get_json(silent=True) or {}
    station_id = (data.get('station_id') or '').strip().upper()
    technician_name = (data.get('technician_name') or '').strip()
    remember = bool(data.get('remember', True))

    station = get_station_by_id(app_config, station_id)
    if not station:
        return jsonify({'success': False, 'message': f'Nơi thực hiện [{station_id}] không tồn tại hoặc đã bị xóa'}), 404

    session.clear()
    session.permanent = remember
    session['station_id'] = station['id']
    session['technician_name'] = technician_name
    session['role'] = 'TECHNICIAN'

    if logger_ref:
        tech_str = f" do KTV [{technician_name}] trực" if technician_name else ""
        logger_ref.info(f"Đăng nhập thành công vào Nơi thực hiện [{station['name']}]{tech_str} (Modality: {station['allowed_modalities']})")

    user_info = get_current_user()
    return jsonify({
        'success': True,
        'message': f"Chào mừng bạn đến với {station['name']}!",
        'user': user_info
    })


@app.route('/api/auth/login', methods=['POST'])
def api_auth_login():
    if not app_config:
        return jsonify({'success': False, 'message': 'Hệ thống chưa sẵn sàng'}), 500
    data = request.get_json(silent=True) or {}
    username = (data.get('username') or '').strip()
    password = data.get('password') or ''
    remember = bool(data.get('remember', True))
    client_ip = request.remote_addr or 'unknown'

    # Kiểm tra Brute-force Lockout
    is_locked, remaining = auth_rate_limiter.is_locked(client_ip, username)
    if is_locked:
        if logger_ref:
            logger_ref.warning(f"Chặn đăng nhập do IP/Tài khoản [{client_ip} / {username}] đang bị khóa (còn {remaining}s)")
        return jsonify({
            'success': False,
            'message': f'Tài khoản đang bị tạm khóa do nhập sai nhiều lần. Vui lòng thử lại sau {remaining} giây.',
            'code': 'LOCKED_OUT',
            'lockout_remaining': remaining
        }), 429

    user = authenticate_user(app_config, username, password)
    if not user:
        is_locked_now, wait_sec = auth_rate_limiter.record_failure(client_ip, username)
        if is_locked_now:
            if logger_ref:
                logger_ref.warning(f"Tài khoản [{username}] từ IP [{client_ip}] đã bị tạm khóa 5 phút do nhập sai 5 lần liên tiếp")
            return jsonify({
                'success': False,
                'message': f'Bạn đã nhập sai quá 5 lần. Tài khoản bị tạm khóa trong {wait_sec} giây.',
                'code': 'LOCKED_OUT',
                'lockout_remaining': wait_sec
            }), 429
        return jsonify({'success': False, 'message': 'Tên đăng nhập hoặc mật khẩu không chính xác'}), 401

    auth_rate_limiter.record_success(client_ip, username)
    session.clear()
    session.permanent = remember
    session['username'] = user['username']
    session['role'] = user['role']

    if logger_ref:
        logger_ref.info(f"Người dùng [{user['username']}] ({user['full_name']}) đã đăng nhập thành công")

    return jsonify({
        'success': True,
        'message': f"Đăng nhập thành công! Xin chào {user['full_name']}",
        'user': user
    })


@app.route('/api/auth/logout', methods=['POST'])
def api_auth_logout():
    uname = session.get('username') or session.get('station_id') or 'Unknown'
    session.clear()
    if logger_ref:
        logger_ref.info(f"Phiên làm việc [{uname}] đã đăng xuất")
    return jsonify({'success': True, 'message': 'Đã đăng xuất thành công'})


@app.route('/api/license/status', methods=['GET'])
def api_license_status():
    if not license_manager_ref:
        return jsonify({'success': True, 'license': LicenseManager().get_summary()})
    return jsonify({'success': True, 'license': license_manager_ref.get_summary()})


@app.route('/api/license/activate', methods=['POST'])
@admin_required
def api_license_activate():
    if not license_manager_ref:
        return jsonify({'success': False, 'message': 'License Manager chưa sẵn sàng'}), 500

    data = request.get_json(silent=True) or {}
    key_content = (data.get('license_key') or '').strip()
    if not key_content and 'file' in request.files:
        try:
            key_content = request.files['file'].read().decode('utf-8', errors='ignore').strip()
        except Exception:
            pass

    if not key_content:
        return jsonify({'success': False, 'message': 'Vui lòng cung cấp nội dung hoặc file license.key'}), 400

    res = license_manager_ref.activate_license(key_content)
    if res.get('is_valid'):
        if logger_ref:
            logger_ref.info(f"Kích hoạt bản quyền thành công cho [{res.get('customer_name')}] - Gói: {res.get('plan_name')}")
        return jsonify({
            'success': True,
            'message': 'Kích hoạt bản quyền thành công!',
            'license': res
        })
    return jsonify({
        'success': False,
        'message': res.get('message', 'Bản quyền không hợp lệ'),
        'license': res
    }), 400


@app.route('/api/system/update-patch', methods=['POST'])
@admin_required
def api_system_update_patch():
    """Nhận và nạp gói cập nhật .pkg trực tiếp từ Web Dashboard."""
    if 'file' not in request.files:
        return jsonify({'success': False, 'message': 'Vui lòng chọn file cập nhật (.pkg)'}), 400

    patch_file = request.files['file']
    if not patch_file.filename or not patch_file.filename.lower().endswith('.pkg'):
        return jsonify({'success': False, 'message': 'File cập nhật phải có định dạng .pkg'}), 400

    if getattr(sys, 'frozen', False):
        app_dir = os.path.dirname(sys.executable)
    else:
        app_dir = os.path.dirname(os.path.abspath(__file__))

    patch_bytes = patch_file.read()
    res = patch_builder.verify_and_apply_patch(patch_bytes, app_dir)
    if res.get('success'):
        if logger_ref:
            logger_ref.info(f"Hệ thống đã được cập nhật thành công lên bản v{res.get('version')} ({res.get('updated_files_count')} tệp)")
        if res.get('restart_required'):
            res['restarting'] = _schedule_service_restart('áp dụng bản vá')
            res['message'] += _restart_note(res['restarting'])
        return jsonify(res)
    return jsonify(res), 400


@app.route('/api/auth/me', methods=['GET'])
def api_auth_me():
    auth_cfg = get_auth_config(app_config) if app_config else {}
    if not auth_cfg.get('enabled', True):
        return jsonify({'success': True, 'auth_enabled': False, 'user': dict(NO_AUTH_USER)})
    user = get_current_user()
    if not user:
        return jsonify({'success': False, 'message': 'Chưa đăng nhập', 'code': 'UNAUTHORIZED'}), 401
    return jsonify({'success': True, 'auth_enabled': True, 'user': user})


@app.route('/api/auth/change-password', methods=['POST'])
@login_required
@config_write
def api_auth_change_password():
    user = get_current_user()
    if not user:
        return jsonify({'success': False, 'message': 'Chưa đăng nhập'}), 401
    if user.get('is_station'):
        return jsonify({'success': False, 'message': 'Tài khoản Trạm thực hiện không sử dụng mật khẩu'}), 400

    data = request.get_json(silent=True) or {}
    old_pass = data.get('old_password', '')
    new_pass = data.get('new_password', '')

    if not new_pass or len(new_pass) < MIN_PASSWORD_LENGTH:
        return jsonify({'success': False, 'message': f'Mật khẩu mới phải có ít nhất {MIN_PASSWORD_LENGTH} ký tự'}), 400

    check_u = authenticate_user(app_config, user['username'], old_pass)
    if not check_u:
        return jsonify({'success': False, 'message': 'Mật khẩu cũ không chính xác'}), 400

    ok = update_user_password(app_config, config_path, user['username'], new_pass)
    if ok:
        if user.get('role') == 'ADMIN':
            remove_initial_admin_password_file(_data_dir())
        if logger_ref:
            logger_ref.info(f"Người dùng [{user['username']}] đã đổi mật khẩu thành công")
        return jsonify({'success': True, 'message': 'Đổi mật khẩu thành công!'})
    return jsonify({'success': False, 'message': 'Lỗi cập nhật mật khẩu'}), 500


@app.route('/api/admin/stations', methods=['GET'])
@admin_required
def api_admin_list_stations():
    """Lấy danh sách trạm thực hiện đầy đủ (kèm mã kết nối Client Agent) cho Super Admin."""
    return jsonify({'success': True, 'stations': list_stations(app_config, include_api_key=True)})


@app.route('/api/admin/stations/<station_id>/api-key', methods=['POST'])
@admin_required
@config_write
def api_admin_generate_station_key(station_id):
    """Sinh mã kết nối Client Agent mới cho trạm (mã cũ lập tức bị vô hiệu)."""
    try:
        key = generate_station_api_key(app_config, config_path, station_id)
    except ValueError as ve:
        return jsonify({'success': False, 'message': str(ve)}), 404
    if logger_ref:
        logger_ref.info(f"Super Admin đã cấp mã kết nối Client Agent mới cho Nơi thực hiện [{station_id}]")
    return jsonify({'success': True, 'station_id': station_id.upper(), 'api_key': key,
                    'message': 'Đã tạo mã kết nối mới. Mã cũ (nếu có) không còn dùng được.'})


@app.route('/api/admin/stations', methods=['POST'])
@admin_required
@config_write
def api_admin_upsert_station():
    """Thêm mới hoặc cập nhật thông tin Trạm thực hiện & Modality được phép."""
    data = request.get_json(silent=True) or {}
    is_new = not get_station_by_id(app_config, data.get('id'))
    if is_new and license_manager_ref:
        limit = license_manager_ref.max_stations()
        if limit and len(list_stations(app_config)) >= limit:
            return jsonify({'success': False, 'message': f'Gói bản quyền chỉ cho phép tối đa {limit} nơi thực hiện.'}), 403
    try:
        st = upsert_station(app_config, config_path, data)
        if logger_ref:
            logger_ref.info(f"Super Admin đã cập nhật thông tin Nơi thực hiện [{st['name']}] (ID: {st['id']}, Modality: {st['allowed_modalities']})")
        return jsonify({
            'success': True,
            'message': f"Đã lưu thông tin nơi thực hiện [{st['name']}]",
            'station': st
        })
    except ValueError as ve:
        return jsonify({'success': False, 'message': str(ve)}), 400
    except Exception as exc:
        return jsonify({'success': False, 'message': f"Lỗi lưu nơi thực hiện: {exc}"}), 500


@app.route('/api/admin/stations/<station_id>', methods=['DELETE'])
@admin_required
@config_write
def api_admin_delete_station(station_id):
    """Xóa Nơi thực hiện khỏi hệ thống."""
    try:
        ok = delete_station(app_config, config_path, station_id)
        if ok:
            if logger_ref:
                logger_ref.info(f"Super Admin đã xóa Nơi thực hiện [{station_id}]")
            return jsonify({'success': True, 'message': f"Đã xóa nơi thực hiện [{station_id}] thành công"})
        return jsonify({'success': False, 'message': 'Không tìm thấy nơi thực hiện để xóa'}), 404
    except ValueError as ve:
        return jsonify({'success': False, 'message': str(ve)}), 400
    except Exception as exc:
        return jsonify({'success': False, 'message': f"Lỗi xóa nơi thực hiện: {exc}"}), 500


@app.route('/api/admin/users', methods=['GET'])
@admin_required
def api_admin_list_users():
    return jsonify({'success': True, 'users': list_users(app_config)})


@app.route('/api/admin/users', methods=['POST'])
@admin_required
@config_write
def api_admin_upsert_user():
    data = request.get_json(silent=True) or {}
    try:
        u = upsert_user(app_config, config_path, data)
        return jsonify({
            'success': True,
            'message': f"Đã cập nhật thông tin tài khoản [{u['username']}]",
            'user': {
                'username': u.get('username'),
                'full_name': u.get('full_name'),
                'department': u.get('department', ''),
                'role': u.get('role'),
                'allowed_modalities': u.get('allowed_modalities', []),
            }
        })
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 400


@app.route('/api/admin/users/<username>', methods=['DELETE'])
@admin_required
@config_write
def api_admin_delete_user(username):
    try:
        ok = delete_user(app_config, config_path, username)
        if ok:
            return jsonify({'success': True, 'message': f"Đã xóa tài khoản [{username}]"})
        return jsonify({'success': False, 'message': 'Không tìm thấy tài khoản'}), 404
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 400


@app.route('/api/status', methods=['GET'])
@login_required
def api_status():
    uptime = int(time.time() - start_time) if start_time else 0
    stats = get_system_stats(app_config) if app_config else {}
    folders = get_watch_folders_list(app_config) if app_config else []
    return jsonify({
        'status': 'running',
        'uptime_seconds': uptime,
        'stats': stats,
        'watch_folders': folders,
        'pacs_target': f"{app_config['pacs']['ip']}:{app_config['pacs']['port']} ({app_config['pacs']['called_ae_title']})",
        'ris_enabled': app_config['ris'].get('enabled', False)
    })


MODALITY_CATALOG = [
    {
        'code': 'US',
        'name_vi': 'Siêu âm',
        'name_en': 'Ultrasound',
        'icon': '🩺',
        'sop_class': '1.2.840.10008.5.1.4.1.1.6.1',
        'sop_name': 'Ultrasound Image Storage',
        'color': '#06b6d4',
        'default_service': 'Siêu âm ổ bụng tổng quát',
    },
    {
        'code': 'ES',
        'name_vi': 'Nội soi',
        'name_en': 'Endoscopy',
        'icon': '🔬',
        'sop_class': '1.2.840.10008.5.1.4.1.1.7',
        'sop_name': 'Secondary Capture Image Storage',
        'color': '#10b981',
        'default_service': 'Nội soi dạ dày / đại tràng',
    },
    {
        'code': 'ECG',
        'name_vi': 'Điện tâm đồ',
        'name_en': 'Electrocardiogram',
        'icon': '💓',
        'sop_class': '1.2.840.10008.5.1.4.1.1.7',
        'sop_name': 'Secondary Capture Image Storage',
        'color': '#f43f5e',
        'default_service': 'Điện tâm đồ thường 12 chuyển đạo',
    },
    {
        'code': 'EEG',
        'name_vi': 'Điện não đồ',
        'name_en': 'Electroencephalogram',
        'icon': '🧠',
        'sop_class': '1.2.840.10008.5.1.4.1.1.7',
        'sop_name': 'Secondary Capture Image Storage',
        'color': '#d946ef',
        'default_service': 'Điện não đồ vi tính (EEG)',
    },
    {
        'code': 'EMG',
        'name_vi': 'Điện cơ',
        'name_en': 'Electromyogram',
        'icon': '⚡',
        'sop_class': '1.2.840.10008.5.1.4.1.1.7',
        'sop_name': 'Secondary Capture Image Storage',
        'color': '#0ea5e9',
        'default_service': 'Điện cơ & Dẫn truyền thần kinh',
    },
    {
        'code': 'BD',
        'name_vi': 'Đo loãng xương',
        'name_en': 'Bone Density / DEXA',
        'icon': '🦴',
        'sop_class': '1.2.840.10008.5.1.4.1.1.7',
        'sop_name': 'Secondary Capture Image Storage',
        'color': '#f59e0b',
        'default_service': 'Đo mật độ xương DEXA',
    },
    {
        'code': 'MR',
        'name_vi': 'Cộng hưởng từ',
        'name_en': 'Magnetic Resonance (MRI)',
        'icon': '🧲',
        'sop_class': '1.2.840.10008.5.1.4.1.1.4',
        'sop_name': 'MR Image Storage',
        'color': '#6366f1',
        'default_service': 'Chụp cộng hưởng từ MRI',
    },
    {
        'code': 'CT',
        'name_vi': 'Cắt lớp vi tính',
        'name_en': 'Computed Tomography (CT)',
        'icon': '🌀',
        'sop_class': '1.2.840.10008.5.1.4.1.1.2',
        'sop_name': 'CT Image Storage',
        'color': '#ec4899',
        'default_service': 'Chụp cắt lớp vi tính CT Scanner',
    },
    {
        'code': 'DR',
        'name_vi': 'X-quang số trực tiếp',
        'name_en': 'Digital Radiography (DR)',
        'icon': '📷',
        'sop_class': '1.2.840.10008.5.1.4.1.1.1.1',
        'sop_name': 'Digital X-Ray Image Storage',
        'color': '#0284c7',
        'default_service': 'X-quang số trực tiếp DR',
    },
    {
        'code': 'CR',
        'name_vi': 'X-quang kỹ thuật số',
        'name_en': 'Computed Radiography (CR)',
        'icon': '📸',
        'sop_class': '1.2.840.10008.5.1.4.1.1.1',
        'sop_name': 'CR Image Storage',
        'color': '#3b82f6',
        'default_service': 'X-quang ngực thẳng CR',
    },
    {
        'code': 'PFT',
        'name_vi': 'Đo chức năng hô hấp',
        'name_en': 'Pulmonary Function Test',
        'icon': '💨',
        'sop_class': '1.2.840.10008.5.1.4.1.1.7',
        'sop_name': 'Secondary Capture Image Storage',
        'color': '#8b5cf6',
        'default_service': 'Đo dung tích phổi / Phế dung kế',
    },
    {
        'code': 'DOC',
        'name_vi': 'Báo cáo kết quả PDF',
        'name_en': 'Encapsulated PDF Document',
        'icon': '📄',
        'sop_class': '1.2.840.10008.5.1.4.1.1.104.1',
        'sop_name': 'Encapsulated PDF Storage',
        'color': '#ea580c',
        'default_service': 'Phiếu kết quả chẩn đoán PDF',
    },
    {
        'code': 'OT',
        'name_vi': 'Cận lâm sàng khác',
        'name_en': 'Other Modality',
        'icon': '⚙️',
        'sop_class': '1.2.840.10008.5.1.4.1.1.7',
        'sop_name': 'Secondary Capture Image Storage',
        'color': '#64748b',
        'default_service': 'Dịch vụ cận lâm sàng khác',
    },
]


@app.route('/api/modalities/summary', methods=['GET'])
@login_required
def api_modalities_summary():
    date_param = request.args.get('date', '').strip()
    raw_stats = registry_ref.get_modality_stats(date_param) if registry_ref else {}
    watch_folders = get_watch_folders_list(app_config) if app_config else []

    folder_map = {}
    for f in watch_folders:
        mod = (f.get('modality') or 'OT').strip().upper()
        if mod not in folder_map:
            folder_map[mod] = []
        folder_map[mod].append(f.get('path'))

    modalities_list = []
    total_today = 0
    success_today = 0
    retrying_today = 0
    failed_today = 0
    active_modalities = 0

    for item in MODALITY_CATALOG:
        code = item['code']
        st = raw_stats.get(code, {
            'today': {'total': 0, 'success': 0, 'retrying': 0, 'failed': 0, 'duplicate': 0},
            'all_time': {'total': 0, 'success': 0, 'retrying': 0, 'failed': 0, 'duplicate': 0},
            'last_activity': None,
            'last_patient': None,
        })

        t_today = st['today']['total']
        s_today = st['today']['success']
        r_today = st['today']['retrying']
        f_today = st['today']['failed']

        total_today += t_today
        success_today += s_today
        retrying_today += r_today
        failed_today += f_today

        if t_today > 0 or st['all_time']['total'] > 0 or code in folder_map:
            active_modalities += 1

        status = 'IDLE'
        if r_today > 0:
            status = 'WARNING'
        elif f_today > 0:
            status = 'DANGER'
        elif t_today > 0:
            status = 'ACTIVE'

        mod_entry = dict(item)
        mod_entry['status'] = status
        mod_entry['stats_today'] = st['today']
        mod_entry['stats_all_time'] = st['all_time']
        mod_entry['last_activity'] = st['last_activity']
        mod_entry['last_patient'] = st['last_patient']
        mod_entry['watch_folders'] = folder_map.get(code, [])
        mod_entry['is_configured'] = code in folder_map
        modalities_list.append(mod_entry)

    success_rate = round((success_today / total_today * 100), 1) if total_today > 0 else 100.0

    return jsonify({
        'success': True,
        'summary': {
            'total_studies_today': total_today,
            'success_studies_today': success_today,
            'retrying_studies_today': retrying_today,
            'failed_studies_today': failed_today,
            'success_rate_percent': success_rate,
            'active_modalities_count': active_modalities,
            'total_modalities_count': len(MODALITY_CATALOG),
        },
        'modalities': modalities_list,
    })


@app.route('/api/config', methods=['GET'])
@admin_required
def api_get_config():
    # Không bao giờ trả mật khẩu HIS/FTP (kể cả dạng đã mã hoá) về trình duyệt
    return jsonify(masked_config(app_config))


@app.route('/api/config', methods=['POST'])
@admin_required
@config_write
def api_update_config():
    global app_config
    new_data = request.json
    if not isinstance(new_data, dict):
        return jsonify({'success': False, 'message': 'Dữ liệu không hợp lệ'}), 400

    try:
        restore_masked_secrets(new_data, app_config)
        protect_config_secrets(new_data, data_dir_for(config_path) if config_path else _data_dir())
        changed = config_changes_require_restart(app_config, new_data)
        save_config(new_data, config_path)
        app_config = new_data
        if logger_ref:
            logger_ref.info(f"Đã cập nhật cấu hình config.yaml từ Web Dashboard (mục thay đổi: {', '.join(changed) or 'không'})")
        message = 'Cập nhật cấu hình thành công!'
        restarting = False
        if changed:
            # Watcher, retry, tra cứu RIS, listener, web server chỉ đọc cấu hình lúc khởi động:
            # khởi động lại để mọi luồng dùng cùng một cấu hình (tránh gửi tới 2 PACS khác nhau).
            restarting = _schedule_service_restart('áp dụng cấu hình mới')
            message += _restart_note(restarting)
        return jsonify({'success': True, 'message': message, 'restart_required': bool(changed),
                        'restarting': restarting, 'changed_sections': changed})
    except ConfigError as exc:
        return jsonify({'success': False, 'message': f"Lỗi cấu hình: {exc}"}), 400
    except Exception as exc:
        return jsonify({'success': False, 'message': f"Lỗi không xác định: {exc}"}), 500


@app.route('/api/test-pacs', methods=['POST'])
@admin_required
def api_test_pacs():
    pacs_cfg = request.json if request.is_json and request.json else app_config['pacs']
    sender = DicomSender(pacs_cfg, logger_ref)
    success, error = sender.test_connection()
    if success:
        return jsonify({'success': True, 'message': f"Kết nối PACS C-ECHO THÀNH CÔNG đến {pacs_cfg['ip']}:{pacs_cfg['port']} ({pacs_cfg['called_ae_title']})"})
    return jsonify({'success': False, 'message': f"Kết nối PACS THẤT BẠI: {error}"})


@app.route('/api/test-ris', methods=['POST'])
@admin_required
def api_test_ris():
    ris_cfg = request.json if request.is_json and request.json else app_config['ris']
    success, message = test_ris_connection(ris_cfg)
    return jsonify({'success': success, 'message': message})


@app.route('/api/worklist', methods=['GET'])
@login_required
def api_worklist():
    if not app_config or not app_config.get('ris', {}).get('enabled', False):
        return jsonify({'success': False, 'message': 'Tính năng RIS Worklist đang bị tắt trong config.yaml', 'items': [], 'counts': {'pending': 0, 'completed': 0, 'total': 0}})

    allowed_modalities = _user_allowed_modalities()

    date_str = request.args.get('date', '').strip().replace('-', '')
    patient_id = request.args.get('patient_id', '').strip()
    patient_name = request.args.get('patient_name', '').strip()
    modality = request.args.get('modality', '').strip().upper()
    status_filter = request.args.get('status', 'PENDING').strip().upper()
    if status_filter not in ('PENDING', 'COMPLETED', 'ALL'):
        status_filter = 'PENDING'

    # KTV / trạm máy chỉ được truy vấn modality được phân công
    if allowed_modalities:
        if modality and modality not in allowed_modalities:
            modality = allowed_modalities[0]
        elif not modality and len(allowed_modalities) == 1:
            modality = allowed_modalities[0]

    try:
        client = WorklistClient(app_config['ris'], logger_ref)
        items = client.query_worklist(date_str=date_str, patient_id=patient_id, patient_name=patient_name, modality=modality)

        if allowed_modalities is not None:
            items = [it for it in items if (it.get('modality') or '').upper() in allowed_modalities]

        # Đối soát với CSDL SQLite để kiểm tra ca nào đã đẩy PACS thành công (status = 'SUCCESS')
        completed_map = {}
        if registry_ref and items:
            acc_list = [str(it.get('accession_number') or '').strip() for it in items if it.get('accession_number')]
            completed_map = registry_ref.get_completed_accessions(accessions=acc_list, date_str=date_str)

        pending_count = 0
        completed_count = 0
        enriched_items = []

        for it in items:
            acc = str(it.get('accession_number') or '').strip()
            completed_info = completed_map.get(acc) if acc else None
            is_completed = completed_info is not None

            it['is_completed'] = is_completed
            if is_completed:
                it['completed_at'] = completed_info.get('created_at')
                it['completed_sop_uid'] = completed_info.get('sop_instance_uid')
                completed_count += 1
            else:
                pending_count += 1

            enriched_items.append(it)

        # Lọc danh sách trả về theo status_filter
        if status_filter == 'PENDING':
            filtered_items = [it for it in enriched_items if not it.get('is_completed')]
        elif status_filter == 'COMPLETED':
            filtered_items = [it for it in enriched_items if it.get('is_completed')]
        else:
            filtered_items = enriched_items

        return jsonify({
            'success': True,
            'items': filtered_items,
            'counts': {
                'pending': pending_count,
                'completed': completed_count,
                'total': len(enriched_items)
            },
            'status_filter': status_filter
        })
    except Exception as exc:
        if logger_ref:
            logger_ref.error(f"Lỗi truy vấn Worklist API: {exc}")
        return jsonify({'success': False, 'message': f"Lỗi truy vấn RIS: {exc}", 'items': [], 'counts': {'pending': 0, 'completed': 0, 'total': 0}})


# ============================================================================
# TÍCH HỢP HIS (CHỈ ĐỌC) - danh sách chỉ định cận lâm sàng để đẩy sang PACS
# ============================================================================
HIS_STATUS_FILTERS = ('ALL', 'HIS_NOT_SENT', 'HIS_SENT', 'HAS_RESULT', 'NO_DICOM', 'HAS_DICOM',
                      'GW_NOT_SENT', 'GW_SENT', 'GW_ERROR', 'NOT_SENT_ANY')
GW_ERROR_STATUSES = ('QUEUED', 'FAILED', 'PACS_ERROR')


def _his_secret_dir():
    return data_dir_for(config_path) if config_path else _data_dir()


def _build_his_client(his_cfg=None):
    cfg = dict(his_cfg if his_cfg is not None else (app_config or {}).get('his') or {})
    password = decrypt_secret(cfg.get('password'), _his_secret_dir())
    return HisClient(cfg, password, logger_ref)


def _his_enabled():
    return bool(((app_config or {}).get('his') or {}).get('enabled'))


def _his_disabled_response():
    return jsonify({'success': False, 'code': 'HIS_DISABLED',
                    'message': 'Tích hợp HIS đang tắt (his.enabled trong config.yaml)'})


@app.route('/api/his/catalogs', methods=['GET'])
@login_required
def api_his_catalogs():
    if not _his_enabled():
        return _his_disabled_response()
    try:
        catalogs = _build_his_client().get_catalogs()
    except (HisError, SecretError) as exc:
        return jsonify({'success': False, 'message': str(exc)}), 502
    scope = _user_modality_scope()
    if scope is not None:
        catalogs['service_groups'] = [g for g in catalogs['service_groups'] if g['modality'] in scope]
    return jsonify({'success': True, **catalogs})


@app.route('/api/his/orders', methods=['GET'])
@login_required
def api_his_orders():
    if not _his_enabled():
        return _his_disabled_response()

    args = request.args
    date_from = args.get('date_from', '').strip()
    date_to = args.get('date_to', '').strip() or date_from
    if not date_from:
        return jsonify({'success': False, 'message': 'Thiếu "Từ ngày"'}), 400
    department_id = args.get('department_id', '').strip() or None
    if department_id is not None and not department_id.isdigit():
        return jsonify({'success': False, 'message': 'Khoa không hợp lệ'}), 400
    groups = [g.strip() for g in args.get('groups', '').split(',') if g.strip()] or None
    status = args.get('status', 'ALL').strip().upper()
    if status not in HIS_STATUS_FILTERS:
        status = 'ALL'

    try:
        client = _build_his_client()
        items = client.list_orders(date_from, date_to, department_id=department_id,
                                   group_codes=groups, keyword=args.get('keyword', ''))
    except HisInputError as exc:
        return jsonify({'success': False, 'message': str(exc)}), 400
    except (HisError, SecretError) as exc:
        return jsonify({'success': False, 'message': str(exc)}), 502
    truncated = len(items) >= client.max_rows

    scope = _user_modality_scope()
    if scope is not None:
        items = [it for it in items if it['modality'] in scope]

    # Đối soát với lịch sử đẩy ảnh DICOM của Gateway (Accession = CLSYeuCau_Id)
    dicom_map = {}
    if registry_ref and items:
        dicom_map = registry_ref.get_completed_accessions(accessions=[it['accession_number'] for it in items])
    for it in items:
        info = dicom_map.get(it['accession_number'])
        it['dicom_done'] = info is not None
        it['dicom_at'] = info.get('created_at') if info else None

    # Trạng thái đẩy HL7 của chính Gateway (độc lập với HIS)
    gw_map = {}
    service = _push_service()
    if service and items:
        gw_map = service.store.summary_for_orders([it['clsyeucau_id'] for it in items])
    for it in items:
        gw = gw_map.get(it['clsyeucau_id']) or {}
        it['gw_status'] = gw.get('status', '')
        it['gw_count'] = gw.get('count', 0)
        it['gw_delivered'] = bool(gw.get('delivered'))
        it['gw_sent_at'] = gw.get('sent_at')
        it['gw_sent_by'] = gw.get('sent_by')
        it['gw_error'] = gw.get('error', '') if gw.get('status') in GW_ERROR_STATUSES else ''
        it['gw_last_id'] = gw.get('last_id')

    counts = {
        'total': len(items),
        'his_not_sent': sum(not it['his_sent'] for it in items),
        'his_sent': sum(it['his_sent'] for it in items),
        'has_result': sum(it['his_has_result'] for it in items),
        'has_dicom': sum(it['dicom_done'] for it in items),
        'gw_sent': sum(it['gw_delivered'] for it in items),
        'gw_error': sum(it['gw_status'] in GW_ERROR_STATUSES for it in items),
        'not_sent_any': sum(not it['gw_delivered'] and not it['his_sent'] for it in items),
    }
    predicate = {
        'HIS_NOT_SENT': lambda it: not it['his_sent'],
        'HIS_SENT': lambda it: it['his_sent'],
        'HAS_RESULT': lambda it: it['his_has_result'],
        'NO_DICOM': lambda it: not it['dicom_done'],
        'HAS_DICOM': lambda it: it['dicom_done'],
        'GW_NOT_SENT': lambda it: not it['gw_delivered'],
        'GW_SENT': lambda it: it['gw_delivered'],
        'GW_ERROR': lambda it: it['gw_status'] in GW_ERROR_STATUSES,
        'NOT_SENT_ANY': lambda it: not it['gw_delivered'] and not it['his_sent'],
    }.get(status)
    if predicate:
        items = [it for it in items if predicate(it)]

    message = ''
    if truncated:
        message = f"Kết quả vượt {client.max_rows} dòng — chỉ hiển thị {client.max_rows} chỉ định mới nhất, hãy thu hẹp bộ lọc"
    return jsonify({'success': True, 'items': items, 'counts': counts, 'status_filter': status,
                    'truncated': truncated, 'message': message,
                    'push_enabled': bool(((app_config or {}).get('pacs_hl7') or {}).get('enabled'))})


@app.route('/api/his/test', methods=['POST'])
@admin_required
def api_his_test():
    his_cfg = dict((app_config or {}).get('his') or {})
    if request.is_json and isinstance(request.json, dict):
        incoming = dict(request.json)
        # Trình duyệt chỉ có MASK -> dùng mật khẩu đang lưu
        if incoming.get('password') in (None, '', MASK):
            incoming.pop('password', None)
        his_cfg.update(incoming)
    try:
        ok, message = _build_his_client(his_cfg).test_connection()
    except SecretError as exc:
        ok, message = False, str(exc)
    return jsonify({'success': ok, 'message': message})


@app.route('/api/his/modality-map', methods=['GET'])
@admin_required
def api_his_modality_map():
    """Dữ liệu cho màn hình cấu hình "Bảng Modality theo nhóm dịch vụ HIS"."""
    his_cfg = (app_config or {}).get('his') or {}
    configured = {str(k): str(v or '') for k, v in (his_cfg.get('modality_map') or {}).items()}

    names, his_error = {}, ''
    if his_cfg.get('enabled'):
        try:
            client = _build_his_client()
            codes = client.get_service_group_codes()
            names = {g['code']: g['name'] for g in client.get_catalogs()['service_groups']}
            names.update({c: names.get(c, '') for c in codes})
        except (HisError, SecretError) as exc:
            his_error = str(exc)
    else:
        his_error = 'Tích hợp HIS đang tắt — chỉ hiển thị các nhóm đã biết'
    if not names:
        names = {c: '' for c in {**DEFAULT_MODALITY_MAP, **SUGGESTED_MODALITY_MAP, **configured}}

    rows = []
    for code in sorted(names):
        his_default = DEFAULT_MODALITY_MAP.get(code, '')
        rows.append({
            'code': code,
            'name': names[code],
            'his_default': his_default,
            'suggested': SUGGESTED_MODALITY_MAP.get(code, ''),
            'configured': configured.get(code),
            'effective': configured.get(code, his_default),
        })
    return jsonify({'success': True, 'rows': rows, 'common_modalities': COMMON_MODALITIES, 'his_error': his_error})


@app.route('/api/pacs-hl7/test', methods=['POST'])
@admin_required
def api_pacs_hl7_test():
    """Kiểm tra FTP PACS: đăng nhập + mở thư mục nhận HL7. KHÔNG upload file nào
    (mỗi file HL7 đặt vào thư mục này sẽ tạo chỉ định thật trên PACS)."""
    cfg = dict((app_config or {}).get('pacs_hl7') or {})
    if request.is_json and isinstance(request.json, dict):
        incoming = dict(request.json)
        if incoming.get('ftp_password') in (None, '', MASK):
            incoming.pop('ftp_password', None)
        cfg.update(incoming)
    host, folder = str(cfg.get('ftp_host') or '').strip(), str(cfg.get('ftp_folder') or '/hl7').strip()
    if not host:
        return jsonify({'success': False, 'message': 'Chưa nhập địa chỉ FTP'})
    try:
        password = decrypt_secret(cfg.get('ftp_password'), _his_secret_dir())
        ftp = ftplib.FTP(timeout=int(cfg.get('ftp_timeout_sec', 20)))
        ftp.encoding = 'utf-8'
        try:
            ftp.connect(host, int(cfg.get('ftp_port', 21)))
            ftp.login(str(cfg.get('ftp_user') or ''), password)
            ftp.set_pasv(bool(cfg.get('ftp_passive', True)))
            ftp.cwd(folder)
            waiting = len(ftp.nlst())
        finally:
            try:
                ftp.quit()
            except Exception:
                ftp.close()
    except SecretError as exc:
        return jsonify({'success': False, 'message': str(exc)})
    except Exception as exc:
        return jsonify({'success': False, 'message': f"Kết nối FTP PACS THẤT BẠI ({host}): {exc}"})
    return jsonify({'success': True, 'message': f"Kết nối FTP PACS THÀNH CÔNG: {host} — thư mục {folder} "
                                                f"đang có {waiting} file chờ PACS xử lý"})


# ============================================================================
# ĐẨY CHỈ ĐỊNH HL7 LÊN FTP PACS (Giai đoạn 2-3)
# ============================================================================
def _ftp_password():
    return decrypt_secret(((app_config or {}).get('pacs_hl7') or {}).get('ftp_password'), _his_secret_dir())


def _push_service():
    """Dịch vụ đẩy HL7 (main.py tạo sẵn; khi chạy test/độc lập thì tạo theo registry_db)."""
    global push_service_ref
    if push_service_ref is None and app_config:
        db_path = ((app_config.get('paths') or {}).get('registry_db')) or os.path.join(_data_dir(), 'registry.sqlite3')
        push_service_ref = Hl7PushService(
            Hl7PushStore(db_path), lambda: app_config, lambda: _ftp_password(), lambda: _build_his_client(),
            os.path.join(_data_dir(), 'hl7_sent'), logger_ref,
        )
    return push_service_ref


ACTOR_HEADER = 'X-Actor'
_ACTOR_BAD = re.compile(r'[\x00-\x1f\x7f]+')


def _actor_label():
    user = get_current_user() or {}
    name = user.get('full_name') or user.get('username') or 'không rõ'
    label = f"{user.get('username', '')} ({name})" if user.get('username') and user.get('username') != name else name
    # Ứng dụng tích hợp (vd Bàn CLS của ERP) gọi bằng mã kết nối trạm: ghi kèm người bấm thật do ứng dụng báo
    # (header X-Actor mã hóa phần trăm UTF-8 vì header HTTP chỉ ASCII; chỉ nhận khi xác thực bằng X-Station-Key; lọc ký tự điều khiển, tối đa 80 ký tự)
    if user.get('is_agent'):
        actor = _ACTOR_BAD.sub(' ', unquote(request.headers.get(ACTOR_HEADER, '') or '')).strip()[:80]
        if actor:
            label = f"{label} - {actor}"
    return label


def _push_error_response(exc: Exception):
    if isinstance(exc, Hl7PushError):
        code = {'FORBIDDEN': 403, 'NOT_FOUND': 404, 'DISABLED': 409, 'PENDING': 409, 'INVALID': 409}.get(exc.code, 400)
        return jsonify({'success': False, 'code': exc.code, 'message': str(exc)}), code
    if isinstance(exc, (HisError, SecretError)):
        return jsonify({'success': False, 'message': str(exc)}), 502
    return jsonify({'success': False, 'message': f'Lỗi không xác định: {exc}'}), 500


def _parse_order_ids(values, limit=200):
    ids = []
    for v in values or []:
        sv = str(v).strip()
        if not sv.isdigit():
            raise Hl7PushError(f'Mã chỉ định không hợp lệ: {sv!r}', 'INVALID_INPUT')
        if int(sv) not in ids:
            ids.append(int(sv))
    if not ids:
        raise Hl7PushError('Chưa chọn chỉ định nào', 'INVALID_INPUT')
    if len(ids) > limit:
        raise Hl7PushError(f'Tối đa {limit} chỉ định mỗi lần', 'INVALID_INPUT')
    return ids


@app.route('/api/his/push', methods=['POST'])
@login_required
def api_his_push():
    if not _his_enabled():
        return _his_disabled_response()
    body = request.json if request.is_json and isinstance(request.json, dict) else {}
    control = str(body.get('order_control') or 'AUTO').upper()
    if control not in ('AUTO', 'NW', 'XO'):
        return jsonify({'success': False, 'message': 'order_control phải là AUTO, NW hoặc XO'}), 400
    try:
        ids = _parse_order_ids(body.get('ids'))
        results = _push_service().push_many(ids, _actor_label(), control, _user_modality_scope())
    except Exception as exc:
        return _push_error_response(exc)
    ok = sum(1 for r in results if r.get('success'))
    queued = sum(1 for r in results if r.get('status') == 'QUEUED')
    message = f'Đã gửi {ok}/{len(results)} chỉ định lên PACS'
    if queued:
        message += f' — {queued} chỉ định lỗi FTP đang chờ tự gửi lại'
    return jsonify({'success': ok == len(results), 'partial': 0 < ok < len(results), 'message': message,
                    'results': results})


@app.route('/api/his/hl7-preview', methods=['GET'])
@login_required
def api_his_hl7_preview():
    if not _his_enabled():
        return _his_disabled_response()
    cid = request.args.get('id', '').strip()
    if not cid.isdigit():
        return jsonify({'success': False, 'message': 'Thiếu hoặc sai mã chỉ định'}), 400
    try:
        data = _push_service().preview(int(cid), request.args.get('order_control', 'AUTO'), _user_modality_scope())
    except Exception as exc:
        return _push_error_response(exc)
    return jsonify({'success': True, **data})


@app.route('/api/his/push-log', methods=['GET'])
@login_required
def api_his_push_log():
    args = request.args
    status = args.get('status', 'ALL').strip().upper()
    if status != 'ALL' and status not in HL7_PUSH_STATUSES:
        status = 'ALL'
    cid = args.get('clsyeucau_id', '').strip()
    if cid and not cid.isdigit():
        return jsonify({'success': False, 'message': 'Mã chỉ định không hợp lệ'}), 400
    service = _push_service()
    rows = service.store.list(
        clsyeucau_id=cid or None, status=status,
        date_from=args.get('date_from', '').strip()[:10] or None, date_to=args.get('date_to', '').strip()[:10] or None,
        keyword=args.get('keyword', '').strip() or None, modalities=_user_modality_scope(),
        limit=min(int(args.get('limit', 500) or 500), 2000),
    )
    for r in rows:
        r.pop('archive_path', None)
    counts_date = args.get('counts_date', '').strip()[:10] or None
    return jsonify({'success': True, 'items': rows, 'counts': service.store.counts(counts_date),
                    'push_enabled': service.enabled()})


def _scoped_push_row(push_id):
    row = _push_service().store.get(push_id)
    scope = _user_modality_scope()
    if not row or (scope is not None and (row.get('modality') or '') not in scope):
        raise Hl7PushError('Không tìm thấy lần đẩy', 'NOT_FOUND')
    return row


@app.route('/api/his/push-status', methods=['GET'])
@login_required
def api_his_push_status():
    """Trạng thái lần đẩy gần nhất theo danh sách chỉ định (ids=1,2,3; tối đa 500) - cho ứng dụng tích hợp (Bàn CLS ERP).

    Chỉ trả chỉ định có lần đẩy thuộc phạm vi modality của người gọi; không trả đường dẫn lưu trữ."""
    raw = [x.strip() for x in (request.args.get('ids', '') or '').split(',') if x.strip()]
    if len(raw) > 500 or any(not x.isdigit() for x in raw):
        return jsonify({'success': False, 'message': 'ids phải là danh sách mã chỉ định (số), tối đa 500'}), 400
    service = _push_service()
    scope = _user_modality_scope()
    items = {}
    for cid, info in service.store.summary_for_orders([int(x) for x in raw]).items():
        if scope is not None and (info.get('modality') or '') not in scope:
            continue
        items[str(cid)] = info
    return jsonify({'success': True, 'items': items, 'push_enabled': service.enabled(), 'his_enabled': _his_enabled()})


# ---------------------------------------------------------------- PACS Query / Retrieve cho ứng dụng tích hợp (Bàn CLS ERP)
_PACS_ERR_HTTP = {'BAD_REQUEST': 400, 'NOT_FOUND': 404, 'UNSUPPORTED': 415, 'PACS_QR_DISABLED': 200}
_UID_RE = re.compile(r'^[0-9.]{1,64}$')
_PID_RE = re.compile(r'^[A-Za-z0-9._\-]{1,64}$')
PACS_STORE_MAX_BYTES = 12 * 1024 * 1024


def _pacs_query():
    return PacsQuery(app_config or {}, logger_ref)


def _pacs_error(exc):
    code = getattr(exc, 'code', 'PACS_ERROR')
    if logger_ref and code not in ('BAD_REQUEST', 'PACS_QR_DISABLED'):
        logger_ref.warning(f"[PACS Q/R] {exc}")
    return jsonify({'success': False, 'code': code, 'message': str(exc)}), _PACS_ERR_HTTP.get(code, 502)


def _uid_arg(name, required=True):
    v = (request.args.get(name) or '').strip()
    if (required and not v) or (v and not _UID_RE.match(v)):
        raise PacsQueryError(f'{name} không hợp lệ', 'BAD_REQUEST')
    return v


@app.route('/api/pacs/studies', methods=['GET'])
@login_required
def api_pacs_studies():
    """Tìm ca trên PACS theo mã người bệnh (patient_id) và / hoặc số phiếu (accession), khoảng ngày, modality (ES,XC,US)."""
    args = request.args
    pid, acc = (args.get('patient_id') or '').strip(), (args.get('accession') or '').strip()
    try:
        if (pid and not _PID_RE.match(pid)) or (acc and not _PID_RE.match(acc)):
            raise PacsQueryError('Mã người bệnh / số phiếu có ký tự lạ', 'BAD_REQUEST')
        mods = [m.strip().upper() for m in (args.get('modality') or '').split(',') if m.strip()]
        if any(not m.isalnum() or len(m) > 4 for m in mods):
            raise PacsQueryError('modality không hợp lệ', 'BAD_REQUEST')
        rows = _pacs_query().find_studies(pid, acc, args.get('date_from', ''), args.get('date_to', ''), mods)
    except PacsQueryError as exc:
        return _pacs_error(exc)
    return jsonify({'success': True, 'items': rows})


@app.route('/api/pacs/images', methods=['GET'])
@login_required
def api_pacs_images():
    """Danh sách ảnh (series + SOP) của một ca PACS."""
    try:
        rows = _pacs_query().find_images(_uid_arg('study_uid'))
    except PacsQueryError as exc:
        return _pacs_error(exc)
    return jsonify({'success': True, 'items': rows})


@app.route('/api/pacs/image.jpg', methods=['GET'])
@login_required
def api_pacs_image_jpg():
    """Một ảnh PACS (C-GET) đổi JPEG. max = cạnh dài tối đa (0 = gốc, hình thu nhỏ ~240); frame = khung (ảnh nhiều khung)."""
    try:
        study, series, sop = _uid_arg('study_uid'), _uid_arg('series_uid'), _uid_arg('sop_uid')
        max_px = int(request.args.get('max') or 0)
        frame = int(request.args.get('frame') or 0)
        if max_px < 0 or max_px > 8000 or frame < 0:
            raise PacsQueryError('max / frame không hợp lệ', 'BAD_REQUEST')
        ds = _pacs_query().get_instance(study, series, sop)
        data = dataset_to_jpeg(ds, max_px=max_px, frame=frame)
    except ValueError:
        return _pacs_error(PacsQueryError('max / frame phải là số', 'BAD_REQUEST'))
    except PacsQueryError as exc:
        return _pacs_error(exc)
    except Exception as exc:  # noqa: BLE001 - ảnh hỏng / định dạng lạ
        return _pacs_error(PacsQueryError(f'Không đổi được ảnh DICOM sang JPEG: {exc}', 'UNSUPPORTED'))
    resp = make_response(data)
    resp.headers['Content-Type'] = 'image/jpeg'
    resp.headers['Cache-Control'] = 'private, max-age=3600'
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    return resp


@app.route('/api/pacs/store-image', methods=['POST'])
@login_required
def api_pacs_store_image():
    """Gửi một ảnh JPEG (chụp ở ứng dụng tích hợp) lên PACS: đóng gói DICOM (US -> Ultrasound Image, khác -> Secondary
    Capture) theo AccessionNumber của chỉ định, C-STORE, ghi sổ đẩy ảnh như tải ảnh trên web."""
    import base64
    import binascii
    body = request.json if request.is_json and isinstance(request.json, dict) else {}
    try:
        pid = str(body.get('patient_id') or '').strip()
        acc = str(body.get('accession_number') or '').strip()
        if not _PID_RE.match(pid) or not _PID_RE.match(acc):
            raise PacsQueryError('Cần patient_id và accession_number hợp lệ', 'BAD_REQUEST')
        modality = str(body.get('modality') or 'OT').strip().upper()
        if not modality.isalnum() or len(modality) > 4:
            raise PacsQueryError('modality không hợp lệ', 'BAD_REQUEST')
        scope = _user_modality_scope()
        if scope is not None and modality not in scope:
            raise PacsQueryError(f'Không được gửi ảnh modality {modality}', 'BAD_REQUEST')
        study_uid = str(body.get('study_instance_uid') or '').strip()
        if study_uid and not _UID_RE.match(study_uid):
            raise PacsQueryError('study_instance_uid không hợp lệ', 'BAD_REQUEST')
        raw = str(body.get('image_b64') or '')
        raw = raw.split(',', 1)[1] if raw.startswith('data:') else raw
        if len(raw) > PACS_STORE_MAX_BYTES * 4 // 3 + 4:
            raise PacsQueryError('Ảnh quá lớn', 'BAD_REQUEST')
        try:
            data = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise PacsQueryError('image_b64 không hợp lệ', 'BAD_REQUEST') from exc
        if not data.startswith(b'\xff\xd8'):
            raise PacsQueryError('Chỉ nhận ảnh JPEG', 'BAD_REQUEST')
        try:
            number = max(1, min(int(body.get('instance_number') or 1), 9999))
        except (TypeError, ValueError):
            number = 1
    except PacsQueryError as exc:
        return _pacs_error(exc)
    if license_manager_ref:
        lic_ok, lic_reason = license_manager_ref.check_processing_allowed(modality)
        if not lic_ok:
            return jsonify({'success': False, 'code': 'LICENSE', 'message': lic_reason}), 403
    staging = app_config['paths']['dicom_staging_folder']
    os.makedirs(staging, exist_ok=True)
    safe_acc = ''.join(c for c in acc if c.isalnum())
    tmp = os.path.join(staging, f'erp_{safe_acc}_{number:03d}_{os.getpid()}_{threading.get_ident()}.jpg')
    with open(tmp, 'wb') as fh:
        fh.write(data)
    metadata = {
        'patient_id': pid, 'patient_name': str(body.get('patient_name') or '')[:64],
        'patient_birth_date': str(body.get('patient_birth_date') or ''), 'patient_sex': str(body.get('patient_sex') or ''),
        'accession_number': acc, 'modality': modality, 'study_description': str(body.get('study_description') or '')[:64],
        'series_number': 99, 'series_description': 'ERP capture', 'instance_number': number,
        'series_instance_uid': generate_deterministic_uid(f'SERIES_ERP_{acc}'),
    }
    if study_uid:
        metadata['study_instance_uid'] = study_uid
    name = f'ERP_{safe_acc}_{number:03d}.jpg'
    try:
        dicom_path, sop_uid = build_dicom_from_file(tmp, metadata, app_config)
    except DicomBuildError as exc:
        return jsonify({'success': False, 'code': 'BUILD', 'message': f'Lỗi đóng gói DICOM: {exc}'}), 400
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    ok, err = DicomSender(app_config['pacs'], logger_ref).send(dicom_path)
    _archive_quietly(dicom_path, app_config['paths']['processed_folder'] if ok else app_config['paths']['failed_folder'])
    if registry_ref:
        registry_ref.record_study(name, metadata, 'SUCCESS' if ok else 'FAILED', sop_instance_uid=sop_uid if ok else None,
                                  last_error=None if ok else err)
    if logger_ref:
        (logger_ref.info if ok else logger_ref.error)(
            f"[PACS store ERP] {name} ({_actor_label()}): {'thành công ' + sop_uid if ok else err}")
    if not ok:
        return jsonify({'success': False, 'code': 'PACS_ERROR', 'message': f'Lỗi gửi PACS: {err}'}), 502
    return jsonify({'success': True, 'sop_instance_uid': sop_uid, 'message': 'Đã gửi ảnh lên PACS'})


@app.route('/api/his/push-log/<int:push_id>/file', methods=['GET'])
@login_required
def api_his_push_file(push_id):
    try:
        row = _scoped_push_row(push_id)
        with open(row['archive_path'], 'rb') as f:
            raw = f.read()
    except OSError:
        return jsonify({'success': False, 'message': 'File HL7 lưu trữ không còn trên máy chủ'}), 404
    except Exception as exc:
        return _push_error_response(exc)
    row.pop('archive_path', None)
    return jsonify({'success': True, 'item': row, 'segments': parse_segments(raw)})


@app.route('/api/his/push-log/<int:push_id>/resend', methods=['POST'])
@login_required
def api_his_push_resend(push_id):
    try:
        row = _push_service().resend(push_id, _actor_label(), _user_modality_scope())
    except Exception as exc:
        return _push_error_response(exc)
    row.pop('archive_path', None)
    ok = row['status'] == 'SENT'
    return jsonify({'success': ok, 'item': row,
                    'message': 'Đã gửi lại lên PACS' if ok else f"Gửi lại chưa được: {row.get('last_error')}"})


@app.route('/api/his/push-log/<int:push_id>/cancel', methods=['POST'])
@login_required
def api_his_push_cancel(push_id):
    try:
        row = _push_service().cancel(push_id, _actor_label(), _user_modality_scope())
    except Exception as exc:
        return _push_error_response(exc)
    row.pop('archive_path', None)
    return jsonify({'success': True, 'item': row, 'message': 'Đã huỷ lần đẩy đang chờ'})


@app.route('/api/studies', methods=['GET'])
@login_required
def api_studies():
    if not registry_ref:
        return jsonify({'success': False, 'message': 'Registry chưa khởi tạo', 'studies': []})

    scope = _user_modality_scope()
    status_filter = request.args.get('status', 'ALL').strip()
    search = request.args.get('search', '').strip()

    try:
        studies = registry_ref.get_studies(status_filter=status_filter, search_keyword=search)
        if scope is not None:
            studies = [s for s in studies if (s.get('modality') or '').upper() in scope]
        return jsonify({'success': True, 'studies': studies})
    except Exception as exc:
        return jsonify({'success': False, 'message': f"Lỗi lấy lịch sử ca chụp: {exc}", 'studies': []})


def _archive_quietly(path, folder):
    """Dời file sang thư mục lưu; lỗi chỉ ghi log (không làm hỏng kết quả ca đã gửi PACS)."""
    try:
        move_to_folder(path, folder)
    except OSError as exc:
        if logger_ref:
            logger_ref.warning(f"[Web Upload] Không dời được {path} sang {folder}: {exc}")


@app.route('/api/upload-manual', methods=['POST'])
@login_required
def api_upload_manual():
    if not app_config:
        return jsonify({'success': False, 'message': 'Hệ thống chưa tải cấu hình'}), 500

    allowed_modalities = _user_allowed_modalities()

    uploaded_files = request.files.getlist('files') or request.files.getlist('file')
    if not uploaded_files or all(f.filename == '' for f in uploaded_files):
        return jsonify({'success': False, 'message': 'Chưa chọn file nào để tải lên'}), 400

    form_patient_id = request.form.get('patient_id', '').strip()
    form_patient_name = request.form.get('patient_name', '').strip()
    form_study_date = request.form.get('study_date', '').strip()
    form_accession_number = request.form.get('accession_number', '').strip()
    form_modality = request.form.get('modality', '').strip().upper()
    form_study_description = request.form.get('study_description', '').strip()
    form_study_instance_uid = request.form.get('study_instance_uid', '').strip()
    main_report_filename = request.form.get('main_report_filename', '').strip()

    # KTV / trạm máy chỉ được đẩy ca thuộc modality được phân công
    if allowed_modalities is not None:
        if form_modality and form_modality not in allowed_modalities:
            return jsonify({'success': False, 'message': f'Bạn không có quyền đẩy ca thuộc Modality [{form_modality}]'}), 403
        if not form_modality and allowed_modalities:
            form_modality = allowed_modalities[0]

    staging_dir = app_config.get('paths', {}).get('dicom_staging_folder', './data/dicom_staging')
    processed_dir = app_config.get('paths', {}).get('processed_folder', './data/processed')
    failed_dir = app_config.get('paths', {}).get('failed_folder', './data/failed')
    os.makedirs(staging_dir, exist_ok=True)
    default_value = app_config.get('metadata', {}).get('default_value', 'UNKNOWN')

    sender = DicomSender(app_config['pacs'], logger_ref)
    results = []
    success_count = 0
    attachment_counter = 2

    # Sinh StudyInstanceUID và SeriesInstanceUID chung cho toàn bộ batch file trong 1 lần đẩy
    batch_study_uid = form_study_instance_uid or generate_uid()
    batch_attachment_series_uid = generate_uid()

    # Tìm xem file nào là main report
    main_report_filename = _safe_upload_name(main_report_filename) if main_report_filename else ''
    has_explicit_main = any(_safe_upload_name(f.filename) == main_report_filename for f in uploaded_files if f and f.filename)

    # Cả batch thường cùng 1 bệnh nhân: tra RIS 1 lần cho mỗi PatientID thay vì mỗi file
    ris_cache = {}
    wl_client = WorklistClient(app_config['ris'], logger_ref) if app_config.get('ris', {}).get('enabled', False) else None

    for idx, file_obj in enumerate(uploaded_files):
        if not file_obj or file_obj.filename == '':
            continue

        filename = _safe_upload_name(file_obj.filename)
        ext = os.path.splitext(filename)[1].lower()
        if ext not in ('.png', '.jpg', '.jpeg', '.pdf'):
            results.append({'file': filename, 'success': False, 'message': f'Định dạng {ext} không hỗ trợ'})
            continue

        temp_input_path = dedupe_destination(os.path.join(staging_dir, f"upload_{filename}"))
        file_obj.save(temp_input_path)
        metadata = {}

        try:
            metadata, _ = extract_metadata_from_filename(filename, app_config['filename_pattern'], default_value)

            if form_patient_id:
                metadata['patient_id'] = form_patient_id
            if form_patient_name:
                metadata['patient_name'] = form_patient_name
            if form_study_date:
                metadata['study_date'] = form_study_date.replace('-', '')
            if form_accession_number:
                metadata['accession_number'] = form_accession_number
            if form_study_description:
                metadata['study_description'] = form_study_description
            if form_modality:
                metadata['modality'] = form_modality
            elif ext == '.pdf':
                metadata['modality'] = 'DOC'
            else:
                metadata['modality'] = 'OT'

            if license_manager_ref:
                lic_ok, lic_reason = license_manager_ref.check_processing_allowed(metadata['modality'])
                if not lic_ok:
                    os.remove(temp_input_path)
                    if logger_ref:
                        logger_ref.warning(f"[Web Upload] Từ chối {filename}: {lic_reason}")
                    results.append({'file': filename, 'success': False, 'license_error': True, 'message': lic_reason})
                    continue

            metadata['study_instance_uid'] = batch_study_uid

            # Xử lý phân định Phiếu Kết Quả chính vs Tài liệu đính kèm
            is_main = (filename == main_report_filename) or (not has_explicit_main and idx == 0)
            if is_main:
                metadata['instance_number'] = 1
                metadata['series_number'] = 1
                metadata['series_instance_uid'] = generate_uid()
                metadata['document_title'] = 'PHIẾU KẾT QUẢ CẬN LÂM SÀNG'
                metadata['series_description'] = 'Diagnostic Report'
            else:
                metadata['instance_number'] = attachment_counter
                attachment_counter += 1
                metadata['series_number'] = 2
                metadata['series_instance_uid'] = batch_attachment_series_uid
                metadata['document_title'] = f'Tài liệu đính kèm ({filename})'
                metadata['series_description'] = 'Attachment'

            if wl_client is not None and metadata.get('patient_id'):
                try:
                    pid = metadata['patient_id']
                    if pid not in ris_cache:
                        ris_cache[pid] = wl_client.lookup_patient(pid)
                    ris_data = ris_cache[pid]
                    if ris_data:
                        if not form_patient_name and ris_data.get('patient_name'):
                            metadata['patient_name'] = ris_data['patient_name']
                        if ris_data.get('patient_birth_date'):
                            metadata['patient_birth_date'] = ris_data['patient_birth_date']
                        if ris_data.get('patient_sex'):
                            metadata['patient_sex'] = ris_data['patient_sex']
                        if not form_accession_number and ris_data.get('accession_number'):
                            metadata['accession_number'] = ris_data['accession_number']
                except Exception as ris_err:
                    if logger_ref:
                        logger_ref.warning(f"Lỗi tra cứu RIS cho {filename}: {ris_err}")

            dicom_path, sop_uid = build_dicom_from_file(temp_input_path, metadata, app_config)
            dicom_filename = os.path.basename(dicom_path)
            success, send_err = sender.send(dicom_path)

            # File DICOM đi theo kết quả gửi (như luồng watcher/retry) — không để lại trong staging
            _archive_quietly(dicom_path, processed_dir if success else failed_dir)

            if success:
                is_unknown_meta = default_value in (metadata.get('patient_id'), metadata.get('accession_number'))
                if logger_ref:
                    if is_unknown_meta:
                        logger_ref.warning(f"[Web Upload] Đã đóng gói DICOM {dicom_filename} & gửi PACS thành công nhưng thiếu metadata (PatientID={metadata.get('patient_id')}, Accession={metadata.get('accession_number')}). File có thể nằm trong mục Unmatched trên PACS.")
                    else:
                        logger_ref.info(f"[Web Upload] Đã đóng gói DICOM {dicom_filename} & gửi PACS thành công cho {filename} (SOPInstanceUID={sop_uid})")
                move_to_folder(temp_input_path, processed_dir, filename)
                if registry_ref:
                    registry_ref.record_study(filename, metadata, 'SUCCESS', sop_instance_uid=sop_uid)

                success_msg = f'Đã đóng gói thành file DICOM [{dicom_filename}] & gửi PACS THÀNH CÔNG! (SOPInstanceUID: {sop_uid})'
                if is_unknown_meta:
                    success_msg += ' ⚠️ Cảnh báo: Thiếu Mã BN/Số CĐ, file có thể xếp vào Unmatched Studies trên PACS.'

                results.append({
                    'file': filename,
                    'dicom_file': dicom_filename,
                    'success': True,
                    'sop_instance_uid': sop_uid,
                    'message': success_msg
                })
                success_count += 1
            else:
                if logger_ref:
                    logger_ref.error(f"[Web Upload] Gửi PACS thất bại cho {filename}: {send_err}")
                move_to_folder(temp_input_path, failed_dir, filename)
                if registry_ref:
                    registry_ref.record_study(filename, metadata, 'FAILED', last_error=send_err)
                results.append({
                    'file': filename,
                    'success': False,
                    'message': f'Lỗi gửi PACS: {send_err}'
                })

        except DicomBuildError as build_err:
            if os.path.exists(temp_input_path):
                move_to_folder(temp_input_path, failed_dir, filename)
            if registry_ref:
                registry_ref.record_study(filename, metadata, 'FAILED', last_error=str(build_err))
            results.append({'file': filename, 'success': False, 'message': f'Lỗi đóng gói DICOM: {build_err}'})
        except Exception as exc:
            if os.path.exists(temp_input_path) and os.path.isfile(temp_input_path):
                try:
                    os.remove(temp_input_path)
                except Exception:
                    pass
            results.append({'file': filename, 'success': False, 'message': f'Lỗi xử lý: {exc}'})

    overall_success = (success_count == len(results)) and len(results) > 0
    return jsonify({
        'success': overall_success,
        'message': f"Đã gửi thành công {success_count}/{len(results)} file lên PACS.",
        'results': results
    })


@app.route('/api/logs', methods=['GET'])
@admin_required
def api_get_logs():
    log_folder = app_config.get('logging', {}).get('log_folder', './logs')
    log_path = os.path.join(log_folder, 'gateway.log')
    if not os.path.exists(log_path):
        return jsonify({'logs': ['Chưa có file log.']})

    try:
        # deque giữ 200 dòng mới nhất mà không nạp cả file log (có thể vài chục MB) vào RAM
        with open(log_path, 'r', encoding='utf-8', errors='ignore') as f:
            lines = deque(f, maxlen=200)
        return jsonify({'logs': [line.strip() for line in lines]})
    except Exception as exc:
        return jsonify({'logs': [f"Lỗi đọc file log: {exc}"]})


@app.route('/api/retry-now', methods=['POST'])
@login_required
def api_retry_now():
    if retry_worker_ref and hasattr(retry_worker_ref, 'trigger_immediate_scan'):
        retry_worker_ref.trigger_immediate_scan()
        return jsonify({'success': True, 'message': 'Đã gửi yêu cầu quét thử lại hàng đợi lập tức!'})
    return jsonify({'success': False, 'message': 'Tiến trình Retry Worker chưa sẵn sàng'}), 400


def run_web_server(config, cfg_path, retry_worker=None, logger=None, app_start_time=None, registry=None, license_mgr=None,
                   push_service=None):
    init_web_app(config, cfg_path, retry_worker, logger, app_start_time, registry, license_mgr, push_service)
    web_cfg = config.get('web_ui', {})
    host = web_cfg.get('host', '0.0.0.0')
    port = int(web_cfg.get('port', 5000))
    if logger:
        logger.info(f"Khởi chạy Production WSGI Server (Waitress) tại: http://{host if host != '0.0.0.0' else 'localhost'}:{port}")

    # Chạy WSGI Server Waitress đa luồng production
    try:
        import waitress
        waitress.serve(app, host=host, port=port, threads=8, channel_timeout=60)
    except ImportError:
        if logger:
            logger.warning("Thư viện 'waitress' chưa được cài đặt, fallback về Flask Server")
        app.run(host=host, port=port, debug=False, use_reloader=False)


def start_web_server_thread(config, cfg_path, retry_worker=None, logger=None, app_start_time=None, registry=None, license_mgr=None,
                            push_service=None):
    if not config.get('web_ui', {}).get('enabled', True):
        if logger:
            logger.info("Web UI đang bị tắt trong config.yaml (web_ui.enabled: false)")
        return None

    t = threading.Thread(
        target=run_web_server,
        args=(config, cfg_path, retry_worker, logger, app_start_time, registry, license_mgr, push_service),
        daemon=True
    )
    t.start()
    return t
