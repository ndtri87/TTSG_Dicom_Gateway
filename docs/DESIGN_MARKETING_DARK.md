# DESIGN_MARKETING_DARK.md — Theme tối (navy/glass) cho trang tài liệu & marketing

> ⚠️ Từ 15/11/2026 ứng dụng web (index.html, login.html) đã chuyển sang giao diện kiểu Odoo — xem [../DESIGN.md](../DESIGN.md). Tài liệu này chỉ còn áp dụng cho `docs/index.html` và `docs/product_showcase.html`. Các dòng tham chiếu `templates/*.html` bên dưới là lịch sử.

> Mục đích tài liệu này: tổng hợp **toàn bộ CSS / design language** đang được dùng trong hệ thống TTSG DICOM Gateway (dashboard vận hành, trang đăng nhập, trang tài liệu/marketing) thành một bản mô tả độc lập với codebase, để một AI hoặc lập trình viên khác có thể đọc và **tái tạo/áp dụng chính xác phong cách này cho một hệ thống khác**, mà không cần xem mã nguồn gốc.
>
> Đây là một **dark medical/tech dashboard theme** — nền xanh navy đậm (deep navy), glassmorphism (kính mờ), viền phát sáng xanh cyan tinh tế, đơn sắc (monochrome blue), không dùng màu sắc sặc sỡ. Cảm giác: "HUD y tế chuyên nghiệp, nghiêm túc, độ tin cậy cao".

---

## 1. Triết lý thiết kế (Design Philosophy)

- **Monochrome blue, không phô trương**: toàn bộ hệ thống xoay quanh MỘT tông màu chủ đạo — xanh navy đậm (`#0d3880`) và xanh cyan sáng (`#5acce6`) làm điểm nhấn. Các màu chức năng (success/warning/danger) chỉ xuất hiện khi thực sự cần biểu thị trạng thái, luôn ở dạng "tinted" (nền mờ + viền mờ + chữ sáng), không bao giờ dùng màu nền đặc, chói.
- **Dark-first, glass-morphism**: nền tối tuyệt đối (near-black navy), các khối nội dung ("card") là các mặt kính mờ (`backdrop-filter: blur()`) nổi trên nền, viền là các đường sáng mờ (`rgba` xanh) tạo cảm giác "phát sáng nhẹ" (subtle glow) chứ không dùng đường viền đặc.
- **Độ tương phản có thứ bậc rõ ràng**: `--text-main` (trắng tinh) cho tiêu đề/số liệu quan trọng, `--text-sub` cho nội dung phụ, `--text-muted` cho label/chú thích, không bao giờ dùng đen thuần trên nền tối.
- **Số liệu = monospace**: mọi con số quan trọng (stat, ID, mã, log, code) dùng font `JetBrains Mono` để tạo cảm giác kỹ thuật, chính xác — chữ thường (label, mô tả) dùng `Inter`.
- **Bo góc mềm nhưng nhất quán**: hệ thống dùng thang bo góc cố định (6/9-10/13-16/24px) chứ không tự do.
- **Vi chuyển động tinh tế (micro-interactions)**: hover luôn có transition mượt (`cubic-bezier(0.4, 0, 0.2, 1)`, 0.2s), nhấc nhẹ lên (`translateY(-1..3px)`) kèm đổ bóng đậm hơn và viền sáng hơn — không bao giờ đổi màu đột ngột.
- **Icon là SVG line-icon đơn sắc** (stroke, không fill), kế thừa màu chữ hiện tại (`stroke: currentColor`), không dùng icon font hay emoji.

---

## 2. Design Tokens — CSS Variables (bản hợp nhất, canonical)

Đây là bộ biến `:root` đầy đủ nhất (từ trang dashboard chính). Copy nguyên khối này vào hệ thống mới rồi tùy biến giá trị màu thương hiệu nếu cần — cấu trúc tên biến nên giữ nguyên vì được tham chiếu khắp nơi.

