# QA-01: Ma Trận Nghiệm Thu, Ngưỡng Chất Lượng, Giới Hạn Hệ Thống & Security Gates

- **Mã công việc:** `QA-01` (`P1`)
- **Chủ trì (Owner):** `CS1` — Nguyễn Quang Anh (Security Engineering)
- **Người nghiệm thu (Reviewer):** `ML1` — Nguyễn Đăng Đạt (Machine Learning Lead)
- **Người phối hợp:** `CS2` (Hoàng Thị Kiều Ly), `SE2` (Nguyễn Đinh Phú Vinh), `SE4` (Dương Minh Đức)
- **Tài liệu liên quan:**
  - `docs/security/CORE-01-pii-policy.md`
  - `docs/system-architecture.md`
  - `plans/261101-1815-mvp-function-breakdown/function-backlog.csv` (75 work packages)
  - `config/system_config.py`, `app/contracts/api.py`, `app/worker/intake_validator.py`, `docker-compose.yml`
  - `evaluation/run_vn_benchmark.py`, `evaluation/run_benchmark.py`, `plans/reports/ml-07-pii-evaluation-report.md`, `plans/reports/vn-pii-finetune-comparison-report.md`

---

## 1. Ngưỡng Chất Lượng Phát Hiện PII & OCR (ML / Extraction / Geometry Gates)

### 1.1. Ngưỡng Phát Hiện PII Tiếng Việt (`19 nhãn OpenPII` & Cổng riêng cho `PERSON`)
Các ngưỡng tổng được khóa tại `evaluation/run_vn_benchmark.py:LOCKED_VN_QUALITY_GATES` trước khi đánh giá tập test cuối cùng; **cổng `QA-01` bổ sung thêm gate bắt buộc cho nhóm `PERSON` (`GIVENNAME + SURNAME`)** để tránh các nhãn dễ có rules (`EMAIL`, `PHONE`, `DATE`, `TAXNUM`) che lấp sai số tên người:

| Chỉ số | Ngưỡng bắt buộc (`Gate`) | Kết quả `spacy_vn_19_ner + Rules` (`lightweight_cpu`) | Kết quả `opf_vn_19 + Rules` (`opf_high_ram`) | Nguồn đối chứng |
| :--- | :---: | :---: | :---: | :--- |
| **Overall 19-label Exact Micro F1** | **>= 75,00%** (`0.75`) | `84,88%` (`vn_test_600`, `n=4758`) / `91,26%` (`vn_holdout_75`, `n=900`) | `89,73%` (`vn_test_600`) / `89,99%` (`vn_holdout_75`) | `vn-pii-finetune-comparison-report.md` |
| **Overall 19-label Overlap Micro F1** | **>= 82,00%** (`0.82`) | `93,71%` (`vn_test_600`) / `97,50%` (`vn_holdout_75`) | `95,54%` (`vn_test_600`) / `97,57%` (`vn_holdout_75`) | `vn-pii-finetune-comparison-report.md` |
| **PII Character Recall Coverage** | **>= 85,00%** (`0.85`) | `98,03%` (`vn_test_600`) / `97,28%` (`vn_holdout_75`) | `98,67%` (`vn_test_600`) / `97,57%` (`vn_holdout_75`) | `vn-pii-finetune-comparison-report.md` |
| **`PERSON` Per-Group Char Recall (`GIVENNAME` / `SURNAME`)** *(bổ sung QA-01)* | **>= 90,00%** (`char_recall_any_mask`) | `vn_test_600`: **`94,73%`** / **`93,17%`**<br/>`vn_holdout_75`: **`97,58%`** / **`97,75%`** (`PASS`) | `vn_test_600`: **`93,55%`** / **`97,16%`**<br/>`vn_holdout_75`: **`79,33%`** (`MISS < 90%`) / **`95,05%`** | `evaluation/results/vn_benchmark_results.json` |
| **Over-Masking Rate trên Non-PII** | **<= 5,00%** (`0.05`) | `0,52%` (`vn_test_600`) / `0,23%` (`vn_holdout_75`) | `0,43%` (`vn_test_600`) / `0,31%` (`vn_holdout_75`) | `vn-pii-finetune-comparison-report.md` |
| **False Positive Spans trên 15 tài liệu 0-PII** | **<= 2 spans** | `0` spans | `0` spans | `vn-pii-finetune-comparison-report.md` |

> **Giải thích kỹ thuật & giới hạn công bố (`ML-07`, `R1`, `M2`):**
> - **Vì sao `GIVENNAME`/`SURNAME` Exact F1 tách lẻ thấp nhưng vẫn che đúng `PERSON`:** Trên `vn_test_600`, `spacy_vn_19_ner + Rules` có Exact F1 tách lẻ cho `GIVENNAME` (`n=589`) là `49,27%` (Model-only `49,23%`) và `SURNAME` (`n=466`) là `45,59%` (Model-only `45,53%`), còn `opf_vn_19 + Rules` là `68,99%` / `68,75%`. Nguyên nhân chính là model gộp hoặc tách ranh giới giữa `"Họ"` (`SURNAME`) và `"Tên đệm + Tên"` (`GIVENNAME`), trong khi ở tầng sản phẩm cả 2 đều quy về 1 nhóm `CanonicalGroup.PERSON` để che. Do đó **chỉ số kiểm định chính cho `PERSON` là `char_recall_any_mask >= 90%`** (và khuyến nghị bổ sung vào `LOCKED_VN_QUALITY_GATES` của `run_vn_benchmark.py` trước `QA-07`), thay vì đánh giá sai rằng `spacy_vn_19_ner` bỏ sót ~50% tên riêng; trên thực tế trên `vn_holdout_75` (`n=60/nhãn`), `spacy_vn_19_ner` đạt `97,58%`/`97,75%` Char Recall — cao hơn `opf_vn_19` (`79,33%` cho `GIVENNAME`).
> - **Yêu cầu support thống kê:** Chỉ các benchmark có support đủ lớn mới dùng cho per-label gate (`vn_test_600`: min support `102`; `vn_holdout_75`: min `20`; `business_holdout_60`: min `61`; `gravitee_test_240`: min `10`, kèm CI95% Wilson trong JSON kết quả). Bộ **`DATA-04`** (`40` tài liệu, `308` entities trên `25` nhãn) có các nhãn hiếm (`EMAIL_ADDRESS: 1`, `DATE: 2`, `TELEPHONENUM: 2`, `US_SSN: 2`, `PHONE_NUMBER: 2`) chỉ dùng kiểm định tích hợp PDF/OCR/geometry, **không** dùng kết luận F1 per-label.
> - **Bắt buộc trước `QA-07`:** Bổ sung benchmark trên đầu ra OCR (`OCR-09`) và trên tài liệu trộn ngôn ngữ VI+EN (`mixed`).

### 1.2. Ngưỡng Phát Hiện PII Tiếng Anh (`6 nhóm MVP bắt buộc` & `25 nhãn Gravitee`)
Căn cứ `plans/reports/ml-07-pii-evaluation-report.md` và `evaluation/results/benchmark_results.json`, tách rõ **Gate bắt buộc cho MVP (`Overlap / Harmonized / Char Recall`)** và **Chỉ số tham chiếu (`Exact Span`)** để tránh nhầm lẫn metric:

| Tập đánh giá | Chỉ số | Gate Bắt Buộc MVP | Chỉ Số Tham Chiếu (`Exact Span`) | Kết quả `Full Hybrid` hiện có | Ghi chú kiểm định |
| :--- | :--- | :---: | :---: | :---: | :--- |
| **`business_holdout_60`** (`457` spans, 6 nhóm Required, min `n=61`) | **Per-Label Recall** | **Overlap / Harmonized >= 95,00%**<br/>*(+ Char Recall >= 95%)* | Exact Recall >= 95,00% *(Mục tiêu hậu MVP)* | `6/6` đạt MVP (`96,72% – 100,00%` Overlap; `PERSON` Char Recall `98,51%`) | **`PERSON` (`n=94`) chỉ đạt `93,12%` Exact F1 (`93,62%` Exact Recall — `MISS` exact 95%)** nhưng đạt **`98,41%` Overlap F1 (`98,94%` Recall)**. |
| **`business_holdout_60`** | **Per-Label Precision** | **Overlap / Harmonized >= 90,00%** | Exact Precision >= 90,00% | `6/6` đạt cả MVP lẫn Exact (`92,63% – 100,00%` Exact P; `97,89% – 100,00%` Overlap P) | `Full Hybrid` đạt Micro Exact F1 `97,58%`, Overlap F1 `99,12%`, Char Recall `98,86%`. |
| **`business_holdout_60`** | **Over-Masking Rate trên Non-PII** | **<= 1,00%** (`Hybrid/OPF`) / **<= 11,00%** (`Presidio CPU`) | — | `0,37%` (`Full Hybrid`) / `10,12%` (`Presidio + Rules`) | Cổng runtime production cấm dùng benchmark shortcuts trong `evaluation/hybrid_rules.py`. |
| **`gravitee_test_240`** (`240` docs, 25 nhãn, min `n=10`) | **Required-6 F1** | **>= 70,00%** (Overlap / Harmonized) | — (`62,53%` Exact) | `71,54%` Overlap / `76,01%` Harm / `62,53%` Exact | Đạt `67,68%` All-25 Exact F1 (`25/25` nhãn có `F1 > 0`). |

