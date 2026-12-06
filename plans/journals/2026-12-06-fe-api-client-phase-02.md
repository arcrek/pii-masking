---
title: "Nhật ký triển khai Đợt 2: Cấu hình Playwright API mode & Bộ test lỗi HTTP"
date: 2026-12-06
branch: feat/fe-api-client-error-tests
phase: 2
plan: ../261206-1622-fe-api-client-error-tests/plan.md
---

# Đợt 2: Cấu hình Playwright chế độ `api` & Bộ kiểm thử lỗi HTTP (`401/403/409/413/422`)

## Những gì đã làm

1. **Cập nhật `frontend/playwright.config.js`:** Thêm `testIgnore: '**/api-errors.spec.js'` giữ nguyên bộ `mock` (cổng `4175`, `VITE_API_MODE: 'mock'`).
2. **Cập nhật `frontend/.gitignore`:** Thêm `dist-api/` ngay dưới `dist/`.
3. **Tạo mới `frontend/playwright.api.config.js`:** Cấu hình cổng riêng `4176`, `testMatch: '**/api-errors.spec.js'`, build riêng ra `dist-api/` với `VITE_API_MODE: 'api'`, chạy trên cả `desktop` (`1440×900`) và `mobile` (`390×844`).
4. **Cập nhật `frontend/package.json`:** Thêm script `"test:e2e:api": "playwright test -c playwright.api.config.js"`, không thêm dependency mới.
5. **Tạo mới `frontend/tests/api-errors.spec.js`:**
   - Dùng fixture `preview_url` dạng 1×1 PNG `data:image/png;base64,...` và `reviewed_pages: { '1': true }` tránh `markPageViewed` tự bắn `PATCH` khi mở/tải lại trang.
   - Giám sát `pageerror` và `console.error` ngoài các phản hồi HTTP cố ý giả lập (`401|403|409|413|422`).
   - Phủ đủ 5 kịch bản trên cả `desktop` và `mobile`: `401` xóa sạch toàn bộ PII state & khóa `studio/queue/dlp/policy`, `403` (cả thiếu cookie CSRF fail-closed lẫn `X-CSRF-Token` server trả `403`), `409` phục hồi qua `#reloadLatestBtn`, `413` upload PDF ở Queue & thử lại thành `201` (`PENDING_INTAKE` -> `Đang chạy OCR`), và `422` trên cả Queue upload lẫn Studio save.
   - Khắc phục strict-mode selector `.badge` ở ca `413` (phân biệt badge trạng thái `Đang chạy OCR` với nút chip lọc trong `#statusChips`).

## Kết quả kiểm chứng

- `npm --prefix frontend run test:e2e:api -- --workers=1` (`PLAYWRIGHT_CHANNEL='chrome'`): **10/10 passed** (`5 desktop` + `5 mobile`, `14.8s`), 0 `pageerror`.
- `npm --prefix frontend run test:e2e -- --workers=1` (`PLAYWRIGHT_CHANNEL='chrome'`): **38/38 passed** (`19 desktop` + `19 mobile`, `1m50s`), 0 failed/skipped.
- `Get-NetTCPConnection -LocalPort 4175,4176`: `PORTS_4175_4176_CLEAN`.
- `python scripts/check_secrets.py --path .`: `Scanned 304 files`, `SECRETS_EXIT=0`.
- `git status --short`: toàn bộ thay đổi chỉ nằm trong `frontend/` và `plans/` (`dist-api/` không bị track, `.github/workflows/ci.yml` và backend giữ nguyên).
