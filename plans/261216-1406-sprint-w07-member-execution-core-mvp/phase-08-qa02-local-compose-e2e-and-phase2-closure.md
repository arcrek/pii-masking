---
phase: 8
title: "Phase 8: Toàn đội — QA-02 Local Compose E2E, Đo RAM & Đồng bộ Đóng cổng Phase 2"
status: pending
priority: P0
effort: "1d (22-23/12)"
owner: "Toàn đội (Chủ trì: SE2 + SE1 + ML1; Tham gia: SE3, SE4, CS2, CS1)"
dependencies: [1, 2, 3, 4, 5, 6, 7]
---

# Phase 8: Toàn đội — QA-02 Local Compose E2E, Đo RAM & Đồng bộ Đóng cổng Phase 2

## Goal

Chạy nghiệm thu **`QA-02` (End-to-End Product Flow không mock)** trên toàn bộ stack **Docker Compose local (`postgres:16` + `api` + `worker` + `ml-service` + `frontend/dist`)**, xác nhận toàn bộ cổng bảo mật và hiệu năng RAM nền, đồng bộ chính xác `function-backlog.csv` (ghi rõ **`OPS-02: PENDING` cho đến khi xong hết task**), và đóng cổng **100% Phase 2 Core MVP Completion** tối Thứ 4, `23/12/2026`.

## Context & Current State (Verified `2026-12-16`)

- `plans/261101-1815-mvp-function-breakdown/function-backlog.csv` hiện vẫn giữ số liệu cũ từ ngày `06/12` (`10 DONE / 3 IN_REVIEW / 13 IN_PROGRESS / 49 TODO`), chưa phản ánh loạt PR #30–#46 và các PR của Sprint W07.
- Môi trường triển khai VPS HTTPS live (`OPS-02`) được giữ **PENDING** theo quyết định đã chốt, nhưng cấu hình `docker-compose.yml` (kèm auto-migration Alembic từ Phase 5) và số đo đỉnh RAM thực tế (`docker stats`) cần được xác nhận sẵn trên local để giảm rủi ro cho bước deploy cuối kỳ.

## Files to Create / Modify

- Modify: `plans/261101-1815-mvp-function-breakdown/function-backlog.csv` — đồng bộ trạng thái & cột `evidence` cho toàn bộ 75 task (đánh dấu chính xác các task Phase 2 đã `DONE` kèm số PR, đánh dấu `OPS-02` ở trạng thái `PENDING` kèm ghi chú chờ hoàn tất toàn bộ task Phase 3–4).
- Create: `plans/reports/261223-sprint-w07-phase2-core-mvp-closure-report.md` — biên bản nghiệm thu `QA-02`, kết quả `13/13 DATA-05`, `40/40 DATA-04`, bảng đo RAM `docker stats`, và định hướng chuyển sang Phase 3 Hardening (`DATA-06`, `ML-07`, `QA-03..06`).
- Verify clean working tree: xác nhận `plans/journals/2026-12-12-ml1-sprint-w06-parallel-delivery-and-cross-provider-codex-re.md` đã được commit sạch (từ Phase 6).

## Implementation Steps

### Ngày 6–7 (Thứ 3 – Thứ 4, `22–23/12`)
1. **Kiểm tra trạng thái `main` trước E2E (`SE2` + `ML1`):**
   - Xác nhận cả 4 nhánh treo W06 đã biến mất khỏi `git branch -r --no-merged origin/main`.
   - Xác nhận 4/4 issues `#40`, `#41`, `#45`, `#49` ở trạng thái `CLOSED`.
   - Chạy trọn bộ CI local: `ruff check .`, `python3 scripts/check_secrets.py --path .`, full `pytest`, full `frontend` (`test:unit`, `build`, `test:e2e`, `test:e2e:api`), và `docker compose config --quiet`.
