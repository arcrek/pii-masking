---
title: "Tách apiClient.js, chuẩn hóa VITE_API_MODE & Playwright test lỗi HTTP"
description: "Kế hoạch 2 giai đoạn ngắn gọn trong frontend/: tách lớp HTTP apiClient.js, nối nhánh upload API bắt lỗi 413/422 trên Queue.jsx và chạy bộ Playwright E2E thật ở chế độ VITE_API_MODE=api."
status: completed
priority: P1
effort: "1d"
branch: feat/fe-api-client-error-tests
tags: [frontend, api, testing]
blockedBy: []
blocks: []
created: 2026-12-06
---

# Tách `apiClient.js`, chuẩn hóa `VITE_API_MODE` & Playwright test lỗi HTTP

## Tổng quan

Sau khi PR #33 đã hợp nhất vào `main` (`1a4f607`), nhiệm vụ kế tiếp của `SE1` trong tuần **07/12 – 13/12/2026** (theo [261206-0607-pm-progress-and-sprint-assignment-w06.md](../reports/261206-0607-pm-progress-and-sprint-assignment-w06.md)) được chia thành **2 PR an toàn** để không phải viết lại khi `SE2` (Phú Vinh) chốt hợp đồng HTTP `CORE-03` vào Thứ 2–Thứ 3:

- **PR #1 (kế hoạch này):** Dựng lớp transport dùng chung `frontend/apiClient.js`, chuyển biến môi trường chuẩn `VITE_API_MODE=api|mock` (giữ tương thích ngược `VITE_REVIEW_ADAPTER_MODE`), nối gọn nhánh upload PDF chế độ `api` ở `Queue.jsx` để bắt được mã lỗi `413`/`422`, và bổ sung cấu hình + bộ test Playwright E2E chạy thật trên bản build `VITE_API_MODE=api` bằng `page.route()` cho đủ 5 trạng thái lỗi `401 / 403 / 409 / 413 / 422`.
- **PR #2 (tuần tới, sau khi `SE2` chốt `CORE-03`):** Khớp route cuối cùng và nối giao diện cho `FE-01` (Login/Logout), `FE-04` (Polling job), `FE-12` (Xóa tài liệu).

## Các giai đoạn thực hiện

| Giai đoạn | Nội dung chính | Trạng thái |
| --- | --- | --- |
| 1 | [Đợt 1: Tách `apiClient.js`, tái cấu trúc `reviewAdapter.js` & nhánh upload API ở `Queue.jsx`](./phase-01-api-client-adapter-queue.md) | Completed |
| 2 | [Đợt 2: Tách cấu hình Playwright `api` mode (`4176`) & bộ test E2E lỗi HTTP `401/403/409/413/422`](./phase-02-api-mode-playwright-e2e.md) | Completed |

## Kiến trúc ranh giới HTTP

```mermaid
flowchart LR
    subgraph UI["Màn hình React (0 lời gọi fetch trực tiếp)"]
        Q["Queue.jsx\n(Upload PDF -> 413 / 422)"]
        A["App.jsx + Studio.jsx\n(401 / 403 / 409 / 422)"]
        L["login/main.jsx\n(Nối ở PR #2)"]
    end

    subgraph AD["Lớp Adapter (Sửa mapping 1 chỗ khi SE2 chốt CORE-03)"]
        RA["reviewAdapter.js\n(list/load/save/lock/retry/upload)"]
    end

    subgraph HTTP["Lớp Transport duy nhất"]
        AC["apiClient.js\n(VITE_API_MODE=api|mock)\ncredentials:include · X-CSRF-Token\n401·403·409·413·422"]
    end

    Q --> RA
    A --> RA
    L -. "PR #2" .-> AC
    RA -- "mode === api" --> AC
    RA -- "mode === mock\n(lazy import)" --> SD["sampleDocuments.js"]
    AC --> API["/api/v1/*\n(Playwright page.route ở test:e2e:api\nhoặc Backend SE2 thật)"]
```

## Phạm vi, Ngoài phạm vi & Ràng buộc

