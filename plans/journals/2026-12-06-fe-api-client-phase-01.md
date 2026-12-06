---
title: "Nhật ký triển khai Đợt 1: Tách apiClient.js, tái cấu trúc reviewAdapter.js & Upload API ở Queue.jsx"
date: 2026-12-06
branch: feat/fe-api-client-error-tests
phase: 1
plan: ../261206-1622-fe-api-client-error-tests/plan.md
---

# Đợt 1: Tách `apiClient.js`, tái cấu trúc `reviewAdapter.js` & Upload API ở `Queue.jsx`

## Những gì đã làm

1. **Tạo nhánh làm việc mới:** `feat/fe-api-client-error-tests` từ `main` (`1a4f607`).
2. **Tạo mới `frontend/apiClient.js`:**
   - Thêm hàm thuần `resolveApiMode(env, { isProd })`, `getApiMode()`, `isMockMode()` với chế độ fail-closed sang `'api'` khi `isProd === true` và biến `VITE_API_MODE` / `VITE_REVIEW_ADAPTER_MODE` bị bỏ trống.
   - Đưa 5 lớp lỗi có kiểu (`AuthError`, `ForbiddenError`, `ConflictError`, `PayloadTooLargeError`, `ValidationError`) về một nơi.
   - Chuẩn hóa `readCsrfToken()`, `isSafeApiPath()` (chặn ký tự điều khiển, `\`, `//`, dấu chấm traversal kể cả dạng mã hóa `%2e` trước khi `new URL` gộp đường dẫn), ép `redirect: 'error'`, bắt buộc `X-CSRF-Token` theo allowlist method an toàn `GET/HEAD/OPTIONS`, không tự gắn `Content-Type` khi gửi `FormData`, trả `null` với `204`, và làm sạch thông điệp lỗi (không phản chiếu chuỗi máy chủ ở `401`/`5xx`, cắt `<= 240` ký tự cho `403`/`409`/`413`/`422`).
3. **Tái cấu trúc `frontend/reviewAdapter.js`:**
   - Xóa lớp HTTP trùng lặp và ủy quyền toàn bộ sang `apiRequest` của `apiClient.js`; re-export toàn bộ 5 lớp lỗi, `readCsrfToken`, `resolveApiMode`, `getApiMode`, `isMockMode` và giữ alias `getAdapterMode`/`isMockAdapterMode`.
   - Thêm `assertSafeDocId`, `fromBackendDocumentStatus`, `normalizeQueueDocument` (map đầy đủ `PENDING_INTAKE`/`ANALYZED`/`REDACTED`/`REJECTED`, `title`, `pageCount`, `created_at`, `file_size_bytes`), bảo vệ `listReviewDocuments` trước `204 null`, và thêm `uploadReviewDocument(file)`.
4. **Cập nhật `frontend/App.jsx`, `frontend/Queue.jsx` & `frontend/playwright.config.js`:**
   - `App.jsx`: trì hoãn `init()` cho tới khi vào workspace view (`Object.hasOwn(screens, view)`), khởi tạo `documents` theo `isMockMode()`, đồng bộ `setDocuments(list)` trong chế độ `api`, bổ sung `authExpiredRef` + xóa sạch toàn bộ state khi gặp `401` (bao gồm `docList`, `documents`, `activeDocId`, `message`), khóa `#view-queue` và `#view-policy` sau `!authExpired`.
   - `Queue.jsx`: bảo vệ `Badge` trước trạng thái lạ, khóa nút/hàm `retry(doc)` cục bộ phía sau `isMockMode`, đồng bộ giới hạn tệp lên `25 MB`, chặn gửi song song bằng `uploadingRef`, bổ sung nhánh `uploadReviewDocument(file)` với banner lỗi `#queueUploadErrorBanner` và nút `#retryUploadBtn`.
   - `playwright.config.js`: ghim `VITE_API_MODE: 'mock'` và `VITE_REVIEW_ADAPTER_MODE: 'mock'` cho `webServer` khi chạy bộ mock E2E trên cổng `4175`.

## Kết quả kiểm chứng

- `Select-String -Path frontend\*.js,frontend\*.jsx,frontend\login\*.jsx -Pattern "fetch\("`: chỉ khớp duy nhất ở `frontend\apiClient.js:167`.
- Node ESM unit test (bao gồm `module.registerHooks` cho nhánh `api` của `reviewAdapter.js` & `uploadReviewDocument`): **NODE_UNIT_TESTS_PASSED** (đã phát hiện và khắc phục lỗi WHATWG `URL` tự gộp `/%2e%2e/` trong `isSafeApiPath` trước khi kiểm tra dot-segment).
- Vite builds: cả `VITE_API_MODE='mock'`, `VITE_API_MODE='api'`, và build production mặc định đều thoát mã `0`; `NGUYỄN VĂN AN` không nằm trong `index-*.js` và `sampleDocuments-*.js` được tách chunk riêng.
- Playwright mock E2E (`PLAYWRIGHT_CHANNEL='chrome'`, `--workers=1`): **38/38 passed** trên `desktop` và `mobile`; kiểm tra cổng `4175` sau khi chạy sạch (`No output`).

## Bước tiếp theo (Đợt 2)

- Tạo `frontend/playwright.api.config.js` (cổng `4176`, build `dist-api/`, `VITE_API_MODE=api`), thêm `testIgnore` vào `playwright.config.js`, thêm script `"test:e2e:api"` vào `frontend/package.json`, và viết `frontend/tests/api-errors.spec.js` cho cả 5 mã lỗi `401 / 403 / 409 / 413 / 422`.
