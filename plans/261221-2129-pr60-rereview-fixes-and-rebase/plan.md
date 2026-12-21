---
title: "PR #60 Re-Review Fixes, Rebase & E2E Hardening"
description: "Rebase PR #60 lên origin/main (6ecdd22), xử lý dứt điểm 2 Critical + 3 Important và 2 dọn dẹp nhỏ từ re-review của @arcrek để chốt merge đóng #45 và #49."
status: completed
priority: P1
effort: "3h"
issue: 60
branch: feat/fe-pr38-jobs-exports-delete
tags: [frontend, bugfix, pr-60, fe-04, fe-11, fe-12, testing]
blockedBy: []
blocks: []
created: 2026-12-21
---

# PR #60 Re-Review Fixes, Rebase & E2E Hardening

## Overview & Scope Challenge

Kế hoạch này thực thi đúng phạm vi đã chốt sau `/akk-advise` cho **PR #60 (`feat/fe-pr38-jobs-exports-delete`)**: rebase lên `origin/main` (`6ecdd22`), xử lý triệt để **2 lỗi Critical + 3 lỗi Important** từ vòng re-review của `@arcrek` (tại `fdfc0b9`) cùng **2 dọn dẹp nhỏ** (`updateJobsByDoc` thuần khiết và xóa dead export `getDocumentJob`), chạy đủ 5 cổng kiểm chứng CI local và chuẩn hóa metadata PR #60 để merge `--merge` đóng `#45`, `#49`.

- **Existing code:** `frontend/App.jsx` đã có sẵn `sessionEpochRef`, `authExpiredRef`, `loggingOutRef`, `dlpSeqRef`, `loadSeqRef`, `revokeDeletedDocState`, và `trackedPollKey`; chỉ cần bổ sung helper thuần khiết và các ref/state điều phối hẹp thay vì viết lại hoặc tách hook lớn.
- **Requested scope:** Rebase nhánh lên `origin/main` (đã kiểm chứng **0 file trùng nhau** giữa `fb88166..origin/main` và `fb88166..HEAD`), vá 2 Critical + 3 Important + 2 dọn dẹp nhỏ, bổ sung E2E hồi quy, đẩy lên PR #60 bằng `--force-with-lease`.
- **Non-goals:** Không sửa badge xanh `"Đã xuất"` trên `FAIL`/`INCONCLUSIVE` ở `frontend/Dlp.jsx:293-334` (để sang `#52` Phase 2); không làm `#52` Phase 2 (`entity_id`, `OCR-08`, `VER-01..06`) hay Phase 3 (`QA-02`); không đụng Issue `#59`; không tách hook `useDocumentJobPolling`/`useDlpExports`; không sửa backend/Docker.
- **Complexity & Mode:** 4 file code/test (`frontend/App.jsx`, `frontend/Studio.jsx`, `frontend/reviewAdapter.js`, `frontend/tests/api-errors.spec.js`), 0 service/class mới, 3 phase tuần tự — tự động chọn **`HOLD SCOPE`** / **`--fast`**. <!-- Red Team 2026-12-21: F1 -->

## Cross-Plan Dependencies

| Relationship | Plan | Status |
| :--- | :--- | :---: |
| Builds on | `261217-1907-pr60-review-fixes` | completed |
| Advances | `261216-1406-sprint-w07-member-execution-core-mvp` | pending |

## Extension Trace (Polling Boundary in `frontend/App.jsx`)

- **Biến thể kế tiếp có cơ sở (`PAGE_RETRY` từ PR `#63` & `INCONCLUSIVE`/`VER-01..06` từ PR `#61`/`#64`):**
  - **Hợp đồng giữ ổn định:** `trackedPollKey`, `detectFinishedJobTypes`, `pollInFlightRef` (`{ token, controller }`), `deletedDocIdsRef`, `pendingAnalyzeRefreshDocIdsRef`, `pendingExportRefreshDocIdsRef`, `updateJobsByDoc`, `pendingRetryPollDocIds`, và bộ đếm `docListMutationSeqRef`. <!-- Red Team 2026-12-21: F3, F5, F6 -->
  - **Phần cần mở rộng khi `#61`/`#63` merge:** Khi chuyển sang `#52` Phase 2, chỉ cần nhận thêm loại job `PAGE_RETRY` trong nhánh điều phối sau khi hoàn tất và bổ sung chi tiết `VER-01..06` ở `Dlp.jsx` mà không đổi cơ chế chống race/reconciliation vừa vá.
  - **Quyết định chi phí:** Giữ trạng thái polling cụ thể trong `frontend/App.jsx` cho PR #60 để diff nhỏ, dễ review lại trên PR đã +1,500 LOC; việc bóc thành `useDocumentJobPolling` thực hiện ở PR refactor riêng sau khi PR #60, `#61`, `#63` đã lên `main`.

