# DATA-01: Khảo Sát Dữ Liệu, Giấy Phép & Nguồn Gốc (Data Survey & License Audit)

## 1. Mục tiêu & Ranh giới An toàn
- Lập danh mục toàn bộ các nguồn dữ liệu phục vụ huấn luyện, kiểm định và đánh giá của dự án PII Detection & Secure PDF Redaction.
- Xác minh **giấy phép sử dụng (license)**, **phiên bản/revision**, **phạm vi nhãn (label schema)**, **giới hạn sử dụng (usage limits)** và **nguồn gốc (provenance)**.
- **Cam kết bắt buộc:** 100% dữ liệu trong repository là dữ liệu tổng hợp (synthetic) hoặc công khai đã làm sạch; **không đưa dữ liệu nhạy cảm thật của cá nhân sống vào project**.

---

## 2. Danh mục Dataset Chính thức trong Dự án

| Dataset ID | Nguồn / URL | Version / Revision | License | Ngôn ngữ | Số nhãn | Nguồn gốc & Giới hạn sử dụng |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `ai4privacy/pii-masking-openpii-1.5m` | https://huggingface.co/datasets/ai4privacy/pii-masking-openpii-1.5m | `a785eb528e28be2693c3718a27e066970de5dadb` | `CC-BY-4.0` | `vi` | 19 nhãn OpenPII | Lọc `language='vi'`, `region='VN'`, `seed=42` qua `evaluation/prepare_vn_data.py`. Ghi nhận nguồn theo CC-BY-4.0; chỉ dùng cho train/eval. |
| `gravitee-io/pii-detection-dataset` | https://huggingface.co/datasets/gravitee-io/pii-detection-dataset | `rows:175881-seed42` | `Apache-2.0` | `en` | 25 nhãn Gravitee | Tổng hợp từ 6 nguồn synthetic/public (`privy`, `gretelai`, `urchade`, `DataikuNLP`, `gravitee`). Tham chiếu split dev (120) / test (240) qua index cố định trong `evaluation/data/gravitee_split_manifest.json`. |
| `independent_business_holdout_60` | `evaluation/generate_business_holdout.py` (nội bộ) | SHA-256 `a634d46d04b00e4bff6025c2dd0962bdc6d98748250f228b465bb90d96ba35f7` | `MIT` | `en` | 6 nhãn MVP | Sinh tổng hợp 100% (20 form, 20 invoice, 20 correspondence). **Chỉ dùng làm held-out test**, tuyệt đối không dùng để train hoặc tune threshold. |

---

## 3. Liên kết Chính sách CORE-01
Toàn bộ nhãn từ hai nguồn `ai4privacy` (19 nhãn VI) và `gravitee-io` (25 nhãn EN) được ánh xạ đầy đủ về **6 nhóm chuẩn UI** (`PERSON`, `EMAIL`, `PHONE`, `ADDRESS`, `DATE`, `ID_NUMBER`) và tập nhãn loại trừ mặc định (`EXCLUDED_LABELS`) tại `app/contracts/pii_taxonomy.py` (`TAXONOMY_VERSION = 1.0.0`).

---

## 4. Kiểm chứng Tự động
Module `engine/data/license_registry.py` (`LicenseRegistry`, `build_default_project_registry`) và bộ test `tests/test_data01_license_registry.py` tự động:
1. Chặn mọi bản ghi có `has_real_pii=True` hoặc license ngoài danh sách cho phép (`CC-BY-4.0`, `MIT`, `Apache-2.0`, `BSD-3-Clause`, `CC0-1.0`).
2. Đối chiếu SHA-256 của toàn bộ file split và index split trong `evaluation/data/` khớp với `vn_openpii_manifest.json`, `gravitee_split_manifest.json` và `business_holdout_manifest.json`.
