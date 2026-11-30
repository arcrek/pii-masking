# PII Shield Studio

Chạy `npm ci` rồi `npm run dev` trong thư mục `frontend` và mở địa chỉ Vite in ra. Dùng `npm run build` để tạo bản build.

- `/` mở trang giới thiệu. Chọn **Mở ứng dụng** để vào hàng đợi tài liệu.
- `/#studio` mở hợp đồng mẫu để thử che thông tin. Thanh điều hướng trong ứng dụng dẫn tới hàng đợi, kiểm định DLP và chính sách PII.
- `/login/` mở bản xem trước đăng nhập. Dịch vụ xác thực chưa được kết nối.

Trong hợp đồng mẫu, chọn **Bản gốc** hoặc **Đã ẩn** để so sánh tên và email trước và sau khi thay bằng nhãn. Khi bật **Chuyển động**, rê chuột trên tờ giấy để thử độ nghiêng, rồi rê sang nền ngà hoặc phần nền xanh quanh tờ giấy để thấy hoa văn cố định bên dưới. Người xem có thể tắt hiệu ứng ở đầu trang hoặc bật chế độ giảm chuyển động của hệ điều hành.

- [Tuần 1](../tuan1.md) — Khởi tạo khung frontend. Khi tích hợp PDF.js, dùng cùng viewport để render canvas và căn lớp overlay. Giữ tọa độ vùng theo hợp đồng CORE-02. Trước khi triển khai, kiểm tra phép đổi tọa độ trên trang xoay, vùng crop và thực thể nhiều dòng.
- [Tuần 2](../tuan2.md) — Dựng layout và form đăng nhập. Khi chốt CORE-03, FE cần mã lỗi ổn định, trạng thái tác vụ theo từng trang và điều kiện xuất kết quả rõ ràng. FE-01 sẽ kết nối xác thực khi BE-01 và BE-02 sẵn sàng.
