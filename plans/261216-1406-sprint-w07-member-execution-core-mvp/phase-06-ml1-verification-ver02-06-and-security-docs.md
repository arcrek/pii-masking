---
phase: 6
title: "Phase 6: ML1 (Nguyễn Đăng Đạt) — VER-02..06 (Zero-PyMuPDF), CI DATA-05 & CORE-01/QA-01"
status: pending
priority: P0
effort: "16-20h"
owner: "ML1 (Nguyễn Đăng Đạt / @arcrek)"
dependencies: [1, 3]
---

# Phase 6: ML1 (Nguyễn Đăng Đạt) — VER-02..06 (Zero-PyMuPDF), CI DATA-05 & CORE-01/QA-01

## Goal

Hoàn thiện trọn bộ **Independent Verification Engine (`VER-02`, `VER-04`, `VER-05`, `VER-06`)** với bất biến **zero-PyMuPDF (`0` import `fitz`/`pymupdf`)** và **zero ML dependencies trong container `worker`**, đưa bài test tự động `RED-01..07 -> VER-01..06` trên **13/13 fixture `DATA-05`** vào CI, đồng thời soạn bản thảo chuẩn cho `docs/security/CORE-01-pii-policy.md` & `QA-01-acceptance-matrix.md` để `CS1` ký duyệt và dọn sạch journal local W06.

## Context & Current State (Verified `2026-12-16`)

- Trên `main` (`cc52744`), `app/verification/` hiện có `models.py` (`VERIFIER_VERSION = "1.0.0"`, `combine_statuses`, `RedactionTarget`, `VerificationFinding`, `CheckResult`, `VerificationSummary`), `_logging.py` (`suppress_parser_logs`), `text_check.py` (`VER-01`, `pdfplumber`), `structure_check.py` (`VER-03`, `pikepdf` + `qpdf --check`), và `runner.py:18-50` (`run_verification` hiện chỉ chạy `VER-01` + `VER-03`).
- AST + runtime isolation guard nằm tại `tests/test_verification_ver01_ver03.py:175` (`test_ast_and_dynamic_import_guard_zero_fitz_or_pymupdf`) và quét tự động toàn bộ `app/verification/**/*.py`.
- `docker/Dockerfile:88-105` target `worker` đã cài sẵn `poppler-utils` (`pdftoppm`, `pdfimages`, `pdftotext`), `qpdf`, `tesseract-ocr`, `tesseract-ocr-vie`, `tesseract-ocr-eng`. `requirements-ml.txt` được cô lập chỉ trong `ml-service`; `MlServiceClient` nằm sẵn tại `app/ml_service/client.py:90-368` (`detect_blocks()` gọi `POST /v1/detect`).
- Có 1 file untracked ở local: `plans/journals/2026-12-12-ml1-sprint-w06-parallel-delivery-and-cross-provider-codex-re.md` cần commit sạch vào repo.

## Files to Create / Modify

- **PR 1 (dọn nhanh ngày `17/12` — hoặc gộp vào PR docs/security):**
  - Commit untracked: `plans/journals/2026-12-12-ml1-sprint-w06-parallel-delivery-and-cross-provider-codex-re.md`
  - Review: PR `DATA-05` (`CS2`), PR #48 (`SE4`), PR 1 `OCR` (`SE3`), PR `#40/#41` (`SE2`).
