---
title: "PR #64 review fixes for VER-02/04/05/06"
date: 2026-12-23
summary: "Fixed all 5 PR #64 review findings (explicit /Mask + RGBA alpha, Tier 2 OCR gate, Form DAG DoS + pixel budget, Pattern/ExtGState images, VER-06 DB anchor & heartbeat/cancel) and review suggestions."
---

# PR #64 review fixes for VER-02/04/05/06

## What happened
Addressed all requested changes on PR #64 (`feat/ml1-verification-ver02-ver04-ver05-ver06`, commit `7232c05`) after reproducing each finding directly in a CI-matching Python 3.11 container (`qpdf`, `poppler-utils`, `tesseract-ocr`):

1. **High #1 (`app/verification/image_check.py`)**: Explicit 1-bit `/Mask` Image XObject streams were ignored (`PASS` on dirty `/Mask` + fake overlay), and `_extract_projected_raw_pixels()` coerced `RGBA`/`LA` to `RGB` (dropping alpha silhouettes). Added explicit `/Mask` decoding and `MASK_UNREDACTED_PIXELS` checks, and preserved `("L", "LA", "RGB", "RGBA", "CMYK")` + `1->L` + transparency->`RGBA`.
2. **High #2 (`app/verification/image_check.py`)**: Tier 2 OCR skip used `r_ptp <= 8 or r_std <= 2.5`, skipping OCR on small high-contrast text (e.g. 7pt `"4829"` in a `500x460pt` target: `r_ptp=255`, `r_std <= 2.5`). Changed to `r_ptp <= 8 and r_std <= 2.5`.
3. **High #3 (`app/verification/image_check.py`)**: Acyclic binary Form XObject DAGs bypassed cycle/depth checks and triggered exponential `parse_content_stream()` calls. Added per-page `max_form_invocations=1024`, `max_image_placements=4096`, cached stream parsing by `objgen`, and fail-closed `CONTENT_STREAM_COMPLEXITY_EXCEEDED`.
4. **Important #4 (`app/verification/image_check.py`)**: Raster images inside Tiling `/Pattern` (`/PatternType 1`) or `/ExtGState /SMask /G` bypassed `VER-02`. Added fail-closed resource scanning (`UNSUPPORTED_PATTERN_IMAGE`, `UNSUPPORTED_EXTGSTATE_SMASK_IMAGE`) with sanitized numeric object paths and zero false positives on pure-vector patterns / `/SMask /None`.
5. **Important #5 (`app/verification/models.py`, `pii_rescan.py`, `runner.py`)**: Added optional `on_heartbeat` and `is_cancelled` callbacks to `verify_pii_rescan` / `verify_pdf_pii_rescan` / `run_verification` (aborting fail-closed with `VER06_CANCELLED` and propagating caller lease/tombstone exceptions), and allowed `RejectedRegionSpec` anchoring via LOCKED DB `(region_id, canonical_group)` in addition to `context_sha256`/`page_content_sha256` for mixed `ACCEPTED` + `REJECTED` pages.
6. **Review suggestions**: Closed `PIL.Image` instances in `decoded_cache` + added `max_decoded_pixels_per_page=64_000_000` (`IMAGE_PIXEL_BUDGET_EXCEEDED`), wrapped `rendered_png.unlink` in `try/finally`, switched `pdftoppm` to `-singlefile`, renamed `_box_exceeds_tolerance` to `_max_box_delta` (`integrity_check.py`), and added `rotation_deg` validation alias on `ExpectedPageSpec`.

## Verification
- Re-ran pre-fix reproduction script: all 5 findings flipped from bypass/error to expected fail-closed outcomes (`FAIL` / `INCONCLUSIVE` / `ACCEPTED`).
- `mypy --follow-imports=silent app/verification/{models,image_check,integrity_check,pii_rescan,runner,cli,__init__}.py` — 0 issues.
- `ruff check .` — All checks passed.
- `python3 scripts/check_secrets.py --path .` — 0 leaks.
- `docker compose config --quiet` — OK.
- `pytest tests/test_verification_ver01_ver03.py tests/test_verification_ver02_ver04_ver05_ver06.py` — 111 passed, 2 skipped.
- Full backend suite (`tests/` + `evaluation/test_evaluation.py` + `evaluation/test_vn_evaluation.py`) — 352 passed, 4 skipped.
- `git merge-tree --write-tree HEAD origin/main` — clean (0 conflicts).

## Next steps
- Review local diff, commit fixes on `feat/ml1-verification-ver02-ver04-ver05-ver06`, merge `origin/main` (standard merge commit), and push to PR #64 for re-review and CI verification.

> Historical work record — not durable authority. Prefer docs/specs/ADRs for current decisions.
