# Journal: Issue #52 FE Compatibility & QA-02 Live E2E Plan

- **Date:** 2026-12-22
- **Branch Context:** `feat/fe-pr38-jobs-exports-delete` @ `b69ea7a` (PR #60 chờ merge); kế hoạch nhắm nhánh mới `feat/fe-issue52-compat-and-qa02` tách riêng khỏi PR #60.
- **Plan:** [plan.md](../261222-0733-issue-52-fe-compat-and-qa02/plan.md)
- **Mode:** Auto-detected Standard (`HOLD SCOPE`)

## Summary

- Đã đối chiếu trực tiếp schema thực tế trên 3 nhánh phụ thuộc chưa merge: **PR #61** (`origin/fix/se2-issues-40-41-pg16-hardening` @ `4fc1aac`), **PR #63** (`origin/feat/se2-be06-worker-pipeline-orchestrator` @ `d8db4ff`), và **PR #64** (`origin/feat/ml1-verification-ver02-ver04-ver05-ver06` @ `7232c05`), cùng source Frontend hiện tại (`App.jsx`, `Dlp.jsx`, `Studio.jsx`, `Queue.jsx`, `reviewAdapter.js`, `regionHelpers.js`).
- Phát hiện thêm 2 điểm khuyết cụ thể tại [Studio.jsx](../../frontend/Studio.jsx#L542-L546):
  1. `showAttentionBanner` bỏ sót trang có `quality === 'OK'` nhưng có `warnings` (như `ML_DEGRADED_RULE_ONLY` từ `analyze_stage.py`).
  2. `#pageWarningBanner` có thể render hộp rỗng khi `quality === 'NEEDS_ATTENTION'` nhưng `warnings` rỗng và `!hasUntrustedOcrLayer`.
- Kế hoạch đồng thời xử lý dứt điểm mục badge xanh hàng 1–2 ở [Dlp.jsx](../../frontend/Dlp.jsx#L283-L340) đã hoãn từ PR #60, bảo đảm đồng bộ fail-closed với `export_id: null` và bảng chi tiết `VER-01..06`.

## Decisions Locked (Intake 2026-12-22)

1. **Chiến lược triển khai:** Thực hiện trước Phase 1–2 (FE compat + unit/API E2E) theo contract đã kiểm chứng từ `#61`/`#63`/`#64` và tạo sẵn harness Phase 3 (`QA-02`), chạy nghiệm thu live trên Docker Compose ngay khi `#60`/`#61`/`#63`/`#64` + SE3 OCR lên `main`.
2. **Bố cục `Dlp.jsx`:** Giữ bảng tổng hợp 3 hàng (sửa hàng 1–2 fail-closed theo `VER-01`/`VER-03`, không hiện badge xanh `"Đã xuất"` khi `FAIL`/`INCONCLUSIVE`) và nâng cấp `#dlpVerificationDetails` thành bảng chi tiết `VER-01..06` (fallback `<ul>` phẳng khi `details.checks` vắng).
3. **Viewport `QA-02` live E2E:** Chạy `desktop` (`1440×900`, `workers: 1`) trong `frontend/playwright.live.config.js` (~2–4 phút), giữ `desktop + mobile` ở `test:e2e` và `test:e2e:api`.

## Follow-Up

- Chờ người dùng chọn bước tiếp theo: `/akk-plan validate` / `/akk-plan red-team` / hoặc `/akk-implement` trên nhánh mới `feat/fe-issue52-compat-and-qa02`.
