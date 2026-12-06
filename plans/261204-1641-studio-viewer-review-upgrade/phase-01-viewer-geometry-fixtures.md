---
phase: 1
title: "Đợt 1: Khung xem ảnh nhiều trang chuẩn tọa độ & bộ mẫu"
status: completed
priority: P1
effort: "1-1.5d"
dependencies: []
---

# Đợt 1: Khung xem ảnh nhiều trang chuẩn tọa độ & bộ mẫu

## Mục tiêu

Thay thế trang hợp đồng vẽ cứng bằng vector (`595×520`) trong [frontend/ContractPage.jsx](../../frontend/ContractPage.jsx) bằng khung xem tài liệu dựa trên ảnh trang thật [frontend/PageViewerCanvas.jsx](../../frontend/PageViewerCanvas.jsx). Khung xem mới hỗ trợ tài liệu nhiều trang, kích thước trang thực (`visualWidth × visualHeight`), phóng to/thu nhỏ (`50%–300%`), xoay góc nhìn chỉ để hiển thị (`0°/90°/180°/270°`), vùng che gồm nhiều khung chữ nhật cho thực thể nhiều dòng (`visualRects[]`), và thao tác vẽ mới / di chuyển / chỉnh kích thước / xóa vùng khoanh tay luôn khớp tọa độ nhờ `getScreenCTM().inverse()`.

## Ngữ cảnh & tái sử dụng

- Cấu trúc dữ liệu trang và vùng chuẩn đã được chốt trong [app/contracts/document_ir.py](../../app/contracts/document_ir.py) (`PageIR`, `RegionPayload`, hệ tọa độ `visual_width × visual_height` gốc trên-trái).
- Danh mục ánh xạ nhãn về 6 nhóm chuẩn (`PERSON`, `EMAIL`, `PHONE`, `ADDRESS`, `DATE`, `ID_NUMBER`) và danh sách nhãn loại trừ (`AGE`, `GENDER`, `SEX`, `TITLE`, ...) nằm tại [app/contracts/pii_taxonomy.py](../../app/contracts/pii_taxonomy.py).
- Trang giới thiệu [frontend/Landing.jsx](../../frontend/Landing.jsx) không import `ContractPage.jsx` (chỉ có [frontend/Studio.jsx](../../frontend/Studio.jsx) dùng).
- Kho mẫu [evaluation/gold_suite/](../../evaluation/gold_suite/manifest.json) hiện có 40 tài liệu 1 trang (đã kiểm tra thực tế có `GOLD-NATIVE-VN-01`, `GOLD-HANDWRITING-VN-01`, `GOLD-ROTATED-90-VN-01`, `GOLD-MIXED-VN-01`, đều dùng hệ tọa độ `visual_cropbox_top_left`).

## Thiết kế bộ dữ liệu mẫu gọn (100% trong `frontend/`)

<!-- Red-Team Fix: Finding 7, 8, 13 -->
Tạo 4 bộ hồ sơ mẫu gọn lưu tại `frontend/assets/samples/` và `frontend/sampleDocuments.js`:

