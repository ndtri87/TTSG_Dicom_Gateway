# BÀN GIAO PHIÊN — Công cụ "Danh sách chỉ định chuyển PACS" trên DICOM Gateway

> Phiên: 15/11/2026 · Nhánh: `feature/his-pacs-hl7` (tách từ `security-hardening-2026-10`) · **Chưa commit**
> Người đọc: dev/agent tiếp tục phát triển. Tài liệu KHÔNG chứa mật khẩu — hỏi người phụ trách (IT bệnh viện).

---

## 1. Mục tiêu & phạm vi đã chốt

Gateway tự làm chức năng giống màn hình HIS **"Danh sách bệnh nhân chuyển PACS"** (FPT eHospital):
lấy chỉ định cận lâm sàng từ HIS → dựng HL7 ORM^O01 → đẩy lên FTP của PACS → theo dõi PACS nhận/lỗi.

| Quyết định (người dùng chốt) | Chi tiết |
|---|---|
| HIS **chỉ đọc** | Dùng tài khoản read-only `report_reader` (db_datareader, không EXECUTE). **Không ghi gì về HIS** (không GoiPACS, không RIS_MESSAGES_SEND). |
| Gateway **độc lập** | Tự lưu trạng thái đẩy trong SQLite riêng; trạng thái HIS chỉ đọc để tham khảo. |
| Đích đẩy | FTP PACS `192.168.0.35:21`, thư mục `/hl7` (tài khoản `risttsg`). |
| Dải mã MSH-10 | Bắt đầu **900000001** (HIS đang ~296.000, tăng tối đa ~56.000/tháng, cột `int`). |
| Ai được đẩy | Cả **KTV** (giới hạn theo `allowed_modalities`), không chỉ ADMIN. |
| Modality | **Người dùng tự cấu hình trên Web.** Mặc định = giống HIS; gợi ý của Gateway chỉ hiển thị, không tự áp dụng. |
| Nghiệm thu | HIS sẽ tạo một chỉ định thật cho BN test để đẩy thử. |

---

## 2. Kiến thức hệ thống đã khảo sát (đã kiểm chứng)

### 2.1 SQL HIS — `192.168.0.9`, DB `eHospital_DKTamTriSG` (SQL Server 2022)
- Màn hình HIS gọi `sp_RIS_ModuleChuyenPACS @Action='DanhSach_BenhNhan_ChuaCDHA_New'`.
  Tham số: `@BenhAn_id` = Trạng thái (1 chưa chuyển / 2 chưa có KQ / 3 đã có KQ), `@PhongBan_id` = khoa thực hiện, `@FreePara4` = mã máy (danh mục `ThietBiChupChieu` đang rỗng).
- Cột **ID = `CLSYeuCau_Id`** (= Accession, = tên file HL7); **Mã y tế = `DM_BenhNhan.SoVaoVien`** (= PatientID).
- Nhóm dịch vụ gửi PACS: `Sys_AppSettings.NhomDichVuCDHA_PACS` (16 nhóm).
- `CLSYeuCauChiTiet.GoiPACS`: NULL/H chưa chuyển · A đã gửi · U cập nhật · C/B có KQ từ PACS. Thêm `CLSYeuCau.TrangThai='CoKetQua'`.
- Dữ liệu ORM: `sp_RIS_MESSAGES_SEND @Action='GetData_ForORM'`. Gửi: AddNew (Messages_Id → MSH-10) → tạo file → UpdateGoi.
- Thực tế 20.018 phiếu từ 10/2026: **mỗi phiếu đúng 1 dịch vụ**.
- `report_reader` **không gọi được hàm vô hướng** (`dbo.ChangeVietnameseWord`, `dbo.DATEFROMPARTS`) → bỏ dấu & ngày sinh làm bằng Python. `DM_BenhNhan`, `DM_DichVu` là SYNONYM (đọc bình thường).

