---
phase: 2
title: "Đợt 2: Bảng kiểm duyệt 6 nhóm, cổng khóa duyệt & lớp nối dữ liệu"
status: completed
priority: P1
effort: "1-1.5d"
dependencies: [1]
---

# Đợt 2: Bảng kiểm duyệt 6 nhóm, cổng khóa duyệt & lớp nối dữ liệu

## Mục tiêu

Nâng cấp bảng kiểm duyệt bên phải màn hình Studio theo đúng phân loại 6 nhóm thông tin chuẩn, hiển thị điểm tham khảo chưa chuẩn hóa xác suất kèm nguồn phát hiện (`AI`, `Luật`, `AI + Luật`, `Thủ công`), bổ sung cảnh báo chất lượng trang / lớp chữ ẩn / chữ viết tay và cổng xác nhận từng trang bắt buộc trước khi mở khóa nút **Khóa duyệt**. Toàn bộ thao tác đọc, lưu nháp và khóa phiên bản được tách qua duy nhất một tệp adapter mỏng (`frontend/reviewAdapter.js`) để sau này cắm vào backend API thật chỉ cần chỉnh đúng 1 tệp.

## Ngữ cảnh & tái sử dụng

- Phân loại 6 nhóm chuẩn (`PERSON`, `EMAIL`, `PHONE`, `ADDRESS`, `DATE`, `ID_NUMBER`) và quy tắc loại trừ nằm tại [app/contracts/pii_taxonomy.py](../../app/contracts/pii_taxonomy.py).
- Thông tin nguồn phát hiện (`sources`, `is_calibrated_probability: False`, `resolution_reason`) được định nghĩa tại [app/ml_service/hybrid.py](../../app/ml_service/hybrid.py).
- Các trạng thái trang (`PageClassification`, `PageQuality`, `has_untrusted_ocr_layer`, `warnings`) nằm tại [app/contracts/document_ir.py](../../app/contracts/document_ir.py) và [app/ocr/classifier.py](../../app/ocr/classifier.py).
- Hợp đồng API gửi/khóa phiên bản duyệt (`RegionUpdatePayload`, `ReviewRevisionCreateRequest`, `ReviewRevisionResponse`) nằm tại [app/contracts/api.py](../../app/contracts/api.py).

## Yêu cầu chi tiết

1. **Bảng phân loại 6 nhóm & nhãn tiếng Việt dễ hiểu (`frontend/taxonomy.js`):**
   - Khai báo đúng 6 nhóm chuẩn:
     - `PERSON` → `Họ tên`
     - `EMAIL` → `Email`
     - `PHONE` → `Số điện thoại`
     - `ADDRESS` → `Địa chỉ`
     - `DATE` → `Ngày tháng`
     - `ID_NUMBER` → `Mã số / Giấy tờ`
   - Kèm màu sắc riêng cho khung che/chip lọc của từng nhóm (và nhóm `MANUAL` cho vùng khoanh tay tự do), nhãn nguồn phát hiện (`model` → `AI`, `rule` → `Luật`, `hybrid` → `AI + Luật`, `manual` → `Thủ công`), và giải thích ngắn cho `resolutionReason`.
