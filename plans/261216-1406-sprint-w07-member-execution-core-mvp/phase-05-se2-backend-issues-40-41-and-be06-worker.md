---
phase: 5
title: "Phase 5: SE2 (Nguyễn Đinh Phú Vinh) — Đóng #40/#41, BE-06 Worker (PG16) & BE-12 Spec"
status: pending
priority: P0
effort: "16-20h"
owner: "SE2 (Nguyễn Đinh Phú Vinh / @RalfRicardo)"
dependencies: [3, 4]
---

# Phase 5: SE2 (Nguyễn Đinh Phú Vinh) — Đóng #40/#41, BE-06 Worker (PG16) & BE-12 Spec

## Goal

Đóng toàn bộ 2 open issues backend **`#40`** (gồm lỗi Critical lock gate & test PostgreSQL 16 thật) và **`#41`** trong **Phase 1 (`17–18/12`)**, sau đó chủ trì nối pipeline **`BE-06`/`BE-07`** thật (`ANALYZE` và `EXPORT`) vào `app/worker/runner.py` chạy ổn định trên **PostgreSQL 16 thật (`SKIP LOCKED`)**, đồng thời soạn `docs/security/BE-12-audit-log-spec.md` để `CS1` ký duyệt. *(Giữ triển khai `OPS-02` VPS HTTPS ở trạng thái `PENDING`.)*

## Context & Current State (Verified `2026-12-16`)

- Trên `main`, `app/worker/runner.py:1820-1826, 1846-1852` vẫn fail-closed với `PIPELINE_STAGE_NOT_IMPLEMENTED` vì `main()` (`runner.py:2015-2019`) khởi tạo `WorkerRunner(...)` không truyền `handlers`.
- Issue `#40` còn mở **1 Critical + 7 Important + 2 Minor**:
  1. **Critical (`app/services/review_service.py:495-597`):** `lock_review_revision` chưa kiểm tra `doc.status == "ANALYZED"`, `doc.page_count > 0`, và tập trang đủ `{1..doc.page_count}` — cho phép khóa snapshot thiếu trang khi `ANALYZE` thất bại giữa chừng.
  2. **Important (`review_service.py:333-340, 444-478`, `app/contracts/api.py:109-120`):** Expose `entity_id: Optional[str]` ổn định trên `ReviewRegionDTO` để client correlate Undo/Redo & `409` xác định.
  3. **Important (`review_service.py:283-295, 336-375`):** Chặn đổi `page_number` (và giữ geometry bất biến theo quyết định khuyến nghị) trên auto regions; chặn `PATCH /review` khi `doc.status in {"PENDING_INTAKE", "REJECTED"}` hoặc chưa có initial revision/pages.
  4. **Important (`app/main.py:109-180`, `app/api/routes/documents.py:179-200`, `app/security/auth_db.py`):** Kiểm tra `Origin`/`Sec-Fetch-Site`, `SessionORM.is_revoked` và `UserORM.is_active` **trước** khi `request.form()` spool tới 26 MiB ra `/tmp`.
  5. **Important (`app/main.py:142-152`, `app/security/csrf.py:117-124`):** So sánh UTF-8 bytes hoặc kiểm ASCII cho CSRF cookie/header để không ném `TypeError -> 500` trên non-ASCII string.
  6. **Important (`app/security/auth_db.py:97-280`, `app/api/routes/auth.py:93-125`):** Thêm ngân sách rate-limit **per-IP** trước Argon2id, dọn row `login_rate_limits` hết hạn theo TTL, sửa 2 edge-case trong nhánh PG `INSERT ... ON CONFLICT DO UPDATE ... RETURNING` (`auth_db.py:166-220`), và **test chạy thật trên PostgreSQL 16**.
  7. **Important (`app/main.py`, `app/security/csrf.py`, `.env.example:24-25`):** Cập nhật `.env.example:24-25` & tài liệu khớp kiến trúc **thuần same-origin sau Caddy reverse proxy** (không gắn cross-origin `CORSMiddleware`). <!-- Red Team 2026-12-16: F15 -->
  8. **Important (`docker-compose.yml:44-94`, `app/api/routes/health.py:45-58`):** Thêm service one-shot `migrate` (`restart: "no"`, chạy `alembic upgrade head`) mà cả `api` và `worker` phụ thuộc `condition: service_completed_successfully` (và `worker` phụ thuộc `ml-service: service_healthy` + bật `require_ml_token=True` ở `runner.py:2002`); trong `/ready`, kiểm tra bảng lõi trên mọi engine và kiểm `alembic_version` trên PostgreSQL (giữ nguyên payload `{"status": "ready", "database": "ok"}` để không phá `tests/test_phase02_auth_rbac_api.py:163`). <!-- Red Team 2026-12-16: F5, F13 -->
  9. **Minor (`app/api/routes/documents.py:84-93, 95-176`, `app/security/auth_db.py:122, 270`):** Phân trang `limit`/`offset` trên `GET /api/v1/documents`, chỉ query job mới nhất mỗi doc, chuẩn hóa `(p.quality or "").upper() == "FAILED"`, sửa `_derive_page_type()` (`documents.py:90`) nhận `classes <= {"SCANNED", "SCANNED_FLATTENED"}` để PDF scan không bị gắn nhầm `MIXED`, và dọn hoặc viết test cho `is_locked`/`record_failure`. <!-- Red Team 2026-12-16: F14 -->
