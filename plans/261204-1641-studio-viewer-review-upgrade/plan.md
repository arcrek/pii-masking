---
title: "Nâng cấp Studio kiểm duyệt PII (2 đợt an toàn trong frontend)"
description: "Kế hoạch 2 đợt nâng cấp khung xem tài liệu nhiều trang chuẩn tọa độ, bảng kiểm duyệt 6 nhóm, cổng khóa duyệt và lớp adapter dữ liệu mỏng hoàn toàn trong frontend/."
status: completed
priority: P1
effort: "2-3d"
branch: main
tags: [frontend, feature]
blockedBy: []
blocks: []
created: 2026-12-04
---

# Nâng cấp Studio kiểm duyệt PII (2 đợt an toàn trong frontend)

## Tổng quan

Kế hoạch này hiện thực hóa phạm vi đã thống nhất để nâng cấp màn hình **Studio kiểm duyệt** hoàn toàn bên trong `frontend/`, không đụng tới mã nguồn backend, OCR, AI hay kho dữ liệu gốc. Sau khi backend hoàn thiện phần phân loại trang, chuẩn tọa độ vùng che và bộ kết hợp AI + Luật nhưng chưa mở máy chủ API thật, frontend sẽ đi trước theo **2 đợt nhỏ, an toàn**: sử dụng 4 hồ sơ mẫu gọn trích từ kho PDF sẵn có (kèm trang lỗi và trang trống), giữ nguyên phong cách giao diện giấy và bộ kiểm thử Playwright (cả desktop lẫn mobile), đồng thời tách sẵn một lớp chuyển đổi dữ liệu mỏng để sau này cắm vào API thật an toàn.

## Các giai đoạn thực hiện

| Đợt | Giai đoạn | Trạng thái |
|-----|-----------|------------|
| 1 | [Đợt 1: Khung xem ảnh nhiều trang chuẩn tọa độ & bộ mẫu](./phase-01-viewer-geometry-fixtures.md) | Completed |
| 2 | [Đợt 2: Bảng kiểm duyệt 6 nhóm, cổng khóa duyệt & lớp nối dữ liệu](./phase-02-inspector-lock-gate-adapter.md) | Completed |

## Phạm vi, ngoài phạm vi & ràng buộc

- **Trong phạm vi:**
  - Nâng cấp khung xem tài liệu (`frontend/PageViewerCanvas.jsx`) hỗ trợ ảnh từng trang, nhiều trang, kích thước dọc/ngang/xoay, phóng to `50%–300%`, xoay góc nhìn `0°/90°/180°/270°`, vùng che nhiều dòng (`visual_rects[]`), vẽ/chỉnh/kéo thả/xóa vùng khoanh tay chuẩn hóa tọa độ, giữ state bền vững ở `frontend/App.jsx`.
  - Tạo 4 bộ dữ liệu mẫu gọn trong `frontend/assets/samples/` và `frontend/sampleDocuments.js` trích từ `evaluation/gold_suite/` (nạp động chỉ ở chế độ `mock`), và dọn schema cũ ở `frontend/fixtures.js`.
  - Nâng cấp bảng kiểm duyệt (`frontend/EntitySidebar.jsx`, `frontend/taxonomy.js`) cho 6 nhóm chuẩn, điểm tham khảo chưa chuẩn hóa xác suất, nguồn phát hiện (`AI`, `Luật`, `AI + Luật`, `Thủ công`), cảnh báo chất lượng/chữ ẩn/chữ viết tay, xác nhận từng trang, cổng khóa nút **Khóa duyệt** (chặn khi còn `pending > 0`, trang chưa xác nhận hoặc `FAILED`).
  - Tách toàn bộ việc đọc/lưu/khóa dữ liệu Studio qua duy nhất một tệp adapter mỏng `async` (`frontend/reviewAdapter.js`), siết chặt `frontend/Dlp.jsx` (khóa tải khi chưa `LOCKED` hoặc đã `SUPERSEDED`, xuất biên bản JSON theo danh sách trường an toàn không chứa `text` PII), kèm bộ kiểm thử tự động Playwright (`frontend/tests/studio.spec.js`). <!-- Updated: Validation Session 1 & Red-Team Review -->
