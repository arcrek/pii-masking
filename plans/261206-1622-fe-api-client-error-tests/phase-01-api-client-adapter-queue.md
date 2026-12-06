---
title: "Giai đoạn 1: Tách apiClient.js, reviewAdapter.js & Upload API ở Queue.jsx"
phase: 1
status: completed
depends_on: []
created: 2026-12-06
---

# Giai đoạn 1: Tách `apiClient.js`, tái cấu trúc `reviewAdapter.js` & nhánh Upload API ở `Queue.jsx`

## Mục tiêu
Cô lập toàn bộ HTTP transport vào một tệp duy nhất `frontend/apiClient.js`, thống nhất biến môi trường `VITE_API_MODE=api|mock` (giữ tương thích ngược `VITE_REVIEW_ADAPTER_MODE`), giữ nguyên 100% chữ ký hàm của `reviewAdapter.js`, và nối gọn nhánh upload PDF ở chế độ `api` trong `Queue.jsx` để bắt và thử lại được lỗi `413`/`422`/`403`/`401`.

## Tệp cần tạo / sửa

1. **[TẠO MỚI] `frontend/apiClient.js`** <!-- Updated: Red Team Review - Fail-closed PROD mode, URL traversal/redirect guard, CSRF allowlist & error sanitization -->
   - **`resolveApiMode(env, { isProd = false } = {})`, `getApiMode()` & `isMockMode()`:** Tách hàm thuần `resolveApiMode` để Node ESM unit test trực tiếp được mọi nhánh; chuẩn hóa chuỗi rỗng trước khi fallback: `const raw = (env?.VITE_API_MODE?.trim() || env?.VITE_REVIEW_ADAPTER_MODE?.trim() || '').toLowerCase()`. `'mock'` → `'mock'`; `'api'` hoặc `'http'` → `'api'`; nếu `raw === ''` thì **fail-closed sang `'api'` khi `isProd === true`** (`import.meta.env.PROD` trong Vite build sản phẩm, giúp `docker/Dockerfile` luôn an toàn dù không đặt `VITE_API_MODE`) và trả `'mock'` chỉ khi ở `dev` (`isProd === false`); giá trị lạ bất kỳ → `'api'`.
   - **5 lớp lỗi có kiểu:**
     - `AuthError` (`status: 401`, mặc định `'Phiên đăng nhập đã hết hạn hoặc bị thu hồi.'`)
     - `ForbiddenError` (`status: 403`, mặc định `'Không có quyền thực hiện hoặc thiếu mã chống giả mạo CSRF.'`)
     - `ConflictError` (`status: 409`, mặc định `'Phiên bản tài liệu đã bị thay đổi bởi phiên khác. Vui lòng tải lại.'`)
     - `PayloadTooLargeError` (`status: 413`, mặc định `'Tệp PDF vượt quá dung lượng tối đa máy chủ cho phép.'`)
     - `ValidationError` (`status: 422`, mặc định `'Dữ liệu không hợp lệ.'`)
   - **`readCsrfToken(cookieString)`:** Đọc cookie `csrf_token`, bọc `decodeURIComponent` trong `try/catch` (trả `null` nếu lỗi format) **và** chỉ chấp nhận ký tự ASCII in được không khoảng trắng `/^[\x21-\x7e]{1,256}$/` (chặn `\r\n`, khoảng trắng, cookie bị hỏng).
   - **`apiRequest(path, { method = 'GET', body, formData } = {})`:**
     - Chặn `/[\u0000-\u001f\u007f\\]/`, `//` và segment chấm (`/(^|\/)\.\.?(\/|$)/` kể cả mã hóa `%2e`); chuẩn hóa bằng `const parsed = new URL(path, 'http://localhost')` và bắt buộc `parsed.origin === 'http://localhost' && parsed.pathname.startsWith('/api/v1/')` (sai ném `ForbiddenError`).
     - Chặn truyền đồng thời `body` và `formData`.
     - Chuẩn hóa method: `const upperMethod = String(method || 'GET').trim().toUpperCase()`. Bảo vệ CSRF bằng allowlist method an toàn: khi `!['GET', 'HEAD', 'OPTIONS'].includes(upperMethod)` bắt buộc có `readCsrfToken()`, nếu thiếu ném ngay `ForbiddenError` (fail-closed, **không** gọi `fetch`), và gắn header `'X-CSRF-Token': csrf`.
     - Nếu có `formData`: gửi `body: formData` và **tuyệt đối không** đặt `'Content-Type'` (để trình duyệt tự gắn `multipart/form-data; boundary=...`). Nếu là JSON `body !== undefined`: gắn `'Content-Type': 'application/json'` và `JSON.stringify(body)`.
     - Luôn gọi `fetch(path, { method: upperMethod, credentials: 'include', redirect: 'error', headers, body: payload })` (chặn tự động chuyển hướng 3xx sang `/login/` hay rò rỉ PDF/CSRF).
     - Khi `!res.ok`: cố gắng đọc JSON lỗi (`const errPayload = await res.json().catch(() => null)`). **Tuyệt đối không phản chiếu `errPayload.message` cho `5xx` và `401`** (luôn dùng thông điệp mặc định an toàn); với `403` / `409` / `413` / `422` thì `.trim()`, loại bỏ ký tự điều khiển và cắt ngắn tối đa `240` ký tự trước khi truyền vào lớp lỗi (nếu rỗng dùng thông điệp mặc định).
     - Trả `null` nếu `res.status === 204`, ngược lại `res.json()`.

