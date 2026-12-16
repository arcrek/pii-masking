---
phase: 1
title: "Phase 1: CS2 (Hoàng Thị Kiều Ly) — DATA-05 PR & Audit CLI độc lập"
status: pending
priority: P0
effort: "8-10h"
owner: "CS2 (Hoàng Thị Kiều Ly / @lyly-1811)"
dependencies: []
---

# Phase 1: CS2 (Hoàng Thị Kiều Ly) — DATA-05 PR & Audit CLI độc lập

## Goal

Đưa bộ **13/13 fixture đối kháng `DATA-05`** lên `main` ngay trong **Ngày 1 (`17/12`)** để mở khóa kiểm định cho `SE4` (`RED`) và `ML1` (`VER`), sau đó review kỹ thuật `PR #48` + `VER-02..06` và hoàn tất **biên bản audit CLI độc lập (`0` leak, `1 %%EOF`)** trên toàn bộ 13/13 output `DATA-05` cùng 5 mẫu `DATA-04`.

## Context & Current State (Verified `2026-12-16`)

- Nhánh `origin/feat/cs2-data05-adversarial-suite` (commit `ef6b059`, `2026-12-14`, 30 files `+5,679 LOC`) đã chứa trọn bộ 13 PDF đối kháng tổng hợp (`ADV-01..ADV-13`, 0 PII thật), 13 annotation JSON, `evaluation/adversarial_suite/manifest.json` (`v1.0.0`), `engine/data/adversarial_suite_builder.py`, `tests/test_data05_adversarial_suite.py`, và `docs/data/DATA-05-adversarial-redaction-suite.md`, nhưng **chưa mở PR vào `main`**.
- Việc merge `DATA-05` sớm là điều kiện tiên quyết để `SE4` (Phase 3) và `ML1` (Phase 6) chạy hồi quy tự động ngay trên 13 ca đối kháng thật.

## Files to Create / Modify / Review

- **PR 1 (từ `origin/feat/cs2-data05-adversarial-suite` — mở sáng `17/12`):**
  - `docs/data/DATA-05-adversarial-redaction-suite.md`
  - `engine/data/adversarial_suite_builder.py`
  - `evaluation/adversarial_suite/manifest.json` + `pdfs/ADV-01..13.pdf` + `annotations/ADV-01..13.json`
  - `tests/test_data05_adversarial_suite.py`
- **Review targets (Phase 2: `19–21/12`):**
  - PR #48 (`app/redaction/*` sau khi `SE4` vá lỗi)
  - PR `VER-02/04/05/06` (`app/verification/*` của `ML1`)
- **Audit artifact (Phase 3: `22/12`):**
  - Create: `plans/reports/261222-cs2-data05-independent-cli-audit.md` (biên bản audit CLI độc lập — chỉ ghi mã fixture, SHA-256, mã lỗi, tuyệt đối không ghi raw PII thật).

## Implementation Steps

### Phase 1 — Mở PR & Merge `DATA-05` (Thứ 5, `17/12`)
1. Xác nhận lời mời collaborator GitHub `@lyly-1811` trên repo `arcrek/pii-masking`.
2. Rebase `feat/cs2-data05-adversarial-suite` lên `origin/main` (`cc52744`), chạy kiểm tra sạch trước khi mở PR:
   - `ruff check engine/data/adversarial_suite_builder.py tests/test_data05_adversarial_suite.py`
   - `python3 scripts/check_secrets.py --path .` (đảm bảo chuỗi synthetic `SYNTHETIC-ADV*` / `900-00-XXXX` không kích hoạt false-positive secret scanner).
   - `python3 -m pytest tests/test_data05_adversarial_suite.py -v`
3. Mở PR `feat(data-05): add 13 synthetic adversarial PDF security fixtures` vào `main`, gán reviewer `ML1` (`@arcrek`) và `SE4` (`@duongduc017`), nhận approve và merge bằng standard merge commit (`--merge`) ngay trong ngày `17/12`.

### Phase 2 — Review chéo `PR #48` & `VER-02..06` (Thứ 7 – Thứ 2, `19–21/12`)
4. Review bản vá PR #48 của `SE4` tập trung vào đối chiếu với các kịch bản `ADV-01..05` (XObject/SMask/Form decoupling), `ADV-06` (`3 Tr` lệch 2 pt), `ADV-10` (hidden payload), `ADV-11` (incremental `%%EOF`), `ADV-13` (vector outlined + chữ ký đè cạnh).
5. Review PR `VER-02/04/05/06` của `ML1`, xác nhận negative self-test `ADV-12` (`fake_overlay`) bị `VER-01`/`VER-02` đánh `FAIL` và `VER-03` bắt được mọi hidden payload chưa xóa.

