"""Nhật ký đẩy chỉ định HL7 lên PACS (SQLite) — trạng thái RIÊNG của Gateway, không ghi về HIS.

Trạng thái một lần đẩy:
    QUEUED      chưa upload được (lỗi FTP) — chờ thử lại theo lịch backoff
    SENT        đã đặt file vào thư mục /hl7 của PACS, chờ PACS xử lý
    PACS_OK     PACS đã nhận (file xuất hiện ở /hl7good)
    PACS_ERROR  PACS báo lỗi (file ở /hl7error, kèm câu lỗi)
    FAILED      hết số lần thử upload
    CANCELLED   người dùng huỷ lần đẩy đang chờ
"""
import os
import sqlite3
import threading
from datetime import datetime, timedelta

STATUSES = ('QUEUED', 'SENT', 'PACS_OK', 'PACS_ERROR', 'FAILED', 'CANCELLED')
# Lần đẩy đã tới PACS (dùng để chọn NW/XO cho lần sau)
DELIVERED_STATUSES = ('SENT', 'PACS_OK', 'PACS_ERROR')
STATUS_PRIORITY = {'PACS_OK': 6, 'SENT': 5, 'PACS_ERROR': 4, 'QUEUED': 3, 'FAILED': 2, 'CANCELLED': 1}

_COLUMNS = (
    'id', 'clsyeucau_id', 'yeucauchitiet_id', 'patient_id', 'patient_name', 'service_name', 'modality',
    'message_id', 'order_control', 'file_name', 'archive_path', 'status', 'attempts', 'last_error',
    'pacs_error', 'sent_by', 'created_at', 'sent_at', 'ack_at', 'next_attempt_at', 'updated_at',
)


def _now():
    return datetime.now().isoformat(timespec='seconds')


