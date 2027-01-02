---
phase: 2
title: "Bổ sung Playwright E2E & Chạy 5 Cổng Kiểm Chứng"
status: completed
priority: P1
effort: "1.25h"
dependencies: [1]
---

# Phase 2: Bổ sung Playwright E2E & Chạy 5 Cổng Kiểm Chứng

## Goal

Sửa assertion `#dlpErrorBanner` ở ca cross-doc DLP isolation khớp với cơ chế ẩn lỗi 5xx của `apiClient.js`, tách riêng từng block `test(...)` Playwright API E2E bao phủ đầy đủ các tình huống hồi quy mới từ Phase 1 trong `frontend/tests/api-errors.spec.js`, và xác minh 5/5 cổng kiểm chứng CI local đều pass với `0` flake và `0` secret leak.

## Files to Modify

- Modify: `frontend/tests/api-errors.spec.js` (`:1823-1829` và thêm các block `test(...)` mới ở cuối file)

## Tasks & Steps

1. **Sửa timing & nội dung assertion ở ca Cross-document DLP isolation (`frontend/tests/api-errors.spec.js:1823-1829`):** <!-- Red Team 2026-12-21: F2 -->
   - Sau khi bấm `[data-nav="dlp"]` cho `doc-iso-b`, chờ `await expect(page.locator('#dlpErrorBanner')).toContainText('Yêu cầu API thất bại (500).')` và kiểm tra `await expect(page.locator('#dlpErrorBanner')).not.toContainText('Transient error')` (bảo toàn bất biến ẩn body 5xx tại `apiClient.js:248, 295`) trước hai dòng assert `#dlpExportMeta` count `0` và `#downloadExportBtn` disabled.

2. **Thêm Test A — Hội tụ job terminal `CANCELLED`:**
   - Mock tài liệu đang `PENDING_INTAKE` có `/jobs` trả `RUNNING` ở poll #1, chuyển `CANCELLED` ở poll #2 (và `/documents` cập nhật trạng thái tương ứng khi được gọi lại).
   - Xác nhận Queue cập nhật lại trạng thái và polling dừng hẳn sau khi nhận `CANCELLED` (đợi `4200ms` xác nhận số lần gọi `/jobs` không tăng thêm).

3. **Tách Test B1, B2 & B3 — Phục hồi sau `/documents` `503`, bảo vệ async race & chống poll chồng:** <!-- Updated: Review Revision 2026-12-21 - add Test B3 overlapping poll & non-deadlock check -->
   - **Test B1 (`/documents` 503 recovery + flush Studio/DLP refresh):** Tách thành `test(...)` độc lập; cho `/jobs` chuyển `RUNNING` → `SUCCEEDED`, lần gọi `GET /api/v1/documents` ngay sau `SUCCEEDED` trả `503` (`INTERNAL_ERROR`), và vòng poll kế tiếp trả `200` (`ANALYZED`). Xác nhận Queue tự chuyển `'Chờ duyệt'` không cần reload, các refresh đang chờ (`fetchAndActivateDoc` / `refreshDlpState`) chạy bù sau khi `/documents` phục hồi, rồi polling mới dừng hẳn.
   - **Test B2 (Switch doc & concurrent delete guard):** Tách thành `test(...)` độc lập; kiểm chứng hai nhánh bảo vệ của Important #3: (i) khi chuyển từ Doc A sang Doc B trong lúc `GET /api/v1/documents` của vòng poll đang in-flight (trì hoãn `300-600ms`), Doc B không bị `fetchAndActivateDoc` reload đè lên; (ii) khi user xóa một doc trong lúc `GET /api/v1/documents` trả snapshot cũ còn chứa doc đó (hoặc `/jobs` trả về muộn), doc vừa xóa không bị hồi sinh trên Queue hay trong `jobsByDoc`.
   - **Test B3 (Overlapping poll protection & non-deadlock across `trackedPollKey` re-run):** Tách thành `test(...)` độc lập chứng minh cơ chế `pollInFlightRef`:
     - Giữ request `GET /api/v1/documents/doc-a/jobs` ở Poll #1 lâu hơn một chu kỳ polling (`~4200ms` qua Promise hoãn) và đếm `inFlightPolls` / `maxConcurrentPolls`.
     - Trong lúc Poll #1 đang in-flight (~`1000ms`), kích hoạt thay đổi `trackedPollKey` (ví dụ upload hoặc xóa một tài liệu thứ hai) để React hủy Effect #1 và chạy Effect #2.
     - Chờ qua mốc `3500ms` để timer của Effect #2 kịp kích hoạt trong lúc Poll #1 vẫn đang treo và assert `maxConcurrentPolls === 1` (không bao giờ có 2 poll chạy song song).
     - Giải phóng Poll #1 trả về `RUNNING`, sau đó xác nhận Poll #2 vẫn tiếp tục bắn ở chu kỳ `3500ms` kế tiếp trả `SUCCEEDED` và Queue chuyển `'Chờ duyệt'` (chứng minh chuỗi timer không bị deadlock).

