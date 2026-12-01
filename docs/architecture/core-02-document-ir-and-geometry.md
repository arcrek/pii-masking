# CORE-02: Document IR & Hệ tọa độ PDF

Owner: Nguyễn Tuấn Vinh (`SE3`) | Reviewer: `SE4` | Phối hợp: `SE1`
Code: `app/contracts/document_ir.py`, `app/contracts/geometry.py` | Tests: `tests/test_phase01_contracts.py`

## 1. Hợp đồng dữ liệu (`Document IR`)

- `PageIR`: chứa `classification` (`NATIVE` | `SCANNED_FLATTENED` | `MIXED`), `quality` (`OK` | `NEEDS_ATTENTION` | `FAILED`), `mediabox`, `cropbox`, `rotation_deg`, `has_untrusted_ocr_layer`, `normalized_text`, `tokens`, `entities`, `regions`, `warnings`.
- `TokenIR`: word/token với `char_start..char_end` trỏ vào `normalized_text`, `visual_bbox` theo hệ visual `CropBox`, `source` (`native` | `ocr`), `ocr_confidence`.
- `CanonicalEntity`: span từ ML/rules (`raw_label`, `canonical_group`, `char_start..char_end`, `score`, `source`, `model_version`).
- `RegionPayload`: vùng duyệt/redaction gắn `entity_id` (`None` nếu vẽ tay), `visual_rects` (mỗi dòng 1 rect cho entity xuống dòng), `status` (`PROPOSED` | `ACCEPTED` | `REJECTED` | `MANUAL`), `provenance` (`auto` | `manual`).

## 2. Đơn vị & 4 hệ tọa độ (ngưỡng sai số `<= 1.5 pt`)

Đơn vị chuẩn: **PDF points** (`1 pt = 1/72 inch`).

1. **Visual rotated `CropBox` (lưu DB, gửi FE SVG viewer, `pdfplumber`, `pdftoppm -cropbox`):**
   - Gốc `(0, 0)` ở góc trên-trái `CropBox` sau khi xoay `/Rotate`, `x` sang phải, `y` xuống dưới (`0 <= x0 < x1 <= visual_width`, `0 <= y0 < y1 <= visual_height`).
   - Zoom/xoay trên FE chỉ thay đổi góc nhìn, không sửa tọa độ đã lưu.
2. **Unrotated `CropBox` (PyMuPDF `get_text("rawdict")`, `add_redact_annot()`):**
   - Gốc `(0, 0)` ở góc trên-trái `CropBox` trước khi xoay (`unrot_width = cx1 - cx0`, `unrot_height = cy1 - cy0`).
   - Đổi qua lại bằng `unrot_to_visual_rect` và `visual_to_unrot_rect` (hoặc `PageTransforms`).
3. **Raster OCR (`DPI = 300`, có thể kèm deskew OpenCV):**
   - `scale = dpi / 72.0` (~`4.1667 px/pt`).
   - `cv2.getRotationMatrix2D` trả về ma trận cột 2x3, khi đưa sang row-vector `AffineMatrix2D` cần transpose block 2x2 (`from_opencv_2x3`).
   - Chiều ngược về visual `CropBox`: `pixel_to_visual = (~M_deskew) @ (~M_scale)`.
4. **ISO 32000-1 PDF user space (gốc dưới-trái `MediaBox`, `y` hướng lên):**
   - Với `mediabox = [mx0, my0, mx1, my1]` và PyMuPDF `cropbox = [cx0, cy0, cx1, cy1]` (`cx0` đã bao gồm offset `mx0` nếu có): `pdf_x = cx0 + ux`, `pdf_y = my1 - (cy0 + uy)`.

## 3. Ví dụ thực tế

### Trang xoay 90° có `CropBox` lệch gốc + OCR 300 DPI
- `MediaBox = [0, 0, 612, 792]`, `CropBox = [50, 60, 562, 732]` -> `unrot = 512 x 672 pt`.
- `/Rotate = 90` -> `visual = 672 x 512 pt`.
- Vùng `UnrotRect(100, 120, 200, 160)`:
  - Sang visual `CropBox`: `VisualRect(512.0, 100.0, 552.0, 200.0)` (`vx = 672 - uy`, `vy = ux`).
  - Sang ISO PDF user space: `(150.0, 572.0, 250.0, 612.0)`.
  - Sang 300 DPI pixel (không nghiêng): `(2133.33, 416.67, 2300.00, 833.33) px`.

### Thực thể nhiều dòng (`ADDRESS`)
```text
Dia chi: 123 Nguyen Trai,\nThanh Xuan, Ha Noi
```
- Dòng 1 (`y = 100..114`): `123` `[120, 100, 142, 114]`, `Nguyen` `[146, 100, 192, 114]`, `Trai,` `[196, 100, 224, 114]`.
- Dòng 2 (`y = 118..132`): `Thanh` `[72, 118, 108, 132]`, `Xuan,` `[112, 118, 144, 132]`, `Ha` `[148, 118, 166, 132]`, `Noi` `[170, 118, 192, 132]`.
- Qua `merge_line_rects()` thu được 2 rect theo từng dòng: `[[120.0, 100.0, 224.0, 114.0], [72.0, 118.0, 192.0, 132.0]]` thay vì gộp thành 1 hộp lớn đè lên lề trái.
