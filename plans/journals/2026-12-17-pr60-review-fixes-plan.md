# Journal: PR #60 Review Fixes Plan

- **Date:** 2026-12-17
- **Branch:** `feat/fe-pr38-jobs-exports-delete`
- **Plan:** [plan.md](../261217-1907-pr60-review-fixes/plan.md)

## Summary

Tạo kế hoạch xử lý toàn bộ review findings từ `arcrek` trên PR #60 (`Request changes`, Risk: High) của `CamCamCoder`.

## Findings & Decisions

- **Xác nhận root cause trong mã nguồn:**
  - `frontend/App.jsx`: `jobsByDoc` nằm trong dependency array của polling `useEffect` (tự hủy `cancelled = true` khi `setJobsByDoc` commit), mutation flags bên trong `setJobsByDoc(prev => ...)` (impure under React 19 batching), thiếu `CANCELLED` trong terminal job statuses, và bỏ qua `DOCUMENT_NOT_FOUND` khi poll `/jobs`.
  - `frontend/App.jsx` & `frontend/Dlp.jsx`: `selectDoc` không reset state DLP và `dlpSeqRef`; `Dlp.jsx` khớp theo `revisionNo` mà không kiểm tra `documentId === activeDocId`; `revokeDeletedDocState` không reset `dlpLoading`.
  - `frontend/App.jsx`: `handleDownloadExport` đẩy mọi `NotFoundError` vào `handleAdapterError` → xóa nhầm document khi gặp `EXPORT_NOT_FOUND` / `EXPORT_ARTIFACT_MISSING`.
  - `frontend/login/styles.css`: `.preview-link` dùng `display: inline-block` khiến `<ArrowIcon />` (`svg { display: block }` từ Tailwind v4 Preflight) rớt dòng.
  - `frontend/tests/api-errors.spec.js`: mock `/jobs` trả `SUCCEEDED` ngay lập tức nên chưa test vòng polling thực tế.
- **Lệch commit phát hiện:** Nhánh local đang ở `4693ca5`, chậm 1 commit so với `origin/feat/fe-pr38-jobs-exports-delete` (`a443a7f`). Đã đưa bước `git pull --ff-only` vào đầu Phase 1.
- **Quyết định thiết kế:** Chọn Phương án A — sửa gọn tại chỗ để giữ diff tối thiểu cho PR #60, nhận thêm 1-line exact MIME check ở `frontend/apiClient.js`, và tách refactor custom hooks (`useDocumentJobPolling`, `useDlpExports`) sang PR riêng sau merge.

## Next Steps

- Chốt 2 câu hỏi mở với người dùng (rebase lên `origin/main`? và giữ Phương án A hay tách hook ngay?).
- Thực thi kế hoạch qua `/akk-implement`.