1. **`sample-multipage-vn` (Hồ sơ mẫu nhiều trang — 3 trang, ghép trong fixture frontend):**
   - **Trang 1 (văn bản thường):** trích từ `GOLD-NATIVE-VN-01` (`595.3 × 841.9 pt`), lọc bỏ các nhãn loại trừ (`AGE`, `GENDER`, `SEX`, `TITLE`) và **loại bỏ các khung phụ do trùng chuỗi chéo nhóm** (như khung thứ 2 của `SURNAME` đè lên `STREET`, hay `BUILDINGNUM` đè lên số thẻ/bằng lái ở các file mẫu). Đồng thời ghép một vùng **Địa chỉ nhiều dòng thật** (gồm dòng địa chỉ + dòng mã bưu chính) để kiểm thử `visualRects[]`, và bổ sung đủ dữ liệu văn bản in cho 6 nhóm chuẩn (kèm `DATE`, `PHONE` từ bản in chuẩn), ảnh `frontend/assets/samples/native-p1.png`.
   - **Trang 2 (chữ viết tay):** trích từ `GOLD-HANDWRITING-VN-01` (`595.3 × 841.9 pt`) với **`regions: []` (0 gợi ý tự động)** kèm cảnh báo nhắc kiểm tra chữ viết tay — giữ đúng nguyên tắc bảo mật rằng chữ viết tay/chữ ký không bao giờ do máy tự nhận diện mà phải khoanh tay thủ công, ảnh `frontend/assets/samples/handwriting-p2.png`.
   - **Trang 3 (trang sạch không có PII):** tạo 1 ảnh PNG nền giấy/văn bản mẫu sạch (`595.3 × 841.9 pt`) tại `frontend/assets/samples/blank-p3.png` với `regions: []` để kiểm thử tình huống trang 0 mục nhạy cảm vẫn phải xem và xác nhận trực quan, đồng thời kiểm thử trạng thái không có vùng đang chọn.
2. **`rotated-90-vn` (Hồ sơ trang xoay 90° — 1 trang):**
   - Trích từ `GOLD-ROTATED-90-VN-01` (`rotationDeg: 90`, `visualWidth: 841.9`, `visualHeight: 595.3 pt`, đã loại bỏ khung trùng chéo nhóm và tạo vùng nhiều dòng sạch), ảnh `frontend/assets/samples/rotated-90.png`.
3. **`mixed-stamped-vn` (Hồ sơ trang hỗn hợp có con dấu — 1 trang):**
   - Trích từ `GOLD-MIXED-VN-01` (`595.3 × 841.9 pt`, `classification: "MIXED"`, đã loại bỏ khung trùng chéo nhóm, gắn cờ minh họa `hasUntrustedOcrLayer: true` để Đợt 2 hiển thị cảnh báo lớp chữ ẩn), ảnh `frontend/assets/samples/mixed-vn.png`.
4. **`failed-page-vn` (Hồ sơ trang phân tích lỗi — 1 trang, dùng lại `blank-p3.png`):**
   - Gắn `quality: "FAILED"` kèm lý do lỗi minh họa và nút giả lập **"Thử lại phân tích trang"** (chỉ ở chế độ `mock`) để kiểm thử biểu ngữ lỗi đỏ, chặn khóa duyệt và phục hồi sau khi thử lại ở Đợt 2.

<!-- Red-Team Fix: Finding 13 - dùng .venv ghim phiên bản pymupdf và kiểm tra sha256 -->
<!-- Updated: Validation Session 1 - chốt cài tạm pymupdf ngoài Git để xuất 4 PNG 150 DPI -->
> **Lưu ý tạo ảnh PNG mẫu 1 lần:** Trên máy dev hiện mới có `python` và `node`. Khi thực thi, tạo môi trường ảo `.venv` cục bộ (đã nằm sẵn trong `.gitignore`, **không sửa** `requirements.txt`), cài đúng phiên bản ghim `pymupdf>=1.25.0,<2.0`, **đối chiếu mã băm `sha256`** của 4 file PDF trong `evaluation/gold_suite/pdfs/` với file annotation JSON tương ứng trước khi kết xuất 4 ảnh PNG 150 DPI vào `frontend/assets/samples/`, và tạo thêm `blank-p3.png`. Đảm bảo `git status` chỉ có thay đổi bên trong `frontend/`.

## Yêu cầu chi tiết

