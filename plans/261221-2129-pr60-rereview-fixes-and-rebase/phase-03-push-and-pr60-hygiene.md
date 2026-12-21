---
phase: 3
title: "Commit, Đồng bộ Tài liệu, Push --force-with-lease & Chuẩn hóa PR #60"
status: completed
priority: P1
effort: "0.25h"
dependencies: [2]
---

# Phase 3: Commit, Đồng bộ Tài liệu, Push `--force-with-lease` & Chuẩn hóa PR #60

## Goal

Tạo Commit 1 (code + tests) để lấy short SHA thật, cập nhật tài liệu kế hoạch và nhật ký thực thi khớp đúng số liệu test ở Phase 2 và trạng thái `completed`, tạo Commit 2 (docs), đẩy an toàn lên GitHub bằng lease ghim SHA, và chuẩn bị sẵn nội dung Title, Body và phản hồi `@arcrek` cho GitHub Web UI để chốt approve và merge `--merge`.

## Files to Create / Modify

- Modify: `plans/261217-1907-pr60-review-fixes/phase-02-login-ui-and-e2e-coverage.md` (`:32` — khớp mô tả checkbox với thực tế E2E vừa bổ sung)
- Modify: `plans/261221-2129-pr60-rereview-fixes-and-rebase/plan.md` & `phase-01..03.md` (cập nhật `status: completed` trước Commit 2)
- Create: `plans/journals/2026-12-21-pr60-rereview-fixes-execution.md` (ghi nhận kết quả sửa lỗi, 5 cổng kiểm chứng và Commit 1 short SHA)

## Tasks & Steps

1. **Tạo Commit 1 (code + tests) và lấy short SHA:** <!-- Red Team 2026-12-21: F1, F11 -->
   - Chỉ stage chính xác 4 file: `frontend/App.jsx`, `frontend/Studio.jsx`, `frontend/reviewAdapter.js`, `frontend/tests/api-errors.spec.js`.
   - Commit với message: `fix(frontend): resolve PR #60 re-review polling recovery, retry UI/error handling, async races & docsLoaded`.
   - Lấy short SHA thật của Commit 1 bằng `git rev-parse --short HEAD` để ghi vào execution journal và phản hồi cho `@arcrek`.

2. **Đồng bộ tài liệu kế hoạch, cập nhật `status: completed` & tạo Commit 2 (docs):** <!-- Red Team 2026-12-21: F11 -->
   - Cập nhật dòng `:32` trong `plans/261217-1907-pr60-review-fixes/phase-02-login-ui-and-e2e-coverage.md` cho khớp thực tế E2E mới.
   - Tạo `plans/journals/2026-12-21-pr60-rereview-fixes-execution.md` với short SHA của Commit 1 và kết quả 5 cổng kiểm chứng từ Phase 2.
   - Cập nhật `status: completed` trên `plan.md` (và bảng Phases sang `Completed`) cùng `phase-01..03.md`.
   - Stage và commit docs (`docs(plans): record PR #60 re-review fixes plan and execution journal`) bao gồm `plans/261217-1907-pr60-review-fixes/phase-02-login-ui-and-e2e-coverage.md`, `plans/261221-2129-pr60-rereview-fixes-and-rebase/`, `plans/journals/2026-12-21-pr60-rereview-fixes-plan.md`, và `plans/journals/2026-12-21-pr60-rereview-fixes-execution.md`.
   - Chạy lại `python scripts/check_secrets.py --path .` (exit `0`) và `git status -sb` (sạch hoàn toàn, không còn file untracked/modified).

3. **Push an toàn với lease ghim SHA (`--force-with-lease=<ref>:fdfc0b9`):** <!-- Red Team 2026-12-21: F10 -->
   - **Không** chạy `git fetch origin` trước bước push này để giữ nguyên tác dụng bảo vệ TOCTOU của lease.
   - Chạy `git push --force-with-lease=refs/heads/feat/fe-pr38-jobs-exports-delete:fdfc0b9 origin feat/fe-pr38-jobs-exports-delete` (Git sẽ tự từ chối nếu remote đã có commit mới sau `fdfc0b9` — nếu bị từ chối thì dừng và hỏi người dùng).
   - Sau khi push xong mới chạy `git fetch origin` và kiểm tra `git rev-list --left-right --count origin/main...HEAD` (kỳ vọng `0 10`; nếu `origin/main` đã có commit mới trong lúc thực thi thì báo người dùng để quyết định rebase lại nếu GitHub yêu cầu).

