"""Đẩy chỉ định HL7 ORM^O01 lên FTP của PACS và theo dõi PACS nhận/lỗi.

Luồng:  HIS (chỉ đọc) -> hl7_builder -> data/hl7_sent/<ngày>/<file>.hl7 -> FTP /hl7
        -> PACS chuyển file sang /hl7good/YYYY/MM/DD/HH/ (và /hl7error/ nếu lỗi)
        -> Hl7PushWorker đối chiếu 2 thư mục này để cập nhật trạng thái.

An toàn:
- Không ghi gì về HIS.
- Mỗi file đặt vào /hl7 tạo một chỉ định thật trên PACS: không bao giờ upload file thử.
- Một chỉ định đang chờ gửi lại (QUEUED) không được đẩy thêm lần nữa (tránh trùng).
"""
import ftplib
import os
import posixpath
import threading
from datetime import datetime, timedelta

from hl7_builder import build_orm, hl7_file_name, parse_segments
from hl7_push_store import Hl7PushStore

KNOWN_SEGMENTS = ('MSH', 'EVN', 'PID', 'PV1', 'ORC', 'OBR', 'ZDS')
DEFAULT_BACKOFF = [60, 300, 900, 3600]


class Hl7PushError(Exception):
    """Lỗi nghiệp vụ khi đẩy (không đủ quyền, đang chờ gửi lại, tắt tính năng...)."""

    def __init__(self, message, code='ERROR'):
        super().__init__(message)
        self.code = code


class PacsFtp:
    """Phiên FTP tới PACS, kết nối lười (lần thao tác đầu tiên)."""

    def __init__(self, cfg: dict, password: str, ftp_factory=None):
        self.cfg = cfg or {}
        self.password = password or ''
        self._factory = ftp_factory or (lambda timeout: ftplib.FTP(timeout=timeout))
        self._ftp = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _conn(self):
        if self._ftp is None:
            host = str(self.cfg.get('ftp_host') or '').strip()
            if not host:
                raise ftplib.Error('Chưa cấu hình địa chỉ FTP PACS')
            ftp = self._factory(int(self.cfg.get('ftp_timeout_sec', 20)))
            ftp.encoding = 'utf-8'
            ftp.connect(host, int(self.cfg.get('ftp_port', 21)))
            ftp.login(str(self.cfg.get('ftp_user') or ''), self.password)
            ftp.set_pasv(bool(self.cfg.get('ftp_passive', True)))
            self._ftp = ftp
        return self._ftp

    def close(self):
        if self._ftp is not None:
            try:
                self._ftp.quit()
            except Exception:
                try:
                    self._ftp.close()
                except Exception:
                    pass
            self._ftp = None

    def upload(self, folder: str, name: str, data: bytes):
        """Đặt file vào thư mục nhận. ftp_atomic_rename: ghi <name>.tmp rồi đổi tên (PACS không đọc file dở)."""
        import io
        ftp = self._conn()
        target = posixpath.join(folder or '/', name)
        if self.cfg.get('ftp_atomic_rename'):
            tmp = target + '.tmp'
            ftp.storbinary(f'STOR {tmp}', io.BytesIO(data))
            try:
                ftp.rename(tmp, target)
                return target
            except ftplib.all_errors:
                try:
                    ftp.delete(tmp)
                except ftplib.all_errors:
                    pass
        ftp.storbinary(f'STOR {target}', io.BytesIO(data))
        return target

    def list_names(self, folder: str) -> set:
        """Tên file (không kèm đường dẫn) trong thư mục; thư mục chưa tồn tại -> rỗng."""
        try:
            entries = self._conn().nlst(folder)
        except ftplib.error_perm as exc:
            if str(exc).startswith(('550', '450')):
                return set()
            raise
        return {posixpath.basename(e.rstrip('/')) for e in entries if e}

    def read(self, path: str, limit: int = 65536) -> bytes:
        chunks = []

        def collect(block):
            if sum(len(c) for c in chunks) < limit:
                chunks.append(block)

        self._conn().retrbinary(f'RETR {path}', collect)
        return b''.join(chunks)[:limit]


def extract_pacs_error(raw: bytes) -> str:
    """Phần PACS nối thêm vào cuối file lỗi (exception Java)."""
    lines = [s.strip() for s in parse_segments(raw)]
    tail = [s for s in lines if s and not s.startswith(KNOWN_SEGMENTS) and not s.startswith('|')]
    return ' '.join(tail)[:1000] or 'PACS báo lỗi (không có mô tả)'