1. **Khung xem ảnh + SVG chuẩn tọa độ (`frontend/PageViewerCanvas.jsx` & `frontend/studio.css`):**
   <!-- Red-Team Fix: Finding 4 - bỏ justify-content: center và giới hạn 595px, hỗ trợ mobile -->
   - Nhận vào dữ liệu trang hiện tại (`previewUrl`, `visualWidth`, `visualHeight`), danh sách vùng trên trang đó, `selectedId`, `stamp` (`label` | `weave`), `drawing`, `zoom` (`0.5` đến `3.0`), `viewRotation` (`0 | 90 | 180 | 270`).
   - Đặt `<img src={page.previewUrl} alt="..." />` và `<svg id="studioSvg" viewBox={`0 0 ${page.visualWidth} ${page.visualHeight}`}>` chồng khít tuyệt đối trong cùng một khung stage.
   - Bỏ `justify-content: center` trên `.studio-canvas-scroll` (dùng `margin: 0 auto` với `flex-shrink: 0`) và gỡ bỏ giới hạn `width: min(100%, 595px)` trên `.pdf-sheet` để trang ngang (`841.9 pt`) hoặc trang phóng to (`200%–300%`) không bị bóp méo hay cắt mép trái không cuộn được; thiết lập cuộn ngang/dọc mượt trên màn hình mobile (`390×844`).
   - Khi xoay góc nhìn (`viewRotation` là `90` hoặc `270`), khung bao ngoài phải hoán đổi chiều rộng/chiều cao hiển thị (`visualHeight * zoom` × `visualWidth * zoom`) để thanh cuộn hoạt động đúng và không bị cắt mép trang.
   - Mỗi vùng hỗ trợ vẽ **nhiều khung chữ nhật** (`region.visualRects`, mỗi phần tử `[x0, y0, x1, y1]`); khi vùng được đánh dấu ẩn (`accepted`), che toàn bộ các khung chữ nhật của vùng đó theo kiểu `label` hoặc `weave`.
2. **Công cụ khoanh vùng thủ công (vẽ, di chuyển, chỉnh cỡ, xóa):**
   <!-- Red-Team Fix: Finding 4, 12 - chuẩn hóa tọa độ chung chống lật ngược & touch-action: none -->
   - Dùng chung **một hàm chuẩn hóa tọa độ** cho cả vẽ mới, di chuyển và chỉnh cỡ 4 góc: ép giá trị hữu hạn, kẹp trong `[0, page.visualWidth]` × `[0, page.visualHeight]`, chuẩn hóa thứ tự không lật ngược (`x0 < x1`, `y0 < y1`) và bắt buộc kích thước tối thiểu `12 × 8 pt` (vẽ mới quá nhỏ sẽ hủy; kéo chỉnh cỡ bị chặn không cho thu nhỏ dưới `12 × 8 pt` hoặc lật qua cạnh đối diện).
   - Chế độ vẽ (`#drawModeBtn`): kéo chuột trên `#studioSvg` quy đổi qua `svg.getScreenCTM().inverse()`.
   - Khi chọn một vùng thủ công (`provenance === 'manual'`): hiển thị 4 điểm nắm ở góc (resize handles) và cho phép kéo thân vùng để di chuyển vị trí, hoặc xóa vùng đó; gắn `touch-action: none` cho cả thân vùng kéo và 4 điểm nắm resize để thao tác cảm ứng trên mobile (`390×844`) không bị trình duyệt cuộn trang làm hủy kéo.
