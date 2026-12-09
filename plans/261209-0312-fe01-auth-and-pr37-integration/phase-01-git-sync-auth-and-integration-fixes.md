---
phase: 1
title: "Đợt 1: Đồng bộ Git, Nối FE-01 Auth & Vá 3 lỗi ghép thật"
status: completed
priority: P1
effort: "4h"
dependencies: []
---

# Đợt 1: Đồng bộ Git, Nối `FE-01` Auth & Vá 3 lỗi ghép thật

## Mục tiêu & Ngữ cảnh (Baseline `7bb689c`, PR #37)

Đưa kho cục bộ tại `C:\Users\PC\Documents\Final Project\pii-masking` về `main` mới nhất của `arcrek/pii-masking` mà không làm mất dữ liệu local, sau đó hoàn thiện `FE-01` (Đăng nhập, Đăng xuất, kiểm tra phiên) và vá 3 lỗi ghép nối thật đã kiểm chứng trên mã nguồn PR #37 (`arcrek/pii-masking@7bb689c`): <!-- Red-Team Fix: Finding 9 -->

- `POST /api/v1/auth/login` (`app/api/routes/auth.py:76`): chỉ kiểm tra `verify_request_origin` (không yêu cầu `csrf_token` trước khi đăng nhập), cấp HttpOnly cookie `access_token` + cookie `csrf_token`, trả `AuthSessionResponse` (`200`), `401 INVALID_CREDENTIALS`, hoặc `429 TOO_MANY_ATTEMPTS` kèm `details.retry_after_seconds` và header `Retry-After`.
- `POST /api/v1/auth/logout` (`app/api/routes/auth.py:166`): yêu cầu `verify_csrf` + `get_current_user`, thu hồi phiên trong DB, trả `204` và xóa cookie phiên (`_clear_auth_cookies`).
- `GET /api/v1/auth/me` (`app/api/routes/auth.py:190`): trả `UserInfoResponse` (`user_id`, `username`, `role`, `is_active`) và tự cấp lại cookie `csrf_token` nếu bị thiếu (`app/api/routes/auth.py:199–208`).
- `app/services/review_service.py:460–476`: `save_review_decisions` (`PATCH /review`) tạo bản ghi `ReviewRegionORM` mới với UUID `region_id` mới hoàn toàn, đồng thời đối chiếu `region_id` với `existing_by_id` của revision mới nhất (`app/services/review_service.py:329–340`, `:418–432`, trả `422 INVALID_REGION_PROVENANCE` / `MISSING_AUTO_REGIONS` nếu gửi ID cũ); `retry_document_page` (`app/services/review_service.py:671–681`) cũng xoay UUID tương tự. Mọi dòng trong cùng revision dùng chung `created_at=now` nên thứ tự tie trên PostgreSQL là không xác định.
- `app/security/csrf.py:70–76, 79–106`: `_is_same_origin()` so sánh `Origin` với `scheme://Host` và `verify_request_origin()` kiểm tra cross-origin, vì vậy Vite dev proxy bắt buộc giữ `changeOrigin: false`.

---

## Chi tiết triển khai theo từng bước / tệp

### Bước 0 — Đồng bộ Git cục bộ an toàn (`C:\Users\PC\Documents\Final Project\pii-masking`) <!-- Red-Team Fix: Finding 9 -->
1. Giữ remote cũ `https://github.com/RalfRicardo/pii-masking.git` dưới tên `ralf` (`git remote rename origin ralf`), thêm `origin` trỏ `https://github.com/arcrek/pii-masking.git`.
2. Kiểm tra `git stash list` (`stash@{0}`, `stash@{1}`) và nhánh `backup/main-before-arcrek-20261127` vẫn còn nguyên vẹn (tuyệt đối không drop stash hoặc xóa nhánh backup).
3. Chạy `git fetch origin`, sau đó đồng bộ nhánh `main` và tracking upstream chuẩn:
   - `git merge --ff-only origin/main` (đưa `main` về `7bb689c`)
   - `git branch --set-upstream-to=origin/main main`
   - Bảo toàn nguyên vẹn **cả hai** đường dẫn untracked trong `plans/`: `plans/261209-0312-fe01-auth-and-pr37-integration/` và `plans/journals/2026-12-09-fe01-auth-and-pr37-integration-plan.md`.