- **Ngoài phạm vi:** Không viết máy chủ hay đường dẫn API phía Python; không dùng `pdfjs-dist` đọc PDF trực tiếp trên trình duyệt; không tái cấu trúc cây thư mục sang `frontend/src/*`; không thiết kế lại trang Giới thiệu, Đăng nhập, Hàng đợi hay Chính sách; không đóng gói cả 40 PDF mẫu vào `frontend/`.
- **Ràng buộc:** Giữ nguyên trải nghiệm tiếng Việt, phong cách Paper Studio và giữ xanh bộ kiểm thử Playwright (cả `desktop` và `mobile`); chỉ bật chế độ `http` sau khi backend bổ sung đủ hợp đồng dữ liệu còn thiếu.

## Truy vết điểm mở rộng (Extension Trace)

- **Biến thể kế tiếp chắc chắn xảy ra:** Kết nối Studio vào máy chủ API thật (`GET/PATCH /api/v1/documents/{id}/review`, `POST /review/lock`, `GET /pages/{n}/preview`) khi backend mở route.
- **Đường nối ổn định (Stable seam):** `frontend/reviewAdapter.js` cung cấp 4 hàm `async` (`listReviewDocuments`, `loadReviewDocument`, `saveReviewDecisions`, `lockReviewRevision`) làm việc trên mô hình dữ liệu nội bộ thống nhất.
- **Điều kiện tiên quyết phía backend trước khi bật `http`:** Backend cần bổ sung `expected_revision_no`/`If-Match` và `reviewed_pages` vào `ReviewRevisionCreateRequest` (`app/contracts/api.py`) + DB (`app/db/models.py`), `page_number` vào `RegionUpdatePayload`, trường giải thích `attribution`/`resolution_reason` (nếu cần), và cơ chế phiên HttpOnly cookie + cookie `csrf_token` (`app/security/session.py`).
- **Phần thay đổi vs phần giữ nguyên:** Sau khi backend đủ các trường trên, chỉ cần chuyển cấu hình chế độ và hoàn thiện mapping trong `frontend/reviewAdapter.js` cùng proxy `/api` trong `frontend/vite.config.js`; toàn bộ `PageViewerCanvas.jsx`, `EntitySidebar.jsx`, `Studio.jsx`, CSS và phép biến đổi tọa độ giữ nguyên không phải sửa.

## Tiêu chí nghiệm thu tổng thể

- [x] Toàn bộ thay đổi nằm gọn trong `frontend/`, không sửa tệp nào ngoài `frontend/`.
- [x] Mở được đủ 4 hồ sơ mẫu (nhiều trang có trang chữ viết tay 0 gợi ý & trang trống 0 PII, trang xoay 90°, trang hỗn hợp, trang lỗi `FAILED`); phóng to `50%–300%` và xoay `0°/90°/180°/270°` giữ tọa độ chính xác trong ngưỡng `<= 2 pt` không lật ngược khung.
- [x] Lọc & duyệt hàng loạt hoạt động đủ 6 nhóm chuẩn (reset xác nhận trang bị tác động); bấm mục trang khác tự nhảy trang; không còn hiển thị điểm tin cậy dạng `% xác suất`.
- [x] Cổng khóa duyệt chặn nút **Khóa duyệt** khi còn vùng `pending > 0`, còn trang chưa tích xác nhận trực quan hoặc có trang lỗi `FAILED`, và mở lại ngay khi đủ điều kiện; `Dlp.jsx` khóa tải khi chưa `LOCKED` hoặc bản khóa đã `SUPERSEDED` và file JSON xuất ra không chứa PII thô.
- [x] Toàn bộ thao tác dữ liệu của Studio đi qua đúng 1 tệp `frontend/reviewAdapter.js` (không có `fetch(` rải rác trong component, xử lý an toàn `401`/`403`/`409`).
- [x] `npm --prefix frontend run build` và `npm --prefix frontend run test:e2e` (cả `desktop` và `mobile`) chạy xanh 100%.

## Validation Log

### Session 1 — 2026-12-04
**Trigger:** `/akk-plan validate plans/261204-1641-studio-viewer-review-upgrade/plan.md`
**Questions asked:** 4

### Verification Results
- **Tier:** Light (Fact Checker, 2 phases)
- **Claims checked:** 12
- **Initial Check:** Verified: 10 | Failed: 2 | Unverified: 0
- **Post-Propagation Status:** Verified: 12 | Failed: 0 | Unverified: 0