3. **Thanh công cụ trang, phóng to, xoay & trạng thái rỗng (`frontend/Studio.jsx`):**
   <!-- Red-Team Fix: Finding 1, 10 - nâng state lên App.jsx và xử lý an toàn khi selected === null -->
   <!-- Updated: Validation Session 1 - mặc định mở hồ sơ 3 trang và #acceptAllBtn chỉ ẩn trang đang xem -->
   - **Quản lý trạng thái bền vững khi chuyển tab:** Vì `App.jsx` gỡ bỏ `<Studio />` mỗi khi chuyển sang `#queue` hoặc `#dlp`, toàn bộ `activeDocId`, danh sách vùng đang duyệt theo hồ sơ, `reviewedPages` và trạng thái phiên bản phải đặt ở `App.jsx`; `Studio.jsx` chỉ giữ các trạng thái hiển thị tạm (`zoom`, `viewRotation`, `drawing`, `cursor`, `currentPage`).
   - Khi vừa vào Studio, mở mặc định hồ sơ mẫu 3 trang (`sample-multipage-vn`); kèm bộ chọn hồ sơ mẫu (`#sampleDocSelect`) để chuyển qua lại giữa 4 hồ sơ mẫu ngay trong Studio.
   - Điều hướng nhiều trang: nút Trang trước / Trang sau và nhãn `Trang X / N`.
   - Điều khiển phóng to/thu nhỏ (`50%–300%`, các bước `25%` hoặc nút `-` / `100%` / `+`) và nút xoay góc nhìn (`0° → 90° → 180° → 270°`), có nhãn rõ rằng thao tác xoay chỉ đổi góc nhìn hiển thị.
   - Nút **Ẩn tất cả vùng** (`#acceptAllBtn`) trên thanh công cụ chỉ đánh dấu ẩn các vùng thuộc **trang đang xem** (`trang X`), không tự động ẩn các trang khác chưa mở.
   - **Xử lý an toàn khi không có vùng nào đang chọn (`selected === null`):** khi chuyển sang Trang 2 (chữ viết tay 0 gợi ý), Trang 3 (trống 0 PII) hoặc sau khi xóa vùng khoanh tay cuối cùng, hiển thị trạng thái trống rõ ràng ở `#detailName`/`#detailValue` và vô hiệu hóa `#hideField`/`#keepField` thay vì truy cập `entity.id` gây sập ứng dụng.
   - Giữ nguyên toàn bộ các ID nút/vùng đang dùng trong E2E (`#view-studio`, `#studioSvg`, `#drawModeBtn`, `#acceptAllBtn`, `#lockRevisionBtn`, `#hudCursor`, `#cntPending`, `#cntAccepted`, `#cntRejected`, `#hideField`, `#keepField`, `#entityList`, `#detailName`, `#detailSource`, `#detailValue`).
4. **Dọn dẹp mã thừa, sửa `stampName` & đồng bộ với Hàng đợi / Cổng DLP:**
   <!-- Red-Team Fix: Finding 5, 6, 9 - thay stampName theo nhóm, bỏ initialEntities ở fixtures.js, giữ invariant test cũ -->
   <!-- Updated: Validation Session 1 - đồng bộ KPI theo hồ sơ đang mở và cập nhật nhẹ Dlp.jsx sang visualRects -->
   - Gỡ bỏ `frontend/ContractPage.jsx` sau khi `Studio.jsx` chuyển hoàn toàn sang `PageViewerCanvas.jsx`. Thay `stampName(index)` cũ (đánh nhãn cứng theo vị trí `0..6`) bằng `stampName(region, index)` dựa theo **đúng nhóm chuẩn `region.canonicalGroup`** (`PERSON` → `Họ tên`, `ID_NUMBER` → `Mã số`, `EMAIL` → `Email`, `PHONE` → `SĐT`, `ADDRESS` → `Địa chỉ`, `DATE` → `Ngày`, `MANUAL` → `Vùng thủ công`).
   - Dọn bỏ `initialEntities` theo schema cũ (`box`, `conf`) khỏi `frontend/fixtures.js`. Khởi tạo đồng bộ trạng thái hồ sơ mặc định (`sample-multipage-vn`) và bản `revision` ban đầu trong `frontend/App.jsx` từ `sampleDocuments.js` — quy định vùng đầu tiên của trang 1 bắt đầu ở trạng thái `pending` và có ít nhất 1 vùng độ tin cậy cao bắt đầu ở trạng thái `accepted` để `#navCountPending`, `#kpiSealedCount`, nút `#hideField` và luồng kiểm thử mặc định nhất quán ngay từ lúc tải trang.
   - Cập nhật nhẹ `frontend/Dlp.jsx` để phần tải biên bản `.json` đọc và xuất mảng `visualRects` (kèm `pageNumber`) thay cho trường đơn `box` cũ, đảm bảo vùng nhiều dòng vẫn xuất đủ tọa độ.