2. **Lớp chuyển đổi dữ liệu mỏng (`frontend/reviewAdapter.js`):**
   <!-- Red-Team Fix: Finding 1, 11, 12 - async adapter ở App.jsx, bảo mật CSRF/401/403/409, validate bounds và lazy-load mock -->
   - Tách toàn bộ việc đọc và ghi dữ liệu của Studio vào 1 tệp duy nhất do `App.jsx` (hoặc hook ở cấp trên route) điều phối để không bị hủy khi unmount `<Studio />`. Cả 4 hàm đều là **`async`** (trả Promise thống nhất ở cả chế độ `mock` và `http`):
     - `listReviewDocuments()`
     - `loadReviewDocument(docId)`
     - `saveReviewDecisions(docId, { expectedRevisionNo, regions, reviewedPages })`
     - `lockReviewRevision(docId, { expectedRevisionNo })`
   - **Kiểm tra dữ liệu trước khi lưu:** `saveReviewDecisions` xác thực lại mọi tọa độ `visualRects` là số hữu hạn, không lật ngược (`0 <= x0 < x1 <= visualWidth`, `0 <= y0 < y1 <= visualHeight`) và đạt kích thước tối thiểu `12 × 8 pt`.
   - **Chế độ `mock` (chọn qua `VITE_REVIEW_ADAPTER_MODE`, fail-closed sang `http` ở bản build production khi cấu hình bật):** nạp động (`import('./sampleDocuments.js')`) chỉ khi chạy `mock` để ảnh và dữ liệu mẫu không lọt vào bản build `http`; lưu trạng thái trong bộ nhớ xuyên suốt phiên, kiểm tra `expectedRevisionNo` (ném `ConflictError`), và tự động đánh dấu bản khóa cũ bị thay thế (`SUPERSEDED`) + tăng `revisionNo` lên bản nháp mới khi sửa sau khi đã khóa.
   - **Khung chờ API thật (`http`):** chỉ gọi đường dẫn tương đối cùng nguồn (`/api/v1/...`), `credentials: 'include'`, đọc cookie `csrf_token` (so khớp đúng tên, `decodeURIComponent`, hủy fail-closed nếu thiếu cookie khi gửi `POST`/`PATCH`/`DELETE`) và gắn `X-CSRF-Token`, kiểm tra `previewUrl` chỉ thuộc danh sách đường dẫn an toàn cùng nguồn; chuẩn hóa lỗi `401` (`AuthError` — hết/thu hồi phiên), `403` (`ForbiddenError` — lỗi quyền hoặc CSRF) và `409` (`ConflictError` — xung đột phiên bản); suy giảm duyên dáng nếu phản hồi từ API chưa có trường phụ như `resolutionReason` hay `text` gốc.
3. **Bảng kiểm duyệt thông minh (`frontend/EntitySidebar.jsx`):**
   <!-- Red-Team Fix: Finding 3, 10 - vô hiệu hóa Giữ cả nhóm ở Tất cả, reset dấu xác nhận trang bị ảnh hưởng, xử lý selected === null -->
   <!-- Updated: Validation Session 1 - chốt rõ phạm vi duyệt nhanh theo nhóm trên toàn bộ trang và đồng bộ Dlp.jsx sang điểm tham khảo -->
   - **Bộ lọc 6 nhóm + `Tất cả`:** hiển thị chip lọc kèm số lượng từng nhóm; khi bộ lọc hiện tại trả về `0` vùng (ví dụ lọc `Số điện thoại`/`Ngày tháng` trên trang xoay 90° hoặc Trang 3 trống 0 PII), hiển thị trạng thái rỗng an toàn (`selected === null`) và vô hiệu hóa các nút quyết định.
   - **Duyệt hàng loạt theo nhóm đang lọc:**
     - Nút **Ẩn cả nhóm** tác động lên toàn bộ vùng thuộc nhóm đang lọc trên mọi trang (kể cả khi chọn `Tất cả`).
     - Nút **Giữ nguyên cả nhóm** chỉ cho phép dùng khi đang lọc **một nhóm cụ thể** (ẩn/khóa khi chọn `Tất cả`), và hiện hộp thoại xác nhận khi thao tác ảnh hưởng nhiều hơn 1 trang.
     - **Bắt buộc hủy xác nhận trang cũ:** mọi thao tác duyệt hàng loạt hoặc thay đổi trạng thái ở trang khác ngoài trang đang xem phải tự động đặt lại `reviewedPages[pageNo] = false` cho tất cả các trang bị thay đổi để người dùng bắt buộc kiểm tra lại.
   - **Khung chi tiết vùng đang chọn (`#detailName`, `#detailSource`, `#detailValue`):**
     - **Tuyệt đối không hiển thị dạng `% xác suất`** (bỏ chuỗi `96%`). Hiển thị rõ: **Điểm tham khảo: `0.96` (chưa chuẩn hóa xác suất)** (riêng vùng thủ công ghi `Khoanh thủ công`).
     - Hiển thị nguồn phát hiện (`AI`, `Luật`, `AI + Luật`, `Thủ công`), `modelVersion` (nếu có) và lý do giữ/gộp (`resolutionReason`).
     - Nút **Ẩn giá trị** (`#hideField`) và **Giữ nguyên / Bỏ che / Xóa vùng che** (`#keepField`): khi từ chối gợi ý tự động, vùng vẫn nằm trong danh sách ở trạng thái `Giữ nguyên` (`rejected`), không bao giờ xóa mất dấu vết phát hiện gốc.
   - **Đồng bộ đa trang:** mỗi dòng trong `#entityList` hiển thị thêm số trang (`Tr. 1`, `Tr. 2`, ...). Bấm vào mục thuộc trang khác tự động chuyển sang trang đó, cuộn và làm nổi bật khung che tương ứng.
