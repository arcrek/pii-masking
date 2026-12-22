# Journal: PR #60 Re-Review Fixes & Rebase Plan

- **Date:** 2026-12-21
- **Branch:** `feat/fe-pr38-jobs-exports-delete` (`fdfc0b9`, local `main` @ `6ecdd22`)
- **Plan:** [plan.md](../261221-2129-pr60-rereview-fixes-and-rebase/plan.md)
- **Mode:** `--fast` (`HOLD SCOPE`)

## Summary

- Đã đối chiếu vòng re-review lần 2 của `@arcrek` trên PR #60 (`fdfc0b9`) trực tiếp với [App.jsx](../../frontend/App.jsx), [reviewAdapter.js](../../frontend/reviewAdapter.js), và [api-errors.spec.js](../../frontend/tests/api-errors.spec.js).
- Đã kiểm tra diff `fb88166..origin/main` (12 commit mới) với `fb88166..HEAD` (8 commit của PR #60): **0 file trùng nhau**, đủ điều kiện rebase sạch lên `origin/main`.

## Decisions Locked (from `/akk-advise`)

1. **Khoanh phạm vi PR #60:** Chỉ xử lý dứt điểm PR #60 trước (2 Critical + 3 Important + 2 dọn dẹp nhỏ: helper `updateJobsByDoc` thuần khiết và xóa dead export `getDocumentJob`), chưa gộp `#52` Phase 2/3 hay Issue `#59`.
2. **Hoãn `Dlp.jsx` rows 1–2 badge:** Giữ nguyên hành vi hiển thị badge ở [Dlp.jsx](../../frontend/Dlp.jsx) để xử lý đồng bộ trong `#52` Phase 2 cùng DTO `INCONCLUSIVE`/`VER-01..06` (nút tải `#downloadExportBtn` vẫn fail-closed).
3. **Chiến lược Git:** Rebase nhánh lên `origin/main` (`6ecdd22`), đặt bản vá mới thành 1 commit code+test sạch trên đỉnh, đẩy bằng `git push --force-with-lease`, và sau khi được approve thì merge bằng `--merge` (không `--squash`).
4. **Ranh giới thiết kế:** Giữ trạng thái polling cụ thể trong `frontend/App.jsx` ở PR #60 để giảm tối đa rủi ro diff lớn; tách `useDocumentJobPolling` ở PR refactor riêng sau khi PR #60, `#61`, `#63` lên `main`.

## Validation & Follow-Up

- Đã tạo đủ `plan.md` và `phase-01..03.md` với read-back kiểm tra liên kết và frontmatter.
- **Next step:** Chờ người dùng duyệt kế hoạch để chạy `/akk-implement` thực thi Phase 1 → Phase 3.