- **Trong phạm vi (chỉ trong `frontend/`):**
  - Tạo `frontend/apiClient.js` là điểm gọi `fetch()` duy nhất.
  - Tái cấu trúc `frontend/reviewAdapter.js` ủy quyền HTTP sang `apiClient.js`, re-export lại các lớp lỗi cũ và thêm `uploadReviewDocument(file)`.
  - Cập nhật `frontend/Queue.jsx`, `frontend/App.jsx`, `frontend/studio.css` chỉ để xử lý luồng upload chế độ `api` + banner lỗi `413`/`422` + nút thử lại (và xử lý `401` hết phiên).
  - Thêm `frontend/playwright.api.config.js` (cổng `4176`, `VITE_API_MODE='api'`), cập nhật `frontend/playwright.config.js` (`testIgnore`), thêm script `"test:e2e:api"` trong `frontend/package.json`, và tạo `frontend/tests/api-errors.spec.js`.
- **Ngoài phạm vi:**
  - Không chỉnh sửa `.github/workflows/ci.yml` hay bất kỳ tệp Python/Alembic nào ở backend.
  - Không thêm công tắc đổi chế độ qua URL query (`?mode=api`) hay `localStorage`.
  - Không thêm bất kỳ tính năng mock mới nào.
  - Không làm trước UI cho `FE-01` (Login/Logout), `FE-04` (Polling job), `FE-12` (Xóa tài liệu) trước khi `SE2` chốt `CORE-03`.
  - Không cài thêm gói npm mới (không `axios`, `ky`, `cross-env`).