- **Thực thi chống data leakage (`DATA-03`, `ML-06`):** Ngưỡng `HybridThresholds` (`app/ml_service/hybrid.py`) chỉ được tune trên `dev`. Mức code đã khóa tự động trong `compare_ml_rules_hybrid()` (`app/ml_service/hybrid.py:371`, từ chối file chứa `test`/`holdout`, được kiểm bằng `tests/test_ml06_hybrid.py:150`); khuyến nghị bổ sung check CI trên các commit sửa `HybridThresholds` để bảo đảm kèm bằng chứng chạy trên `dev`.

### 1.3. Ngưỡng Phân Loại Trang, OCR, ToUnicode Fallback & End-to-End OCR+ML
| Tiêu chí | Ngưỡng bắt buộc | Tài liệu / Code đối chiếu |
| :--- | :--- | :--- |
| **Phân loại 3 luồng (`OCR-01`)** | **100%** đúng (`NATIVE`, `SCANNED_FLATTENED`, `MIXED`) trên `40/40` PDF `DATA-04`; mọi trang có `type == 3` hoặc `opacity <= 0` bắt buộc gắn `has_untrusted_ocr_layer = True`. | `app/ocr/classifier.py`, `tests/test_ocr01_classifier.py` |
| **Bẫy `ToUnicode` CMap hỏng / Native text lỗi (`OCR-08`, `R3`)** | Nếu trang phân loại `NATIVE`/`MIXED` có `EMPTY_NATIVE_TEXT` dù trang có hình/vector, hoặc tỷ lệ ký tự thay thế/rác (`\ufffd`, control/non-printable) vượt ngưỡng bất thường (`GARBLED_TEXT` / `LOW_NATIVE_CONFIDENCE`): **bắt buộc kích hoạt OCR fallback** và gắn `PageQuality.NEEDS_ATTENTION`; **cấm tự động kết luận `0-PII`**. | `app/ocr/classifier.py`, kế hoạch `OCR-08` (`PR 2` Sprint W07 `#54`) |
| **Sai số hình học PDF (`CORE-02`, `OCR-07`)** | Sai số round-trip tọa độ `<= 1,5 pt` (tại 72 pt/inch) qua đủ góc xoay `0°/90°/180°/270°`, `CropBox` lệch gốc và deskew OpenCV. | `docs/architecture/core-02-document-ir-and-geometry.md`, `tests/test_phase01_contracts.py` |
| **Khớp nhãn & Unicode (`DATA-02`)** | **100%** text chuẩn hóa `NFC`; `0` lỗi lệch `text[start:end] == value`; `0` trùng lặp SHA-256 giữa `train`/`dev`/`test`. | `engine/data/normalizer.py`, `engine/data/splitter.py` |
| **CER OCR tiếng Việt trên bản scan (`OCR-04`)** | **Gate cứng `CER <= 5,00%`** trên các mẫu scan VI của `DATA-04` (nếu `CER > 5%` lúc kiểm định → `FAIL` cổng OCR và bắt buộc kích hoạt phương án thay thế Tesseract bằng `RapidOCR + 908-class VI recognizer`). | `plans/261126-0104-.../phase-03-ocr-routing-and-bilingual-ml-service.md` |
| **End-to-End `OCR -> ML -> Region` PII Char Recall (`ML-07 + OCR-09`, `R2`)** | Bắt buộc đo và khóa ngưỡng số (mục tiêu **Char Recall tổng thể >= 85%**, không tụt quá giới hạn trên `DATA-04` `scanned` + `mixed` và tài liệu trộn VI+EN) sau khi merge `OCR-09` trước khi mở cổng `QA-07`. | Đang chờ merge `OCR-06/08/09` (`#54`) & báo cáo `ML-07` OCR eval |
| **Tài liệu trộn ngôn ngữ `VI + EN` (`M3`)** | `PiiInferenceEngine` hỗ trợ định tuyến `'mixed'` (đã có unit/API test trong `tests/test_ml03_en_ner.py:269, 594`); bắt buộc bổ sung mẫu kiểm định định lượng VI+EN trộn chung trước `QA-07`. | `app/ml_service/inference.py:172-260`, `tests/test_ml03_en_ner.py` |

---

## 2. Giới Hạn Đầu Vào PDF, Tài Nguyên & Thời Gian Xử Lý (`OPS-01`, `OPS-03`, `BE-04`)

Các thông số sau được khóa theo `config/system_config.py`, `app/main.py`, `app/contracts/api.py`, `app/worker/intake_validator.py`, `app/worker/sandbox.py` và `docker-compose.yml`:

### 2.1. Giới hạn Đầu vào HTTP & Tài liệu PDF
| Tham số | Giá trị khóa MVP (`Qualified Envelope`) | Biên hợp lệ trong `SystemConfig` | Hành vi khi vi phạm |
| :--- | :---: | :---: | :--- |
| **MIME type & Magic bytes** | `application/pdf`, `%PDF-` | Cố định | Từ chối `400`/`422`, không lưu vào `storage/private`. |
| **`MAX_FILE_SIZE_MB`** | **`25 MB`** | `1 – 100 MB` | `RequestBodyLimitMiddleware` chặn trước khi spool multipart (`413 PAYLOAD_TOO_LARGE`, cộng `1 MiB` multipart framing overhead → tối đa `26 MiB`). |
| **Non-upload API JSON body limit** | **`4 MiB`** (`_DEFAULT_API_BODY_LIMIT_BYTES`) | Cố định | Trả `413 PAYLOAD_TOO_LARGE`. |
| **`MAX_PDF_PAGES`** | **`100 trang`** | `1 – 500 trang` | Từ chối tại intake (`PDF_LIMIT_EXCEEDED`); PDF `0` trang bị từ chối (`PDF_CORRUPTED`). |
| **Review payload caps** | `5.000` regions / `256` rects per region / `10.000` total rects / **`500` reviewed pages** | Khớp trần trên `MAX_PDF_PAGES <= 500` (`app/contracts/api.py:30`) | Từ chối `422 VALIDATION_ERROR`. |

> **Khóa tương thích Cấu hình vs Hardware Envelope (`R5`, `M1`):**
> - Dù `config/system_config.py:294-298` cho phép biên cấu hình `MAX_FILE_SIZE_MB` tới `100 MB` và `MAX_PDF_PAGES` tới `500` trang (và `MAX_REVIEWED_PAGES = 500` khớp trần trên này), phần cứng mục tiêu của MVP (`2 CPU / 4096 MB RAM` và `JOB_TIMEOUT_SECONDS = 300s`) **chỉ được bảo hành vận hành ở mức `<= 25 MB` và `<= 100 trang`**. Nâng cấu hình vượt `25 MB / 100 trang` mà không tăng RAM/timeout và chạy `QA-06` kiểm chứng được xem là **out-of-envelope** (rủi ro OOM/timeout).

### 2.2. Giới hạn Chống PDF Bomb & Cấu trúc Không Hỗ Trợ (`app/worker/intake_validator.py`, `RED`, `VER`)
| Tham số | Giá trị khóa (`Default`) | Mã lỗi khi vượt ngưỡng / vi phạm |
| :--- | :---: | :--- |
| **PDF mã hóa / khóa quyền (`/Encrypt`)** | Cấm tuyệt đối cả **user-password** lẫn **owner-password** (`doc.is_encrypted or doc.needs_pass or _has_trailer_encrypt`) *(M8: fail-closed; UI/thông báo cần phân biệt rõ file bị khóa quyền với file hỏng)* | `PDF_ENCRYPTED` (không hỗ trợ bẻ khóa/gỡ DRM). |
| **Số xref objects tối đa (`DEFAULT_MAX_XREF_OBJECTS`)** | **`50.000` objects** | `PDF_BOMB_DETECTED` / `PDF_LIMIT_EXCEEDED`. |
| **Tổng dung lượng giải nén tối đa (`DEFAULT_MAX_UNCOMPRESSED_MB`)** | **`256 MB`** | `PDF_BOMB_DETECTED`. |
| **Kích thước giải nén 1 stream đơn (`DEFAULT_MAX_STREAM_INFLATION_MB`)** | **`10 MB`** | `PDF_BOMB_DETECTED`. |
| **Tỷ lệ giải nén Flate (`DEFAULT_MAX_INFLATION_RATIO`)** | **`100.0×`** | `PDF_BOMB_DETECTED`. |
| **Số pixel tối đa / 1 ảnh nhúng (`DEFAULT_MAX_IMAGE_PIXELS`)** | **`50.000.000 px`** | `PDF_LIMIT_EXCEEDED` / `PDF_BOMB_DETECTED`. |
| **Tổng pixel ảnh toàn tài liệu (`DEFAULT_MAX_TOTAL_IMAGE_PIXELS`)** | **`200.000.000 px`** | `PDF_LIMIT_EXCEEDED` / `PDF_BOMB_DETECTED`. |
| **Compression filter & Chained filter** | Cấm `LZWDecode`, `RunLengthDecode`, indirect `/Filter`; mọi stream `len(filters) > 1` đang bị chặn fail-closed *(cần xử lý Issue `#59` cho cặp `/ASCII85Decode + /FlateDecode` hợp lệ với bounded decoding mà không mở kẽ hở double-Flate)*. | `PDF_CORRUPTED` / `PDF_BOMB_DETECTED` / `UNSUPPORTED_PDF_STRUCTURE`. |
| **Độ sâu Form XObject lồng nhau (`RED-04`, `VER-03`)** | **`<= 10` tầng** (`depth <= 10`) | `UNSUPPORTED_PDF_STRUCTURE` (fail-closed). |
| **OCG động / OCMD không xử lý an toàn (`RED-05`)** | Fail-closed nếu không strip sạch | `UNSUPPORTED_OCG_STRUCTURE`. |

