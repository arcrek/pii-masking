---
title: "Nhật ký lập kế hoạch: FE-01 Đăng nhập/Đăng xuất thật & Ghép nối API PR #37"
date: 2026-12-09
branch: feat/fe01-auth-and-api-integration
plan: ../261209-0312-fe01-auth-and-pr37-integration/plan.md
---

# Nhật ký lập kế hoạch: `FE-01` Auth & Ghép nối API PR #37

## Tóm tắt quyết định đã chốt (`/akk-advise`)

1. **Hành vi trang `/login/` khi đã đăng nhập:** Luôn gọi `GET /api/v1/auth/me` khi mount (ngay cả khi có `?logged_out=1`); nếu phiên còn hiệu lực (`200`), tự động chuyển hướng thẳng sang `/#queue`; chỉ hiển thị thông báo đã đăng xuất và xóa `?logged_out=1` khi `/auth/me` xác nhận `401`.
2. **Xử lý xoay UUID `region_id` qua các revision của PR #37:** Giữ PR hoàn toàn trong `frontend/` — tạo hàm thuần đối chiếu vùng theo chữ ký ổn định `(provenance, pageNumber, canonicalGroup, visualRects)` kèm cơ chế **fail-closed** xóa lịch sử Undo/Redo nếu gặp ca trùng không phân định được 1-1; đồng thời đề xuất `SE2` (`@RalfRicardo`) bổ sung `entity_id: Optional[str]` vào `ReviewRegionDTO` trong tuần tới.
3. **Đồng bộ kho làm việc cục bộ:** Cập nhật trực tiếp tại `<repo-root>` (giữ remote cũ dưới tên `ralf`, trỏ `origin` về `arcrek/pii-masking`, bảo toàn 2 `stash` và nhánh `backup/main-before-arcrek-20261127`), kéo `main` mới nhất (`7bb689c`) và tách nhánh `feat/fe01-auth-and-api-integration`.

## Các điểm lệch thực tế phát hiện khi đối chiếu PR #37 (`7bb689c`)

1. `frontend/apiClient.js` hiện chặn mọi phương thức ghi thiếu cookie `csrf_token`, làm tắc chính `POST /api/v1/auth/login`; thiếu lớp `RateLimitError` (`429`) và allowlist `error_code` cho `401` (`INVALID_CREDENTIALS`).
2. `frontend/App.jsx` chưa gọi `GET /api/v1/auth/me` khi vào workspace (cần để hiển thị username/Đăng xuất và tận dụng cơ chế tự cấp lại cookie `csrf_token` ở `app/api/routes/auth.py:199–208`).
3. `app/services/review_service.py:460–476` sinh `region_id` UUID mới sau mỗi `PATCH /review`, khiến `selected` bị mất và Undo/Redo dính `422` nếu gửi ID cũ.
4. `frontend/Studio.jsx` bật sáng `canLock` khi `pages.length === 0` (`PENDING_INTAKE`).
5. `frontend/vite.config.js` chưa cấu hình proxy `/api` (`changeOrigin: false` bắt buộc để khớp `_is_same_origin()` trong `app/security/csrf.py`).

## Tài liệu kế hoạch đã tạo

- [plan.md](../261209-0312-fe01-auth-and-pr37-integration/plan.md)
- [phase-01-git-sync-auth-and-integration-fixes.md](../261209-0312-fe01-auth-and-pr37-integration/phase-01-git-sync-auth-and-integration-fixes.md)
- [phase-02-unit-e2e-and-live-fastapi-verification.md](../261209-0312-fe01-auth-and-pr37-integration/phase-02-unit-e2e-and-live-fastapi-verification.md)

## Bước tiếp theo

Chạy triển khai Đợt 1 → Đợt 2 theo `plan.md`, mở PR trước trưa Thứ 7 (12/12) và nhắn `SE2` bổ sung `entity_id` vào `ReviewRegionDTO`.

## Cập nhật sau Validate & Red-Team (2026-12-09)

- **Red-Team độc lập (`arcrek/pii-masking@7bb689c`):** Hai reviewer (`Security Adversary` + `Assumption Destroyer`, vai trò `Fact Checker`) ghi nhận 17 phát hiện thô → gộp còn **10 phát hiện duy nhất** (6 Critical, 2 High, 2 Medium); chấp thuận & cập nhật **10/10** vào `plan.md`, `phase-01`, và `phase-02`.
- **Quyết định Validate đã chốt:**
  - Dùng Chromium chuẩn của Playwright (`npx --prefix frontend playwright install chromium`) khớp CI GitHub, loại bỏ `PLAYWRIGHT_CHANNEL='chrome'`.
  - Chạy live FastAPI smoke test qua launcher tạm ngoài repo (`$env:TEMP`) gọi `create_app(cfg, engine=sqlite_engine)` và đặt cả `STORAGE_ROOT` lẫn `TEMP_STORAGE_DIR` trong `$env:TEMP` (0 sửa đổi file Python backend).
- **Whole-Plan Consistency Sweep:** Đọc lại toàn bộ 3 tệp kế hoạch, kiểm tra đủ 12 decision deltas — `Failed: 0`, `Unresolved contradictions: 0`, đủ điều kiện chạy `$akk-implement`.