4. Cài đặt dependency frontend khớp lockfile mới bằng `npm --prefix frontend ci`, rồi tạo nhánh mới `feat/fe01-auth-and-api-integration`.

### 1. `frontend/apiClient.js` <!-- Red-Team Fix: Findings 8, 10 -->
- Thêm lớp lỗi `RateLimitError` (`name = 'RateLimitError'`, `status = 429`, thuộc tính `retryAfterSeconds` là số nguyên trong khoảng `1..86400` hoặc `null`).
- Cập nhật `AuthError` nhận `(message = DEFAULT_AUTH_MESSAGE, { errorCode = null } = {})` và lưu `this.errorCode = errorCode`.
- Miễn kiểm tra cookie `csrf_token` cứng theo đúng **1 ngoại lệ duy nhất** trong `apiRequest()`: chỉ bỏ qua `readCsrfToken()` khi `upperMethod === 'POST' && path === '/api/v1/auth/login' && formData === undefined`. Tuyệt đối không strip `?query`/`#fragment` và không thêm tham số `skipCsrf` tổng quát — mọi lời gọi kèm query (`/api/v1/auth/login?x=1`), trailing slash (`/api/v1/auth/login/`), hay `formData` vẫn phải fail-closed khi thiếu `csrf_token`.
- Xử lý `401`: đọc JSON an toàn (`await res.json().catch(() => null)`) và ánh xạ **chỉ theo allowlist `error_code`**: `INVALID_CREDENTIALS`, `TOKEN_EXPIRED`, `AUTHENTICATION_REQUIRED`, `INVALID_TOKEN`, `SESSION_REVOKED`, `USER_INACTIVE`, `UNAUTHORIZED`.
  - Chỉ khi `upperMethod === 'POST' && path === '/api/v1/auth/login'` và `error_code === 'INVALID_CREDENTIALS'` → `new AuthError('Tên đăng nhập hoặc mật khẩu không đúng.', { errorCode: 'INVALID_CREDENTIALS' })`.
  - Mọi `401` khác (kể cả `SESSION_REVOKED`, `USER_INACTIVE`, `TOKEN_EXPIRED`, mã lạ hoặc `INVALID_CREDENTIALS` ở route khác) → `new AuthError(DEFAULT_AUTH_MESSAGE, { errorCode: allowedCodeOrNull })` — tuyệt đối **không** phản chiếu `errPayload.message`.
- Xử lý `429`: đọc `errPayload?.details?.retry_after_seconds`, fallback an toàn qua `res.headers?.get?.('retry-after')` (dùng optional chaining để không crash với mock response không có `.headers`), chuẩn hóa và giới hạn trong khoảng `1..86400` giây, ném `RateLimitError` với thông báo tiếng Việt thân thiện kèm số giây chờ (nếu có).

### 2. `frontend/authAdapter.js` (tạo mới) <!-- Red-Team Fix: Finding 7 -->
- Xuất factory `createAuthAdapter({ isMock = isMockMode, request = apiRequest } = {})` cùng các hàm mặc định `getCurrentUser`, `login`, `logout` và re-export `AuthError`, `RateLimitError`, `ForbiddenError`, `ValidationError`, `isMockMode` để Node ESM unit test (`node --test`) kiểm thử được cả nhánh `mock` (`fetchCount === 0`) lẫn `api` mà không cần Vite env injection.
- Khi `isMock() === true`: `getCurrentUser()` trả `null`, `login()` ném `ValidationError('Chế độ xem trước không hỗ trợ đăng nhập.')`, `logout()` trả `null`.
- Khi `isMock() === false`: ủy quyền hoàn toàn qua `request`:
  - `getCurrentUser()` → `GET /api/v1/auth/me`
  - `login({ username, password })` → `POST /api/v1/auth/login` với `body: { username, password }`
  - `logout()` → `POST /api/v1/auth/logout`

