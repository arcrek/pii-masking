# Phase 2: Sửa Login UI & Bổ sung Unit/E2E Coverage

**Estimated effort:** 1h  
**Owned files:** `frontend/login/styles.css`, `frontend/unit/apiClient.test.js`, `frontend/tests/api-errors.spec.js`

## Context

- Tailwind v4 Preflight (`@import "tailwindcss";` trong `frontend/login/styles.css:1`) đặt `svg { display: block; vertical-align: middle; }`, khiến `<ArrowIcon />` trong `.preview-link` (`display: inline-block`) bị rớt xuống dòng mới.
- Playwright E2E hiện tại ở `frontend/tests/api-errors.spec.js:1312-1533` mock `/jobs` trả `SUCCEEDED` ngay từ đầu nên `pollOnce()` chưa bao giờ được chạy trong CI.

## Implementation Steps

### Step 2.1 — Important Fix: `.preview-link` Inline SVG Wrapping (`frontend/login/styles.css:35`)
- Đổi `.preview-link` từ `display: inline-block;` sang `display: inline-flex; align-items: center; gap: 4px;` để `<ArrowIcon />` nằm cùng hàng với text *"Mở Studio với hợp đồng mẫu"* trên cả desktop và mobile.

### Step 2.2 — Unit Test Update (`frontend/unit/apiClient.test.js`)
- Bổ sung unit test cho `apiDownloadBlob`:
  - Chấp nhận `application/pdf; charset=utf-8` (loại bỏ tham số sau `;` trước khi so khớp).
  - Từ chối bằng `ValidationError` khi `content-type` là prefix giả mạo như `application/pdf-fake`.

### Step 2.3 — Important Fix: Playwright E2E Coverage (`frontend/tests/api-errors.spec.js`)
- Bổ sung/mở rộng kịch bản E2E cho các trường hợp sau:
  1. **FE-04 real polling transition:** Document đang `processing` (hoặc export đang `QUEUED`) trả `RUNNING` ở lần poll `/jobs` đầu tiên, sau đó chuyển `SUCCEEDED` ở lần poll kế tiếp → xác nhận Queue/Studio/DLP tự cập nhật và số lần gọi `/jobs` dừng lại sau khi đạt terminal state.
  2. **Polling edge cases:** `CANCELLED` dừng polling; `DOCUMENT_NOT_FOUND` (404) từ `/jobs` thu hồi document khỏi danh sách và dừng poll 404.
  3. **Cross-document DLP isolation:** Chuyển từ Doc A (`revisionNo: 1, PASS`) sang Doc B (`revisionNo: 1, LOCKED`, chưa export hoặc lỗi tải DLP) không bao giờ hiển thị badge `PASS`, SHA-256, hay nút tải xuống của Doc A.
  4. **Export-level 404 non-eviction:** `GET /exports/{id}/download` trả `404` với `EXPORT_NOT_FOUND` hoặc `EXPORT_ARTIFACT_MISSING` hiển thị `dlpError` và **không** xóa document khỏi Queue/Studio/DLP.

## Todo Checklist

- [x] Cập nhật `.preview-link` trong `frontend/login/styles.css`.
- [x] Thêm unit test exact MIME trong `frontend/unit/apiClient.test.js`.
- [x] Thêm Playwright E2E cho real polling transition (`RUNNING` → `SUCCEEDED`), `CANCELLED`, `DOCUMENT_NOT_FOUND`, cross-doc DLP isolation, export-level 404, và các ca hồi quy re-review (`Test A`–`Test D`, commit `de20bb0`) trong `frontend/tests/api-errors.spec.js`.

## Success Criteria

- `.preview-link` và `<ArrowIcon />` thẳng hàng trên cùng một dòng.
- Toàn bộ unit test và E2E mới chạy thực sự qua vòng polling 3.5s và pass ổn định không flaky.
