"""Mã hoá các mật khẩu kết nối lưu trong config.yaml (HIS SQL, FTP PACS).

- Giá trị đã mã hoá có tiền tố ``enc:`` (Fernet/AES-128-CBC + HMAC).
- Khoá riêng từng máy, tự sinh tại ``data/.config_key`` (thư mục data/ không bị
  bộ cài / bản vá ghi đè -> nâng cấp không mất khoá).
- Mục đích: không để lộ mật khẩu dạng rõ khi copy/gửi/chụp màn hình config.yaml
  hoặc khi Web Dashboard trả cấu hình về trình duyệt (luôn che bằng MASK).
"""
import copy
import os

from cryptography.fernet import Fernet, InvalidToken

ENC_PREFIX = 'enc:'
MASK = '********'
KEY_FILENAME = '.config_key'

# (mục, khoá) trong config.yaml chứa mật khẩu cần mã hoá
SECRET_FIELDS = (
    ('his', 'password'),
    ('pacs_hl7', 'ftp_password'),
)


class SecretError(Exception):
    pass


def data_dir_for(config_path: str) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(config_path)), 'data')


def _load_or_create_key(data_dir: str) -> bytes:
    os.makedirs(data_dir, exist_ok=True)
    key_path = os.path.join(data_dir, KEY_FILENAME)
    if os.path.exists(key_path):
        with open(key_path, 'rb') as f:
            key = f.read().strip()
        if key:
            return key
    key = Fernet.generate_key()
    with open(key_path, 'wb') as f:
        f.write(key)
    return key


def is_encrypted(value) -> bool:
    return isinstance(value, str) and value.startswith(ENC_PREFIX)


def encrypt_secret(plain: str, data_dir: str) -> str:
    token = Fernet(_load_or_create_key(data_dir)).encrypt(plain.encode('utf-8'))
    return ENC_PREFIX + token.decode('ascii')


def decrypt_secret(value, data_dir: str) -> str:
    """Giải mã giá trị ``enc:...``; giá trị chưa mã hoá được trả lại nguyên vẹn."""
    if value is None:
        return ''
    if not is_encrypted(value):
        return str(value)
    try:
        return Fernet(_load_or_create_key(data_dir)).decrypt(value[len(ENC_PREFIX):].encode('ascii')).decode('utf-8')
    except InvalidToken as exc:
        raise SecretError(
            'Không giải mã được mật khẩu trong config.yaml (khoá data/.config_key đã đổi?). '
            'Hãy nhập lại mật khẩu trên Web Dashboard.'
        ) from exc


def protect_config_secrets(config: dict, data_dir: str) -> bool:
    """Mã hoá tại chỗ mọi mật khẩu đang để dạng rõ. Trả về True nếu có thay đổi."""
    changed = False
    for section, key in SECRET_FIELDS:
        sec = config.get(section)
        if not isinstance(sec, dict):
            continue
        value = sec.get(key)
        if isinstance(value, str) and value and value != MASK and not is_encrypted(value):
            sec[key] = encrypt_secret(value, data_dir)
            changed = True
    return changed


def masked_config(config: dict) -> dict:
    """Bản sao cấu hình để trả về trình duyệt: mật khẩu (nếu có) thay bằng MASK."""
    result = copy.deepcopy(config or {})
    for section, key in SECRET_FIELDS:
        sec = result.get(section)
        if isinstance(sec, dict) and sec.get(key):
            sec[key] = MASK
    return result


def restore_masked_secrets(new_config: dict, old_config: dict) -> None:
    """Trình duyệt gửi lại MASK (người dùng không đổi mật khẩu) -> giữ giá trị cũ."""
    for section, key in SECRET_FIELDS:
        sec = (new_config or {}).get(section)
        if isinstance(sec, dict) and sec.get(key) == MASK:
            sec[key] = ((old_config or {}).get(section) or {}).get(key, '')