### 3. `frontend/login/main.jsx` & `frontend/login/styles.css` <!-- Red-Team Fix: Findings 2, 8 -->
- Đọc `const mockMode = isMockMode()`.
  - Khi `mockMode === true`: giữ nguyên giao diện xem trước `<fieldset disabled>` như hiện tại.
  - Khi `mockMode === false`:
    - **Luôn** gọi `getCurrentUser()` khi mount (ngay cả khi URL có `?logged_out=1` — tuyệt đối không tin tham số URL để bỏ qua kiểm tra phiên trên server):
      - Nếu `/auth/me` trả user (`200`): lập tức `window.location.replace('/#queue')` vì phiên trên server vẫn còn hiệu lực.
      - Chỉ khi `/auth/me` ném `AuthError` (`401`) và `logged_out=1`: hiện thông báo nhẹ (*"Bạn đã đăng xuất khỏi phiên làm việc."*) rồi xóa `?logged_out=1` bằng `window.history.replaceState({}, '', window.location.pathname)`.
      - Luôn xóa `checkingSession = false` trong `finally` (có cờ `cancelled`); nếu `/auth/me` gặp lỗi khác `401` (`5xx`/mạng), mở khóa form đăng nhập và hiện cảnh báo an toàn để người dùng thử lại (không để `<fieldset disabled>` bị khóa chết hay nổ unhandled rejection).
    - Bỏ `disabled` khỏi `<fieldset>` (chỉ khóa trong lúc `checkingSession || submitting`).
    - Dùng controlled state cho `username` và `password`; kiểm tra không rỗng trước khi gửi; dùng `submittingRef` chặn gửi trùng.
    - Khi submit: gọi `login({ username: username.trim(), password })`; thành công thì `window.location.assign('/#queue')`.
    - Trên **mọi** thất bại đăng nhập (`AuthError`, `RateLimitError`, `ForbiddenError`, `ValidationError`, `5xx`/mạng): lập tức xóa trắng `password` (giữ `username` và focus lại ô mật khẩu để không giữ mật khẩu plaintext trong state/DOM) và hiển thị thông báo tiếng Việt tĩnh an toàn (không phản chiếu chuỗi tiếng Anh thô từ server cho `403`/`422`).
    - Ở chế độ `api`, ẩn liên kết `"Mở Studio với hợp đồng mẫu"` để tránh gây hiểu nhầm dữ liệu mẫu (giữ nguyên ở `mock`).
- Trong `frontend/login/styles.css`: bổ sung `.login-alert`, `.login-alert--error`, `.login-alert--info` đồng bộ màu Paper Studio (`--rust`, `--paper`, `--green`).

