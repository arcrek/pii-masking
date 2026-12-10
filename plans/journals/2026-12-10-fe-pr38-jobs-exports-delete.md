# Journal — 2026-12-10 — FE-04, FE-11, FE-12 (PR #38 Integration)

- **Branch:** `feat/fe-pr38-jobs-exports-delete` (from `origin/main` `fb88166`)
- **Summary:**
  - `frontend/apiClient.js`: Added `NotFoundError`, `errorCode` propagation on HTTP error classes, `executeApiFetch` (single `fetch(` site), and `apiDownloadBlob` with `application/pdf` validation and `Content-Disposition` filename sanitization.
  - `frontend/reviewAdapter.js`: Added `listDocumentJobs`, `getDocumentJob`, `triggerDocumentExport` (deterministic `idempotency_key`), `listDocumentExports`, `getDocumentVerification` (`404 VERIFICATION_REPORT_NOT_FOUND` -> `null`), `downloadDocumentExport`, and `deleteReviewDocument`.
  - `frontend/Queue.jsx`, `frontend/Dlp.jsx`, `frontend/App.jsx`, `frontend/studio.css`:
    - **FE-04:** Added 3.5s `/jobs` polling for active `processing` / `EXPORT` documents (pausing when `document.hidden`), job status/attempt/scrubbed error display in Queue, and queued retry notification in Studio.
    - **FE-11:** Wired `POST /exports`, `GET /exports`, `GET /verification`, and fail-closed PDF blob download (`409 VERIFICATION_NOT_PASSED` preserved across refresh), keeping mock mode `.json` manifest & TH1/TH2 intact.
    - **FE-12:** Added inline delete confirmation on desktop/mobile Queue, active-doc state revocation on delete/404, and toast feedback for `cancelled_jobs`/`purged_files`.
- **Verification:**
  - `npm --prefix frontend run test:unit`: 19/19 passed.
  - `npm --prefix frontend run build`: exited 0.
  - `npm --prefix frontend run test:e2e -- --workers=1`: 38/38 passed.
  - `npm --prefix frontend run test:e2e:api -- --workers=1`: 36/36 passed.
  - Live FastAPI + SQLite smoke test (`$env:TEMP`, `uvicorn` + `urllib.request`): `LIVE_SMOKE_OK`.
  - `python scripts/check_secrets.py --path .`: 0 issues.