- **PR 2 (`feat/ml1-verification-ver02-ver04-ver05-ver06` — Phase 2, merge trước `22:00 21/12`):**
  - Create: `app/verification/image_check.py` (`VER-02`: ánh xạ CTM từ `pdfplumber` `page.images` + giải mã trực tiếp raw Image XObject & `/SMask` bằng `pikepdf`/`Pillow`/`numpy` để cắt kiểm tra pixel vùng `RedactionTarget` độc lập với mọi hộp đen phủ trên mặt; kết hợp `pdftoppm` + `tesseract` kiểm biên cho `ADV-06`/`ADV-13` — 0 import `fitz`). <!-- Red Team 2026-12-16: F4 -->
  - Create: `app/verification/integrity_check.py` (`VER-04`: kiểm tra độ toàn vẹn trang bằng `pikepdf` — số trang, kích thước CropBox/MediaBox, `/Rotate`, `/UserUnit`, không rỗng trang bất thường).
  - Create: `app/verification/pii_rescan.py` (`VER-06`: tách 2 bước — bước 1 chạy trong subprocess sandbox trích text toàn trang bằng `pdfplumber` trong `suppress_parser_logs()`; bước 2 chạy tại parent worker gọi `MlServiceClient.detect_blocks()` bắt buộc ở production (fail-closed `INCONCLUSIVE` khi mất kết nối) để tìm PII **ngoài vùng đã chọn**, loại trừ các span đã bị người dùng `REJECTED` trên nội dung không đổi, đánh `FAIL` và chặn xuất file khi phát hiện PII mới chưa duyệt nhưng **giữ nguyên trạng thái `LOCKED`** để người dùng tự mở lại Studio duyệt thêm — chỉ lưu `sha256_text` + loại nhãn + vị trí trang). <!-- Updated: Validation Session 1 - VER-06 fail keeps LOCKED snapshot -->
  - Create: `app/verification/cli.py` (CLI sandbox entrypoint `python -m app.verification.cli --input <pdf> --targets <json> --output <result.json> [--extracted-text-out <text.json>]` để `SE2` chạy toàn bộ `VER-01..04` + trích text `VER-06` bên trong `run_isolated_subprocess` với 0 secret, RSS cap, `os.killpg` và auto-heartbeat). <!-- Red Team 2026-12-16: F3 -->
  - Modify: `app/verification/models.py` (cập nhật `VERIFIER_VERSION = "2.0.0"`, hỗ trợ metadata báo cáo tổng hợp `VER-05` khớp `VerificationReportORM.details` và `VerificationReportResponse`).
  - Modify: `app/verification/runner.py` (`VER-05`: giữ backward-compatibility cho 7 caller hiện hữu trong `tests/test_verification_ver01_ver03.py` bằng tham số rõ ràng `expected_page_boxes=None`, `ml_client=None`, `rejected_regions=None`, `require_full_suite: bool = False` — riêng `export_stage.py` truyền `require_full_suite=True` để fail-closed khi thiếu đầu vào/mất `ml-service`). <!-- Red Team 2026-12-16: F11 -->
  - Modify: `requirements.txt`, `requirements-ml.txt`, `pyproject.toml`, `docker/Dockerfile` (chuyển `spacy`, `pyvi`, `huggingface-hub` sang `requirements-ml.txt` cô lập trong `ml-service` để đúng cam kết `api`/`worker` không chứa `spacy`; khai báo trực tiếp `Pillow`, `numpy`, và `opencv-python-headless` cho `worker`/CI). <!-- Red Team 2026-12-16: F9 -->
  - Modify: `.github/workflows/ci.yml:17-52` (cài `poppler-utils tesseract-ocr tesseract-ocr-vie tesseract-ocr-eng` cạnh `qpdf` trên `ubuntu-latest` để cả `VER-02` lẫn OCR tiếng Việt chạy thật trên CI, không skip). <!-- Red Team 2026-12-16: F9 -->
  - Modify: `tests/test_verification_ver01_ver03.py` (cập nhật có chủ đích `:236, 940, 949` tương thích bộ check mở rộng / `require_full_suite` và giữ nguyên AST + `sys.meta_path` guard tránh literal `"fitz"`/`"pymupdf"`). <!-- Red Team 2026-12-16: F11 -->
  - Create: `tests/test_verification_ver02_ver04_ver05_ver06.py` (unit + integration test cho `VER-02/04/05/06`, raster fake-overlay & `/SMask` test, `VER-06` outside-region + `REJECTED` suppression test, và chuỗi `RED-01..07 -> VER-01..06` trên **13/13 fixture `DATA-05`**, gồm xác nhận `ADV-12` fake overlay bị `FAIL`). <!-- Red Team 2026-12-16: F4, F11 -->
