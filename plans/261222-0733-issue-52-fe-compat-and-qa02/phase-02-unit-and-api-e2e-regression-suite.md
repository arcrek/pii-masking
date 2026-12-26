---
phase: 2
title: "Bổ sung Unit Tests & Playwright API E2E Hồi quy"
status: completed
priority: P1
effort: "3h"
dependencies: [1]
---

# Phase 2: Bổ sung Unit Tests & Playwright API E2E Hồi quy

## Goal

Bao phủ toàn bộ logic mới ở Phase 1 bằng unit tests (`node --test`) và 5 kịch bản Playwright API E2E độc lập (`Test E1`, `Test E2`, `Test E3`, `Test E4a`, `Test E4b`) chạy ổn định trên cả `desktop` lẫn `mobile`, bảo đảm 5/5 cổng kiểm chứng CI local đều xanh. <!-- Red Team 2026-12-22: F10 -->

## Files to Modify

- Modify: `frontend/unit/apiClient.test.js`
- Modify: `frontend/tests/api-errors.spec.js`

## Tasks & Steps

1. **Mở rộng Unit Tests trong `frontend/unit/apiClient.test.js`:**
   - **Kiểm thử `reviewAdapter`:**
     - `loadReviewDocument` giữ `entityId` cho vùng `auto` và `null` cho vùng `manual`.
     - `saveReviewDecisions` gửi `PATCH` body **không chứa key `entity_id`** (khớp `extra="forbid"`).
     - `getDocumentVerification` chấp nhận `export_id: null` ở trạng thái `FAIL`/`INCONCLUSIVE` và bảo toàn `details.checks`.
     - `normalizeQueueDocument` chuẩn hóa `SCANNED_FLATTENED` thành `'SCANNED'`.
   - **Kiểm thử `regionHelpers`:**
     - Hai vùng auto có `visualRects` trùng nhau hoàn toàn nhưng khác `entityId` được remap chính xác qua `remapSelectedRegionId`, `resolveTargetRegionId`, và `remapSnapshotRegionsForCurrent` (không báo mơ hồ).
   - **Kiểm thử `dlpHelpers` & `reviewAdapter` edge cases:** <!-- Red Team 2026-12-22: F1, F2, F7 -->
     - `normalizeExportArtifact` / `normalizeVerificationReport`: `revision_no` thiếu, `0`, hoặc chuỗi không hợp lệ trả `revisionNo: null` (không fallback `1`).
     - Ma trận fail-closed `resolveEffectiveDlpStatus`: `PASS+PASS → PASS`, `PASS+INCONCLUSIVE → INCONCLUSIVE`, `PASS+FAIL → FAIL`, `null+INCONCLUSIVE → INCONCLUSIVE`, `PASS` thiếu `exportId` hoặc lệch `exportId` → `INCONCLUSIVE`, giá trị lạ → `INCONCLUSIVE`, và ca export cũ `PASS` ghép verification mới `FAIL`/`INCONCLUSIVE` luôn cho `FAIL`/`INCONCLUSIVE`.
     - `extractVerificationChecks`: sắp xếp đúng thứ tự `VER-01`, `VER-02`, `VER-03`, `VER-04`, `VER-06`, `VER-SUBPROCESS`, `VER-07`; trả `null` khi `details.checks` vắng.
     - `deriveDlpSummaryRowStatuses`: khi `effectiveStatus` là `FAIL` hoặc `INCONCLUSIVE` (hoặc vắng `matchingVerification`/`matchingExport`), cả 3 hàng 1–3 tuyệt đối không trả `'PASS'`; và mã mới như `VER-07: FAIL` làm Hàng 3 fail-closed.
     - `formatPageWarning`: ánh xạ đúng 12+ mã cảnh báo thực tế của OCR/worker (`UNTRUSTED_INVISIBLE_OCR_LAYER`, `VECTOR_ONLY_NO_SELECTABLE_TEXT`, `OCR_ENGINE_ERROR`, `OCR_TIMEOUT`, `ML_DEGRADED_RULE_ONLY`, v.v.), ẩn chuỗi `UNMAPPED_ENTITY_SPAN:*`, loại bỏ control chars, và giữ nguyên văn chuỗi hợp lệ tùy biến.

