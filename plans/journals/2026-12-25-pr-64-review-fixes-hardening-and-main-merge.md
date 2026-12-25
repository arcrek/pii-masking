---
title: "PR #64 review fixes hardening and main merge"
date: 2026-12-25
summary: "Audited local PR #64 review fixes, closed two VER-02 resource-scan edge cases, merged origin/main (PG16 CI), and passed full CI suite."
---

# PR #64 review fixes hardening and main merge

## What happened
Audited all 5 review findings and suggestions on PR #64 (`feat/ml1-verification-ver02-ver04-ver05-ver06`) against existing unpushed local commits (`e088ffb`, `a5c630f`) and `origin/main`.

Found and fixed two remaining edge cases in `app/verification/image_check.py` (commit `0ddb6f4`) with regression tests in `tests/test_verification_ver02_ver04_ver05_ver06.py`:
1. Malformed `/ExtGState /SMask /G` pointing directly to an `/Image` XObject now immediately emits fail-closed `UNSUPPORTED_EXTGSTATE_SMASK_IMAGE` instead of attempting to parse raw image bytes as content-stream operators.
2. `_walk_stream()` now skips re-scanning `resource_chain[0]` when a nested Form XObject inherits `/Resources` unchanged, preventing benign pages with a direct `/Resources` dict containing vector Tiling `/Pattern`s and multiple inheriting Form XObjects from falsely exhausting `max_form_invocations`.

Merged `origin/main` (`384ac19`, standard merge commit `3d29d85`) so `.github/workflows/ci.yml` combines both the PostgreSQL 16 service (`REQUIRE_PG16_TESTS=1`) from PR #61 and `poppler-utils`/`tesseract-ocr` from PR #64 cleanly with zero conflicts.

## Verification
Verified inside `pii-masking-ci-test:py311` alongside a live `postgres:16-alpine` container (`REQUIRE_PG16_TESTS=1`):
- `docker compose config --quiet` — OK
- `mypy --follow-imports=silent app/verification/{models,image_check,integrity_check,pii_rescan,runner,cli,__init__}.py` — 0 issues
- `ruff check .` — All checks passed
- `python3 scripts/check_secrets.py --path .` — 0 leaks (419 files scanned)
- `pytest tests/ evaluation/test_evaluation.py evaluation/test_vn_evaluation.py -q` — **359 passed, 4 skipped** (including 3/3 `tests/test_pg16_integration.py` and 111/111 verification unit tests; 2 skips for optional `en_core_web_lg` model and 2 skips for auto-enabled DATA-05 tests awaiting upstream merges)

## Next steps
- Push `feat/ml1-verification-ver02-ver04-ver05-ver06` to `origin` when authorized so GitHub Actions CI and PR #64 re-review run against the updated branch head.

> Historical work record — not durable authority. Prefer docs/specs/ADRs for current decisions.
