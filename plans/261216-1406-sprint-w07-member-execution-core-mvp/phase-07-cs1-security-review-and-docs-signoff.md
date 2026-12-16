---
phase: 7
title: "Phase 7: CS1 (Nguyễn Quang Anh) — Security Review PR #40/#48 & Sign-off docs/security/"
status: pending
priority: P0
effort: "6-8h"
owner: "CS1 (Nguyễn Quang Anh / @nguyen-quang-anh205)"
dependencies: [3, 5, 6]
---

# Phase 7: CS1 (Nguyễn Quang Anh) — Security Review PR #40/#48 & Sign-off docs/security/

## Goal

Tận dụng tối đa quỹ thời gian hạn chế của `CS1` (~6–8 giờ trong tuần `17/12–23/12`) vào các cổng **phản biện bảo mật và ký duyệt chính thức (sign-off)** có giá trị cao nhất: review bảo mật PR đóng `#40` và bản vá PR #48, rà soát/hiệu đính/approve trọn bộ 3 tài liệu `docs/security/` (`CORE-01`, `QA-01`, `BE-12`) do `ML1`/`SE2` đồng soạn thảo, và xác nhận cổng RBAC + Audit Log không rò rỉ PII trong phiên `QA-02`.

## Context & Current State (Verified `2026-12-16`)

- Tính đến `16/12/2026`, `CS1` chưa có commit nào trên repo và thư mục `docs/security/` chưa tồn tại trên `main`, khiến 2 cổng `P0` (`CORE-01` sign-off, `BE-12` spec) và `QA-01` (ma trận nghiệm thu) vẫn ở trạng thái mở.
- Quyết định điều phối đã chốt: chuyển phần soạn thảo bản nháp 3 tài liệu sang `ML1` (`CORE-01`, `QA-01`) và `SE2` (`BE-12`) dựa trên code đang chạy thực tế (`app/contracts/pii_taxonomy.py`, `app/security/audit.py`, `app/worker/intake_validator.py`), để `CS1` tập trung kiểm định ranh giới bảo mật, chỉnh sửa quy tắc nếu thiếu và thực hiện **GitHub PR Approval (sign-off chính thức)**.

## Files to Review / Edit / Approve

- **PRs cần review bảo mật (Phase 1: `18/12`):**
  - PR đóng `#40` & `#41` của `SE2` (`app/services/review_service.py`, `app/main.py`, `app/security/csrf.py`, `app/security/auth_db.py`, `app/services/export_service.py`)
  - PR #48 của `SE4` sau khi vá lỗi (`app/redaction/sanitizer.py`, `app/redaction/engine.py`)
- **PR tài liệu bảo mật cần review, hiệu đính & ký duyệt (Phase 2: `20–21/12`):**
  - `docs/security/CORE-01-pii-policy.md`
  - `docs/security/QA-01-acceptance-matrix.md`
  - `docs/security/BE-12-audit-log-spec.md`
- **Kiểm tra nghiệm thu bảo mật (Phase 3: `22–23/12`):**
  - Kiểm tra log/audit thực tế sinh ra trong phiên `QA-02` (Phase 8).

## Implementation Steps

### Phase 1 — Kích hoạt quyền Repo & Review PR `#40`, PR #48 (Thứ 5 – Thứ 6, `17–18/12`)
1. Chấp nhận lời mời collaborator GitHub cho `@nguyen-quang-anh205` trên repo `arcrek/pii-masking` ngay trong ngày `17/12`.
2. Review bảo mật PR đóng `#40` của `SE2` theo checklist 5 điểm:
   - Lock gate từ chối triệt để tài liệu chưa `ANALYZED` hoặc thiếu trang `1..page_count`.
   - Upload pre-auth kiểm tra `Origin`/`Sec-Fetch-Site` + `is_revoked` + `is_active` trước khi spool multipart `/tmp`.
   - Non-ASCII CSRF token trả `403` JSON thay vì `500`.
   - Per-IP login rate limit chống brute-force xoay username + chạy xanh trên PostgreSQL 16.
   - `INCONCLUSIVE` nhất quán trên cả endpoint đọc và download (`#41`).
3. Review bảo mật mục `RED-05` (ẩn dữ liệu, OCG, `#XX` escape, pre-existing `/Redact` annotations) trên bản vá PR #48 của `SE4`.