### 2.2 Cấu trúc HL7 PACS đang nhận (HL7 2.3.1, phân đoạn CR)
```
MSH|^~\&|HISBVTT|HISBVTT|PACSBVTT|PACSBVTT|<ThoiGianYeuCau>|CLIENT|ORM^O01|<MsgId>|P|2.3.1||||||||
EVN|O01|<now>||||
PID|||<SoVaoVien>^^^HISBVTT||<TEN KHONG DAU>||<yyyymmdd>|<M/F>|||<dia chi khong dau, 63>|||...
PV1||<O/I>|<Noi yeu cau khong dau>|||||<MaNV^Ten BS>|||...           (53 trường)
ORC|<NW|XO>||||IP||^^^<now>^^^^|||||^^^||||||||||||
OBR||<id>|<id>|^^^<InputCode>^<Ten DV khong dau>||<ThoiGianYeuCau>|||||||<chan doan>|||^^^||<id>|<id>|PACSBVTT||SCHEDULED|<MsgId>|<Modality>|...   (46 trường)
ZDS|<id>|||||||||
```
- Tên file: `<CLSYeuCau_Id>_<yyyyMMddHHmmss>_<NW|XO>.hl7`. XO giống NW, chỉ khác ORC-1.
- PV1-8 chỉ có khi cả mã & tên BS khác NULL. PV1-2 = `I` nếu có BenhAn theo `TiepNhan_Id`, ngược lại `O`.
- OBR-13: ngoại trú → `KhamBenh.ChanDoanSoBo` mới nhất; nội trú → `BenhAn.ChanDoanVaoKhoa`.
- POC đã dựng lại **khớp 7/7 segment** với file HIS thật (`3238740_..._NW.hl7`) và mẫu cấu trúc ECG người dùng gửi.

### 2.3 FTP PACS `192.168.0.35` (vsFTPd, PASV, UTF8, hỗ trợ RNFR/RNTO)
- PACS lấy file khỏi `/hl7` trong vài giây → sao vào `/hl7original` và `/hl7good/YYYY/MM/DD/HH/` (giờ VN).
- File lỗi **thêm** một bản ở `/hl7error/` với exception Java nối cuối file.
- ⚠️ **Lỗi HIS hiện hữu:** OBR-13 (chẩn đoán) chứa CR/LF làm vỡ segment → `ArrayIndexOutOfBoundsException: 18`.
  11/2026: **893 file lỗi (~388 ca)** (trước đó vài file/tháng). Cùng file vẫn có ở `/hl7good` → nhiều khả năng chỉ định vẫn tạo nhưng **mất OBR-18..24 (gồm modality)** — *chưa xác minh* (cần C-FIND worklist từ server Gateway).
- Lỗi khác ít gặp: `No ManagedConnections available` (PACS hết kết nối DB).

### 2.4 FPT DataCollector (`D:\FPT\PACS\BIN_PACS`)
Quét `HIS_HL7_CLS` → FTP `/hl7`, archive `HIS_HL7_CLS_ARCHIVE` (~330.000 file mẫu từ 2021 — dùng làm bộ test so khớp). Nhận KQ XML từ `/report` → `sp_CLSKETQUAPACS`. Gateway **không thay thế** DataCollector.

---

## 3. Đã làm trong phiên (Giai đoạn 0 + 1 + cấu hình Web)

