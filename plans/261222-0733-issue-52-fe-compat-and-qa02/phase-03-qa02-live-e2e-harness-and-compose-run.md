---
phase: 3
title: "Xây dựng Harness & Chạy Nghiệm thu QA-02 E2E Không Mock trên Docker Compose Local"
status: in_progress
priority: P1
effort: "3h"
dependencies: [2]
---

# Phase 3: Xây dựng Harness & Chạy Nghiệm thu `QA-02` E2E Không Mock trên Docker Compose Local

## Goal

Xây dựng bộ kiểm thử Playwright `QA-02` không mock tách biệt hoàn toàn khỏi CI mock/API (`frontend/tests-live/qa02-live-e2e.spec.js` + `frontend/playwright.live.config.js`), xác minh không ảnh hưởng `test:e2e`/`test:e2e:api`, và chuẩn hóa quy trình chạy nghiệm thu thật trên Docker Compose local khi `#60`/`#61`/`#63`/`#64`, `SE3 OCR` & `SE4 Redaction Engine` đã lên `main`.

## Files to Create / Modify <!-- Red Team 2026-12-22: F5 -->

- Create: `frontend/playwright.live.config.js`
- Create: `frontend/tests-live/qa02-live-e2e.spec.js`
- Modify: `frontend/package.json` (thêm script `"test:e2e:live": "playwright test -c playwright.live.config.js"`)
- Modify: `frontend/.gitignore` (bổ sung `test-results-live/`)
- Modify: `.dockerignore` (loại trừ `frontend/tests-live/`, `frontend/test-results-live/`, `frontend/playwright.live.config.js` khỏi image build context)

## Tasks & Steps

1. **Tạo `frontend/playwright.live.config.js`, cấu hình ignore an toàn & thêm script `test:e2e:live` trong `frontend/package.json`:** <!-- Red Team 2026-12-22: F5 --> <!-- Peer Review 2026-12-22: R5 -->
   - Cấu hình `testDir: './tests-live'` và `outputDir` mặc định trỏ ra **ngoài repo** (ví dụ `path.join(os.tmpdir(), 'pii-qa02-results')` hoặc `QA02_OUTPUT_DIR`) để không bao giờ lưu artifact/trace PII/JWT vào workspace.
   - Đặt `workers: 1`, `retries: 0`, **`timeout: Number(process.env.QA02_TEST_TIMEOUT_MS || 300_000)`** (300 giây / 5 phút, khớp ước tính OCR/ML thật ~2–4 phút), `expect: { timeout: 15_000 }`, và **`trace: process.env.QA02_TRACE === '1' ? 'retain-on-failure' : 'off'`** (mặc định `'off'` để tránh lưu mật khẩu login, cookie JWT và PDF chưa redaction trong trace ZIP).
   - Cập nhật `frontend/.gitignore` thêm `test-results-live/` và `.dockerignore` thêm `frontend/tests-live/`, `frontend/test-results-live/`, `frontend/playwright.live.config.js`.
   - Cấu hình `use.baseURL: process.env.QA02_BASE_URL || 'http://127.0.0.1:8000'`, không khai báo `webServer` (trỏ thẳng vào stack Docker Compose đang chạy; khi chạy môi trường QA cô lập `-p pii-qa02` sẽ đặt `QA02_BASE_URL=http://127.0.0.1:18000`).
   - Chỉ cấu hình 1 project `desktop` (`viewport: { width: 1440, height: 900 }`) theo quyết định đã chốt.
   - Thêm `"test:e2e:live": "playwright test -c playwright.live.config.js"` vào `frontend/package.json`.