2. **[CẬP NHẬT] `frontend/reviewAdapter.js`** <!-- Updated: Red Team Review - Complete Queue/Studio contract fields, 204 null guard & docId safety -->
   - Xóa hàm `httpRequest`, `readCsrfToken` và định nghĩa 4 lớp lỗi trùng lặp khỏi `reviewAdapter.js`.
   - Import và **re-export** từ `./apiClient.js`: `AuthError`, `ForbiddenError`, `ConflictError`, `PayloadTooLargeError`, `ValidationError`, `readCsrfToken`, `resolveApiMode`, `getApiMode`, `isMockMode` (đồng thời giữ alias `getAdapterMode = getApiMode`, `isMockAdapterMode = isMockMode` để 100% test & component cũ không gãy).
   - Đổi mọi nhánh `isMockAdapterMode()` sang `isMockMode()`, thay mọi lời gọi `httpRequest(...)` bằng `apiRequest(...)`.
   - Chặn `docId === '.' || docId === '..'` (ném `ValidationError`) trước khi nội suy vào `/api/v1/documents/${encodeURIComponent(docId)}/...`.
   - Bảo vệ `listReviewDocuments()` trước giá trị `null` khi `204`: `const rawList = Array.isArray(data?.documents) ? data.documents : Array.isArray(data) ? data : []`.
   - Thêm hàm **`fromBackendDocumentStatus(rawStatus)`** & **`normalizeQueueDocument(raw, fallbackFile)`**: <!-- Updated: Validation Session 1 - Queue status & schema normalization -->
     - Map 2 chiều từ `DocumentStatus` backend (`app/contracts/api.py`): `'PENDING_INTAKE'` → `'processing'`, `'ANALYZED'` → `'review_ready'`, `'REDACTED'` → `'dlp_verified'`, `'REJECTED'` → `'page_error'` (bất kỳ giá trị lạ nào fallback an toàn về `'processing'`).
     - Chuẩn hóa đầy đủ trường cho cả `Studio.jsx` (`#sampleDocSelect`) lẫn `Queue.jsx`: `id: raw.id ?? raw.document_id`, `filename: String(raw.filename ?? fallbackFile?.name ?? '')`, `title: String(raw.title ?? raw.filename ?? fallbackFile?.name ?? '')`, `uploader: String(raw.uploader ?? 'Tài khoản phiên hiện tại')`, `uploadedAt: raw.uploadedAt ?? raw.uploaded_at ?? raw.created_at ?? 'Vừa tải lên'`, `pageType: raw.pageType ?? raw.page_type ?? 'MIXED'`, `processedPages = Math.max(0, Number(raw.processedPages ?? raw.processed_pages ?? 0) || 0)`, `totalPages = Math.max(1, Number(raw.totalPages ?? raw.total_pages ?? raw.pageCount ?? raw.page_count ?? 1) || 1)`, `pageCount: totalPages`, `fileSizeKb` tính từ `raw.fileSizeKb ?? raw.file_size_kb ?? (raw.file_size_bytes != null ? Math.max(1, Math.round(Number(raw.file_size_bytes) / 1024)) : (fallbackFile ? Math.max(1, Math.round(fallbackFile.size / 1024)) : 1))`, `status`, `jobId: raw.jobId ?? raw.job_id ?? null`.
   - Thêm hàm **`uploadReviewDocument(file)`**:
     - Ở chế độ `api`: tạo `const formData = new FormData(); formData.append('file', file)`, gọi `apiRequest('/api/v1/documents', { method: 'POST', formData })` và trả về qua `normalizeQueueDocument(data, file)`.
     - Ở chế độ `mock`: trả về object mô tả nhẹ nhàng khớp dữ liệu Queue hiện tại (không thêm tính năng mock mới).