### 4. `frontend/regionHelpers.js` <!-- Red-Team Fix: Finding 4 -->
- Thêm các hàm thuần để xử lý xoay UUID `region_id` giữa các revision (tuyệt đối không đoán theo `occurrenceIndex` khi chữ ký trùng nhau):
  - `regionMatchSignature(region)`: nếu sau này có `region.entityId` thì trả `entity:${region.entityId}`; ngược lại tạo khóa xác định từ `(provenance, pageNumber, canonicalGroup, rounded visualRects)`.
  - `remapSelectedRegionId(selectedId, prevRegions, nextRegions)`:
    - Nếu `selectedId == null`, trả ngay `null` (giữ nguyên hành vi chọn `null` tường minh và bảo vệ test mock `studio.spec.js:225`).
    - Nếu `selectedId` vẫn nằm trong `nextRegions`, giữ nguyên `selectedId`.
    - Ngược lại tìm vùng cũ trong `prevRegions`, đối chiếu sang `nextRegions` theo **duy nhất 1** phần tử khớp `regionMatchSignature`; nếu thiếu hoặc trùng lặp nhập nhằng (`matches.length !== 1`), trả `null` (không ép chọn `nextRegions[0]?.id`).
  - `resolveTargetRegionId(targetId, baseRegions, currentRegions)`: dùng cho các mutation đơn vùng trong hàng đợi (`decide`, `keep`, `updateRegionRects`). Nếu `targetId` có trong `currentRegions`, trả `{ ok: true, id: targetId }`; ngược lại đối chiếu từ `baseRegions` sang `currentRegions` theo chữ ký **duy nhất**; nếu không khớp hoặc trùng nhập nhằng (`matches.length !== 1`), trả `{ ok: false, id: null }` (fail-closed, không âm thầm bỏ qua thao tác duyệt PII).
  - `remapSnapshotRegionsForCurrent(snapshotRegions, currentRegions)`: ánh xạ toàn bộ auto-regions của snapshot lịch sử sang `region_id` hiện tại trong `currentRegions`; nếu tồn tại bất kỳ chữ ký auto-region nào xuất hiện > 1 lần (trùng lặp) hoặc số lượng/tập chữ ký không khớp 1-1 tuyệt đối, trả `{ ok: false, regions: null }` (**fail-closed**) để caller làm mới lịch sử Undo/Redo thay vì gửi `PATCH` dính `422`. Các vùng `manual` giữ nguyên dữ liệu snapshot (`status: 'accepted'`, `provenance: 'manual'`).

### 5. `frontend/App.jsx`, `frontend/Studio.jsx` (callback) & `frontend/studio.css` <!-- Red-Team Fix: Findings 2, 3, 4 -->
- Tạo helper dùng chung `clearSessionPiiState({ markAuthExpired = true } = {})` dùng bởi `handleAdapterError(AuthError)`, `handleLogout()`, và listener `window.addEventListener('pageshow', ...)` khi `event.persisted === true` (chống BFCache khôi phục DOM chứa PII): đồng bộ đặt `authExpiredRef.current = markAuthExpired`, tăng `loadSeqRef.current += 1`, xóa sạch `activeDocRef`, `activeDocIdRef`, `selectedByDocRef`, `historyRef`, và reset `activeDoc`, `activeDocId`, `docList`, `documents`, `selectedByDoc`, `currentUser`, `search`, `message`, `adapterError`.
- Trong `App.jsx` ở chế độ `api`, khóa render `<Queue>`, `<Studio>`, `<Dlp>`, `<Policy>` sau điều kiện `Boolean(currentUser) && !authExpired` (khi `getCurrentUser()` đang chạy hoặc lỗi `5xx`/mạng, chỉ hiển thị khung trung tính/cảnh báo, tuyệt đối không mount workspace khi chưa xác thực).
- Trong `Header`: khi `!mockMode && currentUser`, hiển thị thẻ tài khoản (`#currentUserBadge` hiển thị `currentUser.username`) và nút `#logoutBtn` (`"Đăng xuất"`, `disabled={loggingOut}`); bổ sung CSS gọn gàng trong `frontend/studio.css` tương thích cả desktop & mobile.
- Trong `App.jsx` `init()` (khi `isWorkspaceView && !authExpiredRef.current`): ở chế độ `api`, gọi `await getCurrentUser()` **trước** `listReviewDocuments()` để vừa lấy thông tin user, vừa tự phục hồi cookie `csrf_token` nếu bị mất, và chặn sớm phiên hết hạn bằng `handleAdapterError(AuthError)`.
- Làm chặt `handleLogout()` chống zombie session và race condition:
  1. Ngay khi bấm `#logoutBtn`, tăng `loadSeqRef.current += 1`, đặt `loggingOutRef.current = true` / `setLoggingOut(true)` và ẩn tạm workspace khỏi DOM.
  2. Nếu `!readCsrfToken()`, gọi `await getCurrentUser()` trước để phục hồi cookie `csrf_token`; nếu `logout()` ném `ForbiddenError` (`403`), gọi `await getCurrentUser()` 1 lần rồi thử lại `logout()` 1 lần.
  3. Chỉ gọi `clearSessionPiiState({ markAuthExpired: true })` và chuyển sang `window.location.replace('/login/?logged_out=1')` khi `logout()` trả `204` hoặc ném `AuthError` (`401`).
  4. Nếu `logout()` vẫn lỗi (`5xx` / mạng / lặp `403`): vẫn xóa sạch dữ liệu PII đang hiển thị (`activeDoc`, `documents`, `docList`, `search`, `history`), giữ banner cảnh báo kèm nút `#retryLogoutBtn` (*"Chưa thể kết thúc phiên trên máy chủ — vui lòng thử đăng xuất lại"*), và tuyệt đối **không** chuyển hướng sang `?logged_out=1`.
