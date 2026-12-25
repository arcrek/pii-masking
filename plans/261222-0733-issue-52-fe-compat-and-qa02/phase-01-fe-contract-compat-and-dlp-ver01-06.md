---
phase: 1
title: "Tương thích Contract FE (#40/#41/BE-06/OCR-08/VER-01..06) & Sửa Badge Dlp.jsx"
status: completed
priority: P1
effort: "4h"
dependencies: []
---

# Phase 1: Tương thích Contract FE (`#40`/`#41`/`BE-06`/`OCR-08`/`VER-01..06`) & Sửa Badge `Dlp.jsx`

## Goal

Đồng bộ toàn bộ tầng adapter và UI Frontend (`reviewAdapter.js`, `dlpHelpers.js`, `Dlp.jsx`, `Studio.jsx`, `Queue.jsx`, `App.jsx`, `studio.css`) với hợp đồng Pydantic/worker thực tế từ PR `#61`, `#63`, `#64`, đồng thời vá dứt điểm lỗi badge xanh hàng 1–2 ở `frontend/Dlp.jsx` đã hoãn từ PR #60.

## Files to Create / Modify

- Create: `frontend/dlpHelpers.js`
- Modify: `frontend/reviewAdapter.js` (`:52-95`, `:213-229`, `:339-376`, `:467-496`) <!-- Red Team 2026-12-22: F1, F2, F7, F9 -->
- Modify: `frontend/Dlp.jsx` (`:23-52`, `:91-117`, `:259-370`)
- Modify: `frontend/Studio.jsx` (`:542-546`, `:740-801`)
- Modify: `frontend/Queue.jsx` (`:78-109`)
- Modify: `frontend/App.jsx` (`:473-618`, `:922-939`, `:1331-1335`, `:1506-1510`, `:1670-1674`)
- Modify: `frontend/studio.css` (sau `:1636` — bổ sung styles cho `.dlp-checks-table`, `.dlp-checks-meta`, `.dlp-findings-list`, `.page-attention-pill`)

## Tasks & Steps

1. **Tạo nhánh làm việc tách biệt PR #60:**
   - Kiểm tra `git fetch origin` xem PR #60 đã merge vào `origin/main` chưa.
   - Nếu đã merge: `git checkout -b feat/fe-issue52-compat-and-qa02 origin/main`.
   - Nếu PR #60 chưa merge: tạm rẽ từ `feat/fe-pr38-jobs-exports-delete` (`b69ea7a`) bằng `git checkout -b feat/fe-issue52-compat-and-qa02 b69ea7a` (tuyệt đối không commit vào `feat/fe-pr38-jobs-exports-delete`), và ghi chú rebase lại lên `origin/main` sau khi `#60`, `#61`, `#63`, `#64` merge.

2. **Chuẩn hóa DTO trong `frontend/reviewAdapter.js`:**
   - **`normalizeRegion` (`:213-229`):** Bổ sung `entityId: r.entityId ?? r.entity_id ?? null` để kích hoạt nhánh `if (region.entityId) return 'entity:' + region.entityId` vốn có sẵn trong `frontend/regionHelpers.js:84`.
   - **`saveReviewDecisions` (`:339-376`):** Kiểm chứng chỉ serialize `{ region_id, page_number, status, canonical_group, visual_rects }` trong body `PATCH /api/v1/documents/{id}/review` — tuyệt đối không gửi `entity_id` (khớp `RegionUpdatePayload` `extra="forbid"` tại `app/contracts/api.py`).
   - **`normalizeExportArtifact` & `normalizeVerificationReport` (`:493-520`):** Đổi `exportId: normalizeOptionalId(raw?.exportId ?? raw?.export_id)` để chấp nhận đúng `export_id: null` khi backend/worker ghi nhận `FAIL` hoặc `INCONCLUSIVE` (`app/contracts/api.py:259`), và parse `revisionNo` nghiêm ngặt thành số nguyên dương (`parseStrictPositiveInt`, tuyệt đối **không** fallback về `1` khi thiếu/lỗi để tránh gắn nhầm báo cáo của revision cũ). <!-- Red Team 2026-12-22: F1 -->
   - **`normalizeQueueDocument` (`:52-95`):** Chuẩn hóa `pageType` sao cho `'SCANNED_FLATTENED'` hiển thị gọn là `'SCANNED'` (phòng trường hợp endpoint hoặc payload cũ trả `SCANNED_FLATTENED` thô).