#### Failures (caught & resolved via Session 1 decisions)
1. `[Fact Checker]` `frontend/Dlp.jsx:6` — `Dlp.jsx` đang đọc `box` và `conf` từ `revision.entities`, nhưng chưa có trong bảng tệp cần sửa của Đợt 1 & Đợt 2 -> Đã bổ sung cập nhật nhẹ `frontend/Dlp.jsx` vào Đợt 1 (`visualRects`, `pageNumber`) và Đợt 2 (`score`, `isCalibratedProbability: false`).
2. `[Fact Checker]` Công cụ xuất ảnh PDF -> PNG trên máy dev — kiểm tra `Get-Command pdftoppm, gs, gswin64c, magick, python, node` cho thấy chỉ có `python` và `node`, chưa có `pymupdf` hay công cụ render PDF sẵn trên PATH -> Đã chốt cài tạm `pymupdf` ngoài Git để xuất 4 ảnh PNG 150 DPI chuẩn.

#### Questions & Answers

1. **[Risks]** [Rủi ro môi trường] Máy hiện chưa cài công cụ xuất ảnh từ PDF — bạn muốn tạo 4 ảnh PNG mẫu cho Đợt 1 bằng cách nào?
   - Options: (Recommended) Cài tạm thư viện pymupdf vào một môi trường Python cục bộ ngoài Git (hoặc trên máy) để xuất đúng 4 ảnh PNG 150 DPI chuẩn từ 4 PDF mẫu vào frontend/assets/samples/ | Dùng chính Playwright/Chromium sẵn có trong frontend để tự dựng 4 ảnh PNG mẫu từ bố cục văn bản (không cần cài gì thêm ngoài Node, nhưng ảnh là bản dựng lại thay vì ảnh gốc của PDF) | Tạm dùng ảnh nền sạch/đơn giản trước, bạn sẽ tự xuất và chép 4 ảnh PNG thật vào frontend/assets/samples/ sau
   - **Answer:** (Recommended) Cài tạm thư viện pymupdf vào một môi trường Python cục bộ ngoài Git (hoặc trên máy) để xuất đúng 4 ảnh PNG 150 DPI chuẩn từ 4 PDF mẫu vào frontend/assets/samples/
   - **Rationale:** Đảm bảo ảnh mẫu khớp từng pixel với tọa độ `visual_cropbox_top_left` trong `evaluation/gold_suite/` mà không sửa `requirements.txt` hay file ngoài `frontend/`.

2. **[Scope]** [Thiếu sót phạm vi] Màn hình Cổng DLP (Dlp.jsx) hiện đang xuất biên bản JSON theo trường cũ (box đơn và conf %) — bạn muốn xử lý thế nào?
   - Options: (Recommended) Cập nhật nhẹ Dlp.jsx trong Đợt 1 & Đợt 2 để biên bản JSON xuất ra dùng đúng mảng tọa độ mới (visualRects) và điểm tham khảo (score, kèm cờ chưa chuẩn hóa xác suất) | Giữ nguyên Dlp.jsx không đụng tới, chỉ chuyển đổi ngược tạm thời ở App.jsx (lấy khung đầu tiên làm box và nhân 100 thành conf) để không thay đổi định dạng file tải về
   - **Answer:** (Recommended) Cập nhật nhẹ Dlp.jsx trong Đợt 1 & Đợt 2 để biên bản JSON xuất ra dùng đúng mảng tọa độ mới (visualRects) và điểm tham khảo (score, kèm cờ chưa chuẩn hóa xác suất)
   - **Rationale:** Giữ biên bản JSON xuất ra đúng chuẩn nhiều dòng và không gây hiểu nhầm điểm thô là `% xác suất`.

3. **[Assumptions]** [Trải nghiệm mặc định] Khi vừa vào Studio, bạn muốn mở sẵn hồ sơ mẫu nào và đồng bộ số liệu với Hàng đợi ra sao?
   - Options: (Recommended) Cho Studio mở mặc định hồ sơ mẫu 3 trang ngay từ đầu; các con số tổng trên thanh menu và màn hình Hàng đợi tính theo hồ sơ đang mở trong Studio | Giữ mặc định mở hồ sơ 1 trang (ví dụ trang xoay hoặc hỗn hợp) cho gọn, người dùng tự chọn chuyển sang hồ sơ 3 trang ở menu trên thanh công cụ
   - **Answer:** (Recommended) Cho Studio mở mặc định hồ sơ mẫu 3 trang ngay từ đầu; các con số tổng trên thanh menu và màn hình Hàng đợi tính theo hồ sơ đang mở trong Studio
   - **Rationale:** Trải nghiệm mặc định thể hiện ngay tính năng nhiều trang, chữ viết tay, trang trống 0 PII và đồng bộ nhất quán bộ đếm giữa `Header`, `Queue`, `Studio`.