- **PR 3 (`docs/security-core01-qa01-be12` — mở trước `20/12`, chờ `CS1` approve trước `22:00 21/12`):**
  - Create: `docs/security/CORE-01-pii-policy.md` (trích xuất chính xác từ `app/contracts/pii_taxonomy.py:20-133`: `TAXONOMY_VERSION="1.0.0"`, 6 `CanonicalGroup`, 13 `EXCLUDED_LABELS`, 15 nhãn VI + 21 nhãn EN, ví dụ dương/âm, quy tắc che phủ).
  - Create: `docs/security/QA-01-acceptance-matrix.md` (ma trận tiêu chuẩn nghiệm thu ánh xạ tới mã task: ngưỡng F1/Recall NER, giới hạn PDF bomb `intake_validator.py:39-45`, sai số tọa độ `<= 1.5 pt`, cổng bảo mật `13/13 DATA-05`, RBAC/CSRF/audit gates).

## Implementation Steps

### Phase 1 — Review Mở khóa & Commit Journal W06 (Thứ 5 – Thứ 6, `17–18/12`)
1. Commit sạch file `plans/journals/2026-12-12-ml1-sprint-w06-parallel-delivery-and-cross-provider-codex-re.md` lên nhánh docs/chore nhỏ và merge `--merge`.
2. Review nhanh PR `DATA-05` của `CS2` (ngày `17/12`), re-review bản vá PR #48 của `SE4` (tập trung kiểm tra `sanitizer.py` khớp 100% với `app/verification/structure_check.py`), và review PR `#40/#41` của `SE2`.
3. Chốt rõ hợp đồng raw-pixel với `SE4`: xác nhận `VER-02` kiểm tra đồng nhất vùng pixel đã bị xóa (chấp nhận nền đồng nhất 0 hoặc 255 sau khi `RED` ghi đè pixel thật và `pdftoppm` render hộp đen, đồng thời kiểm tra `pdfimages`/raw stream không còn pixel chữ PII gốc).

### Phase 2 — Implement `VER-02/04/05/06`, CI `DATA-05` & Soạn `CORE-01`/`QA-01` (Thứ 7 – Thứ 2, `19–21/12`)
4. **Implement `VER-02` (`app/verification/image_check.py`):**
   - Ánh xạ CTM vị trí đặt ảnh trên trang (`pdfplumber` `page.images` kết hợp `pikepdf` Image XObject & `/SMask`), giải mã trực tiếp buffer raw ảnh + `/SMask` bằng `Pillow`/`numpy` và cắt đúng vùng `RedactionTarget` để xác nhận pixel gốc đã bị ghi đè đồng nhất (chống hoàn toàn fake black overlay phủ lên ảnh raster chưa xóa ở `ADV-01/02/03/12/13`, đồng thời giữ ảnh không bị redact nguyên vẹn). <!-- Red Team 2026-12-16: F4 -->
   - Kết hợp render `pdftoppm -png -r 150` + OCR nhẹ (`tesseract`) trên crop vùng xóa/biên để bắt lớp chữ ẩn hoặc vector-outlined sót (`ADV-06`, `ADV-13`), ghi `VerificationFinding` hoàn toàn không chứa raw text. (Mọi `subprocess` chạy bên trong `app/verification/cli.py` dưới `OPS-03` `run_isolated_subprocess`). <!-- Red Team 2026-12-16: F3, F4 -->
