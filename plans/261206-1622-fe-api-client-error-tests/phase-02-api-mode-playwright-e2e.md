---
title: "Giai đoạn 2: Cấu hình Playwright API mode & Bộ test lỗi HTTP"
phase: 2
status: completed
depends_on: [phase-01]
created: 2026-12-06
---

# Giai đoạn 2: Cấu hình Playwright chế độ `api` & Bộ kiểm thử lỗi HTTP (`401/403/409/413/422`)

## Mục tiêu
Chạy kiểm thử trình duyệt thật trên bản build `VITE_API_MODE=api` qua cổng preview riêng (`4176`) dùng `page.route()`, bảo đảm giao diện Studio & Queue xử lý chính xác và có khả năng phục hồi khi gặp tất cả 5 mã lỗi HTTP `401 / 403 / 409 / 413 / 422` trên cả `desktop` (`1440×900`) và `mobile` (`390×844`) — mà vẫn giữ bộ `test:e2e` mặc định (`mock`, `38/38`) tách biệt hoàn toàn.

## Tệp cần tạo / sửa

1. **[CẬP NHẬT] `frontend/playwright.config.js`** <!-- Updated: Red Team Review - Pin mock env for default E2E -->
   - Bổ sung `testIgnore: '**/api-errors.spec.js'` và ghim `webServer.env: { ...process.env, VITE_API_MODE: 'mock', VITE_REVIEW_ADAPTER_MODE: 'mock' }` để `npm run test:e2e` (cổng `4175`) luôn chạy chế độ `mock` ổn định ngay cả khi biến môi trường bên ngoài đặt `VITE_API_MODE=api` hoặc `PROD=true`.

