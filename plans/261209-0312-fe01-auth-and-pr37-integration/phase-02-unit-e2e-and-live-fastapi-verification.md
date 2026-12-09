---
phase: 2
title: "Đợt 2: Unit Test, Playwright API E2E & Kiểm thử ghép FastAPI thật"
status: completed
priority: P1
effort: "3h"
dependencies: [1]
---

# Đợt 2: Unit Test, Playwright API E2E & Kiểm thử ghép FastAPI thật

## Mục tiêu

Mở rộng unit test Node ESM và Playwright E2E chế độ `api` để bao phủ trọn vẹn `FE-01`, `429`, zombie-logout, xoay UUID `region_id` (kể cả mutation xếp hàng) và khóa 0 trang (`#lockRevisionBtn`); bảo đảm `38/38` mock E2E không hồi quy trên Chromium chuẩn CI; và chạy một lượt kiểm thử ghép thật đánh thẳng vào `create_app(..., engine=sqlite_engine)` (mount `frontend/dist`) từ runner tạm ngoài repo trước khi mở PR.

---

## Chi tiết triển khai theo từng phần

### 1. `frontend/unit/apiClient.test.js` <!-- Red-Team Fix: Findings 7, 8, 10 -->
- **Miễn CSRF có điều kiện hẹp:**
  - `POST /api/v1/auth/login` (JSON, không query) chạy được khi thiếu cookie `csrf_token`.
  - `POST /api/v1/auth/login?x=1`, `POST /api/v1/auth/login/`, `POST /api/v1/auth/login` với `formData`, `POST /api/v1/auth/logout`, `POST /api/v1/documents`, `PATCH /api/v1/documents/1/review`, và `POST /api/v1/auth/login/extra` đều **fail-closed** ném `ForbiddenError` (`fetchCount === 0`) khi thiếu `csrf_token`.
- **`RateLimitError` (`429`) & Allowlist `401`:**
  - `429` đọc đúng `details.retry_after_seconds`, fallback an toàn qua `res.headers?.get?.('retry-after')`, không `TypeError` khi mock response thiếu `.headers`, và chặn trên/dưới trong khoảng `1..86400`.
  - `401` với `error_code: 'INVALID_CREDENTIALS'` chỉ trả thông báo sai tài khoản ở `POST /api/v1/auth/login` (ở path khác như `GET /api/v1/documents` vẫn giữ `DEFAULT_AUTH_MESSAGE`); `TOKEN_EXPIRED`, `SESSION_REVOKED`, `USER_INACTIVE`, hoặc mã lạ luôn giữ thông báo hết phiên mặc định và không lộ `INTERNAL_SECRET_TRACE`.
- **`authAdapter.js` (via `createAuthAdapter`):** Kiểm tra `getCurrentUser`, `login`, `logout` ở cả chế độ `api` (đúng HTTP method, endpoint, payload) lẫn chế độ `mock` (`isMock: () => true`, `fetchCount === 0`). <!-- Red-Team Fix: Finding 7 -->
- **`regionHelpers.js`:**
  - `remapSelectedRegionId` giữ nguyên `null` tường minh, remap chính xác `A1 → B9` và vùng `manual-*` mới vẽ (`patch.regions → updated.regions`), và trả `null` nếu chữ ký trùng lặp nhập nhằng.
  - `resolveTargetRegionId` phân giải đúng ID xoay cho mutation xếp hàng và trả `{ ok: false }` (fail-closed) khi gặp vùng trùng chữ ký.
  - `remapSnapshotRegionsForCurrent` map đúng khi duy nhất, giữ thao tác Undo/Redo với vùng `manual`, và trả `{ ok: false, regions: null }` (fail-closed) khi có 2 auto-region trùng khít `(pageNumber, canonicalGroup, visualRects)`.

