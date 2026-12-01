# DATA-02: Chuẩn Hóa Annotation, Mapping Nhãn & Hướng Dẫn Rà Soát

## 1. Quy tắc Chuẩn hóa & Kiểm tra Offset
1. **Chuẩn hóa Unicode NFC:** Mọi văn bản và chuỗi nhãn phải ở dạng Unicode `NFC` (`unicodedata.normalize("NFC", text)`). Nếu chuyển đổi `NFD -> NFC` làm thay đổi độ dài chuỗi, bản ghi phải bị gắn cờ lỗi để tránh lệch chỉ số `start:end`.
2. **Khớp chuỗi tuyệt đối (Substring Integrity):** Với mọi span `(start, end, label, value)`, bắt buộc `0 <= start < end <= len(text)` và `text[start:end] == NFC(value)`.
3. **Biên sạch & không chồng lấn:** Không bao gồm khoảng trắng thừa ở hai đầu span (`slice_text == slice_text.strip()`). Các span ground truth trên cùng tài liệu không được chồng lấn nhau.

---

## 2. Ánh xạ Nhãn theo CORE-01 (`app/contracts/pii_taxonomy.py`, v1.0.0)
- **6 nhóm canonical bắt buộc trên UI & Redaction:**
  - `PERSON`: `GIVENNAME`, `SURNAME`, `PERSON`, `private_person`
  - `EMAIL`: `EMAIL`, `EMAIL_ADDRESS`, `private_email`
  - `PHONE`: `TELEPHONENUM`, `PHONE_NUMBER`, `private_phone`
  - `ADDRESS`: `BUILDINGNUM`, `STREET`, `CITY`, `ZIPCODE`, `LOCATION`, `COORDINATE`, `private_address`
  - `DATE`: `DATE`, `DATE_TIME`, `private_date`
  - `ID_NUMBER`: `IDCARDNUM`, `TAXNUM`, `SOCIALNUM`, `PASSPORTNUM`, `DRIVERLICENSENUM`, `CREDITCARDNUMBER`, `US_SSN`, `US_PASSPORT`, `US_DRIVER_LICENSE`, `US_ITIN`, `CREDIT_CARD`, `IBAN_CODE`, `US_BANK_NUMBER`, `US_LICENSE_PLATE`, `PASSWORD`, `account_number`, `secret`
- **Nhãn loại trừ mặc định (`EXCLUDED_LABELS`):** `AGE`, `GENDER`, `SEX`, `TITLE`, `HONORIFIC`, `NRP`, `ORGANIZATION`, `URL`, `private_url`, `IP_ADDRESS`, `MAC_ADDRESS`, `IMEI`, `FINANCIAL`.

---

## 3. Nhãn Không Phủ Đủ & Rà Soát Ví Dụ Sai Nhãn
- **Nhãn không phủ đủ / gộp thô:**
  - OpenAI Privacy Filter (`OPF`) chỉ có 8 nhãn gốc nên gộp chung `US_SSN`, `CREDIT_CARD`, `IBAN_CODE`, `US_BANK_NUMBER`, `US_PASSPORT`, `US_DRIVER_LICENSE` vào `account_number` -> được quy hoạch về `ID_NUMBER` trong `CORE-01` và bóc tách chi tiết hơn bằng luật `ML-04`.
  - Nhãn ngoài 19 nhãn OpenPII tiếng Việt (ví dụ `CURRENCY`, `AMOUNT`, `USERNAME` trong dữ liệu thô) bị loại bỏ ở bước curate (`634` spans trong `vn_openpii_manifest.json`) hoặc được gắn cờ `uncovered_labels` trong `engine/data/normalizer.py`.
- **Ví dụ sai nhãn / lỗi biên thường gặp đã rà soát:**
  1. *Lệch dấu tổ hợp tiếng Việt (NFD vs NFC):* Ví dụ `"Nguy\u00ea\u0303n"` có độ dài 7 ký tự thay vì 6 ký tự `"Nguyễn"`, làm lệch toàn bộ `start/end` phía sau (đã phát hiện 12 mẫu non-NFC khi curate OpenPII VN).
  2. *Dư khoảng trắng hoặc dấu câu ở biên span:* Ví dụ thực tế khi chạy `audit_jsonl_dataset` phát hiện 2 ca trong `evaluation/data/business_holdout_60.jsonl` có khoảng trắng đầu (`line 43: ' Monica L. Delgado'`, `line 51: ' Terrence J. McAllister'`) — được ghi nhận thành lỗi/cảnh báo biên để không làm lệch substring matching. (Không sửa trực tiếp file JSONL held-out vì SHA-256 đã khóa cứng trong manifest.)
  3. *Nhầm nhãn ngữ cảnh chung thành ID:* Ví dụ số tiền/số hóa đơn không có prefix định danh bị gán nhầm `IDCARDNUM`/`TAXNUM` — được tách ra ở bước kiểm tra ngữ cảnh và rà soát schema.