### 2.3. Giới hạn Timeout, Concurrency, Lưu trữ & Container (`docker-compose.yml`)
| Tham số / Service | Giá trị khóa (`MVP`) | Ghi chú vận hành |
| :--- | :---: | :--- |
| **`JOB_TIMEOUT_SECONDS`** | **`300 giây`** (5 phút / job) | Quá thời gian sandbox kill cả process group (`SUBPROCESS_TIMEOUT`), retry tối đa `max_attempts = 3`. |
| **Per-page OCR Timeout (`TesseractOcrEngine`, `M11`)** | Mặc định code: **`30,0 giây` / trang** (nhánh `SE3`: `tesseract_engine.py:218`) | Chú ý `100` trang scan cần ngân sách trung bình `<= 3s/trang` nếu chạy tuần tự trong `300s/job` — **`QA-06`** bắt buộc đo throughput thực tế `vie+eng` tại 300 DPI để chốt per-page budget chính thức. |
| **`WORKER_CONCURRENCY`** | **`2`** | `OMP_THREAD_LIMIT=1`; giới hạn capture stdout/stderr subprocess `_MAX_CAPTURED_STREAM_BYTES = 2 MiB`. |
| **`ML_MAX_CONCURRENCY`** | **`2`** (`1` với `opf_high_ram`) | Giới hạn bằng `asyncio.Semaphore` trong `ml-service`. |
| **`ACCESS_TOKEN_EXPIRE_MINUTES`** | **`60 phút`** | Session JWT cookie có `jti` lưu DB để thu hồi tức thời khi logout. |
| **`RETENTION_DAYS`** | **`7 ngày`** (`1 – 365 ngày`) | Quét xóa tự động theo TTL (`BE-11`, `OPS-05`). |
| **Container `postgres` (PostgreSQL 16)** | `1.0 CPU` / `1024 MB RAM` | Mạng `backend_internal` (`internal: true`). |
| **Container `api` (FastAPI + React SPA)** | `2.0 CPU` / `4096 MB RAM` | Read-only rootfs, `/tmp` tmpfs `512m` (`noexec,nosuid`), `cap_drop: ALL`, `no-new-privileges: true`, **cấm PyMuPDF**. |
| **Container `worker` (OCR + RED + VER)** | `2.0 CPU` / `4096 MB RAM` | Chỉ gắn `backend_internal` (**zero internet egress**), read-only rootfs, `cap_drop: ALL`, env được scrub sạch secrets. |
| **Container `ml-service` (`lightweight_cpu`)** | `2.0 CPU` / `2048 MB RAM` | Chỉ gắn `backend_internal`, Bearer token `ML_SERVICE_TOKEN` (>=32 ký tự non-default ở prod). Override `docker-compose.opf.yml`: `4.0 CPU` / `12288 MB RAM`. |

---

## 3. Tiêu Chí Security Gates Bắt Buộc (Mandatory Release Gates)

Hệ thống chỉ được phép mở khóa phát hành (`QA-07`) khi **100% các cổng `SG-01` đến `SG-06` dưới đây đạt PASS** (fail-closed):

| Gate ID | Tên cổng bảo mật | Điều kiện PASS bắt buộc | Điều kiện FAIL / Chặn phát hành |
| :---: | :--- | :--- | :--- |
| **`SG-01`** | **Secret Hygiene & Fail-Closed Startup** | `python3 scripts/check_secrets.py --path .` trả `0` lỗi; không commit `.env`, `*.pem`, `*.key`; ở môi trường non-dev (`APP_ENV != development/dev/local/test`), `validate_startup_security()` bắt buộc `JWT_SECRET_KEY >= 32` ký tự, `ML_SERVICE_TOKEN >= 32` ký tự, `DATABASE_URL` non-placeholder và `COOKIE_SECURE=true`. JWT mặc định dùng **`HS256`** (`algorithms=[cfg.jwt_algorithm]`, **khuyến nghị khóa allowlist `{"HS256"}` trong `validate_security()`**, cấm `alg=none`, `M9`). **Bổ sung `M7`:** `check_secrets.py` chỉ quét working tree/staged, cần chạy rà soát lịch sử git bằng `gitleaks`/`trufflehog` trước `QA-07`. | Lộ secret/token trong repo hoặc lịch sử git, `JWT_ALGORITHM` bất hợp lệ, hoặc service khởi chạy được với default secret ở production. |
| **`SG-02`** | **Auth, CSRF, RBAC & Isolation Boundaries** | Argon2id password hash; HttpOnly `SameSite=Lax` session revocable; double-submit CSRF + `Origin` check trên mọi request thay đổi trạng thái (chuẩn thuần same-origin sau Caddy); rate-limit login theo tài khoản & IP; `api` **0** import `fitz`/`pymupdf`; `worker`/`postgres`/`ml-service` giữ mạng `internal: true`; tài khoản A bị chặn (`403`/`404`) khi đọc/sửa/xóa/tải tài liệu của B (`QA-04`); `ml-service` từ chối request thiếu/sai Bearer token (`401`). | Bypass IDOR, CSRF lỗi `500` hoặc bỏ qua được kiểm tra, session hết hạn/revoked vẫn truy cập được, hoặc `worker` thoát được mạng internet. |
| **`SG-03`** | **Destructive Redaction & `DATA-05` Redact Cases Zero-Leak (`12/12`)** | Vượt qua trọn vẹn **12/12 ca cần xóa của `DATA-05` (`ADV-01..11, ADV-13`)** + các test nested `depth=12`: **0** text trích xuất lại được, **0** pixel ảnh gốc còn sót (kể cả shared XObject, `/SMask`, `/Resources`, nested Form XObject), **0** vector/outlined text còn dưới hộp đen, **0** lớp OCR `3 Tr` ẩn, **0** hidden OCG stream lộ lại, **0** metadata/XMP/attachment/JS/action/StructTreeRoot cấm, đúng **1** `%%EOF` khi quét bằng `pdftotext`, `pdfimages`, `pikepdf`, `qpdf --check`. *(Trước `QA-07`, khuyến nghị mở rộng `DATA-05 v1.1` phủ thêm linearized PDF, `/JBIG2Decode`/`/JPXDecode`, hỏng `ToUnicode` CMap và Tiling `/Pattern`, `R7`).* | Bất kỳ ca nào trong `ADV-01..11, 13` làm rò rỉ dữ liệu nhạy cảm, làm hỏng trang không xóa, hoặc bỏ qua key ẩn quy định trong `CORE-01`. |
| **`SG-04`** | **Independent Zero-PyMuPDF Verification (`VER-01..06` & `ADV-12`)** | AST import check & runtime blocker khẳng định **0** import `pymupdf`/`fitz` trong `app/verification/`; ca negative self-test **`ADV-12` (`fake_overlay`)** bắt buộc bị `VER-01` & `VER-02` đánh **`FAIL`**; bất kỳ `FAIL` hoặc `INCONCLUSIVE` bắt buộc nào đều **chặn xuất & chặn download** (`409`, 0 row `ExportArtifactORM` chưa PASS); khi `VER-06` phát hiện PII mới ngoài vùng chọn (chưa bị `REJECTED` trước đó), hệ thống đánh **`FAIL`**, chặn xuất và **giữ nguyên trạng thái `LOCKED`** để người dùng tự mở lại Studio duyệt thêm (quyết định Sprint W07 `PR #50`). | `app/verification/` phụ thuộc MuPDF, tự gán `PASS` cho check chưa chạy, không bắt được `ADV-12`, cho phép tải khi report chưa `PASS`, hoặc tự ý tạo `DRAFT` gây race DB. |
| **`SG-05`** | **State Immutability, Concurrency & Tombstone Deletion** | Khóa snapshot (`BE-09`) chỉ thành công khi `doc.status == "ANALYZED"`, đủ `1..doc.page_count` trang không `FAILED`, tất cả trang đã duyệt trực quan và `0` vùng `PROPOSED`; sửa review khi đang export không phát hành bản cũ; xóa tài liệu (`BE-11`) hủy mọi job đang chạy, xóa sạch PII trong DB & file trên đĩa, và worker đang chạy không ghi ngược lại file đã xóa (`QA-05`). | Cho phép khóa snapshot thiếu trang, phát hành file tạm hoặc bản stale, hoặc file sống lại sau `DELETE`. |
| **`SG-06`** | **PII-Free Logs, Reports & Previews** | `SafeFormatter` bọc toàn bộ logger (`root`, `uvicorn`, `sqlalchemy`, `httpx`), đã kiểm chứng bằng test inject thẻ/CCCD/email/SĐT/SSN/ITIN/passport/token/PEM trong `tests/test_ops01_environment.py`; `audit_logs` (`BE-12`, test trong `tests/test_phase02_auth_rbac_api.py`), `/metrics` (`OPS-04`) và `VerificationReport` chứa **0** raw PII/token/password/`original_filename`; preview PNG có `X-Content-Type-Options: nosniff` & `CSP: default-src 'none'; img-src 'self'`. *Lưu ý `SafeFormatter` không tự mask tên người/địa chỉ/`original_filename` — caller cấm ghi vào log.* | Raw PII, tên file nhạy cảm hoặc token xuất hiện trong log, audit metadata, metrics, hay báo cáo verification. |