5. **Implement `VER-04` (`app/verification/integrity_check.py`):**
   - Dùng `pikepdf` đối chiếu file xuất sạch với hợp đồng trang đầu vào (`expected_page_count`, `expected_page_boxes`: CropBox width/height, `/Rotate`, `/UserUnit`): phát hiện mất trang, xoay sai hướng, biến dạng tỷ lệ vượt ngưỡng dung sai (`> 1.5 pt`), hoặc file không mở được (`FAIL`/`INCONCLUSIVE`).
6. **Implement `VER-06` (`app/verification/pii_rescan.py`) theo đúng hợp đồng `function-backlog.csv` & ranh giới `OPS-03`:**
   - Bước 1 (trong subprocess sandbox `app/verification/cli.py`): dùng `pdfplumber` (bọc `suppress_parser_logs()`) trích text còn lại ra file tạm trong `staging_dir`.
   - Bước 2 (trong parent worker `export_stage.py`, có `ML_SERVICE_TOKEN`): gọi `MlServiceClient.detect_blocks()` (bắt buộc ở production — mất kết nối trả fail-closed `INCONCLUSIVE`, không fallback về regex-only bỏ sót `PERSON`/`ADDRESS`!), quét tìm tín hiệu PII **ngoài vùng đã chọn**, bỏ qua các span trùng với vùng đã bị người dùng `REJECTED` trên nội dung không đổi, và trả `FAIL` chặn xuất file (ghi finding PII-free vào báo cáo, **giữ nguyên trạng thái `LOCKED`** để người dùng tự mở lại Studio khoanh thêm — không tự động mutate `review_revisions` trong worker) nếu phát hiện PII mới chưa duyệt — chỉ lưu `sha256_text`, `entity_type`, `page_number`, tuyệt đối 0 raw text; xóa ngay file text tạm khỏi `staging_dir`. <!-- Updated: Validation Session 1 - VER-06 fail keeps LOCKED snapshot -->
7. **Hoàn thiện `VER-05` (`app/verification/runner.py`, `cli.py`, `models.py`):**
   - Mở rộng `run_verification(...)` chạy đầy đủ `VER-01..06` với `require_full_suite=True` ở `export_stage.py` (fail-closed khi thiếu `expected_page_boxes` hoặc `ml_client`) và tương thích ngược cho 7 caller ở `tests/test_verification_ver01_ver03.py` (cập nhật `:940, 949` rõ ràng), giữ `combine_statuses()` fail-closed (`FAIL > INCONCLUSIVE > PASS`) và `to_report_details()` khớp `VerificationReportORM.details`. <!-- Red Team 2026-12-16: F3, F11 -->
8. **Cập nhật Dependencies, CI & Test 13/13 `DATA-05`:**
   - Chuyển `spacy`, `pyvi`, `huggingface-hub` từ `requirements.txt` sang `requirements-ml.txt` (chỉ cài trong `ml-service`), khai báo tường minh `Pillow`, `numpy`, `opencv-python-headless` cho `worker`/CI; cài thêm `poppler-utils tesseract-ocr tesseract-ocr-vie tesseract-ocr-eng` cạnh `qpdf` trong `.github/workflows/ci.yml`. <!-- Red Team 2026-12-16: F9 -->
   - Viết `tests/test_verification_ver02_ver04_ver05_ver06.py` chạy tự động chuỗi `RedactionEngine -> run_verification (VER-01..06)` trên toàn bộ **13/13 `DATA-05`** (`12/12` redacted ca `PASS`, `ADV-12` fake overlay `FAIL`), thêm test fake raster overlay + `/SMask` + `VER-06` outside-region/`REJECTED` suppression, và chạy lại `TestZeroPyMuPDFIsolation` xác nhận `0` import `fitz`/`pymupdf`. <!-- Red Team 2026-12-16: F4, F11 -->
9. **Soạn `docs/security/CORE-01-pii-policy.md` & `QA-01-acceptance-matrix.md`:** Mở PR chung với `BE-12-audit-log-spec.md` của `SE2` ngày `20/12`, gán `CS1` (`@nguyen-quang-anh205`) làm approver chính thức (Phase 7).