```css
:root {
    /* ===== Nền (Base Medical Dark Navy) ===== */
    --bg-dark: #090c29;                              /* nền trang, gần đen-navy */
    --bg-surface: #0b1a42;                           /* nền các khối lớn (header, modal) */
    --card-bg: rgba(11, 26, 66, 0.92);               /* nền card chính (glass) */
    --card-sub: rgba(4, 28, 74, 0.85);               /* nền card phụ/lồng bên trong card khác */
    --card-border: rgba(52, 140, 253, 0.2);          /* viền mặc định của mọi card/input */
    --card-border-glow: rgba(90, 204, 230, 0.35);    /* viền khi hover (sáng hơn) */

    /* ===== Màu chủ đạo — Đơn sắc xanh navy + cyan (Radical Palette) ===== */
    --primary: #0d3880;
    --primary-hover: #124cb0;
    --primary-active: #348cfd;
    --primary-light: #5acce6;                        /* màu nhấn cyan — dùng cho icon, link, glow */
    --primary-gradient: linear-gradient(135deg, #0d3880 0%, #1554bf 100%);

    /* ===== Màu phụ — Navy sâu ===== */
    --secondary-main: #2b166b;
    --secondary-dark: #041c4a;
    --secondary-active: #1f1f27;

    /* ===== Màu chức năng — luôn dạng tinted (nền mờ + viền mờ + chữ sáng) ===== */
    --success: #05d97c;
    --success-text: #34d399;
    --success-bg: rgba(5, 217, 124, 0.1);
    --success-border: rgba(5, 217, 124, 0.28);

    --warning: #f59e0b;
    --warning-text: #fbbf24;
    --warning-bg: rgba(245, 158, 11, 0.1);
    --warning-border: rgba(245, 158, 11, 0.28);

    --danger: #ef4444;
    --danger-text: #f87171;
    --danger-bg: rgba(239, 68, 68, 0.1);
    --danger-border: rgba(239, 68, 68, 0.28);

    --custom-blue-100: #c4fdff;
    --custom-blue-200: #38daff;
    --aqua-pale: #7bb2ce;

    /* ===== Chữ ===== */
    --text-main: #ffffff;    /* tiêu đề, số liệu chính */
    --text-bright: #e1e1e1;
    --text-muted: #a19fad;   /* label, caption, phụ */
    --text-dark: #726f7e;
    --text-sub: #cbd5e1;     /* nội dung phụ, mô tả */

    /* ===== Input & bo góc ===== */
    --input-bg: rgba(4, 28, 74, 0.95);
    --radius-sm: 6px;
    --radius-md: 9px;   /* docs/login dùng 10px — chấp nhận sai lệch nhỏ */
    --radius-lg: 13px;  /* docs dùng 16px cho card lớn */
    --radius-xl: 16px;  /* docs dùng 24px cho hero */
}
```

### Biến bổ sung xuất hiện ở các trang khác (marketing/docs `docs/index.html`)

Trang tài liệu dùng tên biến hơi khác (namespacing `--bg-card` thay vì `--card-bg`) và thêm biến font/gradient riêng — nếu tạo hệ thống mới **nên thống nhất một bộ tên duy nhất** (khuyến nghị dùng bộ ở mục 2 làm chuẩn):

```css
--bg-card: rgba(11, 26, 66, 0.85);
--bg-card-sub: rgba(4, 28, 74, 0.8);
--bg-input: #040e24;
--primary-navy: #0d3880;          /* = --primary ở bản dashboard */
--primary-gradient: linear-gradient(135deg, #0944b3 0%, #348cfd 55%, #5acce6 100%);
--font-sans: 'Inter', -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
--font-mono: 'JetBrains Mono', monospace;
```

> **Ghi chú khác biệt nhỏ giữa 3 trang** (dashboard / login / docs): giá trị `--bg-dark` dao động `#090c29` ↔ `#080b1e`; `--card-border` alpha dao động `0.2` ↔ `0.22`. Đây là sai số chấp nhận được giữa các trang được style độc lập — khi áp dụng cho hệ thống mới, hãy **chốt một giá trị duy nhất** cho mỗi token.

---

## 3. Typography

- **Font chữ chính**: `Inter` (Google Fonts) — trọng số dùng: `300, 400, 500, 600, 700, 800, 900`.
- **Font monospace**: `JetBrains Mono` — trọng số: `400, 500, 600, 700, 800`. Dùng cho: số liệu thống kê lớn (`.stat-val`), log/terminal, code block, ID/mã kỹ thuật, giá tiền.
- **Font stack fallback**: `'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif`.
- **Import**:
  ```html
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700;800;900&family=JetBrains+Mono:wght@400;500;600;700;800&display=swap" rel="stylesheet">
  ```
- **Thang cỡ chữ** (không dùng hệ rem có tỉ lệ cố định, mà là các giá trị px "may đo" theo từng thành phần):

| Vai trò | Size | Weight | Ghi chú |
|---|---|---|---|
| Hero title (marketing) | 42px | 900 | `letter-spacing: -0.8px` |
| Section title | 28px | 800 | `letter-spacing: -0.5px` |
| Card/section title trong dashboard | 15px | 700 | `letter-spacing: -0.2px` |
| Stat value lớn | 26–36px | 800–900 | font-mono, `letter-spacing: -0.5px` |
| H3 (modality/feature card) | 16–17px | 700 | |
| Body / mô tả | 13–15px | 400–500 | |
| Label / uppercase caption | 11–12px | 700 | `text-transform: uppercase`, `letter-spacing: 0.5–0.8px`, màu `--text-muted` |
| Badge / pill text | 10.5–12.5px | 600–800 | |