3. **[CẬP NHẬT] `frontend/App.jsx`, `frontend/Queue.jsx` & `frontend/studio.css`** <!-- Updated: Red Team Review - Complete 401 purge/race guard, Landing defer, Queue retry/concurrency/25MB alignment -->
   - Trong `App.jsx`:
     - Trì hoãn `init()` cho đến khi `Object.hasOwn(screens, view)` (không tự gọi `/api/v1/*` ngay ở trang `<Landing />` công khai).
     - Thêm `authExpiredRef = useRef(false)`. Trong `handleAdapterError` khi `err instanceof AuthError`: đặt `authExpiredRef.current = true`, tăng `loadSeqRef.current`, xóa sạch toàn bộ state nhạy cảm (`activeDocRef.current = null`, `activeDocIdRef.current = ''`, `selectedByDocRef.current = {}`, `clearHistory()`, `setActiveDoc(null)`, `setActiveDocId('')`, `setDocList([])`, `setDocuments([])`, `setSelectedByDoc({})`, `setMessage(null)`, `setAuthExpired(true)`). Kiểm tra `if (authExpiredRef.current) return` trong `init()`, `fetchAndActivateDoc()`, `enqueueMutation()`, `stepHistory()`, `retryPage()`, `lock()` để các request đang bay không thể làm sống lại phiên đã bị thu hồi.
     - Khởi tạo `documents` bằng `isMockMode() ? initialDocuments : []`; ở chế độ `api`, đồng bộ `setDocuments(list)` từ kết quả `listReviewDocuments()` trong `init()`.
     - Render `{view === 'queue' && !authExpired && <Queue ... />}` và `{view === 'policy' && !authExpired && <Policy ... />}` giống `Studio` và `Dlp`.
     - Truyền `isMockMode={mockMode}` và `onAuthExpired={handleAdapterError}` (giữ nguyên object `err`) xuống `<Queue />`.
   - Trong `Queue.jsx`:
     - Bảo vệ `Badge`: `const meta = statuses[status] || statuses.processing` để không bao giờ crash nếu gặp trạng thái lạ.
     - Khóa nút và hàm `retry(doc)` cục bộ phía sau `isMockMode` (không cho phép giao diện tự biến tài liệu bị server `REJECTED` thành `'review_ready'` ở chế độ `api`).
     - Thêm state `uploading` (`boolean`), `uploadError` (`string | null`), `lastFailedFileRef = useRef(null)`, và `uploadingRef = useRef(false)`.
     - Đồng bộ giới hạn kích thước tệp cục bộ & chữ hiển thị về **`25 MB`** khớp với `config/system_config.py:65` (`<= 25 * 1024 * 1024`, `"tối đa 25 MB"`).
     - Trong `add(file)`: chặn sớm `if (!file || uploadingRef.current) return` để ngăn gửi song song từ dropzone hoặc double-click.
     - Nếu `isMockMode`: giữ nguyên hành vi thêm vào `documents` cục bộ ngay lập tức (không thêm mock feature mới).
     - Nếu `!isMockMode`: bọc bằng `try / catch / finally`:
       - Đặt `uploadingRef.current = true; setUploading(true); setUploadError(null); lastFailedFileRef.current = file`, gọi `await uploadReviewDocument(file)`.
       - Thành công: xóa `lastFailedFileRef.current = null`, thêm vào đầu danh sách `documents` và `notify(...)`.
       - Thất bại: nếu `err instanceof AuthError` thì đặt `lastFailedFileRef.current = null` rồi gọi `onAuthExpired?.(err)`, ngược lại gán `setUploadError(err.message)` cho mọi lỗi `413` / `422` / `403` / lỗi mạng.
       - `finally`: đặt lại `uploadingRef.current = false; setUploading(false)`.
     - Trong JSX của `Queue.jsx`:
       - Nút `#uploadPrimaryBtn` và `#retryUploadBtn` đều `disabled={uploading}`.
       - Khi `uploadError` khác `null`, render banner `#queueUploadErrorBanner` (`className="page-warning-strip page-warning-strip--danger"`, `role="alert"`) hiển thị thông báo lỗi và nút `#retryUploadBtn` (*"Thử lại tải lên"*, gọi lại `add(lastFailedFileRef.current)`).

