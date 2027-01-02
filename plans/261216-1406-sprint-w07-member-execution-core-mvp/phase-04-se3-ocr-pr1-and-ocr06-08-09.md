---
phase: 4
title: "Phase 4: SE3 (Nguyễn Tuấn Vinh) — OCR PR 1 (02..07/ML-08) & PR 2 (OCR-06/08/09)"
status: pending
priority: P0
effort: "16-20h"
owner: "SE3 (Nguyễn Tuấn Vinh / @haohan233-tvinh)"
dependencies: []
---

# Phase 4: SE3 (Nguyễn Tuấn Vinh) — OCR PR 1 (02..07/ML-08) & PR 2 (OCR-06/08/09)

## Goal

Giải phóng ngay nhánh `origin/feat/se3-ocr-core-pipeline` dưới dạng **PR 1 (`OCR-02/03/04/05/07 + ML-08`)** trong **48 giờ đầu (`17–18/12`)** để mở khóa `BE-06` cho `SE2`, sau đó mở **PR 2** hoàn thiện trọn bộ **`OCR-06`** (multi-column reading order), **`OCR-08`** (đánh giá chất lượng trang OCR), **`OCR-09`** (hợp nhất trang `MIXED` native + OCR) và bộ lắp ráp `PageIR` hoàn chỉnh pass **40/40 PDF `DATA-04`**.

## Context & Current State (Verified `2026-12-16`)

- Nhánh `origin/feat/se3-ocr-core-pipeline` (head `0c70b4d`, commit cuối `2026-12-08`, `+4,346/-39`) đã cài đặt đầy đủ:
  - `app/ocr/native_extractor.py` (`extract_native_page`, `extract_native_tokens` — lọc `3 Tr` & `opacity=0` qua `get_texttrace()`)
  - `app/ocr/scanned_extractor.py` (`extract_scanned_page`, `estimate_skew_angle`, `deskew_image`)
  - `app/ocr/tesseract_engine.py` (`TesseractOcrEngine.recognize_image` — zero-PyMuPDF CLI TSV wrapper)
  - `app/ocr/normalizer.py` (`normalize_tokens_to_page_text`, `normalize_bbox_to_visual`)
  - `app/ocr/region_mapper.py` (`map_entities_to_regions`)
  - 3 bộ test: `tests/test_ocr02_ocr05_native.py`, `tests/test_ocr03_ocr04_ml08.py`, `tests/test_se3_independent_e2e.py`.
- **3 khoảng trống xác thực cần đóng trong PR 2:**
  1. `normalizer.py:160` mới dùng `cluster_rects_by_line(...)` một trục — chưa có tách cột/gutter/bảng (`OCR-06`), nên văn bản 2 cột bị trộn dòng ngang.
  2. Chưa có bộ đánh giá chất lượng trang thống nhất (`OCR-08`) tổng hợp cảnh báo garbled/ToUnicode/low-DPI/vùng ảnh thiếu chữ/chữ viết tay vào `PageIR.quality`/`warnings`.
  3. Chưa có bộ điều phối trang `MIXED` (`OCR-09`) crop vùng ảnh nhúng → chạy OCR → khử trùng lặp không gian/văn bản với text native (và chặn `3 Tr` không tin cậy) → lắp ráp `PageIR` hoàn chỉnh (hiện mới có `PageClassificationResult.to_page_ir()` tạo `PageIR` rỗng tại `classifier.py:59-74`).
- **Lưu ý quan trọng khi rebase PR 1:** Nhánh `origin/feat/se3-ocr-core-pipeline` có sửa `plans/261101-1815-mvp-function-breakdown/function-backlog.csv` từ ngày 08/12 — cần tách hoặc rebase cẩn thận để không xung đột với đợt đồng bộ backlog cuối sprint (Phase 8).

## Files to Create / Modify

- **PR 1 (từ `origin/feat/se3-ocr-core-pipeline` — mở sáng `17/12`, merge trước `22:00 18/12`):**
  - `app/contracts/geometry.py`
  - `app/ocr/{__init__,classifier,native_extractor,scanned_extractor,tesseract_engine,normalizer,region_mapper}.py`
  - `tests/test_ocr02_ocr05_native.py`, `tests/test_ocr03_ocr04_ml08.py`, `tests/test_se3_independent_e2e.py`
  - *(Khuyến nghị drop thay đổi `function-backlog.csv` khỏi PR 1 để tránh merge conflict, để Phase 8 đồng bộ tập trung 1 lần).*
