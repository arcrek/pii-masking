---
title: "Sprint W07 (17/12-23/12): Kế hoạch chi tiết từng thành viên chốt 100% Phase 2 Core MVP (Local Compose)"
description: "Kế hoạch hành động 7 ngày theo từng thành viên để mở khóa 4 nhánh pending, đóng 4 open issues (#40/#41/#45/#49), hoàn thiện BE-06, OCR-06/08/09, VER-01..06, docs/security và QA-02 E2E trên Docker Compose local (giữ OPS-02 HTTPS live ở trạng thái pending)."
status: pending
priority: P1
effort: "7d"
branch: main
tags: [sprint-w07, core-mvp, backend, frontend, ocr, ml, redaction, verification, security, qa]
blockedBy: []
blocks: []
created: 2026-12-16
---

# Sprint W07 (17/12 → 23/12/2026): Kế hoạch chi tiết từng thành viên chốt 100% Phase 2 Core MVP

## Overview

Tính đến `main` @ `cc52744` (`2026-12-16`), dự án đã đạt **~48–52%** tiến độ trên `main` (~62–65% nếu tính cả 4 nhánh đã code xong nhưng chưa merge với >14.600 LOC). Kế hoạch này phân rã công việc cụ thể cho **từng thành viên trong 7 ngày liên tiếp (`17/12 → 23/12/2026`)** theo 3 phase phụ thuộc nhằm chốt trọn **100% Phase 2 Core MVP chạy thật trên Docker Compose local (PostgreSQL 16)**, đóng sạch toàn bộ 4 open issues (`#40`, `#41`, `#45`, `#49`), pass **13/13 fixture đối kháng `DATA-05`**, và chốt `docs/security/`. Triển khai **Demo Server HTTPS live (`OPS-02`)** được đặt ở trạng thái **PENDING** cho đến khi hoàn tất toàn bộ task dự án.

## Cross-Plan Dependencies

| Relationship | Plan | Status |
| :--- | :--- | :---: |
| Advances | `project:261101-1815-mvp-function-breakdown` | in-progress |
| Advances | `project:261126-0104-bilingual-pdf-pii-system-design` | in-progress |
| Builds on | `project:261209-0312-fe01-auth-and-pr37-integration` | completed |

## Goals

