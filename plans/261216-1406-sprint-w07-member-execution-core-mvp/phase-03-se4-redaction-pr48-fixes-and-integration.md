---
phase: 3
title: "Phase 3: SE4 (Dương Minh Đức) — Vá Critical PR #48 (RED-01..07) & Tích hợp Sandbox"
status: pending
priority: P0
effort: "16-20h"
owner: "SE4 (Dương Minh Đức / @duongduc017)"
dependencies: [1]
---

# Phase 3: SE4 (Dương Minh Đức) — Vá Critical PR #48 (RED-01..07) & Tích hợp Sandbox

## Goal

Vá sạch **toàn bộ 7 lỗi Critical và 7 mục Important** đã được chỉ ra trong 2 review `CHANGES_REQUESTED` của `@RalfRicardo` và `@arcrek` trên **PR #48 (`feat/red-01-07-redaction-engine`)**, xác nhận output `RedactionEngine` pass độc lập `VER-01`/`VER-03` và **13/13 fixture `DATA-05`**, merge vào `main` đúng **Hard Gate 1 (`22:00 T6 18/12`)**, sau đó phối hợp `SE2` & `ML1` đóng gói chạy trong `OPS-03` sandbox của `BE-06`.

## Context & Current State (Verified `2026-12-16`)

- PR #48 (`origin/feat/red-01-07-redaction-engine`, head `ee15e38`, 7 files `+3,199 LOC`) có cấu trúc tốt (`validator.py` → `xobject_decoupler.py` → `engine.py` → `sanitizer.py` + `_stream_tokens.py`), nhưng đang bị **2 `CHANGES_REQUESTED`** do các lỗ hổng bảo mật thực tế khi kiểm chứng chéo với `VER-01`/`VER-03` trên `main`:
  - **C1 (Hidden OCG reveal & survival):** `sanitizer.py:110-185, 188-257, 316-388` xử lý rời từng stream trong `/Contents`, bỏ qua indirect `/AS` & `/OCMD /OCGs` array, bỏ qua inline `/OC << ... >>`, không xóa hidden XObject khỏi `/Resources/XObject` & không clear stream của nó.
  - **C2 (Hidden data bypass & `#XX` hex escape):** `sanitizer.py:260-313, 457-528` bỏ qua top-level indirect arrays (`L472`), bỏ qua stream `/Metadata`/`/EmbeddedFile`/`/JavaScript` (`L492`), không decode `#XX` trong PDF name, bỏ sót Tiling Pattern (`/PatternType 1`), Type 3 `/CharProcs`, trailer custom entries, và silent-skip lỗi parse (`except ValueError: continue`).
  - **C3 (Document corruption từ `/E` & `_FORBIDDEN_NAMES_SUBKEYS`):** `sanitizer.py:52, 81, 280-306, 406, 503-513` xóa mù `/E` trong Type 3 `/CharProcs` và `/Resources/*`; xóa `_FORBIDDEN_NAMES_SUBKEYS` (`AP`, `Dests`, ...) trên mọi indirect dict thay vì chỉ `/Catalog/Names`; cắt key không giữ key/value parity trong inline dict stream (`L280-306`); không xử lý `DP` & mixed indirect `/Properties`.
  - **C4 (`/UserUnit != 1` trên trang xoay):** `engine.py:190-199, 217-230` lệch tọa độ khi `/UserUnit != 1` và `/Rotate != 0` (trong khi `VER-01` xử lý đúng `/UserUnit`).
  - **C5 (Thứ tự `apply_redactions` vs pre-existing annotations):** `engine.py:239-280` chạy `apply_redactions()` trước `sanitize_hidden_data()`, làm các `/Redact` annotation độc hại có sẵn trong PDF đầu vào bị thực thi.
  - **C6 (Vector paths sống sót dưới hộp đen):** `engine.py:56-109, 232-265` bỏ sót straddling path trong ngưỡng `0.5 pt` và `_is_large_gridline_or_border` không kiểm tra `fill is None and len(items) <= 4`.
  - **C7 (CLI `--report` có thể ghi đè `--input` hoặc `--output`):** `engine.py:371-385`, `validator.py:335-355`.
  - **I1–I6:** XObject decoupler DAG DoS / Pass 1-2 double-clone / shared `/Contents` corruption / inherited `/Resources` (`xobject_decoupler.py:109-424`); `rotation_deg` & `page_number` chưa được validate (`validator.py:43-52, 392-408`); pad trước merge gây gộp 2 dòng sát nhau (`validator.py:220-320`); pin `pymupdf>=1.27.2.3` cho `PDF_REDACT_TEXT_REMOVE_INVISIBLE` + thêm check `opacity <= 0.0` (`engine.py:131-133, 267-275`, `requirements.txt:28`, `pyproject.toml:44`); bỏ default lỏng lẻo trong `RedactionRequest`/`RedactionRegionInput` + thêm adapter từ `LockedRevisionDTO` (`validator.py:54-99`); bổ sung test raw pixel (`doc.extract_image`) + `VER-01`/`VER-03` integration.