## Kiểm chứng giai đoạn 1

1. **Kiểm tra ranh giới tĩnh `fetch(` (sandboxed):**
   - `Select-String -Path frontend\*.js,frontend\*.jsx,frontend\login\*.jsx -Pattern "fetch\("` chỉ được phép khớp bên trong `frontend\apiClient.js`.
2. **Kiểm tra unit test Node ESM (sandboxed):**
   - Kiểm tra `resolveApiMode(env, { isProd })`: `'api'`, `'mock'`, `''`, `undefined`, chuỗi rỗng khi `isProd: true` (fail-closed `'api'`), fallback khi `VITE_API_MODE=''` & `VITE_REVIEW_ADAPTER_MODE='http'`.
   - Kiểm tra `apiRequest`: chặn `..`/`\`/ký tự điều khiển/`//`, chặn redirect (`redirect: 'error'`), cho phép HTTP method viết thường (vẫn bắt buộc CSRF), từ chối cookie CSRF có khoảng trắng/ký tự điều khiển/lỗi `decodeURIComponent`, thiếu `csrf_token` fail-closed `403` với `fetchCallCount === 0`, `FormData` không tự gắn `Content-Type`, không phản chiếu `errPayload.message` cho `5xx`/`401` + cắt ngắn/sanitize cho `403`/`409`/`413`/`422`.
   - Kiểm tra `reviewAdapter.js`: giữ nguyên toàn bộ export & logic map `PROPOSED`/`MANUAL`, kiểm tra `fromBackendDocumentStatus` + `normalizeQueueDocument` (`title`, `pageCount`, `created_at`, `file_size_bytes`, `204 null` guard, chặn `docId === '..'`), và chạy nhánh `api` của `uploadReviewDocument(file)` qua `module.registerHooks` (xác nhận gửi `FormData` tới `POST /api/v1/documents`).
3. **Build Vite cả 2 chế độ (sandboxed):**
   - `$env:VITE_API_MODE = 'mock'; npm --prefix frontend run build` → thoát mã `0` (`dist/assets/sampleDocuments-*.js` tách chunk riêng).
   - `Remove-Item Env:VITE_API_MODE -ErrorAction SilentlyContinue; $env:VITE_API_MODE = 'api'; npm --prefix frontend run build` (và bản mặc định không đặt `VITE_API_MODE` khi build production) → thoát mã `0` (`sampleDocuments` không bị gộp vào `index-*.js`).
   - Dọn `Remove-Item Env:VITE_API_MODE -ErrorAction SilentlyContinue`.