### 3.1. Ma Trận Vector Tấn Công PDF × Công Cụ Kiểm Chứng Độc Lập (`SG-03` / `SG-04`)
| Nhóm Vector Tấn Công PDF | Fixture `DATA-05 v1.0.0` | Công cụ kiểm chứng độc lập (Zero-PyMuPDF) | Kỳ vọng `PASS` |
| :--- | :--- | :--- | :--- |
| Shared Image XObject, `/SMask`, same-page reuse, shared `/Resources` | `ADV-01..04` | `pdfimages -png` + `pikepdf` + `VER-02` (`pdftoppm` + Pixel/OCR) | Pixel vùng target bị hủy hoàn toàn; trang bảo toàn giữ nguyên ảnh. |
| Nested/Shared Form XObject (`<= 10` tầng & `depth=12` fail-closed) | `ADV-05` (+ `depth=12` helper) | `pdftotext`, `pikepdf` stream walker (`VER-01`, `VER-03`) | `0` text lộ ở trang redact; trang kia nguyên vẹn; `depth > 10` bị chặn. |
| Invisible OCR layer (`3 Tr` lệch `2 pt`), ligatures/kerning `TJ`, tight spacing | `ADV-06..08` | `pdftotext`, `pdfplumber` char coords (`VER-01`, `VER-02`) | `0` glyph `3 Tr` straddling còn sót; text lân cận dòng `10.5 pt` nguyên vẹn. |
| Non-zero `/CropBox` + `/Rotate 90/180/270`, vector-outlined text & signature | `ADV-09`, `ADV-13` | `pdfplumber`, `pdftoppm` + `tesseract` (`VER-01`, `VER-02`) | Tọa độ visual khớp chuẩn, `0` vector path nhạy cảm sống sót dưới hộp đen. |
| Hidden payload (`/Info`, XMP, `/AcroForm`/`/XFA`, JS, annots, `/OCProperties`, `/StructTreeRoot`, `/DSS`) | `ADV-10` | `pikepdf`, `strings` (`VER-03`) | `0` forbidden dictionary/stream keys còn trong trailer, objects hay content streams. |
| Multi-revision incremental history (`>= 2 %%EOF`) | `ADV-11` | `qpdf --check` + quét `%%EOF` & `/Prev` (`VER-03`) | Exit code `0`, đúng `1` `%%EOF`, `0` `/Prev` hoặc bí mật từ revision cũ. |
| Hộp đen giả (negative self-test `fake_overlay`) | `ADV-12` *(cổng `SG-04`)* | `VER-01`, `VER-02`, `pdftotext` | Bắt buộc trả **`FAIL`** (tuyệt đối không cho `PASS`). |
| *(Mục tiêu mở rộng `v1.1` trước `QA-07`, `R7`)* Linearized PDF, `/JBIG2Decode`/`/JPXDecode`, hỏng `ToUnicode` CMap, Tiling `/Pattern` | Đề xuất `ADV-14..18` | `pdftotext`, `pdfimages`, `pikepdf`, `qpdf --stream-data=uncompress` | Bổ sung vào `DATA-05 v1.1` & `QA-03` trước nghiệm thu phát hành `QA-07`. |

### 3.2. Release Blocker Register (Trạng thái thực tế `origin/main` @ `ec23a2b`, `2026-12-28`)
Hiện tại release (`QA-07`) vẫn đang ở trạng thái **FAIL-CLOSED** tại các cổng sau; sau khi `PR #60/#61/#62/#64/#72` đã merge vào `main`, các blocker còn lại được theo dõi theo kế hoạch Chặng 1–4 (`#57`, `#69`, `#73`–`#78`):

| Blocker / Mốc Tiến Độ | Gate Bị Chặn | Owner / Issue / PR Liên Quan | Trạng thái & Điều Kiện Đóng |
| :--- | :---: | :--- | :--- |
| **`#40` & `#41` + Migration `0003`:** Lock completeness, pre-auth upload, non-ASCII CSRF, PG16 rate-limit, `INCONCLUSIVE` resolver & `/ready` schema check | `SG-02`, `SG-04`, `SG-05` | `SE2` (Issue `#55`), `CS1` review (`#57`) | **Đã đóng & merge (`PR #61`)** cùng mandatory PG16 CI tests. |
| **`BE-12` Đặc tả Audit Trail Zero-PII & Giới hạn `SafeFormatter` (`docs/security/BE-12-audit-log-spec.md`)** | `SG-06` | `SE2`, `CS1` (`#57`) | **Đã merge (`PR #62`)** bản `v1.0.1` đồng bộ 22 actions + 5 sự kiện `BE-06`; chờ `CS1` sign-off cùng `CORE-01`/`QA-01`. |
| **`VER-02/04/05/06` (Zero-PyMuPDF) & `app/verification/cli.py`** | `SG-04`, `SG-06` | `ML1` (`#56`) | **Đã merge (`PR #64`)** kèm `111/111` verification unit tests & `poppler`/`tesseract` trong CI. |
| **FE `PR #60` (`FE-04/11/12`, `#45`, `#49`) & `Issue #52` (`PR #72` + `QA-02` live harness)** | `QA-02`, UI Reliability | `SE1` (`#52`) | **Đã merge (`PR #60`, `PR #72`)**; phần tồn đọng `#59`/`#70`/`#71` đang mở ở **PR `#79`**, security headers/CSP ở **`#69`**. |
| **`PR #48` (`RED-01..07`) bị `CHANGES_REQUESTED`:** Còn các lỗi Critical/Important (`RED-05` OCG, `#XX`, `/E`, vector paths, v.v.) | `SG-03` | `SE4` (Issue `#53`), `CS1`/`ML1`/`CS2` review (`#57`) | Đang mở; cần vá đủ C1–C7 & I1–I6, pass `40/40 DATA-04` + `12/12 DATA-05`, merge `--merge`. |
| **`DATA-05` chưa merge vào `main`:** Nhánh `feat/cs2-data05-adversarial-suite` chưa mở PR | `SG-03`, `SG-04` | `CS2` (Issue `#51`), `ML1`/`SE4` review | Chờ mở & merge PR `DATA-05` (`13/13` fixtures) vào `main`. |
| **`OCR-02..07/ML-08` & `OCR-06/08/09` chưa merge; thiếu OCR+ML E2E eval & ToUnicode fallback** | `ML/OCR Gate`, `SG-03` | `SE3` (Issue `#54`), `ML1` (`ML-07`) | Merge PR 1 (`feat/se3-ocr-core-pipeline`) + PR 2 (`OCR-06/08/09` + ToUnicode/garbled guard) + hoàn tất OCR eval. |
| **`BE-06` Worker `ANALYZE`/`EXPORT` handlers (`PR #63`) chưa merge & cần dọn fallback (`#73`)** | `SG-04`, `SG-05`, E2E Pipeline | `SE2` (`#55`, `PR #63`), `ML1`/`SE1` (`#73`) | Review/merge `PR #63`, sau đó gỡ fallback glue ở `#73` để chạy `QA-02` zero-fallback. |
| **`CORE-01`/`QA-01` (`#57`), `QA-02` live zero-fallback (`#73`), `QA-03`/`QA-04` (`#74`), `QA-05` (`#75`), `DATA-06`/`QA-06` (`PR #80`, `PR #81`, `#76`), `OPS-02/04/05` (`#77`) & `QA-07` (`#78`)** | Toàn bộ Release Gate | Toàn đội (`CS1`, `CS2`, `SE1–SE4`, `ML1`) | Merge `CORE-01` & `QA-01` (`#57`); pass `QA-02` live, `QA-03` (`13/13 DATA-05`), `QA-04`, `QA-05`, `QA-06`, VPS HTTPS `OPS-02` & nghiệm thu `QA-07`. |

---

## 4. Bảng Trace Đầy Đủ 75/75 Function Codes (`function-backlog.csv`)

*(Trạng thái thực tế cột `Hiện trạng code` phản ánh đối chiếu với `origin/main` @ `ec23a2b` và các nhánh/PR/Issue tính đến ngày `2026-12-28`.)*

