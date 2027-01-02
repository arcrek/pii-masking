---
title: "PR #60 Review Fixes — Polling Loop, Cross-Doc DLP, Export 404 & E2E"
description: "Khắc phục 1 lỗi Critical (FE-04 polling self-cancellation & impure state updater) và 5 mục Important từ review PR #60 của arcrek theo Phương án A (sửa gọn tại chỗ trong frontend/)."
status: completed
priority: P1
effort: "3h"
issue: 60
branch: feat/fe-pr38-jobs-exports-delete
tags: [frontend, bugfix, pr-60, fe-04, fe-11, fe-12, testing]
blockedBy: []
blocks: []
created: 2026-12-17
---

# PR #60 Review Fixes — Polling Loop, Cross-Doc DLP, Export 404 & E2E

## Overview & Brainstorm Contract

- **Outcome:** Khắc phục triệt để 1 lỗi Critical và toàn bộ các lỗi Important trên PR #60 để Queue/Studio/DLP tự cập nhật đúng khi job hoàn tất, không rò rỉ dữ liệu DLP giữa các document, không xóa nhầm document khi lỗi 404 export, mũi tên `.preview-link` hiển thị cùng dòng, và có Playwright E2E bao phủ thực tế vòng polling.
- **Constraints:** Giữ nguyên contract `/api/v1` (`app/contracts/api.py`), fail-closed download, epoch/auth/logout guards; tránh phình diff không cần thiết trên PR đã +1,494 dòng; đồng bộ local (`4693ca5`) với `origin/feat/fe-pr38-jobs-exports-delete` (`a443a7f`) trước khi sửa.
- **Non-goals:** Chưa wire chi tiết từng check `VER-01..06` cho bảng DLP (thuộc `#52` Phase 2); không sửa backend/Alembic/Docker; không tách hook lớn trong PR này.
- **Acceptance criteria:** Polling transition (`QUEUED`/`RUNNING` → `SUCCEEDED`/`FAILED`/`CANCELLED`) và `DOCUMENT_NOT_FOUND` hoạt động ổn định; không rò rỉ state DLP giữa các document và không kẹt `dlpLoading`; `EXPORT_NOT_FOUND`/`EXPORT_ARTIFACT_MISSING` không xóa nhầm document; `.preview-link` inline; toàn bộ unit, build, E2E mock và E2E API pass, `check_secrets.py` sạch.
- **Chosen Direction:** Phương án A — sửa gọn tại chỗ trong `frontend/App.jsx`, `frontend/Dlp.jsx`, `frontend/apiClient.js`, `frontend/login/styles.css` và bổ sung test; tách hook `useDocumentJobPolling` + `useDlpExports` để sang PR refactor riêng sau merge.

## Phases

| Phase | Name | Status |
|---|---|---|
| 1 | [Đồng bộ nhánh & Sửa lỗi Core State (Polling, DLP, Export 404)](./phase-01-sync-and-core-state-fixes.md) | Done |
| 2 | [Sửa Login UI & Bổ sung Unit/E2E Coverage](./phase-02-login-ui-and-e2e-coverage.md) | Done |
| 3 | [Kiểm thử toàn diện & Chuẩn hóa PR #60](./phase-03-verification-and-pr-hygiene.md) | Done |

## Open Questions

1. **Rebase lên `origin/main`:** Bạn muốn chỉ sửa & push thẳng lên `feat/fe-pr38-jobs-exports-delete`, hay rebase lên `origin/main` trước khi push lại PR #60?
2. **Phạm vi Suggestions:** Giữ nguyên Phương án A (chỉ lấy thêm 1-line exact MIME check ở `frontend/apiClient.js`, để tách hook sang PR sau) hay muốn tách `useDocumentJobPolling` + `useDlpExports` ngay trong PR này?
