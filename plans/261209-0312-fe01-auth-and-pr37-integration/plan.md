---
title: "FE-01 Đăng nhập/Đăng xuất thật & Ghép nối API PR #37"
description: "Đồng bộ kho local về arcrek/pii-masking main, mở khóa FE-01 (Login/Logout/Session) và vá 3 lỗi ghép thật với FastAPI PR #37 hoàn toàn trong frontend/."
status: completed
priority: P1
effort: "1d"
branch: feat/fe01-auth-and-api-integration
tags: [frontend, auth, api, testing]
blockedBy: []
blocks: []
created: 2026-12-09
---

# FE-01 Đăng nhập/Đăng xuất thật & Ghép nối API PR #37

## Tổng quan

Kế hoạch này đồng bộ bản làm việc cục bộ về `arcrek/pii-masking` nhánh `main` (`7bb689c`, đã merge PR #37 ngày 2026-12-08) và hoàn thiện **Ưu tiên 1** hoàn toàn trong `frontend/` (không sửa code backend Python/DB và không cài thêm gói npm mới): mở khóa `FE-01` (Đăng nhập/Đăng xuất thật + tự kiểm tra phiên `/api/v1/auth/me`) và vá 3 điểm lệch thực tế khi ghép với FastAPI PR #37 (xoay `region_id` qua các revision kể cả mutation xếp hàng, chặn khóa khi 0 trang với toolbar luôn hiển thị `#lockRevisionBtn`, và dev proxy giữ `Host`). <!-- Updated: Validation Session 1 & Red-Team Review -->

## Các giai đoạn thực hiện

| Đợt | Giai đoạn | Trạng thái |
|-----|-----------|------------|
| 1 | [Đợt 1: Đồng bộ Git, Nối FE-01 Auth & Vá 3 lỗi ghép thật](./phase-01-git-sync-auth-and-integration-fixes.md) | Completed |
| 2 | [Đợt 2: Unit Test, Playwright API E2E & Kiểm thử ghép FastAPI thật](./phase-02-unit-e2e-and-live-fastapi-verification.md) | Completed |

## Luồng xác thực & ranh giới HTTP

```mermaid
flowchart LR
    L["/login/ (frontend/login/main.jsx)"] -->|"GET /me · POST /login"| AA["frontend/authAdapter.js"]
    A["Workspace (frontend/App.jsx)"] -->|"GET /me · POST /logout"| AA
    A -->|"list · load · save · lock · retry"| RA["frontend/reviewAdapter.js"]
    AA --> AC["frontend/apiClient.js\n(Điểm gọi fetch() duy nhất)"]
    RA --> AC
    AC --> API["FastAPI PR #37 (/api/v1/auth/* & /api/v1/documents/*)"]
```

## Phạm vi, Ngoài phạm vi & Ràng buộc

- **Trong phạm vi:** Đồng bộ git (`merge --ff-only`, trỏ upstream `origin/main`, giữ nguyên 2 stash, nhánh `backup/main-before-arcrek-20261127` và cả 2 đường dẫn `plans/`); nâng cấp `frontend/apiClient.js`; tạo `frontend/authAdapter.js` (kèm `createAuthAdapter`); mở khóa `frontend/login/main.jsx` + `frontend/login/styles.css`; nối `/api/v1/auth/me`, username badge & `#logoutBtn` (kèm phục hồi CSRF/chống zombie session & BFCache) + remap `region_id` (gồm mutation xếp hàng) trong `frontend/App.jsx`, `frontend/regionHelpers.js`, `frontend/studio.css`; sửa `Studio.jsx` (toolbar + `#lockRevisionBtn` khi 0 trang) & `reviewAdapter.js` (guard mock 0 trang); thêm proxy `/api` (`changeOrigin: false`) trong `frontend/vite.config.js`; cập nhật `frontend/unit/apiClient.test.js`, `frontend/tests/api-errors.spec.js`, và chạy kiểm thử ghép thật qua runner `$env:TEMP` gọi `create_app(..., engine=sqlite_engine)`.
- **Ngoài phạm vi:** Chưa nối các endpoint thuộc PR #38 (`FE-04` polling `/jobs`, `FE-12` xóa `DELETE /documents/{id}`, `FE-11` xuất/tải `/exports` & `/verification`); không sửa file Python/DB/Alembic; không thêm package npm; không thêm tính năng mock mới.
- **Ràng buộc:** Giữ phong cách Paper Studio và `prefers-reduced-motion`; giữ duy nhất 1 điểm gọi `fetch(` tại `frontend/apiClient.js`; giữ CSRF fail-closed (chỉ miễn cứng cho `POST` + `path === '/api/v1/auth/login'` + `formData === undefined`); không phản chiếu chuỗi lỗi thô của server ở `401`/`5xx`; giữ xanh `38/38` mock E2E trên Chromium chuẩn CI.

## Truy vết điểm mở rộng (Extension Trace)

- **Biến thể kế tiếp chắc chắn xảy ra:** PR #2 nối `FE-04/11/12` khi PR #38 merge và nâng cấp sang Phase 5 (`VER-06` bổ sung candidate mới sau khóa).
- **Đường nối ổn định:** `frontend/apiClient.js`, `frontend/authAdapter.js` và `frontend/vite.config.js` giữ nguyên 100% ở PR #2; PR #2 chỉ bổ sung hàm adapter vào `frontend/reviewAdapter.js` và UI tại `Queue.jsx`/`Dlp.jsx`.
- **Nâng cấp kế tiếp khi có `entity_id`:** Ngay khi `SE2` bổ sung `entity_id: Optional[str]` vào `ReviewRegionDTO`, chỉ cần sửa ~10 dòng trong helper tại `frontend/regionHelpers.js` để ưu tiên khớp trực tiếp theo `entity_id` trước chữ ký tọa độ.

## Tiêu chí nghiệm thu tổng thể

- [x] Quét `fetch(` trong `frontend/*.js`, `frontend/*.jsx`, `frontend/login/*.jsx` chỉ khớp duy nhất trong `frontend/apiClient.js`.
- [x] `npm --prefix frontend run test:unit` pass 100% (bao gồm test miễn CSRF hẹp chỉ `POST /api/v1/auth/login` JSON, `RateLimitError` `429` không `headers`, allowlist `401` gồm `SESSION_REVOKED`/`USER_INACTIVE`, `createAuthAdapter` cả `mock` và `api`, và remap/resolveTarget/fail-closed `regionHelpers`).
- [x] `npm --prefix frontend run build` thoát mã `0` (`sampleDocuments` tách chunk riêng khỏi `index-*.js`).
- [x] Cài Chromium chuẩn của Playwright (`npx --prefix frontend playwright install chromium`); `npm --prefix frontend run test:e2e -- --workers=1` pass `38/38` (mock mode, desktop + mobile) và `npm --prefix frontend run test:e2e:api -- --workers=1` pass 100% (bao gồm ca cũ + các ca `FE-01`, `429`, zombie-logout, queued mutation + UUID rotation, `#lockRevisionBtn` 0 trang).
- [x] Smoke test thật qua launcher tạm ngoài repo (`$env:TEMP`) gọi `create_app(cfg, engine=sqlite_engine)` (mount `frontend/dist`, `STORAGE_ROOT` + `TEMP_STORAGE_DIR` trong `$env:TEMP`, seeded demo users) đi trọn `login → /me → upload → review PATCH (giữ selected) → manual box → Undo/Redo không 422 → lock → logout → /me 401`, và `./storage/temp` trong repo sạch hoàn toàn.
- [x] `python scripts/check_secrets.py --path .` trả `0` lỗi và mọi thay đổi nằm gọn trong `frontend/` + `plans/`.

## Phối hợp liên module sau PR

- Nhắn `SE2` (`@RalfRicardo`) bổ sung `entity_id: Optional[str]` vào `ReviewRegionDTO` ở tuần sau (không cần migration DB vì cột `ReviewRegionORM.entity_id` đã tồn tại).
- Rà soát PR `feat/se3-ocr-core-pipeline` (`ML-08`) của `SE3` về khớp tọa độ `PageIR`/`VisualRect`.

## Validation Log

### Session 1 — 2026-12-09
**Trigger:** `/akk-plan validate and red-team`
**Questions asked:** 2

### Verification Results
- **Tier:** Light (Fact Checker, 2 phases)
- **Claims checked:** 10
- **Initial Check:** Verified: 4 | Failed: 6 | Unverified: 0
- **Post-Propagation Status:** Verified: 10 | Failed: 0 | Unverified: 0

#### Failures (caught & resolved via Red-Team + Validation Session 1)
1. `[Fact Checker]` `config/system_config.py:248-253, 316-317` & `app/main.py:302-307, 455` — Chạy trực tiếp `uvicorn app.main:app` (`engine=None`) với `sqlite://` bị `validate_database_url()` chặn cứng lúc startup; ngoài ra `phase-02` thiếu biến `TEMP_STORAGE_DIR` (`config/system_config.py:111`) khiến PDF upload rơi vào `./storage/temp/` trong repo.
2. `[Fact Checker]` `frontend/Studio.jsx:58-61, 427-435, 610-612` — Khi `pages.length === 0`, `Studio.jsx:427` return sớm làm `canLock`/`lockBlockerText`/`#sampleDocSelect` thành dead code; đồng thời `phase-02` kiểm tra sai selector `#lockReviewBtn` thay vì `#lockRevisionBtn`.
3. `[Fact Checker]` Host environment + `frontend/playwright.config.js:10` — Máy local chưa cài `chrome.exe` và chưa tải Playwright Chromium cache, nên lệnh `$env:PLAYWRIGHT_CHANNEL='chrome'` sẽ fail trước khi chạy test.
4. `[Fact Checker]` `frontend/apiClient.js:68-82` & `frontend/unit/apiClient.test.js:70-74` — Trong Node ESM thuần không qua Vite, `isMockMode()` luôn trả `false` nên `authAdapter.js` cần `createAuthAdapter(...)` để unit test nhánh `mock`.
5. `[Fact Checker]` `app/api/routes/auth.py:76, 166, 190, 199-208`, `app/security/csrf.py:70-76, 79-106`, `app/services/review_service.py:329-340, 418-432, 460-476, 644, 671-681` — 5 tham chiếu số dòng backend trong `phase-01` bị lệch so với `arcrek/pii-masking@7bb689c`.
6. `[Fact Checker]` Local `git branch -vv` & `git status -sb` — Sau `git remote rename origin ralf`, `main` vẫn track `ralf/main` nếu thiếu `git branch --set-upstream-to=origin/main main`, và thiếu bảo toàn tệp untracked thứ 2 (`plans/journals/2026-12-09-fe01-auth-and-pr37-integration-plan.md`).

#### Questions & Answers

1. **[Risks · Môi trường E2E]** Máy hiện chưa cài Chrome (chỉ có sẵn Edge) — bạn muốn chạy Playwright E2E bằng trình duyệt nào?
   - Options: `(Recommended) Dùng Microsoft Edge có sẵn ($env:PLAYWRIGHT_CHANNEL='msedge') để chạy ngay, không cần tải thêm ~150MB` | `Tải Chromium chuẩn của Playwright (npx --prefix frontend playwright install chromium) để khớp 100% với CI GitHub`
   - **Answer:** `Tải Chromium chuẩn của Playwright (npx --prefix frontend playwright install chromium) để khớp 100% với CI GitHub`
   - **Rationale:** Đồng nhất 100% môi trường trình duyệt với `.github/workflows/ci.yml` (`chromium`), loại bỏ `$env:PLAYWRIGHT_CHANNEL='chrome'` khỏi toàn bộ lệnh kiểm chứng.

2. **[Assumptions · Live Smoke Test]** Vì `app/main.py` chặn `sqlite://` khi `engine=None`, bạn muốn chạy kiểm thử ghép FastAPI thật theo cách nào?
   - Options: `(Recommended) Dùng script khởi chạy tạm ngoài repo ($env:TEMP) gọi create_app(cfg, engine=sqlite_engine) kèm TEMP_STORAGE_DIR trong $env:TEMP (y hệt test PR #37, 0 dòng sửa backend)` | `Chạy PostgreSQL 16 cục bộ / Docker để khởi chạy thẳng uvicorn app.main:app`
   - **Answer:** `(Recommended) Dùng script khởi chạy tạm ngoài repo ($env:TEMP) gọi create_app(cfg, engine=sqlite_engine) kèm TEMP_STORAGE_DIR trong $env:TEMP (y hệt test PR #37, 0 dòng sửa backend)`
   - **Rationale:** Giữ nguyên ràng buộc 0 chỉnh sửa Python backend trong `plan.md`, đồng thời cô lập hoàn toàn DB, `STORAGE_ROOT` và `TEMP_STORAGE_DIR` bên ngoài repo.

#### Confirmed Decisions
- **Playwright Browser:** Cài và chạy bằng Chromium chuẩn của Playwright (`npx --prefix frontend playwright install chromium`), bỏ `$env:PLAYWRIGHT_CHANNEL='chrome'`.
- **Live FastAPI Smoke Test:** Dùng launcher tạm ngoài repo trong `$env:TEMP` gọi `create_app(cfg, engine=sqlite_engine)` và đặt cả `STORAGE_ROOT` lẫn `TEMP_STORAGE_DIR` trong `$env:TEMP`.
- **Red-Team Fixes:** Chấp thuận và áp dụng toàn bộ 10/10 phát hiện từ `Security Adversary` và `Assumption Destroyer`.

#### Action Items
- [x] Chỉnh 5 tham chiếu số dòng backend `arcrek/pii-masking@7bb689c` và bổ sung `merge --ff-only`, `set-upstream-to`, bảo toàn journal ở Bước 0 trong `phase-01`.
- [x] Siết chặt CSRF exemption, bổ sung `SESSION_REVOKED`/`USER_INACTIVE`, `res.headers?.get?.(...)`, `createAuthAdapter(...)`, kiểm `/auth/me` mọi lúc kể cả `?logged_out=1`, xóa mật khẩu mọi lỗi, `clearSessionPiiState` + `pageshow` BFCache, chống zombie logout, `resolveTargetRegionId` cho mutation xếp hàng, và giữ toolbar + `#lockRevisionBtn` khi 0 trang trong `phase-01`.
- [x] Sửa `#lockReviewBtn` → `#lockRevisionBtn`, bỏ `PLAYWRIGHT_CHANNEL='chrome'`, thêm `playwright install chromium`, ghim dải version `requirements.txt`, và chuyển smoke test sang launcher `$env:TEMP` (`create_app(..., engine=sqlite_engine)` + `TEMP_STORAGE_DIR`) trong `phase-02`.
- [x] Đồng bộ `plan.md` và cập nhật `plans/journals/2026-12-09-fe01-auth-and-pr37-integration-plan.md`.

#### Impact on Phases
- **Phase 1:** Cập nhật lại toàn bộ các mục Ngữ cảnh, Bước 0, `apiClient.js`, `authAdapter.js`, `login/main.jsx`, `regionHelpers.js`, `App.jsx`, `Studio.jsx`, và Todo checklist.
- **Phase 2:** Mở rộng `unit/apiClient.test.js` & `tests/api-errors.spec.js`, thay lệnh `uvicorn app.main:app` + SQLite bằng runner `$env:TEMP`, và thay `PLAYWRIGHT_CHANNEL='chrome'` bằng `npx --prefix frontend playwright install chromium`.

### Whole-Plan Consistency Sweep
- Files reread: `plan.md`, `phase-01-git-sync-auth-and-integration-fixes.md`, `phase-02-unit-e2e-and-live-fastapi-verification.md`
- Decision deltas checked: 12 (10 Red-Team + 2 Validation)
- Reconciled stale references: 0
- Unresolved contradictions: 0

## Red Team Review

### Session — 2026-12-09
**Reviewers:** Security Adversary (Fact Checker) + Assumption Destroyer (Fact Checker)
**Findings:** 10 (10 accepted, 0 rejected — deduplicated from 17 raw findings across both reviewers)
**Severity breakdown:** 6 Critical, 2 High, 2 Medium

| # | Finding | Severity | Disposition | Applied To |
|---|---------|----------|-------------|------------|
| 1 | `uvicorn app.main:app` + SQLite crash ở startup gate & rò PDF vào `./storage/temp/` | Critical | Accept | `plan.md` & Phase 2 |
| 2 | Zombie server session khi logout lỗi/thiếu CSRF & `?logged_out=1` bỏ qua `/auth/me` | Critical | Accept | Phase 1 & Phase 2 |
| 3 | Rò PII/`currentUser` khi `401`, race khi logout, mount sớm trước `/me` & BFCache | Critical | Accept | Phase 1 & Phase 2 |
| 4 | Mutation xếp hàng `Studio.jsx` đánh rơi thao tác khi UUID xoay & sai `selected` (phá mock `null`) | Critical | Accept | Phase 1 & Phase 2 |
| 5 | Chặn khóa 0 trang ở `Studio.jsx` là dead code (`if (!page) return`) & sai ID `#lockReviewBtn` | Critical | Accept | `plan.md`, Phase 1 & Phase 2 |
| 6 | Cổng kiểm chứng ép `PLAYWRIGHT_CHANNEL='chrome'` nhưng máy thiếu Chrome | Critical | Accept | `plan.md` & Phase 2 |
| 7 | `authAdapter.js` không test được nhánh `mock` dưới `node --test` thiếu DI | High | Accept | `plan.md`, Phase 1 & Phase 2 |
| 8 | Thiếu mã `401` (`SESSION_REVOKED`/`USER_INACTIVE`), kẹt form `/login/` khi `5xx`, giữ MK & `res.headers` crash | High | Accept | Phase 1 & Phase 2 |
| 9 | Bước 0 Git track nhầm `ralf/main`, thiếu bảo toàn journal & 5 tham chiếu dòng backend sai | Medium | Accept | Phase 1 |
| 10 | Siết hẹp miễn CSRF chỉ `POST /api/v1/auth/login` JSON không query & ghim dải version `.venv` | Medium | Accept | `plan.md`, Phase 1 & Phase 2 |

### Whole-Plan Consistency Sweep
- Files reread: `plan.md`, `phase-01-git-sync-auth-and-integration-fixes.md`, `phase-02-unit-e2e-and-live-fastapi-verification.md`
- Decision deltas checked: 12 (10 Red-Team + 2 Validation)
- Reconciled stale references: 0
- Unresolved contradictions: 0