### Phase 2 — Hiệu đính & Ký duyệt `docs/security/` (Chủ nhật – Thứ 2, `20–21/12`)
4. Rà soát và hiệu đính trực tiếp (hoặc comment cụ thể) trên PR `docs/security/`:
   - **`CORE-01-pii-policy.md`:** Đối chiếu 6 `CanonicalGroup`, 13 `EXCLUDED_LABELS`, ranh giới giữa `ID_NUMBER` vs số thông thường, ví dụ dương/âm tiếng Việt & tiếng Anh, quy tắc xử lý chữ viết tay/chữ ký (cảnh báo manual review `FE-09`/`FE-10`).
   - **`QA-01-acceptance-matrix.md`:** Kiểm tra ngưỡng F1/Recall NER, giới hạn PDF bomb (`100 pages`, `50k xrefs`, `256 MB uncompressed`, `50M/200M image pixels`), yêu cầu `0` leak trên `13/13 DATA-05`, điều kiện chặn xuất `VER-01..06`, và ánh xạ truy vết ngược về mã function `CORE/BE/FE/OCR/RED/VER/QA/OPS`.
   - **`BE-12-audit-log-spec.md`:** Đối chiếu đủ **22 unique action events** hiện có trong `app/` (+ các action mới từ `BE-06`), 12 forbidden keys trong `app/security/audit.py:14-29` (`password`, `token`, `cookie`, `raw_text`, `pii`, `original_filename`, `filename`, ...), và xác nhận rõ `SafeFormatter` (`config/logger.py:154-179`) chỉ là lớp defense-in-depth cho 6 mẫu regex (không tự scrub tên người/địa chỉ/`original_filename`) nên mọi caller bắt buộc không bao giờ truyền PII thô vào log. <!-- Red Team 2026-12-16: F15 -->
5. Ký duyệt (`Approve`) PR `docs/security/` trước `22:00 21/12` để đóng chính thức cổng `CORE-01` (`P0`), `QA-01`, `BE-12`.

### Phase 3 — Xác nhận Cổng Bảo mật `QA-02` (Thứ 4, `23/12`)
6. Trong phiên `QA-02` (Phase 8), xác nhận 2 kiểm tra bảo mật trực tiếp trên Docker Compose local:
   - Cô lập đa tài khoản: User B không đọc được metadata, ảnh preview, review, export, hay xóa tài liệu của User A (`403/404` + sinh event `ACCESS_DENIED`).
   - Kiểm tra bảng `audit_logs` và `docker compose logs` sau trọn 1 vòng upload → redact → export → delete: xác nhận `0` raw PII, `0` JWT/CSRF token, `0` original filename nhạy cảm trong log.

## Todo

- [ ] Xác nhận chấp nhận lời mời collaborator `@nguyen-quang-anh205` trên GitHub (`17/12`).
- [ ] Review bảo mật PR đóng `#40/#41` (`SE2`) và mục `RED-05` trên PR #48 (`SE4`) (`18/12`).
- [ ] Hiệu đính & ký `Approve` trên PR `docs/security/{CORE-01-pii-policy,QA-01-acceptance-matrix,BE-12-audit-log-spec}.md` (`20–21/12`).
- [ ] Xác nhận kiểm tra cross-user RBAC và log/audit PII-free trong phiên `QA-02` (`23/12`).

## Verification

```bash
# Kiểm tra đủ 3 tài liệu bảo mật đã tồn tại trên main & sạch secrets
ls -la docs/security/CORE-01-pii-policy.md docs/security/QA-01-acceptance-matrix.md docs/security/BE-12-audit-log-spec.md
python3 scripts/check_secrets.py --path docs/security
# Xác nhận bộ test audit scrubbing & RBAC pass 100%
python3 -m pytest tests/test_phase02_auth_rbac_api.py -k "audit or rbac or csrf" -v
```

## Success Criteria

- `CS1` có review comment/approval có vết rõ ràng trên GitHub cho PR `#40`, PR #48 và PR `docs/security/`.
- Cả 3 tài liệu `CORE-01`, `QA-01`, `BE-12` đã merge vào `main` với sign-off chính thức của `CS1` trước `22:00 21/12`.
- Kết quả kiểm tra RBAC và audit log trong `QA-02` đạt `0` lỗ hổng rò rỉ PII/token.

## Risks & Fallback

- **Rủi ro:** Nếu `CS1` bận đột xuất không kịp review trong ngày `21/12`, PR `docs/security/` bị treo không thể đóng `CORE-01`.
- **Giảm thiểu:** `ML1` và `SE2` gửi sẵn bản thảo ngày `20/12` kèm checklist 5 câu hỏi ngắn để `CS1` có thể hoàn tất review + approve trong 60–90 phút; nếu `CS1` không phản hồi trước `18:00 21/12`, `CS2` (`@lyly-1811`) review đồng bảo mật để chốt tạm bản v1.0 và ghi nhận bổ sung chữ ký `CS1` ở đầu tuần sau.
