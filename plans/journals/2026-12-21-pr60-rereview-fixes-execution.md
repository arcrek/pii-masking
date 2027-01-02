# Journal: PR #60 Re-Review Fixes & Rebase Execution

- **Date:** 2026-12-21
- **Branch:** `feat/fe-pr38-jobs-exports-delete` (rebased onto `origin/main` @ `6ecdd22`, pre-rebase backup `backup/pr60-pre-rebase-fdfc0b9` preserved locally)
- **Plan:** [plan.md](../261221-2129-pr60-rereview-fixes-and-rebase/plan.md)
- **Code/Test Commit:** `de20bb0` (`fix(frontend): resolve PR #60 re-review polling recovery, retry UI/error handling, async races & docsLoaded`)

## Summary of Fixes Applied

1. **Rebase lên `origin/main` (`6ecdd22`):**
   - Lưu nhánh backup `backup/pr60-pre-rebase-fdfc0b9` tại `fdfc0b9` và rebase sạch 8 commit của PR #60 lên `origin/main` với 0 conflict.
2. **Critical #1 — Polling Recovery, `detectFinishedJobTypes` & `handleTriggerExport`:** ([App.jsx](../../frontend/App.jsx))
   - Tách helper thuần khiết `detectFinishedJobTypes(oldJobs, nextJobs)` dùng chung cho cả `pollOnce()` và `retryPage()`.
   - Cài đặt `pendingRetryPollDocIds` + quy tắc kết thúc chuẩn hóa (`503`/lỗi mạng giữ lại; `200` còn `QUEUED`/`RUNNING` bàn giao cho `hasActiveJob`; `200` toàn terminal chạy `detectFinishedJobTypes` rồi xóa khỏi pending; `401`/`404 DOCUMENT_NOT_FOUND` đi qua `handleAdapterError`/`revokeDeletedDocState`; `4xx` không tạm thời xóa khỏi pending).
   - `refreshDlpState` trả kết quả phân loại `'ok' | 'transient' | 'stale' | 'fatal'`; `handleTriggerExport` bổ sung `docId` vào `pendingRetryPollDocIds` khi chuyển doc giữa chừng hoặc gặp `'transient'`/`'stale'` (không bao giờ thêm khi `'fatal'`).
3. **Critical #2 — Mở khóa `#retryFailedPageBtn` (API mode) & Hardening `retryPage`:** ([Studio.jsx](../../frontend/Studio.jsx), [App.jsx](../../frontend/App.jsx))
   - Bỏ gate `isMockMode` quanh `#retryFailedPageBtn` (hiển thị khi `Boolean(onRetryFailedPage)`), giữ nguyên nhãn `'Thử lại phân tích trang'`, khóa nút khi `isSwitchingDoc || retryingPage || doc.revisionStatus === 'LOCKED'`.
   - `retryPage` khóa double-click qua `retryingPageRef`/`retryingPage`, truyền `{ docId: queuedDocId }` vào `handleAdapterError` ở outer `catch`, thêm guard `authExpiredRef || loggingOutRef` và `deletedDocIdsRef`, và xử lý ngay job retry hoàn tất tức thì ở lần `GET /jobs` đầu tiên qua `detectFinishedJobTypes` + `syncDocumentListAndFlushRefreshes`.
4. **Important #3 — Chống Poll Chồng, Cancellation & Reconciliation:** ([App.jsx](../../frontend/App.jsx), [reviewAdapter.js](../../frontend/reviewAdapter.js))
   - Kết hợp chuỗi `setTimeout` (`schedule()`/`run()`) với `pollInFlightRef` (`{ token, controller }`), truyền `{ signal }` vào `listDocumentJobs` và `listReviewDocuments`.
   - Dùng `deletedDocIdsRef` chặn hồi sinh từ `/jobs` và `/documents`, `docListMutationSeqRef` loại snapshot `/documents` cũ, giữ `pendingListRefresh` chỉ khi lỗi/stale, và giữ `pendingAnalyzeRefreshDocIdsRef`/`pendingExportRefreshDocIdsRef` xuyên qua `503` cho tới khi `/documents` phục hồi.
5. **Important #4 — `initEpoch` & `docsLoaded`:** ([App.jsx](../../frontend/App.jsx))
   - Bổ sung guard `initEpoch !== sessionEpochRef.current` tại mọi điểm `await` và `catch` trong `init()`, cập nhật `docsLoaded` ở `fetchAndActivateDoc` (và nhánh thoát/xóa hết doc của `init()`), và chỉ hiện thông báo rỗng trên `#view-studio` khi `docsLoaded && !activeDocId && docList.length === 0`.
6. **Important #5 — Sửa Assertion 5xx & 8 Ca Playwright API E2E Mới:** ([api-errors.spec.js](../../frontend/tests/api-errors.spec.js))
   - Sửa `#dlpErrorBanner` assertion ở `Cross-document DLP isolation` khớp bất biến ẩn body 5xx (`'Yêu cầu API thất bại (500).'`, không chứa `'Transient error'`).
   - Bổ sung 8 test độc lập (`Test A` `CANCELLED`, `Test B1` `/documents` 503 recovery, `Test B2` doc-switch/delete race, `Test B3` chống poll chồng >3.5s & không deadlock, `Test C1` `#retryFailedPageBtn` 401, `Test C2` `#retryFailedPageBtn` 503 + lịch sử `/jobs` + dừng poll, `Test C3` fast-finishing retry job, `Test D` đổi doc sớm giữa `init()`).
7. **Suggestions #1–#2:** ([App.jsx](../../frontend/App.jsx), [reviewAdapter.js](../../frontend/reviewAdapter.js))
   - Chuyển toàn bộ cập nhật `jobsByDoc` sang helper thuần khiết `updateJobsByDoc` và xóa dead export `getDocumentJob`.

## Quality Gates & Verification Results

- **Code Simplifier (`akk-code-simplifier`):** Scoped refinements in `App.jsx` (`isDocumentNotFoundError`, `abortActivePoll`, `queueFinishedJobRefreshes`) and `api-errors.spec.js` (`Test A` cleanup); `Studio.jsx` and `reviewAdapter.js` left unchanged.
- **Independent Code Review (`akk-code-reviewer`):** **APPROVE** — 0 Critical, 0 High, 0 Medium issues.
- **5 CI Verification Gates (all run sequentially after final edit):**
  - `npm --prefix frontend run test:unit`: **19/19 passed** (`7 suites`, exit `0`)
  - `npm --prefix frontend run build`: **passed** (Vite production build, 46 modules, exit `0`)
  - `npm --prefix frontend run test:e2e -- --workers=1`: **38/38 passed** (desktop + mobile, exit `0`)
  - `npm --prefix frontend run test:e2e:api -- --workers=1`: **56/56 passed** (desktop + mobile, exit `0`)
  - `python scripts/check_secrets.py --path .`: **0 issues** (`381 files`, exit `0`)

## Next Steps

- Cập nhật Title, Body và comment trả lời `@arcrek` (kèm Commit SHA `de20bb0`) trên GitHub Web UI rồi bấm **Re-request review**.
- Sau khi `@arcrek` approve, merge PR #60 bằng **`Create a merge commit` (`--merge`)** (không `--squash`) để đóng `#45` và `#49`, sau đó xóa nhánh backup local `git branch -D backup/pr60-pre-rebase-fdfc0b9`.
