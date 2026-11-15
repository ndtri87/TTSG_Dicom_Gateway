"""Giai đoạn 4 — So khớp HL7 do Gateway dựng với file HIS thật trong HIS_HL7_CLS_ARCHIVE.

CHỈ ĐỌC: đọc HIS bằng tài khoản read-only (config.yaml), đọc file trong thư mục archive.
Không upload, không ghi gì về HIS / PACS.

    python tools/compare_hl7_archive.py --config config.yaml --count 300 --pattern "*_2026*_NW.hl7"
    python tools/compare_hl7_archive.py --config config.yaml --count 200 --days 60
    python tools/compare_hl7_archive.py --config config.yaml --ids 3238740,3022292

Với mỗi chỉ định: lấy file *_NW.hl7 mới nhất của HIS, dựng lại bằng hl7_builder với cùng
MSH-10 và cùng thời điểm ORC, rồi so từng trường. Khác biệt chấp nhận được (không tính lỗi):
  - EVN-2 (HIS lấy giờ lệch vài giây so với ORC)
  - OBR-13 khi file HIS có CR/LF (Gateway đã lọc) — so sau khi chuẩn hoá khoảng trắng
Khác biệt còn lại thường do dữ liệu HIS thay đổi SAU khi gửi (sửa địa chỉ, thêm chẩn đoán...).
"""
import argparse
import glob
import os
import random
import re
import sys
from collections import Counter
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from his_client import HisClient, HisError  # noqa: E402
from hl7_builder import build_orm_segments, clean_field  # noqa: E402
from secret_store import data_dir_for, decrypt_secret  # noqa: E402
from utils import load_config  # noqa: E402

DEFAULT_ARCHIVE = r'D:\FPT\PACS\HIS_HL7_CLS_ARCHIVE'
NAME_RE = re.compile(r'^(\d+)_(\d{14})_(NW|XO)\.hl7$', re.I)


def find_files(archive, cid):
    """Tìm file theo tiền tố mà không liệt kê cả thư mục (~330.000 file)."""
    pattern = os.path.join(archive, f'{cid}_*.hl7')
    try:
        import win32file  # FindFirstFile lọc phía hệ thống tệp -> nhanh
        return [os.path.join(archive, f[8]) for f in win32file.FindFilesW(pattern)]
    except ImportError:
        return glob.glob(pattern)


def split_his_file(raw: bytes):
    """Segment HIS phân tách bằng '\\r' đơn; xuống dòng lọt trong dữ liệu là '\\r\\n' hoặc '\\n'."""
    text = raw.decode('utf-8', errors='replace')
    text = re.sub(r'(\r\n|\n)', ' ', text.rstrip('\r\n'))
    return [s for s in text.split('\r') if s.strip()]


def compare(cid, path, client, facilities):
    raw = open(path, 'rb').read()
    real = split_his_file(raw)
    seg = {s[:3]: s.split('|') for s in real}
    if 'MSH' not in seg or 'ORC' not in seg:
        return None, ['file HIS không đủ segment']
    msg_id = seg['MSH'][9]
    m = re.search(r'\^\^\^(\d{14})', seg['ORC'][7] if len(seg['ORC']) > 7 else '')
    now = datetime.strptime(m.group(1), '%Y%m%d%H%M%S') if m else datetime.now()
    control = seg['ORC'][1]
    order = client.get_order_for_hl7(cid)
    ours = {s[:3]: s.split('|') for s in build_orm_segments(order, msg_id, now, control, *facilities)}
    diffs = []
    for name in ('MSH', 'EVN', 'PID', 'PV1', 'ORC', 'OBR', 'ZDS'):
        a, b = seg.get(name), ours.get(name)
        if a is None or b is None:
            diffs.append(f'{name}: thiếu segment')
            continue
        for i in range(max(len(a), len(b))):
            x = a[i] if i < len(a) else ''
            y = b[i] if i < len(b) else ''
            if name == 'EVN' and i == 2:
                continue
            if name == 'OBR' and i == 13:
                x = clean_field(x)
            if x != y:
                diffs.append(f'{name}-{i}: HIS={x!r} GW={y!r}')
        if len(a) != len(b):
            diffs.append(f'{name}: số trường HIS={len(a)} GW={len(b)}')
    return ('\r\n' in raw.decode('utf-8', 'replace').rstrip('\r\n')), diffs


