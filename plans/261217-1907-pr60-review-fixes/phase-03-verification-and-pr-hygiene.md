# Phase 3: Kiểm thử toàn diện & Chuẩn hóa PR #60

**Estimated effort:** 0.5h  
**Owned scope:** Verification suite, git sync/push, PR hygiene

## Verification Commands

Chạy từ `C:\Users\PC\Documents\Final Project\pii-masking`:

1. **Unit tests:**
   - `npm --prefix frontend run test:unit` → kỳ vọng toàn bộ unit tests pass.
2. **Production build:**
   - `npm --prefix frontend run build` → kỳ vọng thoát mã 0, không lỗi bundle/CSS.
3. **Mock UI Playwright E2E:**
   - `npm --prefix frontend run test:e2e -- --workers=1` → kỳ vọng pass toàn bộ (bao gồm kiểm tra login `.preview-link`).
4. **API Playwright E2E:**
   - `npm --prefix frontend run test:e2e:api -- --workers=1` → kỳ vọng pass toàn bộ (bao gồm các kịch bản polling, cross-doc DLP, export 404 mới).
5. **Secret scan:**
   - `python scripts/check_secrets.py --path .` → kỳ vọng 0 lỗi.

## PR Hygiene

- **Rebase (tùy chọn theo xác nhận của user):** Nếu user đồng ý rebase lên `origin/main` trước khi merge, thực hiện `git fetch origin && git rebase origin/main` và chạy lại toàn bộ verification commands ở trên.
- **Push:** Commit gọn theo conventional commits và push lên `origin/feat/fe-pr38-jobs-exports-delete` (dùng `--force-with-lease` chỉ khi có rebase).
- **PR Title (thủ công trên GitHub UI do máy chưa cài `gh` CLI):** Nhắc user cập nhật tiêu đề PR #60 phản ánh đủ cả tích hợp FE-04/FE-11/FE-12 và các bản sửa #45/#49 (ví dụ: `feat(frontend): wire FE-04/11/12 jobs, exports & delete, stabilize Studio checks & login focus`).

## Todo Checklist

- [x] Chạy `test:unit`, `build`, `test:e2e -- --workers=1`, `test:e2e:api -- --workers=1`, `check_secrets.py` và xác nhận tất cả pass.
- [x] Rebase lên `origin/main` (nếu user chọn) và push nhánh `feat/fe-pr38-jobs-exports-delete`.
- [ ] Nhắc user cập nhật PR #60 title trên GitHub UI.
