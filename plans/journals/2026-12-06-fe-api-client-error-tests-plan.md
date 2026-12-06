# Plan Journal: `apiClient.js`, `VITE_API_MODE` & Playwright HTTP Error E2E

- **Date:** 2026-12-06
- **Baseline:** `main` @ `1a4f607` (PR #33 merged)
- **Plan directory:** `plans/261206-1622-fe-api-client-error-tests/`

## Context & Decisions

- Followed Sprint W06 assignment (`plans/reports/261206-0607-pm-progress-and-sprint-assignment-w06.md`) while keeping PR #1 100% resilient to `SE2` finalizing final `CORE-03` routes early next week.
- Split delivery into two PRs:
  - **PR #1 (planned now):** `frontend/apiClient.js`, `VITE_API_MODE=api|mock` (backward-compatible with `VITE_REVIEW_ADAPTER_MODE`), `reviewAdapter.js` delegation + `uploadReviewDocument`, `Queue.jsx` API upload `413`/`422` handling, and `frontend/playwright.api.config.js` (port `4176`) + `tests/api-errors.spec.js`.
  - **PR #2 (after `SE2` locks `CORE-03`):** Wire `FE-01` Login/Logout, `FE-04` per-page job polling, and `FE-12` document deletion.
- Kept scope strictly inside `frontend/` (no changes to `.github/workflows/ci.yml`, no URL query mode switch, no new npm packages, and no new mock features).
