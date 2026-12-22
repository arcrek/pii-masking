# Journal: PR #60 Review Fixes Execution

- **Date:** 2026-12-17
- **Branch:** `feat/fe-pr38-jobs-exports-delete`
- **Plan:** [plan.md](../261217-1907-pr60-review-fixes/plan.md)

## Root Causes & Fixes Applied

1. **Critical — FE-04 Jobs Polling Self-Cancellation & Impure Updater** ([App.jsx](../../frontend/App.jsx))
   - Tách `trackedPollKey` ổn định qua `useMemo`, bỏ `jobsByDoc` và `documents` khỏi dependency array của polling `useEffect`.
   - Tính `nextMap`, `anyFinished`, `finishedActiveAnalyze`, `finishedActiveExport`, và `deletedDocIds` đồng bộ từ `jobsByDocRef.current` và `updates` trước khi gọi `setJobsByDoc(nextMap)`.
   - Bổ sung `'CANCELLED'` vào `terminalStatuses`, xử lý `DOCUMENT_NOT_FOUND` bằng `revokeDeletedDocState(docId)`, và guard post-`await` bằng `pollEpoch === sessionEpochRef.current && !authExpiredRef.current && !loggingOutRef.current`.
2. **Important — Cross-Doc DLP State Leak & `dlpLoading`** ([App.jsx](../../frontend/App.jsx), [Dlp.jsx](../../frontend/Dlp.jsx))
   - `selectDoc` tăng `dlpSeqRef.current += 1` và reset `dlpExports`, `dlpVerification`, `dlpError`, `dlpLoading`.
   - `revokeDeletedDocState` reset `dlpLoading(false)`.
   - `Dlp.jsx` bắt buộc khớp `documentId === activeDocId` cho cả `matchingExport` và `matchingVerification` (kèm `verification.exportId === matchingExport.exportId` khi cả hai tồn tại).
3. **Important — Export-Level 404 Non-Eviction** ([App.jsx](../../frontend/App.jsx))
   - `handleAdapterError` và `handleDownloadExport` chỉ gọi `revokeDeletedDocState(docId)` khi `errorCode === 'DOCUMENT_NOT_FOUND'` (hoặc không có `errorCode`); lỗi `EXPORT_NOT_FOUND` / `EXPORT_ARTIFACT_MISSING` hiển thị `dlpError` và refresh DLP mà không xóa document sống.
4. **Important — `.preview-link` Inline SVG** ([styles.css](../../frontend/login/styles.css))
   - Đổi `.preview-link` từ `display: inline-block` sang `display: inline-flex; align-items: center; gap: 4px;`.
5. **Suggestion — Exact MIME Check** ([apiClient.js](../../frontend/apiClient.js))
   - Đổi `.startsWith(...)` sang `normalizedType !== expectedContentType.toLowerCase()`.
6. **Tests Added** ([apiClient.test.js](../../frontend/unit/apiClient.test.js), [api-errors.spec.js](../../frontend/tests/api-errors.spec.js))
   - Unit test `apiDownloadBlob` cho `application/pdf; charset=utf-8` (pass) và `application/pdf-fake` (reject `ValidationError`).
   - Playwright API E2E cho real polling transition (`RUNNING` → `SUCCEEDED`), `DOCUMENT_NOT_FOUND` cleanup, cross-doc DLP isolation, và export-level 404 non-eviction.

## Verification Results

- `npm --prefix frontend run test:unit`: **19/19 passed** (7 suites)
- `npm --prefix frontend run build`: **exit 0** (Vite production build in 2.03s)
- `npm --prefix frontend run test:e2e -- --workers=1`: **38/38 passed** (desktop + mobile)
- `npm --prefix frontend run test:e2e:api -- --workers=1`: **40/40 passed** (desktop + mobile)
- `python scripts/check_secrets.py --path .`: **0 issues** (347 files scanned)

## Next Steps

- Chờ người dùng xác nhận commit & push lên `origin/feat/fe-pr38-jobs-exports-delete` (và có rebase lên `origin/main` hay không).
- Cập nhật PR #60 title trên GitHub UI.