class Hl7PushStore:
    def __init__(self, db_path):
        os.makedirs(os.path.dirname(os.path.abspath(db_path)) or '.', exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False, timeout=15)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS hl7_push_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    clsyeucau_id INTEGER NOT NULL,
                    yeucauchitiet_id INTEGER,
                    patient_id TEXT,
                    patient_name TEXT,
                    service_name TEXT,
                    modality TEXT,
                    message_id INTEGER NOT NULL UNIQUE,
                    order_control TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    archive_path TEXT,
                    status TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    pacs_error TEXT,
                    sent_by TEXT,
                    created_at TEXT NOT NULL,
                    sent_at TEXT,
                    ack_at TEXT,
                    next_attempt_at TEXT,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_hl7_push_order ON hl7_push_log(clsyeucau_id, id);
                CREATE INDEX IF NOT EXISTS idx_hl7_push_status ON hl7_push_log(status, next_attempt_at);
                CREATE INDEX IF NOT EXISTS idx_hl7_push_created ON hl7_push_log(created_at);
                CREATE TABLE IF NOT EXISTS hl7_counter (
                    name TEXT PRIMARY KEY,
                    value INTEGER NOT NULL
                );
                """
            )
            self._conn.execute('PRAGMA journal_mode=WAL')
            self._conn.commit()

    def close(self):
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------- MSH-10
    def next_message_id(self, start: int) -> int:
        """Cấp mã MSH-10 tăng dần, không bao giờ trùng, không nhỏ hơn ``start`` (nguyên tử)."""
        start = int(start)
        with self._lock:
            cur = self._conn.cursor()
            cur.execute('BEGIN IMMEDIATE')
            try:
                row = cur.execute("SELECT value FROM hl7_counter WHERE name = 'message_id'").fetchone()
                used = cur.execute('SELECT MAX(message_id) FROM hl7_push_log').fetchone()[0] or 0
                value = max(start, (row[0] + 1) if row else start, used + 1)
                cur.execute("INSERT OR REPLACE INTO hl7_counter(name, value) VALUES ('message_id', ?)", (value,))
                self._conn.commit()
                return value
            except Exception:
                self._conn.rollback()
                raise

    def peek_message_id(self, start: int) -> int:
        with self._lock:
            row = self._conn.execute("SELECT value FROM hl7_counter WHERE name = 'message_id'").fetchone()
            used = self._conn.execute('SELECT MAX(message_id) FROM hl7_push_log').fetchone()[0] or 0
        return max(int(start), (row[0] + 1) if row else int(start), used + 1)

    # ------------------------------------------------------------- ghi
    def create(self, **fields) -> int:
        now = _now()
        data = {k: fields.get(k) for k in _COLUMNS if k != 'id'}
        data['created_at'] = data.get('created_at') or now
        data['updated_at'] = now
        data['attempts'] = data.get('attempts') or 0
        cols = [k for k in data]
        with self._lock:
            cur = self._conn.execute(
                f"INSERT INTO hl7_push_log ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                [data[k] for k in cols],
            )
            self._conn.commit()
            return cur.lastrowid

    def update(self, push_id: int, **fields):
        fields = {k: v for k, v in fields.items() if k in _COLUMNS and k != 'id'}
        if not fields:
            return
        fields['updated_at'] = _now()
        with self._lock:
            self._conn.execute(
                f"UPDATE hl7_push_log SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                [*fields.values(), int(push_id)],
            )
            self._conn.commit()

    # ------------------------------------------------------------- đọc
    def get(self, push_id: int):
        with self._lock:
            row = self._conn.execute('SELECT * FROM hl7_push_log WHERE id = ?', (int(push_id),)).fetchone()
        return dict(row) if row else None

    def has_delivered(self, clsyeucau_id) -> bool:
        ph = ','.join('?' * len(DELIVERED_STATUSES))
        with self._lock:
            row = self._conn.execute(
                f'SELECT 1 FROM hl7_push_log WHERE clsyeucau_id = ? AND status IN ({ph}) LIMIT 1',
                (int(clsyeucau_id), *DELIVERED_STATUSES),
            ).fetchone()
        return row is not None

    def has_pending(self, clsyeucau_id) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM hl7_push_log WHERE clsyeucau_id = ? AND status = 'QUEUED' LIMIT 1",
                (int(clsyeucau_id),),
            ).fetchone()
        return row is not None

    def summary_for_orders(self, clsyeucau_ids) -> dict:
        """clsyeucau_id -> {status, count, last_*} của lần đẩy gần nhất (cho bảng danh sách)."""
        ids = sorted({int(i) for i in clsyeucau_ids or [] if str(i).strip().lstrip('-').isdigit()})
        result = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            ph = ','.join('?' * len(chunk))
            with self._lock:
                rows = self._conn.execute(
                    f"""SELECT * FROM hl7_push_log WHERE clsyeucau_id IN ({ph}) ORDER BY id""", chunk,
                ).fetchall()
            for r in rows:
                r = dict(r)
                info = result.setdefault(r['clsyeucau_id'], {'count': 0, 'delivered': False})
                info['count'] += 1
                info['delivered'] = info['delivered'] or r['status'] in DELIVERED_STATUSES
                info.update({
                    'last_id': r['id'], 'status': r['status'], 'order_control': r['order_control'],
                    'message_id': r['message_id'], 'sent_at': r['sent_at'] or r['created_at'],
                    'sent_by': r['sent_by'], 'error': r['pacs_error'] or r['last_error'] or '',
                    'modality': r['modality'] or '', 'ack_at': r['ack_at'] or '',
                })
        return result

    def list(self, clsyeucau_id=None, status=None, date_from=None, date_to=None, keyword=None,
             modalities=None, limit=500) -> list:
        sql, params = 'SELECT * FROM hl7_push_log WHERE 1=1', []
        if clsyeucau_id not in (None, ''):
            sql += ' AND clsyeucau_id = ?'
            params.append(int(clsyeucau_id))
        if status and status != 'ALL':
            sql += ' AND status = ?'
            params.append(status)
        if date_from:
            sql += ' AND created_at >= ?'
            params.append(f'{date_from}T00:00:00')
        if date_to:
            sql += ' AND created_at <= ?'
            params.append(f'{date_to}T23:59:59')
        if keyword:
            kw = f'%{keyword}%'
            sql += ' AND (patient_id LIKE ? OR patient_name LIKE ? OR CAST(clsyeucau_id AS TEXT) LIKE ? OR file_name LIKE ?)'
            params.extend([kw, kw, kw, kw])
        if modalities is not None:
            mods = sorted(modalities)
            if not mods:
                return []
            sql += f" AND modality IN ({','.join('?' * len(mods))})"
            params.extend(mods)
        sql += ' ORDER BY id DESC LIMIT ?'
        params.append(int(limit))
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def due_for_retry(self, now: datetime = None) -> list:
        now = (now or datetime.now()).isoformat(timespec='seconds')
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM hl7_push_log WHERE status = 'QUEUED' AND (next_attempt_at IS NULL OR next_attempt_at <= ?) "
                'ORDER BY id LIMIT 50', (now,),
            ).fetchall()
        return [dict(r) for r in rows]

    def awaiting_ack(self, within_hours: int = 6, now: datetime = None) -> list:
        """Lần đẩy cần đối chiếu thư mục PACS: SENT (chờ) + PACS_OK gần đây (PACS có thể ghi /hl7error sau /hl7good)."""
        now = now or datetime.now()
        since = (now - timedelta(hours=within_hours)).isoformat(timespec='seconds')
        recheck = (now - timedelta(minutes=30)).isoformat(timespec='seconds')
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM hl7_push_log WHERE (status = 'SENT' AND sent_at >= ?) "
                "OR (status = 'PACS_OK' AND sent_at >= ?) ORDER BY id", (since, recheck),
            ).fetchall()
        return [dict(r) for r in rows]

    def expire_unacknowledged(self, within_hours: int = 6, now: datetime = None) -> int:
        """SENT quá lâu không thấy ở /hl7good lẫn /hl7error -> giữ SENT nhưng ghi chú để người dùng kiểm tra."""
        now = now or datetime.now()
        since = (now - timedelta(hours=within_hours)).isoformat(timespec='seconds')
        with self._lock:
            cur = self._conn.execute(
                "UPDATE hl7_push_log SET last_error = ?, updated_at = ? WHERE status = 'SENT' AND sent_at < ? "
                "AND (last_error IS NULL OR last_error = '')",
                (f'Không thấy phản hồi của PACS sau {within_hours} giờ — kiểm tra thủ công trên PACS', _now(), since),
            )
            self._conn.commit()
            return cur.rowcount

    def counts(self, date_str=None) -> dict:
        sql, params = 'SELECT status, COUNT(*) AS n FROM hl7_push_log', []
        if date_str:
            sql += ' WHERE created_at LIKE ?'
            params.append(f'{date_str}%')
        sql += ' GROUP BY status'
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        result = {s: 0 for s in STATUSES}
        result.update({r['status']: r['n'] for r in rows})
        result['total'] = sum(r['n'] for r in rows)
        return result