2. **Viết `frontend/tests-live/qa02-live-e2e.spec.js` (0 mật khẩu cứng, đọc từ biến môi trường):** <!-- Red Team 2026-12-22: F4, F6, F8, F11 --> <!-- Peer Review 2026-12-22: R1, R5, R6 -->
   - Đặt 2 hằng số timeout polling riêng để dễ kiểm soát và chuẩn đoán chậm theo từng pha:
     - `ANALYZE_POLL_TIMEOUT_MS = Number(process.env.QA02_ANALYZE_TIMEOUT_MS || 150_000)` (chờ `ANALYZED` / `'Chờ duyệt PII'`).
     - `EXPORT_POLL_TIMEOUT_MS = Number(process.env.QA02_EXPORT_TIMEOUT_MS || 120_000)` (chờ Export + kiểm định `VER-*`).
   - Đọc credentials từ `process.env.QA02_REVIEWER_USER` (mặc định `'reviewer'`), `QA02_REVIEWER_PASSWORD` (fallback `DEMO_REVIEWER_PASSWORD`), `QA02_OTHER_USER` (mặc định `'demo_user'`), `QA02_OTHER_PASSWORD` (fallback `DEMO_USER_PASSWORD`); ném lỗi hướng dẫn rõ nếu thiếu mật khẩu.
   - Dùng fixture PDF thật từ `evaluation/gold_suite/pdfs/`: `GOLD-NATIVE-VN-01.pdf` (native), **`GOLD-SCAN-VN-01.pdf`** (scanned thật — không dùng `GOLD-ROTATED-90-VN-01.pdf` làm ca scanned vì file đó mang `doc_type: "native"`), `GOLD-MIXED-VN-01.pdf` (mixed), và thêm buffer `%PDF-1.4` tổng hợp 2 trang sạch không PII ở Ca 4.
   - Cài helper `try/finally` tự dọn sạch mọi tài liệu test đã tạo và helper `reviewAllPages(page)` để duyệt trọn bộ nhiều trang (vì `#acceptAllBtn` tại `Studio.jsx:297-308` chỉ đánh dấu các vùng thuộc trang hiện tại `safePageNumber`): đọc tổng số trang từ `#pageIndicator`, lặp `1..pageCount`, **chờ `#pageViewStatus` hiển thị `"Đã ghi nhận xem trang ${p}"`** (tránh race điều kiện trên `#reviewedPagesCount`), bấm `#acceptAllBtn` nếu trang còn vùng chờ, rồi bấm `#nextPageBtn` tới hết trang cuối trước khi bấm `#lockRevisionBtn`.
   - Khai báo helper `assertLiveVerificationPassed(page)` **tách rõ 2 mức kết quả** (gắn biến `ALLOW_PARTIAL_VERIFICATION = process.env.QA02_ALLOW_PARTIAL_VERIFICATION === '1'`):
     - Lưu ý **`VER-05`** là orchestrator tổng hợp kết quả trong `app/verification/runner.py`: kiểm chứng trạng thái tổng hợp `overall_status === 'PASS'` + `#downloadExportBtn` enabled, **không** mặc định đòi một hàng độc lập mang mã `VER-05` trong `#dlpVerificationChecks`.
     - **Mức 2 — `QA-02 nghiệm thu chính thức` (MẶC ĐỊNH khi `QA02_ALLOW_PARTIAL_VERIFICATION !== '1'`):** bắt buộc có mặt đủ toàn bộ các chốt cuối cùng **`VER-01`, `VER-02`, `VER-03`, `VER-04`, `VER-06`** trong `#dlpVerificationChecks`, 100% các hàng đang render đều có trạng thái `PASS`, và tổng hợp (`VER-05`) là `PASS` (`#downloadExportBtn` enabled). Nếu backend chưa trả `VER-04`, helper **phải ném lỗi FAIL** (cấm báo PASS giả).
     - **Mức 1 — `Compatibility smoke test` (CHỈ chạy khi đặt tường minh `QA02_ALLOW_PARTIAL_VERIFICATION=1`):** chỉ kiểm các chốt backend hiện hỗ trợ (`VER-01`, `VER-02`, `VER-03`, `VER-06`) + 100% các hàng đang render đều `PASS` + tổng hợp (`VER-05`) là `PASS`; đồng thời ghi log cảnh báo rõ đây mới là **Compatibility smoke test**, còn **`QA-02` nghiệm thu chính thức vẫn ở trạng thái `BLOCKED` / `PENDING`**.
   - Triển khai 4 kịch bản live khớp Sprint W07 Phase 2 & Phase 8:
     1. **Ca 1 — Native PDF song ngữ (`GOLD-NATIVE-VN-01.pdf` — Accept + Manual + Reject):** <!-- Peer Review 2026-12-22: R6, R7 --> Đăng nhập `/login/` bằng `reviewer` (đồng thời assert response headers bảo mật `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, `Content-Security-Policy`) → Upload PDF → chờ polling `FE-04` tối đa `ANALYZE_POLL_TIMEOUT_MS` chuyển `'Chờ duyệt PII'` (`ANALYZED`) → mở Studio kiểm tra ảnh preview + bounding box → khoanh 1 vùng thủ công (`FE-09`) + chạy `reviewAllPages(page)` duyệt hết vùng chờ trên mọi trang → **sau `reviewAllPages(page)`**, chọn 1 vùng `auto` (`provenance === 'auto'`), bấm `#keepField` (**Reject** — `"Giữ nguyên"`), chờ `PATCH /api/v1/documents/{docId}/review` thành công, assert `#cntRejected` `>= 1` trên UI (state frontend `rejected`/`accepted` + `provenance: 'manual'`), và kiểm chứng trên raw response `GET /api/v1/documents/{docId}/review` (tầng Backend API `app/services/review_service.py` & `reviewAdapter.js:118-135`) có vùng mang `status === 'REJECTED'` cùng các vùng `status === 'ACCEPTED'` và/hoặc `'MANUAL'` đã lưu bền vững trước khi khóa → Lock (`FE-10`) → Trigger Export (`FE-11`) → chờ tối đa `EXPORT_POLL_TIMEOUT_MS` và chạy `assertLiveVerificationPassed(page)` → tải PDF và kiểm tra kích thước > 0 + header `%PDF-`.
     2. **Ca 2 — Scanned PDF thật (`GOLD-SCAN-VN-01.pdf`):** Upload → **chờ polling `FE-04` (`ANALYZE_POLL_TIMEOUT_MS`) chuyển `'Chờ duyệt PII'` (`ANALYZED`) trước rồi mới assert** cột phân loại hiển thị `'SCANNED'` → mở Studio kiểm tra bounding box → chạy `reviewAllPages(page)` + Lock → Trigger Export → chờ tối đa `EXPORT_POLL_TIMEOUT_MS` và chạy `assertLiveVerificationPassed(page)` → tải PDF hợp lệ.
     3. **Ca 3 — Mixed PDF (`GOLD-MIXED-VN-01.pdf`):** Upload → **chờ `ANALYZED` (`'Chờ duyệt PII'`, `ANALYZE_POLL_TIMEOUT_MS`) trước rồi mới assert** cột phân loại `'MIXED'` → mở Studio kiểm tra cảnh báo `OCR-08` (nếu có) hiển thị an toàn → chạy `reviewAllPages(page)` + Lock → Trigger Export → chờ tối đa `EXPORT_POLL_TIMEOUT_MS` và chạy `assertLiveVerificationPassed(page)` → tải PDF hợp lệ.
     4. **Ca 4 — Multi-page Lock Gate, RBAC cách ly 2 tài khoản (`403` Read+Write) & Xóa tài liệu (`FE-12`):**
        - Upload PDF tổng hợp 2 trang sạch không PII (bảo đảm kiểm chứng thật Lock Gate khi trang 2 chưa xem) → xác nhận `#lockRevisionBtn` bị khóa khi trang 2 chưa mở xem → dùng `reviewAllPages(page)` xem/duyệt đủ 2 trang → Lock (`FE-10`) + Export thành công.
        - **Giữ nguyên 1 hồ sơ + export đang tồn tại của `reviewer`**, mở `browser.newContext()` độc lập, đăng nhập `demo_user` → xác nhận không thấy tài liệu của `reviewer` trên Queue → gọi trực tiếp **cả GET và mutating endpoints kèm CSRF token** tới tài nguyên của `reviewer`: `GET /api/v1/documents/{docId}/review`, `/exports`, `/exports/{exportId}/download`, `/verification`, `/jobs`, `/pages/1/preview` và `PATCH /review`, `POST /review/lock`, `POST /exports`, `DELETE /documents/{id}` — assert **tất cả đều trả `403`** (khớp `app/security/rbac.py:45-78`).
        - Quay lại phiên `reviewer` → xóa hồ sơ bằng xác nhận inline (`FE-12`) → xác nhận biến mất khỏi Queue và `GET /api/v1/documents/{docId}/review` trả `404`.
   - Kiểm tra `0` `pageerror` và `0` console error `5xx` ngoài dự kiến trong cả 4 ca.

3. **Kiểm chứng cô lập CI (chạy được ngay không cần Docker Compose):**
   - Xác nhận `test:e2e -- --list` và `test:e2e:api -- --list` **không** thu gom `tests-live/qa02-live-e2e.spec.js`.
   - Xác nhận `test:e2e:live -- --list` liệt kê đúng 4 test trên project `desktop`.
   - Chạy lại đủ 5 cổng CI local (`test:unit`, `build`, `test:e2e -- --workers=1`, `test:e2e:api -- --workers=1`, `check_secrets.py`).

4. **Cổng chạy nghiệm thu Live Docker Compose (thực thi sau khi PR `#60`, `#61`, `#63`, `#64`, `SE3 OCR` & `SE4 Redaction Engine` `app/redaction/engine.py` đã lên `main`):** <!-- Red Team 2026-12-22: F3, F6, F12 --> <!-- Peer Review 2026-12-22: R1, R2 -->
   - Tạo env file **ngoài repo** (ví dụ `$env:TEMP\pii-local.env`, tuyệt đối không tạo `.env` trong workspace) với `JWT_SECRET_KEY`, `POSTGRES_PASSWORD`, `ML_SERVICE_TOKEN` đủ mạnh (`>= 32` ký tự) và set biến PowerShell `$env:DEMO_REVIEWER_PASSWORD` / `$env:DEMO_USER_PASSWORD` (khớp với biến truyền vào `test:e2e:live`).
   - **Bước tiền kiểm an toàn dữ liệu & volume (BẮT BUỘC — tuyệt đối không xóa dữ liệu local dev):**
     1. Kiểm tra stack và volume hiện có trước khi thao tác: `docker compose ps -a` và `docker volume ls --filter name=pii-masking`.
     2. **Tuyệt đối không** chạy lệnh xóa volume trên stack/volume dev mặc định (`pii-masking_postgres_data`) khi chưa có bản sao lưu.
     3. **Chế độ khuyến nghị — Môi trường QA cô lập (`-p pii-qa02`):** <!-- Peer Review 2026-12-22: R2, R8 --> tạo file override tạm **ngoài repo** tại `$env:TEMP\pii-qa02.override.yml`, **luôn giữ override `container_name` riêng cho QA** (`pii-qa02-postgres`, `pii-qa02-api`, `pii-qa02-worker`, `pii-qa02-ml-service` — hoạt động trên mọi phiên bản Compose v2, không phụ thuộc `!override`; lưu ý container đã `stop` vẫn giữ tên nên không dùng `stop` để giải quyết trùng `container_name`), và ghi đè port host của `api` bằng `ports: !override ["127.0.0.1:18000:8000"]` (trỏ `$env:QA02_BASE_URL = 'http://127.0.0.1:18000'`), giúp QA-02 dùng named volume riêng `pii-qa02_postgres_data` và port `18000` mà không đụng stack dev hay `postgres_data` cục bộ. Nếu bản Docker Compose cũ không hỗ trợ `!override` cho `ports`, giữ nguyên override `container_name` riêng cho QA và chỉ dừng dịch vụ đang chiếm host port `8000` (hoặc dùng bản copy compose tạm ngoài repo đổi sang `18000:8000`). **Bắt buộc** chạy `docker compose -p pii-qa02 -f docker-compose.yml -f "$env:TEMP\pii-qa02.override.yml" --env-file "$env:TEMP\pii-local.env" config` để xác nhận cấu hình đã merge không còn xung đột `container_name` hoặc port trước khi khởi động.
     4. **Backup bắt buộc trước bất kỳ reset nào có dữ liệu:** nếu vì lý do đặc biệt phải reset stack dev mặc định đang có dữ liệu, bắt buộc xuất dump trước: `docker compose exec -T postgres pg_dump -U pii_masking pii_masking > "$env:TEMP\pii-backup-$(Get-Date -Format yyyyMMdd-HHmmss).sql"`. **Chỉ được phép chạy xóa volume** khi đã xác nhận rõ lệnh nhắm đúng project QA cô lập `-p pii-qa02` có thể xóa:
        - `docker compose -p pii-qa02 -f docker-compose.yml -f "$env:TEMP\pii-qa02.override.yml" --env-file "$env:TEMP\pii-local.env" down -v`
   - Dựng stack QA cô lập sạch và chờ readiness đủ 3 dịch vụ (**bắt buộc dùng `--build`** sau mỗi lần sửa `frontend/` vì Stage 1 `frontend-builder` trong `docker/Dockerfile` tự chạy `npm ci && npm run build` để đóng gói `/app/frontend/dist` vào image `api`):
     - `docker compose -p pii-qa02 -f docker-compose.yml -f "$env:TEMP\pii-qa02.override.yml" --env-file "$env:TEMP\pii-local.env" up --build -d`
     - Kiểm tra đủ 3 cổng sẵn sàng trước khi seed/test:
       1. `http://127.0.0.1:18000/ready` (hoặc `QA02_BASE_URL/ready`) trả `200`.
       2. `docker compose -p pii-qa02 -f docker-compose.yml -f "$env:TEMP\pii-qa02.override.yml" --env-file "$env:TEMP\pii-local.env" exec ml-service curl -sf http://localhost:8001/ready` trả `200` (tránh cold-start/timeout ML giả).
       3. `docker compose -p pii-qa02 -f docker-compose.yml -f "$env:TEMP\pii-qa02.override.yml" --env-file "$env:TEMP\pii-local.env" ps worker` đang trạng thái `Up`.
     - Seed user bằng cách **truyền `-e` trực tiếp** từ shell (`docker-compose.yml` không map `DEMO_*_PASSWORD` vào container `api`):
       - `docker compose -p pii-qa02 -f docker-compose.yml -f "$env:TEMP\pii-qa02.override.yml" --env-file "$env:TEMP\pii-local.env" exec -e DEMO_REVIEWER_PASSWORD="$env:DEMO_REVIEWER_PASSWORD" -e DEMO_USER_PASSWORD="$env:DEMO_USER_PASSWORD" api python3 scripts/seed_demo_users.py --apply-db`
       - Xác nhận stdout in rõ `source: env` cho cả `reviewer` và `demo_user` (tuyệt đối không dùng random generated password).
   - **Phân định trạng thái nghiệm thu (`VER-04` / `app/worker/stages/verify_subprocess.py:58-62` & `VER-05` / `app/verification/runner.py`):**
     - Hiện tại trên PR #63, `app/worker/stages/verify_subprocess.py:58-62` chưa truyền `expected_page_boxes` và `require_full_suite=True` vào `run_verification()`, nên `VER-04` chưa được phát ra.
     - Trong khi chờ BE-06 hoàn tất truyền `VER-04`, có thể chạy **Compatibility smoke test** với `$env:QA02_ALLOW_PARTIAL_VERIFICATION = '1'` (`VER-01`, `VER-02`, `VER-03`, `VER-06` + tổng hợp `VER-05` PASS), nhưng trên báo cáo Phase 8 (`plans/reports/261223-sprint-w07-phase2-core-mvp-closure-report.md`) **bắt buộc ghi rõ trạng thái `QA-02` là `BLOCKED` / `PENDING`** (chưa đánh dấu hoàn thành).
     - Chỉ khi chạy chế độ mặc định (không đặt `QA02_ALLOW_PARTIAL_VERIFICATION=1`) và pass đủ **`VER-01`, `VER-02`, `VER-03`, `VER-04`, `VER-06` + tổng hợp `VER-05` PASS**, mới được nghiệm thu **`QA-02` chính thức PASS**.
   - Chạy `npm --prefix frontend run test:e2e:live` và kiểm tra `docker compose -p pii-qa02 logs` không rò rỉ raw PII/token, đồng bộ kết quả (rõ mức Smoke vs Chính thức) sang báo cáo Phase 8.

## Todo

- [x] Tạo `frontend/playwright.live.config.js` (`desktop` only, `testDir: './tests-live'`, `outputDir` ngoài repo, `timeout: 300_000`, mặc định `trace: 'off'`) và script `test:e2e:live` trong `frontend/package.json`.
- [x] Cập nhật `frontend/.gitignore` (`test-results-live/`) và `.dockerignore` (loại trừ `tests-live/`, `test-results-live/`, `playwright.live.config.js`).
- [x] Tạo `frontend/tests-live/qa02-live-e2e.spec.js` với 4 ca `QA-02` không mock (`GOLD-NATIVE-VN-01` có cả Reject 1 vùng sau `reviewAllPages`, `GOLD-SCAN-VN-01`, `GOLD-MIXED-VN-01`, PDF 2 trang Lock/RBAC `403`/Delete), `ANALYZE_POLL_TIMEOUT_MS`/`EXPORT_POLL_TIMEOUT_MS`, và helper 2 mức `assertLiveVerificationPassed`.
- [x] Xác nhận `test:e2e` & `test:e2e:api` không thu gom `tests-live/`, `test:e2e:live -- --list` nhận đủ 4 ca, và 5/5 cổng CI + `check_secrets.py` pass.
- [ ] *(Sau khi `#60`/`#61`/`#63`/`#64`, `SE3 OCR` & `SE4 Redaction Engine` lên `main`)* Kiểm tra stack/volume hiện có, dựng môi trường QA cô lập `-p pii-qa02` (không đụng `postgres_data` dev), kiểm tra readiness 3 dịch vụ, seed user qua `exec -e` (`source: env`), chạy `test:e2e:live` và ghi nhận đúng mức (`Compatibility smoke` vs `QA-02 chính thức`) + `0` raw PII/token trong log.

## Verification

```powershell
$pm = "C:\Users\PC\Documents\Final Project\pii-masking"
# 1. Kiểm chứng cô lập CI (chạy ngay không cần Docker)
npm --prefix "$pm\frontend" run test:e2e -- --list
npm --prefix "$pm\frontend" run test:e2e:api -- --list
npm --prefix "$pm\frontend" run test:e2e:live -- --list
python "$pm\scripts\check_secrets.py" --path "$pm"

# 2. Chạy nghiệm thu live trên môi trường QA cô lập -p pii-qa02 (sau khi các PR phụ thuộc đã lên main)
# $env:QA02_BASE_URL = "http://127.0.0.1:18000"
# $env:QA02_REVIEWER_PASSWORD = "<from $env:TEMP\pii-local.env>"
# $env:QA02_OTHER_PASSWORD = "<from $env:TEMP\pii-local.env>"
# # Mặc định: QA-02 nghiệm thu chính thức (đòi đủ VER-01, VER-02, VER-03, VER-04, VER-06 + overall VER-05 PASS)
# # Nếu BE-06 chưa nối VER-04: chỉ chạy Compatibility smoke với $env:QA02_ALLOW_PARTIAL_VERIFICATION = "1" (và ghi QA-02 = BLOCKED/PENDING)
# npm --prefix "$pm\frontend" run test:e2e:live
```

## Success Criteria

- `test:e2e` và `test:e2e:api` hoàn toàn miễn nhiễm với `tests-live/`, pass 100% trong CI không cần backend.
- `test:e2e:live` liệt kê sạch 4 ca; Ca 1 kiểm chứng cả Accept All, Manual box và Reject 1 vùng được lưu trước khi Lock; cô lập stack QA `-p pii-qa02` không làm mất dữ liệu `postgres_data` dev; phân tách rõ `Compatibility smoke test` vs `QA-02 nghiệm thu chính thức` (đòi đủ `VER-04` + tổng hợp `VER-05` `PASS`), `0` console error `5xx`, `0` secret trong repo, và `0` raw PII trong log.

## Risks

- **Rủi ro:** Cold-start `ml-service` hoặc OCR trang scan/mixed trên CPU chạy lâu làm hết timeout Playwright, hoặc chạy `docker compose` nhầm stack dev làm mất dữ liệu `postgres_data`.
- **Giảm thiểu:** Đặt `timeout: 300_000`, `ANALYZE_POLL_TIMEOUT_MS = 150_000`, `EXPORT_POLL_TIMEOUT_MS = 120_000`, `workers: 1` trong `playwright.live.config.js`; luôn kiểm tra `api /ready == 200`, `ml-service /ready == 200`, `worker == Up`; và luôn cô lập project `-p pii-qa02` + file override ngoài repo trước khi chạy.