4. **[Tradeoffs]** [Hành vi duyệt nhanh] Với tài liệu nhiều trang, nút duyệt hàng loạt nên tác động ở phạm vi nào?
   - Options: (Recommended) Nút "Ẩn tất cả" ở thanh công cụ chỉ ẩn các vùng trên trang đang xem; nút "Ẩn cả nhóm / Giữ cả nhóm" ở cột phải tác động lên toàn bộ vùng thuộc nhóm đang lọc trên mọi trang của hồ sơ | Cả nút "Ẩn tất cả" lẫn nút duyệt theo nhóm đều chỉ tác động lên trang đang xem để tránh bấm nhầm sang trang khác chưa đọc | Cả hai đều tác động lên toàn bộ các trang trong hồ sơ đang mở
   - **Answer:** (Recommended) Nút "Ẩn tất cả" ở thanh công cụ chỉ ẩn các vùng trên trang đang xem; nút "Ẩn cả nhóm / Giữ cả nhóm" ở cột phải tác động lên toàn bộ vùng thuộc nhóm đang lọc trên mọi trang của hồ sơ
   - **Rationale:** Phân tách rõ thao tác theo trang ở thanh công cụ (`#acceptAllBtn`) và thao tác nhanh theo loại thông tin trên toàn hồ sơ ở cột kiểm duyệt.

#### Confirmed Decisions
- Tạo 4 ảnh PNG 150 DPI bằng `pymupdf` cài tạm ngoài Git (không sửa `requirements.txt`).
- Cập nhật nhẹ `frontend/Dlp.jsx` xuất `visualRects`, `pageNumber`, `score` và `isCalibratedProbability: false`.
- Mặc định mở `sample-multipage-vn` (3 trang) trong Studio; `#navCountPending` và `#kpiSealedCount` tính theo hồ sơ đang mở.
- `#acceptAllBtn` chỉ ẩn các vùng trên trang đang xem; nút **Ẩn cả nhóm / Giữ cả nhóm** ở `EntitySidebar` tác động lên mọi trang thuộc nhóm đang lọc.

#### Action Items
- [x] Chốt phương án xuất PNG 150 DPI bằng `pymupdf` ngoài Git trong Đợt 1
- [x] Bổ sung cập nhật `frontend/Dlp.jsx` vào Đợt 1, Đợt 2 và `plan.md`
- [x] Ghi rõ hồ sơ mặc định 3 trang và đồng bộ KPI theo hồ sơ đang mở ở Đợt 1
- [x] Phân định rõ phạm vi `#acceptAllBtn` (trang đang xem) vs nút duyệt nhóm (toàn hồ sơ) ở Đợt 1 & Đợt 2

#### Impact on Phases
- Phase 1: Bổ sung cập nhật `frontend/Dlp.jsx`, chốt cách dùng `pymupdf` ngoài Git, mặc định mở `sample-multipage-vn`, và giới hạn `#acceptAllBtn` ở trang đang xem.
- Phase 2: Làm rõ nút duyệt nhóm tác động toàn bộ các trang thuộc nhóm đang lọc và cập nhật `frontend/Dlp.jsx` sang `score` + `isCalibratedProbability: false`.

### Whole-Plan Consistency Sweep
- Files reread: plan.md, phase-01-viewer-geometry-fixtures.md, phase-02-inspector-lock-gate-adapter.md
- Decision deltas checked: 4
- Reconciled stale references: 0 (all 4 deltas propagated cleanly across plan.md, Phase 1, and Phase 2)
- Unresolved contradictions: 0

## Red Team Review

### Session — 2026-12-04
**Reviewers:** Security Adversary (Fact Checker) + Assumption Destroyer (Fact Checker)
**Findings:** 14 (13 accepted, 1 rejected)
**Severity breakdown:** 6 Critical, 6 High, 2 Medium