## Tệp tạo mới / chỉnh sửa / xóa

| Hành động | Đường dẫn | Mục đích |
|-----------|-----------|----------|
| Tạo mới | `frontend/assets/samples/native-p1.png`, `handwriting-p2.png`, `blank-p3.png`, `rotated-90.png`, `mixed-vn.png` | Ảnh trang mẫu 150 DPI kết xuất từ kho PDF có sẵn + 1 trang trắng 0 PII |
| Tạo mới | `frontend/sampleDocuments.js` | 4 bộ dữ liệu mẫu (nhiều trang, xoay 90°, hỗn hợp, trang lỗi) sạch overlap, chuẩn tọa độ và 6 nhóm PII |
| Tạo mới | `frontend/PageViewerCanvas.jsx` | Khung xem ảnh PNG + SVG overlay đa dòng + vẽ/di chuyển/resize thủ công chuẩn hóa tọa độ |
| Chỉnh sửa | `frontend/Studio.jsx` | Tích hợp `PageViewerCanvas`, điều khiển chọn hồ sơ, chuyển trang, zoom, xoay, trạng thái rỗng an toàn |
| Chỉnh sửa | `frontend/App.jsx` | Giữ state hồ sơ đang mở qua các lần chuyển tab, đồng bộ KPI với `Queue` và truyền dữ liệu chuẩn sang `Dlp` |
| Chỉnh sửa | `frontend/fixtures.js` | Gỡ bỏ `initialEntities` schema cũ, giữ lại danh sách tài liệu mẫu cho màn hình Hàng đợi |
| Chỉnh sửa | `frontend/Dlp.jsx` | Cập nhật xuất biên bản JSON dùng mảng `visualRects` và `pageNumber` |
| Chỉnh sửa | `frontend/studio.css` | Bỏ `justify-content: center` / giới hạn `595px`, xử lý khung xoay 90°/270°, mobile scroll & `touch-action: none` |
| Xóa / thay thế | `frontend/ContractPage.jsx` | Thay `stampName` theo `canonicalGroup` ở module mới và xóa SVG hợp đồng cứng cũ |
| Chỉnh sửa | `frontend/tests/studio.spec.js` | Giữ xanh 7 test cũ trên cả desktop + mobile + thêm test 3 trang, xoay 4 góc, resize/chặn lật ngược và trang trống |

## Các bước thực hiện

1. Tạo `.venv` cục bộ ngoài Git, cài đúng `pymupdf>=1.25.0,<2.0`, kiểm tra `sha256` 4 file PDF trong `evaluation/gold_suite/pdfs/` và xuất 4 ảnh PNG 150 DPI + tạo `blank-p3.png` vào `frontend/assets/samples/`.
2. Viết `frontend/sampleDocuments.js` cho 4 hồ sơ mẫu (`sample-multipage-vn`, `rotated-90-vn`, `mixed-stamped-vn`, `failed-page-vn`): loại bỏ nhãn loại trừ và khung trùng chuỗi chéo nhóm, dựng vùng Địa chỉ nhiều dòng sạch, để Trang 2 chữ viết tay `regions: []`, đặt vùng đầu tiên là `pending` và có vùng `accepted` sẵn.
3. Xây dựng `frontend/PageViewerCanvas.jsx` + chỉnh `frontend/studio.css`: ảnh nền + `<svg id="studioSvg">`, đa dòng `visualRects[]`, zoom `50%–300%`, xoay `0°/90°/180°/270°` với khung bao hoán đổi, bỏ cap `595px` và `justify-content: center`, chuẩn hóa tọa độ (`x0 < x1`, `y0 < y1`, `>= 12×8 pt`) cho cả vẽ, kéo và resize 4 góc kèm `touch-action: none`.
4. Cập nhật `frontend/App.jsx`, `frontend/Studio.jsx`, `frontend/fixtures.js`, `frontend/Dlp.jsx`, thay `stampName(region, index)` theo nhóm chuẩn, xử lý trạng thái `selected === null` an toàn, và xóa `frontend/ContractPage.jsx`.
5. Chạy `npm --prefix frontend run build` và `npm --prefix frontend run test:e2e` (cả `desktop` và `mobile`); bổ sung test chuyển trang, trang trống 0 PII, trang xoay 90°, zoom `50%–300%`, vẽ/chỉnh/xóa ở 4 góc xoay `0°/90°/180°/270°` (`<= 2 pt`) và chống lật ngược khung khi resize.