2. **Thêm 5 block `test(...)` Playwright API E2E độc lập trong `frontend/tests/api-errors.spec.js`:** <!-- Red Team 2026-12-22: F1, F2, F7, F9, F10 -->
   - **Test E1 (`entity_id` UUID rotation & `PATCH` payload hygiene):**
     - Mock `/review` trả 2 vùng `auto` cùng tọa độ khác `entity_id`. Bấm ẩn vùng 1, bắt payload `PATCH /review` kiểm tra `Object.hasOwn(regionPayload, 'entity_id') === false`. Mock response trả `region_id` mới đã xoay vòng, kiểm tra chọn vùng và Undo/Redo giữ đúng vùng mục tiêu.
   - **Test E2 (`Dlp.jsx` fail-closed `FAIL`/`INCONCLUSIVE`, `export_id: null`, no-fallback, stale state clear & `VER-01..06`):**
     - Nhánh 1 (`INCONCLUSIVE`, `exports: []`, `verification.export_id: null`, `checks` gồm `VER-01..04`, `VER-06`, `VER-SUBPROCESS`): assert `#downloadExportBtn` disabled, `0` badge `.badge--success` trên bảng tổng hợp 3 hàng, `#dlpVerificationChecks` hiển thị đủ các mã chốt + trạng thái + `leak_count`.
     - Nhánh 2 (`FAIL` dù có artifact cũ + lệch `export_id`): kiểm chứng cả `verification.export_id: null` VÀ `verification.export_id` mới khác `export_id` của artifact `PASS` đang có trong `/exports`, plus ca `matchingVerification` là `null` hoặc `/verification` lỗi `503` (kể cả khi trước đó từng tải doc PASS khác) — assert xóa state DLP cũ, không fallback artifact, `0` badge `.badge--success`, `#downloadExportBtn` disabled, fallback primitive không dump JSON `checks` thô, và `detail` không lộ raw PII.
     - Nhánh 3 (`PASS` với đủ `VER-01..06 PASS` + export artifact khớp `export_id`): assert cả 3 hàng đều `.badge--success` và `#downloadExportBtn` enabled.
   - **Test E3 (`OCR-08` warnings trên Studio & Queue, `#pageErrorBanner`, `quality: 'FAILED'`, deduplication & XSS safe):** <!-- Peer Review 2026-12-22: R3, R4 -->
     - Trang 1 `quality: 'OK'` có `warnings: ['ML_DEGRADED_RULE_ONLY']` → `#pageWarningBanner` hiển thị thông điệp tiếng Việt tương ứng; ca có `has_untrusted_ocr_layer: true` + `warnings: ['UNTRUSTED_INVISIBLE_OCR_LAYER']` chỉ hiện 1 cảnh báo không trùng lặp.
     - Trang 2 `quality: 'NEEDS_ATTENTION'` có `warnings: []` → `#pageWarningBanner` hiển thị fallback không rỗng và `#docAttentionPagesSummary` liệt kê đúng số trang cần chú ý (gồm cả trang **`quality: 'FAILED'`** kèm `#pageErrorBanner` được định dạng tiếng Việt).
     - Trên **Queue** (chạy trên cả `desktop` và `mobile`): mock `/documents` trả tài liệu có `error_page: 2, error_reason: 'OCR_TIMEOUT'` → xác nhận Queue hiển thị đúng số trang lỗi (`Trang 2` / `[data-error-page="2"]`) cùng thông điệp tiếng Việt đã chuẩn hóa qua `formatPageWarning` trên cả bảng desktop (`QueueRow`) lẫn thẻ mobile (`QueueCard`), mà **không** phát sinh request `GET /review` thừa cho từng dòng danh sách.
     - Thử thêm warning chứa chuỗi `<img src=x onerror=window.__xss=1>` → assert render dưới dạng text thuần (`0` phần tử `img` bên trong `#pageWarningBanner`, `window.__xss === undefined`).
   - **Test E4a (`ANALYZE` & `409 ANALYSIS_ALREADY_IN_PROGRESS` auto-poll recovery trên Studio + Queue):**
     - Trong ~12s (<30s): khi đang mở Studio, thao tác `PATCH /review` (và thử `POST /exports`) trả `409` với `error_code: 'ANALYSIS_ALREADY_IN_PROGRESS'` → hiện `#studioErrorBanner`, tự kích hoạt polling `/jobs` với `job_type: 'ANALYZE'` (`RUNNING` → `SUCCEEDED`) → đồng bộ lại `/documents` + `/review` mới nhất và dừng polling sau `SUCCEEDED`; chuyển/kiểm tra Queue trên cả `desktop` và `mobile` xác nhận `.queue-job-meta[data-job-type="ANALYZE"]` hiển thị đúng nhãn `Phân tích` và trạng thái `Đang chạy` → `Hoàn tất`.
   - **Test E4b (`PAGE_RETRY` tương lai, trạng thái retry trên Queue desktop/mobile & giữ `errorMessage` khi `FAILED`):**
     - Trong ~12s (<30s): polling `/jobs` với `job_type: 'PAGE_RETRY'` chuyển `RUNNING` → `FAILED` (kèm `error_message` không PII) → đồng bộ lại Studio và giữ thông điệp lỗi sạch trong `#studioErrorBanner` (không bị `fetchAndActivateDoc` xóa mất), đồng thời xác nhận trên cả `desktop` lẫn `mobile` Queue hiển thị `.queue-job-meta[data-job-type="PAGE_RETRY"]` (`Phân tích lại trang: Thất bại`) và thông điệp lỗi sạch đã chuẩn hóa.