3. **Tạo module thuần `frontend/dlpHelpers.js` (0 phụ thuộc React):** <!-- Red Team 2026-12-22: F1, F2, F7 -->
   - `resolveEffectiveDlpStatus(matchingExport, matchingVerification)`: tổng hợp trạng thái theo nguyên tắc fail-closed **`FAIL > INCONCLUSIVE > PASS`**:
     - Thu thập trạng thái từ `matchingExport?.verificationStatus` và `matchingVerification?.overallStatus` (nếu có); trả `null` khi cả hai đều vắng; chuẩn hóa mọi giá trị lạ ngoài `{PASS, FAIL, INCONCLUSIVE}` về `'INCONCLUSIVE'`.
     - Nếu báo cáo `matchingVerification?.overallStatus === 'PASS'` nhưng `matchingVerification.exportId` rỗng/`null` hoặc không khớp `matchingExport?.exportId`, ép kết quả về `'INCONCLUSIVE'` để chặn mở khóa tải file khi thiếu artifact xác thực.
   - `extractVerificationChecks(verification)`: đọc `verification?.details?.checks`; trả `null` nếu `details.checks` không tồn tại hoặc rỗng; ngược lại sắp xếp theo thứ tự ưu tiên `VER-01`, `VER-02`, `VER-03`, `VER-04`, `VER-06` rồi các mã phụ (`VER-SUBPROCESS`, `VER-07`, v.v.) theo bảng chữ cái. Mỗi phần tử trả về `{ code, label, status, leakCount, findingsCount, findings }` (trong `findings` chỉ trích các trường không PII: `category`, `pageNumber`, `detail`).
   - `deriveDlpSummaryRowStatuses({ matchingExport, matchingVerification, effectiveStatus, checks })`: suy diễn trạng thái fail-closed thống nhất cho 3 hàng của bảng tổng hợp ở API mode:
     - Khi `effectiveStatus === 'FAIL'` hoặc `'INCONCLUSIVE'`, hoặc thiếu `matchingExport`/`matchingVerification`, **tuyệt đối không hàng nào (kể cả hàng 1, 2, 3) được trả `'PASS'`** (bất kỳ chốt nào đang `'PASS'` nhưng trạng thái tổng hợp chưa `'PASS'` phải hạ xuống `'INCONCLUSIVE'`/`'FAIL'` đồng nhất).
     - Hàng 1 (*Cắt bỏ luồng ký tự Vector PDF*): đọc theo `VER-01` nếu có trong `checks`, áp ràng buộc fail-closed trên `effectiveStatus`.
     - Hàng 2 (*Dọn sạch Metadata, XMP & Annotations*): đọc theo `VER-03` nếu có trong `checks`, áp ràng buộc fail-closed như Hàng 1.
     - Hàng 3 (*Quét đối kháng Re-OCR 300 DPI sau xuất*): tổng hợp fail-closed toàn bộ các `checks` còn lại ngoài `VER-01` và `VER-03` (bao gồm `VER-02`, `VER-04`, `VER-06`, `VER-SUBPROCESS`, và mọi mã mới như `VER-07`), fallback về `effectiveStatus`.
   - `formatPageWarning(rawWarning)`: chuẩn hóa chuỗi (loại bỏ ký tự điều khiển ANSI/ASCII control chars), ẩn mọi thông điệp dạng `UNMAPPED_ENTITY_SPAN:*` thành cảnh báo không PII, ánh xạ đầy đủ 12+ mã cảnh báo thực tế của OCR/worker (`UNTRUSTED_INVISIBLE_OCR_LAYER`, `VECTOR_ONLY_NO_SELECTABLE_TEXT`, `EMPTY_PAGE_NO_TEXT_OR_IMAGE`, `EMPTY_NATIVE_TEXT`, `NATIVE_EXTRACTION_FAILED`, `SCANNED_EXTRACTION_FAILED`, `OCR_ENGINE_ERROR`, `OCR_TIMEOUT`, `OCR_EXTRACTION_FAILED`, `OCR_ENGINE_UNAVAILABLE`, `LOW_OCR_CONFIDENCE`, `EMPTY_IMAGE_PAGE`, `ML_DEGRADED_RULE_ONLY`, cùng `GARBLED_TEXT` / `HANDWRITING_SUSPECTED`) sang thông điệp tiếng Việt ngắn gọn; giữ nguyên chuỗi đã `trim()` (không chứa control chars) cho các cảnh báo khác.