### Phase 3 — Hỗ trợ `BE-06`, Audit `CS2` & Đồng bộ Backlog (Thứ 3 – Thứ 4, `22–23/12`)
10. Hỗ trợ `SE2` nối `VER-01..06` vào `export_stage.py` và hỗ trợ `CS2` đối chiếu biên bản audit CLI 13/13 `DATA-05`.
11. Chủ trì đồng bộ `plans/261101-1815-mvp-function-breakdown/function-backlog.csv` ở Phase 8.

## Todo

- [ ] Commit sạch journal local W06 và hoàn tất review PR `CS2` (`DATA-05`), PR #48 (`SE4`), PR `#40/#41` (`SE2`).
- [ ] Implement `VER-02` (`app/verification/image_check.py` — `pdftoppm` + `Pillow`/`numpy` + `pikepdf`, 0 `fitz`).
- [ ] Implement `VER-04` (`app/verification/integrity_check.py` — `pikepdf` page count/CropBox/rotation/`/UserUnit`).
- [ ] Implement `VER-06` (`app/verification/pii_rescan.py` — `pdfplumber` + `MlServiceClient.detect_blocks()`, 0 ML pkg in worker).
- [ ] Cập nhật `VER-05` (`app/verification/runner.py`, `models.py`) gom `VER-01..06` + thêm `poppler-utils` vào `.github/workflows/ci.yml`.
- [ ] Viết & chạy xanh `tests/test_verification_ver02_ver04_ver05_ver06.py` gồm 13/13 `DATA-05` + AST guard `0` `fitz`.
- [ ] Soạn `docs/security/CORE-01-pii-policy.md` và `docs/security/QA-01-acceptance-matrix.md`, gửi `CS1` ký duyệt.

## Verification

```bash
ruff check app/verification tests/test_verification_*.py
python3 scripts/check_secrets.py --path .
python3 -m pytest tests/test_verification_ver01_ver03.py tests/test_verification_ver02_ver04_ver05_ver06.py -v
# Kiểm tra AST guard độc lập: 0 import fitz/pymupdf trong toàn bộ app/verification/
python3 -m pytest tests/test_verification_ver01_ver03.py -k "TestZeroPyMuPDFIsolation" -v
```

## Success Criteria

- `app/verification/` hỗ trợ đủ `VER-01..06` với `0` import `fitz`/`pymupdf` (cả AST lẫn runtime `sys.meta_path` blocker) và `0` ML packages cài thêm vào `worker`.
- CI chạy thật `qpdf` + `poppler-utils`, pass 100% bài test `RED -> VER` trên **13/13 fixture `DATA-05`** (`12/12 PASS` sau redact, `ADV-12 FAIL`).
- `CORE-01-pii-policy.md` và `QA-01-acceptance-matrix.md` đã mở PR và được `CS1` approve lên `main`.

## Risks & Fallback (Hard Gate 2 — `22:00 T2 21/12`)

- **Rủi ro 1:** Nếu `SE4` trễ PR #48 quá `22:00 18/12`, `ML1` phải phân bổ ~1 ngày (`19/12`) hỗ trợ vá `sanitizer.py`.
- **Rủi ro 2 (Cut-line `VER-06`):** `VER-06` cần so khớp span ngoài vùng đã duyệt với tập `REJECTED` của revision khóa để không lặp cảnh báo trên nội dung không đổi; nếu đến `22:00 21/12` việc tinh chỉnh lọc `REJECTED` trên văn bản dịch chuyển tọa độ vẫn còn edge case, ưu tiên chốt merge `VER-01..05` trước để bảo vệ `QA-02`, hoàn thiện nốt tinh chỉnh `VER-06` đầu tuần sau (không bao giờ hạ `VER-06` xuống chỉ kiểm vùng `ACCEPTED` vốn đã do `VER-01` phụ trách). <!-- Red Team 2026-12-16: F4 -->