3. **Chạy đủ 5 cổng kiểm chứng CI local và ghi nhận số liệu thực tế:**
   - Chạy lần lượt 5 lệnh bên dưới, kiểm tra `0` lỗi console/pageerror và `0` secret leak.

## Todo

- [x] Thêm unit tests cho `entityId`, `export_id: null`, `revisionNo: null`, `SCANNED_FLATTENED`, `regionHelpers` trùng tọa độ khác `entityId`, và toàn bộ `dlpHelpers` (gồm `VER-07`, 12+ mã warning, sanitize) vào `frontend/unit/apiClient.test.js`.
- [x] Thêm 5 block Playwright API E2E (`Test E1`, `Test E2`, `Test E3` với `quality: 'FAILED'` + Queue `errorPage`, `Test E4a`, `Test E4b` gồm Queue retry trên desktop & mobile) vào `frontend/tests/api-errors.spec.js`.
- [x] Chạy pass đủ 5/5 cổng CI local (`test:unit`, `build`, `test:e2e`, `test:e2e:api`, `check_secrets.py`).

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

- Toàn bộ unit tests mới và cũ pass 100%.
- Cả 5 block E2E mới (`Test E1`, `Test E2`, `Test E3`, `Test E4a`, `Test E4b`) pass ổn định trên cả `desktop` và `mobile` dưới ngưỡng 30s mỗi test, bao gồm kiểm chứng `quality: 'FAILED'` và `OCR-08` (`errorPage` + retry state) trên Queue.
- `check_secrets.py` trả exit `0` với `0` issues.

## Risks

- **Rủi ro:** Chu kỳ poll 3.5s trong E2E retry/polling có thể chạm timeout 30s trên viewport `mobile` nếu dồn nhiều kịch bản vào một test.
- **Giảm thiểu:** Đã tách `Test E4a` (`ANALYZE` 409 → `SUCCEEDED`) và `Test E4b` (`PAGE_RETRY` → `FAILED` banner) thành 2 test độc lập; mỗi test chỉ thiết kế 2 vòng poll (~7–10s) cộng tối đa `4200ms` ở cuối (`~11–14s`), an toàn xa dưới ngưỡng `30s`.
