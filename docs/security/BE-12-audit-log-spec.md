# BE-12: Đặc Tả Audit Trail Không Chứa PII & Ranh Giới Bảo Vệ Log Ứng Dụng

- **Mã công việc:** `BE-12` (`P0`)
- **Phiên bản đặc tả:** `v1.0.1`
- **Người soạn thảo:** `SE2` — Nguyễn Đinh Phú Vinh (Backend & Infrastructure)
- **Người hiệu đính & ký duyệt (Sign-off):** `CS1` — Nguyễn Quang Anh (Security Engineering)
- **Người phối hợp:** `ML1` — Nguyễn Đăng Đạt (Machine Learning & Verification Lead)
- **Nguồn hợp đồng mã nguồn đã đối chiếu:**
  - `app/db/models.py` (`AuditLogORM`, DDL bảng `audit_logs`)
  - `app/security/audit.py` (`_FORBIDDEN_METADATA_KEYS`, `_sanitize_audit_value`, `record_audit_event`)
  - `config/logger.py` (`SECRET_PATTERNS`, `PII_LOG_PATTERNS`, `scrub_log_text`, `SafeFormatter`, `configure_global_logging`, `MANAGED_GLOBAL_LOGGERS`)
  - `app/api/routes/auth.py`, `app/api/routes/documents.py`, `app/api/routes/health.py`, `app/security/rbac.py`, `app/security/auth_db.py`
  - `app/services/review_service.py`, `app/services/export_service.py`, `app/services/retention_service.py`
  - `app/worker/runner.py`, `app/ml_service/main.py`, `app/verification/_logging.py`
  - `app/worker/stages/analyze_stage.py`, `app/worker/stages/export_stage.py` *(PR #63 `BE-06`, đã đồng bộ hợp đồng Mục 3.2)*
  - `tests/test_ops01_environment.py`, `tests/test_phase02_auth_rbac_api.py`, `tests/test_phase02_lifecycle_exports_ops.py`, `tests/test_be06_worker_pipeline_e2e.py`

---

## 1. Mục Tiêu & Nguyên Tắc Thiết Kế Zero-PII

Hệ thống tách bạch nghiêm ngặt hai lớp ghi nhận vận hành:
1. **Audit Trail bền vững (`audit_logs` trong PostgreSQL 16):** Lưu vết truy cập, xác thực, chuyển trạng thái vòng đời tài liệu, phê duyệt vùng ẩn, xuất bản, kiểm định độc lập và xóa tài liệu (`BE-11`). Bảng `audit_logs` được **giữ lại** sau khi xóa mềm (tombstone) hoặc hết hạn TTL để phục vụ điều tra an ninh, vì vậy **tuyệt đối không được chứa PII thô, mật khẩu, token phiên, hoặc `original_filename` nhạy cảm**.
2. **Log ứng dụng (`stdout` của `api`, `worker`, `ml-service`):** Được bọc toàn cục qua `configure_global_logging()` + `SafeFormatter` (`config/logger.py`) như một lớp **defense-in-depth**, không thay thế trách nhiệm tuân thủ hợp đồng Zero-PII của caller.

### Hợp đồng bắt buộc đối với mọi Caller (Zero-PII Caller Contract)
- **Chỉ ghi định danh kỹ thuật và số đo tổng hợp:** `document_id` (UUID), `job_id`, `revision_id`, `revision_no`, `report_id`, `model_version`, `verifier_version`, `page_number`, `regions_count` / `entity_count` / `region_count`, `file_size_bytes`, `attempt`, `max_attempts`, `error_code`, `reason` dạng hằng số mã lỗi, cờ boolean (`locked`, `degraded`), số đếm cấu trúc PDF (`page_count`, `xref_count`, `total_uncompressed_bytes`, `total_image_pixels`).
- **Cấm tuyệt đối truyền vào log hoặc `record_audit_event(..., metadata=...)`:** nội dung văn bản PDF/OCR, chuỗi thực thể PII đã phát hiện, họ tên người, địa chỉ, ngày sinh, `original_filename` (thường chứa tên người hoặc mã hồ sơ, ví dụ `HoSo_NguyenVanA.pdf`), mật khẩu, JWT/CSRF token, header `Cookie`/`Authorization`, chuỗi kết nối DB chứa mật khẩu.
- **Quy tắc ghi nhận ngoại lệ (`exception`):** Chỉ ghi tên lớp ngoại lệ (`type(exc).__name__`) hoặc mã lỗi hằng số; **tuyệt đối không** log `str(exc)` hay stack traceback thô ở đường xử lý tài liệu vì ngoại lệ từ parser PDF, ORM hoặc validator có thể nhúng mảnh nội dung văn bản/PII.
- **Quy tắc URL & Query String (`uvicorn.access`):** **Tuyệt đối không** đưa PII, `original_filename` hoặc token vào đường dẫn URL hay query string, vì `uvicorn.access` ghi lại request line vào `stdout`.

---

## 2. Cấu Trúc Bảng `audit_logs` & Giới Hạn Lưu Trữ

Định nghĩa tại `app/db/models.py` (`AuditLogORM`) và ghi thống nhất qua `record_audit_event()` (`app/security/audit.py:53-81`):

| Cột | Kiểu PostgreSQL 16 | Ràng buộc | Quy tắc ghi tại `record_audit_event()` |
| :--- | :--- | :--- | :--- |
| `id` | `VARCHAR(36)` | `PRIMARY KEY` | Sinh mới bằng `uuid.uuid4()` |
| `user_id` | `VARCHAR(36)` | `NULL` cho phép | UUID của người thao tác; `NULL` với sự kiện hệ thống (`worker`, `retention_ttl`, hoặc lỗi đăng nhập trước khi xác định user) |
| `action` | `VARCHAR(64)` | `NOT NULL` | Cắt tối đa `64` ký tự (`action[:64]`); dùng hằng số `UPPER_SNAKE_CASE` theo Mục 3 |
| `resource_type` | `VARCHAR(32)` | `NOT NULL` | Cắt tối đa `32` ký tự (`resource_type[:32]`): `auth`, `session`, `document`, `review_revision`, `export_artifact`, `job`, `metrics` |
| `resource_id` | `VARCHAR(36)` | `NULL` cho phép | UUID tài nguyên bị tác động (`resource_id[:36]`), `NULL` nếu chưa có tài nguyên cụ thể |
| `status` | `VARCHAR(32)` | `NOT NULL` | Cắt tối đa `32` ký tự (`status[:32]`): `SUCCESS`, `FAILED`, `DENIED`, `BLOCKED` |
| `metadata` | `JSONB` | `NULL` cho phép | Đi qua `_sanitize_audit_value()` trước khi ghi; không bao giờ chứa PII hoặc bí mật |
| `timestamp` | `TIMESTAMP WITH TIME ZONE` | `DEFAULT CURRENT_TIMESTAMP` | Ghi tường minh theo UTC (`datetime.now(timezone.utc)`) |

### Quy tắc giao dịch & lưu giữ sau Tombstone (`BE-11`)
- **Nguyên tử với thao tác nghiệp vụ (`commit=False`):** Các dịch vụ ghi nghiệp vụ (`DOCUMENT_UPLOADED`, `REVIEW_SAVED`, `REVIEW_LOCKED`, `PAGE_RETRY_REQUESTED`, `EXPORT_REQUESTED`, `DOCUMENT_DELETED`, và các chuyển trạng thái job/stage trong `app/worker/runner.py`, `app/worker/stages/`) gọi `record_audit_event(..., commit=False)` để sự kiện audit commit cùng giao dịch với thay đổi dữ liệu. Nếu giao dịch rollback, không tạo sự kiện audit giả.
- **Sự kiện ghi độc lập (`commit=True`):** Các đường dẫn trả lỗi `401`/`403`/`429` (`AUTH_LOGIN_FAILED`, `AUTH_LOGIN_BLOCKED`, `ACCESS_DENIED`) và các sự kiện ghi trực tiếp sau khi phiên/tệp đã xác thực xong (`AUTH_LOGIN_SUCCESS`, `AUTH_LOGOUT`, `EXPORT_DOWNLOADED`) gọi mặc định `commit=True` để đảm bảo vết kiểm toán được ghi ngay và không bị mất khi đường lỗi ném `ApiException`.
- **Bảo toàn sau khi xóa tài liệu (`app/services/retention_service.py`):** Khi `delete_document_tombstone()` chạy (người dùng xóa hoặc `retention_ttl`), toàn bộ bảng con chứa dữ liệu/tọa độ tài liệu bị xóa sạch và `documents.original_filename` bị ghi đè thành `"[DELETED]"`, nhưng các dòng `audit_logs` được **giữ nguyên** (không có FK `ON DELETE CASCADE` vào `documents`). Vì vậy yêu cầu Zero-PII trên `audit_logs` là bất biến bắt buộc.

---

## 3. Danh Mục Sự Kiện Audit (`action`)

### 3.1. 22 Sự kiện duy nhất đang vận hành trong `app/`

Bảng dưới đây đối chiếu trực tiếp toàn bộ **22 hằng số `action` duy nhất** đang được ghi vào `audit_logs` trên mã nguồn hiện tại:

| # | `action` | `resource_type` | `status` | `user_id` | `metadata` cho phép | Vị trí mã nguồn |
| :-: | :--- | :--- | :--- | :---: | :--- | :--- |
| 1 | `AUTH_LOGIN_SUCCESS` | `session` | `SUCCESS` | Có | `None` | `app/api/routes/auth.py` |
| 2 | `AUTH_LOGIN_FAILED` | `auth` | `FAILED` | `NULL` | `{"locked": bool}` *(bật `True` khi kích hoạt khóa theo `(username, client_ip)` hoặc ngân sách per-IP ở `app/security/auth_db.py`)* | `app/api/routes/auth.py` |
| 3 | `AUTH_LOGIN_BLOCKED` | `auth` | `BLOCKED` | `NULL` | `{"reason": "rate_limited"}` *(chặn cả per-account+IP và per-IP trước Argon2id)* | `app/api/routes/auth.py` |
| 4 | `AUTH_LOGOUT` | `session` | `SUCCESS` | Có | `None` | `app/api/routes/auth.py` |
| 5 | `ACCESS_DENIED` | `document` / `metrics` | `DENIED` | Có | `{"reason": "owner_mismatch"}` hoặc `{"reason": "admin_role_required"}` | `app/security/rbac.py`, `app/api/routes/health.py` |
| 6 | `DOCUMENT_UPLOADED` | `document` | `SUCCESS` | Có | `{"file_size_bytes": int, "job_id": str}` | `app/api/routes/documents.py` |
| 7 | `DOCUMENT_DELETED` | `document` | `SUCCESS` | Có / `NULL` *(TTL)* | `{"reason": "user_delete" \| "retention_ttl", "cancelled_jobs": int}` | `app/services/retention_service.py` |
| 8 | `DOCUMENT_INTAKE_PROMOTED` | `document` | `SUCCESS` | `NULL` | `{"job_id", "attempt", "page_count", "xref_count", "total_uncompressed_bytes", "total_image_pixels"}` | `app/worker/runner.py` |
| 9 | `DOCUMENT_INTAKE_REJECTED` | `document` | `FAILED` | `NULL` | `{"job_id", "attempt", "error_code", "page_count", "xref_count", "total_uncompressed_bytes", "total_image_pixels"}` | `app/worker/runner.py` |
| 10 | `REVIEW_SAVED` | `review_revision` | `SUCCESS` | Có | `{"document_id": str, "revision_no": int, "regions_count": int}` | `app/services/review_service.py` |
| 11 | `REVIEW_LOCKED` | `review_revision` | `SUCCESS` | Có | `{"document_id": str, "revision_no": int}` | `app/services/review_service.py` |
| 12 | `PAGE_RETRY_REQUESTED` | `document` | `SUCCESS` | Có | `{"page_number": int, "job_id": str, "revision_no": int}` | `app/services/review_service.py` |
| 13 | `EXPORT_REQUESTED` | `document` | `SUCCESS` | Có | `{"job_id": str, "revision_no": int}` | `app/services/export_service.py` |
| 14 | `EXPORT_DOWNLOADED` | `export_artifact` | `SUCCESS` | Có | `{"document_id": str, "revision_no": int}` | `app/services/export_service.py` |
| 15 | `JOB_SUCCEEDED` | `job` | `SUCCESS` | `NULL` | `{"document_id": str, "job_type": str, "attempt": int}` | `app/worker/runner.py` |
| 16 | `JOB_REQUEUED` | `job` | `FAILED` | `NULL` | `{"document_id", "job_type", "error_code", "attempt", "max_attempts", "backoff_seconds"}` | `app/worker/runner.py` |
| 17 | `JOB_FAILED_MAX_ATTEMPTS` | `job` | `FAILED` | `NULL` | `{"document_id", "job_type", "error_code", "attempt", "max_attempts"}` | `app/worker/runner.py` |
| 18 | `JOB_LEASE_REQUEUED` | `job` | `SUCCESS` | `NULL` | `{"document_id", "job_type", "attempt", "max_attempts"}` | `app/worker/runner.py` |
| 19 | `JOB_LEASE_EXPIRED` | `job` | `FAILED` | `NULL` | `{"document_id", "job_type", "attempt", "max_attempts", "error_code": "JOB_LEASE_EXPIRED_MAX_ATTEMPTS"}` | `app/worker/runner.py` |
| 20 | `JOB_STAGE_NOT_IMPLEMENTED` | `job` | `FAILED` | `NULL` | `{"document_id", "job_type", "error_code", "attempt"}` | `app/worker/runner.py` |
| 21 | `JOB_UNSUPPORTED_TYPE` | `job` | `FAILED` | `NULL` | `{"document_id", "job_type", "error_code", "attempt"}` | `app/worker/runner.py` |
| 22 | `JOB_TERMINAL_FAILED` | `job` | `FAILED` | `NULL` | `{"document_id", "job_type", "error_code", "attempt"}` | `app/worker/runner.py` |

*(Ghi chú: `ACCESS_DENIED` xuất hiện tại 2 điểm gọi khác nhau — `app/security/rbac.py` cho `document` và `app/api/routes/health.py` cho `metrics` — tính là 1 hằng số `action` duy nhất. Các sự kiện nền ở Mục 3.1 ghi `document_id` và `revision_no`; truy vết `model_version` bền vững sau khi xóa tài liệu `BE-11` được bổ sung trực tiếp trên các sự kiện pipeline `BE-06` ở Mục 3.2.)*

### 3.2. 5 Sự kiện bổ sung trong Phase 2 (`BE-06` Worker Pipeline — PR #63)

Đã đồng bộ 1:1 với `app/worker/stages/analyze_stage.py`, `app/worker/stages/export_stage.py` và kiểm thử `tests/test_be06_worker_pipeline_e2e.py` (không thuộc 22 action nền ở Mục 3.1):

| # | `action` (`BE-06`) | `resource_type` | `status` | `user_id` | `metadata` cho phép (Zero-PII) | Vị trí mã nguồn |
| :-: | :--- | :--- | :--- | :---: | :--- | :--- |
| 1 | `ANALYZE_COMPLETED` | `document` | `SUCCESS` | `NULL` | `{"job_id", "attempt", "page_count", "entity_count", "region_count", "revision_no", "model_version", "degraded"}` | `app/worker/stages/analyze_stage.py` |
| 2 | `PAGE_RETRY_COMPLETED` | `document` | `SUCCESS` | `NULL` | `{"job_id", "attempt", "page_number", "revision_no", "entity_count", "region_count", "model_version", "degraded"}` | `app/worker/stages/analyze_stage.py` |
| 3 | `EXPORT_PUBLISHED` | `export_artifact` | `SUCCESS` | `NULL` | `{"document_id", "revision_id", "revision_no", "report_id", "job_id", "file_size_bytes", "model_version", "verifier_version", "overall_status": "PASS"}` | `app/worker/stages/export_stage.py` |
| 4 | `VERIFICATION_FAILED` | `document` | `FAILED` | `NULL` | `{"job_id", "attempt", "revision_id", "revision_no", "report_id", "model_version", "verifier_version", "overall_status": "FAIL", "total_leak_count", "failed_checks": list[str]}` | `app/worker/stages/export_stage.py` |
| 5 | `VERIFICATION_INCONCLUSIVE` | `document` | `FAILED` | `NULL` | `{"job_id", "attempt", "revision_id", "revision_no", "report_id", "model_version", "verifier_version", "overall_status": "INCONCLUSIVE", "total_leak_count", "failed_checks": list[str]}` | `app/worker/stages/export_stage.py` |

**Ghi chú đồng bộ hợp đồng & truy vết `model_version` (`BE-12`):**
- **Truy vết `document/revision/model IDs` sau tombstone (`BE-11`):** Vì `delete_document_tombstone()` xóa sạch bảng `review_revisions` và `verification_reports`, cả 5 sự kiện `BE-06` đều lưu tường minh `model_version` (từ phản hồi ML ở `ANALYZE`/`PAGE_RETRY` và từ snapshot `LOCKED` ở `EXPORT`) cùng `verifier_version` & `report_id` ở đường xuất/kiểm định vào `audit_logs.metadata`.
- **Không dùng action `EXPORT_FAILED` riêng:** Khi cổng kiểm định trả `FAIL`/`INCONCLUSIVE`, `export_stage.py` phát cặp `VERIFICATION_FAILED` / `VERIFICATION_INCONCLUSIVE` (`resource_type="document"`) kèm `JOB_TERMINAL_FAILED` (`resource_type="job"`, dòng #22 Mục 3.1). Các lỗi terminal khác trước cổng kiểm định (`EXPORT_SUPERSEDED`, `REDACTION_REJECTED`, `PDF_CORRUPTED`, ...) được `WorkerRunner` ghi bằng `JOB_TERMINAL_FAILED` với `error_code` tương ứng. Các đường hoàn tất (`ANALYZE_COMPLETED`, `PAGE_RETRY_COMPLETED`, `EXPORT_PUBLISHED`) ghép cặp với `JOB_SUCCEEDED` (dòng #15 Mục 3.1).
- **Nhất quán `resource_type`:** `EXPORT_PUBLISHED` dùng `resource_type="export_artifact"` (trùng khớp với `EXPORT_DOWNLOADED` tại `app/services/export_service.py:616-624`).
- **Zero-PII trên sự kiện kiểm định:** `VERIFICATION_FAILED` và `VERIFICATION_INCONCLUSIVE` **tuyệt đối không** ghi nội dung văn bản bị rò rỉ (`snippet`/`raw_text`), chỉ ghi mã kiểm tra thất bại (`failed_checks`, ví dụ `["VER-01", "VER-06"]`), `total_leak_count`, `report_id`, `model_version`, `verifier_version`.

---

## 4. Cơ Chế Làm Sạch Metadata Audit (`app/security/audit.py`)

Hàm `_sanitize_audit_value()` (`app/security/audit.py:32-50`) áp dụng tự động cho mọi lời gọi `record_audit_event()`:

1. **12 khóa cấm tuyệt đối (`_FORBIDDEN_METADATA_KEYS`, `app/security/audit.py:14-29`):** Mọi khóa dictionary trùng (không phân biệt hoa/thường sau `.strip().lower()`) với 1 trong 12 khóa sau bị **loại bỏ hoàn toàn** khỏi `metadata`:
   - Nhóm bí mật & xác thực (8 khóa): `password`, `password_hash`, `token`, `access_token`, `csrf_token`, `cookie`, `authorization`, `secret`
   - Nhóm dữ liệu tài liệu & PII (4 khóa): `raw_text`, `pii`, `original_filename`, `filename`
   - *Lưu ý cơ chế so khớp:* `_FORBIDDEN_METADATA_KEYS` chỉ so khớp **chính xác tên khóa (exact-key match)**; các tên khóa nằm ngoài tập 12 khóa trên (ví dụ `snippet`, `ocr_text`, `file_name`, `refresh_token`) **không** bị loại bỏ tự động theo tên khóa mà chỉ đi qua lớp lọc regex giá trị `scrub_log_text(..., scrub_pii=True)`. Do đó caller bắt buộc chỉ đưa vào metadata các khóa kỹ thuật nằm trong hợp đồng Mục 3.
2. **Giới hạn đệ quy & kích thước:**
   - Độ sâu tối đa `depth <= 4` (vượt quá thay bằng `"[TRUNCATED]"`)
   - Tên khóa dictionary cắt tối đa `64` ký tự
   - Chuỗi giá trị đi qua `scrub_log_text(value, scrub_pii=True)[:500]`
   - Mảng/tuple giữ tối đa `50` phần tử đầu tiên
   - Kiểu cơ bản (`None`, `bool`, `int`, `float`) giữ nguyên; kiểu lạ chuyển sang chuỗi rồi `scrub_log_text(..., scrub_pii=True)[:500]`.

---

## 5. Phạm Vi Defense-in-Depth & Giới Hạn Của `SafeFormatter` (`config/logger.py`)

Toàn bộ logger ứng dụng và các logger thư viện ngoài (`uvicorn`, `uvicorn.access`, `uvicorn.error`, `sqlalchemy`, `sqlalchemy.engine`, `sqlalchemy.engine.Engine`, `httpx`, `httpcore` — `MANAGED_GLOBAL_LOGGERS` tại `config/logger.py:15-24`) đều được bọc qua `SafeFormatter` khi khởi động (`configure_global_logging()`).

### 5.1. Những gì `scrub_log_text()` tự động che

- **Bí mật & thông tin xác thực (`SECRET_PATTERNS`, `config/logger.py:32-151`):**
  - `Bearer <token>` → `[REDACTED_TOKEN]`
  - Header `Authorization` (HTTP line, ASGI bytes-tuple, dict/JSON) → `[REDACTED_AUTH]`
  - Header `Cookie` / `Set-Cookie` (HTTP line, ASGI bytes-tuple, dict/JSON) → `[REDACTED_COOKIE]`
  - Header API key (`x-api-key`, `api_key`, ...) và cặp `key=value` cho các tên khóa nhạy cảm (`password`, `secret`, `jwt_secret_key`, `ml_service_token`, ...) → `[REDACTED_SECRET]`
  - Mật khẩu trong URL CSDL (`postgresql://`, `postgresql+psycopg://`, `mysql://`, `redis://`, `mongodb://`) → `[REDACTED_DB_PASS]`
  - Tham số bí mật trên querystring (`?pass=...`, `&token=...`) → `[REDACTED_SECRET]`
  - Hugging Face token (`hf_*`) → `[REDACTED_HF_TOKEN]`
  - JWT (`eyJ...`) → `[REDACTED_JWT]`
  - Khối khóa bí mật PEM (`-----BEGIN ... PRIVATE KEY-----`) → `[REDACTED_PRIVATE_KEY]`
- **6 mẫu regex PII (`PII_LOG_PATTERNS`, `config/logger.py:154-179`):**
  1. Số thẻ tín dụng **16 chữ số** dạng `4×4` (`\b(?:\d{4}[-\s]?){3}\d{4}\b`, `config/logger.py:156`) → `[REDACTED_CARD]`
  2. CCCD Việt Nam 12 chữ số (`\b\d{12}\b`) → `[REDACTED_CCCD]`
  3. US SSN / ITIN (`XXX-XX-XXXX`) → `[REDACTED_US_TIN]`
  4. Số hộ chiếu Mỹ đi kèm ngữ cảnh `passport` → `[REDACTED_PASSPORT]`
  5. Địa chỉ email → `[REDACTED_EMAIL]`
  6. SĐT di động Việt Nam (`+84`/`0` đầu `3/5/7/8/9`) → `[REDACTED_PHONE]`

### 5.2. Giới hạn bắt buộc phải biết (Vì sao `SafeFormatter` CHỈ là Defense-in-Depth)

`SafeFormatter` / `scrub_log_text()` **KHÔNG** chạy mô hình NER và **KHÔNG** thể tự động che các dạng PII phi cấu trúc hoặc nằm ngoài 6 regex trên:
- **Họ tên cá nhân (`PERSON`)**: ví dụ `"Nguyễn Văn An"` hoặc `"Alice Smith"` sẽ đi nguyên văn ra log nếu caller vô tình ghi vào thông điệp.
- **Địa chỉ cư trú (`ADDRESS`)**: tên đường, số nhà, phường/xã, tỉnh/thành phố không có regex cố định.
- **Số thẻ tín dụng/ghi nợ khác độ dài `16` hoặc không theo nhóm `4×4`**: thẻ `13–15` chữ số (ví dụ Amex `15` chữ số) và `17–19` chữ số không khớp regex `\b(?:\d{4}[-\s]?){3}\d{4}\b` tại `config/logger.py:156`.
- **Ngày sinh (`DATE`)** và các định danh không khớp 6 mẫu trên (CMND 9 số, mã số thuế, số tài khoản ngân hàng, biển số xe, SĐT bàn cố định/quốc tế ngoài mẫu VN).
- **Tên tệp gốc (`original_filename`)**: ví dụ `HopDong_TranThiB_1992.pdf` không khớp 6 regex PII nên sẽ rò rỉ nếu ghi vào log hoặc metadata dưới khóa khác không nằm trong 12 khóa cấm.

**Hệ quả kiểm soát:**
1. Caller **không bao giờ** dựa vào `SafeFormatter` để lọc PII văn bản; mọi log và `record_audit_event` phải tuân thủ hợp đồng Zero-PII (chỉ dùng ID, số đếm, mã lỗi, `model_version`).
2. Khi bắt ngoại lệ ở các tầng xử lý PDF/OCR/ML/API, chỉ log `type(exc).__name__` và mã lỗi kỹ thuật — **không** log `str(exc)` hay traceback thô có thể mang mảnh văn bản tài liệu; đồng thời **không** truyền PII hoặc `original_filename` vào URL/query string (tránh rò qua `uvicorn.access`).
3. Mọi thông điệp lỗi công khai hoặc trường `jobs.error_message` trả ra API (`app/api/routes/documents.py`, `app/main.py`, `app/worker/runner.py`) phải đi qua `scrub_log_text(..., scrub_pii=True)` đồng thời chỉ mang mã lỗi/mô tả kỹ thuật ngắn gọn không nội suy dữ liệu người dùng.
4. Trong `app/ml_service/main.py`, đường dẫn tuyệt đối trên host còn được lọc thêm bằng `_ABS_PATH_RE` (`[REDACTED_PATH]`) và phản hồi `/v1/detect` chỉ trả về offset ký tự (0 chuỗi PII).
5. Trong `app/verification/_logging.py`, `suppress_parser_logs()` chặn toàn bộ log của `pdfminer`, `pdfplumber`, `pikepdf` trong suốt quá trình kiểm định độc lập để parser bên thứ ba không in mảnh văn bản PDF ra `stdout`/`stderr`.

---

## 6. Kiểm Thử Xác Minh (`BE-12`)

Các kiểm thử tự động hiện có xác minh hợp đồng bảo mật log và audit trail:

```bash
# 1. Xác minh tài liệu bảo mật không chứa bí mật
python3 scripts/check_secrets.py --path docs/security

# 2. Kiểm tra SafeFormatter, scrub_log_text (SECRET_PATTERNS & 6 PII_LOG_PATTERNS) và global loggers
python3 -m pytest tests/test_ops01_environment.py -v

# 3. Kiểm tra audit trail cho RBAC (ACCESS_DENIED), Auth (AUTH_*), CSRF và ApiErrorResponse không rò PII
python3 -m pytest tests/test_phase02_auth_rbac_api.py -k "audit or rbac or csrf or validation" -v

# 4. Kiểm tra làm sạch jobs.error_message trên /jobs & /documents và bảo toàn audit_logs sau tombstone delete
python3 -m pytest tests/test_phase02_lifecycle_exports_ops.py -k "tombstone or scrubbing" -v

# 5. Kiểm tra cô lập log ở ML service và verification parsers (pdfminer/pdfplumber/pikepdf)
python3 -m pytest tests/test_ml_serving_layer.py -k "logs" -v
python3 -m pytest tests/test_verification_ver01_ver03.py -k "log" -v
```

---

## 7. Checklist Hiệu Đính & Ký Duyệt Cho `CS1` (`@nguyen-quang-anh205`)

Để hoàn tất phê duyệt cổng `BE-12` (Phase 7), `CS1` kiểm tra 5 mục sau trước khi bấm **Approve** trên PR:
1. [ ] Đối chiếu đủ **22 hằng số `action`** ở Mục 3.1 khớp với các lời gọi `record_audit_event()` thực tế trong `app/`.
2. [ ] Xác nhận danh mục **5 sự kiện `BE-06`** ở Mục 3.2 (`ANALYZE_COMPLETED`, `PAGE_RETRY_COMPLETED`, `EXPORT_PUBLISHED` với `resource_type="export_artifact"`, `VERIFICATION_FAILED`, `VERIFICATION_INCONCLUSIVE`) khớp 1:1 với PR #63, bảo toàn `model_version` sau tombstone và không ghi `raw_text`/`snippet`.
3. [ ] Xác nhận **12 khóa cấm** trong `_FORBIDDEN_METADATA_KEYS` (`app/security/audit.py:14-29`) đầy đủ (hoặc đề xuất bổ sung khóa nếu cần trước `BE-06`).
4. [ ] Xác nhận ranh giới defense-in-depth của `SafeFormatter` (6 mẫu regex PII, không che tên người/địa chỉ/`original_filename`) tại Mục 5.2 đã rõ ràng cho toàn đội.
5. [ ] Xác nhận danh sách lệnh kiểm thử tại Mục 6 và kế hoạch kiểm tra bảng `audit_logs` + `docker compose logs` trong phiên `QA-02` (Phase 8).