- **PR 2 (`feat/se3-ocr-06-08-09-mixed-pipeline` — mở `20/12`, merge trước `22:00 21/12`):**
  - Create: `app/ocr/layout_order.py` (`OCR-06`: phát hiện cột/gutter dọc, nhóm block/bảng và sắp thứ tự đọc trước khi nối `normalized_text` + giữ mapping `char_offset -> token_ids`).
  - Create: `app/ocr/quality.py` (`OCR-08`: đánh giá `PageQuality` giữ đúng enum chuẩn `OK` / `NEEDS_ATTENTION` / `FAILED` tại `app/contracts/document_ir.py:25-28` + danh sách mã cảnh báo `warnings: List[str]` không chứa raw PII như `LOW_OCR_CONFIDENCE`, `GARBLED_TEXT`, `EMPTY_IMAGE_PAGE`, `HANDWRITING_SUSPECTED`). <!-- Red Team 2026-12-16: F2 -->
  - Create: `app/ocr/mixed_pipeline.py` (`OCR-09`: điều phối trọn gói qua 1 tên hàm chuẩn duy nhất `process_page_to_ir(page, *, engine=None, ...) -> PageIR` cho cả `NATIVE`, `SCANNED_FLATTENED`, và `MIXED` — crop vùng ảnh chưa có native text, chạy `TesseractOcrEngine`, khử trùng lặp token native vs OCR theo IoU + độ tương đồng text, giữ nguyên `source: "native" | "ocr"`). <!-- Red Team 2026-12-16: F2, F10 -->
  - Modify: `requirements.txt`, `pyproject.toml`, `docker/Dockerfile` (hoặc `requirements-worker.txt` phối hợp `ML1`/`SE2`) — khai báo trực tiếp `Pillow`, `numpy`, và `opencv-python-headless` (không dựa vào transitive dependency từ `spacy`) + bổ sung `tesseract-ocr`, `tesseract-ocr-vie`, `tesseract-ocr-eng` vào `.github/workflows/ci.yml` để CI chạy thật OCR tiếng Việt thay vì skip. <!-- Red Team 2026-12-16: F9 -->
  - Modify: `app/ocr/normalizer.py` (tích hợp `layout_order.py` giữ backward-compatible cho test PR 1) và `app/ocr/__init__.py` (export lazy các entry point mới).
  - Create: `tests/test_ocr06_ocr08_ocr09.py` (unit + integration pass **40/40 PDF `DATA-04`** gồm trang 2 cột, bảng, mixed, xoay 90°/270°, landscape).

## Implementation Steps

### Phase 1 — Mở PR 1 & Merge Mở khóa `BE-06` (Thứ 5 – Thứ 6, `17–18/12` — Hard Gate 1)
1. Rebase `origin/feat/se3-ocr-core-pipeline` lên `origin/main` (`cc52744`); bỏ phần diff trên `function-backlog.csv` để tránh xung đột.
2. Kiểm tra lại toàn bộ review comments còn mở từ PR #16 (`CORE-02`, `OCR-01`) để bảo đảm đã xử lý triệt để trong `geometry.py` và `classifier.py`.
3. Chạy kiểm chứng đầy đủ trên môi trường Python 3.11 có đủ `tesseract-ocr`, `tesseract-ocr-vie`, `tesseract-ocr-eng`, `Pillow`, `numpy`, và `opencv-python-headless` (cập nhật `.github/workflows/ci.yml` + `requirements.txt`/`Dockerfile` để CI và `worker` không skip ngầm các test live OCR/OpenCV): <!-- Red Team 2026-12-16: F9 -->
   - `ruff check app/ocr app/contracts/geometry.py tests/test_ocr*.py tests/test_se3_independent_e2e.py`
   - `python3 -m pytest tests/test_ocr01_classifier.py tests/test_ocr02_ocr05_native.py tests/test_ocr03_ocr04_ml08.py tests/test_se3_independent_e2e.py -v`
   - Xác nhận pass tối thiểu **28/40 PDF** (`12 Native + 12 Scanned + 2 Rotated + 2 Landscape`) với sai số round-trip tọa độ `<= 1.5 pt`.
4. Mở PR 1 ngay sáng `17/12`, gán reviewer `SE4`, `SE1`, `ML1`; xử lý comment nhanh và merge `--merge` trước `22:00 18/12`. **Tuyệt đối không chờ viết xong `OCR-06/08/09` mới mở PR 1.**

### Phase 2 — Xây PR 2 (`OCR-06`, `OCR-08`, `OCR-09`) & Nối `BE-06` (Thứ 7 – Thứ 2, `19–21/12`)
5. **Implement `OCR-06` (`app/ocr/layout_order.py`):**
   - Phân tích phân bố chiếu ngang (horizontal projection / vertical gutter detection) trên tập token trong hệ tọa độ đọc (`reading_rects`) để phân tách vùng header/footer toàn trang và các cột dọc (2–3 cột), cũng như gom ô bảng đơn giản theo hàng/cột.
   - Đảm bảo `normalize_tokens_to_page_text()` không bao giờ chèn lẫn token giữa cột trái và cột phải trên cùng một dải `y`, và bảo toàn 100% ánh xạ `char_offset -> token_ids` cho `ML-08`.
6. **Implement `OCR-08` (`app/ocr/quality.py`):**
   - Chuẩn hóa bộ chỉ số chất lượng trang (`mean_ocr_confidence`, tỷ lệ ký tự replacement/garbled hoặc kiểm soát bất thường, tỷ lệ diện tích ảnh lớn không có token, trang trống/hỏng), trả về đúng `PageQuality` chuẩn (`OK` | `NEEDS_ATTENTION` | `FAILED` khớp `app/contracts/document_ir.py:25-28` & `frontend/Studio.jsx:542`) cùng mảng mã cảnh báo `warnings: List[str]` không chứa raw PII để `BE-06` lưu vào cột `DocumentPageORM.warnings` (migration `0003` ở Phase 5) và `FE-04`/`FE-10` hiển thị. <!-- Red Team 2026-12-16: F2 -->