| # | Goal | Priority |
| :-: | :--- | :---: |
| 1 | Mở khóa và merge sạch cả 4 nhánh pending (`CS2`, `SE1`, `SE3`, `SE4` PR #48) bằng `--merge` trước `22:00 18/12` | P0 |
| 2 | Đóng toàn bộ 4 open issues (`#40`, `#41`, `#45`, `#49`) kèm kiểm thử hồi quy trên PostgreSQL 16 thật | P0 |
| 3 | Hoàn thiện 100% luồng Core MVP (`BE-06/07`, `OCR-06/08/09`, `RED-01..07`, `VER-01..06`, `docs/security/`) | P0 |
| 4 | Vượt cổng bảo mật **13/13 `DATA-05`** (CI + audit CLI độc lập `CS2`) và chạy thông **`QA-02` full E2E** trên Docker Compose local | P0 |

## Phases (Phân rã theo từng thành viên & Cổng đóng Phase 2)

| # | Phase | Owner | Status |
| :-: | :--- | :---: | :---: |
| 1 | [Phase 1: CS2 (Hoàng Thị Kiều Ly) — DATA-05 PR & Audit CLI độc lập](./phase-01-start.md) | `CS2` | Pending |
| 2 | [Phase 2: SE1 (Đỗ Minh Tấn) — FE PR #38 Follow-up, Issues #45/#49 & QA-02 E2E](./phase-02-se1-frontend-pr38-issues-and-e2e.md) | `SE1` | Pending |
| 3 | [Phase 3: SE4 (Dương Minh Đức) — Vá Critical PR #48 (RED-01..07) & Tích hợp Sandbox](./phase-03-se4-redaction-pr48-fixes-and-integration.md) | `SE4` | Pending |
| 4 | [Phase 4: SE3 (Nguyễn Tuấn Vinh) — OCR PR 1 (02..07/ML-08) & PR 2 (OCR-06/08/09)](./phase-04-se3-ocr-pr1-and-ocr06-08-09.md) | `SE3` | Pending |
| 5 | [Phase 5: SE2 (Nguyễn Đinh Phú Vinh) — Đóng #40/#41, BE-06 Worker (PG16) & BE-12 Spec](./phase-05-se2-backend-issues-40-41-and-be06-worker.md) | `SE2` | Pending |
| 6 | [Phase 6: ML1 (Nguyễn Đăng Đạt) — VER-02..06 (Zero-PyMuPDF), CI DATA-05 & CORE-01/QA-01](./phase-06-ml1-verification-ver02-06-and-security-docs.md) | `ML1` | Pending |
| 7 | [Phase 7: CS1 (Nguyễn Quang Anh) — Security Review PR #40/#48 & Sign-off docs/security/](./phase-07-cs1-security-review-and-docs-signoff.md) | `CS1` | Pending |
| 8 | [Phase 8: Toàn đội — QA-02 Local Compose E2E, Đo RAM & Đồng bộ Đóng cổng Phase 2](./phase-08-qa02-local-compose-e2e-and-phase2-closure.md) | `ALL` | Pending |

## Lịch 3 Phase & Đồ thị Phụ thuộc (`17/12 → 23/12/2026`)

```mermaid
flowchart LR
    subgraph W1["Phase 1: Mở khóa & Merge (T5-T6: 17-18/12 — Hard Gate 1: 22:00 18/12)"]
        P1["P1 CS2: Merge DATA-05<br/>(13/13 PDFs)"]
        P2["P2 SE1: Merge FE-04/11/12<br/>+ đóng #45 & #49"]
        P3["P3 SE4: Vá Critical PR #48<br/>(RED-01..07) & merge"]
        P4A["P4a SE3: PR 1 OCR-02..07<br/>+ ML-08 & merge"]
        P5A["P5a SE2: Đóng #40 & #41<br/>(PG16 + Alembic)"]
    end

    subgraph W2["Phase 2: Đóng 100% Core MVP (T7-T2: 19-21/12 — Hard Gate 2: 22:00 21/12)"]
        P5B["P5b SE2: BE-06/07 worker<br/>(ANALYZE + EXPORT trên PG16)"]
        P4B["P4b SE3: PR 2 OCR-06/08/09<br/>(40/40 DATA-04)"]
        P6["P6 ML1: VER-02/04/05/06<br/>(0 fitz) + CI 13/13 DATA-05"]
        P7["P7 CS1: Review & sign-off<br/>CORE-01, QA-01, BE-12"]
    end

    subgraph W3["Phase 3: Kiểm định & Đóng cổng (T3-T4: 22-23/12)"]
        P1B["P1b CS2 + SE4: Audit CLI<br/>13/13 DATA-05 + 5 DATA-04"]
        P8["P8 Toàn đội: QA-02 E2E Local Compose<br/>+ docker stats + Sync backlog CSV"]
    end

    P1 --> P3 & P6
    P3 & P4A & P5A --> P5B
    P4A --> P4B --> P5B
    P3 & P6 --> P1B
    P2 & P5B & P6 & P7 & P1B --> P8
```

## Scope, Non-Goals & Constraints

- **Trong phạm vi (`17/12 → 23/12`):** Toàn bộ Phase 1–8 ở trên nhằm hoàn tất 100% Phase 2 Core MVP trên Docker Compose local (PostgreSQL 16 thật), đóng 4 open issues (`#40`, `#41`, `#45`, `#49`), merge 4 nhánh pending, pass 13/13 `DATA-05` & 40/40 `DATA-04`, hoàn tất `docs/security/` và đồng bộ backlog.
- **Ngoài phạm vi (Explicit Non-Goals):**
  - **`OPS-02` triển khai Demo Server HTTPS live trên VPS/domain** — giữ trạng thái **`PENDING`** cho đến khi toàn bộ task dự án hoàn tất.
  - Phase 3 Hardening & Evaluation (`DATA-06`, báo cáo đánh giá đầy đủ `ML-07`, `QA-03..06`).
  - Phase 4 Release Acceptance (`QA-07`, đóng gói bàn giao cuối kỳ).
  - Cross-origin CORS (`CORSMiddleware`) — giữ kiến trúc thuần same-origin sau Caddy reverse proxy.
- **Ràng buộc kỹ thuật & quy trình:**
  - `0` import `fitz`/`pymupdf` trong `app/api/` và `app/verification/` (kiểm bằng AST guard tại `tests/test_verification_ver01_ver03.py:175`).
  - Giữ `requirements-ml.txt` cô lập trong Docker target `ml-service` (chuyển `spacy`, `pyvi`, `huggingface-hub` ra khỏi `requirements.txt` sang `requirements-ml.txt` trong Phase 6, giữ `api`/`worker` không chứa `presidio`/`spacy`/`transformers`; khai báo tường minh `Pillow`, `numpy`, `opencv-python-headless` cho `worker`/OCR; `VER-06` gọi `MlServiceClient.detect_blocks()` từ parent worker qua `backend_internal`). <!-- Red Team 2026-12-16: F3, F9 -->
  - Phân tách ranh giới tin cậy `OPS-03`: mọi bước parse PDF/Poppler/Tesseract (`OCR`, `RED`, `VER-01..04` + trích text `VER-06`) chạy trong `run_isolated_subprocess` (0 secret, giới hạn RSS, `os.killpg`), còn bước gọi `MlServiceClient` có `ML_SERVICE_TOKEN` chạy ở parent worker kèm heartbeat. <!-- Red Team 2026-12-16: F3 -->
  - Chỉ merge bằng standard merge commit (`gh pr merge --merge`), tuyệt đối không `--squash`; không merge khi còn `CHANGES_REQUESTED` hoặc `python3 scripts/check_secrets.py --path .` trả mã khác `0`; không ghi raw PII/token vào log hay audit.
- **Cổng leo thang & Ngưỡng cắt dự phòng:**
  - **Hard Gate 1 (`22:00 T6 18/12`):** Nếu `SE3` chưa mở/sẵn sàng PR 1 hoặc `SE4` chưa đẩy xong bản vá PR #48, sáng `19/12` kích hoạt dự phòng (`SE2` hỗ trợ nhánh `SE3`, `ML1` hỗ trợ vá `sanitizer.py` PR #48).
  - **Hard Gate 2 (`22:00 T2 21/12`):** Nếu `OCR-06` (đa cột phức tạp) hoặc `VER-06` bị vướng, tách giữ nguyên `BE-06` + `VER-01..05` + `13/13 DATA-05` + `QA-02` làm cổng bắt buộc ngày `23/12`, lùi phần còn lại của `OCR-06`/`VER-06` sang đầu tuần sau.

## Extension Trace (Ranh giới Worker & Verification)

- **Biến thể kế tiếp có cơ sở (`JobHandler` & `CheckResult`):**
  1. **Ranh giới `WorkerRunner.handlers` (`app/worker/runner.py:260, 493-539`):** Hợp đồng ổn định là `JobHandler = Callable[[StageContext], Any]` với `StageContext` truyền sẵn `pdf_path`, `staging_dir`, `session_factory`, `on_heartbeat`, `is_cancelled`. Hiện có đúng 2 job type thật (`ANALYZE` và `EXPORT`); nếu sau này phát sinh biến thể thứ 3 (ví dụ `REVERIFY` định kỳ hoặc `PAGE_RETRY` chuyên biệt), chỉ cần đăng ký 1 hàm mới qua `register_handler(...)` và mở nhánh dispatch ở `process_job()` (`runner.py:1810-1887`) mà không đổi cơ chế `SKIP LOCKED`, CAS lease hay tombstone. **Giữ cụ thể — không dựng broker Celery/Redis hay DAG engine.**
  2. **Ranh giới `app/verification/runner.py` (`run_verification`, `:18-50`):** Hợp đồng ổn định là `CheckResult` + `combine_statuses()` (fail-closed `FAIL > INCONCLUSIVE > PASS`). Mở rộng từ `{VER-01, VER-03}` lên `{VER-01..06}` chỉ thêm các module kiểm định độc lập (`image_check.py`, `integrity_check.py`, `pii_rescan.py`) trả về `CheckResult` và gom vào `VerificationSummary.checks`, đảm bảo AST guard (`test_verification_ver01_ver03.py:175`) tiếp tục quét tự động toàn bộ `app/verification/**/*.py`.

## Success Criteria

- [ ] `git branch -r --no-merged origin/main` không còn 4 nhánh `feat/cs2-data05-adversarial-suite`, `feat/fe-pr38-jobs-exports-delete`, `feat/se3-ocr-core-pipeline`, `feat/red-01-07-redaction-engine`.
- [ ] Cả 4 GitHub issues `#40`, `#41`, `#45`, `#49` đều ở trạng thái `CLOSED` kèm test hồi quy xanh trên CI.
- [ ] `python3 -m pytest tests/ evaluation/test_evaluation.py evaluation/test_vn_evaluation.py -v` pass 100%, bao gồm test PostgreSQL 16 thật, AST guard `0` import `fitz`, và **13/13 `DATA-05`** (`RED-01..07 -> VER-01..06`, `0` leak, `1 %%EOF`).
- [ ] `OCR-01..09` + `ML-08` pass **40/40 PDF `DATA-04`** (sai số `<= 1.5 pt` trên trang xoay/landscape).
- [ ] `docs/security/{CORE-01-pii-policy,QA-01-acceptance-matrix,BE-12-audit-log-spec}.md` đã merge với approve của `CS1`.
- [ ] `QA-02` E2E không mock pass 100% trên Docker Compose local; [function-backlog.csv](file:///root/workspace/pii-masking/plans/261101-1815-mvp-function-breakdown/function-backlog.csv) đồng bộ 100% Phase 2 Core MVP (`OPS-02: PENDING`); `python3 scripts/check_secrets.py --path .` trả exit code `0`.

## Red Team Review

### Session — 2026-12-16
**Findings:** 15 (15 accepted, 0 rejected; 4 reviewers: Security Adversary, Failure Mode Analyst, Assumption Destroyer, Scope & Contract Critic)
**Severity breakdown:** 6 Critical, 7 High, 2 Medium

| # | Finding | Severity | Disposition | Applied To |
| :-: | :--- | :---: | :---: | :--- |
| 1 | `VerificationReportORM.export_id` `NOT NULL` FK chặn fail-closed `FAIL`/`INCONCLUSIVE` & thiếu `revision_no` trên `JobORM` | Critical | Accept | Phase 5, Phase 6 |
| 2 | Thiếu cột `document_pages.warnings` trong DB/migration & lệch enum `PageQuality` (`OK`/`NEEDS_ATTENTION`/`FAILED`) | Critical | Accept | Phase 2, Phase 4, Phase 5 |
| 3 | Xung đột ranh giới tin cậy `OPS-03` sandbox (xóa `ML_SERVICE_TOKEN`) vs `VER-01..06` & lease 120s | Critical | Accept | `plan.md`, Phase 5, Phase 6 |
| 4 | `VER-02` dễ bị fake raster overlay / `/SMask` vượt qua & `VER-06` đảo ngược yêu cầu `function-backlog.csv` | Critical | Accept | Phase 6 |
| 5 | `docker compose up` crash-loop do default secrets, thiếu service `migrate` & `seed_demo_users.py` không có `reviewer_a`/`reviewer_b` | Critical | Accept | Phase 5, Phase 8 |
| 6 | Host `pytest` không nối được `postgres` (`internal: true`) & CI thiếu `postgres:16-alpine` service | Critical | Accept | Phase 5 |
| 7 | `EXPORT` bỏ qua `O_NOFOLLOW`/SHA-256 file gốc, `LocalDocumentStore` thiếu atomic write preview/export, thiếu status `REDACTED` | High | Accept | Phase 5 |
| 8 | `PAGE_RETRY` race với `PATCH /review` & tách 2 transaction gây `UniqueViolation` (`uq_doc_page`/`uq_one_draft_per_doc`) | High | Accept | Phase 5 |
| 9 | CI & `requirements.txt`/`Dockerfile` thiếu `tesseract-ocr*`, `Pillow`, `numpy`, `opencv-python-headless` & mô tả sai `spacy` | High | Accept | `plan.md`, Phase 4, Phase 6 |
| 10 | Thiếu CLI subprocess cho `app/ocr/` & lệch tên hàm `extract_page_ir` vs `process_page_to_ir` | High | Accept | Phase 4, Phase 5 |
| 11 | Mở rộng `run_verification()` làm vỡ 7 caller & assert `{"VER-01", "VER-03"}` trong `test_verification_ver01_ver03.py` | High | Accept | Phase 6 |
| 12 | `frontend/tests/qa02-live-e2e.spec.js` làm vỡ CI `npm run test:e2e` do `playwright.config.js` auto-discovery | High | Accept | Phase 2 |
| 13 | `/ready` kiểm tra `alembic_version` làm vỡ SQLite test harness & exact JSON assertion (`test_phase02_auth_rbac_api.py:163`) | High | Accept | Phase 5 |
| 14 | Lệch DTO liên nhóm (`from_locked_revision_dto(dto, pages)`, `entity_id` read-only, `Dlp.jsx` `details.checks`, `SCANNED_FLATTENED`) | Medium | Accept | Phase 2, Phase 3, Phase 5 |
| 15 | Đính chính số lượng `22` unique audit actions, `.env.example:24-25`, và giới hạn `SafeFormatter` defense-in-depth | Medium | Accept | Phase 5, Phase 7 |

### Whole-Plan Consistency Sweep (Red Team)
- Files reread: `plan.md`, `phase-01-start.md` .. `phase-08-qa02-local-compose-e2e-and-phase2-closure.md`
- Decision deltas checked: 15
- Reconciled stale references: 0 remaining outside historical summary table
- Unresolved contradictions: 0

## Validation Log

### Session 1 — 2026-12-16
**Trigger:** `--hard` post-plan validation gate (after Red Team Review)
**Questions asked:** 3

### Verification Results
- **Tier:** Full (8 phases; backed by 4 Red Team verification roles: Fact Checker, Flow Tracer, Scope Auditor, Contract Verifier)
- **Claims checked:** 45+ (across `main`, 4 unmerged branches, CI, Docker Compose, Alembic migrations, frontend Playwright configs)
- **Verified:** 45+ | **Failed:** 0 | **Unverified:** 0

#### Questions & Answers

1. **[Architecture]** [Architecture / Issue #40] Bạn chốt hành vi cho auto-region khi PATCH /review và cấu hình origin/CORS theo phương án nào?
   - Options: Giữ auto-region bất biến geometry (dùng manual box để mở rộng) + chạy thuần same-origin sau Caddy (không bật CORSMiddleware) | Cho phép resize trực tiếp visual_rects trên auto-region (giữ entity_id) + vẫn giữ thuần same-origin sau Caddy | Giữ auto-region bất biến geometry + bật thêm CORSMiddleware có điều kiện theo ALLOWED_ORIGINS
   - **Answer:** Giữ auto-region bất biến geometry (dùng manual box để mở rộng) + chạy thuần same-origin sau Caddy (không bật CORSMiddleware)
   - **Rationale:** Giữ hợp đồng `PATCH /review` đơn giản, an toàn provenance cho auto regions, và thu hẹp bề mặt tấn công cookie/CSRF bằng kiến trúc thuần same-origin sau Caddy.

2. **[Architecture]** [Architecture / DB Schema] Khi VER-01..06 trả FAIL hoặc INCONCLUSIVE (fail-closed không phát hành PDF), bạn chọn mô hình lưu VerificationReportORM nào?
   - Options: Migration 0003: làm verification_reports.export_id nullable + thêm FK document_id/revision_id (0 ExportArtifactORM khi FAIL/INCONCLUSIVE) | Giữ export_id NOT NULL, thêm trạng thái unpromoted/failed trên ExportArtifactORM và lọc khỏi danh sách tải xuống + badge Đã xuất
   - **Answer:** Migration 0003: làm verification_reports.export_id nullable + thêm FK document_id/revision_id (0 ExportArtifactORM khi FAIL/INCONCLUSIVE)
   - **Rationale:** Bảo toàn tuyệt đối bất biến `BE-10`: không bao giờ tồn tại row `ExportArtifactORM` chưa được kiểm định `PASS`, đồng thời `GET /verification` vẫn trả báo cáo lỗi chi tiết cho UI và kiểm toán.

3. **[Risks]** [Risks / VER-06] Khi VER-06 phát hiện PII mới nằm ngoài vùng đã chọn (chưa bị REJECTED trước đó), cổng EXPORT nên xử lý snapshot đã khóa thế nào?
   - Options: Đúng đặc tả function-backlog.csv: VER-06 đánh FAIL, chặn xuất và tự động hủy hiệu lực snapshot khóa (tạo DRAFT mới chứa gợi ý bổ sung) | VER-06 đánh FAIL và chặn xuất (ghi finding vào báo cáo) nhưng giữ nguyên trạng thái LOCKED để người dùng tự mở lại duyệt trên Studio
   - **Answer:** VER-06 đánh FAIL và chặn xuất (ghi finding vào báo cáo) nhưng giữ nguyên trạng thái LOCKED để người dùng tự mở lại duyệt trên Studio
   - **Rationale:** Giữ trách nhiệm rạch ròi (worker export fail-closed và ghi finding, không tự động tạo `DRAFT` revision gây race với `uq_one_draft_per_doc`), người dùng chủ động mở Studio khoanh thêm và khóa revision mới.

#### Confirmed Decisions
- Auto-region geometry & CORS: giữ auto-region bất biến + thuần same-origin sau Caddy (chốt 2 open questions trong issue `#40`).
- Verification failure persistence: Alembic migration `0003` (`verification_reports.export_id` nullable + `document_id`/`revision_id` FKs + `document_pages.warnings JSONB`).
- `VER-06` behavior on outside-region PII: fail-closed (`FAIL`, chặn xuất, ghi finding) nhưng giữ nguyên trạng thái `LOCKED` trên snapshot.

#### Action Items
- [x] Cập nhật Phase 5 (`export_stage.py`) và Phase 6 (`pii_rescan.py`) bỏ tự động mở `DRAFT` khi `VER-06` fail, giữ nguyên trạng thái `LOCKED`.

#### Impact on Phases
- Phase 5: Cập nhật Step 6 (`handle_export`) giữ nguyên `LOCKED` khi `VER-06` trả `FAIL`.
- Phase 6: Cập nhật `Files to Create / Modify` và Step 6 (`VER-06`) không tự mutate `review_revisions` khi phát hiện PII ngoài vùng.

### Whole-Plan Consistency Sweep
- Files reread: `plan.md`, `phase-01-start.md`, `phase-02-se1-frontend-pr38-issues-and-e2e.md`, `phase-03-se4-redaction-pr48-fixes-and-integration.md`, `phase-04-se3-ocr-pr1-and-ocr06-08-09.md`, `phase-05-se2-backend-issues-40-41-and-be06-worker.md`, `phase-06-ml1-verification-ver02-06-and-security-docs.md`, `phase-07-cs1-security-review-and-docs-signoff.md`, `phase-08-qa02-local-compose-e2e-and-phase2-closure.md`
- Decision deltas checked: 3 (auto-region/CORS, migration `0003` nullable `export_id`, `VER-06` keep-`LOCKED`)
- Reconciled stale references: 3 (updated in Phase 5 & Phase 6)
- Unresolved contradictions: 0

<!-- slug: sprint-w07-member-execution-core-mvp -->