- **Quy ước label**: mọi label form, nhãn cột bảng (`th`), stat-label đều **uppercase + letter-spacing ~0.5px + weight 700 + màu muted** — đây là một pattern lặp lại nhất quán khắp hệ thống.
- **Line-height mặc định của body**: `1.6` (dashboard) / `1.65` (docs).

---

## 4. Hiệu ứng nền & Bố cục trang (Background & Page Shell)

Nền trang không phải màu phẳng mà là **nhiều lớp radial-gradient mờ** chồng lên màu nền đặc, tạo chiều sâu:

```css
body {
    background-color: var(--bg-dark);
    background-image:
        radial-gradient(at 0% 0%, rgba(9, 68, 179, 0.2) 0px, transparent 50%),
        radial-gradient(at 100% 100%, rgba(9, 68, 179, 0.15) 0px, transparent 50%),
        radial-gradient(at 50% 50%, rgba(4, 28, 74, 0.4) 0px, transparent 100%);
    color: var(--text-main);
    min-height: 100vh;
    line-height: 1.6;
}
```

Biến thể trang đăng nhập (đơn giản hơn, tâm giữa màn hình):
```css
background: radial-gradient(circle at 50% 0%, #0b1a42 0%, #090c29 100%);
```

Biến thể trang docs (nhiều điểm sáng màu khác nhau, `background-attachment: fixed`):
```css
background-image:
    radial-gradient(circle at 50% 0%, rgba(9, 68, 179, 0.25) 0%, transparent 60%),
    radial-gradient(circle at 10% 40%, rgba(90, 204, 230, 0.08) 0%, transparent 40%),
    radial-gradient(circle at 90% 70%, rgba(5, 217, 124, 0.06) 0%, transparent 40%);
background-attachment: fixed;
```

**Reset toàn cục** dùng ở mọi trang:
```css
* {
    box-sizing: border-box;
    margin: 0;
    padding: 0;
    font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
}
```

**Container bố cục chính (dashboard)**:
```css
main {
    flex: 1;
    padding: 1.2rem 1.8rem;
    max-width: 1750px;   /* dashboard rộng, dùng nhiều không gian */
    margin: 0 auto;
    width: 100%;
}
```
Trang marketing/docs dùng container hẹp hơn để dễ đọc:
```css
.container { max-width: 1200px; margin: 0 auto; padding: 0 24px; }
```

**Header dạng "kính mờ dính đỉnh" (sticky glass header)**:
```css
header {
    background: rgba(11, 26, 66, 0.94);
    backdrop-filter: blur(20px);
    -webkit-backdrop-filter: blur(20px);
    border-bottom: 1px solid rgba(52, 140, 253, 0.2);
    padding: 0.75rem 1.8rem;
    display: flex;
    justify-content: space-between;
    align-items: center;
    position: sticky;
    top: 0;
    z-index: 100;
    box-shadow: 0 4px 24px rgba(0, 0, 0, 0.45);
}
```
Biến thể navbar marketing dùng `position: fixed; height: 68px;` thay vì sticky trong luồng.

---

## 5. Scrollbar tùy biến (bắt buộc để đồng bộ cảm giác dark UI)

```css
::-webkit-scrollbar { width: 7px; height: 7px; }
::-webkit-scrollbar-track { background: rgba(4, 14, 36, 0.6); }
::-webkit-scrollbar-thumb {
    background: rgba(52, 140, 253, 0.25);
    border-radius: 999px;
    border: 1px solid rgba(52, 140, 253, 0.12);
}
::-webkit-scrollbar-thumb:hover { background: rgba(90, 204, 230, 0.5); }
```

---

## 6. Components

### 6.1 Card (khối nội dung cơ bản — nền tảng của toàn hệ thống)

```css
.card {
    background-color: var(--card-bg);
    border: 1px solid var(--card-border);
    border-radius: var(--radius-lg);
    padding: 1.2rem 1.4rem;
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.05), 0 8px 24px rgba(0, 0, 0, 0.35);
    backdrop-filter: blur(18px);
    -webkit-backdrop-filter: blur(18px);
    position: relative;
    transition: border-color 0.2s ease, box-shadow 0.2s ease;
}
.card:hover { border-color: var(--card-border-glow); }
```

**Công thức card = 5 lớp bắt buộc**: (1) nền `rgba` bán trong suốt của navy đậm, (2) viền 1px `rgba` xanh mờ, (3) `backdrop-filter: blur()`, (4) bóng đổ đôi (inset sáng nhẹ phía trên + outer shadow đen đậm phía dưới để tạo độ nổi), (5) transition riêng cho `border-color`/`box-shadow` khi hover — **không transition `transform` trên card tĩnh**, chỉ card có thể click (modality-card, feature-card, stat…) mới nhấc lên khi hover.

