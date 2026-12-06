# Nhật ký kỹ thuật: Hoàn thành Đợt 1 — Khung xem ảnh nhiều trang chuẩn tọa độ & bộ mẫu

- **Ngày:** 2026-12-04
- **Nhánh:** `main` (`f51bdb2`)
- **Kế hoạch liên quan:** [plan.md](../261204-1641-studio-viewer-review-upgrade/plan.md) · [phase-01-viewer-geometry-fixtures.md](../261204-1641-studio-viewer-review-upgrade/phase-01-viewer-geometry-fixtures.md)

## Thay đổi đã thực hiện (100% trong `frontend/`)

1. **Xuất bộ ảnh mẫu 150 DPI (`frontend/assets/samples/`):**
   - Tạo `.venv` cục bộ (gitignored), cài `pymupdf-1.28.2`, đối chiếu `sha256` 4 PDF mẫu và xuất `native-p1.png`, `handwriting-p2.png`, `rotated-90.png` (`1754×1241`), `mixed-vn.png`, kèm trang trống 0 PII `blank-p3.png`.
2. **Dữ liệu & hàm chuẩn hóa tọa độ:**
   - Tạo [frontend/regionHelpers.js](../../frontend/regionHelpers.js): `stampName(region, index)` gắn nhãn theo đúng `canonicalGroup`, cùng bộ chuẩn hóa tọa độ dùng chung (`normalizeRect`, `clampResizedRect`, `moveRect`) chống lật ngược và giữ tối thiểu `12 × 8 pt`.
   - Tạo [frontend/sampleDocuments.js](../../frontend/sampleDocuments.js): 4 bộ hồ sơ (`sample-multipage-vn`, `rotated-90-vn`, `mixed-stamped-vn`, `failed-page-vn`) đã lọc nhãn loại trừ và bỏ khung trùng chuỗi chéo nhóm, bổ sung `DATE` & `PHONE` từ text thực trên trang in, giữ `regions: []` trên Trang 2 chữ viết tay và Trang 3 trống.
3. **Khung xem ảnh & đồng bộ giao diện:**
   - Tạo [frontend/PageViewerCanvas.jsx](../../frontend/PageViewerCanvas.jsx): hiển thị ảnh trang + `<svg id="studioSvg">` đa dòng (`visualRects[]`), xoay góc nhìn `0°/90°/180°/270°` với khung bao hoán đổi kích thước, vẽ mới / kéo / resize 4 góc qua `getScreenCTM().inverse()`, gắn class `.region-box` trên rect chính.
   - Cập nhật [frontend/studio.css](../../frontend/studio.css), [frontend/App.jsx](../../frontend/App.jsx), [frontend/Studio.jsx](../../frontend/Studio.jsx), [frontend/fixtures.js](../../frontend/fixtures.js), [frontend/Dlp.jsx](../../frontend/Dlp.jsx), và xóa [frontend/ContractPage.jsx](../../frontend/ContractPage.jsx).

## Bằng chứng kiểm thử

- `npm --prefix frontend run build` (`vite build`): **0 lỗi** (409ms–693ms), đóng gói đủ 5 ảnh PNG mẫu.
- `$env:PLAYWRIGHT_CHANNEL = 'chrome'; npm --prefix frontend run test:e2e`: **20/20 passed** trên cả `desktop` (`1440×900`) và `mobile` (`390×844`, `hasTouch: true`), bao gồm test đa trang, trang trống 0 PII, trang xoay 90°, zoom `50%–300%`, đối chiếu tọa độ 4 góc xoay `<= 2.0 pt`, chống lật ngược khi resize và xuất biên bản DLP không chứa PII thô.

## Bước tiếp theo

Triển khai **Đợt 2** ([phase-02-inspector-lock-gate-adapter.md](../261204-1641-studio-viewer-review-upgrade/phase-02-inspector-lock-gate-adapter.md)) khi người dùng xác nhận: bảng lọc/duyệt nhanh 6 nhóm, điểm tham khảo không `%`, cổng khóa duyệt (`pending === 0` + xác nhận từng trang), khóa tải `SUPERSEDED` ở `Dlp.jsx`, và tách `frontend/reviewAdapter.js`.
