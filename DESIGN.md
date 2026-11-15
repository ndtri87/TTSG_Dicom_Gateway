# DESIGN.md — Giao diện ứng dụng TTSG DICOM Gateway (phong cách Odoo)

> Áp dụng cho ứng dụng web: [templates/index.html](templates/index.html), [templates/login.html](templates/login.html).
> Nguồn chuẩn: [static/ui/odoo.css](static/ui/odoo.css) (token + component) và [static/ui/gateway.js](static/ui/gateway.js) (khung ứng dụng, router, dialog, thông báo).
> Trang tài liệu/marketing (`docs/index.html`, `docs/product_showcase.html`) vẫn dùng theme tối cũ — xem [docs/DESIGN_MARKETING_DARK.md](docs/DESIGN_MARKETING_DARK.md).

---

## 1. Nguyên tắc

- **Mô phỏng Odoo web client 17+**: navbar trắng mảnh, trang "Ứng dụng" dạng lưới icon, control panel (breadcrumb + ô tìm kiếm có facet + pager), list view, form view có statusbar mũi tên, Settings có thanh điều hướng trái.
- **Sáng là mặc định.** Chế độ tối chỉ bật khi người dùng chọn (`<html data-theme="dark">`, lưu ở `localStorage['ttsg_theme']`, đọc trong try/catch). Không tự theo `prefers-color-scheme`.
- **Hai màu nhấn, có vai trò khác nhau**:
  - `--o-brand` (tím Odoo `#714b67`): nút chính (`.o-btn-primary`), avatar, gạch chân menu đang chọn, tag mặc định.
  - `--o-action` (xanh teal `#017e84`): link, focus ring, mục đang chọn ở search panel, dòng được tick, facet, bước hiện tại của statusbar, thanh tiến độ.
- **Màu trạng thái luôn dạng "soft"**: nền `*-soft` + chữ màu đậm. Màu đặc chỉ dùng cho ribbon và viền trái thông báo.
- **Không phụ thuộc mạng ngoài**: font hệ thống, không Google Fonts. Thư viện ngoài duy nhất là Chart.js ghim `4.4.1` (trang Tổng quan).
- **Icon**: SVG line-icon nội tuyến (`<symbol id="i-…">` đầu `index.html`, dùng `<svg class="o-icon"><use href="#i-…"/></svg>` hoặc hàm `icon(name, size)` trong JS). `stroke: currentColor`, không fill, không emoji/icon font.
- **Mật độ cao, ít trang trí**: bo góc 4px, bóng rất nhẹ, không gradient, không glassmorphism. Transition tối đa 0.12–0.18s.

---

## 2. Design tokens (`:root` trong odoo.css)

| Nhóm | Biến | Sáng | Tối |
|---|---|---|---|
| Brand | `--o-brand` / `-hover` / `-soft` / `-border` | `#714b67` / `#5f3e56` / `#f4eef3` / `#d9c7d5` | `#a07b98` / `#b893b0` / `#3a2f39` / `#5b4857` |
| Action | `--o-action` / `-hover` / `-soft` | `#017e84` / `#01666b` / `#e6f2f3` | `#3cb4ba` / `#5ccbd0` / `#1d3a3c` |
| Nền | `--o-bg`, `--o-surface`, `--o-surface-2`, `--o-surface-3` | `#f9fafb`, `#fff`, `#f3f4f6`, `#e7e9ed` | `#1b1d26`, `#262a36`, `#2f3341`, `#383c4c` |
| Viền | `--o-border`, `--o-border-light` | `#d8dadd`, `#e7e9ed` | `#3f4354`, `#353948` |
| Chữ | `--o-text`, `--o-text-strong`, `--o-muted`, `--o-faint` | `#374151`, `#111827`, `#6b7280`, `#9ca3af` | `#c9ccd2`, `#f1f2f4`, `#9a9fab`, `#737887` |
| Dòng bảng | `--o-row-hover`, `--o-row-selected` | `#f6f7f9`, `#e6f2f3` | `#2c303d`, `#1f3a3d` |
| Trạng thái | `--o-success` / `--o-warning` / `--o-danger` / `--o-info` (+ `-soft`) | `#1f8a4c` / `#a46a00` / `#c0362f` / `#0b6e99` | `#5fd08f` / `#f0bb4b` / `#f2817b` / `#6cc3e8` |
| Hình khối | `--o-radius`, `--o-radius-lg`, `--o-navbar-h` | `4px`, `8px`, `46px` | — |
| Bóng | `--o-shadow`, `--o-shadow-lg` | 1–3px rất nhẹ; 12/32px cho dropdown/dialog | độ đậm cao hơn |
| Font | `--o-font`, `--o-mono` | system-ui stack; `SFMono/Menlo/Consolas` | — |