| # | Finding | Severity | Disposition | Applied To |
|---|---------|----------|-------------|------------|
| 1 | `Studio` unmount làm mất trạng thái duyệt & `reviewAdapter` thiếu hợp đồng `async` | Critical | Accept | Phase 1 & 2 |
| 2 | Cổng khóa duyệt vẫn mở khi còn vùng `Chờ duyệt` (`pending > 0`) | Critical | Accept | Phase 2 |
| 3 | "Giữ nguyên cả nhóm" toàn hồ sơ âm thầm bỏ che trang đã xác nhận | Critical | Accept | Phase 2 |
| 4 | CSS `justify-content: center`, giới hạn `595px` & thiếu `touch-action: none` làm vỡ zoom/xoay/mobile | Critical | Accept | Phase 1 |
| 5 | Bỏ qua cổng khóa & bản `SUPERSEDED` qua `/#dlp`, xung đột với `fixtures.js` và test cũ | Critical | Accept | Phase 1 & 2 |
| 6 | Hợp đồng BE chưa có `expected_revision_no`, `reviewed_pages`, `page_number` & CSRF cookie | Critical | Accept | plan.md & Phase 2 |
| 7 | Dữ liệu mẫu có khung phụ chồng sai khác nhóm & gắn tự động lên chữ viết tay | High | Accept | Phase 1 |
| 8 | Chưa có hồ sơ mẫu `quality === 'FAILED'` để kiểm thử biểu ngữ lỗi & Lock Gate | High | Accept | Phase 1 & 2 |
| 9 | Tái sử dụng `stampName(index)` cũ dán sai nhãn PII theo vị trí mảng | High | Accept | Phase 1 |
| 10 | Nguy cơ crash khi `selected === null` (Trang 3 trống, lọc 0 kết quả, xóa vùng cuối) | High | Accept | Phase 1 & 2 |
| 11 | Xử lý `401` xóa PII state / `403` / `409`, `csrf_token`, `previewUrl` allowlist & `Dlp.jsx` allowlist không PII | High | Accept | Phase 2 |
| 12 | Kéo resize thiếu chặn kích thước tối thiểu `12×8 pt` và chống lật ngược `x0 < x1`, `y0 < y1` | Medium | Accept | Phase 1 & 2 |
| 13 | Cài `pymupdf` không ghim phiên bản & thiếu đối chiếu `sha256` trước khi render PNG | Medium | Accept | Phase 1 |
| 14 | Gắn thẻ `<meta>` CSP cứng trong `index.html` & dựng lại 4 PDF mới thay mẫu synthetic | High | Reject | — (CSP preview thuộc HTTP header BE; 4 PDF là synthetic và đã tách nạp động ở `mock`) |

### Whole-Plan Consistency Sweep
- Files reread: plan.md, phase-01-viewer-geometry-fixtures.md, phase-02-inspector-lock-gate-adapter.md
- Decision deltas checked: 13
- Reconciled stale references: 0 (top-level prose, Phase 1, and Phase 2 reconciled cleanly after all 13 fixes)
- Unresolved contradictions: 0

## Điều chỉnh sau triển khai (Amendments — 2026-12-06)

Các thay đổi được người dùng phê duyệt bổ sung sau khi nghiệm thu Đợt 2:
1. **Tự động ghi nhận mở xem từng trang thay cho checkbox thủ công:** Bỏ `#pageReviewedCheckbox` theo yêu cầu người dùng (Chọn phương án 2 trong 3 phương án), thay bằng tự động ghi nhận `reviewedPages[pageNumber] = true` ngay khi mở/lật sang trang không bị `FAILED`; vẫn chặn **Khóa duyệt** nếu còn trang chưa mở xem (như Trang 2 chữ viết tay hoặc Trang 3 trống), còn vùng `Chờ duyệt`, hoặc còn trang `FAILED`.
2. **Phím tắt bàn phím Studio & Undo/Redo (`studioShortcuts.js`):** Bổ sung bộ phím tắt chuẩn theo `event.code` (an toàn với bộ gõ Unikey/EVKey), nút hoàn tác/làm lại trên thanh công cụ (`#undoBtn`, `#redoBtn`), tổ hợp `Ctrl+Z` / `Ctrl+Y` theo từng hồ sơ (tối đa 30 bước, xóa & chặn khi đã `LOCKED`), nhãn `<kbd>` chỉ hiển thị trên desktop, và hộp thoại tra cứu `?` (`#shortcutHelpDialog`).
3. **Phạm vi tệp trong PR #33:** Ngoài `frontend/`, PR đính kèm thêm các tệp tài liệu kế hoạch và nhật ký triển khai dưới `plans/` phục vụ truy vết thiết kế và kiểm định.
4. **Sửa lỗi theo review PR #33:** Chuẩn hóa map trạng thái 2 chiều `PROPOSED`/`ACCEPTED`/`REJECTED`/`MANUAL` khớp `app/contracts/api.py`, chặn vòng lặp `markPageViewed` khi API lỗi, an toàn khởi tạo `http` mode khi không có `DEFAULT_DOC_ID`, chống click no-op làm `SUPERSEDED`, chống race condition khi đổi hồ sơ, làm chặt `isAllowedPreviewUrl` chống backslash/control chars, chuẩn hóa `locked_revision`, và trạng thái DLP trung lập khi chưa khóa.