- Issue `#41` còn 4 mục rõ ràng: (1) dùng chung resolver `INCONCLUSIVE` giữa `prepare_export_download()` (`export_service.py:479-499`) và các read endpoints (`/exports`, `/exports/{id}`, `/verification`, `/review`); (2) đảm bảo `verified_handle.close()` trong `finally` quanh ASGI send ở `app/api/routes/exports.py:80-123`; (3) sửa nhất quán quyền `prod.env` + ghi chú digest rollback trong `docs/ops/OPS-05-runbook-rollback-retention.md`; (4) siết assertion `error_reason` không `null` tại `test_07` trong `tests/test_phase02_lifecycle_exports_ops.py`.

## Files to Create / Modify

- **PR 1 (`fix/se2-issues-40-41-pg16-hardening` — Phase 1, merge trước `22:00 18/12`):**
  - Create: `alembic/versions/0003_add_page_warnings_and_nullable_verif_export.py` (thêm cột `document_pages.warnings JSONB`, làm `verification_reports.export_id` nullable + thêm FK `document_id` & `revision_id` để lưu báo cáo `FAIL`/`INCONCLUSIVE` fail-closed mà không tạo `ExportArtifactORM` giả). <!-- Red Team 2026-12-16: F1, F2 -->
  - Modify: `app/db/models.py`, `app/services/review_service.py` (thêm guard `409 ANALYSIS_ALREADY_IN_PROGRESS` vào `save_review_decisions()`, nối `p.warnings or []` tại `:217`, cập nhật `_resolve_verification_status`), `app/contracts/api.py`, `app/main.py`, `app/security/csrf.py`, `app/security/auth_db.py`, `app/api/routes/auth.py`, `app/api/routes/documents.py` (sửa `_derive_page_type` nhận `SCANNED_FLATTENED`), `app/api/routes/health.py`, `app/services/export_service.py` (cập nhật `get_latest_verification_report` & resolver `INCONCLUSIVE` theo `(document_id, revision_id)`), `app/api/routes/exports.py`, `docker-compose.yml` (thêm service one-shot `migrate` + `worker.depends_on: ml-service: service_healthy`), `.github/workflows/ci.yml` (thêm `services: postgres:16-alpine`, `TEST_DATABASE_URL`, `REQUIRE_PG16_TESTS=1`), `.env.example`, `docs/ops/OPS-05-runbook-rollback-retention.md`. <!-- Red Team 2026-12-16: F1, F2, F5, F6, F8, F13, F14 -->
  - Modify/Create tests: `tests/test_phase02_auth_rbac_api.py`, `tests/test_phase02_documents_and_review_api.py`, `tests/test_phase02_lifecycle_exports_ops.py`, và `tests/test_pg16_integration.py` (fail cứng nếu `REQUIRE_PG16_TESTS=1` mà thiếu `TEST_DATABASE_URL`, tuyệt đối không skip âm thầm trên CI). <!-- Red Team 2026-12-16: F6 -->