4. **Cảnh báo trang, Cổng khóa duyệt, Phục hồi lỗi & Xuất biên bản (`frontend/Studio.jsx` + `frontend/App.jsx` + `frontend/Dlp.jsx`):**
   <!-- Red-Team Fix: Finding 2, 5, 8, 11 - chặn khóa khi pending > 0, khóa tải Dlp khi SUPERSEDED/chưa khóa, zero-PII export allowlist, xử lý 401/403/409 và test FAILED -->
   - **Biểu ngữ cảnh báo theo trang hiện tại:**
     - Nếu `quality === 'FAILED'`: biểu ngữ đỏ báo trang phân tích lỗi, chặn khóa duyệt, và cung cấp nút **"Thử lại phân tích trang"** (trên mẫu `failed-page-vn` ở chế độ `mock`) để kiểm thử phục hồi.
     - Nếu `quality === 'NEEDS_ATTENTION'` hoặc trang có `hasUntrustedOcrLayer === true`: biểu ngữ cảnh báo trang có lớp chữ ẩn không đáng tin / chất lượng OCR thấp cần kiểm tra kỹ bằng mắt.
     - Nhắc nhở kiểm tra **chữ viết tay và chữ ký** (đặc biệt trên trang chữ viết tay / hỗn hợp hoặc khi trang có 0 PII tự động).
   - **Xác nhận trực quan từng trang:** ô checkbox **"Tôi đã kiểm tra trực quan trang X"** kèm bộ đếm `X / N trang đã xác nhận`. Trang có 0 PII tự động (Trang 2 chữ viết tay và Trang 3 trống) vẫn bắt buộc phải mở xem và tích xác nhận.
   - **Cổng khóa duyệt (`#lockRevisionBtn`):**
     - Bị vô hiệu hóa (`disabled`) kèm dòng giải thích cụ thể khi còn **ít nhất 1 vùng ở trạng thái `Chờ duyệt` (`pending > 0`) trên bất kỳ trang nào**, còn trang chưa tích xác nhận trực quan, hoặc còn trang trạng thái `FAILED`.
     - Chỉ mở khóa khi `pendingCount === 0`, mọi trang không có `FAILED` và đều đã tích xác nhận; khi bấm **Khóa duyệt**, gọi `reviewAdapter.lockReviewRevision(...)`, chuyển sang `#view-dlp` và thông báo rõ nếu sửa lại sau khi khóa thì bản khóa cũ sẽ hết hiệu lực.
   - **Xử lý lỗi `401` / `403` / `409` trên giao diện:**
     - Gặp `409 ConflictError`: hiện biểu ngữ cảnh báo xung đột kèm nút **"Tải lại phiên bản mới nhất"** (`loadReviewDocument`) và hoàn tác các chỉnh sửa nháp chưa lưu.
     - Gặp `401 AuthError`: **xóa sạch lập tức toàn bộ state chứa PII trong RAM/DOM** (`regions`, `revision`, `selected`) và điều hướng về `/login/`.
     - Gặp `403 ForbiddenError`: hiện thông báo từ chối quyền hoặc thiếu mã CSRF.
   - **Siết chặt Cổng DLP (`frontend/Dlp.jsx`):**
     - Nút `#downloadManifestBtn` chỉ mở khi `revision?.status === 'LOCKED'`, `revision.docId === activeDocId` và kết quả kiểm định là `PASS`. Khi người dùng chỉnh sửa Studio sau khi đã khóa khiến bản cũ thành `SUPERSEDED`, `#downloadManifestBtn` bị khóa kèm biểu ngữ nhắc quay lại Studio để khóa lại (cập nhật bài test `studio.spec.js:118-134` theo đúng hành vi an toàn mới).
     - Các nút mô phỏng `TH1 / TH2` (`setPass`) chỉ hiển thị ở chế độ `mock`; ở chế độ `http` chỉ tin trạng thái `verification_status === 'PASS'` từ máy chủ.
     - Biên bản JSON tải về chỉ chọn lọc rõ các trường hợp lệ (`id`, `pageNumber`, `canonicalGroup`, `visualRects`, `score`, `isCalibratedProbability: false`, `source`, `status`), **tuyệt đối loại trừ `text` gốc chứa PII**.

## Truy vết điểm mở rộng (Extension Trace)