7. **Implement `OCR-09` (`app/ocr/mixed_pipeline.py`):**
   - Cung cấp 1 entry point chuẩn duy nhất `process_page_to_ir(page, *, engine=None, ...) -> PageIR` (được `SE2` gọi bên trong CLI subprocess `app/worker/stages/analyze_subprocess.py`):
     - `NATIVE` → `extract_native_page` → `normalize_tokens_to_page_text` (`OCR-06`) → `evaluate_page_quality` (`OCR-08`).
     - `SCANNED_FLATTENED` → `extract_scanned_page` → `normalize_tokens_to_page_text` → `evaluate_page_quality`.
     - `MIXED` → chạy song song trích xuất native (đã lọc `3 Tr` ẩn) + OCR trên các vùng ảnh nhúng (hoặc render trang đã mask vùng native), khử trùng lặp token giao nhau theo IoU `>= 0.5` ưu tiên provenance `native`, sắp thứ tự đọc `OCR-06`, chấm chất lượng `OCR-08` và trả về `PageIR` hoàn chỉnh. <!-- Red Team 2026-12-16: F2, F10 -->
8. Viết `tests/test_ocr06_ocr08_ocr09.py` xác nhận pass **40/40 PDF `DATA-04`** (bao gồm các PDF 2 cột & mixed còn lại), mở PR 2 và merge `--merge` trước `22:00 21/12`.

### Phase 3 — Hỗ trợ tinh chỉnh `QA-02` (Thứ 3 – Thứ 4, `22–23/12`)
9. Phối hợp `SE1` và `SE2` kiểm tra hiển thị bounding box trên Studio cho PDF xoay, đa cột và mixed trong phiên `QA-02` (Phase 8).

## Todo

- [ ] Rebase `origin/feat/se3-ocr-core-pipeline` lên `main` (bỏ diff `function-backlog.csv`) và mở PR 1 sáng `17/12`.
- [ ] Xác nhận PR 1 pass `ruff`, `check_secrets.py`, toàn bộ test OCR + 28/40 `DATA-04` (`<= 1.5 pt`) và merge `--merge` trước `22:00 18/12`.
- [ ] Implement `OCR-06` (`app/ocr/layout_order.py`) phân cột/gutter giữ nguyên `char_offset -> token_ids`.
- [ ] Implement `OCR-08` (`app/ocr/quality.py`) chấm chất lượng trang + structured PII-free warnings.
- [ ] Implement `OCR-09` (`app/ocr/mixed_pipeline.py`) hợp nhất `MIXED` native+OCR và xuất `PageIR` thống nhất cho `BE-06`.
- [ ] Pass 40/40 PDF `DATA-04` trong `tests/test_ocr06_ocr08_ocr09.py` và merge PR 2 (`--merge`) trước `22:00 21/12`.

## Verification

```bash
ruff check app/ocr app/contracts/geometry.py tests/test_ocr*.py tests/test_se3_independent_e2e.py
python3 scripts/check_secrets.py --path .
python3 -m pytest tests/test_ocr01_classifier.py tests/test_ocr02_ocr05_native.py tests/test_ocr03_ocr04_ml08.py tests/test_se3_independent_e2e.py tests/test_ocr06_ocr08_ocr09.py -v
# Đảm bảo import app.ocr không kéo pymupdf/cv2 ở cấp package (tương thích api container)
python3 -c "import sys, app.ocr; assert 'fitz' not in sys.modules and 'pymupdf' not in sys.modules"
```

## Success Criteria

- PR 1 (`OCR-02..07 + ML-08`) đã merge vào `main` trước `22:00 18/12`.
- PR 2 (`OCR-06/08/09` + `process_page_to_ir`) đã merge vào `main` trước `22:00 21/12`, đạt **40/40 PDF `DATA-04`** với độ lệch tọa độ `<= 1.5 pt` và không còn trộn chữ giữa 2 cột.
- `app/ocr/__init__.py` giữ nguyên lazy import (0 eager import `fitz`/`cv2`) để không phá AST/runtime isolation của `app/api/`.

## Risks & Fallback

- **Hard Gate 1 (`22:00 T6 18/12`):** Nếu `SE3` chưa kịp mở/chốt PR 1, sáng `19/12` `SE2` tiếp quản rebase và mở PR 1 từ nhánh `origin/feat/se3-ocr-core-pipeline` sẵn có để không làm tắc `BE-06`.
- **Hard Gate 2 (`22:00 T2 21/12`):** Nếu thuật toán phát hiện bảng/đa cột phức tạp của `OCR-06` gặp ca biên mất thời gian, tách ưu tiên merge `OCR-08` + `OCR-09` + `OCR-06` (heuristic 2 cột chuẩn) để kịp `QA-02`, lùi bảng lồng nhau sang tuần hardening.