- **PR 2 (`feat/se2-be06-worker-pipeline-orchestrator` — Phase 2, merge trước `22:00 21/12`):**
  - Create: `app/worker/stages/__init__.py`, `app/worker/stages/analyze_subprocess.py` (CLI chạy `SE3` `process_page_to_ir` + render ảnh preview PNG trong `OPS-03` sandbox, xuất JSON `PageIR` & PNG vào `staging_dir`), `app/worker/stages/analyze_stage.py`, `app/worker/stages/export_stage.py`. <!-- Red Team 2026-12-16: F10 -->
  - Modify: `app/storage/local_store.py` (bổ sung `write_preview_png_atomic()` và `promote_export_pdf_atomic()` với `O_NOFOLLOW`, `0640`, `fsync`, per-doc `fcntl.flock`, đúng bố cục `previews/{doc_id}/page_{n}.png` và `exports/{doc_id}/{export_id}.pdf` mà `purge_document_artifacts` dọn; giữ 0 import `fitz`). <!-- Red Team 2026-12-16: F7 -->
  - Modify: `app/worker/runner.py` (`main()` `:1996-2027` bật `require_ml_token=True` và đăng ký `ANALYZE`/`EXPORT`; nhánh `EXPORT` `:1845-1882` tái sử dụng `_resolve_originals_dir_and_dest` + `_stage_verified_snapshot_from_path` xác thực `O_NOFOLLOW`/SHA-256 giống `ANALYZE`; hỗ trợ CAS-fenced commit hoặc idempotent handler+job completion). <!-- Red Team 2026-12-16: F3, F5, F7, F8 -->
  - Create: `tests/test_be06_worker_pipeline_e2e.py` (test đủ luồng `ANALYZE` & `EXPORT`, retry idempotency `BE-07` kể cả giả lập crash giữa `handler(ctx)` commit và `_mark_job_succeeded`, tombstone giữa chừng, và chạy trên Postgres 16 `SKIP LOCKED`). <!-- Red Team 2026-12-16: F8 -->
- **PR 3 (hoặc chung PR `docs/security/` cùng `ML1` — hạn mở `20/12`):**
  - Create: `docs/security/BE-12-audit-log-spec.md` (liệt kê đầy đủ **22 unique action constants** hiện có trong `app/` + các action mới của `BE-06` như `VERIFICATION_FAILED`/`EXPORT_FAILED`, đủ 12 forbidden metadata keys tại `app/security/audit.py:14-29`, và ghi rõ `SafeFormatter` tại `config/logger.py:154-179` chỉ là defense-in-depth — caller tuyệt đối không truyền tên người/địa chỉ/`original_filename` vào log). <!-- Red Team 2026-12-16: F15 -->

## Implementation Steps

### Phase 1 — Đóng trọn `#40` & `#41` (Thứ 5 – Thứ 6, `17–18/12`)
1. Vá Critical lock gate trong `app/services/review_service.py:495-597`: bắt buộc `doc.status == "ANALYZED"`, `doc.page_count > 0`, và `{int(p.page_number) for p in pages} == set(range(1, doc.page_count + 1))`.
2. Vá các mục Important `#40` & nền DB cho Phase 2:
   - Tạo Alembic migration `0003_add_page_warnings_and_nullable_verif_export.py` thêm `document_pages.warnings JSONB` và làm `verification_reports.export_id` nullable (+ `document_id`, `revision_id` FKs); nối `p.warnings or []` ở `review_service.py:217`. <!-- Red Team 2026-12-16: F1, F2 -->
   - Thêm `entity_id: Optional[str]` (read-only) vào `ReviewRegionDTO` (`app/contracts/api.py:109-120`) và giữ ổn định qua các revision; chặn đổi `page_number` & giữ geometry bất biến cho auto region; chặn `PATCH /review` trên `PENDING_INTAKE`/`REJECTED` **và** thêm guard `409 ANALYSIS_ALREADY_IN_PROGRESS` trong `save_review_decisions()` khi còn job `ANALYZE` `QUEUED`/`RUNNING`. <!-- Red Team 2026-12-16: F8, F14 -->
   - Trong `RequestBodyLimitMiddleware._check_upload_preauth` (`app/main.py:110-180`), xác thực `Origin`/`Sec-Fetch-Site` và truy vấn nhanh `SessionORM.is_revoked` + `UserORM.is_active` trước khi spool multipart; chuẩn hóa so sánh UTF-8 bytes ở `csrf.py:117-124` và `main.py:142-152` trả `403 CSRF_VALIDATION_FAILED` thay vì `500`.
   - Trong `app/security/auth_db.py:97-280`: bổ sung per-IP budget trước Argon2id, TTL pruning bounded cho `login_rate_limits`, vá 2 edge case `should_reset`/`last_attempt` ở nhánh Postgres `ON CONFLICT DO UPDATE`, và thêm service `postgres:16-alpine` + `REQUIRE_PG16_TESTS=1` vào `.github/workflows/ci.yml` để chạy bắt buộc `tests/test_pg16_integration.py` trên CI. <!-- Red Team 2026-12-16: F6 -->
   - Trong `docker-compose.yml` & `app/api/routes/health.py:45-58`: thêm service one-shot `migrate` (`alembic upgrade head`) làm điều kiện `service_completed_successfully` cho cả `api` và `worker` (+ `worker` phụ thuộc `ml-service: service_healthy`); `/ready` kiểm tra bảng lõi trên mọi engine và `alembic_version` trên PostgreSQL, giữ nguyên response `{"status": "ready", "database": "ok"}` để tương thích `tests/test_phase02_auth_rbac_api.py:163`. <!-- Red Team 2026-12-16: F5, F13 -->
   - Cập nhật `.env.example:24-25` nêu rõ kiến trúc thuần same-origin sau Caddy; bổ sung `limit`/`offset`, query latest-job, và sửa `_derive_page_type()` (`documents.py:90`) nhận `{"SCANNED", "SCANNED_FLATTENED"}`. <!-- Red Team 2026-12-16: F14, F15 -->