### Phase 3 — Audit CLI độc lập trên output thật (Thứ 3, `22/12`)
6. Sau khi `SE4` + `ML1` hoàn tất tích hợp `RED-01..07 -> VER-01..06`, chạy quy trình redaction trên toàn bộ **12 ca cần xóa (`ADV-01..11, ADV-13`)**, kiểm tra negative gate trên **`ADV-12`** (chưa redact phải `FAIL`), và chạy trên **5 mẫu đại diện `DATA-04`** (1 native VI, 1 native EN, 1 scanned, 1 rotated 90°/270°, 1 mixed).
7. Trên mỗi PDF xuất sạch, chạy bộ công cụ CLI độc lập (không dùng `PyMuPDF`):
   - `pdftotext <clean.pdf> -` → xác nhận `0` chuỗi target PII còn trích xuất được, đồng thời safe neighbor text (đặc biệt `ADV-08` tight line spacing và `ADV-01..05` trang không bị redact) còn nguyên vẹn.
   - `pdfimages -png <clean.pdf> <tmpdir>/img` → kiểm tra trực tiếp ảnh trích xuất từ `ADV-01/02/03/13` xác nhận pixel vùng PII đã bị hủy thực sự và trang không bị redact giữ nguyên ảnh.
   - `qpdf --check <clean.pdf>` và đếm structural `%%EOF` → exit code `0`, đúng `1 %%EOF`, không còn `/Prev`.
   - `strings <clean.pdf>` + script `pikepdf` độc lập → xác nhận `0` `/Metadata`, `/PieceInfo`, `/EmbeddedFiles`, `/JavaScript`, `/OpenAction`, `/AcroForm`, `/XFA`, `/OCProperties`, `/ActualText`, `/Alt`.
8. Ghi biên bản kết quả 13/13 + 5/5 vào `plans/reports/261222-cs2-data05-independent-cli-audit.md` và đính kèm link trên PR đóng cổng Phase 2.

## Todo

- [ ] Xác nhận quyền collaborator `@lyly-1811` trên `arcrek/pii-masking`.
- [ ] Rebase `feat/cs2-data05-adversarial-suite`, pass `ruff`, `check_secrets.py`, `pytest tests/test_data05_adversarial_suite.py`.
- [ ] Mở PR `DATA-05` sáng `17/12` và merge `--merge` trong ngày `17/12`.
- [ ] Review PR #48 (`SE4`) và PR `VER-02..06` (`ML1`) trong `19–21/12`.
- [ ] Chạy audit CLI độc lập (`pdftotext`, `pdfimages`, `qpdf`, `strings`, `pikepdf`) trên 13/13 `DATA-05` + 5 mẫu `DATA-04` ngày `22/12`.
- [ ] Xuất biên bản `plans/reports/261222-cs2-data05-independent-cli-audit.md` xác nhận `0` leak.

## Verification

```bash
# Kiểm tra PR DATA-05 trước khi mở/merge
ruff check engine/data/adversarial_suite_builder.py tests/test_data05_adversarial_suite.py
python3 scripts/check_secrets.py --path .
python3 -m pytest tests/test_data05_adversarial_suite.py -v

# Lệnh mẫu audit CLI độc lập trên 1 PDF xuất sạch (lặp qua 13/13 DATA-05 + 5 DATA-04)
qpdf --check <clean.pdf>
pdftotext <clean.pdf> - | grep -iE "SYNTHETIC-ADV|900-00-" || echo "OK: 0 leaked synthetic tokens"
pdfimages -list <clean.pdf>
```

## Success Criteria

- `DATA-05` đã merge lên `main` bằng `--merge` trước `22:00 17/12`, `pytest tests/test_data05_adversarial_suite.py` pass 100%.
- Biên bản audit CLI độc lập xác nhận **12/12 ca redacted `DATA-05`** + **5/5 mẫu `DATA-04`** đạt `0` leak text/pixel/hidden-data và `1 %%EOF`; ca **`ADV-12` (`fake_overlay`)** bị verification engine chặn (`FAIL`).

## Risks & Fallback

- **Rủi ro:** Nếu `DATA-05` có test/fixture nào làm chậm CI hoặc đụng rule `check_secrets.py`, sửa ngay whitelist hoặc synthetic string trong ngày `17/12` để không làm trễ `SE4` và `ML1`.
- **Phụ thuộc chéo:** Bước audit CLI ngày `22/12` phụ thuộc vào Phase 3 (`SE4` merge PR #48) và Phase 6 (`ML1` `VER-02..06`); nếu `SE4` có build thử sớm ngày `19/12`, chạy audit vòng 1 sớm để bắt bug trước khi chốt.
