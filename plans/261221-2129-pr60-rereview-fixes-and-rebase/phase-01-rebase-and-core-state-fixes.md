---
phase: 1
title: "Rebase lên origin/main & Vá Core State (App.jsx, Studio.jsx, reviewAdapter.js)"
status: completed
priority: P1
effort: "1.5h"
dependencies: []
---

# Phase 1: Rebase lên origin/main & Vá Core State (`App.jsx`, `Studio.jsx`, `reviewAdapter.js`)

## Goal

Rebase nhánh `feat/fe-pr38-jobs-exports-delete` sạch conflict lên `origin/main`, xử lý triệt để Critical #1, Critical #2, Important #3, Important #4 và Suggestion #1 trong `frontend/App.jsx`, mở khóa `#retryFailedPageBtn` cho API mode ở `frontend/Studio.jsx` để Critical #2 hoạt động thật và test được, bổ sung `{ signal }` cho `listReviewDocuments` và gỡ bỏ dead export `getDocumentJob` khỏi `frontend/reviewAdapter.js`.

## Files to Modify

- Modify: `frontend/App.jsx` (`:208-235`, `:251-281`, `:311-341`, `:373-406`, `:408-458`, `:586-617`, `:656-662`, `:694-732`, `:808-931`, `:1223-1281`, `:1409-1435`)
- Modify: `frontend/Studio.jsx` (`:17-41`, `:738-754`) — bỏ gate `isMockMode` quanh `#retryFailedPageBtn`, giữ nguyên nhãn và disable khi `isSwitchingDoc || retryingPage || doc.revisionStatus === 'LOCKED'` <!-- Updated: Validation Session 2 - Studio.jsx:17-41 props range and LOCKED guard -->
- Modify: `frontend/reviewAdapter.js` (`:282-296`, `:506-515`) — hỗ trợ `{ signal } = {}` trong `listReviewDocuments` và xóa dead export `getDocumentJob` <!-- Red Team 2026-12-21: F3 -->

## Tasks & Steps

1. **Fetch remote, tạo nhánh backup & rebase lên `origin/main`:** <!-- Red Team 2026-12-21: F10 -->
   - Chạy `git fetch origin` tại `C:\Users\PC\Documents\Final Project\pii-masking` trước khi kiểm tra ref.
   - Tạo nhánh backup an toàn tại điểm trước rebase: `git branch backup/pr60-pre-rebase-fdfc0b9 HEAD`.
   - Kiểm tra **0 file tracked bị sửa** (`git diff --quiet` và `git diff --cached --quiet`) trên `feat/fe-pr38-jobs-exports-delete`, cho phép 2 đường dẫn untracked `plans/261221-2129-pr60-rereview-fixes-and-rebase/` và `plans/journals/2026-12-21-pr60-rereview-fixes-plan.md` đi qua `git rebase origin/main` để commit sau ở Commit 2 của Phase 3.
   - Xác nhận `origin/feat/fe-pr38-jobs-exports-delete` vẫn ở `fdfc0b9` (dừng hỏi nếu remote đã trôi trước).
   - Chạy `git rebase origin/main` và xác nhận `git rev-list --left-right --count origin/main...HEAD` trả về `0 8` (`0` commit tụt sau `origin/main`, `0` conflict).