3. Vá đủ 4 mục `#41`: hợp nhất resolver `INCONCLUSIVE` trong `export_service.py` & `review_service.py`, bọc đóng `verified_handle` trong `finally` ở `app/api/routes/exports.py:80-123`, sửa `docs/ops/OPS-05-runbook-rollback-retention.md`, và siết `test_07` assertion.
4. Mở PR 1 với `Closes #40` và `Closes #41`, chạy CI + test PG16 thật, gán `ML1` + `CS1` review, merge `--merge` trước `22:00 18/12`.

### Phase 2 — Nối `BE-06`/`BE-07` Worker Pipeline & Viết `BE-12` Spec (Thứ 7 – Thứ 2, `19–21/12`)
5. **Xây `app/worker/stages/analyze_subprocess.py` + `analyze_stage.py` (`handle_analyze(ctx: StageContext)`):**
   - Chạy `python -m app.worker.stages.analyze_subprocess --input <pdf> --output-json <pages.json> --previews-dir <staging/previews> [--page <n>]` qua `run_isolated_subprocess` (`app/worker/sandbox.py:467-654`, có `ctx.on_heartbeat()` & `ctx.is_cancelled()`): bên trong subprocess gọi `SE3` (`process_page_to_ir` khi PR 2 sẵn sàng, hoặc PR 1 extractors) và render preview PNG 150–200 DPI vào `staging_dir/previews/`. <!-- Red Team 2026-12-16: F10 -->
   - Parent worker ghi preview PNG vào `previews/{doc_id}/page_{n}.png` qua `ctx.store.write_preview_png_atomic(...)` (`0640`, `O_NOFOLLOW`, per-doc `flock`), gọi `MlServiceClient.detect_blocks()` (`app/ml_service/client.py:294-330`, tuân thủ cap `MAX_DETECT_BLOCKS=64`, `MAX_CHARS_PER_BLOCK=50_000`, `MAX_TOTAL_CHARS=250_000`, gọi `ctx.on_heartbeat()` giữa các batch), rồi gọi `SE3` `map_entities_to_regions()` (`ML-08`). <!-- Red Team 2026-12-16: F7 -->
   - **Idempotent + CAS-fenced commit:** Upsert `DocumentPageORM` theo `(document_id, page_number)` (gồm `quality` `OK|NEEDS_ATTENTION|FAILED`, `warnings`, `visual_width`, `visual_height`, `rotation_deg`), `DetectedEntityORM`, và initial `ReviewRevisionORM(revision_no=1, status="DRAFT")` (hoặc cập nhật idempotent khi attempt 2 chạy lại sau crash giữa chừng, không đụng `uq_doc_page`/`uq_one_draft_per_doc`), cập nhật `DocumentORM.status = "ANALYZED"`, và CAS-fence `JobORM` (`attempt`, `status='RUNNING'`, `lease_expires_at > now`) trong cùng transaction. <!-- Red Team 2026-12-16: F2, F8 -->
   - Hỗ trợ `PAGE_RETRY` (parse `retry:<doc>:p<n>:r<rev>` từ `job.idempotency_key`): dưới `lock_document_row`, xác nhận revision hiện tại là `r<rev>` (`DRAFT`), upsert đúng trang `<n>`, thay thế duy nhất các vùng `provenance == "auto"` của trang `<n>` trong `r<rev>` và giữ nguyên các trang/vùng thủ công khác. <!-- Red Team 2026-12-16: F8 -->
