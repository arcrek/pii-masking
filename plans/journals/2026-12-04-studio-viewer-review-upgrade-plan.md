# Nhật ký kỹ thuật: Lập kế hoạch nâng cấp Studio kiểm duyệt PII (2 đợt trong frontend)

- **Ngày:** 2026-12-04
- **Nhánh:** `main` (`f51bdb2`)
- **Tác vụ:** Tư vấn định hướng frontend sau các PR #16–#23 và lập kế hoạch triển khai chi tiết gồm 2 đợt an toàn trong `frontend/`.

## Tóm tắt bối cảnh & quyết định

1. **Khảo sát trạng thái `main`:** Các phần lõi phía sau đã có contract 6 nhóm PII (`app/contracts/pii_taxonomy.py`), chuẩn tọa độ và trang (`app/contracts/document_ir.py`), bộ phân loại trang (`app/ocr/classifier.py`), bộ kết hợp AI + Luật (`app/ml_service/hybrid.py`) và 40 bộ PDF chuẩn (`evaluation/gold_suite/`), nhưng **chưa có máy chủ API thật**. Toàn bộ 40 tài liệu mẫu hiện đều là 1 trang có PII, và môi trường Python mặc định trên máy chưa cài `pymupdf`.
2. **Quyết định phạm vi đã chốt cùng người dùng:**
   - Gói gọn 100% thay đổi trong `frontend/` (không sửa backend, không cài `pdfjs-dist`, không tái cấu trúc cây thư mục sang `frontend/src/*`).
   - Chia làm **2 đợt nhỏ**:
     - **Đợt 1:** Dựng 3 bộ hồ sơ mẫu gọn từ `evaluation/gold_suite/` (ghép thêm trang 0 PII thành hồ sơ 3 trang, kèm trang xoay 90° và trang hỗn hợp), nâng cấp khung xem ảnh nhiều trang `PageViewerCanvas.jsx` (zoom `50%–300%`, xoay `0°/90°/180°/270°`, multi-rect, vẽ/di chuyển/resize/xóa vùng thủ công).
     - **Đợt 2:** Nâng cấp bảng kiểm duyệt `EntitySidebar.jsx` & `taxonomy.js` (6 nhóm chuẩn, điểm tham khảo chưa chuẩn hóa xác suất, nguồn AI/Luật/Hybrid, cảnh báo chất lượng/chữ ẩn/chữ viết tay, xác nhận trực quan từng trang khóa nút `#lockRevisionBtn`), và tách dữ liệu qua đúng 1 tệp `reviewAdapter.js`.

## Tài liệu kế hoạch đã tạo

- Tổng quan kế hoạch: [plan.md](../261204-1641-studio-viewer-review-upgrade/plan.md)
- Chi tiết Đợt 1: [phase-01-viewer-geometry-fixtures.md](../261204-1641-studio-viewer-review-upgrade/phase-01-viewer-geometry-fixtures.md)
- Chi tiết Đợt 2: [phase-02-inspector-lock-gate-adapter.md](../261204-1641-studio-viewer-review-upgrade/phase-02-inspector-lock-gate-adapter.md)

## Bước tiếp theo

Chờ người dùng xác nhận thực thi (`/akk-implement plans/261204-1641-studio-viewer-review-upgrade/plan.md`), kiểm định/rà soát kế hoạch, hoặc điều chỉnh yêu cầu trước khi chỉnh sửa mã nguồn.