### 2. `frontend/tests/api-errors.spec.js` <!-- Red-Team Fix: Findings 2, 3, 4, 5, 8 -->
- Thêm helper `mockAuthenticatedMe(page, user)` route `**/api/v1/auth/me` trả `200` và gắn cho 7 bài test sẵn có (`14` lượt desktop+mobile) để giữ xanh toàn bộ bộ test hiện tại.
- Bổ sung các kịch bản E2E mới (chạy trên cả `desktop` `1440×900` và `mobile` `390×844`, giám sát `pageerror` & `console.error`):
  1. **Bootstrap `401` khi chưa đăng nhập:** Mở `/#studio` khi `GET /api/v1/auth/me` trả `401` → hiện `#authExpiredBanner`, không mount `#studioSvg`, không lộ `#currentUserBadge`/`#logoutBtn`, và không gọi `/api/v1/documents`.
  2. **`/login/` thành công, tự động chuyển hướng & `?logged_out=1`:**
     - Gửi form đăng nhập bắn `POST /api/v1/auth/login` không kèm `X-CSRF-Token`, nhận `200`, chuyển sang `/#queue`, hiện `#currentUserBadge` và `#logoutBtn`.
     - Mở `/login/` hoặc `/login/?logged_out=1` khi `/auth/me` trả `200` vẫn tự chuyển hướng về `/#queue` (không tin query URL).
     - Mở `/login/?logged_out=1` khi `/auth/me` trả `401` giữ nguyên form đăng nhập, hiện thông báo vừa đăng xuất và strip `?logged_out=1` khỏi URL.
  3. **`/login/` xử lý `401 INVALID_CREDENTIALS`, `429 TOO_MANY_ATTEMPTS` & `503` khi kiểm tra phiên:**
     - Hiện thông báo lỗi inline tiếng Việt rõ ràng, không lộ chuỗi server thô, xóa sạch trường mật khẩu sau mọi lỗi (`401`/`429`/`422`), hiển thị số giây chờ khi `429`.
     - Khi `GET /api/v1/auth/me` lúc mở `/login/` trả `503`, form không bị kẹt `disabled`, hiện cảnh báo an toàn, `0 pageerror`.
  4. **Đăng xuất (`Logout`) an toàn chống zombie session:**
     - Bấm `#logoutBtn` khi cookie `csrf_token` bị thiếu → tự gọi `/auth/me` làm mới CSRF rồi gửi `POST /api/v1/auth/logout` thành công (`204`), xóa sạch state PII và chuyển về `/login/?logged_out=1`.
     - Khi `POST /api/v1/auth/logout` trả `500`, xóa sạch PII hiển thị trên màn hình và hiện banner lỗi + nút thử lại mà **không** chuyển hướng sang `/login/?logged_out=1`.
  5. **Xoay UUID `region_id`, Mutation xếp hàng, Undo/Redo & Khóa 0 trang:**
     - Mô phỏng `markPageViewed` (`PATCH #1`) đang bay xoay toàn bộ `region_id` trong khi bấm `#hideField` (`PATCH #2`): xác nhận thao tác duyệt không bị đánh rơi và gửi đúng UUID mới (`200`).
     - Vẽ vùng thủ công vẫn giữ trạng thái đang chọn sau khi server cấp UUID mới; bấm `#undoBtn` gửi `PATCH` dùng UUID mới nhất (`200`, không dính `422`).
     - Tài liệu có `pages: []` vẫn giữ `#sampleDocSelect` để chuyển tài liệu, khóa cứng `#lockRevisionBtn` (`disabled`) và hiển thị `#lockGateReason`. <!-- Red-Team Fix: Finding 5 -->

### 3. Kiểm thử ghép thật với FastAPI PR #37 (`create_app` + `frontend/dist`) <!-- Red-Team Fix: Findings 1, 10 | Updated: Validation Session 1 -->
- **Chuẩn bị `.venv` nhẹ theo đúng `requirements.txt:7–24`:** Vì Python 3.12 toàn cục chưa có thư viện backend, tạo `.venv` cục bộ (đã nằm trong `.gitignore`) và cài đúng nhóm gói API với dải phiên bản ghim trong `requirements.txt`:
  ```powershell
  python -m venv .venv
  .\.venv\Scripts\python.exe -m pip install "fastapi>=0.115.0,<1.0.0" "uvicorn[standard]>=0.30.0,<1.0.0" "pydantic>=2.9.0,<3.0.0" "python-multipart>=0.0.9,<1.0.0" "argon2-cffi>=23.1.0,<25.0.0" "PyJWT>=2.9.0,<3.0.0" "sqlalchemy>=2.0.0,<3.0.0"
  ```