Card có thể nhấc lên khi hover (dùng cho card tương tác/click được):
```css
.modality-card:hover, .feature-card:hover, .lic-metric-box:hover {
    transform: translateY(-2px to -3px);
    box-shadow: 0 12px 28px rgba(9, 68, 179, 0.35);
    border-color: var(--primary-hover);
}
```

### 6.2 Buttons

Nút cơ bản — nền navy đặc (không phải tinted), dùng cho hành động chính:
```css
.btn {
    background: #0d3880;
    color: #ffffff;
    border: 1px solid rgba(52, 140, 253, 0.4);
    border-radius: var(--radius-md);
    padding: 7px 15px;
    font-size: 13px;
    font-weight: 600;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    transition: all 0.2s cubic-bezier(0.4, 0, 0.2, 1);
    box-shadow: 0 2px 6px rgba(0, 0, 0, 0.25);
}
.btn:hover {
    background: #124cb0;
    border-color: var(--primary-light);
    box-shadow: 0 3px 12px rgba(9, 68, 179, 0.4);
    transform: translateY(-1px);
}
.btn:active { transform: scale(0.98); }
```

Biến thể — **tất cả biến thể màu đều là "tinted"** (nền `*-bg`, viền `*-border`, chữ `*-text`), khi hover thì nền đậm lên và chữ chuyển trắng:
```css
.btn-outline { background: rgba(255,255,255,0.03); border: 1px solid var(--card-border); color: var(--text-sub); box-shadow: none; }
.btn-outline:hover { background: rgba(52,140,253,0.12); border-color: rgba(52,140,253,0.4); color: #fff; }

.btn-success { background: var(--success-bg); border: 1px solid var(--success-border); color: var(--success-text); font-weight: 600; }
.btn-success:hover { background: rgba(5,217,124,0.2); border-color: var(--success); color: #fff; box-shadow: 0 2px 10px rgba(5,217,124,0.25); }

.btn-danger { background: var(--danger-bg); border: 1px solid var(--danger-border); color: var(--danger-text); font-weight: 600; }
.btn-danger:hover { background: rgba(239,68,68,0.2); border-color: var(--danger); color: #fff; box-shadow: 0 2px 10px rgba(239,68,68,0.25); }
```

**Quy luật hover chung cho mọi nút**: viền sáng lên → chữ về trắng → nền đậm/sáng hơn một nấc → thêm/mở rộng box-shadow màu cùng tông → (tùy) nhấc `translateY(-1px)`.

### 6.3 Form controls (input/select)

```css
.form-control {
    background-color: var(--input-bg);
    border: 1px solid var(--card-border);
    border-radius: var(--radius-md);
    padding: 8px 11px;
    color: var(--text-main);
    font-size: 13px;
    outline: none;
    transition: all 0.2s cubic-bezier(0.4, 0, 0.2, 1);
    box-shadow: inset 0 1px 2px rgba(0, 0, 0, 0.25);
}
.form-control:focus {
    border-color: var(--primary-light);
    box-shadow: 0 0 0 2px rgba(52, 140, 253, 0.25), inset 0 1px 2px rgba(0, 0, 0, 0.2);
    background-color: #040e24;
}
```

Select tùy biến mũi tên bằng SVG data-URI (màu cyan `%235acce6`), ẩn appearance mặc định:
```css
select.form-control {
    cursor: pointer;
    appearance: none;
    background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' fill='none' viewBox='0 0 24 24' stroke='%235acce6'%3E%3Cpath stroke-linecap='round' stroke-linejoin='round' stroke-width='2' d='M19 9l-7 7-7-7'%3E%3C/path%3E%3C/svg%3E");
    background-repeat: no-repeat;
    background-position: right 12px center;
    background-size: 14px;
    padding-right: 34px;
}
```

Label chuẩn cho mọi field:
```css
.form-group label {
    font-size: 11px;
    font-weight: 700;
    color: var(--text-muted);
    text-transform: uppercase;
    letter-spacing: 0.5px;
}
```

Layout dạng lưới tự co giãn cho form nhiều trường:
```css
.form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 0.75rem; }
```

### 6.4 Tabs (pill slider navigation)