## Phases

| Phase | Name | Status |
| :---: | :--- | :---: |
| 1 | [Rebase lên origin/main & Vá Core State (App.jsx, Studio.jsx, reviewAdapter.js)](./phase-01-rebase-and-core-state-fixes.md) | Completed |
| 2 | [Bổ sung Playwright E2E & Chạy 5 Cổng Kiểm Chứng](./phase-02-e2e-coverage-and-verification.md) | Completed |
| 3 | [Commit, Đồng bộ Tài liệu, Push --force-with-lease & Chuẩn hóa PR #60](./phase-03-push-and-pr60-hygiene.md) | Completed |

## Dependencies & Operational Notes

- **Zero code blockers:** Nhánh PR #60 chỉ chạm `frontend/` và `plans/`, hoàn toàn tách biệt với 12 commit mới trên `origin/main`.
- **GitHub Web UI handoff:** Máy hiện không cài `gh` CLI nên Phase 3 xuất sẵn Title, Body và comment phản hồi `@arcrek` để bạn dán trực tiếp lên GitHub Web UI; mọi bước merge PR bắt buộc dùng **`Create a merge commit` (`--merge`)**, tuyệt đối không `--squash`.

## Validation Log

### Session 1 — 2026-12-21
**Trigger:** Manual `/akk-plan validate` on PR #60 re-review plan
**Questions asked:** 3

### Verification Results
- **Tier:** Standard (3 phases; Fact Checker + Contract Verifier + Flow Tracer)
- **Claims checked:** 25
- **Verified:** 22 | **Failed:** 3 (resolved via Q1–Q3; 0 remaining) | **Unverified:** 0

#### Failures
1. `[Contract Verifier]` `frontend/App.jsx:1422-1433` — Đặt `setDocsLoaded(true)` ngay trước `await loadReviewDocument(initialId)` trong `init()` khiến `#view-studio` bật `aria-busy="false"` và nháy chữ `"Chưa có hồ sơ nào cần kiểm duyệt."` khi `activeDoc === null` đang tải.
2. `[Flow Tracer]` `frontend/App.jsx:827-931` — Khi `pollOnce()` cập nhật `trackedPollKey` / `pendingListRefresh` trước `await listReviewDocuments()`, React re-run `useEffect` polling; `setTimeout` cục bộ trong effect không chặn được effect mới gọi chồng `pollOnce()` nếu request `/documents` cũ chậm hơn 3.5 giây.
3. `[Fact Checker]` `plans/261221-2129-pr60-rereview-fixes-and-rebase/phase-01-rebase-and-core-state-fixes.md` — `git status -sb` hiện có 2 đường dẫn untracked của chính kế hoạch này (`plans/261221-2129-pr60-rereview-fixes-and-rebase/` và `plans/journals/2026-12-21-pr60-rereview-fixes-plan.md`), nên điều kiện "working tree sạch" ở Phase 1 Step 1 cần nới thành "0 file tracked bị sửa"; đồng thời bổ sung tên wrapper `retryPage` (`frontend/App.jsx:1223-1281`) cho `retryFailedPage`.

#### Questions & Answers

1. **[Architecture]** `[Architecture] Xử lý Important #4 (docsLoaded) theo phương án nào để vừa không khóa DLP khi đổi doc sớm, vừa không nháy thông báo rỗng trên #studio?`
   - Options: `(Recommended) Giữ setDocsLoaded(true) sau loadReviewDocument() ở init() VÀ bổ sung setDocsLoaded(true) trong fetchAndActivateDoc() (nhánh success/error) để không nháy thông báo rỗng trên #studio` | `Vẫn gọi setDocsLoaded(true) ngay sau listReviewDocuments() ở init(), đồng thời sửa điều kiện hiển thị ở App.jsx:1422-1433 thành (docsLoaded && docList.length === 0)`
   - **Answer:** `(Recommended) Giữ setDocsLoaded(true) sau loadReviewDocument() ở init() VÀ bổ sung setDocsLoaded(true) trong fetchAndActivateDoc() (nhánh success/error) để không nháy thông báo rỗng trên #studio`
   - **Rationale:** Tránh lỗi nháy chữ `"Chưa có hồ sơ nào cần kiểm duyệt."` và `aria-busy="false"` tại `App.jsx:1422-1433` khi `activeDoc` chưa tải xong, đồng thời vẫn mở khóa auto-refresh DLP khi người dùng chuyển doc sớm giữa lúc `init()`.

2. **[Risks]** `[Risks] Chặn pollOnce() chạy chồng khi useEffect re-run trong lúc await listReviewDocuments() đang in-flight bằng cách nào?`
   - Options: `(Recommended) Kết hợp chuỗi setTimeout nối tiếp VỚI pollInFlightRef ở cấp component App để chặn chồng poll xuyên qua cả lần effect re-run` | `Giữ 1 polling effect bền vững đọc trackedPollKey qua ref (không re-run effect khi danh sách doc đổi) kết hợp chuỗi setTimeout`
   - **Answer:** `(Recommended) Kết hợp chuỗi setTimeout nối tiếp VỚI pollInFlightRef ở cấp component App để chặn chồng poll xuyên qua cả lần effect re-run`
   - **Rationale:** Giữ kiến trúc `trackedPollKey` hiện có ít xáo trộn nhưng bảo đảm triệt để không bao giờ có 2 lời gọi `pollOnce()` chạy song song kể cả khi `useEffect` khởi động lại giữa lúc request `/documents` chậm >3.5s.

3. **[Scope]** `[Scope] Xử lý 2 đường dẫn plan/journal mới đang untracked thế nào khi bước vào git rebase origin/main ở Phase 1?`
   - Options: `(Recommended) Sửa Phase 1 Step 1 thành kiểm tra 0 file tracked bị sửa (cho phép 2 đường dẫn untracked plans/261221-* đi qua git rebase origin/main) rồi commit ở Commit 2 của Phase 3` | `Git stash --include-untracked tạm trước rebase hoặc commit riêng 2 file kế hoạch này trước khi sửa code`
   - **Answer:** `(Recommended) Sửa Phase 1 Step 1 thành kiểm tra 0 file tracked bị sửa (cho phép 2 đường dẫn untracked plans/261221-* đi qua git rebase origin/main) rồi commit ở Commit 2 của Phase 3`
   - **Rationale:** Giữ quy trình rebase đơn giản không cần stash/extra commit, khớp đúng cấu trúc 1 commit code+test và 1 commit docs ở Phase 3.

#### Confirmed Decisions
- **Important #4 (`docsLoaded`):** Giữ `setDocsLoaded(true)` sau `loadReviewDocument()` trong `init()` và bổ sung `setDocsLoaded(true)` trong `fetchAndActivateDoc()` (`App.jsx:373-406`, nhánh success/error).
- **Chống poll chồng:** Kết hợp chuỗi `setTimeout` nối tiếp với `pollInFlightRef` ở cấp component `App`.
- **Rebase & untracked files:** Phase 1 Step 1 kiểm tra 0 file tracked bị sửa (cho phép 2 đường dẫn `plans/261221-*` đi qua `git rebase origin/main`), rồi commit ở Commit 2 của Phase 3.

#### Action Items
- [x] Cập nhật Phase 1: thêm `fetchAndActivateDoc` & `retryPage` vào danh sách sửa, thêm `pollInFlightRef`, giữ `init()` sau `loadReviewDocument` + đặt `setDocsLoaded(true)` trong `fetchAndActivateDoc`, và đổi điều kiện rebase sang 0 file tracked bị sửa.
- [x] Cập nhật Phase 2: chỉ rõ selector `#retryFailedPageBtn` (`Studio.jsx:746`), `#view-queue a[data-open="studio"]` (`Queue.jsx:34-41`), và assert không nháy empty-state trên `#view-studio`.
- [x] Cập nhật Phase 3: liệt kê đầy đủ các file `261221` trong Commit 2 và cập nhật `rev-list` mong đợi thành `0 10`.
- [x] Cập nhật `Extension Trace` trong `plan.md` để bổ sung `pollInFlightRef`.

#### Impact on Phases
- **Phase 1:** Bổ sung `:373-406` (`fetchAndActivateDoc`) và `:1223-1281` (`retryPage`), thêm `pollInFlightRef`, điều chỉnh Step 1/3/5/6/7 và Todo checklist.
- **Phase 2:** Cụ thể hóa Test C (`#retryFailedPageBtn`) và Test D (`#view-queue a[data-open="studio"]` + assert không nháy empty-state).
- **Phase 3:** Cụ thể hóa danh sách file ở Commit 2 và số lượng commit sau rebase (`0 10`).

### Whole-Plan Consistency Sweep
- Files reread: `plan.md`, `phase-01-rebase-and-core-state-fixes.md`, `phase-02-e2e-coverage-and-verification.md`, `phase-03-push-and-pr60-hygiene.md`
- Decision deltas checked: 3
- Reconciled stale references: 7
- Unresolved contradictions: 0

### Session 2 — 2026-12-21
**Trigger:** Post-Red-Team `/akk-plan validate` on PR #60 re-review plan
**Questions asked:** 2

### Verification Results
- **Tier:** Standard (post-Red-Team delta; Fact Checker + Contract Verifier)
- **Claims checked:** 12
- **Verified:** 10 | **Failed:** 2 (metadata sync resolved; 0 remaining) | **Unverified:** 0

#### Failures
1. `[Fact Checker]` `plans/261221-2129-pr60-rereview-fixes-and-rebase/plan.md:6, 46` — `effort: "2.5h"` chưa cộng dồn đúng tổng 3 phase (`1.5h + 1h + 0.25h = 2.75h`), và tên Phase 3 trong bảng Phases thiếu tiền tố `"Commit,"` so với `phase-03-push-and-pr60-hygiene.md:3`.
2. `[Fact Checker]` `plans/261221-2129-pr60-rereview-fixes-and-rebase/phase-01-rebase-and-core-state-fixes.md:19` — Ghi phạm vi dòng props của `frontend/Studio.jsx` là `:20-35`, trong khi thực tế khai báo `export default function Studio({ ... })` nằm ở `frontend/Studio.jsx:17-41` (với `isSwitchingDoc = false` tại `:38`).

#### Questions & Answers

1. **[Architecture]** `[Architecture] Khi handleTriggerExport() gọi refreshDlpState(docId) gặp lỗi tạm (503) hoặc bị ngắt do người dùng đổi sang doc khác giữa chừng, bạn chốt hành vi nào?`
   - Options: `(Recommended) Cho refreshDlpState trả về kết quả phân loại ('ok' | 'transient' | 'stale' | 'fatal'); thêm docId vào pendingRetryPollDocIds khi 'transient' hoặc 'stale' (tuyệt đối không thêm khi 'fatal' 401/404/deleted)` | `Đơn giản hơn: trả true/false, chỉ thêm vào pendingRetryPollDocIds khi gặp lỗi 5xx/mạng tạm (bỏ qua ca đổi doc giữa chừng)`
   - **Answer:** `(Recommended) Cho refreshDlpState trả về kết quả phân loại ('ok' | 'transient' | 'stale' | 'fatal'); thêm docId vào pendingRetryPollDocIds khi 'transient' hoặc 'stale' (tuyệt đối không thêm khi 'fatal' 401/404/deleted)`
   - **Rationale:** Bảo đảm tác vụ `EXPORT` mới xếp hàng vẫn được poll ngay cả khi gặp `503` hoặc người dùng chuyển sang doc khác giữa lúc `refreshDlpState` đang tải, đồng thời chặn tuyệt đối việc poll lại trên `401`/`404`/doc đã xóa.

2. **[Scope]** `[Scope] Về trạng thái nút #retryFailedPageBtn ở Studio.jsx (API mode) và vòng đời nhánh backup/pr60-pre-rebase-fdfc0b9, bạn chọn phương án nào?`
   - Options: `(Recommended) Giữ nguyên nhãn 'Thử lại phân tích trang' với disabled={isSwitchingDoc || retryingPage || doc.revisionStatus === 'LOCKED'}; giữ nhánh backup local tới khi PR #60 merge xong mới xóa tay` | `Đổi nhãn nút sang 'Đang xếp hàng thử lại...' khi retryingPage=true, và tự động xóa nhánh backup ngay sau khi push --force-with-lease thành công`
   - **Answer:** `(Recommended) Giữ nguyên nhãn 'Thử lại phân tích trang' với disabled={isSwitchingDoc || retryingPage || doc.revisionStatus === 'LOCKED'}; giữ nhánh backup local tới khi PR #60 merge xong mới xóa tay`
   - **Rationale:** Không làm vỡ test hay text UI hiện có trên `Studio.jsx`, thêm lớp khóa `LOCKED` an toàn và giữ sẵn nhánh rollback local cho đến khi PR #60 merge hoàn tất.

#### Confirmed Decisions
- **`refreshDlpState` return contract:** Trả `'ok' | 'transient' | 'stale' | 'fatal'`; `handleTriggerExport` thêm `docId` vào `pendingRetryPollDocIds` khi `'transient'` hoặc `'stale'` (không thêm khi `'fatal'`).
- **`#retryFailedPageBtn` & backup branch:** Giữ nguyên nhãn `'Thử lại phân tích trang'`, đặt `disabled={isSwitchingDoc || retryingPage || doc.revisionStatus === 'LOCKED'}`, và giữ nhánh `backup/pr60-pre-rebase-fdfc0b9` tới khi PR #60 merge xong.

#### Action Items
- [x] Cập nhật `plan.md`: `effort: "3h"` và đồng bộ tên Phase 3 trong bảng Phases.
- [x] Cập nhật `phase-01`: sửa `Studio.jsx` props range `:17-41`, bổ sung `doc.revisionStatus === 'LOCKED'` vào điều kiện disable nút retry, và cụ thể hóa trạng thái `'ok' | 'transient' | 'stale' | 'fatal'` của `refreshDlpState`.
- [x] Cập nhật `phase-03`: ghi rõ giữ `backup/pr60-pre-rebase-fdfc0b9` tới khi PR #60 merge xong mới xóa tay.

#### Impact on Phases
- **Phase 1:** Cập nhật dòng `:19`, Step 4 (`refreshDlpState`), Step 5 (`#retryFailedPageBtn` label + `LOCKED`), và Risks.
- **Phase 3:** Bổ sung hướng dẫn giữ và dọn nhánh `backup/pr60-pre-rebase-fdfc0b9` ở Step 5.

### Whole-Plan Consistency Sweep
- Files reread: `plan.md`, `phase-01-rebase-and-core-state-fixes.md`, `phase-02-e2e-coverage-and-verification.md`, `phase-03-push-and-pr60-hygiene.md`
- Decision deltas checked: 4
- Reconciled stale references: 5
- Unresolved contradictions: 0

### Session 3 — 2026-12-21 (Pre-Implementation Review Fixes)
**Trigger:** Pre-implementation review (2 P1 + 1 P2 gaps verified against `app/services/review_service.py:678-711`)

#### Review Items Accepted & Applied
1. **[P1 — `pendingRetryPollDocIds` termination rules (`Phase 1 Step 4`, `Phase 2 Test C2`):** Bổ sung bảng quy tắc rõ ràng trong `pollOnce()` (`503`/mạng giữ pending; `200` còn `QUEUED`/`RUNNING` xóa pending để polling thường tiếp quản; `200` toàn terminal chạy `detectFinishedJobTypes` + xóa pending để dừng hẳn; `401`/`404` qua `handleAdapterError`; `4xx` không tạm xóa pending), và thêm assert đợi `4200ms` xác nhận polling dừng hẳn sau phục hồi trong Test C2.
2. **[P1 — Fast-finishing retry job (`Phase 1 Step 4–5`, `Phase 2 Test C3`):** Đã kiểm chứng `app/services/review_service.py:678-711` tạo `JobORM(QUEUED)` mà không đưa `doc.status` về `PENDING_INTAKE`; tách helper dùng chung `detectFinishedJobTypes(oldJobs, nextJobs)` chạy ở cả `pollOnce()` lẫn `retryPage()` (`App.jsx:1258-1266`) để đồng bộ `/documents` + `/review` ngay nếu retry hoàn thành trước lần `GET /jobs` đầu tiên, và thêm Test C3.
3. **[P2 — Overlapping poll & non-deadlock E2E (`Phase 2 Test B3`):** Thêm Test B3 độc lập giữ request `/jobs` lâu hơn `3.5s` (`~4200ms`), thay đổi `trackedPollKey` giữa lúc request đang in-flight để kích hoạt Effect #2, assert `maxConcurrentPolls === 1`, rồi giải phóng Poll #1 và xác nhận Poll #2 vẫn tiếp tục chạy không bị deadlock.

### Whole-Plan Consistency Sweep
- Files reread: `plan.md`, `phase-01-rebase-and-core-state-fixes.md`, `phase-02-e2e-coverage-and-verification.md`, `phase-03-push-and-pr60-hygiene.md`
- Decision deltas checked: 3
- Reconciled stale references: 4
- Unresolved contradictions: 0

## Red Team Review

### Session — 2026-12-21
**Findings:** 13 (13 accepted, 0 rejected; 3 parallel reviewers: Security Adversary, Failure Mode Analyst, Assumption Destroyer; Standard Tier)
**Severity breakdown:** 3 Critical, 6 High, 4 Medium

| # | Finding | Severity | Disposition | Applied To |
| :-: | :--- | :---: | :---: | :--- |
| 1 | `#retryFailedPageBtn` bị khóa sau `isMockMode` (`Studio.jsx:743`) khiến Critical #2 thành dead code & Test C timeout | Critical | Accept | `plan.md`, Phase 1, Phase 2, Phase 3 |
| 2 | Phase 2 Step 1 assert `'Transient error'` trong `#dlpErrorBanner`, trái bất biến ẩn 5xx của `apiClient.js:248, 295` | Critical | Accept | Phase 2 |
| 3 | Deadlock polling `pollInFlightRef` + `setTimeout` + bật `pendingListRefresh` trước `await`, và thiếu `AbortController` (`{ signal }`) | Critical | Accept | `plan.md`, Phase 1 |
| 4 | `init()` thiếu guard `initEpoch` (`:587, :602, :613`) gây hồi sinh PII sau logout lỗi & 3 lỗ hổng `docsLoaded` | High | Accept | Phase 1 |
| 5 | `/jobs` đến muộn làm hồi sinh doc đã xóa (`deletedDocIdsRef`); `retryPage` thiếu `{ docId }` outer catch, `loggingOutRef` & lọc 4xx | High | Accept | `plan.md`, Phase 1 |
| 6 | Set refresh cục bộ rơi mất reload Studio/DLP khi `/documents` 503; thiếu epoch guard `:917-923` & `handleTriggerExport` recovery | High | Accept | `plan.md`, Phase 1 |
| 7 | Backend `GET /jobs` trả toàn bộ lịch sử khiến `wasActive` fallback reload sớm Studio khi retry job đang `RUNNING` | High | Accept | Phase 1, Phase 2 |
| 8 | Selector Test D `#view-queue a[data-open="studio"]` vi phạm strict mode (4 phần tử) và chưa giữ `doc-init-b/review` | High | Accept | Phase 2 |
| 9 | Lệnh PowerShell `Select-String -Path "$pm\frontend\**\*.js"` bỏ sót file cấp 1 (`reviewAdapter.js`, `App.jsx`) | High | Accept | Phase 1 |
| 10 | Thiếu `git fetch` + backup branch trước rebase (Phase 1); `git fetch` trước `--force-with-lease` trần làm mất bảo vệ lease (Phase 3) | Medium | Accept | Phase 1, Phase 3 |
| 11 | Thứ tự ngược Phase 3: ghi Commit 1 SHA trước khi tạo Commit 1 và cập nhật `status: completed` sau push làm bẩn `git status` | Medium | Accept | Phase 3 |
| 12 | Gộp nhiều chu kỳ poll 3.5s vào chung 1 block Test B/C dễ chạm timeout mặc định 30s của Playwright | Medium | Accept | Phase 2 |
| 13 | `handleDocumentUploaded` (`App.jsx:658`) thiếu khử trùng lặp trên `documents` | Medium | Accept | Phase 1 |

### Whole-Plan Consistency Sweep
- Files reread: `plan.md`, `phase-01-rebase-and-core-state-fixes.md`, `phase-02-e2e-coverage-and-verification.md`, `phase-03-push-and-pr60-hygiene.md`
- Decision deltas checked: 13
- Reconciled stale references: 9
- Unresolved contradictions: 0