### 4.1. CORE — Hợp đồng & Chính sách (`3` mã: #1 – #3)
| # | Mã | Tên chức năng | Prio | Owner | Hiện trạng code | Tiêu chí & Ngưỡng nghiệm thu (`QA-01`) | Bằng chứng kiểm chứng (`Tests / Artifacts`) |
| :-: | :--- | :--- | :---: | :---: | :--- | :--- | :--- |
| 1 | `CORE-01` | Chốt chính sách PII | `P0` | `CS1` | Code xong; Spec tại `docs/security/CORE-01-pii-policy.md` (nhánh `feat/cs1-core01-qa01`) | Taxonomy 6 nhóm v1.0.0 phủ 100% VI-19/EN-25/OPF-8 (`0` silent drops); rõ phạm vi ID & 13 `EXCLUDED_LABELS`. | `app/contracts/pii_taxonomy.py`, `docs/security/CORE-01-pii-policy.md`, `tests/test_phase01_contracts.py` |
| 2 | `CORE-02` | Chốt hợp đồng tài liệu và tọa độ | `P0` | `SE3` | Đã merge (`PR #14`, `PR #16`) | Thống nhất `PageIR` & 4 hệ tọa độ; round-trip error `<= 1,5 pt` ở `0°/90°/180°/270°` + crop + deskew. | `app/contracts/document_ir.py`, `geometry.py`, `docs/architecture/core-02-document-ir-and-geometry.md`, `tests/test_phase01_contracts.py` |
| 3 | `CORE-03` | Chốt hợp đồng API và tác vụ | `P0` | `SE2` | Đã merge (`PR #14`, `PR #31`, `PR #36`, `PR #61` Alembic `0003`) | Strict Pydantic v2 `extra="forbid"`, DDL 12 bảng PostgreSQL 16 + partial unique indexes. | `app/contracts/api.py`, `app/db/models.py`, `alembic/versions/0001..0003`, `tests/test_phase01_contracts.py` |

### 4.2. FE — Frontend (`12` mã: #4 – #15)
| # | Mã | Tên chức năng | Prio | Owner | Hiện trạng code | Tiêu chí & Ngưỡng nghiệm thu (`QA-01`) | Bằng chứng kiểm chứng (`Tests / Artifacts`) |
| :-: | :--- | :--- | :---: | :---: | :--- | :--- | :--- |
| 4 | `FE-01` | Đăng nhập và đăng xuất | `P1` | `SE1` | Đã merge (`PR #39`, `PR #60` đóng `#49`); còn CSP/headers (`#69`) | Login cookie + CSRF; `401`/`429` báo đúng; logout thu hồi session; Vite `/api/` không chặn `/apiClient.js`. | `frontend/login/main.jsx`, `authAdapter.js`, `frontend/tests/api-errors.spec.js` |
| 5 | `FE-02` | Tải PDF lên | `P1` | `SE1` | Đã merge (`PR #34`, `#39`, `#72`); còn track queue (`PR #79`) | Kiểm tra PDF & `<= 25 MB`; hiển thị lỗi `413`/`422` và cho phép retry. | `frontend/Queue.jsx`, `frontend/apiClient.js`, `frontend/unit/apiClient.test.js`, `api-errors.spec.js` |
| 6 | `FE-03` | Danh sách tài liệu và tác vụ | `P1` | `SE1` | Đã merge (`PR #15`, `#39`, `#60`) | Chỉ hiển thị tài liệu của user đăng nhập; tải lại trang giữ trạng thái từ API. | `frontend/Queue.jsx`, `frontend/App.jsx`, `frontend/tests/studio.spec.js`, `api-errors.spec.js` |
| 7 | `FE-04` | Hiển thị tiến trình và lỗi theo trang | `P1` | `SE1` | Đã merge (`PR #60`, `PR #72`); đang mở **PR `#79`** (`#59`, `#70`, `#71`) | Polling `/jobs`; không báo hoàn tất khi còn trang `FAILED`; xử lý đúng lỗi intake (`#59`), retry cập nhật đúng job mới. | `frontend/Queue.jsx`, `frontend/unit/apiClient.test.js`, `api-errors.spec.js`, `PR #79` |
| 8 | `FE-05` | PDF viewer | `P1` | `SE1` | Đã merge (`PR #15`, `#33`, `PR #60` đóng `#45`) | Render preview PNG an toàn (không execute JS/external fetch); zoom/rotate không làm lệch tọa độ lưu; test không flaky. | `frontend/PageViewerCanvas.jsx`, `frontend/tests/studio.spec.js` |
| 9 | `FE-06` | Overlay vùng PII | `P1` | `SE1` | Đã merge (`PR #33`) | SVG overlay bám khớp theo `VisualRect` khi zoom/rotate/crop; hiển thị score kèm cảnh báo chưa hiệu chỉnh. | `frontend/PageViewerCanvas.jsx`, `frontend/taxonomy.js`, `frontend/tests/studio.spec.js` |
| 10 | `FE-07` | Danh sách và lọc kết quả PII | `P1` | `SE1` | Đã merge (`PR #33`) | Lọc 6 nhóm + `MANUAL`; chọn vùng nhảy đúng trang; trang 0-PII vẫn yêu cầu xác nhận trực quan. | `frontend/EntitySidebar.jsx`, `frontend/tests/studio.spec.js` |
| 11 | `FE-08` | Duyệt gợi ý | `P1` | `SE1` | Đã merge (`PR #33`, `#39`, `#72`) | Chấp nhận/từ chối từng vùng hoặc theo nhóm; lưu đúng revision (`409` khi xung đột); bỏ chọn giữ provenance gốc. | `frontend/Studio.jsx`, `frontend/reviewAdapter.js`, `frontend/tests/api-errors.spec.js` |
| 12 | `FE-09` | Khoanh vùng thủ công | `P1` | `SE1` | Đã merge (`PR #33`, `#39`) | Vẽ/sửa/xóa vùng `MANUAL` trong bounds trang cho chữ viết tay/chữ ký; tọa độ khớp DB sau reload. | `frontend/PageViewerCanvas.jsx`, `frontend/regionHelpers.js`, `frontend/tests/studio.spec.js` |
| 13 | `FE-10` | Xác nhận duyệt tài liệu | `P1` | `SE1` | Đã merge (`PR #33`, `#39`, `#72`) | Khóa revision (`LOCKED`) khi 100% trang đã duyệt & hết `PROPOSED`; cảnh báo rõ trang lỗi & chữ viết tay. | `frontend/Studio.jsx`, `frontend/Dlp.jsx`, `frontend/tests/studio.spec.js` |
| 14 | `FE-11` | Xuất và tải kết quả | `P1` | `SE1` | Đã merge (`PR #60`, `PR #72`) | Trigger export, xem `VerificationReport`, chỉ cho tải artifact gắn đúng revision `PASS` (fail-closed `INCONCLUSIVE`/404). | `frontend/Dlp.jsx`, `frontend/dlpHelpers.js`, `api-errors.spec.js` |
| 15 | `FE-12` | Xóa tài liệu | `P1` | `SE1` | Đã merge (`PR #60`, `PR #72`) | Xác nhận xóa (`DELETE`), dọn state UI, truy cập lại link cũ trả `404`/thu hồi. | `frontend/Queue.jsx`, `api-errors.spec.js` |