def sample_ids_from_archive(archive, pattern, count, rng):
    """Chọn ngẫu nhiên chỉ định từ chính archive (máy trạm chỉ lưu file do nó sinh ra)."""
    names = [os.path.basename(p) for p in find_files_pattern(archive, pattern)]
    ids = sorted({int(m.group(1)) for m in map(NAME_RE.match, names) if m and m.group(3).upper() == 'NW'})
    rng.shuffle(ids)
    return ids[:count]


def find_files_pattern(archive, pattern):
    try:
        import win32file
        return [os.path.join(archive, f[8]) for f in win32file.FindFilesW(os.path.join(archive, pattern))]
    except ImportError:
        return glob.glob(os.path.join(archive, pattern))


def sample_ids(client, count, days, rng):
    picked, today = [], date.today()
    tries = 0
    while len(picked) < count and tries < days * 2:
        tries += 1
        d = today - timedelta(days=rng.randint(1, days))
        try:
            rows = client.list_orders(d, d)
        except HisError as exc:
            print(f'  ! {d}: {exc}')
            continue
        rows = [r for r in rows if r['his_sent']]
        rng.shuffle(rows)
        picked.extend(r['clsyeucau_id'] for r in rows[:max(1, count // 10)])
    return list(dict.fromkeys(picked))[:count]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--config', default='config.yaml')
    ap.add_argument('--archive', default=DEFAULT_ARCHIVE)
    ap.add_argument('--count', type=int, default=200)
    ap.add_argument('--days', type=int, default=60)
    ap.add_argument('--seed', type=int, default=None)
    ap.add_argument('--ids', default='')
    ap.add_argument('--pattern', default='', help="lấy mẫu từ archive theo mẫu tên, vd '*_2026*_NW.hl7'")
    ap.add_argument('--show', type=int, default=15, help='số ví dụ khác biệt in ra')
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')

    cfg = load_config(args.config)
    his_cfg = dict(cfg.get('his') or {})
    client = HisClient(his_cfg, decrypt_secret(his_cfg.get('password'), data_dir_for(args.config)))
    hl7 = cfg.get('pacs_hl7') or {}
    facilities = (hl7.get('sending_facility', 'HISBVTT'), hl7.get('receiving_facility', 'PACSBVTT'))
    rng = random.Random(args.seed)

    ids = [int(x) for x in args.ids.split(',') if x.strip()]
    if not ids and args.pattern:
        ids = sample_ids_from_archive(args.archive, args.pattern, args.count, rng)
    if not ids:
        ids = sample_ids(client, args.count, args.days, rng)
    print(f'So khớp {len(ids)} chỉ định với {args.archive}')
    stats, field_counter, examples = Counter(), Counter(), []
    for cid in ids:
        files = sorted((p for p in find_files(args.archive, cid) if NAME_RE.match(os.path.basename(p))
                        and NAME_RE.match(os.path.basename(p)).group(3).upper() == 'NW'), key=os.path.basename)
        if not files:
            stats['không có file HIS'] += 1
            continue
        try:
            had_crlf, diffs = compare(cid, files[-1], client, facilities)
        except HisError as exc:
            stats['lỗi HIS'] += 1
            examples.append((cid, [str(exc)]))
            continue
        if had_crlf:
            stats['file HIS có CR/LF (Gateway đã lọc)'] += 1
        if diffs:
            stats['khác'] += 1
            for d in diffs:
                field_counter[d.split(':')[0]] += 1
            examples.append((cid, diffs))
        else:
            stats['KHỚP'] += 1
    compared = stats['KHỚP'] + stats['khác']
    print('\n=== KẾT QUẢ ===')
    for k, v in stats.most_common():
        print(f'  {k}: {v}')
    if compared:
        print(f'  Tỉ lệ khớp: {stats["KHỚP"] / compared:.1%} ({stats["KHỚP"]}/{compared})')
    if field_counter:
        print('\nTrường khác nhiều nhất:')
        for k, v in field_counter.most_common(15):
            print(f'  {k}: {v}')
    for cid, diffs in examples[:args.show]:
        print(f'\n- {cid}:')
        for d in diffs[:6]:
            print(f'    {d}')
    return 0 if stats['khác'] == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