4. **Nâng cấp `frontend/Dlp.jsx`, `frontend/App.jsx` (`refreshDlpState`), & `frontend/studio.css`:** <!-- Red Team 2026-12-22: F1, F2 -->
   - Trong `App.jsx` (`refreshDlpState`): thêm nhánh `catch` (hoặc clear ngay khi đổi `activeDocId` / request lỗi 4xx-5xx) gọi `setDlpExports([])` và `setDlpVerification(null)` để không bao giờ giữ lại state DLP cũ của hồ sơ/phiên trước trên UI khi tải lại thất bại.
   - Trong `Dlp.jsx`:
     - Import `{ resolveEffectiveDlpStatus, extractVerificationChecks, deriveDlpSummaryRowStatuses }` từ `./dlpHelpers`.
     - Sửa quy tắc khớp `matchingVerification` & `matchingExport` (`:23-36`) theo hướng fail-closed tuyệt đối:
       - Khớp `matchingVerification` thuần theo `!isMockMode && verification && isLocked && verification.documentId === activeDocId && verification.revisionNo !== null && verification.revisionNo === revision.revisionNo`.
       - Chọn `matchingExport`: nếu `matchingVerification` tồn tại và `matchingVerification.exportId` khác rỗng, **chỉ** khớp `exportsList.find((item) => item.documentId === activeDocId && item.revisionNo === revision.revisionNo && item.exportId === matchingVerification.exportId)` (tuyệt đối **không fallback** sang artifact khác); nếu `matchingVerification` tồn tại nhưng `matchingVerification.exportId` là `null`/rỗng, đặt `matchingExport = null`; chỉ khi chưa có `matchingVerification` mới lấy export mới nhất khớp `(activeDocId, revision.revisionNo)`.
     - Tính `apiEffectiveStatus = resolveEffectiveDlpStatus(matchingExport, matchingVerification)`.
     - Siết `canDownload` ở API mode yêu cầu đồng thời: `Boolean(isLocked && matchingVerification && matchingExport && apiEffectiveStatus === 'PASS' && matchingExport.verificationStatus === 'PASS' && matchingVerification.overallStatus === 'PASS' && Boolean(matchingVerification.exportId) && matchingVerification.exportId === matchingExport.exportId && !exportJobActive && !dlpLoading && !dlpDownloading)`.
     - Bổ sung nhánh hiển thị mô tả phù hợp cho `apiEffectiveStatus === 'FAIL'` hoặc `'INCONCLUSIVE'` ngay cả khi `matchingExport` vắng (`export_id: null`).
     - Sửa bảng tổng hợp 3 hàng (`:282-370`) ở API mode dùng `deriveDlpSummaryRowStatuses(...)` với các trạng thái chuẩn (`Chờ khóa` / `Đang chạy` / `Chờ kiểm định` / `Đạt` (`badge--success`) / `Chưa rõ` (`badge--danger`) / `Chặn` (`badge--danger`)); **giữ nguyên hoàn toàn nhánh `isMockMode`** để không ảnh hưởng `studio.spec.js`.
     - Nâng cấp `#dlpVerificationDetails` (`:259-271`): hiển thị khi `!isMockMode && (Boolean(verificationChecks) || verificationEntries.length > 0)`. Khi `extractVerificationChecks(matchingVerification)` khác `null`, render thanh meta (`verifier_version`, `total_leak_count`) + bảng `<table id="dlpVerificationChecks" className="data-table dlp-checks-table">` hiển thị từng chốt `VER-01..06` (`code`, `label`, badge trạng thái, `leakCount`, `findingsCount` + tóm tắt findings không PII); khi `checks` vắng, lọc `verificationEntries` chỉ render các cặp primitive (`typeof val !== 'object' && key !== 'checks'`) để tránh dump JSON lồng nhau thô vào DOM nhưng vẫn giữ tương thích ngược với test cũ (`metadata_purged`).
   - Trong `frontend/studio.css` (sau `:1636`): thêm styles gọn cho `.dlp-checks-table`, `.dlp-checks-meta`, `.dlp-findings-list`, `.page-attention-pill`.