2. **Tạo helper thuần khiết `updateJobsByDoc` (Suggestion #1 — `frontend/App.jsx`):**
   - Khai báo `updateJobsByDoc = useCallback((updater) => { const prev = jobsByDocRef.current; const next = typeof updater === 'function' ? updater(prev) : updater; if (next === prev) return prev; jobsByDocRef.current = next; setJobsByDoc(next); return next }, [])`.
   - Thay toàn bộ các điểm mutate `jobsByDocRef.current` bên trong functional updater của `setJobsByDoc(prev => ...)` tại `revokeDeletedDocState` (`:314-320`), `refreshDlpState` (`:433-437`), `pollOnce` (`:896-897`), và `retryPage` (`:1261-1265`).

3. **Bổ sung ref, state điều phối & chống race (`frontend/App.jsx:208-281, 656-662`):** <!-- Red Team 2026-12-21: F1, F3, F5, F6, F13 -->
   - Thêm `pollInFlightRef = useRef(null)` lưu `{ token, controller }` (`AbortController`) ở cấp component `App`; giải phóng `pollInFlightRef.current = null` trong `finally` **chỉ khi** `pollInFlightRef.current?.token === token` (`F3`).
   - Thêm `deletedDocIdsRef = useRef(new Set())` để chặn mọi phản hồi `/jobs` (hoặc retry poll) đến muộn sau khi xóa tài liệu làm hồi sinh dữ liệu trong RAM (`F5`).
   - Thêm `pendingAnalyzeRefreshDocIdsRef = useRef(new Set())` và `pendingExportRefreshDocIdsRef = useRef(new Set())` để giữ yêu cầu refresh Studio/DLP xuyên qua các vòng retry `/documents` `503` (`F6`).
   - Thêm `pendingListRefresh` (`useState(false)`) + `pendingListRefreshRef = useRef(false)` cùng helper `setPendingListRefreshFlag(flag)`.
   - Thêm `pendingRetryPollDocIds` (`useState([])`) + `pendingRetryPollDocIdsRef = useRef(new Set())` cùng các helper `addPendingRetryPollDocId(docId)`, `removePendingRetryPollDocIds(docIds)`, `clearPendingRetryPollDocIds()`.
   - Thêm `docListMutationSeqRef = useRef(0)` và state `retryingPage` (`useState(false)`) truyền xuống `<Studio retryingPage={retryingPage} ... />` (`F1`).
   - Đồng bộ cleanup tại các điểm vòng đời:
     - `clearSessionPiiState` (`:251-281`): abort `pollInFlightRef.current?.controller?.abort()`, tăng `docListMutationSeqRef.current += 1`, xóa `deletedDocIdsRef`, `pendingAnalyzeRefreshDocIdsRef`, `pendingExportRefreshDocIdsRef`, `pendingRetryPollDocIds`, và reset `pendingListRefresh` về `false` (`retryingPage` về `false`).
     - `revokeDeletedDocState` (`:311-341`): tăng `docListMutationSeqRef.current += 1`, thêm `docId` vào `deletedDocIdsRef.current`, gỡ `docId` khỏi `pendingRetryPollDocIds`, `pendingAnalyzeRefreshDocIdsRef`, và `pendingExportRefreshDocIdsRef`.
     - `init()` ngay sau khi nhận `list` từ `listReviewDocuments()` (`:586-591`): tăng `docListMutationSeqRef.current += 1`.
     - `handleDocumentUploaded` (`:656-662`): tăng `docListMutationSeqRef.current += 1`, xóa `created.id` khỏi `deletedDocIdsRef.current`, và **khử trùng lặp cho `documents`** (`[created, ...docs.filter((item) => item.id !== created.id)]`) khớp với `docList` ở `:660` (`F13`).

4. **Vá Critical #1 & `handleTriggerExport` recovery (`frontend/App.jsx:408-458, 694-732, 808-931`):** <!-- Red Team 2026-12-21: F3, F5, F6, F7 -->
   - Tính `canPoll = !mockMode && isWorkspaceView && Boolean(currentUser) && !authExpired && !loggingOut`. Trong `trackedPollKey`: tính `const hasOnlyTerminalJobs = docJobs.length > 0 && !hasActiveJob`; theo dõi `doc.id` khi `(doc.status === 'processing' && !hasOnlyTerminalJobs) || hasActiveJob || pendingRetryPollDocIds.includes(doc.id)`. Giữ polling `useEffect` chạy khi `canPoll && (trackedPollKey !== '' || pendingListRefresh)` với dependency array tường minh `[canPoll, trackedPollKey, pendingListRefresh, refreshDlpState, updateJobsByDoc]` (`F3`).
   - Trong `pollOnce()`:
     - Dùng helper thuần khiết dùng chung `detectFinishedJobTypes(oldJobs, nextJobs)` (dùng chung cho cả `pollOnce()` lẫn lookup `listDocumentJobs(updated.id)` ở `retryPage()`): <!-- Updated: Review Revision 2026-12-21 - pendingRetryPollDocIds termination rules & shared detectFinishedJobTypes -->
       - Khi `oldJobs.length > 0`: một job được coi là vừa hoàn tất nếu đạt `nowTerminal` (`SUCCEEDED` / `FAILED` / `CANCELLED`) **và** (`prevJob` từng là `QUEUED` / `RUNNING`, hoặc `!prevJob` và `nextJobs` không có job `QUEUED` / `RUNNING` nào cùng `jobType`).
       - Khi `oldJobs.length === 0` (snapshot `/jobs` đầu tiên của `docId`): chỉ xét job mới nhất của từng `jobType`, và chỉ coi là vừa hoàn tất nếu `nextJobs` **không** có job `QUEUED` / `RUNNING` cùng `jobType` và job mới nhất đó ở trạng thái terminal (`SUCCEEDED` / `FAILED` / `CANCELLED`).
     - Truyền `{ signal: controller.signal }` vào mọi lời gọi `listDocumentJobs(docId, { signal })` và `listReviewDocuments({ signal })` (`F3`).
     - Bỏ qua hoàn toàn việc ghi `nextJobs`, `deletedSet` hay đánh dấu refresh/retry cho bất kỳ `docId` nào nằm trong `deletedDocIdsRef.current` (`F5`).
     - **Bảng quy tắc kết thúc `pendingRetryPollDocIds` sau mỗi kết quả `/jobs` của `docId`:**
       - `503` / `5xx` / network error → giữ `docId` trong `pendingRetryPollDocIds` để thử lại ở vòng poll kế tiếp.
       - `200` có ít nhất một job `QUEUED` / `RUNNING` → gọi `removePendingRetryPollDocIds([docId])`; cơ chế `hasActiveJob` thường lệ sẽ tiếp quản polling.
       - `200` chỉ có job terminal (hoặc `[]`) → chạy `detectFinishedJobTypes(oldJobs, nextJobs)` + xếp hàng refresh nếu có `jobType` vừa hoàn tất, rồi gọi `removePendingRetryPollDocIds([docId])` để dừng polling hẳn.
       - `401 AuthError` / `404 DOCUMENT_NOT_FOUND` → đi qua `handleAdapterError` / `revokeDeletedDocState` (tự xóa khỏi `pendingRetryPollDocIds`).
       - `4xx` không tạm thời (`403` / `409` / `422`) → gọi `removePendingRetryPollDocIds([docId])` để tránh poll vô hạn.
     - Khi `detectFinishedJobTypes(oldJobs, nextJobs)` trả về các `jobType` vừa hoàn tất (`SUCCEEDED`, `FAILED`, `CANCELLED`), bật `anyFinished = true` và thêm `docId` vào `pendingExportRefreshDocIdsRef` (nếu `EXPORT`) hoặc `pendingAnalyzeRefreshDocIdsRef` (các loại còn lại) (`F6`).
     - **Không** gọi `setPendingListRefreshFlag(true)` trước `await listReviewDocuments()` trên happy path (`F3`). Chỉ gọi `await listReviewDocuments({ signal })` khi `anyFinished || pendingListRefreshRef.current`:
       - Nếu thành công (đúng `pollEpoch`, chưa hết hạn/logout): nếu `listSeq === docListMutationSeqRef.current`, cập nhật `setDocList(freshList)`, `setDocuments(freshList)`, `setPendingListRefreshFlag(false)` và sau đó — dưới guard `pollEpoch === sessionEpochRef.current && !authExpiredRef.current && !loggingOutRef.current` — tiêu thụ `pendingAnalyzeRefreshDocIdsRef` / `pendingExportRefreshDocIdsRef` gọi `fetchAndActivateDoc` / `refreshDlpState` cho `activeDocIdRef.current` (nếu không thuộc `deletedDocIdsRef`) (`F6`). Nếu `listSeq !== docListMutationSeqRef.current` (có thao tác upload/xóa xen giữa), bỏ qua snapshot `freshList` cũ và đặt `setPendingListRefreshFlag(true)` để vòng sau đồng bộ lại.
       - Nếu `listReviewDocuments()` ném `AuthError`, gọi `handleAdapterError(err)` và thoát; nếu là `AbortError` do đổi phiên thì thoát êm; nếu là lỗi tạm (503/network), đặt `setPendingListRefreshFlag(true)` để vòng poll kế tiếp tự retry và vẫn giữ các ref refresh cho vòng sau (`F3`, `F6`).
   - Cho `refreshDlpState` (`:408-458`) trả về trạng thái phân loại `'ok' | 'transient' | 'stale' | 'fatal'`: <!-- Updated: Validation Session 2 - typed refreshDlpState status ('ok'|'transient'|'stale'|'fatal') -->
     - `'ok'`: `Promise.all` thành công và state đã cập nhật.
     - `'stale'`: bị ngắt do người dùng đổi sang doc khác (`seq !== dlpSeqRef.current` hoặc `activeDocIdRef.current !== docId`) trong khi epoch/auth/logout vẫn hợp lệ và doc chưa bị xóa.
     - `'fatal'`: `AuthError`, `NotFoundError` (`DOCUMENT_NOT_FOUND`), `deletedDocIdsRef.current.has(docId)`, hoặc epoch/auth/logout không còn hợp lệ.
     - `'transient'`: lỗi 5xx/mạng được ghi vào `setDlpError`.
     Trong `handleTriggerExport` (`:711`), gọi `const status = await refreshDlpState(docId)` — chỉ gọi `addPendingRetryPollDocId(docId)` khi `(status === 'transient' || status === 'stale')` và epoch/auth/logout còn hợp lệ cùng `!deletedDocIdsRef.current.has(docId)` (tuyệt đối không thêm khi `'fatal'`).

5. **Vá Critical #2 & Mở khóa `#retryFailedPageBtn` cho API mode (`frontend/Studio.jsx:20-35, 738-754`, `frontend/App.jsx:1223-1281, 1409-1420`):** <!-- Red Team 2026-12-21: F1, F5 -->
   - Trong `frontend/Studio.jsx`: thêm prop `retryingPage = false`, gỡ bỏ điều kiện `{isMockMode && (` quanh `#retryFailedPageBtn` (`:743-752`, giữ nguyên nhãn `'Thử lại phân tích trang'` và hiển thị nút khi `Boolean(onRetryFailedPage)`), và thêm `disabled={isSwitchingDoc || retryingPage || doc.revisionStatus === 'LOCKED'}` để chống double-click gây `409 ANALYSIS_ALREADY_IN_PROGRESS` (`F1`).
   - Trong `retryPage` (`frontend/App.jsx:1223-1281`): bật `setRetryingPage(true)` trước khi gọi `retryFailedPage` và reset `false` trong `finally` (đúng epoch), truyền `{ docId: queuedDocId }` vào `handleAdapterError(err, { docId: queuedDocId })` ở outer `catch` (`:1278`), bổ sung `authExpiredRef.current || loggingOutRef.current` ở cả inner & outer `.catch`, bỏ qua `updateJobsByDoc`/`addPendingRetryPollDocId` nếu `deletedDocIdsRef.current.has(updated.id)`, và chỉ gọi `addPendingRetryPollDocId(updated.id)` cho lỗi tạm (loại trừ `ForbiddenError`, `ValidationError`, `ConflictError`) (`F5`). <!-- Updated: Review Revision 2026-12-21 - handle fast-finishing retry job via shared detectFinishedJobTypes -->
     - **Xử lý job retry hoàn thành quá nhanh ngay ở lần `GET /jobs` đầu tiên (`:1258-1266`):** Trong nhánh `.then((jobs) => ...)`, kiểm tra epoch/auth/logout/`!deletedDocIdsRef.current.has(updated.id)`, chụp `const oldJobs = jobsByDocRef.current[updated.id] || []`, ghi `updateJobsByDoc((prev) => ({ ...prev, [updated.id]: jobs }))`, gọi `removePendingRetryPollDocIds([updated.id])`, và chạy helper dùng chung `detectFinishedJobTypes(oldJobs, jobs)`. Nếu `detectFinishedJobTypes` cho thấy `ANALYZE` đã hoàn tất (vì worker xử lý xong `job-retry` trước lần `GET /jobs` đầu tiên trong khi backend `review_service.py:678-711` không đưa `doc.status` về `PENDING_INTAKE`), đưa `updated.id` vào `pendingAnalyzeRefreshDocIdsRef` và chạy ngay luồng đồng bộ dùng chung `listReviewDocuments({ signal })` + `fetchAndActivateDoc(updated.id)` dưới đầy đủ guard `docListMutationSeqRef` / epoch / auth / logout / deleted; nếu `listReviewDocuments()` lỗi tạm `503`, gọi `setPendingListRefreshFlag(true)` để vòng poll tự động phục hồi.

6. **Vá Important #3 — Chống reload nhầm doc, sống lại doc đã xóa & tách bạch timer/lock (`frontend/App.jsx:827-931`):** <!-- Red Team 2026-12-21: F3 -->
   - Tách bạch tuyệt đối `schedule()` và `pollInFlightRef`: hàm `run()` của timer **luôn** chạy `try { await pollOnce() } finally { if (!effectDisposed) schedule() }`, còn kiểm tra `if (pollInFlightRef.current) return` nằm **bên trong** `pollOnce()` (tạo `{ token, controller }` mới và chỉ reset `pollInFlightRef.current = null` nếu `token` khớp), bảo đảm effect khởi động lại trong lúc request cũ đang chậm >3.5s không bao giờ làm đứt chuỗi timer.

7. **Vá Important #4 — Khóa race `initEpoch` & mở khóa `docsLoaded` an toàn (`frontend/App.jsx:373-406, 586-617, 1422-1435`):** <!-- Red Team 2026-12-21: F4 -->
   - Bổ sung guard `initEpoch !== sessionEpochRef.current` tại `App.jsx:587`, `:602`, và `:613` trong `init()` (tại `:613`, bỏ qua lỗi non-`AuthError` nếu `initialId && activeDocIdRef.current !== initialId`).
   - Giữ `setDocsLoaded(true)` sau `await loadReviewDocument(initialId)` trong `init()` (`:598`, `:611`, `:614`), đồng thời đặt `setDocsLoaded(true)` nếu `init()` thoát sớm ở `:606` với `activeDocIdRef.current === ''` (tài liệu duy nhất bị xóa giữa lúc `init()`).
   - Đặt `setDocsLoaded(true)` trong `fetchAndActivateDoc` (`:373-406`): ở nhánh thành công sau `syncActiveDoc(loaded, { prevRegions })`, và ở nhánh `catch` **chỉ khi `!(err instanceof AuthError)` và trước `handleAdapterError(err, { docId })`**.
   - Cập nhật fallback ở `#view-studio` (`App.jsx:1422-1435`) để thông báo rỗng *"Chưa có hồ sơ nào cần kiểm duyệt."* chỉ hiện khi `docsLoaded && !activeDocId && docList.length === 0`.

8. **Cập nhật `frontend/reviewAdapter.js` (`:282-296`, `:506-515`):** <!-- Red Team 2026-12-21: F3 -->
   - Bổ sung tham số `{ signal } = {}` cho `listReviewDocuments` và truyền tiếp vào `apiRequest('/api/v1/documents', { signal })`.
   - Xóa hàm không sử dụng `export async function getDocumentJob(...)` (`:506-515`).

## Todo

- [x] `git fetch origin`, tạo nhánh backup `backup/pr60-pre-rebase-fdfc0b9`, kiểm tra 0 file tracked bị sửa, rebase lên `origin/main`, xác nhận `0` conflict.
- [x] Tạo helper thuần khiết `updateJobsByDoc` và loại bỏ toàn bộ mutate `jobsByDocRef.current` trong state updater của `App.jsx`.
- [x] Cài đặt `pollInFlightRef` (`{ token, controller }`), `deletedDocIdsRef`, `pendingAnalyzeRefreshDocIdsRef`, `pendingExportRefreshDocIdsRef`, `pendingListRefresh`, `pendingRetryPollDocIds`, `docListMutationSeqRef`, `retryingPage`, và khử trùng lặp `documents` trong `handleDocumentUploaded`.
- [x] Vá Critical #1 (helper dùng chung `detectFinishedJobTypes`, bảng quy tắc kết thúc `pendingRetryPollDocIds`, `handleTriggerExport` recovery), Critical #2 (cùng xử lý job retry hoàn thành ngay lần `GET /jobs` đầu tiên & mở khóa `#retryFailedPageBtn` ở `Studio.jsx`), Important #3 (`run()`/`pollOnce()` tách timer-lock + `setTimeout` nối tiếp), và Important #4 (`initEpoch` guards + `docsLoaded`).
- [x] Thêm `{ signal }` vào `listReviewDocuments` và xóa `getDocumentJob` khỏi `frontend/reviewAdapter.js`.

## Verification

```powershell
$pm = "C:\Users\PC\Documents\Final Project\pii-masking"
git -C $pm rev-list --left-right --count origin/main...HEAD
git -C $pm grep -n "getDocumentJob" -- frontend/
npm --prefix "$pm\frontend" run test:unit
npm --prefix "$pm\frontend" run build
``` <!-- Red Team 2026-12-21: F9 -->

## Success Criteria

- `git rev-list --left-right --count origin/main...HEAD` trả về `0 8`.
- `git -C $pm grep -n "getDocumentJob" -- frontend/` trả 0 kết quả; không còn lệnh gán `jobsByDocRef.current = ...` bên trong hàm updater của `setJobsByDoc(...)`.
- `npm --prefix frontend run test:unit` và `npm --prefix frontend run build` đều pass 100%.

## Risks

- **Rủi ro:** Bỏ gate `isMockMode` quanh `#retryFailedPageBtn` ở `Studio.jsx` có thể ảnh hưởng test mock hiện tại trong `frontend/tests/studio.spec.js` nếu có assertion về trạng thái disabled hoặc DOM của nút retry.
- **Giảm thiểu:** Chỉ disable `#retryFailedPageBtn` khi `isSwitchingDoc || retryingPage || doc.revisionStatus === 'LOCKED'` (giữ nút luôn enabled ở trạng thái `DRAFT` bình thường của `studio.spec.js`) và chạy cả `test:e2e` lẫn `test:e2e:api` ở Phase 2.
