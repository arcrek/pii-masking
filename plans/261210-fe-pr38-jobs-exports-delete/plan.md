---
title: "FE-04, FE-11, FE-12 — Nối API Jobs, Exports, Verification & Delete (PR #38)"
description: "Đồng bộ origin/main (fb88166) và nối FE-04 (/jobs polling), FE-11 (/exports, /verification & tải PDF fail-closed), FE-12 (DELETE /documents/{id}) hoàn toàn trong frontend/."
status: completed
priority: P1
effort: "1d"
branch: feat/fe-pr38-jobs-exports-delete
tags: [frontend, fe-04, fe-11, fe-12, pr-38, testing]
created: 2026-12-10
---

# FE-04, FE-11, FE-12 — Nối API Jobs, Exports, Verification & Delete (PR #38)

## Phạm vi & Ràng buộc
- **Trong phạm vi:** Chỉ chỉnh sửa trong `frontend/` (`apiClient.js`, `reviewAdapter.js`, `Queue.jsx`, `Dlp.jsx`, `App.jsx`, `studio.css`, `unit/apiClient.test.js`, `tests/api-errors.spec.js`) và `plans/`.
- **Ngoài phạm vi:** Không sửa Python backend/Alembic/Docker/OPS (không vá Issue #40/#41); không cài thêm gói npm; giữ nguyên hành vi mock mode (`38/38` mock E2E).

## Tiêu chí nghiệm thu
- [x] Nhánh `feat/fe-pr38-jobs-exports-delete` tạo từ `origin/main` (`fb88166`).
- [x] Duy nhất 1 điểm gọi `fetch(` tại `frontend/apiClient.js` (`executeApiFetch`), giữ CSRF fail-closed.
- [x] `npm --prefix frontend run test:unit` pass 19/19 (7 suites).
- [x] `npm --prefix frontend run build` thoát mã 0.
- [x] `npm --prefix frontend run test:e2e -- --workers=1` pass 38/38; `npm --prefix frontend run test:e2e:api -- --workers=1` pass 36/36.
- [x] Live FastAPI smoke test (`$env:TEMP`) pass trọn luồng `login -> upload -> /jobs -> lock -> POST /exports -> /exports & /verification -> /download (409 -> 200 PDF) -> DELETE -> 404`; `./storage/temp` sạch.
- [x] `python scripts/check_secrets.py --path .` trả 0 lỗi.