class Hl7PushService:
    def __init__(self, store: Hl7PushStore, config_getter, password_getter, his_client_factory,
                 archive_dir: str, logger=None, ftp_factory=None, clock=None):
        self.store = store
        self._config = config_getter
        self._password = password_getter
        self._his = his_client_factory
        self.archive_dir = archive_dir
        self.logger = logger
        self._ftp_factory = ftp_factory
        self._now = clock or datetime.now
        self._push_lock = threading.Lock()

    # ------------------------------------------------------------ cấu hình
    def cfg(self) -> dict:
        return dict((self._config() or {}).get('pacs_hl7') or {})

    def enabled(self) -> bool:
        return bool(self.cfg().get('enabled'))

    def _backoff(self):
        sched = ((self._config() or {}).get('retry') or {}).get('backoff_schedule_sec') or DEFAULT_BACKOFF
        return [int(x) for x in sched] or DEFAULT_BACKOFF

    def _max_attempts(self):
        return max(1, int(self.cfg().get('max_attempts', 5)))

    def ftp(self) -> PacsFtp:
        return PacsFtp(self.cfg(), self._password(), self._ftp_factory)

    def _log(self, level, msg):
        if self.logger:
            getattr(self.logger, level)(msg)

    # ------------------------------------------------------------ dựng bản tin
    def _resolve_control(self, clsyeucau_id, requested: str) -> str:
        requested = (requested or 'AUTO').upper()
        if requested in ('NW', 'XO'):
            return requested
        return 'XO' if self.store.has_delivered(clsyeucau_id) else 'NW'

    def _check_scope(self, order, scope):
        if scope is not None and (order.get('modality') or '') not in scope:
            raise Hl7PushError(
                f"Không có quyền đẩy chỉ định {order['clsyeucau_id']} (modality '{order.get('modality') or 'trống'}' "
                'ngoài phạm vi được phân công)', 'FORBIDDEN')

    def preview(self, clsyeucau_id, order_control='AUTO', scope=None) -> dict:
        """Bản tin mẫu (KHÔNG cấp mã MSH-10, không ghi gì)."""
        cfg = self.cfg()
        order = self._his().get_order_for_hl7(clsyeucau_id)
        self._check_scope(order, scope)
        control = self._resolve_control(clsyeucau_id, order_control)
        msg_id = self.store.peek_message_id(cfg.get('message_id_start', 900000001))
        now = self._now()
        data = build_orm(order, msg_id, now, control, cfg.get('sending_facility', 'HISBVTT'),
                         cfg.get('receiving_facility', 'PACSBVTT'))
        return {
            'clsyeucau_id': order['clsyeucau_id'], 'order_control': control, 'message_id': msg_id,
            'file_name': hl7_file_name(order['clsyeucau_id'], now, control),
            'segments': parse_segments(data), 'modality': order.get('modality') or '',
            'patient_id': order.get('patient_id'), 'patient_name': order.get('patient_name'),
            'service_name': order.get('service_name'), 'his_goi_pacs': order.get('his_goi_pacs', ''),
            'delivered_before': self.store.has_delivered(clsyeucau_id),
        }

    def _archive(self, name: str, data: bytes, now: datetime) -> str:
        folder = os.path.join(self.archive_dir, now.strftime('%Y%m%d'))
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name)
        with open(path, 'wb') as f:
            f.write(data)
        return path

    # ------------------------------------------------------------ đẩy
    def push_many(self, ids, user: str, order_control='AUTO', scope=None) -> list:
        if not self.enabled():
            raise Hl7PushError('Chức năng đẩy HL7 lên PACS đang tắt (pacs_hl7.enabled)', 'DISABLED')
        results = []
        his = self._his()
        with self._push_lock, self.ftp() as ftp:
            for cid in ids:
                try:
                    results.append(self._push_one(his, ftp, int(cid), user, order_control, scope))
                except Hl7PushError as exc:
                    results.append({'clsyeucau_id': cid, 'success': False, 'code': exc.code, 'message': str(exc)})
                except Exception as exc:  # lỗi HIS / dữ liệu
                    results.append({'clsyeucau_id': cid, 'success': False, 'code': 'ERROR', 'message': str(exc)})
        return results

    def _push_one(self, his, ftp: PacsFtp, cid: int, user: str, order_control, scope) -> dict:
        cfg = self.cfg()
        if self.store.has_pending(cid):
            raise Hl7PushError(f'Chỉ định {cid} đang chờ gửi lại tự động — không đẩy thêm', 'PENDING')
        order = his.get_order_for_hl7(cid)
        self._check_scope(order, scope)
        control = self._resolve_control(cid, order_control)
        msg_id = self.store.next_message_id(cfg.get('message_id_start', 900000001))
        now = self._now()
        data = build_orm(order, msg_id, now, control, cfg.get('sending_facility', 'HISBVTT'),
                         cfg.get('receiving_facility', 'PACSBVTT'))
        name = hl7_file_name(cid, now, control)
        archive = self._archive(name, data, now)
        push_id = self.store.create(
            clsyeucau_id=cid, yeucauchitiet_id=order.get('yeucauchitiet_id'), patient_id=order.get('patient_id'),
            patient_name=order.get('patient_name'), service_name=order.get('service_name'),
            modality=order.get('modality') or '', message_id=msg_id, order_control=control, file_name=name,
            archive_path=archive, status='QUEUED', sent_by=user,
        )
        ok, error = self._upload(ftp, name, data)
        row = self._after_attempt(push_id, 1, ok, error)
        self._log('info' if ok else 'warning',
                  f"[HL7] {user} đẩy {name} (MSH-10={msg_id}, BN {order.get('patient_id')}): "
                  + ('đã đặt lên FTP PACS' if ok else f'lỗi FTP — {error}'))
        if ok:
            message = 'Đã gửi lên PACS'
        elif row['status'] == 'QUEUED':
            message = f'Chưa gửi được ({error}) — sẽ tự thử lại'
        else:
            message = f'Gửi thất bại: {error}'
        return {'clsyeucau_id': cid, 'success': ok, 'push_id': push_id, 'status': row['status'],
                'order_control': control, 'message_id': msg_id, 'file_name': name, 'message': message}

    def _upload(self, ftp: PacsFtp, name: str, data: bytes):
        try:
            ftp.upload(self.cfg().get('ftp_folder') or '/hl7', name, data)
            return True, ''
        except Exception as exc:
            ftp.close()  # kết nối có thể đã hỏng -> lần sau mở lại
            return False, f'{type(exc).__name__}: {exc}'

    def _after_attempt(self, push_id, attempts, ok, error) -> dict:
        now = self._now()
        if ok:
            self.store.update(push_id, status='SENT', attempts=attempts, sent_at=now.isoformat(timespec='seconds'),
                              last_error='', next_attempt_at=None)
        elif attempts >= self._max_attempts():
            self.store.update(push_id, status='FAILED', attempts=attempts, last_error=error, next_attempt_at=None)
        else:
            sched = self._backoff()
            delay = sched[min(attempts - 1, len(sched) - 1)]
            self.store.update(push_id, status='QUEUED', attempts=attempts, last_error=error,
                              next_attempt_at=(now + timedelta(seconds=delay)).isoformat(timespec='seconds'))
        return self.store.get(push_id)

    def resend(self, push_id: int, user: str, scope=None) -> dict:
        """Gửi lại ngay file đã lưu của một lần đẩy QUEUED/FAILED (cùng nội dung, cùng MSH-10)."""
        row = self.store.get(push_id)
        if not row:
            raise Hl7PushError('Không tìm thấy lần đẩy', 'NOT_FOUND')
        if scope is not None and (row.get('modality') or '') not in scope:
            raise Hl7PushError('Không có quyền với chỉ định này', 'FORBIDDEN')
        if row['status'] not in ('QUEUED', 'FAILED'):
            raise Hl7PushError('Chỉ gửi lại được lần đẩy đang chờ hoặc thất bại — dùng "Chuyển dữ liệu" để đẩy bản mới', 'INVALID')
        if not self.enabled():
            raise Hl7PushError('Chức năng đẩy HL7 lên PACS đang tắt', 'DISABLED')
        with self._push_lock, self.ftp() as ftp:
            return self._retry_row(ftp, row, user)

    def _retry_row(self, ftp, row, user) -> dict:
        try:
            with open(row['archive_path'], 'rb') as f:
                data = f.read()
        except OSError as exc:
            self.store.update(row['id'], status='FAILED', last_error=f'Mất file lưu trữ: {exc}')
            return self.store.get(row['id'])
        ok, error = self._upload(ftp, row['file_name'], data)
        updated = self._after_attempt(row['id'], int(row['attempts'] or 0) + 1, ok, error)
        self._log('info' if ok else 'warning', f"[HL7] Gửi lại {row['file_name']} ({user}): "
                  + ('thành công' if ok else f"lỗi — {error} (trạng thái {updated['status']})"))
        return updated

    def cancel(self, push_id: int, user: str, scope=None) -> dict:
        row = self.store.get(push_id)
        if not row:
            raise Hl7PushError('Không tìm thấy lần đẩy', 'NOT_FOUND')
        if scope is not None and (row.get('modality') or '') not in scope:
            raise Hl7PushError('Không có quyền với chỉ định này', 'FORBIDDEN')
        if row['status'] not in ('QUEUED', 'FAILED'):
            raise Hl7PushError('Chỉ huỷ được lần đẩy chưa tới PACS', 'INVALID')
        self.store.update(push_id, status='CANCELLED', next_attempt_at=None,
                          last_error=f"Huỷ bởi {user}: {row.get('last_error') or ''}".strip())
        self._log('info', f"[HL7] {user} huỷ lần đẩy {row['file_name']}")
        return self.store.get(push_id)

    # ------------------------------------------------------------ nền
    def run_retry_cycle(self) -> int:
        if not self.enabled():
            return 0
        rows = self.store.due_for_retry(self._now())
        if not rows:
            return 0
        with self._push_lock, self.ftp() as ftp:
            for row in rows:
                self._retry_row(ftp, row, 'tự động')
        return len(rows)

    def run_ack_cycle(self) -> int:
        cfg = self.cfg()
        if not self.enabled() or not cfg.get('ack_enabled', True):
            return 0
        rows = self.store.awaiting_ack(int(cfg.get('ack_window_hours', 6)), self._now())
        changed = 0
        if rows:
            good_root = (cfg.get('ack_good_folder') or '/hl7good').rstrip('/')
            error_root = (cfg.get('ack_error_folder') or '/hl7error').rstrip('/')
            with self.ftp() as ftp:
                error_names = ftp.list_names(error_root)
                good_cache = {}
                for row in rows:
                    base = row['file_name'][:-4] if row['file_name'].endswith('.hl7') else row['file_name']
                    err = next((n for n in error_names if n.startswith(base)), None)
                    if err:
                        try:
                            message = extract_pacs_error(ftp.read(posixpath.join(error_root, err)))
                        except Exception as exc:
                            message = f'PACS báo lỗi (không đọc được chi tiết: {exc})'
                        self.store.update(row['id'], status='PACS_ERROR', pacs_error=message,
                                          ack_at=self._now().isoformat(timespec='seconds'))
                        self._log('warning', f"[HL7] PACS báo lỗi {row['file_name']}: {message[:200]}")
                        changed += 1
                        continue
                    if row['status'] != 'SENT':
                        continue
                    for folder in self._good_folders(good_root, row['sent_at']):
                        if folder not in good_cache:
                            good_cache[folder] = ftp.list_names(folder)
                        if row['file_name'] in good_cache[folder]:
                            self.store.update(row['id'], status='PACS_OK',
                                              ack_at=self._now().isoformat(timespec='seconds'))
                            changed += 1
                            break
        self.store.expire_unacknowledged(int(cfg.get('ack_window_hours', 6)), self._now())
        return changed

    @staticmethod
    def _good_folders(root, sent_at):
        """PACS lưu theo giờ xử lý (giờ địa phương): xét giờ gửi, giờ trước và giờ sau."""
        try:
            t = datetime.fromisoformat(sent_at)
        except (TypeError, ValueError):
            return []
        return [f"{root}/{(t + timedelta(hours=d)).strftime('%Y/%m/%d/%H')}" for d in (0, 1, -1)]