| File | Thay đổi |
|---|---|
| `his_client.py` (mới) | `HisClient`: `test_connection`, `get_service_group_codes` (Sys_AppSettings hoặc `his.service_groups`), `get_catalogs` (nhóm DV + khoa thực hiện 90 ngày, cache), `list_orders` (lọc ngày/khoa/nhóm/từ khoá, loại DV huỷ, giới hạn ngày & dòng), `get_order_for_hl7` (dữ liệu ORM). Chỉ SELECT + `READ UNCOMMITTED`. `DEFAULT_MODALITY_MAP` (giống HIS), `SUGGESTED_MODALITY_MAP`, `COMMON_MODALITIES`. `HisInputError` cho lỗi nhập liệu. |
| `secret_store.py` (mới) | Mã hoá Fernet giá trị `enc:...` cho `his.password`, `pacs_hl7.ftp_password`; khoá `data/.config_key`. `masked_config` / `restore_masked_secrets` (trình duyệt chỉ thấy `********`). |
| `web_server.py` | API: `GET /api/his/catalogs`, `GET /api/his/orders` (lọc `status`: ALL/HIS_NOT_SENT/HIS_SENT/HAS_RESULT/NO_DICOM/HAS_DICOM; phạm vi modality cho KTV; đối soát `dicom_done` với registry theo Accession), `POST /api/his/test` (admin), `GET /api/his/modality-map` (admin), `POST /api/pacs-hl7/test` (admin, **chỉ login + cwd + nlst, không upload**). `GET /api/config` che mật khẩu; `POST /api/config` giữ mật khẩu khi nhận MASK và mã hoá mật khẩu mới. |
| `templates/index.html` | Tab **Kết nối**: thẻ "Tích hợp HIS", thẻ "Đẩy chỉ định HL7 lên FTP PACS" (nút kiểm tra), bảng **Modality theo nhóm dịch vụ HIS** (Áp dụng gợi ý / Về mặc định HIS). |
| `main.py` | Khởi động: tự mã hoá mật khẩu dạng rõ trong config.yaml. |
| `utils.py` | `_validate_his_config`: kiểm tra mục `his`, `pacs_hl7` (khi bật), giá trị modality `[A-Z0-9_]{0,16}`, `message_id_start` 1e6–2e9. |
| `config.default.yaml` | Mục `his:` & `pacs_hl7:` (mặc định **tắt**, mật khẩu trống). |
| `requirements.txt`, `TTSG_DicomGateway.spec`, `.gitignore` | `pymssql`; hiddenimports `pymssql, secret_store, his_client`; bỏ qua `.config_key`. |
| `tests/test_his_integration.py` (mới) | 38 test (kết nối HIS giả, FTP giả). Có test đảm bảo mọi câu SQL chỉ là SELECT và kiểm tra FTP không bao giờ upload. |

**Kiểm chứng:** `107 passed` (69 cũ + 38 mới). Chạy thật với HIS/FTP: danh mục 0,4 s; 1 ngày 90 ca 0,2 s; 31 ngày chạm giới hạn 3.000 dòng (API trả `truncated`). Đã test UI trên Chrome (Gateway tạm cổng 5055): kiểm tra HIS/FTP thành công, lưu bảng modality OK, mật khẩu trong file vẫn `enc:`.

---

## 4. Việc tiếp theo

### Giai đoạn 2 — Dựng & đẩy HL7 (≈3 ngày)
1. `hl7_builder.py`: hàm thuần từ output `HisClient.get_order_for_hl7()` + `msg_id` + `now` + `order_control` → bytes (phân đoạn `\r`, UTF-8).
   - Lọc CR/LF và `|^~\&` trong mọi trường văn bản (đặc biệt OBR-13). Bỏ dấu (`Đ/đ`→`D/d`, NFD bỏ dấu) cho địa chỉ; cắt 63 ký tự cho địa chỉ & OBR-4.
   - Ngày sinh: `NgaySinh` → `NamSinh0101` → `20200101` (giống HIS). PV1-8 chỉ khi đủ mã & tên BS.
   - Bản mẫu tham chiếu: POC tại scratchpad phiên trước (`poc.py`, hàm `build_orm`) — logic trong mục 2.2.
2. `his_push_log` (SQLite, trong `ProcessedRegistry` hoặc module riêng): id, clsyeucau_id, yeucauchitiet_id, patient_id, message_id, order_control, file_name, status (QUEUED/SENT/PACS_OK/PACS_ERROR/FAILED), pacs_error, sent_by, sent_at, ack_at. Bộ đếm `message_id` tăng dần từ `pacs_hl7.message_id_start` (atomic).
3. `hl7_ftp_sender.py`: upload `<name>.tmp` → `RNFR/RNTO` thành `.hl7` (fallback upload thẳng); PASV; retry theo `retry.backoff_schedule_sec`; archive bản đã gửi ở `data/hl7_sent/`.
4. `pacs_ack_checker.py` (thread 30–60 s): tìm tên file trong `/hl7good/YYYY/MM/DD/HH/` và `/hl7error/` → cập nhật status + câu lỗi.
5. NW lần đầu, XO cho lần gửi lại cùng `CLSYeuCau_Id`.

### Giai đoạn 3 — Giao diện tab "Chuyển PACS" (≈3 ngày)
Bộ lọc (Từ/Đến ngày, Khoa, Nhóm DV, Trạng thái, tìm kiếm), bảng chỉ định + tick chọn, nút **Chuyển dữ liệu / Gửi lại / Xem HL7 / Thực hiện CLS** (chuyển sang tab Upload với Accession = `CLSYeuCau_Id`, PatientID = `SoVaoVien`). Cảnh báo khi HIS đã gửi. Nhật ký người thao tác. KTV theo modality.