6. **Xây `app/worker/stages/export_stage.py` (`handle_export(ctx: StageContext)`):**
   - Trong `runner.py:1845-1882`, tái sử dụng `_resolve_originals_dir_and_dest` + `_stage_verified_snapshot_from_path` để xác thực `O_NOFOLLOW`/SHA-256 file gốc trước khi gọi `handle_export`. <!-- Red Team 2026-12-16: F7 -->
   - Parse `revision_no` xác định từ `job.idempotency_key` (`export:{doc_id}:r{rev}...`), xác nhận revision đó đang `LOCKED` (nếu đã bị supersede thì ném `TerminalJobError("EXPORT_SUPERSEDED")`), dựng `RedactionRequest` qua `SE4` `from_locked_revision_dto(locked_dto, pages)`, chạy `python -m app.redaction.engine` trong `OPS-03` sandbox (`run_isolated_subprocess`). <!-- Red Team 2026-12-16: F1, F14 -->
   - **Tách ranh giới tin cậy cho Verification (`VER-01..06`):** chạy CLI subprocess `VER-01..04` + trích text `pdfplumber` cho `VER-06` trong `run_isolated_subprocess` (0 secret, RSS cap, `os.killpg`, auto-heartbeat), sau đó parent `export_stage.py` (có `ML_SERVICE_TOKEN`) chạy bước `VER-06` gọi `MlServiceClient.detect_blocks()` (so khớp `REJECTED` spans, gọi `ctx.on_heartbeat()`/`ctx.is_cancelled()` giữa các batch), xóa ngay file text tạm trong `staging_dir` và tổng hợp `VER-05`. <!-- Red Team 2026-12-16: F3, F4 -->
   - **Fail-closed publish & `TerminalJobError`:** Kiểm tra lại dưới `lock_document_row` revision mục tiêu vẫn `LOCKED`:
     - Nếu `overall_status == "PASS"`: streaming SHA-256, `ctx.store.promote_export_pdf_atomic(...)` vào `exports/{doc_id}/{export_id}.pdf`, tạo `ExportArtifactORM` + `VerificationReportORM(export_id=artifact.id, document_id=doc.id, revision_id=rev.id)`, cập nhật `DocumentORM.status = "REDACTED"`, và CAS-fence `JobORM -> SUCCEEDED` trong cùng transaction.
     - Nếu `overall_status in {"FAIL", "INCONCLUSIVE"}`: xóa sạch file PDF tạm trong staging, lưu `VerificationReportORM(export_id=None, document_id=doc.id, revision_id=rev.id)` (nhờ migration `0003` — **không tạo `ExportArtifactORM` giả**), **giữ nguyên trạng thái `LOCKED`** của revision (không tự động mở `DRAFT` mới trong worker khi `VER-06` phát hiện PII ngoài vùng — người dùng tự quay lại Studio mở chỉnh sửa/khoanh thêm), và ném `TerminalJobError("VERIFICATION_FAILED" | "VERIFICATION_INCONCLUSIVE")` để `WorkerRunner` đóng job ở trạng thái `FAILED` (không đánh `SUCCEEDED`, không retry vô ích 3 lần). <!-- Updated: Validation Session 1 - VER-06 fail keeps LOCKED snapshot -->