### 4.3. BE — Backend (`12` mã: #16 – #27)
| # | Mã | Tên chức năng | Prio | Owner | Hiện trạng code | Tiêu chí & Ngưỡng nghiệm thu (`QA-01`) | Bằng chứng kiểm chứng (`Tests / Artifacts`) |
| :-: | :--- | :--- | :---: | :---: | :--- | :--- | :--- |
| 16 | `BE-01` | Quản lý tài khoản demo | `P1` | `SE2` | Đã merge (`PR #14`, `#37`, `PR #61` PG16 per-IP rate-limit) | Không đăng ký public; Argon2id/bcrypt hash; rate limit chống brute-force (`scripts/seed_demo_users.py`). | `app/security/auth.py`, `auth_db.py`, `tests/test_be01_be02_auth.py`, `test_phase02_auth_rbac_api.py` |
| 17 | `BE-02` | Quản lý phiên truy cập | `P1` | `SE2` | Đã merge (`PR #14`, `#37`, `PR #61` CSRF hardening) | HttpOnly JWT `jti` revocable, `SameSite=Lax`, double-submit CSRF + `Origin`; phiên hết hạn/logout bị `401`. | `app/security/session.py`, `csrf.py`, `auth_db.py`, `tests/test_phase02_auth_rbac_api.py` |
| 18 | `BE-03` | Phân quyền tài liệu và artifact | `P0` | `SE2` | Đã merge (`PR #37`, `#38`) | Gate `SG-02`: Owner RBAC trên mọi endpoint document/preview/review/export/download (chặn cross-user IDOR). | `app/security/rbac.py`, `tests/test_phase02_auth_rbac_api.py`, `test_phase02_documents_and_review_api.py` |
| 19 | `BE-04` | Tiếp nhận và kiểm tra PDF | `P1` | `SE2` | Đã merge (`PR #37`, `#44`, `PR #61` pre-auth upload) | Gate `SG-01`/`SG-02`: Stream `%PDF-` + `<= 25 MB` vào quarantine dưới UUID server; `api` 0 import `fitz`; worker validate sâu bomb. | `app/api/routes/documents.py`, `app/main.py`, `app/worker/intake_validator.py`, `tests/test_worker_ops03.py` |
| 20 | `BE-05` | Lưu và truy xuất tài liệu | `P1` | `SE2` | Đã merge (`PR #37`) | Storage private tách khỏi web root; checksum SHA-256; preview có `nosniff` & `CSP: default-src 'none'; img-src 'self'`. | `app/storage/local_store.py`, `app/api/routes/documents.py`, `tests/test_phase02_documents_and_review_api.py` |
| 21 | `BE-06` | Điều phối pipeline | `P1` | `SE2` | Worker queue có (`PR #44`); **PR `#63`** (`analyze_stage`/`export_stage`) đang mở chờ merge | Chạy `ANALYZE`/`EXPORT` theo từng trang, ghi `pipeline_version`/`model_version` và lỗi trang; không âm thầm bỏ trang. | `app/worker/runner.py`, `PR #63` (chờ merge & gỡ fallback ở `#73`) |
| 22 | `BE-07` | Thử lại và chống tác vụ trùng | `P1` | `SE2` | Đã merge (`PR #37`, `#38`, `#44`) | `SKIP LOCKED` + CAS attempt + partial unique `uq_jobs_active_idempotency` + `max_attempts=3` + retry page. | `app/worker/runner.py`, `app/services/review_service.py`, `tests/test_worker_ops03.py`, `test_phase02_lifecycle_exports_ops.py` |
| 23 | `BE-08` | Lưu và đọc quyết định duyệt | `P1` | `SE2` | Đã merge (`PR #37`, `PR #61` đóng `#40`) | Validate vùng trong `CropBox`; optimistic revision lock (`409`); bảo toàn `entity_id` ổn định. | `app/services/review_service.py`, `tests/test_phase02_documents_and_review_api.py` |
| 24 | `BE-09` | Khóa snapshot đã duyệt | `P0` | `SE2` | Đã merge (`PR #37`, `PR #61` đóng `#40`) | Gate `SG-05`: Chỉ khóa khi `doc.status == "ANALYZED"`, đủ `1..page_count` trang `OK`/`NEEDS_ATTENTION`, đã xem hết và `0` `PROPOSED`. | `app/services/review_service.py`, `tests/test_phase02_documents_and_review_api.py`, `tests/test_pg16_integration.py` |
| 25 | `BE-10` | Điều phối xuất và tải an toàn | `P0` | `SE2` | API merge (`PR #38`, `PR #61` đóng `#41`); chờ nối `EXPORT` handler (`PR #63`) | Gate `SG-04`/`SG-05`: Chỉ phát hành khi `VER` `PASS`, revision là latest `LOCKED`, `deleted_at IS NULL`; atomic move từ temp. | `app/services/export_service.py`, `app/api/routes/exports.py`, `tests/test_phase02_lifecycle_exports_ops.py` |
| 26 | `BE-11` | Vòng đời và xóa dữ liệu | `P0` | `SE2` | Đã merge (`PR #38`, `#44`) | Gate `SG-05`: Tombstone `deleted_at`, hủy active jobs, xóa sạch PG PII rows & disk files; worker kiểm tra tombstone trước commit. | `app/services/retention_service.py`, `app/worker/runner.py`, `tests/test_phase02_lifecycle_exports_ops.py` |
| 27 | `BE-12` | Nhật ký xử lý | `P1` | `CS1` | Code helper có (`PR #37`); Spec `v1.0.1` đã merge (`PR #62`) đồng bộ `22` actions + `5` events `BE-06` (`PR #63`) | Gate `SG-06`: Ghi đủ 22+5 actions (ai/thao tác/thời gian/tài nguyên/kết quả); lọc 12 `_FORBIDDEN_METADATA_KEYS` + giới hạn `SafeFormatter`. | `app/security/audit.py`, `docs/security/BE-12-audit-log-spec.md`, `tests/test_phase02_auth_rbac_api.py`, `test_phase02_lifecycle_exports_ops.py` |

### 4.4. OCR — Xử lý Tài liệu & OCR (`9` mã: #28 – #36)
| # | Mã | Tên chức năng | Prio | Owner | Hiện trạng code | Tiêu chí & Ngưỡng nghiệm thu (`QA-01`) | Bằng chứng kiểm chứng (`Tests / Artifacts`) |
| :-: | :--- | :--- | :---: | :---: | :--- | :--- | :--- |
| 28 | `OCR-01` | Kiểm tra và phân loại trang | `P1` | `SE3` | Đã merge (`PR #16`) | Phân loại 100% `NATIVE`/`SCANNED_FLATTENED`/`MIXED` trên 40/40 PDF `DATA-04`; cờ `has_untrusted_ocr_layer` cho `3 Tr`. | `app/ocr/classifier.py`, `tests/test_ocr01_classifier.py` |
| 29 | `OCR-02` | Trích xuất văn bản native | `P1` | `SE3` | Nhánh `origin/feat/se3-ocr-core-pipeline` (chưa merge) | Dùng `set_small_glyph_heights(True)`, loại `type == 3`, giữ `char_offset -> token_ids` & provenance `native`. | Nhánh `feat/se3-ocr-core-pipeline` (`app/ocr/native_extractor.py`, `tests/test_ocr02_ocr05_native.py`) |
| 30 | `OCR-03` | Render và tiền xử lý OCR | `P1` | `SE3` | Nhánh `origin/feat/se3-ocr-core-pipeline` (chưa merge) | Render 300 DPI `CropBox`, deskew OpenCV (transpose 2×2 sang `AffineMatrix2D`), lưu ma trận nghịch đảo kiểm chứng được. | Nhánh `feat/se3-ocr-core-pipeline` (`app/ocr/scanned_extractor.py`, `tests/test_ocr03_ocr04_ml08.py`) |
| 31 | `OCR-04` | Nhận dạng chữ in tiếng Anh (và VI) | `P1` | `SE3` | Nhánh `origin/feat/se3-ocr-core-pipeline` (chưa merge) | Tesseract 5 (`vie+eng`) trả token/bbox/confidence; timeout/lỗi có cấu trúc; giám sát CER scan VI `<= 5%`. | Nhánh `feat/se3-ocr-core-pipeline` (`app/ocr/tesseract_engine.py`, `tests/test_ocr03_ocr04_ml08.py`) |
| 32 | `OCR-05` | Chuẩn hóa văn bản cho ML | `P1` | `SE3` | Nhánh `origin/feat/se3-ocr-core-pipeline` (chưa merge) | Chuẩn hóa NFC/khoảng trắng nhưng giữ truy ngược `char_offset -> token_ids` (không dùng `page.search_for()`). | Nhánh `feat/se3-ocr-core-pipeline` (`app/ocr/normalizer.py`, `tests/test_ocr02_ocr05_native.py`) |
| 33 | `OCR-06` | Khôi phục thứ tự đọc | `P1` | `SE3` | Còn nằm trong `TODO` / tích hợp tiếp | Khôi phục reading order đa block/cột trong phạm vi layout hỗ trợ; không đảo lộn offset mapping. | Chờ triển khai/kiểm chứng bổ sung sau `OCR-05` |
| 34 | `OCR-07` | Chuẩn hóa tọa độ PDF | `P0` | `SE3` | Nhánh `origin/feat/se3-ocr-core-pipeline` (chưa merge) | Round-trip tọa độ `<= 1,5 pt` trên trang `Rotate 90°/270°`, `Landscape`, non-zero `CropBox` và ảnh deskew. | Nhánh `feat/se3-ocr-core-pipeline` (`tests/test_ocr03_ocr04_ml08.py`, `test_se3_independent_e2e.py`) |
| 35 | `OCR-08` | Đánh giá chất lượng trang | `P1` | `SE3` | Chưa merge (`PR 2` Sprint W07 `#54`) | Gắn cảnh báo `LOW_OCR_CONFIDENCE` / `GARBLED_TEXT` / `FAILED` và **force OCR fallback** khi native extraction lỗi `ToUnicode`/rỗng; cấm kết luận 0-PII. | Chờ triển khai & nối `DocumentPageORM.quality`/`warnings` (Migration `0003`) |
| 36 | `OCR-09` | Hợp nhất native và OCR | `P1` | `SE3` | Chưa hoàn thiện (`mixed_merger`) | Trang `MIXED` trích cả text native lẫn OCR ảnh nhúng; khử trùng theo IoU (`>= 0.5`) và giữ `source` riêng. | Chờ triển khai `mixed_merger` & benchmark OCR |

### 4.5. DATA — Dữ liệu & Annotation (`6` mã: #37 – #42)
| # | Mã | Tên chức năng | Prio | Owner | Hiện trạng code | Tiêu chí & Ngưỡng nghiệm thu (`QA-01`) | Bằng chứng kiểm chứng (`Tests / Artifacts`) |
| :-: | :--- | :--- | :---: | :---: | :--- | :--- | :--- |
| 37 | `DATA-01` | Khảo sát dữ liệu và giấy phép | `P1` | `SE4` | `DONE` (`PR #17`) | 100% nguồn public/synthetic hợp lệ (`CC-BY-4.0`, `Apache-2.0`, `MIT`), `has_real_pii=False`, khớp SHA-256 manifest. | `engine/data/license_registry.py`, `docs/data/DATA-01-license-audit.md`, `tests/test_data01_license_registry.py` |
| 38 | `DATA-02` | Chuẩn hóa annotation | `P1` | `SE4` | `DONE` (`PR #18`) | 100% Unicode `NFC`, `text[start:end] == value`, ghi nhận rõ ngoại lệ/lệch biên đã rà soát. | `engine/data/normalizer.py`, `docs/data/DATA-02-annotation-guidelines.md`, `tests/test_data02_normalizer.py` |
| 39 | `DATA-03` | Tách train/validation/test | `P1` | `SE4` | `DONE` (`PR #19`) | `0` trùng lặp SHA-256/template giữa `train`, `dev`, `test`; cấm dùng `test`/`holdout` để tune ngưỡng. | `engine/data/splitter.py`, `evaluation/data/*_manifest.json`, `tests/test_data03_splitter.py` |
| 40 | `DATA-04` | Bộ tài liệu PDF chuẩn | `P1` | `SE4` | `DONE` (`PR #20`) | 40 PDF held-out (20 VN, 20 EN; 16 Native, 12 Scan, 8 Mixed, 4 Handwriting; Landscape & 90°/270°), 308 ground-truth entities. | `engine/data/gold_suite_builder.py`, `evaluation/gold_suite/`, `tests/test_data04_gold_suite.py` |
| 41 | `DATA-05` | Bộ ca redaction đối kháng | `P1` | `CS2` | Nhánh `origin/feat/cs2-data05-adversarial-suite` (chờ review/PR) | Đủ 13/13 fixture `ADV-01..13` (`0` PII thật), mô tả rõ target & vector truy xuất kỳ vọng. | Nhánh `feat/cs2-data05-adversarial-suite` (`adversarial_suite_builder.py`, `tests/test_data05_adversarial_suite.py`) |
| 42 | `DATA-06` | Version và báo cáo dữ liệu | `P1` | `SE4` | Đang mở **PR `#80`** (`feat/data-06-dataset-version-report`); chờ `DATA-05` merge | Tổng hợp version & giới hạn toàn bộ dataset text + `DATA-04` + `DATA-05`, phân tách synthetic vs public thực tế. | PR `#80` (chờ `DATA-05` merge) |