- **Ràng buộc:** Tạo nhánh mới từ `main` đã `git pull origin main` (bao gồm PR #33); giữ nguyên `38/38` ca Playwright mock hiện tại; giữ `sampleDocuments.js` nạp lười tách chunk (không nạp ở chế độ `api`).

## Truy vết điểm mở rộng (Extension Trace)

- **Biến thể kế tiếp chắc chắn xảy ra:** PR #2 nối `FE-01` (Auth Login/Logout), `FE-04` (Queue job polling), `FE-12` (Delete document) và sau đó `FE-11` (DLP Export) vào API `CORE-03` thật của `SE2`.
- **Đường nối ổn định (Stable seam):** `frontend/apiClient.js` giữ cố định chuẩn transport (`credentials: 'include'`, fail-closed CSRF, `FormData` multipart, kiểm tra `/api/v1/`, và 5 lớp lỗi `401`/`403`/`409`/`413`/`422`).
- **Phần phải sửa khi `SE2` chốt route vs phần giữ nguyên:**
  - *Sẽ sửa/thêm ở PR #2:* Chỉ bổ sung/điều chỉnh các hàm adapter trong `reviewAdapter.js` (hoặc thêm `authAdapter.js`) và gắn vào UI ở `login/main.jsx`, `Queue.jsx`, `Dlp.jsx`.
  - *Giữ nguyên 100%:* Toàn bộ `apiClient.js`, `PageViewerCanvas.jsx`, `EntitySidebar.jsx`, `Studio.jsx`, `studioShortcuts.js`, `taxonomy.js`, và bộ test `api-errors.spec.js` (chỉ cập nhật pattern route nếu URL đổi).
- **Cách chứng minh:** Node ESM unit test kiểm tra `apiClient.js` độc lập với JSON lẫn `FormData`, và bộ Playwright `test:e2e:api` chạy trên bản build `VITE_API_MODE=api` thật.

## Tiêu chí nghiệm thu tổng thể

- [x] Toàn bộ thay đổi chỉ nằm trong `frontend/` (và `plans/` nếu ghi nhật ký), 0 thay đổi ở `.github/workflows/ci.yml` hay thư mục backend, 0 dependency npm mới.
- [x] `Select-String -Path frontend\*.js,frontend\*.jsx -Pattern "fetch\("` chỉ khớp duy nhất trong `frontend/apiClient.js`.
- [x] Unit test Node ESM cho `apiClient.js` & `reviewAdapter.js` đạt 100% (`401/403/409/413/422`, `FormData` không tự gắn `Content-Type`, thiếu `csrf_token` chặn trước khi gọi `fetch`, tương thích `VITE_API_MODE` & `VITE_REVIEW_ADAPTER_MODE`).
- [x] Cả `$env:VITE_API_MODE='mock'; npm --prefix frontend run build` (`sampleDocuments-*.js` tách chunk riêng) và `$env:VITE_API_MODE='api'; npm --prefix frontend run build` (cũng như build production mặc định) đều thoát mã `0` (`sampleDocuments` không bị gộp vào `index-*.js`).
- [x] `$env:PLAYWRIGHT_CHANNEL='chrome'; npm --prefix frontend run test:e2e -- --workers=1` đạt **38/38** (`desktop` + `mobile`, cổng `4175`).
- [x] `$env:PLAYWRIGHT_CHANNEL='chrome'; npm --prefix frontend run test:e2e:api -- --workers=1` đạt **100%** trên `desktop` (1440×900) và `mobile` (390×844) cho cả 5 trạng thái lỗi `401 / 403 / 409 / 413 / 422` (cổng `4176`, build ở `dist-api/`), `0` lỗi `pageerror`, và cả 2 cổng `4175`, `4176` đều sạch sau khi chạy. *(Lưu ý: gắn `test:e2e:api` vào `.github/workflows/ci.yml` để thực hiện ở PR #2 theo phạm vi đã chốt.)*

## Checklist đồng bộ nhanh với `SE2` (cho PR #2)

1. Auth endpoints (`/api/v1/auth/login`, `/logout`, `/me`) & tên cookie CSRF (`csrf_token`?).
2. Upload & List (`POST /api/v1/documents` tên field `FormData` là `file`?, `GET /api/v1/documents`).
3. Review draft route (`GET/PUT .../revisions/draft/regions` hay `GET/PATCH .../review`) & trường optimistic lock (`expected_revision_no` hay `If-Match`).
4. Lock revision endpoint (`POST /api/v1/documents/{id}/revisions/lock` hay `/review/lock`).
5. Delete document endpoint (`DELETE /api/v1/documents/{id}`).

## Validation Log

### Session 1 — 2026-12-06
**Trigger:** `/akk-plan validate plans/261206-1622-fe-api-client-error-tests/plan.md`
**Questions asked:** 3

### Verification Results
- **Tier:** Light (Fact Checker, 2 phases)
- **Claims checked:** 10
- **Initial Check:** Verified: 8 | Failed: 2 | Unverified: 0
- **Post-Propagation Status:** Verified: 10 | Failed: 0 | Unverified: 0

#### Failures (caught & resolved via Session 1 decisions)
1. `[Fact Checker]` `frontend/Queue.jsx:42, 104` & `frontend/fixtures.js:50-55` — `uploadReviewDocument` trong `phase-01` trả `status: 'PENDING_INTAKE'` và thiếu `uploader`/`processedPages`/`totalPages`, khiến `statuses[doc.status]` trong `Badge` và `.toLowerCase()` trong `Queue` bị `TypeError` → Đã bổ sung `fromBackendDocumentStatus()` + `normalizeQueueDocument()` trong `reviewAdapter.js` kèm fallback an toàn ở `Badge`.
2. `[Fact Checker]` `frontend/App.jsx:158, 559` — `Queue` luôn khởi tạo bằng `initialDocuments` (mẫu tĩnh) ngay cả ở chế độ `api` và chưa bị ẩn/xóa state khi gặp `401` (`authExpired`) → Đã bổ sung khởi tạo rỗng + nạp từ `listReviewDocuments()` ở chế độ `api`, đồng thời ẩn `#view-queue` và gọi `setDocuments([])` khi `401`.

#### Confirmed Decisions
- Map trạng thái tài liệu backend sang `statuses` của `Queue.jsx` trong `reviewAdapter.js` (`PENDING_INTAKE`→`processing`, `ANALYZED`→`review_ready`, `REDACTED`→`dlp_verified`, `REJECTED`→`page_error`) + `Badge` fallback.
- Ở chế độ `api`, khởi tạo `documents = []` nạp từ `listReviewDocuments()`; khi gặp `401` xóa sạch `documents` và ẩn cả `Queue` giống `Studio`/`Dlp`.
- Dùng chung `#queueUploadErrorBanner` + `#retryUploadBtn` cho `413`, `422`, `403` và lỗi mạng (riêng `401` xóa state & hiện `#authExpiredBanner`), giữ nguyên 100% hành vi `mock` khi `isMockMode = true`.

#### Action Items
- [x] Bổ sung `fromBackendDocumentStatus()` & `normalizeQueueDocument()` vào `phase-01` và kiểm thử Node ESM
- [x] Bổ sung cô lập `documents` chế độ `api` + dọn sạch khi `401` vào `phase-01` & `phase-02`
- [x] Thống nhất `#queueUploadErrorBanner` + `#retryUploadBtn` cho `413`/`422`/`403`/network ở `phase-01` & `phase-02`

### Whole-Plan Consistency Sweep
- **Files reread:** `plan.md`, `phase-01-api-client-adapter-queue.md`, `phase-02-api-mode-playwright-e2e.md`
- **Decision deltas checked:** 3 (Validation) + 12 (Red Team)
- **Reconciled stale references:** 0 (tất cả đều đồng nhất giữa `plan.md`, Đợt 1 và Đợt 2)
- **Unresolved contradictions:** 0

## Red Team Review

### Session — 2026-12-06
**Reviewers:** Security Adversary (Fact Checker) + Assumption Destroyer (Fact Checker)
**Findings:** 12 (12 accepted, 0 rejected — deduplicated from 17 raw findings across both reviewers)
**Severity breakdown:** 5 Critical, 5 High, 2 Medium

| # | Finding | Severity | Disposition | Applied To |
|---|---------|----------|-------------|------------|
| 1 | Fail-open mặc định `'mock'` trong build Docker production & fallback `""` bị nuốt | Critical | Accept | Phase 1 & plan.md |
| 2 | Dọn state `401` chưa hết (`docList`/`activeDocId`/`message`/`#view-policy`) & race hồi sinh phiên cũ | Critical | Accept | Phase 1 & Phase 2 |
| 3 | Auto-`PATCH` (`markPageViewed`) khi mở Studio & bấm `#reloadLatestBtn` làm vỡ 4/5 test E2E | Critical | Accept | Phase 2 |
| 4 | `normalizeQueueDocument` thiếu `title`/`pageCount` & lệch `created_at`/`file_size_bytes` (`204 null`) | Critical | Accept | Phase 1 |
| 5 | Unit test Node ESM không test được nhánh `api` khi `import.meta.env` là `undefined` | Critical | Accept | Phase 1 |
| 6 | `apiRequest()` thiếu chặn traversal `..`/`\`, control chars và mặc định `redirect: 'follow'` | High | Accept | Phase 1 |
| 7 | CSRF guard phân biệt hoa/thường theo denylist, cookie CSRF chưa lọc ASCII & thiếu assert header | High | Accept | Phase 1 & Phase 2 |
| 8 | Chưa khóa `retry(doc)` trên `REJECTED` ở `Queue.jsx`, thiếu guard upload song song & DOM trùng | High | Accept | Phase 1 & Phase 2 |
| 9 | Phản chiếu thô `errPayload.message` cho `5xx`/`401` (lộ chi tiết nội bộ) & chuỗi trắng | High | Accept | Phase 1 |
| 10 | Hai cấu hình Playwright đè chung `frontend/dist` & `playwright.config.js` chưa ghim `mock` | High | Accept | Phase 2 |
| 11 | Giới hạn `50 MB` ở Queue lệch `25 MB` backend & `<Landing />` gọi sớm `init()` | Medium | Accept | Phase 1 |
| 12 | Tiêu chí build `api` mâu thuẫn tree-shaking Vite 8, cú pháp env POSIX & Scenario 5 `init()` | Medium | Accept | plan.md, Phase 1 & Phase 2 |

### Post-Red-Team Consistency Sweep
- **Files reread:** `plan.md`, `phase-01-api-client-adapter-queue.md`, `phase-02-api-mode-playwright-e2e.md`
- **Applied changes checked:** 12/12
- **Reconciled stale references:** 0
- **Unresolved contradictions:** 0