```css
.tabs {
    display: flex;
    gap: 5px;
    background: rgba(4, 28, 74, 0.85);
    border: 1px solid rgba(52, 140, 253, 0.2);
    backdrop-filter: blur(16px);
    border-radius: var(--radius-lg);
    padding: 4px;
    overflow-x: auto;
    white-space: nowrap;
    box-shadow: inset 0 1px 1px rgba(255,255,255,0.05), 0 4px 18px rgba(0,0,0,0.3);
}
.tab-btn {
    background: transparent;
    border: 1px solid transparent;
    color: var(--text-muted);
    padding: 8px 15px;
    font-size: 13px;
    font-weight: 600;
    border-radius: var(--radius-md);
    cursor: pointer;
    transition: all 0.2s cubic-bezier(0.4, 0, 0.2, 1);
    display: inline-flex;
    align-items: center;
    gap: 7px;
}
.tab-btn:hover { color: #fff; background: rgba(52,140,253,0.12); border-color: rgba(52,140,253,0.25); }
.tab-btn.active {
    color: #fff;
    background: #0d3880;
    border-color: rgba(90, 204, 230, 0.4);
    box-shadow: 0 2px 10px rgba(9, 68, 179, 0.45);
    font-weight: 700;
}
```
Nội dung tab fade-in khi chuyển:
```css
.tab-content { display: none; animation: fadeInTab 0.2s cubic-bezier(0.4,0,0.2,1); }
.tab-content.active { display: block; }
@keyframes fadeInTab { from { opacity: 0; transform: translateY(6px); } to { opacity: 1; transform: translateY(0); } }
```

Biến thể "segmented control" nhỏ hơn (bộ lọc trạng thái worklist, chuyển chế độ login):
```css
.status-segmented-group {
    display: inline-flex;
    background: rgba(4, 28, 74, 0.85);
    padding: 3px;
    border-radius: 8px;
    border: 1px solid rgba(52, 140, 253, 0.25);
    gap: 2px;
}
.wl-status-btn.active { background: var(--primary-gradient); color: #fff; box-shadow: 0 2px 8px rgba(9,68,179,0.45); font-weight: 700; }
```

### 6.5 Badges / Pills / Status indicators

Badge trạng thái hệ thống (góc header, dạng pill với chấm nhấp nháy):
```css
.status-badge {
    display: inline-flex; align-items: center; gap: 6px;
    padding: 4px 12px; border-radius: 999px;
    font-size: 11.5px; font-weight: 600;
    background: var(--success-bg); color: var(--success-text); border: 1px solid var(--success-border);
}
.status-dot {
    width: 7px; height: 7px; border-radius: 50%;
    background-color: var(--success);
    box-shadow: 0 0 6px var(--success);
    animation: pulse-dot 2.2s infinite ease-in-out;
}
@keyframes pulse-dot { 0%,100% { transform: scale(1); opacity: 1; } 50% { transform: scale(1.2); opacity: 0.75; } }
```

Icon badge (khối icon vuông bo góc, 3 cỡ + 4 màu chức năng):
```css
.icon-badge {
    display: inline-flex; align-items: center; justify-content: center;
    border-radius: var(--radius-md);
    background: rgba(9, 68, 179, 0.18);
    border: 1px solid rgba(52, 140, 253, 0.25);
    color: var(--primary-light);
    box-shadow: 0 1px 4px rgba(0,0,0,0.25);
    transition: all 0.2s ease;
}
.icon-badge.sm { width: 28px; height: 28px; border-radius: 6px; }
.icon-badge.md { width: 36px; height: 36px; border-radius: 8px; }
.icon-badge.lg { width: 44px; height: 44px; border-radius: 10px; }
/* + .success / .cyan / .warning / .danger dùng cặp bg/border/text tương ứng */
```

Pill trạng thái tổng quát theo enum (ACTIVE/WARNING/DANGER/IDLE) — pattern tái sử dụng cho mọi "trạng thái thiết bị/job":
```css
.modality-status-pill {
    font-size: 11px; font-weight: 700; padding: 3px 8px; border-radius: 12px;
    text-transform: uppercase; letter-spacing: 0.5px;
}
.modality-status-pill.ACTIVE  { background: rgba(5,217,124,0.15); color: #05d97c; border: 1px solid rgba(5,217,124,0.35); box-shadow: 0 0 8px rgba(5,217,124,0.2); }
.modality-status-pill.WARNING { background: rgba(245,158,11,0.15); color: var(--warning); border: 1px solid rgba(245,158,11,0.3); }
.modality-status-pill.DANGER  { background: rgba(239,68,68,0.15); color: var(--danger); border: 1px solid rgba(239,68,68,0.3); }
.modality-status-pill.IDLE    { background: rgba(161,159,173,0.15); color: var(--text-muted); border: 1px solid rgba(161,159,173,0.2); }
```

Badge nhỏ dạng "mã/tag" (modality code, chapter tag, method tag HTTP…): nền tinted xanh, chữ mono hoặc uppercase, bo góc nhỏ (4–6px).

### 6.6 Stat card / KPI

```css
.grid-4 { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 0.9rem; }
.stat-card { display: flex; flex-direction: column; gap: 5px; }
.stat-label { font-size: 11px; color: var(--text-muted); text-transform: uppercase; letter-spacing: 0.6px; font-weight: 700; }
.stat-val { font-size: 26px; font-weight: 800; letter-spacing: -0.5px; font-family: 'JetBrains Mono', monospace; color: var(--text-main); }
.stat-val.processed { color: var(--success-text); }
.stat-val.retry { color: var(--warning-text); }
.stat-val.failed { color: var(--danger-text); }
```
→ Pattern: **label nhỏ uppercase muted phía trên, số lớn mono đậm phía dưới**, màu số thay đổi theo ngữ nghĩa (đã xử lý = xanh lá, chờ = vàng, lỗi = đỏ).