Quy tắc: **component chỉ tham chiếu biến**, không hard-code màu. Ngoại lệ có chủ đích: màu nền icon ứng dụng (khai báo trong `VIEWS`), `.o-terminal` (luôn tối), cảnh báo `#e99d00` ở ribbon/notification.

## 3. Chữ

- Thân 14px / line-height 1.5; bảng 13.5px; chú thích `.o-small` 12.5px; badge/tag 12px.
- Breadcrumb 17px; tiêu đề sheet `h1` 26px, `h2` 20px; tiêu đề nhóm `.o-group-title` 13px in hoa, giãn chữ .4px.
- Số liệu: `.o-num` (tabular-nums). Mã/ID/HL7/log: `.o-mono` hoặc `<code>`.
- Tiện ích: `.o-muted`, `.o-strong`, `.o-nowrap`, `.o-ellipsis` (260px), `.o-text-success|warning|danger`, `.o-hidden`.

---

## 4. Khung ứng dụng

```
┌ .o-navbar (sticky, 46px) ─────────────────────────────────────────────┐
│ [▦ apps] Logo DICOM Gateway  Menu1 Menu2▾ …          ● PACS  (A) user▾│
├ .o-action ────────────────────────────────────────────────────────────┤
│ section.o-view#view-<tên>  (chỉ 1 view .active)                       │
│ ┌ .o-cp  control panel ──────────────────────────────────────────────┐│
│ │ .o-cp-left: breadcrumb + nút   .o-cp-center: .o-search   .o-cp-right: pager││
│ └────────────────────────────────────────────────────────────────────┘│
│ ┌ .o-content ─────────────────────────────────────────────────────────┐│
│ │ .o-searchpanel 230px │ .o-main → .o-list-wrap > table.o-list        ││
│ └─────────────────────────────────────────────────────────────────────┘│
└────────────────────────────────────────────────────────────────────────┘
```

- **Router**: `VIEWS` trong `gateway.js` khai báo `{title, icon, color, admin?, load()}`; `UI.go(view)` bật `#view-<view>`, đẩy `#<view>` lên URL, đặt `document.title`, gọi `load()`. View có `admin: true` bị ẩn với KTV (kiểm tra lại ở server).
- **Trang Ứng dụng** (`#o-home`, nút lưới trên navbar): lưới `.o-app` sinh từ `VIEWS`; icon `.o-app-icon` 64×64, bo 14px, nền = `color` của view, icon trắng 30px.
- **Menu**: `.o-menu-item` (mục đang chọn: đậm + gạch dưới 2px brand). Nhóm con dùng `.o-dropdown` > `.o-dropdown-menu` (`.end` để căn phải) > `.o-dropdown-item`, `.o-dropdown-header`, `.o-dropdown-divider`. Mở/đóng bằng `UI.dropdown(btn)`; click ngoài hoặc Esc đóng.
- **Systray**: `.o-systray-item`; chấm trạng thái `.o-status-dot` (`.off` = đỏ); `.o-avatar` 28px nền brand.

## 5. Component