2. **Dựng stack Docker Compose local sạch trên volume mới (`SE2`):**
   - Sinh file env local **ngoài repo** (ví dụ `/tmp/pii-local.env`, không tạo `.env` unignored trong workspace) chứa `JWT_SECRET_KEY`, `POSTGRES_PASSWORD`, và `ML_SERVICE_TOKEN` ngẫu nhiên mạnh (`>= 32` ký tự, không chứa chuỗi `change-this`) cùng `DEMO_REVIEWER_PASSWORD` / `DEMO_USER_PASSWORD` để vượt qua fail-closed `validate_startup_security()` và `/ready` của `ml-service`. <!-- Red Team 2026-12-16: F5 -->
   - Chạy `docker compose --env-file /tmp/pii-local.env down -v && docker compose --env-file /tmp/pii-local.env up --build -d` (service `migrate` chạy `alembic upgrade head` xong trước khi `api` và `worker` khởi động; `worker` đợi `ml-service: service_healthy`; `frontend/dist` phục vụ same-origin qua FastAPI).
   - Xác nhận `GET http://127.0.0.1:8000/ready` trả HTTP `200`, `ml-service` `/ready` trả `200`, rồi seed tài khoản demo Argon2id bên trong container `api` qua `docker compose --env-file /tmp/pii-local.env exec api python3 scripts/seed_demo_users.py --apply-db` (sử dụng `reviewer` và `demo_user`/`admin` theo `scripts/seed_demo_users.py:28-47`, hoặc bổ sung `reviewer_b` trực tiếp vào script seed). <!-- Red Team 2026-12-16: F5 -->
3. **Chạy trọn kịch bản `QA-02` E2E không mock (`SE1` + `SE2` + `SE3` + `SE4` + `CS1`):**
   - **Ca 1 (Native PDF song ngữ VI+EN):** Login tài khoản demo 1 (`reviewer`) → Upload → theo dõi job `ANALYZE` trên `Queue` tới `ANALYZED` → kiểm tra box trên Studio → Accept/Reject + vẽ 1 vùng thủ công (`FE-09`) → Lock (`FE-10`) → Trigger Export (`FE-11`) → chờ `RED-01..07` + `VER-01..06 PASS` → xác nhận trạng thái doc chuyển `REDACTED` (`dlp_verified`) → Download PDF sạch → kiểm tra `pdftotext` & `qpdf --check`. <!-- Red Team 2026-12-16: F5, F7 -->
   - **Ca 2 (Scanned PDF xoay/nghiêng):** Upload 1 PDF scan xoay từ `DATA-04` → xác nhận Queue hiển thị đúng `SCANNED` (nhờ sửa `documents.py:90` nhận `SCANNED_FLATTENED`), OCR (`OCR-03/04/07`) tạo đúng tọa độ visual trên Studio → Redact & Verify `PASS` → xác nhận pixel vùng PII đã bị xóa sạch. <!-- Red Team 2026-12-16: F14 -->
   - **Ca 3 (Mixed/Đa cột PDF):** Upload 1 PDF mixed/2 cột từ `DATA-04` → xác nhận thứ tự đọc (`OCR-06`) & hợp nhất (`OCR-09`) + hiển thị cảnh báo chất lượng trang `OCR-08` (`NEEDS_ATTENTION` + `warnings` từ migration `0003`) → Redact & Verify `PASS`. <!-- Red Team 2026-12-16: F2 -->
   - **Ca 4 (Negative / Security / Lifecycle):**
     - Kiểm tra không thể Lock khi còn đề xuất `PROPOSED` hoặc trang chưa reviewed (`#40`), và kiểm tra `PATCH /review` bị chặn `409 ANALYSIS_ALREADY_IN_PROGRESS` khi đang `PAGE_RETRY`. <!-- Red Team 2026-12-16: F8 -->
     - Login tài khoản demo 2 (`demo_user` hoặc `reviewer_b`) → xác nhận không thấy tài liệu của tài khoản 1, gọi trực tiếp API document/preview/review/export trả `403/404` và ghi `ACCESS_DENIED` (`CS1`). <!-- Red Team 2026-12-16: F5 -->
     - Quay lại tài khoản 1 xóa tài liệu (`FE-12` / `BE-11`) → xác nhận tombstone & dọn sạch file trong `originals/`, `previews/`, `exports/`. <!-- Red Team 2026-12-16: F7 -->
     - Kiểm tra `docker compose logs` và bảng `audit_logs`: `0` raw PII (kể cả tên người, địa chỉ, `original_filename` không để lọt vào logger), `0` token, `0` mật khẩu (`CS1`). <!-- Red Team 2026-12-16: F15 -->