### 4.6. ML — Phát hiện PII & Huấn luyện (`8` mã: #43 – #50)
| # | Mã | Tên chức năng | Prio | Owner | Hiện trạng code | Tiêu chí & Ngưỡng nghiệm thu (`QA-01`) | Bằng chứng kiểm chứng (`Tests / Artifacts`) |
| :-: | :--- | :--- | :---: | :---: | :--- | :--- | :--- |
| 43 | `ML-01` | Baseline có thể tái lập | `P1` | `ML1` | `DONE` (`PR #2`, `#3`, `#5`) | Chạy tái lập rule-based & pretrained trên cùng taxonomy/split cố định, báo cáo riêng nhãn ngoài scope. | `evaluation/run_benchmark.py`, `run_vn_benchmark.py`, `evaluation/test_evaluation.py`, `test_vn_evaluation.py` |
| 44 | `ML-02` | Chuẩn bị dữ liệu huấn luyện | `P1` | `ML1` | `DONE` (`PR #5`) | Token alignment `pyvi` (`100%` expand alignment, `90,80%` contract), sliding window không đứt gãy thực thể. | `evaluation/prepare_vn_data.py`, `colab_train_and_infer_vn.py`, `checkpoints/spacy_vn_19_ner/spacy_finetune_summary.json` |
| 45 | `ML-03` | Suy luận phát hiện PII | `P1` | `SE2` | Đã merge (`PR #14`, `#25`, `#43`); còn wiring `opf_high_ram` | `ml-service` singleton Bearer-auth trả offset-only spans (0 raw PII); hỗ trợ VI+EN (`spacy_vn_19_ner` + Presidio `en_core_web_lg`). | `app/ml_service/main.py`, `inference.py`, `en_ner.py`, `tests/test_ml03_inference.py`, `test_ml03_en_ner.py`, `test_ml_serving_layer.py` |
| 46 | `ML-04` | Luật bổ trợ theo chính sách | `P1` | `SE4` | `DONE` (`PR #21`) | Production rules tách khỏi benchmark shortcut; checksum thật (Luhn, IBAN, SSN, ITIN, CCCD, MST) đạt near-miss tests. | `app/ml_service/rules/*.py`, `tests/test_ml04_policy_rules.py` |
| 47 | `ML-05` | Fine-tune và quản lý checkpoint | `P1` | `ML1` | `DONE` (`PR #5`, `#23`) | Seed/log/version pinned (`configs/models.json`, HF SHA `a067039...`); load chạy offline ngoài Colab. | `scripts/hf_models.py`, `checkpoints/`, `tests/test_hf_models.py` |
| 48 | `ML-06` | Kết hợp ML và luật | `P1` | `SE4` | `DONE` (`PR #22`) | Lọc `EXCLUDED_LABELS` trước dedup; threshold tune trên `dev`; xác định nguồn/attribution ổn định, không bịa xác suất. | `app/ml_service/hybrid.py`, `tests/test_ml06_hybrid.py` |
| 49 | `ML-07` | Đánh giá và phân tích lỗi | `P1` | `ML1` | Text eval xong; chờ OCR eval | Đạt ngưỡng mục 1.1 & 1.2 trên text sạch và bổ sung báo cáo tách lỗi trên text đầu ra từ `OCR-09`. | `plans/reports/ml-07-pii-evaluation-report.md`, `vn-pii-finetune-comparison-report.md` |
| 50 | `ML-08` | Ánh xạ entity thành vùng | `P1` | `SE3` | Nhánh `origin/feat/se3-ocr-core-pipeline` (chưa merge) | Map offset sang multi-line `visual_rects[]` theo token (không lấy lần đầu tiên); báo lỗi mapping rõ ràng. | Nhánh `feat/se3-ocr-core-pipeline` (`app/ocr/region_mapper.py`, `tests/test_ocr03_ocr04_ml08.py`) |

### 4.7. RED — Redaction Engine (`7` mã: #51 – #57)
| # | Mã | Tên chức năng | Prio | Owner | Hiện trạng code | Tiêu chí & Ngưỡng nghiệm thu (`QA-01`) | Bằng chứng kiểm chứng (`Tests / Artifacts`) |
| :-: | :--- | :--- | :---: | :---: | :--- | :--- | :--- |
| 51 | `RED-01` | Kiểm tra snapshot và vùng xóa | `P1` | `SE4` | PR `#48` đang mở (`feat/red-01-07-redaction-engine`) | Chỉ nhận revision `LOCKED`, tọa độ hữu hạn trong `CropBox`, khớp contract trang, không ghi đè file gốc. | PR `#48` (`app/redaction/validator.py`, `tests/test_phase05_redaction.py`) |
| 52 | `RED-02` | Hợp nhất vùng và padding | `P1` | `SE4` | PR `#48` đang mở | Padding `(1.0 pt, 0.5 pt)` kẹp `CropBox`; chỉ gộp cùng dòng (không gộp xuyên dòng phá text sạch lân cận). | PR `#48` (`app/redaction/validator.py`, `tests/test_phase05_redaction.py`) |
| 53 | `RED-03` | Redaction nội dung native | `P0` | `SE4` | PR `#48` đang mở | Gate `SG-03`: Xóa glyph khỏi content stream + vector-outlined paths; giữ nguyên text sạch ngoài vùng chọn. | PR `#48` (`app/redaction/engine.py`, `tests/test_phase05_redaction.py`) |
| 54 | `RED-04` | Redaction ảnh và lớp OCR | `P0` | `SE4` | PR `#48` đang mở | Gate `SG-03`: Tách shared Image/Form XObjects, `/SMask`, `/Resources` (`depth <= 10`) trước khi xóa pixel & strip `3 Tr`. | PR `#48` (`app/redaction/xobject_decoupler.py`, `engine.py`, `tests/test_phase05_redaction.py`) |
| 55 | `RED-05` | Làm sạch dữ liệu ẩn | `P0` | `SE4` | PR `#48` đang mở | Gate `SG-03`: Strip hidden OCG streams trước khi bỏ `/OCProperties`; xóa đệ quy `/Info`, XMP, `/AcroForm`, `/EmbeddedFiles`, active actions, `/StructTreeRoot`, v.v. | PR `#48` (`app/redaction/sanitizer.py`, `tests/test_phase05_redaction.py`) |
| 56 | `RED-06` | Ghi PDF sạch và bảo toàn nội dung | `P0` | `SE4` | PR `#48` đang mở | Gate `SG-03`: Lưu `garbage=4, deflate=True, clean=True, incremental=False`, đúng `1` `%%EOF`, bảo toàn page geometry. | PR `#48` (`app/redaction/engine.py`, `tests/test_phase05_redaction.py`) |
| 57 | `RED-07` | Artifact export bất biến | `P1` | `SE4` | PR `#48` có CLI/atomic save; chờ nối `worker` `EXPORT` | Ghi ra staging temp trước khi promote gắn `(document_id, revision_id, sha256)`; lỗi giữa chừng dọn sạch temp. | PR `#48` (`app/redaction/engine.py`) + nối `app/worker/runner.py` |