4. **Tách Test C1, C2 & C3 — `retryFailedPage` trên `#retryFailedPageBtn` ở API mode:** <!-- Updated: Review Revision 2026-12-21 - add Test C3 fast-finishing retry & Test C2 polling-stop assertion -->
   - **Test C1 (`401 AuthError`):** Tách thành `test(...)` độc lập; mở tài liệu có trang `FAILED` trong Studio, bấm `#retryFailedPageBtn` (`Studio.jsx:746` → `retryPage`) mà `GET /api/v1/documents/{id}/jobs` ngay sau `retryFailedPage` trả `401`; xác nhận hiện auth-expired banner và dữ liệu PII/tài liệu bị xóa sạch khỏi DOM.
   - **Test C2 (`503` tạm + lịch sử `/jobs` backend → phục hồi & dừng polling):** Tách thành `test(...)` độc lập; mở tài liệu có trang `FAILED` trong Studio, bấm `#retryFailedPageBtn` khi `GET /jobs` đầu tiên trả `503`, sau đó Poll #1 trả lịch sử backend gồm `[job-retry: RUNNING, job-initial: SUCCEEDED]` (khớp `app/api/routes/documents.py:309-318`) — xác nhận Studio **không** reload sớm khi `job-retry` còn `RUNNING` — Poll #2 trả `[job-retry: SUCCEEDED, job-initial: SUCCEEDED]` tự động làm mới Studio hoàn tất, và đợi thêm `4200ms` xác nhận số lần gọi `/jobs` **không** tăng thêm (chứng minh `removePendingRetryPollDocIds` đã dừng polling hẳn).
   - **Test C3 (Retry job hoàn thành quá nhanh ngay ở lần `GET /jobs` đầu tiên):** Tách thành `test(...)` độc lập; mở tài liệu có trang `FAILED` trong Studio, bấm `#retryFailedPageBtn` khi `GET /api/v1/documents/{id}/jobs` đầu tiên ngay sau `retryFailedPage` đã trả về terminal `[job-retry: SUCCEEDED, job-initial: SUCCEEDED]`; xác nhận Studio gọi ngay `/documents` và `/review` (xóa trạng thái trang `FAILED`) mà không chờ `3500ms`, đồng thời đợi `4200ms` xác nhận polling không tự chạy tiếp.

5. **Thêm Test D — Đổi sang Doc B trong lúc `init()` đang tải chậm vẫn bật auto-refresh DLP (không nháy empty-state):** <!-- Red Team 2026-12-21: F8 -->
   - Trên `#queue`, trì hoãn cả `GET /api/v1/documents/doc-init-a/review` lẫn giữ `GET /api/v1/documents/doc-init-b/review` sau một Promise cổng; bấm link mở `doc-init-b` theo selector đa viewport `#view-queue tr, #view-queue article.mobile-file` lọc `hasText: 'doc-init-b.pdf'` + `visible: true` rồi `.locator('a[data-open="studio"]').click()` trước lúc `doc-init-a` tải xong.
   - Trong lúc `doc-init-b/review` đang bị giữ, xác nhận `#view-studio` giữ `aria-busy="true"`, hiển thị `'Đang tải hồ sơ kiểm duyệt...'` và **không** nháy `'Chưa có hồ sơ nào cần kiểm duyệt.'`; sau đó giải phóng `doc-init-b/review` và mở `#dlp`.
   - Xác nhận `GET /api/v1/documents/doc-init-b/exports` và `/verification` được tự động gọi và hiển thị dữ liệu của Doc B (chứng minh `docsLoaded` không bị kẹt `false`).

6. **Chạy đủ 5 cổng kiểm chứng CI local và ghi lại số liệu thực tế:**
   - Chạy lần lượt 5 lệnh kiểm chứng ở mục Verification bên dưới, ghi nhận chính xác số test pass ở từng suite để cập nhật sang Phase 3 và body PR #60.

## Todo

- [x] Sửa `#dlpErrorBanner` assertion (`'Yêu cầu API thất bại (500).'` + `not.toContainText('Transient error')`) ở `Cross-document DLP isolation` (`api-errors.spec.js:1823-1829`).
- [x] Thêm các `test(...)` độc lập cho Test A (`CANCELLED`), Test B1 (`/documents` 503 recovery), Test B2 (doc-switch/delete race), Test B3 (chống poll chồng >3.5s & không deadlock), Test C1 (`#retryFailedPageBtn` 401), Test C2 (`#retryFailedPageBtn` 503 + lịch sử `/jobs` + dừng poll), Test C3 (retry hoàn thành ngay lần `GET /jobs` đầu tiên), và Test D (`init()` đổi doc sớm + gated empty-state check).
- [x] Chạy pass `test:unit`, `build`, `test:e2e -- --workers=1`, `test:e2e:api -- --workers=1`, và `check_secrets.py`.

## Verification

```powershell
$pm = "C:\Users\PC\Documents\Final Project\pii-masking"
npm --prefix "$pm\frontend" run test:unit
npm --prefix "$pm\frontend" run build
npm --prefix "$pm\frontend" run test:e2e -- --workers=1
npm --prefix "$pm\frontend" run test:e2e:api -- --workers=1
python "$pm\scripts\check_secrets.py" --path "$pm"
```

## Success Criteria

- 5/5 lệnh kiểm chứng thoát mã `0`, không còn test flake trên cả `desktop` và `mobile` trong Playwright.
- Mọi ca mới (8 block `test(...)` độc lập: Test A, Test B1, Test B2, Test B3, Test C1, Test C2, Test C3, Test D) chạy độc lập dưới 30s và pass ổn định.
- `python scripts/check_secrets.py --path .` báo `0` issues.

## Risks

- **Rủi ro:** Các test có timer chờ vòng poll 3.5s (`test:e2e:api`) nếu trì hoãn quá lâu có thể chạm timeout mặc định 30s trên emulator mobile.
- **Giảm thiểu:** Tách sẵn thành 8 `test(...)` độc lập (mỗi test tối đa 2–3 vòng poll ~8–16s), chỉ giữ độ trễ >3.5s (`~4200ms`) riêng trong Test B3 để chứng minh `maxConcurrentPolls === 1`, và chỉ dùng `waitForTimeout(4200)` ở nơi cần chứng minh polling đã dừng.