## Danh sách công việc (Todo)

- [x] Tạo `.venv` ngoài Git cài `pymupdf>=1.25.0,<2.0`, kiểm tra `sha256` và xuất 4 PNG 150 DPI + `blank-p3.png` vào `frontend/assets/samples/`
- [x] Tạo `frontend/sampleDocuments.js` cho 4 hồ sơ mẫu sạch overlap, đúng `regions: []` trên trang chữ viết tay & trang trống, phủ đủ 6 nhóm trên văn bản in
- [x] Xây dựng `frontend/PageViewerCanvas.jsx` và cập nhật `frontend/studio.css` (bỏ `justify-content: center` / cap `595px`, xoay 4 góc, multi-rect, chuẩn hóa tọa độ vẽ/di chuyển/resize `>= 12×8 pt`, `touch-action: none`)
- [x] Cập nhật `frontend/App.jsx`, `frontend/Studio.jsx`, `frontend/fixtures.js`, `frontend/Dlp.jsx` (nâng state lên `App.jsx`, `stampName` theo nhóm, null-guard `selected`, xóa `ContractPage.jsx`)
- [x] Chạy build + E2E test trên cả `desktop` và `mobile` (4 góc xoay `<= 2 pt`, đa trang, zoom, chống lật ngược khi resize, xóa vùng cuối cùng)

## Rủi ro & lưu ý

- **Cắt mép trái, bó hẹp 595px và lỗi chạm trên mobile (`390×844`):** Flexbox `justify-content: center` trong `.studio-canvas-scroll` và `width: min(100%, 595px)` trong `.pdf-sheet` sẽ làm vỡ trang phóng to/xoay ngang; đồng thời thiếu `touch-action: none` trên điểm nắm resize sẽ làm dự án `mobile` trong Playwright bị `pointercancel`.
- **Độ chính xác `getScreenCTM().inverse()` khi xoay + cuộn trang:** Cần kiểm thử tự động trên Chromium bằng cách vẽ/chỉnh hình chữ nhật tại các vị trí xác định ở cả 4 góc `0°/90°/180°/270°`, đối chiếu sai số `<= 2 pt`.
- **Chuyển tab mất trạng thái hoặc lệch KPI giữa `Queue`, `Studio`, `Dlp`:** Vì `App.jsx` gỡ bỏ `Studio` khi đổi route, mọi dữ liệu phiên duyệt của hồ sơ phải nằm ở `App.jsx` và khởi tạo đồng nhất từ `sampleDocuments.js` ngay lúc mở app.

## Kiểm thử & Tiêu chí xác nhận

```bash
npm --prefix frontend run build
npm --prefix frontend run test:e2e
```

- `npm --prefix frontend run build` hoàn tất không lỗi, toàn bộ 5 ảnh mẫu đóng gói sạch.
- `npm --prefix frontend run test:e2e` chạy xanh 100% trên cả `desktop` và `mobile` (bao gồm test vẽ & chỉnh vùng thủ công ở cả 4 góc `0°/90°/180°/270°`, chuyển 3 trang, mở trang xoay 90°, phóng to/thu nhỏ `50%–300%`, chống lật ngược khi resize).
- `git status -s` chỉ có thay đổi nằm trong `frontend/`.