### 4.8. VER — Verification Độc Lập (`6` mã: #58 – #63)
| # | Mã | Tên chức năng | Prio | Owner | Hiện trạng code | Tiêu chí & Ngưỡng nghiệm thu (`QA-01`) | Bằng chứng kiểm chứng (`Tests / Artifacts`) |
| :-: | :--- | :--- | :---: | :---: | :--- | :--- | :--- |
| 58 | `VER-01` | Kiểm tra text còn sót | `P1` | `ML1` | Đã merge (`PR #46`) | Gate `SG-04`: `0` import `fitz`/`pymupdf` (AST guard); phát hiện 100% hộp đen giả (`ADV-12`), không false-fail chuỗi hợp lệ ngoài vùng. | `app/verification/text_check.py`, `tests/test_verification_ver01_ver03.py` |
| 59 | `VER-02` | Kiểm tra ảnh và OCR đầu ra | `P1` | `CS2` | Đã merge (`PR #64` — `ML1` triển khai) | Gate `SG-04`: `pdftoppm -r 300 -cropbox` + CTM-mapped `pikepdf`/`pdfimages` pixel check + re-OCR vùng xóa (0 `fitz`). | `app/verification/image_check.py`, `tests/test_verification_ver02_ver04_ver05_ver06.py` |
| 60 | `VER-03` | Kiểm tra cấu trúc và dữ liệu ẩn | `P1` | `ML1` | Đã merge (`PR #46`) | Gate `SG-04`: `pikepdf` + `qpdf --check`, `eof_count == 1`, zero forbidden metadata/JS/forms/attachments/OCG/vectors. | `app/verification/structure_check.py`, `tests/test_verification_ver01_ver03.py` |
| 61 | `VER-04` | Kiểm tra độ toàn vẹn đầu ra | `P1` | `CS2` | Đã merge (`PR #64` — `ML1` triển khai) | Gate `SG-04`: File mở sạch, đủ số trang, đúng `visual_width`/`visual_height`, text sạch ngoài vùng không bị phá hỏng. | `app/verification/integrity_check.py`, `tests/test_verification_ver02_ver04_ver05_ver06.py` |
| 62 | `VER-05` | Tổng hợp kiểm tra và báo cáo | `P0` | `CS2` | Đã merge (`PR #64` — `cli.py` + `runner.py` đủ 4+1 checks); chờ nối DB persistence trong `BE-06` (`PR #63`) | Gate `SG-04`/`SG-06`: Quy tắc `FAIL > INCONCLUSIVE > PASS`, 0 raw PII trong report, chặn mọi export khi thiếu check bắt buộc. | `app/verification/runner.py`, `models.py`, `cli.py`, `tests/test_verification_ver02_ver04_ver05_ver06.py` |
| 63 | `VER-06` | Quét PII còn sót | `P1` | `CS2` | Đã merge (`PR #64` — `ML1` triển khai); chờ nối `export_stage.py` (`PR #63`) | Gate `SG-04`: Quét lại text trang sau xóa qua `pdfplumber` (sandbox) + `MlServiceClient` (parent); phát hiện PII ngoài vùng chọn đánh **`FAIL`**, chặn xuất, ghi finding PII-free và **giữ nguyên trạng thái `LOCKED`** (suppress vùng `REJECTED` theo IoU+hash). | `app/verification/pii_rescan.py`, `tests/test_verification_ver02_ver04_ver05_ver06.py` |

### 4.9. QA — Kiểm thử & Nghiệm thu (`7` mã: #64 – #70)
| # | Mã | Tên chức năng | Prio | Owner | Hiện trạng code | Tiêu chí & Ngưỡng nghiệm thu (`QA-01`) | Bằng chứng kiểm chứng (`Tests / Artifacts`) |
| :-: | :--- | :--- | :---: | :---: | :--- | :--- | :--- |
| 64 | `QA-01` | Ma trận nghiệm thu và ngưỡng chất lượng | `P1` | `CS1` | Tài liệu này (`docs/security/QA-01-acceptance-matrix.md`, nhánh `feat/cs1-core01-qa01`) | Chốt đủ ngưỡng ML/OCR, giới hạn PDF/tài nguyên, Security Gates và trace đủ `75/75` mã trước test cuối. | `docs/security/QA-01-acceptance-matrix.md` |
| 65 | `QA-02` | E2E luồng sản phẩm | `P1` | `SE1` | Đã merge harness live Playwright E2E (`PR #72`); chờ chạy full zero-fallback sau khi nối `BE-06` (`#73`) | Cả 3 loại PDF (Native/Scan/Mixed) + trang 0-PII + chữ viết tay chạy trọn luồng upload → tải PDF sạch. | `frontend/tests/studio.spec.js`, `api-errors.spec.js`, `frontend/tests-live/qa02-live-e2e.spec.js` |
| 66 | `QA-03` | Kiểm thử an toàn redaction độc lập | `P0` | `CS2` | `TODO` (theo dõi tại Issue `#74`, chờ merge `DATA-05` & PR `#48`) | Gate `SG-03`: Chạy **12/12** ca redacted `DATA-05` + audit CLI độc lập (`pdftotext`, `pdfimages`, `qpdf --check`, `strings`, `pikepdf`, `app/verification/cli.py`) + `ADV-12` fail gate. | Chờ chạy trên output của `RED` + biên bản audit `QA-03` |
| 67 | `QA-04` | Kiểm thử quyền truy cập | `P0` | `CS2` | Một phần có ở API tests (`PR #37`, `#38`); bộ 2-account RBAC/IDOR đầy đủ theo dõi tại `#74` | Gate `SG-02`: 2 tài khoản đối kháng kiểm tra IDOR trên mọi URL, session expiry, CSRF, direct `ml-service` call. | `tests/test_phase02_auth_rbac_api.py`, `test_phase02_documents_and_review_api.py` (+ live pentest `#74`) |
| 68 | `QA-05` | Kiểm thử lỗi và tranh chấp tác vụ | `P0` | `CS1` | Đã đóng `#40` (`PR #61`); bộ fault/race suite đầy đủ theo dõi tại Issue `#75` | Gate `SG-05`: PDF lỗi/mã hóa, timeout, `SIGKILL` recovery, sửa review lúc export, xóa tài liệu khi job chạy. | `tests/test_worker_ops03.py`, `test_phase02_lifecycle_exports_ops.py`, `test_pg16_integration.py` (+ `tests/test_qa05_fault_and_races.py`) |
| 69 | `QA-06` | Hiệu năng và chất lượng sử dụng | `P1` | `SE4` | Đang mở **PR `#81`** (`feat/qa-06-performance-usability-benchmark`, Issue `#76`) | Đo latency/RAM theo trang trên CPU mục tiêu (nằm trong limits mục 2.3 & `<= 300s`), so thời gian duyệt vs thủ công. | PR `#81` (chờ benchmark E2E trên container mục tiêu) |
| 70 | `QA-07` | Nghiệm thu phát hành | `P1` | `CS2` | `TODO` (theo dõi tại Issue `#78`, sau Code Freeze `10/01/2027`) | 100% gate `P0`/`SG-01..06` đạt, đủ báo cáo ML/OCR/RED/QA, công bố giới hạn & kịch bản demo tái lập. | `docs/security/QA-07-release-acceptance-report.md` & demo checklist |

### 4.10. OPS — Triển khai & Vận hành (`5` mã: #71 – #75)
| # | Mã | Tên chức năng | Prio | Owner | Hiện trạng code | Tiêu chí & Ngưỡng nghiệm thu (`QA-01`) | Bằng chứng kiểm chứng (`Tests / Artifacts`) |
| :-: | :--- | :--- | :---: | :---: | :--- | :--- | :--- |
| 71 | `OPS-01` | Môi trường và cấu hình phiên bản | `P1` | `SE2` | `DONE` (`PR #6`, `#7`, `#30`, `#64`) | Gate `SG-01`/`SG-06`: Pin deps/models, `check_secrets.py`, global `SafeFormatter`, `Dockerfile` multi-target. | `pyproject.toml`, `config/*`, `scripts/check_secrets.py`, `tests/test_ops01_environment.py` |
| 72 | `OPS-02` | Triển khai demo có đăng nhập | `P1` | `SE2` | Code nền đã merge (`PR #38`, `#61`); theo dõi deploy VPS & CSP tại `#69`, `#77` | Gate `SG-01`/`SG-02`: HTTPS Caddy, out-of-repo `--env-file`, internal network isolation, model version cố định, đo `docker stats` trên local trước khi deploy VPS. | `docker-compose.yml`, `docker/Caddyfile`, `.github/workflows/ci.yml` |
| 73 | `OPS-03` | Giới hạn tài nguyên xử lý | `P0` | `ML1` | Đã merge (`PR #44`) | Sandbox `subprocess.Popen(env={})`, `psutil` RSS cap, timeout kill, deep PDF-bomb validator, không internet egress. | `app/worker/sandbox.py`, `intake_validator.py`, `runner.py`, `tests/test_worker_ops03.py` |
| 74 | `OPS-04` | Quan sát và kiểm tra sức khỏe | `P1` | `SE2` | Đã merge (`PR #38`, `#61` `/ready` schema check); còn `ml-service /ready` & stale lease alert (`#77`) | Gate `SG-06`: `/health`, `/ready`, `/metrics` (admin-only, chặn từ Caddy `403`, 0 raw PII), cảnh báo queue/disk/failed jobs. | `app/api/routes/health.py`, `tests/test_phase02_lifecycle_exports_ops.py` |
| 75 | `OPS-05` | Phát hành, rollback và dọn dữ liệu | `P1` | `SE2` | Đã merge (`PR #38`, `PR #61` đóng `#41`); diễn tập rollback & retention purge theo dõi tại `#77` | Runbook deploy/rollback/retention TTL 7 ngày, quy tắc backup không giữ file đã xóa (`BE-11`), rollback drill đã kiểm thử. | `docs/ops/OPS-05-runbook-rollback-retention.md`, `app/services/retention_service.py`, `tests/test_phase02_lifecycle_exports_ops.py` |
