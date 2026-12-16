---
title: ML1 Sprint W06 Parallel Delivery and Cross-Provider Codex Review
date: 2026-12-12
summary: "Delivered all 4 ML1 Sprint W06 tracks across 3 conflict-free PRs (#43, #44, #46) with CI green and cross-provider Codex gpt-6.3-astra approval"
---

# ML1 Sprint W06 Parallel Delivery and Cross-Provider Codex Review

## What happened

Executed the full `ak-atoz` workflow for `ML1` (Nguyễn Đăng Đạt) Sprint W06 deliverables from `plans/reports/261206-0607-pm-progress-and-sprint-assignment-w06.md` on `/root/workspace/pii-masking` (base `origin/main` at `fb88166`), tracked under issue #42 (`in progress` → `in review` → `done`).

Instead of shipping a monolithic PR, the work was split into 3 independent, zero-conflict PRs developed in parallel worktrees, verified in a Python 3.11 Docker runtime (`qpdf`, `poppler-utils`, `pikepdf`, `pdfplumber`, `presidio-analyzer`, `en_core_web_lg`), and audited iteratively by an independent cross-provider delegate reviewer (Codex `gpt-6.3-astra`, `reasoningEffort: high`):

- **PR #44 (`feat/ml1-worker-ops03-docker`, head `355ba8a`)**: Added `libgl1`/`libglib2.0-0`/`libgomp1` and `python -m app.worker.runner` to `docker/Dockerfile` (`worker` stage) and `docker-compose.yml`; implemented `app/worker/{sandbox,intake_validator,runner}.py` (`OPS-03*` allowlisted scrubbed-env subprocess runner, per-attempt staging aligned with retention, `psutil` RSS + timeout `killpg` before leader reaping, bounded streaming `zlib` + zero-`Pixmap` PDF-bomb validator, PostgreSQL `SKIP LOCKED` + SQLite `BEGIN IMMEDIATE`/CAS worker runner with 30s lease heartbeat and 5s tombstone cancellation). Passed 80/80 Python 3.11 tests, `mypy`, and Codex R5 `APPROVE`.
- **PR #43 (`feat/ml1-en-neural-ner`, head `f9e6bb2`)**: Pinned `presidio-analyzer` + `en_core_web_lg==3.8.0` in `requirements-ml.txt` baked exclusively into the `ml-service` Docker target, registered `presidio_en_core_web_lg:3.8.0` in `configs/models.json`, and integrated `EnglishNeuralNerDetector` (`app/ml_service/en_ner.py`) into `app/ml_service/inference.py` preserving `POST /v1/detect` and `ALLOW_RULE_ONLY_FALLBACK=true`. Passed 31/31 focused ML tests (211/211 full suite) and Codex R8 `APPROVE`.
- **PR #46 (`feat/ml1-verification-ver01-ver03`, head `ec069dd`)**: Added `pikepdf>=9.4.0,<10.0.0`, built zero-PyMuPDF `app/verification/{models,_logging,text_check,structure_check,runner}.py` (`VER-01` `pdfplumber` CropBox/rotation/`/UserUnit` text leak verifier; `VER-03` stream-aware `%%EOF` + `qpdf --check` + role/context-aware `pikepdf` hidden-data and marked-content `/ActualText` verifier; PII-free findings + parser log suppression), enforced zero `fitz`/`pymupdf` via AST + runtime `sys.meta_path` blocker, added 76 tests with synthetic adversarial PDF factory (`tests/helpers/adversarial_pdf_factory.py`), and added `qpdf` installation to `.github/workflows/ci.yml`. Passed 76/76 verification tests and Codex R5/R6 `APPROVE`.

## Hard bugs caught during verification & cross-provider review