| Component | Lớp | Ghi chú |
|---|---|---|
| Nút | `.o-btn` (32px), `-primary` (brand), `-secondary` (surface-3), `-link`, `-danger` (chữ đỏ), `-sm` (26px), `-icon` (vuông) | `:focus-visible` viền action 2px. Nhóm: `.o-btn-group` (`.active` = action-soft) |
| Ô nhập | `.o-input` (cả `select`, `textarea`), `-sm`; `.o-check`; `.o-field-inline` | focus: viền action + vòng `action-soft` 3px |
| Tìm kiếm | `.o-search` chứa `.o-facet` (`.lbl` nền action, `.val`, nút ×) + `input` | Facet = bộ lọc đang áp, bấm × để bỏ |
| Search panel | `.o-searchpanel` > `.o-sp-section` > `.o-sp-title`, `.o-sp-item` (`.name`, `.count`, `.active`) | ≤900px ẩn, mở bằng `.o-sp-toggle` (overlay) |
| Chọn nhiều | `.o-selection-info` trên control panel | “Đã chọn N” + hành động hàng loạt |
| Pager | `.o-pager` | `1-80 / 312` + nút ‹ › |
| List view | `table.o-list` trong `.o-list-wrap` (toàn khung) hoặc `.o-list-card` (trong trang) | `th` sticky, `.sortable`; dòng `.o-clickable`, `.selected`, `.o-muted-row`; cột `.o-col-check`, `.o-col-actions`, `.r`; dòng phụ `.o-sub`; `tfoot` tổng |
| Rỗng / tải | `UI.emptyRow(cols, title, text, icon)` → `.o-empty`; `UI.loadingRow()` → `.o-loading` + `.o-spinner` | Mọi bảng phải có trạng thái rỗng có hướng dẫn |
| Badge | `.o-badge` + `success|warning|danger|info|brand` | Pill 20px, dùng cho **trạng thái** |
| Tag | `.o-tag` (brand), `.teal`, `.gray` | Vuông 3px, dùng cho **phân loại** (modality, nhóm DV) |
| Form view | `.o-form-bg` > `.o-statusbar` (nút trái + `.o-arrow-steps` phải) > `.o-sheet` (max 1140px) | Bước: `span.done`, `.current` (action-soft), `.bad` (danger-soft) |
| Tiêu đề sheet | `.o-sheet-title` (`.o-label-top`, `h1`) + `.o-ribbon` (`success|danger|warning`) | |
| Nhóm trường | `.o-groups` (2 cột) > `.o-group` (nhãn 36% / giá trị), `.o-group-title`, `.o-label`, `.o-value`, `.o-field`, `.o-help` | ≤900px còn 1 cột |
| Notebook | `.o-notebook` > `.o-tabs[data-tabs]` > `.o-tab[data-pane]` + `.o-tab-pane` | `UI.bindTabs(root)`; `data-onshow` gọi `TAB_HOOKS` |
| Cảnh báo | `.o-alert` + `success|warning|danger` (mặc định = info) | Trong trang, không tự biến mất |
| Thông báo | `Notify.ok/err/warn/show(msg, type, title)` → `.o-notification` | Góc phải dưới navbar, viền trái 4px màu trạng thái; tự đóng 5s (lỗi 9s) |
| Dialog | `Dialog.open({title, body, buttons, size})`, `Dialog.confirm(msg, {danger})` → Promise<bool>, `Dialog.copyBox()` | `.o-dialog` max 640px (`.sm`, `.lg`); Esc/click nền để đóng; `onClick` trả `false` để giữ dialog |
| Form trong dialog | `.o-form-row` (nhãn 170px / trường), `.o-checks-grid` | |
| Settings | `.o-settings` > `.o-settings-nav` (nút có `.o-app-icon` nhỏ) + `.o-settings-grid` | ≤900px nav thành thanh ngang |
| Khác | `.o-dropzone` (`.dragover`), `.o-file-row` (`.main`), `.o-terminal` (log, luôn tối; `.ERROR`, `.WARNING`), `.o-progress`, `.o-kv` (dl), `.o-chip-row`, `.o-hint` | |
| HL7 | `hl7Html(segments)` tô tên segment (`.seg`) và dấu `|` (`.bar`) | Xem trước/xem lại bản tin |

## 6. Responsive

- `≤1100px`: ẩn phần nhãn dài trong menu (`.lbl-long`).
- `≤900px`: ẩn search panel (nút bật overlay), `.o-groups` / `.o-grid-2` / `.o-settings-grid` còn 1 cột, sheet padding 16px.
- `≤760px`: menu thành ngăn kéo toàn màn hình (`.o-burger`), ẩn chữ thương hiệu và tên người dùng ở navbar.
- Bảng rộng cuộn ngang trong `.o-list-wrap` / `.o-list-card`, trang không cuộn ngang.

## 7. Quy ước khi thêm màn hình mới

1. Thêm `<section class="o-view" id="view-<tên>">` vào `index.html` với `.o-cp` + nội dung (list hoặc form).
2. Khai báo trong `VIEWS` (`title`, `icon` có sẵn trong bộ `<symbol>`, `color` nền icon, `admin` nếu chỉ ADMIN, `load`).
3. Nếu cần mục trên navbar: thêm `.o-menu-item[data-menu="<tên> …"]` (một mục có thể đại diện nhiều view, cách nhau bằng dấu cách).
4. Gọi API qua `api(url, {json})` (`json` → POST JSON; luôn trả object `{success, message}` kể cả khi lỗi mạng/HTTP, không ném lỗi); hiển thị kết quả bằng `Notify.result(data)`.
5. Thao tác phá huỷ/không hoàn tác (đẩy HL7 lên PACS thật, huỷ, xoá) **bắt buộc** qua `Dialog.confirm(..., {danger: true})`.
6. Escape mọi dữ liệu từ server bằng `esc()` trước khi chèn HTML.
7. Kiểm tra cả hai chế độ sáng/tối và độ rộng 360px.