- Xử lý trọn vẹn 4 luồng xoay UUID `region_id`:
  1. **Mutation xếp hàng từ `Studio.jsx` (`decide`, `keep`, `updateRegionRects`):** Truyền thêm `{ targetId, baseRegions: entities }` (hoặc resolver) vào `setRegions`/`enqueueMutation`; bên trong `enqueueMutation`, gọi `resolveTargetRegionId(targetId, baseRegions, current.regions)` khi `current.revisionNo` đã đổi lúc chờ hàng đợi (ví dụ do `markPageViewed` tự chạy trước đó). Nếu `!resolved.ok`, hủy mutation và gọi `notify('Vùng đã thay đổi do đồng bộ — vui lòng thao tác lại.')` thay vì âm thầm đánh rơi thao tác duyệt PII.
  2. **`enqueueMutation` selection:** Sau khi `PATCH` trả `updated`, nếu `patch.nextSelected !== undefined`, remap `patch.nextSelected` từ `patch.regions` → `updated.regions` (bảo toàn `null` tường minh và phân giải ID `manual-<uuid>` mới vẽ sang UUID server trả về); ngược lại remap `selectedByDocRef.current[current.id]` từ `current.regions` → `updated.regions`.
  3. **`stepHistory('undo' | 'redo')`:** Remap `targetSnapshot.regions` đối chiếu với `current.regions` qua `remapSnapshotRegionsForCurrent` (nếu `!remapped.ok`, gọi `clearHistory()` + `notify(...)` và dừng sạch không gửi `PATCH` `422`); sau khi `PATCH` trả `updated`, remap `targetSnapshot.selected` từ `targetSnapshot.regions` → `updated.regions`.
  4. **`fetchAndActivateDoc` (`409` `#reloadLatestBtn`) & `retryPage`:** Khi tải lại cùng `doc.id`, remap `selectedByDocRef.current[doc.id]` từ `prevDoc.regions` → `loaded.regions`.

### 6. `frontend/Studio.jsx` & `frontend/reviewAdapter.js` <!-- Red-Team Fix: Finding 5 -->
- Trong `frontend/Studio.jsx`: tính `canLock` (`pages.length > 0 && failedPages.length === 0 && unreviewedPages.length === 0 && pendingRegions.length === 0`) và `lockBlockerText` (khi `pages.length === 0`: `'Chưa thể khóa: Tài liệu chưa có trang được phân tích.'`) **trước** nhánh kiểm tra `!page`.
- Thay đoạn return sớm ở `frontend/Studio.jsx:427–435` bằng layout vẫn giữ nguyên thanh công cụ Studio (`#sampleDocSelect` để chuyển hồ sơ khác, nút `#lockRevisionBtn` ở trạng thái `disabled`, và `#lockGateReason` hiển thị `lockBlockerText`), chỉ phần khung ảnh viewer hiển thị thông báo `<p>Hồ sơ chưa có trang hiển thị.</p>`.
- Trong `frontend/reviewAdapter.js:392–403` (nhánh mock `lockReviewRevision`), bổ sung kiểm tra `if (!state.pages || state.pages.length === 0) throw new ValidationError(...)` để đồng bộ với backend.