class Hl7PushWorker(threading.Thread):
    """Luồng nền: gửi lại lần đẩy lỗi FTP và đối chiếu phản hồi PACS. Đọc cấu hình mỗi vòng
    (bật/tắt trên Web có hiệu lực ngay, không cần khởi động lại)."""

    def __init__(self, service: Hl7PushService, logger=None, tick_sec: int = 15):
        super().__init__(daemon=True, name='Hl7PushWorker')
        self.service = service
        self.logger = logger
        self.tick_sec = tick_sec
        self._stop_event = threading.Event()
        self._last_retry = 0.0
        self._last_ack = 0.0

    def stop(self):
        self._stop_event.set()

    def run(self):
        import time
        while not self._stop_event.wait(self.tick_sec):
            cfg = self.service.cfg()
            if not cfg.get('enabled'):
                continue
            now = time.monotonic()
            try:
                if now - self._last_retry >= int(cfg.get('retry_interval_sec', 60)):
                    self._last_retry = now
                    self.service.run_retry_cycle()
                if now - self._last_ack >= int(cfg.get('ack_interval_sec', 60)):
                    self._last_ack = now
                    self.service.run_ack_cycle()
            except Exception as exc:
                if self.logger:
                    self.logger.warning(f'[HL7] Lỗi luồng nền đẩy/đối chiếu PACS: {exc}')