### Giai đoạn 4–6
- Test so khớp hàng trăm file ngẫu nhiên trong `D:\FPT\PACS\HIS_HL7_CLS_ARCHIVE` (khác biệt chấp nhận: EVN/ORC thời điểm, MSH-10/OBR-23, CR/LF đã lọc). FTP giả bằng `pyftpdlib`.
- Nghiệm thu: **chỉ đẩy lên PACS thật với chỉ định của BN test** (HIS tạo) → kiểm `/hl7good` + C-FIND worklist từ server Gateway (`tools/inspect_worklist_raw.py`).
- Build patch, cài server Gateway `192.168.0.3`, chạy song song 1 tuần.

### Câu hỏi còn mở
- PACS có chấp nhận MSH-10 dải 900000001+ không (hỏi FPT/PACS) — dải cấu hình được.
- RIS worklist `192.168.6.211` có cùng hệ thống với `192.168.0.35` không (để xác minh bằng C-FIND).
- Có nên báo FPT lỗi CR/LF trong OBR-13 của HIS (đang gây ~388 ca lỗi/tháng).

---

## 5. Lưu ý vận hành & cạm bẫy

- **Không bao giờ upload file thử lên `/hl7` thật** — mỗi file tạo một chỉ định thật trên PACS.
- **Không ghi vào HIS** dưới mọi hình thức; giữ test `test_every_query_is_read_only_and_uncommitted` xanh.
- Thư mục `HIS_HL7_CLS_ARCHIVE` ~330.000 file: **không `ls`/`find` toàn bộ** (treo > 2 phút) — dùng `[IO.Directory]::GetFiles(dir, '<id>_*')`.
- Pymssql: khi có tham số, ký tự `%` literal trong SQL phải viết `%%`.
- `.venv` trong repo trỏ tới Python của máy khác (hỏng). Chạy test bằng venv riêng:
  `python -m venv <dir> && <dir>\Scripts\python -m pip install -r requirements.txt && <dir>\Scripts\python -m pytest -q`
- Trạm/KTV chỉ thấy ca có modality nằm trong `allowed_modalities`; theo mã HIS thì hô hấp = `RESP`, nội soi TMH = `XC` — cần thêm vào trạm tương ứng nếu dùng.
- Bảo mật cần báo IT: `Sys_AppSettings` của HIS lưu **mật khẩu FTP PACS dạng rõ** và tài khoản read-only đọc được; `FTP_PACSHost` đang ghi nhầm `192.178.0.35`.
- Mục `his`/`pacs_hl7` hiện **không** nằm trong `RESTART_REQUIRED_SECTIONS` (HisClient tạo theo từng request). Khi thêm worker nền ở GĐ2 cần xem lại.

---

## 6. Phiên 2 (15/11/2026) — Giai đoạn 2, 3, 4 + giao diện mới kiểu Odoo · *chưa commit*