4. **Chuẩn bị nội dung copy-paste cho GitHub Web UI (do máy chưa có `gh` CLI):**
   - **Title mới cho PR #60:**
     `feat(frontend): wire FE-04/11/12 jobs, exports, delete and close #45/#49`
   - **Body cập nhật cho PR #60:** Bao gồm tóm tắt đầy đủ phạm vi (`FE-04` polling + recovery, `FE-11` fail-closed exports/DLP, `FE-12` inline delete, mở khóa `#retryFailedPageBtn` cho API mode, `#45` Studio image race, `#49` Vite `/api/` proxy + login focus + SVG arrows), bảng kết quả 5 cổng kiểm chứng với **đúng số test thực tế** từ Phase 2, và giữ nguyên `Closes #45` / `Closes #49`.
   - **Comment trả lời `@arcrek`:** Lập bảng ánh xạ từng mục từ vòng re-review (Critical #1, Critical #2 kèm mở khóa `#retryFailedPageBtn`, Important #3, Important #4, Important #5, Suggestions #1–#2, và ghi chú giữ `Dlp.jsx` rows 1–2 badge sang `#52` Phase 2 như đã thống nhất), gắn Commit 1 short SHA thật, rồi bấm **Re-request review**.

5. **Merge sau khi được approve & dọn nhánh backup:** <!-- Updated: Validation Session 2 - keep backup branch until PR #60 merges -->
   - Khi `@arcrek` chuyển trạng thái PR #60 sang `Approved`, người dùng merge trên GitHub bằng **`Create a merge commit` (`--merge`)** (tuyệt đối không `--squash`) và xác nhận issues `#45`, `#49` tự chuyển `CLOSED`.
   - Giữ nhánh `backup/pr60-pre-rebase-fdfc0b9` ở local cho tới khi PR #60 merge xong trên GitHub, sau đó mới xóa tay bằng `git branch -D backup/pr60-pre-rebase-fdfc0b9`.

## Todo

- [x] Stage đúng 4 file code+test, tạo Commit 1 và lấy short SHA thật.
- [x] Đồng bộ docs, ghi execution journal với Commit 1 SHA, cập nhật `status: completed`, tạo Commit 2, và chạy `check_secrets.py` + `git status -sb`.
- [x] Push an toàn bằng `git push --force-with-lease=refs/heads/feat/fe-pr38-jobs-exports-delete:fdfc0b9 origin feat/fe-pr38-jobs-exports-delete`, sau đó `git fetch origin` kiểm tra `origin/main...HEAD`.
- [x] Xuất sẵn Title, Body và comment trả lời `@arcrek` kèm Commit 1 short SHA để dán lên GitHub Web UI.

## Verification

```powershell
$pm = "C:\Users\PC\Documents\Final Project\pii-masking"
git -C $pm status -sb
git -C $pm log --oneline -n 4
git -C $pm rev-list --left-right --count origin/main...HEAD
python "$pm\scripts\check_secrets.py" --path "$pm"
```

## Success Criteria

- `git status -sb` sạch hoàn toàn, không còn file untracked/modified.
- `origin/feat/fe-pr38-jobs-exports-delete` được push an toàn qua lease ghim SHA (`git rev-list --left-right --count origin/main...HEAD` trả về `0 10` gồm 8 commit sau rebase + 2 commit mới).
- Người dùng có sẵn Title, Body và comment trả lời `@arcrek` chính xác 100% với Commit 1 SHA và kết quả test đã chạy để cập nhật PR #60 và merge `--merge`.

## Risks

- **Rủi ro:** PR #61 có thể được merge vào `main` đúng lúc chờ review PR #60, làm nhánh hiện tại tụt 1–2 commit so với `main`.
- **Giảm thiểu:** Vì `PR #60` chỉ chạm `frontend/` và `plans/` (không đụng backend/Alembic/worker), nếu PR #61 merge trước và GitHub yêu cầu branch up-to-date thì chỉ cần rebase nhẹ thêm 1 lần (~5–10 phút).
