---
phase: 2
title: "Phase 2: SE1 (Đỗ Minh Tấn) — FE PR #38 Follow-up, Issues #45/#49 & QA-02 E2E"
status: pending
priority: P1
effort: "14-18h"
owner: "SE1 (Đỗ Minh Tấn / @CamCamCoder)"
dependencies: [5]
---

# Phase 2: SE1 (Đỗ Minh Tấn) — FE PR #38 Follow-up, Issues #45/#49 & QA-02 E2E

## Goal

Đưa nhánh `origin/feat/fe-pr38-jobs-exports-delete` (`FE-04/11/12` + fix Vite `/api/` proxy) lên `main`, đóng dứt điểm cả 2 open issues **`#45`** và **`#49`** trong **Phase 1 (`17–18/12`)**, sau đó đồng bộ giao diện với luồng `BE-06`/`OCR-08`/`VER-01..06` thật và chủ trì chạy kịch bản Playwright/E2E không mock cho **`QA-02`** trên Docker Compose local.

## Context & Current State (Verified `2026-12-16`)

- Nhánh `origin/feat/fe-pr38-jobs-exports-delete` (`+1,476/-53`, 4 commits tới `4693ca5`) đã hoàn thiện `FE-04` (polling `/jobs` mỗi 3.5s, hiển thị attempt/lỗi đã scrub), `FE-11` (`#downloadExportBtn` fail-closed trên `isLocked && verificationStatus === 'PASS'`), `FE-12` (xác nhận xóa inline + thu hồi active-doc), và đã sửa `frontend/vite.config.js:9` từ `'/api'` → `'/api/'` (giải quyết mục #1 Major của `#49`). Nhánh này **chưa mở PR**.
- Issue `#49` còn 2 mục nhỏ trên `frontend/login/main.jsx`: (a) mất focus `#password` sau khi login fail `401/429/403` vì `passwordInputRef.current.focus()` chạy trước `finally { setSubmitting(false) }` khi `<fieldset disabled={formDisabled}>` vẫn đang disabled (`main.jsx:304-314, 344`); (b) ký tự `↗` (`main.jsx:366, 371`) hiển thị ô vuông `□` trên Linux font tối giản.
- Issue `#45` là flake CI tại `frontend/tests/studio.spec.js:366-377` (`expectLoadedImage` assert `dims.complete === true` ngay lập tức ở dòng `374` thay vì poll `complete && naturalWidth > 0`).

## Files to Create / Modify

- **PR 1 (mở từ `origin/feat/fe-pr38-jobs-exports-delete` — hạn merge `18/12`):**
  - Existing on branch: `frontend/App.jsx`, `frontend/Dlp.jsx`, `frontend/Queue.jsx`, `frontend/apiClient.js`, `frontend/reviewAdapter.js`, `frontend/studio.css`, `frontend/vite.config.js`, `frontend/unit/apiClient.test.js`, `frontend/tests/api-errors.spec.js`
  - Modify: `frontend/login/main.jsx` (`:304-314, 344, 366, 371`) — sửa focus `#password` sau khi `<fieldset>` được bật lại (dùng state/effect hoặc `useEffect` theo cờ `focusPasswordPending` sau khi `submitting === false`), thay `↗` bằng inline `<svg aria-hidden="true">`.
  - Modify: `frontend/tests/studio.spec.js` (`:366-377`) — dùng `expect.poll(...)` hoặc `waitForFunction` chờ `el.complete && el.naturalWidth > 0` để trị dứt điểm flake `#45`.
  - Modify: `frontend/tests/api-errors.spec.js` — thêm regression test assert `expect(page.locator('#password')).toBeFocused()` sau khi login thất bại `401 INVALID_CREDENTIALS`.
- **PR 2 (Phase 2–3: `20–23/12`, sau khi `SE2` merge `#40`/`#41`/`BE-06`):**
  - Modify: `frontend/App.jsx`, `frontend/Dlp.jsx`, `frontend/reviewAdapter.js`, `frontend/Studio.jsx` (nếu cần) — giữ `entity_id` read-only trên `ReviewRegionDTO` để đối chiếu Undo/Redo nội bộ và **không gửi `entity_id` trong payload `PATCH /review`** (`RegionUpdatePayload` có `extra="forbid"`, `app/contracts/api.py:37, 146-154`); hiển thị trạng thái `INCONCLUSIVE` từ `#41`; đọc đúng `page.quality === 'NEEDS_ATTENTION'` + `page.warnings` từ `OCR-08` (`app/contracts/document_ir.py:25-28`, `Studio.jsx:542`); đọc `matchingVerification.details.checks` theo từng chốt `VER-01..06` thay vì `Object.entries` phẳng trên `Dlp.jsx:75-78`. <!-- Red Team 2026-12-16: F2, F14 -->
  - Create: `frontend/tests-live/qa02-live-e2e.spec.js` + `frontend/playwright.live.config.js` (và script `test:e2e:live` trong `frontend/package.json`) để tách khỏi `frontend/tests/` auto-discovery của `frontend/playwright.config.js:5-8`, tuyệt đối không làm vỡ CI `npm run test:e2e`. <!-- Red Team 2026-12-16: F12 -->

## Implementation Steps

### Phase 1 — Merge PR `FE-04/11/12` & Đóng `#45`, `#49` (Thứ 5 – Thứ 6, `17–18/12`)
1. Rebase `origin/feat/fe-pr38-jobs-exports-delete` lên `origin/main` (`cc52744`) và xác nhận `frontend/vite.config.js:9` giữ proxy `'/api/'`.
2. Trên `frontend/login/main.jsx`:
   - Sửa lỗi mất focus `#password` (issue `#49` mục #2): đặt một ref/state `shouldFocusPassword` khi `catch` lỗi đăng nhập và gọi `passwordInputRef.current?.focus()` trong `useEffect` ngay sau khi `submitting` về `false` (khi `<fieldset>` không còn `disabled`).
   - Thay raw Unicode `↗` (`main.jsx:366, 371`) bằng inline `<svg aria-hidden="true">` gọn nhẹ để hiển thị đồng nhất trên Linux/Windows/macOS.
3. Trên `frontend/tests/studio.spec.js:366-377` (issue `#45`): thay đánh giá đồng bộ `expect(dims.complete).toBe(true)` bằng `await expect.poll(async () => img.evaluate((el) => el.complete && el.naturalWidth > 0)).toBe(true)` trước khi kiểm tra kích thước.
4. Thêm test hồi quy focus `#password` sau `401` vào `frontend/tests/api-errors.spec.js`.
5. Chạy đủ 4 cổng Frontend CI (`test:unit`, `build`, `test:e2e`, `test:e2e:api`) và mở PR với `Closes #45` và `Closes #49`; gán `SE2` + `SE3` review, merge `--merge` trước `22:00 18/12`.

### Phase 2 — Tương thích `BE-06`, `#40/#41`, `OCR-08` & `VER-01..06` (Thứ 7 – Thứ 2, `19–21/12`)
6. Sau khi `SE2` chốt `entity_id` trên `ReviewRegionDTO` (`#40`) và trạng thái `INCONCLUSIVE` trên read endpoints (`#41`), kiểm tra `frontend/App.jsx`, `frontend/reviewAdapter.js` & `frontend/Dlp.jsx`:
   - Trong `reviewAdapter.js:211-225` (`normalizeRegion`), giữ lại `entity_id` (read-only) phục vụ đối chiếu Undo/Redo & sau `409 Conflict`, nhưng **lược bỏ `entity_id` khi serialize body `PATCH /api/v1/documents/{id}/review`** (giữ `region_id` là key gửi lên để khớp `RegionUpdatePayload` `extra="forbid"`). <!-- Red Team 2026-12-16: F14 -->
   - Đảm bảo `Dlp.jsx` khóa nút `#downloadExportBtn` và hiện lý do rõ khi `verificationStatus` là `INCONCLUSIVE` hoặc `FAIL` (không hiện badge `"Đã xuất"` xanh khi export chưa verified `PASS`), đồng thời đọc `matchingVerification.details.checks` hiển thị trạng thái/`leak_count`/`findings.length` cho từng chốt `VER-01..06`. <!-- Red Team 2026-12-16: F1, F14 -->
7. Kiểm tra hiển thị cảnh báo chất lượng trang từ `OCR-08` (`page.quality === 'NEEDS_ATTENTION' | 'FAILED'` và mảng `page.warnings` có từ migration `0003` + `review_service.py:217`) trong `Studio.jsx:542, 756-765` & Queue để người dùng thấy rõ trang mờ/scan kém/chữ viết tay trước khi bấm Lock (`FE-10`). <!-- Red Team 2026-12-16: F2 -->

### Phase 3 — Viết & Chạy `QA-02` E2E không mock (Thứ 3 – Thứ 4, `22–23/12`)
8. Xây dựng bộ test Playwright sống tại `frontend/tests-live/qa02-live-e2e.spec.js` + `frontend/playwright.live.config.js` (chạy qua `npm --prefix frontend run test:e2e:live`, tách hoàn toàn khỏi `npm run test:e2e` mock CI) trỏ trực tiếp Docker Compose local (`http://127.0.0.1:8000`):
   - Login tài khoản demo 1 (`reviewer` theo `scripts/seed_demo_users.py`) → Upload 1 PDF native + 1 PDF scan + 1 PDF mixed → chờ polling `FE-04` tới `ANALYZED` → mở Studio kiểm tra ảnh preview & bounding box → Accept/Reject + vẽ 1 vùng thủ công `FE-09` → Lock `FE-10` → Trigger Export `FE-11` → chờ `VER-01..06 PASS` → Download PDF sạch → Login tài khoản demo 2 (`demo_user` hoặc `reviewer_b` sau khi cập nhật seed) xác nhận không thấy/không truy cập được tài liệu tài khoản 1 (`403/404`) → Xóa tài liệu `FE-12`. <!-- Red Team 2026-12-16: F5, F12 -->
9. Chạy nghiệm thu cùng `SE2` và toàn đội trong Phase 8.

## Todo

- [ ] Rebase `feat/fe-pr38-jobs-exports-delete` lên `main`.
- [ ] Sửa focus `#password` sau login fail và thay glyph `↗` bằng inline SVG (`frontend/login/main.jsx`) — đóng `#49`.
- [ ] Sửa flake `expectLoadedImage` bằng `expect.poll` (`frontend/tests/studio.spec.js:366-377`) — đóng `#45`.
- [ ] Thêm regression test focus `#password` sau `401` (`frontend/tests/api-errors.spec.js`).
- [ ] Pass đủ `test:unit`, `build`, `test:e2e`, `test:e2e:api` và merge PR 1 (`--merge`) trước `22:00 18/12`.
- [ ] Cập nhật FE tương thích `entity_id` (`#40`), `INCONCLUSIVE` (`#41`), cảnh báo `OCR-08` và bảng chi tiết `VER-01..06`.
- [ ] Hoàn thiện và chạy pass bộ kiểm thử `QA-02` E2E không mock trên Docker Compose local (Phase 8).

## Verification

```bash
npm --prefix frontend run test:unit
npm --prefix frontend run build
npm --prefix frontend run test:e2e -- --workers=1
npm --prefix frontend run test:e2e:api -- --workers=1
# Xác nhận Vite dev không còn chặn /apiClient.js (issue #49)
# Khi chạy VITE_API_MODE=api npm --prefix frontend run dev, GET /apiClient.js phải trả JS module 200
```

## Success Criteria

- Nhánh `feat/fe-pr38-jobs-exports-delete` đã merge lên `main`; issues `#45` và `#49` ở trạng thái `CLOSED`.
- Toàn bộ unit tests, `vite build`, mock E2E và API E2E pass 100% không còn flake mobile; giữ duy nhất 1 điểm gọi `fetch(` tại `frontend/apiClient.js`.
- Luồng `QA-02` E2E thật với Docker Compose local chạy thông suốt trên trình duyệt không lỗi console `4xx`/`5xx` bất thường.

## Risks & Fallback

- **Rủi ro:** Thay đổi DTO từ `#40` (`entity_id`) hoặc cấu trúc `VerificationSummary.checks` (`VER-01..06`) có thể gây lệch nếu không chốt JSON sớm.
- **Giảm thiểu:** `SE1`, `SE2`, `ML1` đồng nhất chính xác schema JSON của `ReviewRegionDTO` và `VerificationReportResponse` trước sáng Thứ 7 (`19/12`); không thêm tính năng mock mới ngoài scope.