5. **Sửa hiển thị cảnh báo `OCR-08` & `#pageErrorBanner` trong `frontend/Studio.jsx` (`:542-546`, `:740-801`):** <!-- Red Team 2026-12-22: F7 -->
   - Import `{ formatPageWarning }` từ `./dlpHelpers`.
   - Trong `#pageErrorBanner` (`:740-756`): áp dụng `formatPageWarning` để hiển thị thông điệp tiếng Việt an toàn, sạch control char cho các mã lỗi trang (`OCR_ENGINE_ERROR`, `OCR_TIMEOUT`, v.v.).
   - Tính `hasPageWarnings = Array.isArray(page.warnings) && page.warnings.length > 0` và lọc trùng `UNTRUSTED_INVISIBLE_OCR_LAYER` khỏi danh sách `page.warnings` render chi tiết nếu `page.hasUntrustedOcrLayer` đã được bật trên banner (tránh lặp 2 dòng giống nhau).
   - Sửa `showAttentionBanner = page.quality === 'NEEDS_ATTENTION' || page.hasUntrustedOcrLayer || hasPageWarnings` (fix lỗi trang `quality === 'OK'` có `warnings: ['ML_DEGRADED_RULE_ONLY']` bị bỏ qua).
   - Trong `#pageWarningBanner`: render `formatPageWarning(w)` cho mỗi phần tử cảnh báo còn lại (dạng text React an toàn), và render thông báo mặc định `"Trang có dấu hiệu chất lượng thấp hoặc chữ viết tay — vui lòng kiểm tra trực quan kỹ trước khi khóa duyệt."` khi `page.quality === 'NEEDS_ATTENTION' && !page.hasUntrustedOcrLayer && !hasPageWarnings` (fix lỗi banner rỗng).
   - Trong `#pageReviewBar`: thêm `#docAttentionPagesSummary` (khi có ít nhất 1 trang `page.quality === 'NEEDS_ATTENTION' || page.quality === 'FAILED' || page.hasUntrustedOcrLayer || (Array.isArray(page.warnings) && page.warnings.length > 0)`) hiển thị danh sách số trang cần lưu ý trước khi bấm Khóa duyệt. <!-- Peer Review 2026-12-22: R3 -->

