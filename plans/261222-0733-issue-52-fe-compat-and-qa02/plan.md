---
title: "Issue #52: SE1 Frontend Compatibility (#40/#41/BE-06/OCR-08/VER-01..06) & QA-02 Live E2E"
description: "Hoàn thiện Phase 2 và Phase 3 của Issue #52: đồng bộ Frontend với PR #61/#63/#64 (entity_id, INCONCLUSIVE, bảng VER-01..06, sửa badge hàng 1–2 Dlp.jsx, OCR-08 warnings, PAGE_RETRY/409 recovery) và xây dựng bộ QA-02 Playwright E2E không mock trên Docker Compose local."
status: in_progress
priority: P1
effort: "10h"
issue: 52
branch: feat/fe-issue52-compat-and-qa02
tags: [frontend, feature, issue-52, dlp, studio, ver-01-06, ocr-08, qa-02, e2e]
blockedBy: [261221-2129-pr60-rereview-fixes-and-rebase]
blocks: []
created: 2026-12-22
---

# Issue #52: SE1 Frontend Compatibility & QA-02 Live E2E

## Overview & Scope Challenge

Issue `#52` Phase 1 (**PR #60**, nhánh `feat/fe-pr38-jobs-exports-delete` @ `b69ea7a`, đóng `#45` & `#49`) đã hoàn tất và đang chờ `@arcrek` merge vào `main`. Kế hoạch này phủ trọn phần còn lại của Issue `#52`: **Phase 2** (tương thích contract với `#40`/`#41`/`BE-06`/`OCR-08`/`VER-01..06` + vá dứt điểm badge xanh hàng 1–2 ở `frontend/Dlp.jsx` đã hoãn từ PR #60) và **Phase 3** (bộ kiểm thử Playwright **`QA-02` E2E không mock** trên Docker Compose local).

- **Existing code:**
  - `frontend/regionHelpers.js:84` đã chuẩn bị sẵn `if (region.entityId) return 'entity:' + region.entityId`.
  - `frontend/App.jsx` đã có `detectFinishedJobTypes`, `pendingRetryPollDocIds`, `queueFinishedJobRefreshes` (tự định tuyến mọi job khác `EXPORT` sang refresh Studio).
  - `frontend/reviewAdapter.js:366-372` đã lược bỏ `entity_id` khỏi payload `PATCH /review`.
  - `frontend/Studio.jsx:542-546, 758-767` đã có `#pageWarningBanner`.
  - `evaluation/gold_suite/pdfs/` đã có đủ 40 PDF chuẩn (`GOLD-NATIVE-VN-01.pdf`, `GOLD-SCAN-VN-01.pdf`, `GOLD-MIXED-VN-01.pdf`).
- **Requested scope (`HOLD SCOPE`):** Làm trước Phase 1–2 (tương thích FE + unit/API E2E) theo đúng Pydantic schema đã đối chiếu trực tiếp từ PR `#61` (`4fc1aac`), PR `#63` (`d8db4ff`), PR `#64` (`7232c05`), và dựng sẵn harness Phase 3 (`QA-02` live E2E), rồi chạy live `QA-02` ngay khi `#60`/`#61`/`#63`/`#64`, `SE3 OCR` & `SE4 Redaction Engine` lên `main`.
- **Non-goals:** Không sửa Python backend/Alembic/worker/verification/Docker (thuộc PR `#61`/`#63`/`#64`); không tách refactor `useDocumentJobPolling`/`useDlpExports` (để PR refactor riêng); không đụng Issue `#59`; không làm `OPS-02` HTTPS live hay Phase 3 Hardening (`QA-06`, `QA-07`).
- **Complexity:** 1 pure helper mới (`frontend/dlpHelpers.js`), 1 config + 1 live spec tách thư mục (`frontend/playwright.live.config.js`, `frontend/tests-live/qa02-live-e2e.spec.js`), chỉnh sửa 11 file hiện có (`reviewAdapter.js`, `Dlp.jsx`, `Studio.jsx`, `Queue.jsx`, `App.jsx`, `studio.css`, `package.json`, `frontend/.gitignore`, `.dockerignore`, `unit/apiClient.test.js`, `tests/api-errors.spec.js`), 3 phase tuần tự.

## Confirmed Intake Decisions (2026-12-22)

1. **Chiến lược triển khai khi PR `#60`, `#61`, `#63`, `#64` chưa merge:** Làm trước Phase 1–2 (FE compat + unit/API E2E) theo contract đã đọc từ `#61`/`#63`/`#64` và tạo sẵn harness Phase 3 (`QA-02`), chạy nghiệm thu live `QA-02` ngay khi `#60`/`#61`/`#63`/`#64`, `SE3 OCR` & `SE4 Redaction Engine` lên `main`.
2. **Bố cục `frontend/Dlp.jsx`:** Giữ bảng tổng hợp 3 hàng (sửa hàng 1–2 fail-closed theo `VER-01`/`VER-03`, tuyệt đối không hiện badge xanh `"Đã xuất"` khi `FAIL`/`INCONCLUSIVE`) + nâng cấp `#dlpVerificationDetails` thành bảng chi tiết `VER-01..06` (kèm `VER-SUBPROCESS` nếu có; fallback về danh sách phẳng khi `details.checks` vắng để giữ tương thích test hiện có).
3. **Viewport `QA-02` live E2E:** Chạy `desktop` (`1440×900`, `workers: 1`) trong `frontend/playwright.live.config.js` để tránh nhân đôi thời gian OCR/ML thật (~2–4 phút), giữ coverage `desktop + mobile` ở `test:e2e` và `test:e2e:api`.

## Cross-Plan Dependencies

| Relationship | Plan | Status |
| :--- | :--- | :---: |
| Builds on | `261221-2129-pr60-rereview-fixes-and-rebase` | completed |
| Advances | `261216-1406-sprint-w07-member-execution-core-mvp` | pending |

## Extension Trace (Verification & Warning Rendering Boundary)

- **Hợp đồng ổn định:** `frontend/dlpHelpers.js` (`resolveEffectiveDlpStatus`, `extractVerificationChecks`, `deriveDlpSummaryRowStatuses`, `formatPageWarning`) — nhận bất kỳ mã chốt `VER-*` nào từ `VerificationSummary.to_report_details().checks` (`app/verification/models.py`) và bất kỳ mã cảnh báo nào từ `DocumentPageORM.warnings`.
- **Biến thể kế tiếp có cơ sở:** Khi backend/ML bổ sung `VER-07` hoặc mã cảnh báo `OCR-08` mới (ví dụ `LOW_DPI`, `SKEW_EXTREME`), chỉ cần thêm nhãn tiếng Việt vào bảng lookup trong `dlpHelpers.js`; mọi mã chưa có trong lookup tự động render nguyên văn an toàn theo thứ tự chữ cái và tuân thủ nguyên tắc fail-closed (`FAIL > INCONCLUSIVE > PASS`) mà không cần sửa logic của `Dlp.jsx` hay `Studio.jsx`.

## Phases

| Phase | Name | Status |
| :---: | :--- | :---: |
| 1 | [Tương thích Contract FE (#40/#41/BE-06/OCR-08/VER-01..06) & Sửa Badge Dlp.jsx](./phase-01-fe-contract-compat-and-dlp-ver01-06.md) | Completed |
| 2 | [Bổ sung Unit Tests & Playwright API E2E Hồi quy](./phase-02-unit-and-api-e2e-regression-suite.md) | Completed |
| 3 | [Xây dựng Harness & Chạy Nghiệm thu QA-02 E2E Không Mock trên Docker Compose Local](./phase-03-qa02-live-e2e-harness-and-compose-run.md) | In Progress |

## Load-Bearing Assumptions & Dependency Gate

- **Contract đã kiểm chứng trực tiếp trên remote refs (`2026-12-22`):**
  - **PR #61** (`origin/fix/se2-issues-40-41-pg16-hardening` @ `4fc1aac`): `ReviewRegionDTO.entity_id`, `RegionUpdatePayload` (`extra="forbid"`), `VerificationReportResponse.export_id: Optional[str] = None`, `ReviewPageDTO.warnings: List[str]`, `_derive_page_type` hỗ trợ `SCANNED_FLATTENED`, `409 ANALYSIS_ALREADY_IN_PROGRESS`.
  - **PR #63** (`origin/feat/se2-be06-worker-pipeline-orchestrator` @ `d8db4ff`): `JobType = Literal["ANALYZE", "EXPORT"]` (`PAGE_RETRY` chạy dưới dạng `ANALYZE` với `idempotency_key="retry:{doc_id}:p{page}:r{rev}"`), `export_stage.py` ghi `details: { verifier_version, overall_status, revision_no, total_leak_count, checks }` kèm `export_id=None`, giữ revision `LOCKED` và mark job `FAILED` khi `FAIL`/`INCONCLUSIVE`, `analyze_stage.py` gắn `ML_DEGRADED_RULE_ONLY` vào `page.warnings`.
  - **PR #64** (`origin/feat/ml1-verification-ver02-ver04-ver05-ver06` @ `7232c05`): check codes `VER-01`, `VER-02`, `VER-03`, `VER-04`, `VER-06` (và `VER-SUBPROCESS` từ `export_stage.py`), mỗi `CheckResult` có `check_code`, `status`, `leak_count`, `findings[]`, `metadata`; còn `VER-05` là orchestrator tổng hợp trong `app/verification/runner.py` (phản ánh qua `overall_status`, không phải một hàng độc lập trong `checks`).
  - **SE4 Redaction Engine (`origin/feat/red-01-07-redaction-engine`):** `export_stage.py:288-292` yêu cầu `app/redaction/engine.py` để tạo artifact thật (nếu thiếu sẽ lỗi `TerminalJobError("REDACTION_ENGINE_UNAVAILABLE")`), đồng thời `app/worker/stages/verify_subprocess.py:58-62` của PR #63 hiện chưa truyền `expected_page_boxes` / `require_full_suite=True` nên `VER-04` sẽ chưa phát ra cho tới khi BE-06 nối tham số này — do đó `QA-02` nghiệm thu chính thức (`VER-01`, `VER-02`, `VER-03`, `VER-04`, `VER-06` + tổng hợp `VER-05` `PASS`) giữ trạng thái `BLOCKED`/`PENDING` cho tới khi đủ `VER-04` (tách biệt với `Compatibility smoke test`). <!-- Red Team 2026-12-22: F6 --> <!-- Peer Review 2026-12-22: R1 -->
  - **Giới hạn DTO Queue (`DocumentListItemResponse`):** Endpoint `GET /api/v1/documents` cung cấp `error_page`/`error_reason`, chưa có `page.warnings` hoặc cờ `NEEDS_ATTENTION` ở cấp danh sách; Queue hiển thị `OCR-08` trong giới hạn DTO này (`errorPage`, `formatPageWarning(errorReason)`, trạng thái job retry), không tự mở rộng backend hay gọi N+1 `/review` cho từng tài liệu. <!-- Peer Review 2026-12-22: R4 -->
- **Rủi ro lệch hợp đồng khi review PR phụ thuộc:** Trước khi mở PR cho Issue `#52`, kiểm tra `git diff` trên `app/contracts/api.py`, `app/verification/models.py`, và `app/worker/stages/export_stage.py` sau khi `#61`/`#63`/`#64` merge vào `main`; nếu có đổi tên field thì cập nhật tập trung tại `frontend/reviewAdapter.js` và `frontend/dlpHelpers.js`.
- **Ràng buộc tách nhánh:** Không commit kế hoạch hoặc code của `#52` vào PR #60; khi bắt đầu `/akk-implement`, tạo nhánh mới `feat/fe-issue52-compat-and-qa02` từ `origin/main` (sau khi PR #60 merge; hoặc tạm rẽ từ `b69ea7a` nếu làm trước rồi rebase lên `main`).

## Rebase & Pre-PR Sync (2026-12-25)

- **Đã merge lên `origin/main`:** **PR #60** (`1ac826e`, gồm commit bổ sung `02202d2` về cross-doc `401`/`404` và `detectFinishedJobTypes` first-poll guard), **PR #61** (`2289167`, Issues `#40`/`#41` hardening), và **PR #64** (`dab9dee`, `VER-02`/`VER-04`/`VER-05`/`VER-06`).
- **Trạng thái nhánh:** Đã rebase `feat/fe-issue52-compat-and-qa02` tuyến tính lên `origin/main` (`384ac19`), bảo toàn toàn bộ guard/test của `02202d2` (`Test B5`, `Test B6`) cùng toàn bộ Phase 1–3 Issue `#52` (`Test E1..E4b`), và bổ sung sửa review PR #72 (`App.jsx` xóa state DLP fail-closed khi gặp 404 không phải `DOCUMENT_NOT_FOUND` + `Test E2`, `qa02-live-e2e.spec.js` `reviewAllPages` kiểm tra overlay theo trang hiện tại, và bản địa hóa 6 mã lỗi worker terminal trong `dlpHelpers.js`).
- **Đối chiếu contract:** Đã kiểm chứng `app/contracts/api.py` trên `origin/main` (`ReviewRegionDTO.entity_id`, `RegionUpdatePayload`, `VerificationReportResponse.export_id: Optional[str]`, `ReviewPageDTO.warnings`) và delta mới nhất của PR `#63` (`61a03ae`); không phát sinh lệch schema FE.
- **Phụ thuộc còn chờ để chạy Live `QA-02`:** PR `#63` (`61a03ae`), PR `#48` (`ee15e38`), `SE3 OCR` (`0c70b4d`), và Issue `#69` (security headers trên SPA/`/login/`) chưa merge lên `main`; phần PR này dùng `Refs #52` để giữ Issue `#52` mở cho tới khi nghiệm thu xong `QA-02` trên Docker Compose.

## Validation Log

### Session 1 — 2026-12-22
**Trigger:** Manual `/akk-plan validate` on Issue #52 plan
**Questions asked:** 3

### Verification Results
- **Tier:** Standard (3 phases; Fact Checker + Contract Verifier + Flow Tracer)
- **Claims checked:** 24
- **Verified:** 20 | **Failed:** 4 (resolved via Q1–Q3; 0 remaining) | **Unverified:** 0

#### Failures
1. `[Contract Verifier]` `frontend/Dlp.jsx:34` — Điều kiện `(!matchingExport || !verification.exportId || verification.exportId === matchingExport.exportId)` có thể loại bỏ nhầm báo cáo `FAIL`/`INCONCLUSIVE` mới hơn có `exportId` khác `matchingExport.exportId` (nguy cơ fail-open).
2. `[Fact Checker]` `plans/261222-0733-issue-52-fe-compat-and-qa02/phase-01-fe-contract-compat-and-dlp-ver01-06.md` — Lệch dòng tham chiếu: `reviewAdapter.js` `normalizeRegion` thực tế ở `:213-229` (không phải `:209-225`), `Studio.jsx` `#pageWarningBanner`+`#pageReviewBar` ở `:758-801` (không phải `:756-800`), `plan.md` ghi `:756-765` thay vì `:758-767`, và thiếu line range cụ thể cho `App.jsx` (`:473-506`, `:1331-1335`, `:1506-1510`, `:1670-1674`).
3. `[Contract Verifier / Flow Tracer]` `frontend/Studio.jsx:297-308` & `phase-03-qa02-live-e2e-harness-and-compose-run.md` — `acceptAll()` (`#acceptAllBtn`) chỉ duyệt các vùng thuộc trang hiện tại (`safePageNumber`), nên Ca 1–3 trong `qa02-live-e2e.spec.js` bắt buộc phải lặp duyệt từng trang `1..pageCount` trước khi bấm `#lockRevisionBtn`.
4. `[Fact Checker]` `docker/Dockerfile` & `phase-03-qa02-live-e2e-harness-and-compose-run.md` — Stage 1 (`frontend-builder`) trong `docker/Dockerfile` tự chạy `npm ci && npm run build` khi build image `api`, cần ghi rõ bắt buộc cờ `--build` ở `docker compose up --build -d` sau mỗi lần sửa `frontend/`.

#### Questions & Answers

1. **[Architecture]** `[Architecture] Contract Verifier phát hiện Dlp.jsx:34 có thể bỏ sót báo cáo FAIL/INCONCLUSIVE mới hơn nếu verification.exportId khác matchingExport.exportId (fail-open). Bạn chốt quy tắc khớp nào?`
   - Options: `(Recommended) Khớp matchingVerification thuần theo (documentId, revisionNo) không lọc theo exportId; ưu tiên chọn matchingExport theo verification.exportId nếu có, và siết canDownload chỉ mở khi (!matchingVerification?.exportId || matchingVerification.exportId === matchingExport.exportId)` | `Giữ nguyên điều kiện lọc Dlp.jsx:34 hiện tại (chỉ chấp nhận khi verification.exportId null hoặc khớp matchingExport.exportId)`
   - **Answer:** `(Recommended) Khớp matchingVerification thuần theo (documentId, revisionNo) không lọc theo exportId; ưu tiên chọn matchingExport theo verification.exportId nếu có, và siết canDownload chỉ mở khi (!matchingVerification?.exportId || matchingVerification.exportId === matchingExport.exportId)`
   - **Rationale:** Bảo toàn bất biến fail-closed cho mọi báo cáo mới hơn trên cùng `(documentId, revisionNo)` dù `exportId` là `null` hay khác với artifact cũ, và chỉ bật tải xuống khi đúng artifact được kiểm định `PASS`.

2. **[Tradeoffs]** `[Tradeoffs] Hiện PR #63 gửi page-retry dưới job_type 'ANALYZE' (idempotency_key 'retry:...'). Về 409 ANALYSIS_ALREADY_IN_PROGRESS và PAGE_RETRY, bạn chọn phương án nào?`
   - Options: `(Recommended) Tự gọi addPendingRetryPollDocId(docId) khi gặp ConflictError có errorCode === 'ANALYSIS_ALREADY_IN_PROGRESS', đồng thời giữ FE chấp nhận cả jobType 'ANALYZE' lẫn 'PAGE_RETRY' (test cả hai trong Test E4)` | `Chỉ hiển thị banner conflict kèm nút #reloadLatestBtn (không tự kích hoạt polling khi gặp 409) và chỉ test jobType 'ANALYZE'`
   - **Answer:** `(Recommended) Tự gọi addPendingRetryPollDocId(docId) khi gặp ConflictError có errorCode === 'ANALYSIS_ALREADY_IN_PROGRESS', đồng thời giữ FE chấp nhận cả jobType 'ANALYZE' lẫn 'PAGE_RETRY' (test cả hai trong Test E4)`
   - **Rationale:** Đồng bộ Studio tự động ngay khi tác vụ phân tích/retry hoàn tất thay vì bắt người dùng bấm tải lại thủ công, đồng thời sẵn sàng cho cả `ANALYZE` hiện tại và `PAGE_RETRY` tương lai.

3. **[Risks]** `[Risks] Fact Checker & Flow Tracer phát hiện 3 điểm cần chỉnh trong plan: (1) line ranges chính xác (reviewAdapter.js:213-229, Studio.jsx:758-801, App.jsx:473-506/1331-1335/1506-1510/1670-1674); (2) Phase 3 cần duyệt từng trang vì #acceptAllBtn (Studio.jsx:297-308) chỉ duyệt trang hiện tại; (3) Phase 3 ghi rõ bắt buộc --build vì docker/Dockerfile build frontend/dist trong image. Bạn đồng ý áp dụng trọn bộ?`
   - Options: `(Recommended) Đồng ý cập nhật cả 3 điểm vào Phase 1 và Phase 3 (đảm bảo 0 sai lệch line/flow trước khi implement)` | `Chỉ cập nhật exact line ranges ở Phase 1, giữ nguyên mô tả tổng quát ở Phase 3`
   - **Answer:** `(Recommended) Đồng ý cập nhật cả 3 điểm vào Phase 1 và Phase 3 (đảm bảo 0 sai lệch line/flow trước khi implement)`
   - **Rationale:** Loại bỏ sai lệch số dòng và chặn lỗi tiềm ẩn khi chạy thực tế `QA-02` đa trang hoặc dựng Docker Compose.

#### Confirmed Decisions
- **Fail-closed `Dlp.jsx` matching:** Khớp `matchingVerification` thuần theo `(documentId, revisionNo)`, ưu tiên chọn `matchingExport` theo `verification.exportId`, và siết `canDownload` yêu cầu khớp `exportId` khi có.
- **`409 ANALYSIS_ALREADY_IN_PROGRESS` & `PAGE_RETRY`:** Tự gọi `addPendingRetryPollDocId(docId)` khi gặp `409 ANALYSIS_ALREADY_IN_PROGRESS` và hỗ trợ + test cả `ANALYZE` lẫn `PAGE_RETRY`.
- **Plan accuracy & Phase 3 flow:** Đồng bộ exact line ranges, thêm helper `reviewAllPages(page)` duyệt từng trang cho `#acceptAllBtn`, và ghi rõ bắt buộc `--build` cho `docker compose up --build -d`.

#### Action Items
- [x] Cập nhật `plan.md`: sửa line ref `Studio.jsx` (`:758-767`) và bổ sung `## Validation Log`.
- [x] Cập nhật `phase-01`: sửa exact line ranges (`reviewAdapter.js:213-229`, `Studio.jsx:758-801`, `App.jsx:473-506, 1331-1335, 1506-1510, 1670-1674`), bổ sung rule fail-closed cho `Dlp.jsx:23-36` & `canDownload`, và ghi rõ hỗ trợ `ANALYZE` + `PAGE_RETRY`.
- [x] Cập nhật `phase-02`: thêm test mismatched `exportId` fail-closed trong unit test & Test E2, và phủ cả `ANALYZE` + `PAGE_RETRY` trong Test E4.
- [x] Cập nhật `phase-03`: bổ sung helper `reviewAllPages(page)` lặp qua từng trang cho `#acceptAllBtn` và ghi rõ bắt buộc `--build` vì `docker/Dockerfile` build `frontend/dist`.

#### Impact on Phases
- **Phase 1:** Cập nhật exact line ranges, gỡ bộ lọc `:34` `exportId` trên `matchingVerification`, siết `canDownload`, và làm rõ contract `ANALYZE`/`PAGE_RETRY`.
- **Phase 2:** Mở rộng unit test & Test E2 cho ca mismatched `exportId`, và Test E4 cho cả `ANALYZE` lẫn `PAGE_RETRY`.
- **Phase 3:** Bổ sung `reviewAllPages(page)` cho Ca 1–3 và lý do bắt buộc `--build` trên Docker Compose.

## Red Team Review

### Session — 2026-12-22
- Tier: standard (3 parallel reviewers: Security Adversary, Assumption Destroyer, Failure Mode Analyst)
- Findings: 12 (12 accepted, 0 rejected)
- Severities: 6 Critical, 2 High, 4 Medium

| # | Severity | Scope | Finding | Resolution |
|---|----------|-------|---------|------------|
| F1 | Critical | phase-01, phase-02 | `Dlp.jsx` fallback `matchingExport` khi lệch `exportId`, `canDownload` thiếu kiểm `matchingVerification`, `refreshDlpState` không xóa state cũ khi lỗi, `revisionNo` fallback `1` | Cấm fallback `matchingExport` (ép `null` nếu `exportId` rỗng hoặc lệch); siết `canDownload` yêu cầu đủ `matchingVerification` + khớp `exportId`; xóa state khi `refreshDlpState` lỗi; parse `revisionNo` nghiêm ngặt trả `null` |
| F2 | Critical | phase-01, phase-02 | Hàng 1–3 bảng tổng hợp `Dlp.jsx` có thể hiện xanh khi `FAIL`/`INCONCLUSIVE` thiếu `checks`; fallback `details` có thể dump JSON thô | Thống nhất `deriveDlpSummaryRowStatuses`: không hàng nào trả `PASS` khi tổng hợp khác `PASS`; Hàng 3 gom mọi check ngoài `VER-01`/`VER-03` (gồm `VER-07`); fallback chỉ render primitive |
| F3 | Critical | phase-03 | `docker-compose.yml` không map `DEMO_*_PASSWORD` vào `api`, khiến `seed_demo_users.py` sinh mật khẩu ngẫu nhiên và `QA-02` `401`/`429` | Truyền `-e DEMO_REVIEWER_PASSWORD -e DEMO_USER_PASSWORD` vào `docker compose exec` và xác nhận `source: env` trên stdout |
| F4 | Critical | plan, phase-03 | `GOLD-ROTATED-90-VN-01.pdf` là `native` (không phải `scanned`), và `POST /documents` trả `page_type` mặc định `MIXED` trước `ANALYZED` | Đổi Ca 2 sang `GOLD-SCAN-VN-01.pdf` và chờ trạng thái `ANALYZED` (`Chờ duyệt PII`) trước khi assert `pageType` |
| F5 | Critical | plan, phase-03 | `test-results-live/` và `tests-live/` thiếu trong `.gitignore`/`.dockerignore` cùng `trace: 'retain-on-failure'` gây nguy cơ rò rỉ password/JWT/PDF vào git hoặc Docker image | Đổi mặc định `trace: 'off'` (`QA02_TRACE=1` opt-in), `outputDir` ra ngoài repo (`os.tmpdir()`), cập nhật `frontend/.gitignore` và `.dockerignore` |
| F6 | Critical | plan, phase-03 | Live Compose thiếu cổng phụ thuộc `SE4 Redaction Engine` (`app/redaction/engine.py`) và `verify_subprocess.py` chưa truyền tham số chạy `VER-04` | Thêm `SE4 Redaction Engine` vào cổng phụ thuộc live; ghi nhận giới hạn `VER-04` và assert đủ chốt đang phát (`VER-01/02/03/06`) + mọi chốt render đều `PASS` |
| F7 | High | phase-01, phase-02 | `formatPageWarning` thiếu 12+ mã OCR/worker thực tế, lộ `UNMAPPED_ENTITY_SPAN`, trùng dòng `UNTRUSTED_INVISIBLE_OCR_LAYER`, bỏ sót `#pageErrorBanner` và trang `FAILED` | Map đủ 12+ mã thực tế, ẩn `UNMAPPED_ENTITY_SPAN:*`, lọc control chars, áp dụng cho `#pageErrorBanner`, khử trùng `UNTRUSTED_INVISIBLE_OCR_LAYER`, thêm trang `FAILED` vào `#docAttentionPagesSummary` |
| F8 | High | phase-03 | Ca 4 RBAC thiếu kiểm tra `download`/mutating endpoints (`403` bị lỏng `403 hoặc 404`) và thiếu assert response security headers | Giữ doc + export sống khi probe; assert nghiêm ngặt `403` cho đủ GET + PATCH/POST/DELETE kèm CSRF; thêm assert `Cache-Control`, `nosniff`, `CSP` ở Ca 1 |
| F9 | Medium | phase-01, phase-02 | `handleTriggerExport` thiếu phục hồi `409 ANALYSIS_ALREADY_IN_PROGRESS`; job retry `FAILED` bị `fetchAndActivateDoc` xóa mất thông điệp lỗi | Nối `addPendingRetryPollDocId` tại `handleTriggerExport` catch; giữ/hiển thị `errorMessage` đã làm sạch lên `#studioErrorBanner` khi job `FAILED` |
| F10 | Medium | phase-02 | `Test E4` dồn nhiều vòng poll 3.5s có nguy cơ chạm timeout 30s trên viewport `mobile` | Tách thành `Test E4a` (`ANALYZE`) và `Test E4b` (`PAGE_RETRY` + `FAILED` banner), mỗi test ~11–14s |
| F11 | Medium | phase-03 | 40 file Gold Suite đều là 1 trang khiến Lock Gate trang 2 chưa được kiểm chứng; `#reviewedPagesCount` có thể race trong `reviewAllPages` | Tạo PDF 2 trang sạch không PII bằng code trong Ca 4 để test thật trang 2; chờ `#pageViewStatus` trong `reviewAllPages` |
| F12 | Medium | phase-03 | Readiness chỉ kiểm `api /ready` (chỉ kiểm DB), bỏ sót `ml-service` cold-start và `worker` | Bổ sung kiểm `exec ml-service curl .../ready == 200` và `ps worker == Up` trước `test:e2e:live` |

### Peer Review Hardening — 2026-12-22
- Findings: 8 (2 P1, 3 P2, 1 P3, 2 Improvement — 8 accepted, 0 rejected)

| # | Priority | Scope | Finding | Resolution |
|---|----------|-------|---------|------------|
| R1 | P1 | plan, phase-03 | `QA-02` có thể báo PASS giả khi `app/worker/stages/verify_subprocess.py` chưa truyền `expected_page_boxes`/`require_full_suite=True` cho `VER-04`; đồng thời `VER-05` là orchestrator (`runner.py`) | Tách 2 mức: **Compatibility smoke test** (opt-in `QA02_ALLOW_PARTIAL_VERIFICATION=1`, ghi `QA-02 = BLOCKED/PENDING`) và **QA-02 nghiệm thu chính thức** (mặc định đòi đủ `VER-01`, `VER-02`, `VER-03`, `VER-04`, `VER-06` + tổng hợp `VER-05` `PASS`) |
| R2 | P1 | phase-03 | Lệnh `docker compose down -v` mặc định có nguy cơ xóa `postgres_data` local dev và xung đột quy tắc backup | Tiền kiểm stack/volume, cô lập QA `-p pii-qa02` + file override ngoài repo (giữ override `container_name` riêng + `ports` `18000:8000`), kiểm tra `docker compose config`, bắt buộc `pg_dump` trước khi reset nếu tái dùng dev |
| R3 | P2 | phase-01, phase-02 | Sai field `page.status === 'FAILED'` thay vì `page.quality === 'FAILED'` trong `#docAttentionPagesSummary` và `Test E3` | Đồng bộ điều kiện `Studio.jsx` (`page.quality === 'FAILED'`) và fixture `Test E3` (`quality: 'FAILED'`) khớp `reviewAdapter.js:253-263` & `Studio.jsx:445,739` |
| R4 | P2 | plan, phase-01, phase-02 | Chưa bao phủ đầy đủ `OCR-08` trên Queue (`errorPage`, desktop/mobile retry, giới hạn DTO danh sách) | Hiển thị `doc.errorPage` + `formatPageWarning(doc.errorReason / latestJob.errorMessage)` trong `Queue.jsx` cho cả `QueueRow` & `QueueCard`, giữ ranh giới DTO không N+1 `/review`, bổ sung assert Queue (`errorPage` + retry desktop/mobile) ở `Test E3`, `Test E4a`, `Test E4b` |
| R5 | Improvement | phase-03 | Timeout `180_000` (180s) quá sát với ước tính OCR/ML ~2–4 phút | Tăng `timeout` trong `playwright.live.config.js` lên `300_000` (300s) và tách riêng `ANALYZE_POLL_TIMEOUT_MS` (`150_000`) & `EXPORT_POLL_TIMEOUT_MS` (`120_000`) |
| R6 | Improvement | phase-03 | Ca 1 native mới dùng `Accept All` + vùng thủ công, chưa kiểm chứng thao tác `Reject` | Bổ sung thao tác chọn 1 vùng `auto` và bấm `#keepField` (`Reject`) **sau** `reviewAllPages(page)`, verify lưu bền vững qua `GET /review` trước khi bấm `#lockRevisionBtn` |
| R7 | P2 | phase-03 | Sai chữ hoa/thường khi assert raw `GET /review` ở Ca 1 (`rejected`, `accepted`/`manual` thuộc tầng frontend state thay vì Backend API) | Phân biệt 2 tầng: UI `#cntRejected` cho state frontend, và raw JSON `GET /review` assert đúng uppercase `status === 'REJECTED'` cùng `ACCEPTED`/`MANUAL` (`reviewAdapter.js:118-135`) |
| R8 | P3 | phase-03 | Fallback đề xuất `docker compose stop` để nhường `container_name` khi Compose bản cũ không hỗ trợ `!override` (container đã stop vẫn giữ tên) | Loại bỏ đề xuất `stop` nhường `container_name`; luôn giữ override `container_name` riêng cho QA trong file override ngoài repo, chạy `docker compose ... config` kiểm tra không xung đột tên/port trước khi khởi động |

### Whole-Plan Consistency Sweep
- Files reread: `plan.md`, `phase-01-fe-contract-compat-and-dlp-ver01-06.md`, `phase-02-unit-and-api-e2e-regression-suite.md`, `phase-03-qa02-live-e2e-harness-and-compose-run.md`
- Decision deltas checked: 20 (Red Team F1–F12 + Peer Review R1–R8)
- Reconciled stale references: 0
- Unresolved contradictions: 0
