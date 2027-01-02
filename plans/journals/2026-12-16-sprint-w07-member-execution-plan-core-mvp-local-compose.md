---
title: Sprint W07 Member Execution Plan (Core MVP Local Compose)
date: 2026-12-16
summary: "Authored, red-teamed (15/15 findings applied), and validated 8-phase per-member Sprint W07 plan (2026-12-17..23) targeting 100% Phase 2 Core MVP on local Docker Compose while keeping OPS-02 live HTTPS pending."
---

# Sprint W07 Member Execution Plan (Core MVP Local Compose)

## What happened

Reviewed project state at `main` @ `cc52744` (2026-12-16) and authored an executable `--hard` plan at `plans/261216-1406-sprint-w07-member-execution-core-mvp/` with dedicated phases for all 7 team members (`CS2`, `SE1`, `SE4`, `SE3`, `SE2`, `ML1`, `CS1`) plus Phase 8 (`QA-02` local Docker Compose E2E and Phase 2 Core MVP closure).

Two parallel codebase/branch scouts verified `file:line` contracts across `main`, 4 unmerged remote branches (`feat/cs2-data05-adversarial-suite`, `feat/fe-pr38-jobs-exports-delete`, `feat/se3-ocr-core-pipeline`, `feat/red-01-07-redaction-engine` PR #48), and 4 open GitHub issues (`#40`, `#41`, `#45`, `#49`). Four independent Red Team reviewers surfaced 15 evidence-backed findings (6 Critical, 7 High, 2 Medium), all accepted and integrated before the Validation Gate.

## Key decisions

- **OPS-02 live HTTPS Demo Server deferred to `PENDING`** until all project tasks complete; freed Sprint W07 bandwidth (`17/12-23/12`) is dedicated to completing 100% of Phase 2 Core MVP (`BE-06/07`, `OCR-06/08/09`, `RED-01..07`, `VER-01..06`, `docs/security/`, `QA-02`) on local Docker Compose with live PostgreSQL 16.
- **Alembic migration `0003`** adds `document_pages.warnings JSONB` (preserving canonical `PageQuality = OK | NEEDS_ATTENTION | FAILED`) and makes `verification_reports.export_id` nullable with `document_id`/`revision_id` FKs so `FAIL`/`INCONCLUSIVE` verification reports persist fail-closed with zero `ExportArtifactORM` rows.
- **`OPS-03` trust boundary split for verification:** untrusted PDF/Poppler/Tesseract checks (`VER-01..04` + `VER-06` text extraction) run in `run_isolated_subprocess` (`app/verification/cli.py`), while `VER-06`'s `MlServiceClient.detect_blocks()` call runs in parent `export_stage.py` using `ML_SERVICE_TOKEN`.
- **`VER-06` outside-region PII policy:** fails closed (`FAIL`, blocks export, records PII-free findings) while keeping the snapshot `LOCKED` so the reviewer explicitly reopens and marks regions in Studio rather than worker-side revision mutation.
- **Issue `#40` architecture settled:** auto-region geometry remains immutable (use manual boxes to extend) and deployment stays strictly same-origin behind Caddy (no `CORSMiddleware`).

## Verification

- `ak plan validate plans/261216-1406-sprint-w07-member-execution-core-mvp --json`: `valid: true`, 8 phases, 52 tasks.
- `python3 scripts/check_secrets.py --path plans/261216-1406-sprint-w07-member-execution-core-mvp`: 0 errors across 9 files.
- Whole-plan consistency sweeps confirmed 0 unresolved contradictions.

## Next steps

- Hand off per-member phases to the 7 team members for Wave 1 (48h gate `2026-12-18 22:00`) or execute individual tracks via `/ak-cook`.
- AgentWiki publish skipped (local journal file is source of truth).

> Historical work record — not durable authority. Prefer docs/specs/ADRs for current decisions.