### 7. `frontend/vite.config.js`
- Thêm `server: { proxy: { '/api': { target: 'http://127.0.0.1:8000', changeOrigin: false } } }` (giữ nguyên `Host` để `_is_same_origin()` trong `app/security/csrf.py:70–76` hợp lệ ở môi trường dev).

---

## Danh sách công việc

- [x] Đồng bộ remote `origin` (`arcrek/pii-masking`) với `git merge --ff-only origin/main` & `git branch --set-upstream-to=origin/main main`, bảo toàn 2 stash, nhánh backup và cả 2 tệp trong `plans/`, chạy `npm --prefix frontend ci`, tạo nhánh `feat/fe01-auth-and-api-integration`.
- [x] Nâng cấp `frontend/apiClient.js` (CSRF exemption cứng chỉ cho `POST` + `path === '/api/v1/auth/login'` + `formData === undefined`, `RateLimitError` `429` có optional chaining `res.headers?.get?.(...)`, allowlist `401 error_code` gồm `SESSION_REVOKED`/`USER_INACTIVE`).
- [x] Tạo `frontend/authAdapter.js` với `createAuthAdapter(...)` và nối `frontend/login/main.jsx` + `frontend/login/styles.css` (luôn kiểm `/auth/me`, mở khóa form ở `finally`, xóa `password` trên mọi lỗi, static Vietnamese errors).
- [x] Cập nhật `frontend/regionHelpers.js` với `remapSelectedRegionId` (giữ `null`), `resolveTargetRegionId` (cho queued mutations) & `remapSnapshotRegionsForCurrent` (fail-closed khi trùng chữ ký).
- [x] Cập nhật `frontend/App.jsx`, `frontend/Studio.jsx` (mutation target + 0-page toolbar & `#lockRevisionBtn`), `frontend/reviewAdapter.js` (0-page mock guard) & `frontend/studio.css` (`clearSessionPiiState`, `pageshow` BFCache, gate render theo `currentUser`, `#currentUserBadge`, `#logoutBtn` + CSRF recovery/retry).
- [x] Thêm `/api` proxy (`changeOrigin: false`) trong `frontend/vite.config.js`.

## Lưu ý bảo mật & Đánh giá rủi ro

- **Bảo mật:** Chỉ miễn CSRF cho đúng `POST /api/v1/auth/login` JSON không query; không lưu mật khẩu/token trong `localStorage`; xóa `password` ngay trên mọi lần submit thất bại; xóa sạch PII + chặn zombie session & BFCache khi logout hoặc `401`; không echo chuỗi lỗi thô từ server.
- **Rủi ro chính:** Nếu một trang có 2 auto-region trùng khít `(canonicalGroup, visualRects)`, cả `resolveTargetRegionId` và `remapSnapshotRegionsForCurrent` đều **fail-closed** thay vì đoán liều theo thứ tự DB không xác định — sẽ nâng cấp sang khớp trực tiếp `entity_id` ngay khi `SE2` bổ sung trường này ở tuần sau.

## Kiểm chứng giai đoạn 1

1. Quét `fetch(` trên toàn bộ `frontend/`:
   ```powershell
   Select-String -Path frontend\*.js,frontend\*.jsx,frontend\login\*.jsx -Pattern "fetch\("
   ```
   → Chỉ khớp duy nhất trong `frontend\apiClient.js`.
2. Build Vite cho cả 2 chế độ:
   ```powershell
   $env:VITE_API_MODE='mock'; npm --prefix frontend run build
   Remove-Item Env:VITE_API_MODE -ErrorAction SilentlyContinue
   npm --prefix frontend run build
   ```
   → Cả hai thoát mã `0`; `sampleDocuments` tách chunk riêng ở build `mock` và không lẫn vào bundle mặc định (`api`).