### 6.7 Bảng dữ liệu (Table)

```css
.table-responsive { width: 100%; overflow-x: auto; border-radius: 8px; border: 1px solid rgba(52,140,253,0.15); }
table { width: 100%; border-collapse: collapse; white-space: nowrap; }
th, td { text-align: left; padding: 11px 15px; border-bottom: 1px solid rgba(52,140,253,0.12); }
th {
    color: var(--text-muted); font-weight: 700; font-size: 12px;
    text-transform: uppercase; letter-spacing: 0.5px;
    background: var(--card-sub);
    border-bottom: 1px solid var(--card-border);
}
td { font-size: 13.5px; }
table tbody tr { transition: background-color 0.18s ease, border-left-color 0.18s ease; border-left: 3px solid transparent; }
table tbody tr:hover { background-color: rgba(52,140,253,0.08) !important; border-left: 3px solid var(--primary-hover); }
```
→ Điểm đặc trưng: **hover hàng bảng thêm viền trái 3px màu primary** thay vì chỉ đổi nền — tạo cảm giác "được chọn/quét qua".

### 6.8 Terminal / Log console / Code block

```css
.terminal {
    background-color: #040e24;
    border: 1px solid rgba(52, 140, 253, 0.25);
    border-radius: 8px;
    padding: 1rem;
    font-family: 'JetBrains Mono', Courier, monospace;
    font-size: 13px;
    color: var(--primary-light);
    height: 450px;
    overflow-y: auto;
    box-shadow: inset 0 2px 6px rgba(0,0,0,0.5);
}
.log-entry.ERROR { color: #f87171; font-weight: 700; }
.log-entry.WARNING { color: #fbbf24; }
```
Code block trong tài liệu (giống nhau về "nền gần đen + viền xanh mờ + mono"):
```css
.code-block {
    background: var(--bg-input); /* #040e24 */
    border: 1px solid var(--card-border);
    border-radius: var(--radius-sm);
    padding: 20px;
    font-family: var(--font-mono);
    font-size: 13px;
    color: #e2e8f0;
    overflow-x: auto;
}
```
Syntax-highlight tối giản cho JSON preview:
```css
.json-key { color: var(--primary-light); }
.json-string { color: #a5f3fc; }
.json-number { color: #f59e0b; }
.json-boolean { color: #05d97c; }
```

### 6.9 Dropzone (kéo-thả file)

```css
.dropzone {
    border: 2px dashed rgba(52, 140, 253, 0.45);
    border-radius: 10px;
    padding: 1rem;
    text-align: center;
    background-color: var(--card-sub);
    cursor: pointer;
    transition: all 0.22s ease;
}
.dropzone:hover, .dropzone.dragover {
    background-color: rgba(9, 68, 179, 0.22);
    border-color: var(--primary-light);
    box-shadow: 0 0 20px rgba(52, 140, 253, 0.35);
}
```
→ Pattern chung "dashed border + glow khi dragover" lặp lại cho `.lic-dropzone` (license upload) với viền `dashed rgba(90,204,230,0.4)`.

### 6.10 Progress bar

```css
.lic-progress-bar-bg { width: 100%; height: 7px; background: rgba(255,255,255,0.1); border-radius: 999px; overflow: hidden; }
.lic-progress-bar-fill {
    height: 100%;
    background: var(--primary-gradient);
    border-radius: 999px;
    transition: width 0.4s ease;
    box-shadow: 0 0 10px rgba(52, 140, 253, 0.5);
}
```

### 6.11 Modal / Overlay

```css
.modal-overlay {
    position: fixed; inset: 0;
    background: rgba(0, 0, 0, 0.8);
    backdrop-filter: blur(8px);
    display: flex; align-items: center; justify-content: center;
    padding: 1.5rem;
    animation: fadeInTab 0.2s ease-out;
    z-index: 1000;
}
.modal-card {
    background: #0b1a42;
    border: 1px solid rgba(52, 140, 253, 0.35);
    border-radius: 14px;
    width: 100%; max-width: 460px;
    padding: 1.5rem 1.8rem;
    box-shadow: 0 20px 50px rgba(0,0,0,0.8), 0 0 25px rgba(9,68,179,0.35);
}
.modal-header {
    display: flex; justify-content: space-between; align-items: center;
    margin-bottom: 1.2rem; padding-bottom: 0.6rem;
    border-bottom: 1px solid var(--card-border);
}
```

### 6.12 Toast / Alert