7. Đăng ký `handlers={"ANALYZE": handle_analyze, "EXPORT": handle_export}` và bật `require_ml_token=True` trong `app/worker/runner.py:2000-2027`; chạy kiểm thử đầy đủ trên **PostgreSQL 16 thật** (gồm 2 worker cạnh tranh `SKIP LOCKED`, retry idempotency `BE-07`, crash giữa `handler` và `_mark_job_succeeded`, tombstone giữa job). <!-- Red Team 2026-12-16: F5, F8 -->
8. Soạn `docs/security/BE-12-audit-log-spec.md` khớp 100% với **22 unique audit actions** hiện có (+ các action mới của `BE-06`), 12 forbidden keys trong `app/security/audit.py:14-29`, và ghi rõ phạm vi defense-in-depth của `SafeFormatter`, chuyển `CS1` (Phase 7) review & sign-off. <!-- Red Team 2026-12-16: F15 -->

### Phase 3 — Chủ trì `QA-02` Local Compose & Đo RAM (Thứ 3 – Thứ 4, `22–23/12`)
9. Khởi chạy đủ stack Docker Compose local (`postgres`, `api`, `worker`, `ml-service`) cùng `SE1` và toàn đội trong Phase 8, đo `docker stats --no-stream` làm cơ sở chọn cấu hình VPS cho `OPS-02` sau này.

## Todo

- [ ] Vá Critical lock completeness + toàn bộ Important/Minor mục `#40` và `#41`.
- [ ] Bổ sung auto-migration Alembic trước `/ready` trong `docker-compose.yml` & `health.py`.
- [ ] Viết và chạy pass integration test `DbLoginRateLimiter` trên PostgreSQL 16 thật.
- [ ] Merge PR 1 (`Closes #40`, `Closes #41`) bằng `--merge` trước `22:00 18/12`.
- [ ] Implement `app/worker/stages/analyze_stage.py` & `export_stage.py`, đăng ký vào `app/worker/runner.py`.
- [ ] Pass integration test `BE-06`/`BE-07` trên PostgreSQL 16 thật (gồm multi-worker `SKIP LOCKED` & tombstone).
- [ ] Soạn `docs/security/BE-12-audit-log-spec.md` và gửi `CS1` approve.
- [ ] Hỗ trợ chạy `QA-02` full E2E trên Docker Compose local và đo `docker stats`.

## Verification

```bash
ruff check app tests
python3 scripts/check_secrets.py --path .
docker compose config --quiet
python3 -m pytest tests/test_phase02_auth_rbac_api.py tests/test_phase02_documents_and_review_api.py tests/test_phase02_lifecycle_exports_ops.py tests/test_be06_worker_pipeline_e2e.py -v
# Kiểm thử PostgreSQL 16 thật qua mạng nội bộ backend_internal (vì postgres không mở host port)
docker compose --env-file /tmp/pii-local.env up -d postgres migrate
docker compose --env-file /tmp/pii-local.env run --rm -e REQUIRE_PG16_TESTS=1 -e TEST_DATABASE_URL="postgresql+psycopg://..." api python3 -m pytest tests/test_pg16_integration.py -v
``` <!-- Red Team 2026-12-16: F5, F6 -->

## Success Criteria

- Issues `#40` và `#41` ở trạng thái `CLOSED`; fresh `docker compose up` tự chạy Alembic và trả `200` trên `/ready` chỉ sau khi schema sẵn sàng.
- `WorkerRunner` xử lý trọn vẹn cả `ANALYZE` (gồm `retry` 1 trang) và `EXPORT` (`RED -> VER`) trên PostgreSQL 16 thật mà không còn nhánh nào trả `PIPELINE_STAGE_NOT_IMPLEMENTED`.
- `app/api/` tiếp tục pass AST guard `0` import `fitz`/`pymupdf`.

## Risks & Fallback

- **Rủi ro:** Gọi `SE3` OCR hoặc `SE4` RED trực tiếp in-process trong worker sẽ làm mất cô lập RSS/timeout `OPS-03`. **Bắt buộc** chạy PDF/OCR/RED qua `run_isolated_subprocess` (`app/worker/sandbox.py:467-654`).
- **Phụ thuộc:** Nếu `SE3` PR 2 (`OCR-06/08/09`) chậm hơn `SE3` PR 1, `analyze_stage.py` nối chạy trước với `SE3` PR 1 (`OCR-02..07`) ngày `19/12` rồi chuyển sang gọi `process_page_to_ir` ngay khi PR 2 merge ngày `21/12`.