2. **[TẠO MỚI] `frontend/playwright.api.config.js` & [CẬP NHẬT] `frontend/.gitignore`** <!-- Updated: Red Team Review - Isolate dist-api outDir -->
   - Dùng cổng riêng **`4176`** (`const port = 4176`) và thư mục build riêng **`dist-api`** (thêm `dist-api/` vào `frontend/.gitignore`) để không bao giờ đè hoặc xung đột `frontend/dist` của bộ `mock`.
   - Đặt `testDir: './tests'`, `testMatch: '**/api-errors.spec.js'`.
   - Giữ cấu hình `use` (`baseURL: http://127.0.0.1:4176`, `channel: process.env.PLAYWRIGHT_CHANNEL || undefined`, `trace: 'retain-on-failure'`) và 2 project `desktop` (`1440×900`) + `mobile` (`390×844`, `hasTouch: true, isMobile: true`).
   - Cấu hình `webServer`:
     ```js
     webServer: {
       command: `npm exec -- vite build --outDir dist-api && npm exec -- vite preview --outDir dist-api --host 127.0.0.1 --port ${port} --strictPort`,
       url: `http://127.0.0.1:${port}`,
       reuseExistingServer: false,
       env: {
         ...process.env,
         VITE_API_MODE: 'api',
       },
     }
     ```

3. **[CẬP NHẬT] `frontend/package.json`**
   - Thêm script `"test:e2e:api": "playwright test -c playwright.api.config.js"` (không thêm bất kỳ dependency mới nào).

4. **[TẠO MỚI] `frontend/tests/api-errors.spec.js`** <!-- Updated: Red Team Review - Fix auto-PATCH fixture, [data-nav], CSRF header assertions, visible filters & Scenario 5 lifecycle -->
   - Mọi fixture `GET /review` giả lập (cả bản ban đầu `revision_no: 1` lẫn bản tải lại `revision_no: 2`) **bắt buộc có `reviewed_pages: { "1": true }` và `preview_url` dạng PNG hợp lệ (`data:image/png;base64,...` 1×1)** để `markPageViewed` không tự bắn `PATCH` ngay lúc mount/reload và không phát sinh `404 console.error` từ ảnh.
   - Đính kèm theo dõi `pageerror` (`expect(pageErrors).toEqual([])`) và `console.error` ngoài danh sách lỗi HTTP cố tình giả lập.
   - Kiểm thử đầy đủ **5 kịch bản lỗi HTTP** trên bản build `VITE_API_MODE=api`:
     1. **`401 Unauthorized` xóa toàn bộ PII state (Studio, Queue, DLP, Policy) và hiện biểu ngữ đăng nhập lại:** <!-- Updated: Validation Session 1 - Verify 401 hides Queue & PENDING_INTAKE badge mapping -->
        - Giả lập `GET /api/v1/documents` + `GET /api/v1/documents/doc-api-1/review` (có `reviewed_pages: { "1": true }`), đặt cookie `csrf_token=test-csrf`.
        - Mở `/#studio` (thấy `#pageIndicator`), bấm `#hideField` với `PATCH /api/v1/documents/doc-api-1/review` trả `401`.
        - Xác nhận `#authExpiredBanner` hiển thị với link `a[href="/login/"]`, vùng dữ liệu Studio đã bị dọn khỏi DOM (`#studioSvg` biến mất); lần lượt bấm `[data-nav="queue"]`, `[data-nav="dlp"]`, `[data-nav="policy"]` và xác nhận `#view-queue`, `#view-dlp`, `#view-policy` đều **không** hiển thị.
     2. **`403 Forbidden` (cả thiếu CSRF fail-closed lẫn HTTP `403` từ server + kiểm `X-CSRF-Token`):**
        - *Nhánh thiếu cookie `csrf_token`:* ghi đếm số request `PATCH`, bấm `#hideField` → xác nhận `patchCallCount === 0` (client tự chặn trước khi gọi mạng) và `#studioErrorBanner` hiển thị thông báo CSRF.
        - *Nhánh server trả `403`:* có `csrf_token=test-csrf`, nhưng `PATCH` trả `403 { message: "Không có quyền chỉnh sửa." }` → xác nhận header `request.headers()['x-csrf-token'] === 'test-csrf'` và `#studioErrorBanner` hiển thị đúng thông điệp từ server.
     3. **`409 Conflict` & phục hồi tải lại phiên bản mới nhất:**
        - `PATCH /review` trả `409` → xác nhận `#studioErrorBanner` và nút `#reloadLatestBtn` hiển thị.
        - Cập nhật `GET /review` trả `revision_no: 2` (với `reviewed_pages: { "1": true }`), bấm `#reloadLatestBtn` → xác nhận biểu ngữ lỗi biến mất và Studio cập nhật lên `Phiên bản nháp #2`.
     4. **`413 Payload Too Large` khi tải PDF lên ở Queue & thử lại thành công:**
        - Mở `/#queue` (với `GET /api/v1/documents` trả `[]` và có `csrf_token=test-csrf`, xác nhận không nạp `initialDocuments` mẫu tĩnh).
        - Bắn `POST /api/v1/documents` lần 1 trả `413 { message: "Tệp PDF vượt quá 25 MB." }` → upload tệp `.pdf` nhỏ qua `#pdfUploadInput` → xác nhận `request.headers()['x-csrf-token'] === 'test-csrf'`, `#queueUploadErrorBanner` hiển thị thông điệp server và `#retryUploadBtn` khả dụng.
        - Đổi route `POST /api/v1/documents` lần 2 trả `201` (`DocumentUploadResponse` với `status: "PENDING_INTAKE"`) → bấm `#retryUploadBtn` → xác nhận `#queueUploadErrorBanner` biến mất, dùng `.filter({ visible: true })` kiểm tên tệp và nhãn `"Đang chạy OCR"` hiển thị đúng trên cả `desktop` lẫn `mobile`.
     5. **`422 Unprocessable Entity` ở cả Queue lẫn Studio:**
        - Đăng ký trước **cả** `GET /api/v1/documents` (trả `[doc-api-1]`) và `GET /api/v1/documents/doc-api-1/review` (có `reviewed_pages: { "1": true }`) trước khi mở `/#queue`.
        - Trong Queue: `POST /api/v1/documents` trả `422 { message: "Tệp không đúng cấu trúc PDF." }` → `#queueUploadErrorBanner` hiển thị thông điệp lỗi kèm `#retryUploadBtn`.
        - Bấm `[data-nav="studio"]` (dùng dữ liệu `doc-api-1` đã init): `PATCH /review` trả `422 { message: "Tọa độ vùng vượt kích thước trang." }` → `#studioErrorBanner` hiển thị thông điệp lỗi và giao diện không crash.

## Kiểm chứng giai đoạn 2

1. **Chạy toàn bộ bộ mock hiện tại (`test:e2e`, cổng `4175`, `BypassSandbox: true`):**
   - `$env:PLAYWRIGHT_CHANNEL = 'chrome'; npm --prefix frontend run test:e2e -- --workers=1`
   - Kết quả kỳ vọng: **38/38 ca đạt** (`19 desktop` + `19 mobile`, `0` lỗi, `0` skip).
2. **Chạy bộ test lỗi HTTP chế độ `api` (`test:e2e:api`, cổng `4176`, `BypassSandbox: true`):**
   - `$env:PLAYWRIGHT_CHANNEL = 'chrome'; npm --prefix frontend run test:e2e:api -- --workers=1`
   - Kết quả kỳ vọng: **10/10 ca đạt** (`5 desktop` + `5 mobile`, `0` lỗi, `0` skip, `0 pageerror`).
3. **Kiểm tra dọn dẹp tài nguyên & phạm vi thay đổi (sandboxed):**
   - `Get-NetTCPConnection -LocalPort 4175,4176 -ErrorAction SilentlyContinue` trả về rỗng.
   - `git status -s` chỉ có thay đổi trong `frontend/` (và `plans/` nếu ghi nhật ký), 0 thay đổi ở `.github/workflows/ci.yml`.