<!-- Red-Team Fix: Finding 6 - liệt kê điều kiện tiên quyết phía backend trước khi bật http -->
- **Biến thể kế tiếp:** Nối API backend thật của nhóm BE (`GET/PATCH /api/v1/documents/{id}/review`, `POST /review/lock`, `GET /pages/{n}/preview`).
- **Điều kiện tiên quyết phía backend trước khi chuyển sang chế độ `http`:**
  1. Bổ sung `expected_revision_no` (hoặc `If-Match`) và `reviewed_pages` vào `ReviewRevisionCreateRequest` / `app/db/models.py`, đồng thời máy chủ phải tự kiểm tra `reviewed_pages` và `pending == 0` khi gọi `POST /review/lock`.
  2. Bổ sung `page_number` vào `RegionUpdatePayload` (`app/contracts/api.py`) cho các vùng khoanh tay trên tài liệu nhiều trang.
  3. Chiếu `attribution` / `resolution_reason` ra response API (nếu cần hiển thị) và đồng bộ cơ chế phiên HttpOnly cookie + cookie `csrf_token` thay cho mô hình chỉ dùng `Bearer` JWT ở `app/security/session.py`.
- **Tác động dự kiến phía frontend:** Chỉ chỉnh phần mapping HTTP trong `frontend/reviewAdapter.js` và bật proxy `/api` trong `frontend/vite.config.js`. Toàn bộ giao diện `Studio.jsx`, `PageViewerCanvas.jsx`, `EntitySidebar.jsx` và bộ quy tắc khóa duyệt giữ nguyên.

## Tệp tạo mới / chỉnh sửa

| Hành động | Đường dẫn | Mục đích |
|-----------|-----------|----------|
| Tạo mới | `frontend/taxonomy.js` | Danh mục 6 nhóm PII chuẩn, nhãn tiếng Việt, màu sắc và ánh xạ nguồn AI/Luật |
| Tạo mới | `frontend/reviewAdapter.js` | Lớp chuyển đổi dữ liệu mỏng duy nhất (`async`, validate bounds, mock lazy-load + khung HTTP `csrf_token`/401/403/409) |
| Tạo mới | `frontend/EntitySidebar.jsx` | Bộ lọc 6 nhóm, duyệt hàng loạt an toàn, điểm tham khảo không `%`, nhảy đúng trang, trạng thái rỗng `selected === null` |
| Chỉnh sửa | `frontend/Studio.jsx` | Biểu ngữ `FAILED`/`NEEDS_ATTENTION`/chữ ẩn/chữ viết tay, xác nhận từng trang, cổng khóa `pending === 0`, xử lý lỗi 401/403/409 |
| Chỉnh sửa | `frontend/App.jsx` | Điều phối `reviewAdapter.js` trên cấp route, reset `reviewedPages` khi sửa hàng loạt, xóa PII state khi `401` |
| Chỉnh sửa | `frontend/Dlp.jsx` | Khóa xuất khi chưa `LOCKED` hoặc đã `SUPERSEDED`, allowlist JSON không chứa `text`, ẩn nút mô phỏng ở `http` |
| Chỉnh sửa | `frontend/studio.css` | Giao diện chip lọc 6 nhóm, biểu ngữ cảnh báo/xung đột, thanh xác nhận trang và trạng thái nút khóa |
| Chỉnh sửa | `frontend/tests/studio.spec.js` | Cập nhật 2 test khóa duyệt (duyệt hết `pending` + tích trang + assert `SUPERSEDED` khóa tải) + thêm test 6 nhóm, nhảy trang, `FAILED`, zero-PII export |

## Các bước thực hiện

1. Tạo `frontend/taxonomy.js` chuẩn hóa 6 nhóm PII, màu hiển thị và nhãn nguồn `AI` / `Luật` / `AI + Luật` / `Thủ công`.
2. Tạo `frontend/reviewAdapter.js` (`async`) với validate tọa độ chặt chẽ, nạp động `sampleDocuments.js` chỉ khi chạy `mock`, hỗ trợ `expectedRevisionNo` / `SUPERSEDED`, và khung `http` đọc `csrf_token` kèm chuẩn hóa `401`/`403`/`409`.
3. Tạo `frontend/EntitySidebar.jsx` với bộ lọc 6 nhóm, xử lý an toàn trạng thái 0 kết quả (`selected === null`), nút duyệt hàng loạt (khóa `Giữ nguyên cả nhóm` ở `Tất cả`, xác nhận khi nhiều trang), khung chi tiết điểm tham khảo không dùng `%`, và click nhảy trang.
4. Cập nhật `frontend/App.jsx`, `frontend/Studio.jsx`, `frontend/Dlp.jsx` và `frontend/studio.css`: điều phối adapter ở `App.jsx`, thêm biểu ngữ cảnh báo + thử lại trang `FAILED`, reset dấu xác nhận ở các trang bị tác động hàng loạt, khóa `#lockRevisionBtn` khi `pending > 0` / còn trang chưa xác nhận / có `FAILED`, khóa tải `Dlp.jsx` khi chưa `LOCKED` hoặc `SUPERSEDED`, xuất JSON theo allowlist không chứa `text`, và xử lý UI cho `401`/`403`/`409`.
5. Cập nhật và bổ sung đầy đủ kịch bản Playwright trong `frontend/tests/studio.spec.js`, rồi chạy `npm --prefix frontend run build`, `npm --prefix frontend run test:e2e` và kiểm tra không có `fetch(` trực tiếp trong UI components.