### 6.1 Đã làm
| File | Nội dung |
|---|---|
| `hl7_builder.py` (mới) | Dựng ORM^O01 thuần (không I/O). Khớp **byte-by-byte** file HIS thật `3238740_..._NW.hl7` (trừ EVN-2 và CR/LF ở OBR-13). Phân đoạn `\r`, kết thúc `\r\r\n`, UTF-8 không BOM. Lọc ký tự điều khiển và `|^~\`; **giữ `&`** như HIS. Ngày sinh: NgaySinh → NamSinh=0 ⇒ 20200101 → NamSinh0101 → rỗng. |
| `hl7_push_store.py` (mới) | Bảng `hl7_push_log` + `hl7_counter` trong `registry.sqlite3`. MSH-10 cấp nguyên tử, không lùi, ≥ `message_id_start`. Trạng thái QUEUED/SENT/PACS_OK/PACS_ERROR/FAILED/CANCELLED. |
| `pacs_hl7_service.py` (mới) | `Hl7PushService`: xem trước (không cấp mã), đẩy (NW lần đầu / XO khi Gateway đã gửi), lưu bản gửi `data/hl7_sent/<ngày>/`, chặn đẩy trùng khi đang QUEUED, gửi lại/huỷ, phân quyền theo modality. `Hl7PushWorker`: tự gửi lại theo `retry.backoff_schedule_sec` (tối đa `max_attempts`), đối chiếu `/hl7error` (→ PACS_ERROR + câu lỗi Java) và `/hl7good/YYYY/MM/DD/HH` giờ gửi ±1 (→ PACS_OK). Cấu hình đọc lại mỗi vòng. |
| `web_server.py` | `POST /api/his/push`, `GET /api/his/hl7-preview`, `GET /api/his/push-log`, `GET /api/his/push-log/<id>/file`, `POST …/<id>/resend`, `POST …/<id>/cancel`. `/api/his/orders` gộp trạng thái Gateway (`gw_*`) + bộ lọc GW_*. |
| `main.py`, `config.default.yaml`, `utils.py`, `.spec` | Khởi động worker; khoá cấu hình mới `ftp_atomic_rename` (mặc định **false** = upload thẳng như DataCollector), `max_attempts`, `retry_interval_sec`, `ack_*`; kiểm tra hợp lệ; hiddenimports. |
| `tools/compare_hl7_archive.py` (mới) | GĐ4: so khớp với archive (chỉ đọc HIS + đọc file). |
| `templates/index.html`, `templates/login.html`, `static/ui/odoo.css`, `static/ui/gateway.js` | **Viết lại toàn bộ giao diện theo phong cách Odoo web client**: navbar + trang Ứng dụng, control panel (breadcrumb, facet tìm kiếm, pager), search panel trái, list view tick chọn, form view có statusbar mũi tên + notebook, Settings kiểu Odoo, dialog/thông báo, sáng/tối. URL `#view`. Không dùng font CDN; Chart.js ghim `4.4.1`. |
| `tests/test_hl7_push.py` (mới) | 22 test (FTP giả pyftpdlib): khớp file HIS thật, chống vỡ segment, MSH-10 đồng thời, đẩy/NW→XO, rename nguyên tử, lỗi FTP → QUEUED → gửi lại → FAILED, ack good/error, API + phân quyền KTV. **Tổng 129 passed.** |

### 6.2 Kết quả GĐ4 (300 file ngẫu nhiên 2026 trong archive máy này)
`python tools/compare_hl7_archive.py --config <cfg> --count 300 --pattern "*_2026*_NW.hl7" --seed 11`
- 98/298 khớp tuyệt đối. Không có khác biệt cấu trúc (số segment/trường).
- Khác biệt còn lại đều do **dữ liệu HIS đã sửa sau ngày gửi**: tên khoa đổi (PV1-3, vd "PK Noi ho hap" → "PK07 - Noi ho hap"), địa chỉ/tên dịch vụ/chẩn đoán/bác sĩ cập nhật; HIS có lỗi bỏ dấu ("Phuòng") mà Gateway làm đúng.
- OBR-24 nhóm 2101/0603: HIS tháng 4 gửi `CR`, SP HIS hiện tại trả rỗng, cấu hình dev đang áp gợi ý `ES` → do bảng modality, không phải lỗi.
- Archive trên máy này chỉ có file do chính máy sinh (2026: ~14.800 file) — không phải 330.000 file toàn viện.

### 6.3 Còn lại (cần người/thiết bị thật)
- **GĐ5 nghiệm thu**: HIS tạo chỉ định BN test → đẩy 1 ca lên `/hl7` thật → kiểm `/hl7good`, Nhật ký HL7 chuyển PACS_OK, C-FIND worklist (`tools/inspect_worklist_raw.py`). Hỏi FPT/PACS dải MSH-10 900000001+ trước.
- Xác minh PACS có bỏ qua file `.tmp` không trước khi bật `ftp_atomic_rename`.
- **GĐ6**: build exe/bản vá, cài 192.168.0.3, chạy song song 1 tuần.
- Dev harness dùng FTP giả: `scratchpad/run_dev.py` (HIS thật chỉ đọc, FTP 127.0.0.1:2121, "PACS giả" chuyển file sang hl7good).
- ~~`DESIGN.md` mô tả theme cũ~~ → đã viết lại theo giao diện Odoo (phiên 3); theme cũ chuyển sang `docs/DESIGN_MARKETING_DARK.md` (vẫn dùng cho `docs/*.html`).

