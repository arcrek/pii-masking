# Journal: Issue #52 — SE1 Frontend Compatibility & QA-02 Live E2E Harness

- **Date:** 2026-12-22 (rebased 2026-12-25)
- **Branch:** `feat/fe-issue52-compat-and-qa02` (branched from `b69ea7a`, rebased onto `origin/main` @ `384ac19`)
- **Plan:** `plans/261222-0733-issue-52-fe-compat-and-qa02/plan.md`

## Summary

Completed **Phase 1** (FE contract compatibility + fail-closed `Dlp.jsx` fixes), **Phase 2** (expanded Node unit tests + 5 new Playwright API E2E suites), and **Phase 3** (live `QA-02` E2E harness, ignore rules, and CI isolation verification). Rebased cleanly onto `origin/main` (`384ac19`) after PR `#60` (including commit `02202d2`) and PR `#61` (`2289167`) merged, preserving all `02202d2` cross-doc `401`/`404` and first-poll job-finish guards alongside Issue `#52` changes. PR `#64` (`dab9dee`) has now also merged to `main`; live Docker Compose execution remains intentionally pending until upstream PRs `#63` (`61a03ae`), `#48` (`ee15e38`), and `SE3 OCR` (`0c70b4d`), plus Issue `#69`, land on `main` (and BE-06 wires `VER-04` parameters in `app/worker/stages/verify_subprocess.py`).

## Implemented Changes

1. **`frontend/dlpHelpers.js` (new):** Pure helpers `normalizeVerificationStatus`, `extractVerificationChecks` (priority ordering `VER-01`, `VER-02`, `VER-03`, `VER-04`, `VER-06`, then `VER-07`/`VER-SUBPROCESS`; non-PII finding extraction), `resolveEffectiveDlpStatus` (fail-closed `FAIL > INCONCLUSIVE > PASS`, enforcing matching non-empty `exportId` on `matchingVerification` and `matchingExport`), `deriveDlpSummaryRowStatuses` (never green on non-`PASS` or missing report/export), and `formatPageWarning` (21 OCR/worker codes, `UNMAPPED_ENTITY_SPAN:*` redaction, ANSI/control-char stripping).
2. **`frontend/reviewAdapter.js`:** Retained `entityId` in memory via `normalizeRegion` (while `PATCH /review` excludes `entity_id`), mapped `SCANNED_FLATTENED` -> `SCANNED`, added strict positive integer `parseStrictPositiveInt` (returning `null` instead of `1` on invalid/missing `revision_no`), and accepted `export_id: null` in `normalizeVerificationReport`.
3. **`frontend/Dlp.jsx` & `frontend/studio.css`:** Removed `exportId` drop filter on `matchingVerification`, enforced exact `exportId` matching without artifact fallback, tightened `canDownload`, rendered `#dlpVerificationChecks` table for `VER-*` (preserving primitive-only fallback `<ul>`), sanitized failed export job errors via `formatPageWarning`, and styled check/attention badges.
4. **`frontend/Studio.jsx`, `frontend/Queue.jsx`, `frontend/App.jsx`:** Updated `Studio.jsx` (`#pageErrorBanner` formatting, `UNTRUSTED_INVISIBLE_OCR_LAYER` deduplication, `hasPageWarnings`, `NEEDS_ATTENTION` fallback, `#docAttentionPagesSummary` using `page.quality === 'FAILED'`), updated `Queue.jsx` (`JOB_TYPE_LABELS`, `data-job-type`, `doc.errorPage` + `formatPageWarning` on desktop & mobile within `DocumentListItemResponse` DTO limits), cleared stale DLP state on `refreshDlpState` errors, wired `addPendingRetryPollDocId` on `409 ANALYSIS_ALREADY_IN_PROGRESS` (including `handleTriggerExport`), and preserved sanitized `FAILED` job `errorMessage` into `#studioErrorBanner` via shared `queueFinishedJobRefreshes`.
5. **`frontend/unit/apiClient.test.js` & `frontend/tests/api-errors.spec.js`:** Added Issue #52 unit specs (23/23 total) and 5 API E2E blocks (`Test E1`, `Test E2`, `Test E3`, `Test E4a`, `Test E4b`, bringing total API E2E suite to 70 tests across desktop & mobile after reconciling PR #60 commit `02202d2`).
6. **Live QA-02 Harness (`frontend/playwright.live.config.js`, `frontend/tests-live/qa02-live-e2e.spec.js`, `frontend/package.json`, `frontend/.gitignore`, `.dockerignore`):** Configured isolated `tests-live/` suite (`300s` test timeout, `150s`/`120s` polling timeouts, `trace: 'off'` by default, external `os.tmpdir()` `outputDir`), 2-level verification (`QA02_ALLOW_PARTIAL_VERIFICATION=1` Compatibility smoke vs official `VER-04` + overall `VER-05` gate), Ca 1 Reject + uppercase `REJECTED`/`ACCEPTED`/`MANUAL` raw API check, Ca 2 `GOLD-SCAN-VN-01`, Ca 3 `GOLD-MIXED-VN-01`, and Ca 4 2-page PDF Lock Gate + strict `403` RBAC + inline Delete.