4. **Đo tài nguyên thực tế cho `OPS-02` tương lai (`SE2`):**
   - Chạy `docker stats --no-stream` ở trạng thái nghỉ và trong lúc `worker` + `ml-service` đang xử lý đồng thời 1 PDF scan 5–10 trang; ghi nhận đỉnh RAM/CPU từng container vào báo cáo đóng sprint.
5. **Đối chiếu biên bản `CS2` & Đồng bộ quản trị (`ML1` + `CS2`):**
   - Gắn link biên bản audit CLI 13/13 `DATA-05` + 5 `DATA-04` của `CS2` (`plans/reports/261222-cs2-data05-independent-cli-audit.md`).
   - Cập nhật `plans/261101-1815-mvp-function-breakdown/function-backlog.csv` và xuất `plans/reports/261223-sprint-w07-phase2-core-mvp-closure-report.md`, mở PR chuẩn và merge `--merge`.

## Todo

- [ ] Xác nhận `0` nhánh treo trong 4 nhánh W06 và `4/4` issues `#40`, `#41`, `#45`, `#49` đã `CLOSED`.
- [ ] Khởi chạy sạch bằng env ngoài repo (`docker compose --env-file /tmp/pii-local.env down -v && ... up --build -d`), seed demo users qua `docker compose exec api`, xác nhận `migrate` xong và `/ready == 200`. <!-- Red Team 2026-12-16: F5 -->
- [ ] Pass đủ 4 ca kịch bản `QA-02` E2E không mock (Native, Scanned, Mixed/Multi-column, Security/RBAC/Delete).
- [ ] Ghi nhận đỉnh RAM `docker stats` của 4–5 container để làm căn cứ chọn VPS cho `OPS-02` sau này.
- [ ] Đồng bộ `plans/261101-1815-mvp-function-breakdown/function-backlog.csv` (ghi rõ `OPS-02: PENDING`) và xuất `plans/reports/261223-sprint-w07-phase2-core-mvp-closure-report.md`.
- [ ] Xác nhận `python3 scripts/check_secrets.py --path .` trả exit code `0` và `git status` sạch.

## Verification

```bash
# 1. Cổng CI toàn repo
ruff check .
python3 scripts/check_secrets.py --path .
docker compose config --quiet
python3 -m pytest tests/ evaluation/test_evaluation.py evaluation/test_vn_evaluation.py -v
npm --prefix frontend run test:unit && npm --prefix frontend run build
npm --prefix frontend run test:e2e -- --workers=1 && npm --prefix frontend run test:e2e:api -- --workers=1

# 2. Cổng nhánh treo & Docker Compose local (với /tmp/pii-local.env)
git branch -r --no-merged origin/main
docker compose --env-file /tmp/pii-local.env ps
curl -sf http://127.0.0.1:8000/ready
docker stats --no-stream
npm --prefix frontend run test:e2e:live
``` <!-- Red Team 2026-12-16: F5, F12 -->

## Success Criteria

- 100% kịch bản `QA-02` E2E không mock pass trên Docker Compose local (PostgreSQL 16 thật) không có lỗi `5xx`, OOM, hay rò rỉ PII trong log/PDF.
- Biên bản `CS2` + CI xác nhận **13/13 `DATA-05`** (`12/12 PASS`, `ADV-12 FAIL`) và **40/40 `DATA-04`**.
- [function-backlog.csv](file:///root/workspace/pii-masking/plans/261101-1815-mvp-function-breakdown/function-backlog.csv) phản ánh đúng 100% Phase 2 Core MVP `DONE` (ngoại trừ `OPS-02` ghi rõ `PENDING` chờ hoàn tất hết task Phase 3–4), sẵn sàng bước sang Phase 3 Hardening (`24/12` trở đi).

## Risks & Fallback

- **Rủi ro:** Khi ghép thật lần đầu trên Docker Compose local có thể lộ lỗi lệch đường dẫn storage (`pii_storage` volume mount giữa `api` và `worker`) hoặc timeout `MlServiceClient` khi `ml-service` cold-start.
- **Giảm thiểu:** Chạy thử vòng smoke test đầu tiên ngay sáng Thứ 3 (`22/12`) để có đủ 36 giờ sửa lỗi tích hợp trước giờ chốt `22:00` Thứ 4 (`23/12`).