### 6.4 Nghiệm thu GĐ5 — 15/11/2026 19:01 (người dùng xác nhận trước khi gửi)
- Chỉ định test **3238811** (BN NGUYEN DINH TEST, mã y tế 26007336, "Chụp XQuang KTS tim phổi", nhóm 0204 → CR) do HIS tạo, HIS chưa gửi (GoiPACS trống).
- Gateway (máy dev, `Hl7PushService`) đẩy `3238811_20261115190117_NW.hl7`, **MSH-10 = 900000001** lên `192.168.0.35:/hl7`.
- PACS nhận trong < 10 s (file ở `/hl7good`), **không có bản ở `/hl7error`** sau 30 s → PACS chấp nhận MSH-10 dải 900000001+ ít nhất ở mức nhận file.
- Bản gửi + nhật ký: `scratchpad/acceptance/` (hl7_sent, acceptance.sqlite3) của phiên này.
- `config.default.yaml`: `message_id_start` đổi thành **900000101** để không trùng mã đã dùng.
- **Đã xác minh (người dùng, ảnh màn hình Gateway cũ)**: 3238811 có trên worklist RIS, modality **CR**, giờ chỉ định = giờ gửi bản tin 19:01:17 (RIS lấy thời điểm gửi, giống HIS). → **GĐ5 ĐẠT.**

---

## 7. Phiên 3 (15/11/2026) — GĐ6 build + dọn dẹp · *chưa commit*

- **Build đã có (phiên 2, 19:38)**: `dist/TTSG_DicomGateway/` (PyInstaller) và bản vá `TTSG_Gateway_Patch_v2.2.0.pkg` (19:41). Smoke test exe trên cổng 5057: khởi động sạch (Waitress, worker, Storage Commitment). Đã kiểm: **không có file nguồn nào sửa sau thời điểm build** → bản vá chứa đúng mã hiện tại.
- Test: sửa `test_default_config_valid_and_integrations_disabled` theo `message_id_start = 900000101` → **129 passed**.
- `DESIGN.md` viết lại theo giao diện Odoo; theme navy cũ → `docs/DESIGN_MARKETING_DARK.md`.

### Còn lại (cần người/thiết bị thật)
1. Cài bản vá `v2.2.0` lên server Gateway `192.168.0.3` (qua trang Bản quyền → Cập nhật, hoặc `service_install.bat` nếu cài mới). Sau khi cài: nhập mật khẩu HIS/FTP trong Thiết lập (sẽ tự mã hoá `enc:` bằng khoá của máy đó — **không chép `data/.config_key` từ máy dev**), đặt `message_id_start ≥ 900000101`, bật `his.enabled` / `pacs_hl7.enabled`.
2. Chạy song song 1 tuần với HIS/DataCollector; theo dõi Nhật ký HL7 (PACS_OK / PACS_ERROR).
3. (Tuỳ chọn) xác minh PACS bỏ qua file `.tmp` trước khi bật `ftp_atomic_rename`.

---

## 6. Ứng dụng tích hợp: Bàn CLS của ERP dùng lại "Chuyển PACS" (28/12/2026)

Người dùng chốt (repo ERP, HDSH/25c mục 3.3.3, Q29): ERP **dùng lại** chức năng đẩy HL7 của Gateway, phần lõi vẫn chạy ở đây.
ERP gọi từ máy chủ bằng **mã kết nối trạm** (`X-Station-Key`) - Quản trị tạo trạm `ERP` ở Cài đặt > Nơi thực hiện, modality = tất cả
CĐHA (hoặc `*`), sinh mã rồi dán vào ERP (*Cận lâm sàng > Cấu hình > Nối DICOM Gateway*).

| Thay đổi | Chi tiết |
|---|---|
| Header `X-Actor` | Chỉ nhận khi xác thực bằng `X-Station-Key`; giá trị mã hóa phần trăm UTF-8 (header HTTP chỉ ASCII), lọc ký tự điều khiển, tối đa 80 ký tự. `sent_by` = `agent_erp (Client Agent - <tên trạm>) - <người bấm>`. Đăng nhập thường bỏ qua header. |
| `GET /api/his/push-status?ids=1,2,3` | Trạng thái lần đẩy gần nhất theo danh sách chỉ định (tối đa 500, chỉ số), lọc theo phạm vi modality của người gọi; trả `push_enabled`, `his_enabled`; không trả đường dẫn lưu trữ. |
| `summary_for_orders` | Thêm `modality`, `ack_at`. |