## Danh sách công việc (Todo)

- [x] Tạo `frontend/taxonomy.js` cho 6 nhóm PII chuẩn và giải thích nguồn AI/Luật/Hybrid
- [x] Tạo `frontend/reviewAdapter.js` (`async`, validate bounds, lazy-load mock, `SUPERSEDED`, khung HTTP `csrf_token`/401/403/409)
- [x] Tạo `frontend/EntitySidebar.jsx` (lọc 6 nhóm, duyệt hàng loạt an toàn + reset xác nhận trang, điểm tham khảo không `%`, nhảy đúng trang, null-guard)
- [x] Cập nhật `frontend/App.jsx`, `frontend/Studio.jsx`, `frontend/Dlp.jsx`, `frontend/studio.css` (cảnh báo trang, test `FAILED`, cổng khóa `pending === 0`, khóa tải `SUPERSEDED`, allowlist không chứa `text`, xử lý 401/403/409)
- [x] Cập nhật & bổ sung Playwright tests (desktop + mobile) và xác minh `build`, `test:e2e`, kiểm tra zero-PII export & không có `fetch(` ngoài `reviewAdapter.js`

## Rủi ro & lưu ý

- **Các test khóa duyệt cũ trong `frontend/tests/studio.spec.js` cần cập nhật đồng bộ:** Phải duyệt hết các mục `pending` và tích xác nhận tất cả các trang trước khi bấm `#lockRevisionBtn`; đồng thời cập nhật test `editing Studio after locking` để kiểm chứng hành vi an toàn mới: sửa sau khi khóa làm bản cũ thành `SUPERSEDED` và **khóa nút tải ở `Dlp.jsx`** cho tới khi khóa lại bản mới.
- **Không tự ý gọi `fetch` hay nhúng tĩnh `sampleDocuments.js` trong UI component:** Mọi truy cập dữ liệu đi qua `reviewAdapter.js` và nạp động tài nguyên mẫu chỉ trong chế độ `mock`.
- **Tuyệt đối không để lọt `text` thô hoặc `%` xác suất trong biên bản DLP:** Kiểm tra cả UI `#detailSource` và assertion tự động trong Playwright rằng `JSON.stringify(manifest)` không chứa bất kỳ chuỗi PII thô nào.

## Kiểm thử & Tiêu chí xác nhận

```bash
npm --prefix frontend run build
npm --prefix frontend run test:e2e
```

- Kiểm tra không có lời gọi `fetch(` trực tiếp trong `frontend/Studio.jsx`, `frontend/PageViewerCanvas.jsx`, `frontend/EntitySidebar.jsx`.
- Kiểm tra trên Studio & DLP: không xuất hiện dấu `%` ở điểm tin cậy; lọc & duyệt nhanh đủ 6 nhóm; `Giữ nguyên cả nhóm` tắt ở `Tất cả` và reset dấu xác nhận ở các trang bị tác động; trang 0 PII vẫn yêu cầu tích xác nhận; `#lockRevisionBtn` tắt khi còn `pending > 0`, còn trang chưa xác nhận, hoặc có trang `FAILED`; thử lại `failed-page-vn` khôi phục và khóa được; sửa lại sau khi khóa chuyển bản cũ sang `SUPERSEDED` và khóa nút tải ở `Dlp.jsx`; file JSON xuất từ DLP chứa `0` chuỗi PII thô.
- `npm --prefix frontend run build` và `npm --prefix frontend run test:e2e` đạt 100% pass (cả `desktop` và `mobile`); `git status -s` chỉ có thay đổi trong `frontend/`.