- **Build bản tĩnh production:** `npm --prefix frontend run build` (`VITE_API_MODE` mặc định `'api'`).
- **Runner tạm ngoài repo trong `$env:TEMP` (không sửa file backend nào):**
  - Tạo thư mục sandbox trong `$env:TEMP\pii-smoke-<id>` chứa: SQLite DB tạm, `storage\` (`STORAGE_ROOT`), `temp\` (`TEMP_STORAGE_DIR` — bắt buộc override để tránh ghi `quarantine_*.pdf` vào `./storage/temp/` trong repo), và một script Python tạm (`smoke_server.py` trong `$env:TEMP`).
  - `smoke_server.py` khởi tạo `Base.metadata.create_all`, chạy `scripts/seed_demo_users.py` với `DEMO_REVIEWER_PASSWORD` sinh ngẫu nhiên lúc chạy (không hardcode), seed 1 tài liệu mẫu `ANALYZED` kèm 1 PNG preview hợp lệ, 1 `DocumentPageORM`, 1 `ReviewRevisionORM` (`DRAFT`), và 1 `ReviewRegionORM` (`PROPOSED`).
  - Sau đó tạo `engine = create_db_engine(sqlite_url)` và `app = create_app(config=cfg, engine=engine)` (giống `tests/test_phase02_auth_rbac_api.py:611`, vượt qua ràng buộc `postgresql://` của `engine=None` mà không sửa `config/system_config.py`), chạy `uvicorn.run(app, host="127.0.0.1", port=8011)` với `APP_ENV=development`, `COOKIE_SECURE=false`, và `JWT_SECRET_KEY` sinh ngẫu nhiên lúc chạy.
- Chạy phiên kiểm tra Playwright (trình duyệt Chromium chuẩn vừa cài) vào `http://127.0.0.1:8011/login/` xác nhận toàn bộ luồng:
  1. `/login/` tải sạch từ FastAPI `serve_spa`.
  2. Đăng nhập `reviewer` thành công → tự chuyển `/#queue`, `#currentUserBadge` hiển thị `reviewer`.
  3. Upload 1 tệp `%PDF-1.4` nhỏ hợp lệ → nhận `202 PENDING_INTAKE`, hiển thị trong Queue.
  4. Mở tài liệu mẫu đã seed trong Studio → bấm **Ẩn** (`PATCH` `200`, giữ nguyên vùng đang chọn) → vẽ thêm 1 vùng thủ công (`PATCH` `200`, giữ nguyên chọn) → bấm **Hoàn tác** (`PATCH` `200`, không lỗi `422`) → bấm **Khóa duyệt** (`POST /review/lock` `200`, chuyển sang Cổng DLP).
  5. Bấm `#logoutBtn` (`POST /api/v1/auth/logout` `204`) → chuyển về `/login/?logged_out=1` → reload/strip param, và gọi `GET /api/v1/auth/me` trả `401`.
- Tắt `smoke_server.py`, kiểm tra `./storage/temp` trong repo hoàn toàn sạch sẽ, xóa toàn bộ `$env:TEMP\pii-smoke-<id>`, và xác nhận các cổng `4175`, `4176`, `8011` sạch.

---

## Cổng kiểm chứng cuối & Danh sách công việc <!-- Red-Team Fix: Finding 6 | Updated: Validation Session 1 -->

- [x] Cài Chromium chuẩn của Playwright (khớp CI GitHub `.github/workflows/ci.yml:85–91`) nếu chưa có.
- [x] Mở rộng `frontend/unit/apiClient.test.js` và chạy `npm --prefix frontend run test:unit` pass 100%.
- [x] Cập nhật & mở rộng `frontend/tests/api-errors.spec.js` (thêm route `/auth/me` + các ca `FE-01`, `429`, zombie-logout, queued mutation + UUID rotation + Undo, 0-page Lock guard `#lockRevisionBtn`).
- [x] Chạy toàn bộ cổng kiểm chứng CI phía frontend và secret hygiene:
  ```powershell
  Select-String -Path frontend\*.js,frontend\*.jsx,frontend\login\*.jsx -Pattern "fetch\("
  npx --prefix frontend playwright install chromium
  npm --prefix frontend run test:unit
  npm --prefix frontend run build
  npm --prefix frontend run test:e2e -- --workers=1
  npm --prefix frontend run test:e2e:api -- --workers=1
  python scripts/check_secrets.py --path .
  ```
- [x] Hoàn thành smoke test thật trên launcher `$env:TEMP` (`create_app(..., engine=sqlite_engine)` + `frontend/dist`), kiểm tra `./storage/temp` sạch, dọn sạch tiến trình & thư mục tạm.
- [x] Kiểm tra `git status --short` chỉ có file thay đổi trong `frontend/` và `plans/` (không lọt `.venv`, file tạm, hay file backend Python).
