# Phase 1: Đồng bộ nhánh & Sửa lỗi Core State (Polling, DLP, Export 404)

**Estimated effort:** 1.5h  
**Owned files:** `frontend/App.jsx`, `frontend/Dlp.jsx`, `frontend/apiClient.js` (và đọc kiểm tra `frontend/login/main.jsx` sau khi pull)

## Context & Root Causes

- Local `feat/fe-pr38-jobs-exports-delete` đang ở `4693ca5`, chậm 1 commit so với `origin/feat/fe-pr38-jobs-exports-delete` (`a443a7f`, commit chứa fix #45/#49).
- Review từ `arcrek` trên PR #60 chỉ ra 1 lỗi **Critical** (polling self-cancellation + impure state updater + thiếu `CANCELLED` & `DOCUMENT_NOT_FOUND`), 2 lỗi **Important** ở tầng state (cross-doc DLP state leak / kẹt `dlpLoading`, export-level 404 xóa nhầm document đang sống), và 1 **Suggestion** an toàn 1 dòng (exact MIME check trong `apiDownloadBlob`).

## Implementation Steps

### Step 1.1 — Branch Sync
- Chạy `git pull --ff-only origin feat/fe-pr38-jobs-exports-delete` tại repo root để đồng bộ về `a443a7f`.
- Đọc lại `frontend/login/main.jsx` để xác nhận markup `<ArrowIcon />` sau khi pull.

### Step 1.2 — Critical Fix: FE-04 Jobs Polling (`frontend/App.jsx:801-924`)
- Tính danh sách `trackedDocIds` và khóa tuần tự ổn định `trackedKey = Array.from(trackedDocIds).sort().join(',')` (bằng `useMemo` hoặc ngoài `useEffect`) để `useEffect` polling **không** phụ thuộc trực tiếp vào object reference của `jobsByDoc` hay `documents`.
- Trong `pollOnce()`:
  - Tính `anyFinished`, `finishedActiveAnalyze`, `finishedActiveExport`, danh sách `deletedDocIds` (từ `NotFoundError` với `err.errorCode === 'DOCUMENT_NOT_FOUND' || !err.errorCode`), và `nextJobsByDoc` **đồng bộ** từ `jobsByDocRef.current` và `updates` **trước** khi gọi `setJobsByDoc(nextJobsByDoc)` (loại bỏ hoàn toàn side-effect/mutation bên trong functional state updater dưới React 19 batching).
  - Cập nhật `jobsByDocRef.current = nextJobsByDoc` đồng bộ trước `setJobsByDoc(nextJobsByDoc)`.
  - Định nghĩa `TERMINAL_JOB_STATUSES = new Set(['SUCCEEDED', 'FAILED', 'CANCELLED'])` (khớp `app/contracts/api.py:24`).
  - Với mỗi `docId` trả `DOCUMENT_NOT_FOUND`, gọi `revokeDeletedDocState(docId)` để ngừng poll 404 mỗi 3.5s.
  - Guard toàn bộ cập nhật sau `await` (`listReviewDocuments()`, `fetchAndActivateDoc`, `refreshDlpState`) bằng `pollEpoch === sessionEpochRef.current && !authExpiredRef.current && !loggingOutRef.current` (không dùng biến `cancelled` bị lật khi `jobsByDoc` thay đổi).

### Step 1.3 — Important Fix: Cross-Doc DLP State Leak & `dlpLoading` (`frontend/App.jsx:328-339, 934-940`, `frontend/Dlp.jsx:23-29`)
- Trong `selectDoc(nextDocId)` (`frontend/App.jsx`):
  - Tăng `dlpSeqRef.current += 1`.
  - Reset `setDlpExports([])`, `setDlpVerification(null)`, `setDlpError(null)`, `setDlpLoading(false)`.
- Trong `revokeDeletedDocState(docId)` (`frontend/App.jsx`):
  - Bổ sung `setDlpLoading(false)` khi `activeDocIdRef` khớp `docId` để tránh `refreshDlpState` đang in-flight bị hủy qua `dlpSeqRef` làm `dlpLoading` kẹt `true`.
- Trong `frontend/Dlp.jsx`:
  - `matchingExport`: bắt buộc `item.documentId === activeDocId && item.revisionNo === revision.revisionNo`.
  - `matchingVerification`: bắt buộc `verification.documentId === activeDocId && verification.revisionNo === revision.revisionNo` (và nếu `matchingExport` và `verification.exportId` cùng tồn tại thì `verification.exportId === matchingExport.exportId`).

### Step 1.4 — Important Fix: Export-Level 404 Eviction (`frontend/App.jsx:349-356, 713-716, 749-752`)
- Trong `handleAdapterError(err, { docId = null } = {})`:
  - Chỉ gọi `revokeDeletedDocState(docId)` khi `docId && (err.errorCode === 'DOCUMENT_NOT_FOUND' || !err.errorCode)`.
- Trong `handleDownloadExport(exportItem)`:
  - Nếu `err instanceof NotFoundError && err.errorCode !== 'DOCUMENT_NOT_FOUND'` (ví dụ `EXPORT_NOT_FOUND`, `EXPORT_ARTIFACT_MISSING`): không gọi `handleAdapterError`/`revokeDeletedDocState`, mà gán `dlpError`, gọi `notify(...)`, và gọi `refreshDlpState(docId, { preserveError: true })`.

### Step 1.5 — Safe Suggestion: Exact MIME Check (`frontend/apiClient.js:314`)
- Đổi điều kiện kiểm tra Content-Type từ `!normalizedType.startsWith(expectedContentType.toLowerCase())` thành `normalizedType !== expectedContentType.toLowerCase()`.

## Todo Checklist

- [x] `git pull --ff-only origin feat/fe-pr38-jobs-exports-delete` thành công và kiểm tra `frontend/login/main.jsx`.
- [x] Sửa FE-04 polling loop trong `frontend/App.jsx` (stable `trackedKey`, pure state update, `CANCELLED`, `DOCUMENT_NOT_FOUND`, epoch/auth/logout guard).
- [x] Sửa cross-doc DLP isolation và `dlpLoading` trong `frontend/App.jsx` & `frontend/Dlp.jsx`.
- [x] Sửa phân biệt `DOCUMENT_NOT_FOUND` vs export-level 404 trong `frontend/App.jsx`.
- [x] Sửa exact MIME check trong `frontend/apiClient.js`.

## Risk Assessment & Success Criteria

- **Rủi ro chính:** Nếu `trackedKey` không bao gồm cả `view === 'dlp' && activeDocId` có active job thì tab DLP có thể ngừng poll sớm; cần giữ nguyên logic xác định `trackedDocIds` trước khi serialize thành `trackedKey`.
- **Tiêu chí đạt:** Không còn self-cancellation khi job chuyển trạng thái; chuyển doc không rò rỉ DLP verdict/SHA-256; lỗi 404 export giữ nguyên document trong Queue/Studio/DLP.