ERP gửi `POST /api/his/push {ids, order_control: 'AUTO'}` (thủ công: KTV bấm; tự động: cron mỗi phút với ca đã được phép thực hiện,
chưa có kết quả, HIS chưa chuyển). Bài thử: `tests/test_hl7_push.py::test_api_erp_station_*`, `test_api_push_status_*`
(cần `pyftpdlib` trong `.venv`). **Cần build + cài bản vá lên `192.168.0.3` trước khi ERP bật.**

---

## 7. Ứng dụng tích hợp: ảnh PACS cho Bàn CLS ERP - Query / Retrieve + gửi ảnh (28/12/2026)

ERP C2b (repo ERP, HDSH/25a mục 2.11, HDSH/25c mục 3.3.2): KTV / BS **lấy ảnh nội soi / siêu âm đã lưu trên PACS** về ghi kết quả HIS,
và **gửi ảnh chụp trên ERP lên PACS**. Module mới `pacs_query.py`, cấu hình `pacs_qr` (từ v2.2.5 mặc định **BẬT**; thiếu mục `pacs_qr` trong `config.yaml` cũng coi là bật).

```text
 ERP (X-Station-Key) ── GET /api/pacs/studies?accession=<CLSYeuCau_Id> | patient_id=<SoVaoVien>&date_from&date_to&modality
                     ── GET /api/pacs/images?study_uid=...            (C-FIND SERIES -> IMAGE)
                     ── GET /api/pacs/image.jpg?study_uid&series_uid&sop_uid&max=240   (C-GET một ảnh -> JPEG)
                     ── POST /api/pacs/store-image {image_b64 JPEG, patient_*, accession_number, modality, study_instance_uid}
                                                                        (đóng gói US / Secondary Capture, series 99, C-STORE)
```

| Mục | Chi tiết |
|---|---|
| Truy vấn | C-FIND Study Root (STUDY -> SERIES -> IMAGE); tối đa `max_studies` ca, 500 ảnh / ca. Mã người bệnh / số phiếu chỉ nhận `[A-Za-z0-9._-]`, UID chỉ số và dấu chấm. |
| Lấy ảnh | **C-GET** (không cần PACS khai đích C-MOVE / mở cổng vào Gateway); mỗi lớp ảnh (VL Endoscopic, Video Endoscopic, VL Photographic, Secondary Capture, US, US Multi-frame) x cú pháp (Explicit / Implicit / JPEG Baseline / Extended) một presentation context. X-quang / CT / MR không lấy ở đây. |
| DICOM -> JPEG | Không cần numpy: JPEG nén sẵn lấy thẳng khung; ảnh chưa nén 8 bit RGB / MONOCHROME / YBR_FULL dựng bằng Pillow; định dạng khác báo `UNSUPPORTED`. |
| Gửi ảnh | Chỉ nhận JPEG, modality trong phạm vi trạm; ghi sổ `studies` như tải ảnh web; tệp tạm xóa ngay. Kiểm giấy phép theo modality. |
| Mã lỗi | `PACS_QR_DISABLED` (công tắc tắt), `BAD_REQUEST` 400, `NOT_FOUND` 404, `UNSUPPORTED` 415, `PACS_ERROR` 502. |

**Bật (28/12/2026, v2.2.5):** PACS mặc định đã cho AE `DICOM_GATEWAY` C-FIND + C-GET (người dùng xác nhận 28/12/2026). Cài bản vá
**`TTSG_Gateway_Patch_v2.2.5.pkg`** lên Gateway `192.168.0.3` là xong: `pacs_qr` mặc định bật, không phải sửa `config.yaml`
(bản vá không ghi đè `config.yaml`). Bật / tắt, đổi PACS đích, thời gian chờ, số ca tối đa: **Thiết lập › PACS & RIS › Lấy ảnh từ PACS**
(có hiệu lực ngay, không khởi động lại). Bản v2.2.5 cũng đổi giao diện web theo giao diện ERP (bảng màu TTSG, navbar navy, trang đăng nhập ERP).
Bài thử `tests/test_pacs_query.py` (PACS giả trong tiến trình: C-FIND / C-GET / C-STORE, ảnh RGB chưa nén + JPEG nén sẵn; mặc định bật khi thiếu mục).
