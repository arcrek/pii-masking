# Project Status & Weekly Sprint Assignment (2026-12-07 → 2026-12-13)

- **Report date:** 2026-12-06
- **Baseline commit on `main`:** `8da28e0` (PR #26)
- **Target sprint:** Parallel Module Sprint (Tuần 07/12 – 13/12/2026), mở khóa tuần ghép Vertical Slice (14/12 – 20/12/2026)
- **Reviewer chính đề nghị:** Nguyễn Đinh Phú Vinh (`@RalfRicardo` — Backend & System Lead)

---

## 1. Project Progress Summary (Multi-Plan)

Tiến độ thực tế ước tính **~22–25% tổng khối lượng MVP** (trong khi dự án đã đi qua ~40–45% quỹ thời gian 11 tuần). Báo cáo này đồng bộ lại trạng thái thực tế giữa code trên `main`, [function-backlog.csv](../261101-1815-mvp-function-breakdown/function-backlog.csv), và 2 kế hoạch đang chạy:

| Plan | Status | Verified Progress | Priority | Next Action |
| :--- | :---: | :---: | :---: | :--- |
| [mvp-function-breakdown](../261101-1815-mvp-function-breakdown/plan.md) | `in-progress` | `10 DONE / 3 IN_REVIEW / 13 IN_PROGRESS / 49 TODO` (75 tasks; ~22–25% weighted effort) | P1 | Khóa `CORE-03`, đẩy 7 track song song & đóng các cổng `P0` lõi |
| [bilingual-pdf-pii-system-design](../261126-0104-bilingual-pdf-pii-system-design/plan.md) | `in-progress` | Phase 1 (~75%), Phase 2 (~15%), Phase 3 (~40%), Phase 4 (~35% UI mock), Phase 5–6 (0%) | P1 | Dựng `postgres` + `api` + `worker`/`OPS-03` + `OCR` + `RED` + `VER-01/03` |

### Tình trạng theo Module (đã đối chiếu trực tiếp `main`)
- **Hoàn thành mạnh (`DATA`, `ML` core):** `DATA-01..04` (40 PDF Gold Suite), `ML-01/02/04/05/06`, và tầng `ml-service` FastAPI singleton + `MlServiceClient` (PR #25) đã merge và có test xanh.
- **Đang làm dở (`CORE`, `FE`, `BE` auth, `OCR-01`):** `CORE-01` đã có code taxonomy nhưng thiếu sign-off chính thức từ `CS1`; PR #16 (`CORE-02`, `OCR-01`) merge trong trạng thái `changes-requested`; `BE-01/02` mới có utility in-memory; nhánh FE nâng cấp `origin/feat/studio-viewer-review-upgrade` (+3.854 LOC) chưa merge và vẫn chạy dữ liệu mock.
- **Chưa bắt đầu (0%):** `BE-03..12` (chưa có `postgres`, `app/api/`, `app/worker/`), `OCR-02..09`, `ML-08`, `RED-01..07`, `VER-01..06`, `DATA-05`, `QA-01..07`, `OPS-02..05`.

### Rủi ro chính & Quyết định điều phối
- **Tắc nghẽn Security (`CS1`/`CS2`):** Cả 2 thành viên chưa có commit nào trên repo và đang hạn chế thời gian code, trong khi giữ 19 task (8 `P0`). **Giải pháp đã chốt:** Chuyển các task code `P0` sang 5 thành viên active (`BE-03` → `SE2`; `OPS-03`, `VER-01`, `VER-03` → `ML1`; `RED-01`, `RED-02`, `RED-05` → `SE4`), đồng thời tập trung `CS1`/`CS2` vào tài liệu chính sách (`CORE-01`), ma trận nghiệm thu (`QA-01`), đặc tả audit (`BE-12`), đủ 13/13 fixture đối kháng (`DATA-05`), và review/audit độc lập.
- **Giữ vững bất biến bảo mật:** `SE4` sở hữu `RED` (PyMuPDF), còn `ML1` xây `VER` (zero-PyMuPDF, kiểm chứng bằng AST guard test) và `CS2` audit CLI độc lập.

---

## 2. Phân công chi tiết tuần 07/12 – 13/12/2026 (7 Track song song)

> **Định mức tuần này:** ~15–20 giờ/tuần cho 5 thành viên active (`SE1–SE4`, `ML1`) và ~8–10 giờ/tuần cho `CS1`/`CS2`. Mục tiêu nâng hoàn thành tổng thể lên **~55–60%** để tuần **14/12 – 20/12** ghép Vertical Slice end-to-end.

| Thành viên | Vai trò | Giờ/tuần | Task phụ trách tuần 07/12 – 13/12 | Đầu ra kiểm chứng (PR) | Reviewer |
| :--- | :---: | :---: | :--- | :--- | :---: |
| **Nguyễn Đinh Phú Vinh** | `SE2` | 16–20h | `CORE-03` HTTP spec, PostgreSQL 16 + Alembic, `BE-01`, `BE-02`, **`BE-03*`** (`P0`), `BE-04`, `BE-05`, `BE-08` | `app/api/` chạy trong Compose + integration tests Auth/CSRF/RBAC/Upload/Preview/Regions | `ML1`, `CS1` |
| **Nguyễn Đăng Đạt** | `ML1` | 16–20h | `Dockerfile` (`poppler-utils`/`qpdf`), `app/worker/` (`SKIP LOCKED`), **`OPS-03*`** (`P0`), EN neural NER (`en_core_web_lg`/Presidio), **`VER-01*`** + **`VER-03*`** + AST guard | Worker sandbox pass tests; `ml-service` bilingual VI+EN; `VER-01/03` bắt leak thật (0 import `fitz`) | `SE2`, `CS1`, `CS2` |
| **Nguyễn Tuấn Vinh** | `SE3` | 16–20h | Đóng review PR #16, `OCR-02`, `OCR-03`, `OCR-04`, `OCR-05`, **`OCR-07`** (`P0`), `ML-08` | Pass 28/40 PDF (`12 Native + 12 Scanned + 2 Rotated + 2 Landscape`) trong `DATA-04`; round-trip `<= 1.5 pt` | `SE4`, `SE1` |
| **Dương Minh Đức** | `SE4` | 16–20h | **`RED-01*`**, **`RED-02*`**, **`RED-03`** (`P0`), **`RED-04`** (`P0`), **`RED-05*`** (`P0`), **`RED-06`** (`P0`) | `app/redaction/` pass 40/40 PDF `DATA-04` (xóa text/pixel, decouple XObjects, hidden purge, 1 `%%EOF`) | `CS2`, `ML1`, `CS1` |
| **Đỗ Minh Tấn** | `SE1` | 14–18h | Merge `origin/feat/studio-viewer-review-upgrade`, `frontend/apiClient.js` + `reviewAdapter.js` (`FE-01..05`, `FE-08..10`, toggle `api\|mock`), static SPA build | Studio lên `main` pass Playwright E2E + error-state tests (`401`/`403`/`409`/`413`) + build SPA | `SE2`, `SE3` |
| **Nguyễn Quang Anh** | `CS1` | 8–10h | **`CORE-01`** (`P0` doc sign-off), `QA-01`, đặc tả `BE-12`, security review checklists `BE-03`/`OPS-03`/`RED-05` | `docs/security/CORE-01-pii-policy.md`, `QA-01-acceptance-matrix.md`, `BE-12-audit-log-spec.md` + review PRs | `ML1`, `SE2` |
| **Hoàng Thị Kiều Ly** | `CS2` | 8–10h | `DATA-05` đủ **13/13** ca đối kháng synthetic + `manifest.json`, audit CLI độc lập output `RED-03..06` | `evaluation/adversarial_suite/` (13 PDFs + manifest + generator script) + biên bản audit trên PR `SE4` | `CS1`, `SE3` |

*(Dấu `*` = task code được điều phối lại từ `CS1`/`CS2` kể từ 06/12/2026 và đã đồng bộ vào [function-backlog.csv](../261101-1815-mvp-function-breakdown/function-backlog.csv).)*

---

## 3. Checklist chi tiết & Tiêu chuẩn nghiệm thu theo từng thành viên

### SE2 — Nguyễn Đinh Phú Vinh
- [ ] **(T2–T3)** Chốt hợp đồng HTTP JSON (`CORE-03`) trong `app/contracts/api.py` cùng `SE1` và `ML1`.
- [ ] Thêm service `postgres` (PostgreSQL 16, chỉ gắn `backend_internal`) vào `docker-compose.yml` và khởi tạo Alembic migration `0001_initial_schema.py` từ `app/db/models.py` (gồm partial unique indexes `uq_one_draft_per_doc`, `uq_jobs_active_idempotency`, `max_attempts`).
- [ ] Dựng `app/api/main.py` với fail-fast `validate_security(strict_runtime=True)` và global `SafeFormatter`.
- [ ] Hoàn thiện `BE-01/02`: `/api/v1/auth/login`, `/logout`, `/me` nối PostgreSQL, HttpOnly `SameSite=Lax` cookie, double-submit CSRF (`csrf_token` + `X-CSRF-Token`), kiểm tra `Origin`.
- [ ] Hoàn thiện `BE-03*` (`P0`): owner RBAC trên mọi route document/preview/region (test 2 tài khoản chặn cross-user IDOR).
- [ ] Hoàn thiện `BE-04/05`: `POST /api/v1/documents` streaming `%PDF-` + size cap vào quarantine (tuyệt đối không import `pymupdf` trong `api`), lưu bản gốc bất biến + `SHA-256`; `GET /documents`; `GET /documents/{id}/pages/{n}/preview` với `X-Content-Type-Options: nosniff` và `CSP: default-src 'none'; img-src 'self'`.
- [ ] Hoàn thiện `BE-08`: `GET/PUT /api/v1/documents/{id}/revisions/draft/regions` kiểm tra bounds trong `CropBox` và optimistic lock (`409 Conflict`).

### ML1 — Nguyễn Đăng Đạt
- [ ] **(T2–T3 — ưu tiên mở khóa toàn nhóm)** Cập nhật `docker/Dockerfile` cài `poppler-utils`, `qpdf`, `libgl1`/`libglib2.0-0` và cập nhật `requirements.txt` (`pdfplumber`, `pikepdf`, `psutil`, `presidio-analyzer`, `en_core_web_lg`) + `configs/models.json`.
- [ ] Dựng `app/worker/runner.py` + `OPS-03*` (`P0`): thay `time.sleep(3600)` bằng vòng claim `SELECT ... FOR UPDATE SKIP LOCKED`, heartbeat 30s, tombstone cancellation 5s, thực thi subprocess `subprocess.Popen(env={})` với staging dir riêng, `psutil` RSS cap, timeout kill và deep PDF-bomb validation.
- [ ] Tích hợp EN neural NER (`en_core_web_lg` / Presidio) vào `app/ml_service/inference.py` giữ nguyên hợp đồng `POST /v1/detect` và lọc `EXCLUDED_LABELS` trước dedup (không dùng lại shortcut từ `evaluation/hybrid_rules.py`).
- [ ] Dựng `app/verification/` với AST guard test cấm `import fitz` / `import pymupdf`, implement `VER-01` (`pdfplumber` text leak check) và `VER-03` cơ bản (`pikepdf`/`qpdf` kiểm tra `%%EOF`, metadata, attachments, JS, forms).

### SE3 — Nguyễn Tuấn Vinh
- [ ] **(T2)** Đọc và đóng dứt điểm toàn bộ comment `changes-requested` còn mở trên PR #16 (`CORE-02`, `OCR-01`).
- [ ] Implement `OCR-02`: trích xuất visible native text bằng PyMuPDF (`set_small_glyph_heights(True)`, loại `type == 3` / `opacity == 0`), giữ provenance `native`.
- [ ] Implement `OCR-03` + `OCR-04`: render `CropBox` 300 DPI, deskew OpenCV (transpose khối 2×2 khi đổi sang ma trận row-vector PyMuPDF), Tesseract 5 (`vie+eng`) trả token/bbox/confidence và lỗi/timeout có cấu trúc.
- [ ] Implement `OCR-05` + `OCR-07` (`P0`): text normalizer giữ `char_offset -> token_ids` (không dùng `page.search_for()`), chuẩn hóa visual top-left `CropBox` coords đạt round-trip `<= 1.5 pt` trên trang xoay 90°/270° và landscape.
- [ ] Implement `ML-08`: ánh xạ `DetectedEntitySpan` thành multi-line `Region` (`visual_rects[]`), pass 28/40 PDF (`12 Native + 12 Scanned + 2 Rotated + 2 Landscape`) trong `evaluation/gold_suite/`.

### SE4 — Dương Minh Đức
- [ ] Implement `RED-01*` + `RED-02*`: kiểm tra snapshot/bounds hữu hạn trong `CropBox`, bảo toàn bất biến bản gốc, merge vùng chồng và padding an toàn.
- [ ] Implement `RED-03` (`P0`): destructive native text/vector redaction qua `page.derotation_matrix` + `add_redact_annot` + `apply_redactions`, xử lý vector-outlined paths, giữ nguyên selectable text ngoài vùng xóa.
- [ ] Implement `RED-04` (`P0`): xóa pixel ảnh raster, strip `3 Tr` invisible OCR layer, decouple shared image XObjects / `/SMask` / `/Resources` / Form XObjects (`xref_copy`) trước khi bôi đen.
- [ ] Implement `RED-05*` (`P0`) + `RED-06` (`P0`): purge đệ quy Info/XMP `/Metadata`, `/PieceInfo`, annotations, `/AcroForm`, `/EmbeddedFiles`, `/JavaScript`/`/OpenAction`/`/AA`/`/URI`/`/Launch`, `/Outlines`, `/StructTreeRoot`, `/DSS`, `/XFA`, thumbnails, strip hidden `/OCProperties` streams; ghi non-incremental (`garbage=4`, đúng 1 `%%EOF`).
- [ ] Viết test chạy pass trên 40/40 PDF `DATA-04` và bàn giao output cho `CS2` audit CLI độc lập.

### SE1 — Đỗ Minh Tấn
- [ ] **(T2–T3)** Mở PR và merge `origin/feat/studio-viewer-review-upgrade` vào `main` (pass Playwright E2E).
- [ ] Dựng `frontend/apiClient.js` (`credentials: 'include'`, `X-CSRF-Token`, xử lý `401`/`403`/`409`/`413`/`422`).
- [ ] Mở rộng `frontend/reviewAdapter.js` hỗ trợ `VITE_API_MODE=api|mock` cho `FE-01..05` & `FE-08..10` khớp contract `CORE-03` của `SE2`.
- [ ] Thêm Playwright tests cho error states (intercept HTTP) và xác nhận `npm run build` xuất static SPA sạch (không thêm tính năng mock mới).

### CS1 — Nguyễn Quang Anh
- [ ] Rà soát `app/contracts/pii_taxonomy.py` và merge `docs/security/CORE-01-pii-policy.md` ký duyệt chính thức `CORE-01` (`P0`).
- [ ] Merge `docs/security/QA-01-acceptance-matrix.md` chốt ngưỡng F1/Recall, PDF limits, security gates và trace về function codes.
- [ ] Merge `docs/security/BE-12-audit-log-spec.md` (danh sách event & danh sách trường cấm raw PII/token).
- [ ] Review bảo mật thực chất (IDOR, CSRF, PDF bomb, hidden PDF keys) trên PR của `SE2`, `ML1`, `SE4`.

### CS2 — Hoàng Thị Kiều Ly
- [ ] Tạo `evaluation/adversarial_suite/` với script tái lập + **13/13 PDF synthetic `DATA-05`** (0 PII thật) + `manifest.json`: fake overlay, `3 Tr` hidden text, text trùng màu nền/ngoài CropBox, vector-outlined text, raster pixel leak, shared image XObject, shared `/SMask`/Form XObject, Info+XMP `/Metadata`, `/PieceInfo`, annotations/comments, `/AcroForm`/widgets, `/EmbeddedFiles`+`/JavaScript`, hidden OCG + incremental save (2+ `%%EOF`).
- [ ] Chạy audit CLI độc lập (`pdftotext`, `pdfimages`, `qpdf`, `strings`, `pikepdf`) trên tối thiểu 5 output từ `RED-03..06` của `SE4` và ghi biên bản trên PR review.

---

## 4. Nhịp kiểm soát tuần & Ngưỡng cắt dự phòng (Fallback Cut-line)

- **Thứ 2 – Thứ 3 (07–08/12):** Khóa `CORE-03` HTTP spec, merge Studio PR (`SE1`), merge Dockerfile/deps (`ML1`), đóng review PR #16 (`SE3`).
- **Tối Thứ 5 (10/12 — Check-in 15 phút):** Nếu thành viên nào không kịp tải 16–20h, cắt ngay phần P1 phụ để bảo vệ `P0`:
  - `SE2`: giữ cứng Postgres + Alembic + `BE-01..05` (lùi `BE-08` sang đầu tuần sau).
  - `ML1`: giữ cứng `worker` + `OPS-03` + `VER` AST guard + `VER-01` (lùi EN NER sang đầu tuần sau).
  - `SE3`: giữ cứng `OCR-02/05/07` + `ML-08` (lùi `OCR-03/04` sang tuần sau).
  - `SE4`: giữ cứng `RED-01..04` + `RED-06` (lùi các key hiếm của `RED-05` sang tuần sau).
- **Trưa Thứ 7 (12/12, 12h00):** Hạn mở toàn bộ PR để dành 24–36h cho review chéo và audit CLI.
- **Tối Chủ nhật (13/12, 22h00):** Chốt merge các PR đạt chuẩn; tuyệt đối không merge PR còn `changes-requested` hoặc fail `scripts/check_secrets.py`.

---

## 5. Success Metrics (Đo lúc 22h00 Chủ nhật 13/12)

- Tổng tiến độ thực tế tăng từ **~25% → ~55–60%** (tăng từ 10 → 28–32 task hoàn tất có bằng chứng).
- Cổng `P0`: đạt tối thiểu **10/17 task `P0`** có hiện thực đã kiểm thử (`CORE-01/02/03`, `BE-03`, `OPS-03`, `OCR-07`, `RED-03/04/05/06`).
- `docker compose config` hợp lệ; `postgres`, `api`, `worker`, `ml-service` khởi chạy sạch trong đó `worker`/`postgres`/`ml-service` giữ nguyên mạng `internal: true`.
- `SE3` pass **28/40** PDF mục tiêu `DATA-04` với sai số tọa độ `<= 1.5 pt`.
- `SE4` pass **40/40** PDF `DATA-04` (1 `%%EOF`, 0 text vùng xóa trích xuất lại); `ML1` pass AST guard (`0` import `fitz`/`pymupdf` trong `app/verification/`) và `VER-01/03` bắt được **100%** fixture tương ứng trong **13/13** `DATA-05`.
- `python3 scripts/check_secrets.py` trả `0` lỗi; `0` PR merge trong trạng thái `changes-requested`.

---

## 6. Unresolved Questions (Cần xác nhận trong buổi kickoff Thứ 2)

1. Lịch thi/môn học tuần 07/12 – 13/12 của từng bạn trong nhóm 5 người active có ai dưới 12h để kích hoạt sớm Fallback Cut-line không?
2. `CS1` và `CS2` đã thống nhất nhận phần phạm vi tài liệu/fixture/audit và chuyển giao phần code `P0` ở bảng trên chưa?
3. Các review comments còn mở trong PR #16 (`CORE-02`, `OCR-01`) có thay đổi nào ảnh hưởng đến schema `PageIR`/`VisualRect` mà `SE1`/`SE4` đang dùng không?
