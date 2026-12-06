# Nhật ký kỹ thuật: Hoàn thành Đợt 2 — Bảng kiểm duyệt 6 nhóm, cổng khóa duyệt & lớp nối dữ liệu

- **Ngày:** 2026-12-06
- **Nhánh:** `main` (`f51bdb2`)
- **Kế hoạch liên quan:** [plan.md](../261204-1641-studio-viewer-review-upgrade/plan.md) · [phase-02-inspector-lock-gate-adapter.md](../261204-1641-studio-viewer-review-upgrade/phase-02-inspector-lock-gate-adapter.md)

## Thay đổi đã thực hiện (100% trong `frontend/`)

1. **Phân loại 6 nhóm chuẩn & điểm tham khảo ([frontend/taxonomy.js](../../frontend/taxonomy.js), [frontend/regionHelpers.js](../../frontend/regionHelpers.js)):**
   - Khai báo đủ 6 nhóm (`PERSON`, `EMAIL`, `PHONE`, `ADDRESS`, `DATE`, `ID_NUMBER`) + `MANUAL`, nhãn tiếng Việt, màu đánh dấu, giải thích nguồn (`AI`, `Luật`, `AI + Luật`, `Thủ công`) và định dạng điểm tham khảo không chứa `%`.
2. **Lớp chuyển đổi dữ liệu mỏng ([frontend/reviewAdapter.js](../../frontend/reviewAdapter.js)):**
   - Tách toàn bộ giao tiếp dữ liệu qua 1 tệp duy nhất (`listReviewDocuments`, `loadReviewDocument`, `saveReviewDecisions`, `lockReviewRevision`, `retryFailedPage` đều là `async`), nạp động `sampleDocuments.js` chỉ khi chạy chế độ `mock`, kiểm tra tọa độ chặt chẽ trước khi lưu, chuyển trạng thái `SUPERSEDED` khi sửa sau khi khóa, kèm khung `http` đọc cookie `csrf_token` và chuẩn hóa lỗi `401`/`403`/`409`/`422`.
3. **Bảng kiểm duyệt, cảnh báo & cổng khóa ([frontend/EntitySidebar.jsx](../../frontend/EntitySidebar.jsx), [frontend/PageViewerCanvas.jsx](../../frontend/PageViewerCanvas.jsx), [frontend/Studio.jsx](../../frontend/Studio.jsx), [frontend/App.jsx](../../frontend/App.jsx), [frontend/Dlp.jsx](../../frontend/Dlp.jsx), [frontend/studio.css](../../frontend/studio.css)):**
   - Lọc và duyệt hàng loạt theo 6 nhóm (khóa nút *Giữ nguyên cả nhóm* ở `Tất cả`, có hộp thoại xác nhận khi tác động nhiều trang/trang đã xác nhận, tự động reset dấu xác nhận các trang bị thay đổi — đã phát hiện và sửa bug tính `invalidateChangedPages` bên trong `enqueueMutation` của `App.jsx`).
   - Bổ sung biểu ngữ cảnh báo trang lỗi (`FAILED` + nút *Thử lại phân tích trang*), lớp chữ OCR ẩn không đáng tin, nhắc kiểm tra chữ viết tay, ô xác nhận trực quan từng trang, cổng khóa `#lockRevisionBtn` (chặn khi còn `pending > 0`, trang chưa xác nhận hoặc `FAILED`), xử lý `401` xóa sạch PII state, `409` tải lại phiên bản mới, và khóa tải ở `Dlp.jsx` khi chưa `LOCKED` hoặc đã `SUPERSEDED` (xuất JSON không chứa `text` PII hay `conf`).

## Bằng chứng kiểm thử

- Kiểm tra tĩnh (`Select-String`): `0` lời gọi `fetch(` và `0` import `sampleDocuments` bên ngoài `reviewAdapter.js`.
- Node ESM unit tests (`taxonomy.js` + `reviewAdapter.js`): **PASS** (`PHASE2_UNIT_CHECKS_OK`).
- `npm --prefix frontend run build`: **0 lỗi** (`820ms`, tách riêng `sampleDocuments` thành chunk nạp động `9.49 kB`).
- `$env:PLAYWRIGHT_CHANNEL = 'chrome'; npm --prefix frontend run test:e2e -- --workers=1`: **30/30 passed** (`1.6m`) trên cả `desktop` (`1440×900`) và `mobile` (`390×844`, `hasTouch: true`).

## Bước tiếp theo

Khi nhóm backend hoàn tất các route `/api/v1/documents/...` kèm `expected_revision_no`, `reviewed_pages`, `page_number` và cookie `csrf_token`, chỉ cần cấu hình `VITE_REVIEW_ADAPTER_MODE=http` cùng proxy `/api` trong `frontend/vite.config.js` và khớp tên trường JSON trong `frontend/reviewAdapter.js`.