1. **Worker attempt fencing & SQLite lease resurrection (PR #44)**: SQLite's no-op `with_for_update()` allowed stale attempts to overwrite attempt 2 or resurrect expired leases after a write-lock wait; resolved with `BEGIN IMMEDIATE` before sampling `clock()`, conditional CAS `UPDATE jobs ... WHERE attempt = :expected AND status = 'RUNNING' AND lease_expires_at > :now`, per-document `flock`, `fchmod(0640)` pre-rename, and authorized-only tombstone cleanup.
2. **PyMuPDF `Pixmap` decoding before pixel limits (PR #44)**: PyMuPDF 1.28.2's `page.get_image_info(xrefs=True)` instantiated `Pixmap` objects before cumulative pixel checks; switched to xref metadata inspection + `get_image_info(hashes=False, xrefs=False)` with a real `pymupdf.Pixmap` interception test.
3. **Sliding-window rule boundary cuts & contextual regex ReDoS (PR #43)**: Running regex rules inside sliding windows caused context-dependent passport truncation/false matches and exposed cubic/quadratic whitespace backtracking in `vn_rules.py` (`CCCD`, `tax`) and `en_rules.py` (`acct`, `Passport`) up to 8s/1k spaces. Moved deterministic rules to run once on full text with linear-time regexes (<0.5s on 4k–64k spaces), kept sliding window strictly for neural NER with adjacent-window agreement for exact-overlap entities (`Elizabeth Montgomery`), removed `DATE_TIME` from `SpacyRecognizer` (preserving calendar-validated `en_rules.py`), and mapped `FAC -> LOCATION`.
4. **Inline `/ActualText`, parser log leaks, shared resource contexts & CI `qpdf` (PR #46)**: Caught inline `/ActualText` in Page/Form/Type3 `/CharProcs` streams (including QPDF partial-parse warnings), suppressed `pdfminer`/`pdfplumber`/`pikepdf` `WARNING`/`DEBUG` plaintext leaks, resolved `/UserUnit` scaling across 0/90/180/270°, eliminated traversal-order dependence on shared `/XObject` maps and direct `/Properties`, hashed all non-UUID `region_id`s once (preventing SSN/phone or `sha256:` collision leaks), and installed `qpdf` in CI after `ubuntu-latest` failed closed with `QPDF_UNAVAILABLE`.
5. **Unrelated CI flake**: Filed separate `ai-handle` issue #45 for intermittent `[mobile]` image-load race at `frontend/tests/studio.spec.js:374`.

## Decisions

- Keep `requirements-ml.txt` isolated to the `ml-service` Docker target so `api`, `worker`, and slim CI stay fast (~500 MB saved) with zero runtime egress.
- Keep `WorkerRunner` stage handlers pluggable via a simple `dict[str, JobHandler]` failing closed with `PIPELINE_STAGE_NOT_IMPLEMENTED` until `SE3` (`OCR`) and `SE4` (`RED`) merge, rather than faking `ANALYZED`/`REDACTED` states.
- Enforce zero self-merge across all 3 PRs so human reviewers (`SE2`, `SE3`, `SE4`, plus `CS1`/`CS2` once repo invitations are accepted) complete cross-review before standard merge commits (`--merge`).

## Next steps

- Complete human cross-review on PR #44 (`@RalfRicardo`, `@haohan233-tvinh`), PR #43 (`@RalfRicardo`, `@duongduc017`), and PR #46 (`@RalfRicardo`, `@duongduc017`, `@haohan233-tvinh`); add `@nguyen-quang-anh205` (`CS1`) and `@lyly-1811` (`CS2`) once they accept their pending repository invitations.
- Merge PR #44, #43, #46 with standard merge commits (`--merge`) once approved and transition issue #42 from `done` to `shipped`.
- Run a PostgreSQL multi-worker `SKIP LOCKED` smoke test and run `app/verification/` against `CS2`'s 13/13 `DATA-05` fixtures during Vertical Slice integration week (14/12–20/12).

> Historical work record — not durable authority. Prefer docs/specs/ADRs for current decisions.