## Files to Create / Modify

- Modify (trên nhánh `feat/red-01-07-redaction-engine` của PR #48):
  - `app/redaction/_stream_tokens.py` (decode `#XX` PDF names, thêm `max_depth` chống RecursionError, fail-closed thay vì `return []`).
  - `app/redaction/sanitizer.py` (fix C1, C2, C3, C5: tách bước xóa pre-existing annotations/widgets + hidden OCG trước `apply_redactions()`, role-aware AST traversal khớp `VER-03`, scope `_FORBIDDEN_NAMES_SUBKEYS` vào `/Catalog/Names`, multi-stream `mc_stack` + fail-closed unclosed OCG, clear hidden XObject streams & forbidden stream objects, quét Tiling Pattern & Type 3 `/CharProcs` & trailer).
  - `app/redaction/xobject_decoupler.py` (fix I1: memoize DFS depth, giới hạn tổng clone xref cap, không double-clone Pass 1→2, clone shared `/Contents` trước khi rewrite `Do`, materialize inherited `/Resources`).
  - `app/redaction/validator.py` (fix C7, I2, I3, I5: validate `report_path` khác cả `input_pdf` và `output_pdf`, kiểm tra `contract.page_number == page_no` & `rotation_deg`, merge trên tọa độ chưa pad với tỷ lệ overlap dọc rồi mới pad & clamp, bỏ default lỏng lẻo ở `RedactionRequest`/`RedactionRegionInput`, thêm hàm adapter `from_locked_revision_dto(dto: LockedRevisionDTO, pages: Sequence[ReviewPageDTO | PageDimensionContract]) -> RedactionRequest` vì `LockedRevisionDTO` tại `app/contracts/api.py:122-131` không chứa `page_contracts`). <!-- Red Team 2026-12-16: F14 -->
  - `app/redaction/engine.py` (fix C4, C5, C6, C7, I4 + suggestions: fail-closed hoặc tính tỷ lệ `/UserUnit` khớp `VER-01`; xóa pre-existing annots/OCG trước `apply_redactions`; siết `_is_large_gridline_or_border` thành `fill is None and len(items) <= 4` & bỏ grace `0.5 pt`; thêm `opacity <= 0.0` cho invisible OCR; hoist `page.get_drawings()` theo trang; stream SHA-256 theo chunk + kiểm structural `%%EOF`/không `/Prev`; atomic write `--report` + exit code `2` cho lỗi validation + log `input_pdf.name`).
  - `requirements.txt:28` & `pyproject.toml:44` (đồng bộ pin `pymupdf>=1.27.2.3` hoặc kiểm chứng fallback tương thích `PDF_REDACT_TEXT_REMOVE_INVISIBLE`).
  - `tests/test_phase05_redaction.py` (thêm regression tests cho mọi mục C1–C7 & I1–I6, raw pixel `extract_image` check khớp hợp đồng `VER-02`, và integration test `RedactionEngine -> verify_text_redaction (VER-01) + verify_pdf_structure (VER-03)` + 13/13 `DATA-05`).

## Implementation Steps

### Phase 1 — Vá trọn bộ PR #48 & Merge (Thứ 5 – Thứ 6, `17–18/12` — Hard Gate 1)
1. Rebase `feat/red-01-07-redaction-engine` lên `origin/main` (chờ PR `DATA-05` của `CS2` merge trong `17/12` hoặc kéo sẵn fixture để test chéo).
2. **Vá `_stream_tokens.py` & `sanitizer.py` (C1, C2, C3):**
   - Bổ sung hàm giải mã `#XX` cho PDF name và `max_depth` cho `PdfObjectParser`.
   - Viết lại traversal có theo dõi role (`is_resource_map`, `is_charprocs_map`) giống `app/verification/structure_check.py`, giới hạn `_FORBIDDEN_NAMES_SUBKEYS` vào `/Catalog/Names`, xử lý key/value parity trong inline marked-content dict.
   - Xử lý `/Contents` của mỗi trang như một chuỗi token liên tục (`mc_stack` xuyên stream; fail-closed `UNSUPPORTED_OCG_STRUCTURE` khi gặp khối ẩn không đóng hoặc rule không xác định); dereference indirect `/AS`, `/OCMD/OCGs`, inline `/OC`, `DP`, mixed `/Properties`; xóa hidden XObject khỏi `/Resources/XObject` và xóa sạch stream của nó.
   - Duyệt cả top-level indirect arrays, forbidden stream objects (`/Metadata`, `/EmbeddedFile`, `/JavaScript`), Tiling Pattern (`/PatternType 1`), Type 3 `/CharProcs`, và trailer entries (`xref = -1`).
3. **Vá `xobject_decoupler.py` (I1):** Memoize `validate_form_xobject_depth`, áp tổng giới hạn clone xref (fail-closed `UNSUPPORTED_PDF_STRUCTURE`), clone shared `/Contents` trước khi rewrite `Do`, ghi `new_name` vào `first_occurrence_consumed` để tránh Pass 2 clone lặp, materialize inherited `/Resources`.
4. **Vá `validator.py` & `engine.py` (C4, C5, C6, C7, I2–I5):**
   - Thực thi bước strip pre-existing annotations/widgets và hidden OCG **trước** `page.apply_redactions()`.
   - Xử lý `/UserUnit != 1.0` trên trang xoay khớp `VER-01` (hoặc fail-closed `UNSUPPORTED_PDF_STRUCTURE` có test rõ ràng), validate `page_number` & `rotation_deg`, đổi thứ tự merge-trước-pad-sau trên `merge_and_pad_page_boxes`.
   - Siết vector heuristic (`fill is None and len(items) <= 4`, bỏ grace `0.5 pt`, hoist `page.get_drawings()`), thêm `opacity <= 0.0` cho invisible OCR, validate `report_path` khác `input_pdf`/`output_pdf` + atomic write, stream-hash SHA-256 + structural `%%EOF`, đồng bộ pin `pymupdf` và tạo adapter từ `LockedRevisionDTO` (bỏ default lỏng lẻo).
5. **Bổ sung test & qua review PR #48:**
   - Thêm regression tests cho đủ C1–C7, I1–I6, raw `extract_image` pixel verification (lưu ý làm rõ hợp đồng pixel trắng `255` vs đen `0` với `ML1` cho `VER-02`), và integration test gọi trực tiếp `verify_text_redaction` (`VER-01`) + `verify_pdf_structure` (`VER-03`) trên output `RedactionEngine` + **13/13 `DATA-05`**.
   - Yêu cầu `@RalfRicardo`, `@arcrek`, `@lyly-1811` re-review và merge `--merge` trước `22:00 18/12`.

### Phase 2–3 — Tích hợp `BE-06` Sandbox & Phối hợp Audit (Thứ 7 – Thứ 3, `19–22/12`)
6. Phối hợp `SE2` (Phase 5) kiểm chứng `python -m app.redaction.engine --input ... --plan ... --output ... --report ...` chạy sạch trong `app/worker/sandbox.py` (`env={}` scrubbed, `read_only` rootfs, staging dir `/tmp`, RSS cap).
7. Phối hợp `ML1` (Phase 6) và `CS2` (Phase 1) sửa tức thì mọi ca biên lộ ra khi chạy `VER-02/04/05/06` và audit CLI độc lập trên **13/13 `DATA-05`** + **40/40 `DATA-04`**.

## Todo

- [ ] Rebase PR #48 lên `main` mới nhất (đã có `VER-01/03` và `DATA-05`).
- [ ] Vá C1 (OCG split-stream, hidden XObject stream, indirect `/AS` & `/OCGs`, inline `/OC`, inherited `/Resources`).
- [ ] Vá C2 (indirect arrays, forbidden streams, `#XX` hex escapes, Pattern/`CharProcs`/trailer, fail-closed parse).
- [ ] Vá C3 (role-aware `/E` & `/Catalog/Names`, inline dict key/value parity, `DP`, mixed `/Properties`).
- [ ] Vá C4 (`/UserUnit != 1` trên trang xoay), C5 (strip annots trước `apply_redactions`), C6 (vector heuristic + `opacity <= 0.0`), C7 (`--report` path check + atomic write).
- [ ] Vá I1–I6 (`xobject_decoupler`, `rotation_deg`, merge-before-pad, `pymupdf` pin, `LockedRevisionDTO` adapter, raw pixel + `VER-01/03` integration tests).
- [ ] Đạt approve từ `SE2`/`ML1`/`CS2` và merge PR #48 (`--merge`) trước `22:00 18/12`.
- [ ] Xác nhận CLI `app.redaction.engine` chạy sạch trong `OPS-03` sandbox và pass 40/40 `DATA-04` + 13/13 `DATA-05`.

## Verification

```bash
ruff check app/redaction tests/test_phase05_redaction.py
python3 scripts/check_secrets.py --path .
python3 -m pytest tests/test_phase05_redaction.py tests/test_verification_ver01_ver03.py -v
# Kiểm tra chạy CLI trong chế độ tách tiến trình giống OPS-03 sandbox
python3 -m app.redaction.engine --help
```

## Success Criteria

- PR #48 được approve sạch (0 `CHANGES_REQUESTED`) và merge vào `main` bằng `--merge` trước `22:00 18/12`.
- `RedactionEngine` pass 40/40 `DATA-04` và 12/12 ca redacted `DATA-05` khi chấm bằng `VER-01` + `VER-03` (`0` leak, `1 %%EOF`), đồng thời không làm hỏng Type 3 font `/E` hay resource `/AP`.
- `from_locked_revision_dto(dto, pages)` khớp 100% với `app/contracts/api.py` (`LockedRevisionDTO` + `ReviewPageDTO`/`PageDimensionContract`) để `SE2` gắn trực tiếp vào `BE-06`. <!-- Red Team 2026-12-16: F14 -->

## Risks & Fallback (Hard Gate 1 — `22:00 T6 18/12`)

- **Rủi ro lớn nhất:** C1 + C2 + C3 trong `sanitizer.py` là phần phức tạp nhất toàn sprint; nếu `SE4` kẹt quá `22:00 18/12`, toàn bộ Phase 2 (`BE-06` export, `VER-02..06` integration, `CS2` audit) bị đóng băng.
- **Kịch bản leo thang:** Sáng `19/12`, nếu PR #48 vẫn còn lỗi Critical chưa pass `VER-03`, `ML1` (người viết `structure_check.py`) tham gia pair/commit trực tiếp lên nhánh PR #48 để hoàn tất phần `sanitizer.py` trong ngày `19/12`.