```css
#toast {
    position: fixed; bottom: 2rem; right: 2rem;
    padding: 12px 24px; border-radius: 8px;
    background-color: var(--card-bg);
    border: 1px solid var(--card-border);
    box-shadow: 0 10px 30px rgba(0,0,0,0.6), 0 0 20px rgba(9,68,179,0.3);
    font-size: 14px; font-weight: 600;
    animation: fadeInTab 0.2s ease-out;
    z-index: 1000;
}
#toast.success { border-left: 4px solid var(--success); }
#toast.error { border-left: 4px solid var(--danger); }
```
Alert box tĩnh (form validation) dùng cùng công thức tinted:
```css
.alert-error { background: var(--danger-bg); border: 1px solid var(--danger-border); color: var(--danger-text); border-radius: var(--radius-sm); padding: 9px 12px; font-size: 12.5px; }
```

### 6.13 Workflow steps (stepper ngang có trạng thái)

```css
.workflow-steps-connected {
    display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px;
    background: var(--card-sub); padding: 7px; border-radius: var(--radius-lg);
    border: 1px solid var(--card-border);
}
.workflow-step-card {
    display: flex; align-items: center; gap: 10px; padding: 9px 12px;
    border-radius: var(--radius-md);
    background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.05);
    transition: all 0.2s ease;
}
.workflow-step-card.active    { background: rgba(9,68,179,0.25); border-color: rgba(52,140,253,0.4); box-shadow: 0 2px 10px rgba(9,68,179,0.25); }
.workflow-step-card.completed { background: var(--success-bg); border-color: var(--success-border); }
.step-number-badge {
    width: 24px; height: 24px; border-radius: 50%;
    display: flex; align-items: center; justify-content: center;
    background: rgba(255,255,255,0.06); color: var(--text-muted); border: 1px solid rgba(255,255,255,0.1);
}
.workflow-step-card.active .step-number-badge    { background: #0d3880; color: #fff; border-color: var(--primary-light); }
.workflow-step-card.completed .step-number-badge { background: var(--success); color: #041c4a; border-color: var(--success); }
```
→ Pattern 3 trạng thái (default → active → completed) tái sử dụng ở `.pricing-card.featured`, `.faq-item.active`, `.modality-card.selected`.

### 6.14 SVG Icon system

```css
.svg-icon {
    width: 16px; height: 16px;
    stroke: currentColor; stroke-width: 2;
    stroke-linecap: round; stroke-linejoin: round;
    fill: none;
    display: inline-block; vertical-align: middle;
    flex-shrink: 0;
    transition: stroke 0.2s ease, transform 0.2s ease;
}
.svg-icon.xs { width: 13px; height: 13px; stroke-width: 2.2; }
.svg-icon.sm { width: 15px; height: 15px; }
.svg-icon.md { width: 18px; height: 18px; }
.svg-icon.lg { width: 22px; height: 22px; }
```
→ Luôn dùng SVG inline (Feather/Lucide-style outline icon, stroke-width 2), không dùng filled icon, không dùng icon font.

---

## 7. Hiệu ứng dùng lặp lại (Reusable Effect Recipes)

| Hiệu ứng | Công thức |
|---|---|
| Glass panel | `background: rgba(navy, .85–.95); backdrop-filter: blur(16–20px); border: 1px solid rgba(52,140,253, .2)` |
| Glow border khi hover | đổi `border-color` sang `rgba(90,204,230,.35–.45)` hoặc `--primary-hover`, thêm `box-shadow: 0 Npx Mpx rgba(9,68,179,.25–.4)` |
| Nhấc nổi khi hover | `transform: translateY(-1px đến -3px)` kèm shadow đậm hơn |
| Nhấn xuống khi click | `transform: scale(0.98–0.99)` trên `:active` |
| Nền "tinted" theo màu chức năng | nền = màu 10–15% alpha, viền = màu 28–35% alpha, chữ = biến thể sáng của màu đó (không bao giờ dùng màu chức năng làm nền đặc) |
| Chấm trạng thái nhấp nháy | `animation: pulse-dot 2.2s infinite ease-in-out` scale 1↔1.2, opacity 1↔0.75 |
| Fade-in nội dung | `animation: fadeInTab 0.2–0.3s ease-out` từ `opacity:0, translateY(6–8px)` → `opacity:1, translateY(0)` |
| Gradient chữ (hero) | `background: var(--primary-gradient); -webkit-background-clip: text; -webkit-text-fill-color: transparent;` |

**Easing chuẩn cho mọi transition có transform**: `cubic-bezier(0.4, 0, 0.2, 1)`, thời lượng `0.2s` (control nhỏ) đến `0.4s` (progress bar, card lớn).

---

## 8. Thang bo góc & khoảng cách (Radius & Spacing scale)