6. **Tương thích `PAGE_RETRY`, `409 ANALYSIS_ALREADY_IN_PROGRESS` & `OCR-08` trên `frontend/Queue.jsx` & `frontend/App.jsx`:** <!-- Red Team 2026-12-22: F9 --> <!-- Peer Review 2026-12-22: R4 -->
   - Trong `Queue.jsx:78-109`:
     - Import `{ formatPageWarning }` từ `./dlpHelpers`.
     - Thêm `JOB_TYPE_LABELS = { ANALYZE: 'Phân tích', PAGE_RETRY: 'Phân tích lại trang', EXPORT: 'Xuất DLP' }` và gắn `data-job-type={latestJob.jobType}` trên `.queue-job-meta` (hỗ trợ cả `job_type: 'ANALYZE'` mà PR #63 đang dùng cho page-retry lẫn `'PAGE_RETRY'` tương lai) trong component `Progress` dùng chung cho cả desktop (`QueueRow`) lẫn mobile (`QueueCard`).
     - Hiển thị rõ số trang lỗi qua `doc.errorPage` khi `doc.errorPage` tồn tại (ví dụ `<small className="queue-error" data-error-page={doc.errorPage}>` hiển thị `Trang ${doc.errorPage}: ${formatPageWarning(doc.errorReason)}`, hoặc fallback `"Lỗi phân tích trang ${doc.errorPage} — mở Studio để thử lại."` khi `doc.errorReason` vắng); đồng thời truyền `latestJob?.errorMessage` và `doc.errorReason` qua `formatPageWarning(...)` để chuẩn hóa mã lỗi `OCR-08` sang tiếng Việt an toàn, sạch control char trên cả desktop và mobile.
     - **Giới hạn DTO Queue (`DocumentListItemResponse`):** Endpoint `GET /api/v1/documents` hiện chỉ trả `error_page` và `error_reason`, chưa có trường `warnings` hay cờ `NEEDS_ATTENTION` cấp danh sách; do đó Queue chỉ hiển thị cảnh báo/lỗi trang qua `errorPage`/`errorReason` và trạng thái retry — **không** tự mở rộng backend và **không** gọi N+1 `GET /review` cho từng tài liệu trên Queue (cảnh báo `NEEDS_ATTENTION` và `page.warnings` chi tiết hiển thị trong Studio).
   - Trong `App.jsx`:
     - Truyền `{ docId: queuedDocId }` vào `handleAdapterError(err, { docId: queuedDocId })` ở outer `.catch` của `enqueueMutation` (`:1331-1335`), `stepHistory` (`:1506-1510`), `lock` (`:1670-1674`), **và `handleTriggerExport` (`:922-939`)**.
     - Trong `handleAdapterError` (`:473-506`): khi `err instanceof ConflictError && err.errorCode === 'ANALYSIS_ALREADY_IN_PROGRESS' && docId && !mockMode && !deletedDocIdsRef.current.has(docId)`, gọi `addPendingRetryPollDocId(docId)` để polling tự theo dõi job `ANALYZE`/`PAGE_RETRY` đang chạy và đồng bộ lại Studio ngay khi hoàn tất.
     - Trong luồng kết thúc poll (`useEffect` `:542-618`): nếu job `ANALYZE`/`PAGE_RETRY` kết thúc ở trạng thái `FAILED`, sau khi refresh tài liệu phải giữ/hiển thị thông điệp lỗi đã được làm sạch (`latestJob.errorMessage`) lên `#studioErrorBanner` (không để `fetchAndActivateDoc` tự `setAdapterError(null)` xóa mất nguyên nhân thất bại).

## Todo

- [x] Tạo nhánh `feat/fe-issue52-compat-and-qa02` tách biệt hoàn toàn khỏi PR #60.
- [x] Cập nhật `frontend/reviewAdapter.js` (`entityId`, `export_id: null`, `revisionNo` strict integer/`null`, `SCANNED_FLATTENED`, giữ sạch `PATCH /review`).
- [x] Tạo `frontend/dlpHelpers.js` với `resolveEffectiveDlpStatus`, `extractVerificationChecks`, `deriveDlpSummaryRowStatuses` (kể cả `VER-07`), `formatPageWarning` (12+ mã + sanitize/redact).
- [x] Nâng cấp `frontend/Dlp.jsx`, `frontend/App.jsx` (`refreshDlpState` clear lỗi), & `frontend/studio.css` (cấm fallback `matchingExport`, siết `canDownload` cần `matchingVerification`, sửa badge hàng 1–3 fail-closed + bảng `#dlpVerificationChecks` + fallback primitive).
- [x] Sửa `frontend/Studio.jsx` (`#pageErrorBanner` format, khử trùng `UNTRUSTED_INVISIBLE_OCR_LAYER`, `hasPageWarnings`, fallback `NEEDS_ATTENTION`, `#docAttentionPagesSummary` gồm cả `page.quality === 'FAILED'`).
- [x] Cập nhật `frontend/Queue.jsx` (`JOB_TYPE_LABELS`, hiển thị `doc.errorPage` + `formatPageWarning` trên desktop/mobile trong giới hạn DTO không N+1 `/review`) & `frontend/App.jsx` (`409` auto-poll gồm cả `handleTriggerExport` + giữ `errorMessage` khi `FAILED`).

## Verification

```powershell
$pm = "C:\Users\PC\Documents\Final Project\pii-masking"
npm --prefix "$pm\frontend" run test:unit
npm --prefix "$pm\frontend" run build
npm --prefix "$pm\frontend" run test:e2e -- --workers=1
```

## Success Criteria

- `reviewAdapter.js` giữ `entityId` trong bộ nhớ để `regionHelpers.js` remap nhưng `PATCH /review` không chứa `entity_id`.
- `Dlp.jsx` không bao giờ hiển thị badge xanh `"Đã xuất"` hoặc bật `#downloadExportBtn` khi `FAIL` hoặc `INCONCLUSIVE` (kể cả khi `export_id: null`), và hiển thị bảng chi tiết `VER-01..06` khi `details.checks` có mặt.
- `Studio.jsx` hiển thị đầy đủ cảnh báo `OCR-08` kể cả khi `quality === 'OK'` có `warnings`, `NEEDS_ATTENTION` không có `warnings`, hoặc `page.quality === 'FAILED'`.
- `Queue.jsx` hiển thị đúng trang lỗi qua `doc.errorPage` (định dạng bằng `formatPageWarning`) và trạng thái retry (`JOB_TYPE_LABELS`, `data-job-type`) nhất quán trên cả desktop lẫn mobile mà không gọi N+1 `/review`.
- Toàn bộ unit test, production build và 38/38 mock E2E vẫn pass 100%.

## Risks

- **Rủi ro:** Thay đổi bảng 3 hàng trong `Dlp.jsx` làm sai khác mock E2E (`studio.spec.js`) hoặc API E2E cũ (`api-errors.spec.js`).
- **Giảm thiểu:** Giữ nguyên 100% nhánh `isMockMode` trong `Dlp.jsx`, giữ nguyên `#dlpExportMeta`, `#dlpRow3Badge`, và giữ fallback `<ul>` ở `#dlpVerificationDetails` khi `details.checks` vắng.