## Verification & Code Review

- **`akk-code-reviewer` review (2026-12-22):** Identified 3 High (`qa02-live-e2e.spec.js` `.pdf-page-image` selector, `/trang 2/i` case sensitivity, visible Queue delete buttons), 2 Medium (`markPageViewed` settle before draw, `#acceptAllBtn` `PATCH` wait in `reviewAllPages`), and 2 Low (`Dlp.jsx` `latestExportJob.errorMessage` formatting, `POST /exports` `409` coverage in `Test E4a`). All findings were fixed cleanly and verified afterward.
- **PR #72 Review Fixes (2026-12-26):** Fixed `refreshDlpState` (`frontend/App.jsx`) to clear stale `dlpExports`/`dlpVerification` and set `dlpError` on non-`DOCUMENT_NOT_FOUND` `404` errors (covered in `Test E2`), updated `reviewAllPages` (`frontend/tests-live/qa02-live-e2e.spec.js`) to count unaccepted overlays on the current page instead of document-wide `#cntPending`, localized 6 PR #63 worker terminal job error codes in `frontend/dlpHelpers.js` (`unit/apiClient.test.js`), and synced PR #64 (`dab9dee`) merged status.
- **Post-fix verification (2026-12-26):**
  - **`npm --prefix frontend run test:unit`:** `23` passed, `0` failed (`8` suites).
  - **`npm --prefix frontend run build`:** Succeeded (`47` modules).
  - **`npm --prefix frontend run test:e2e -- --workers=1`:** `38` passed (`desktop` + `mobile`).
  - **`npm --prefix frontend run test:e2e:api -- --workers=1`:** `70` passed (`desktop` + `mobile`, including PR `#60` `02202d2` `Test B5`/`Test B6` and Issue `#52` `Test E1..E4b` with non-`DOCUMENT_NOT_FOUND` `404` DLP clearing).
  - **`--list` isolation checks:** `test:e2e -- --list` (`0` live specs), `test:e2e:api -- --list` (`0` live specs), `test:e2e:live -- --list` (`4` on `desktop`, isolated from CI configs).
  - **`python scripts/check_secrets.py --path .`:** Scanned `422` files, exit `0`, `0` issues.
  - **`docker compose config --quiet`:** Exit `0`.

## Remaining Work

- Wait for upstream PRs `#63` (`61a03ae`), `#48` (`ee15e38`), `SE3 OCR` (`0c70b4d`), and Issue `#69` to land on `main`.
- Execute isolated Docker Compose `-p pii-qa02` run (`test:e2e:live`): `QA-02` official sign-off requires `VER-04` parameters in `app/worker/stages/verify_subprocess.py` (otherwise only Compatibility smoke mode can be recorded while keeping official `QA-02` as `BLOCKED`/`PENDING`), then close Issue `#52`.