```
radius-sm : 6px   → input nhỏ, badge, code-copy-btn
radius-md : 9–10px → button, form-control, icon-badge.md, workflow-step
radius-lg : 13–16px → card lớn, tabs container, modal-card
radius-xl : 16–24px → hero/playground card (chỉ ở trang marketing)
pill      : 999px  → status-badge, progress-bar, segmented control
```

Spacing chủ yếu dùng đơn vị `rem` cho layout lớn (`1.2rem`, `1.8rem`) và `px` cho chi tiết component (`4px`, `6px`, `8px`, `12px`) — không có thang spacing 4/8pt nghiêm ngặt, nhưng số phổ biến nhất là bội số của **4px**.

---

## 9. Responsive & Print

- Dashboard chính (`templates/index.html`) **không có `@media` breakpoint** — dựa vào `grid-template-columns: repeat(auto-fit/auto-fill, minmax(...))` để tự co giãn responsive mà không cần breakpoint tường minh. Đây là lựa chọn thiết kế: **ưu tiên auto-fit/auto-fill grid hơn media query** khi có thể.
- Trang docs có khối `@media print` riêng để xuất PDF: nền/chữ chuyển sang trắng/đen, ẩn navbar và các nút hành động, giữ layout card nhưng đổi nền trắng viền xám:
  ```css
  @media print {
      .top-navbar, .nav-actions, .playground-card, .btn, .code-copy-btn { display: none !important; }
      body { background: #ffffff !important; color: #000000 !important; font-size: 12pt !important; }
      .doc-chapter-card, .feature-card, .pricing-card {
          background: #ffffff !important; border: 1px solid #cccccc !important; color: #000000 !important;
          break-inside: avoid; margin-bottom: 20px !important;
      }
      .code-block { background: #f8fafc !important; color: #0f172a !important; border: 1px solid #cccccc !important; }
  }
  ```

---

## 10. Hướng dẫn áp dụng cho hệ thống khác

1. **Copy nguyên khối `:root`** ở mục 2 vào file CSS gốc của hệ thống mới. Đây là nền tảng — mọi component khác đều tham chiếu biến này chứ không hard-code màu.
2. **Import 2 font** (Inter + JetBrains Mono) qua Google Fonts như mục 3.
3. Áp `* { box-sizing: border-box; margin:0; padding:0; font-family: var(--font-sans) }` và style `body` (nền + radial-gradient) như mục 4.
4. Style `::-webkit-scrollbar` (mục 5) để đồng bộ cảm giác trên mọi trình duyệt Chromium.
5. Build từng component theo đúng "công thức 5 lớp" của `.card` (mục 6.1) — đây là khối lego cơ bản nhất, mọi UI khác (stat card, modality card, pricing card, feature card, doc-chapter-card) chỉ là `.card` + bố cục nội dung khác nhau.
6. Với mọi trạng thái ngữ nghĩa (success/warning/danger/info), **luôn dùng bộ 3 biến `*-bg / *-border / *-text`**, không tự chế màu mới — điều này đảm bảo tính nhất quán khi thêm tính năng mới.
7. Đổi thương hiệu: chỉ cần đổi `institutionName`, `logoUrl`, `partnerUrl`, `footerCopyright` trong object `window.config.whiteLabeling` (xem `templates/index.html:15-34`) — **không cần đụng vào CSS** vì phần branding được tách riêng khỏi style token. Nếu hệ thống mới muốn đổi tông màu thương hiệu (không phải xanh navy), chỉ cần đổi giá trị của `--primary*` và các biến gradient — toàn bộ component sẽ tự động ăn theo vì không có màu hard-code rải rác (ngoại trừ một số chỗ dùng `#0d3880`/`#ffffff` trực tiếp thay vì `var(--primary)`, nên rà soát thay bằng biến khi port sang theme màu khác).
8. Nếu hệ thống mới cần **light mode**, cần định nghĩa lại toàn bộ token ở mục 2 cho bối cảnh sáng (hệ thống hiện tại là **dark-only**, không có cơ chế theme-switch hay biến riêng cho light mode).

---

## 11. Nguồn tham chiếu trong repo

| Trang | File | Vai trò | Số dòng CSS |
|---|---|---|---|
| Dashboard vận hành | [templates/index.html](templates/index.html) (style: dòng 36–989) | Bộ token + component đầy đủ nhất, dùng làm **canonical reference** | ~950 dòng |
| Đăng nhập | [templates/login.html](templates/login.html) (style: dòng 28–363) | Biến thể rút gọn, thêm `.login-card`, `.login-mode-tabs`, `.station-preview-box` | ~330 dòng |
| Tài liệu/Marketing | [docs/index.html](docs/index.html) (style: dòng 13–868) | Biến thể trang marketing công khai: hero, pricing, FAQ, SDK showcase, print CSS | ~850 dòng |
