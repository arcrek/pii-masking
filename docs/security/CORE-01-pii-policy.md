# CORE-01: Chính Sách PII, Taxonomy 6 Nhóm, Phạm Vi Mã Định Danh & Quy Tắc Xóa

- **Mã công việc:** `CORE-01` (`P0`)
- **Phiên bản chính sách / Taxonomy:** `v1.0.0` (khớp `TAXONOMY_VERSION = "1.0.0"`)
- **Chủ trì (Owner):** `CS1` — Nguyễn Quang Anh (Security Engineering)
- **Người nghiệm thu (Reviewer):** `ML1` — Nguyễn Đăng Đạt (Machine Learning Lead)
- **Người phối hợp:** `SE4` — Dương Minh Đức (Data & PDF Engine)
- **Nguồn hợp đồng đã rà soát:**
  - `app/contracts/pii_taxonomy.py` (`CanonicalGroup`, `EXCLUDED_LABELS`, `VIETNAMESE_19_TO_CANONICAL`, `ENGLISH_25_TO_CANONICAL`, `map_raw_label`)
  - `app/contracts/api.py` (`CanonicalGroupName`) & `frontend/taxonomy.js`
  - `app/ml_service/en_ner.py` (`PRESIDIO_TO_RAW_LABEL`), `app/ml_service/hybrid.py` (`HybridArbiter`)
  - `app/ml_service/rules/validators.py`, `app/ml_service/rules/vn_rules.py`, `app/ml_service/rules/en_rules.py`
  - `tests/test_phase01_contracts.py` & `tests/test_ml04_policy_rules.py`

---

## 1. Kết Quả Rà Soát Mã Nguồn (`app/contracts/pii_taxonomy.py`)

Qua rà soát trực tiếp `app/contracts/pii_taxonomy.py` cùng các module tiêu thụ ở `app/ml_service/` và `app/contracts/api.py`, chính sách `TAXONOMY_VERSION = "1.0.0"` đạt các tiêu chuẩn kỹ thuật sau:

1. **Bao phủ 100% nhãn nguồn (Zero Silent Drops):**
   - **Tiếng Việt (`OPENPII_19_LABELS`, 19 nhãn):** `15` nhãn ánh xạ vào `6` nhóm `CanonicalGroup` + `4` nhãn thuộc `EXCLUDED_LABELS` (`AGE`, `GENDER`, `SEX`, `TITLE`) → **19/19 nhãn được xử lý tường minh**.
   - **Tiếng Anh (`GRAVITEE_25_LABELS`, 25 nhãn):** `15` nhãn ánh xạ vào `6` nhóm `CanonicalGroup` + `10` nhãn thuộc `EXCLUDED_LABELS` (`AGE`, `HONORIFIC`, `TITLE`, `NRP`, `ORGANIZATION`, `URL`, `IP_ADDRESS`, `MAC_ADDRESS`, `IMEI`, `FINANCIAL`) → **25/25 nhãn được xử lý tường minh**.
   - **OpenAI Privacy Filter (`OPF_TO_GRAVITEE_PRIMARY_MAP`, 8 nhãn gốc):** `7` nhãn (`private_person`, `private_email`, `private_phone`, `private_address`, `private_date`, `account_number`, `secret`) ánh xạ vào `6` nhóm `CanonicalGroup` + `1` nhãn (`private_url`) thuộc `EXCLUDED_LABELS` → **8/8 nhãn được xử lý tường minh**.
   - **Tổng tập `EXCLUDED_LABELS`:** Đúng **13 nhãn duy nhất**.
2. **Tách biệt nhãn thô và nhóm hiển thị:** `raw_label` vẫn được giữ nguyên trong metadata của `CanonicalEntity` (`app/contracts/document_ir.py`) và `DetectedEntitySpan` (`app/ml_service/inference.py`), trong khi UI/DB dùng 6 nhóm chuẩn + nhóm `MANUAL` (chỉ dành cho vùng do reviewer khoanh thủ công trong `app/contracts/api.py` và `frontend/taxonomy.js`).
3. **Thứ tự lọc an toàn trong `HybridArbiter` (`app/ml_service/hybrid.py`):** Mọi ứng viên thuộc `EXCLUDED_LABELS` hoặc không nằm trong từ điển hợp đồng đều bị loại **trước** bước giải quyết chồng lấn (overlap resolution), đảm bảo nhãn bị loại trừ không bao giờ che khuất (shadow) một thực thể PII hợp lệ cùng vị trí.
4. **Ghi nhận rà soát cho `v1.0.0` (Scope & Implementation Notes):**
   - *Phân biệt hoa/thường (`case-sensitivity`):* `map_raw_label()` thực hiện `raw_label.strip()` không tự ép chữ hoa vì nhãn OPF dùng chữ thường (`private_*`, `account_number`, `secret`) còn nhãn VI-19/EN-25 dùng `UPPER_SNAKE_CASE`. Mọi detector mới (ví dụ `app/ml_service/en_ner.py:map_presidio_entity_type`) phải chuẩn hóa đúng khóa trước khi gọi `map_raw_label()`, và các unit test hợp đồng phải luôn bật `strict=True`.
   - *Giới hạn phạm vi địa phương `v1.0.0`:* Chưa hỗ trợ tự động các loại định danh ngoài danh mục dưới đây (như biển số xe Việt Nam `29A-123.45`, số tài khoản ngân hàng nội địa, mã **QR / VietQR** nhúng trong ảnh PDF có thể chứa số tài khoản hoặc dữ liệu CCCD, thẻ BHYT 15 ký tự tách riêng khỏi BHXH 10 số, hoặc đơn vị hành chính Phường/Xã, Quận/Huyện khi đứng tách rời). Toàn bộ các trường hợp này thuộc phạm vi khoanh tay **`MANUAL`** ở `v1.0.0` (chỉ được giải mã/xử lý tự động nếu bổ sung module chuyên biệt ở phiên bản sau).
   - *Định tuyến tài liệu đa ngôn ngữ (`vi` / `en` / `mixed`):* `PiiInferenceEngine` (`app/ml_service/inference.py`) tự động phân luồng `'vi'`, `'en'`, hoặc `'mixed'` (chạy đồng thời `spacy_vn_19_ner`, `EnglishNeuralNer` và cả hai bộ luật `vn_rules` + `en_rules` qua `HybridArbiter`); tuy nhiên tiêu chí định lượng F1/Recall cho văn bản trộn VI+EN cần được đánh giá bổ sung riêng trước `QA-07`.

---

## 2. Taxonomy Chính Thức 6 Nhóm Chuẩn (`CanonicalGroup`)

| Nhóm chuẩn (`CanonicalGroup`) | Nhãn UI (`frontend/taxonomy.js`) | Nguồn Tiếng Việt (`VI-19`) | Nguồn Tiếng Anh (`EN-25` & `OPF-8`) | Ranh giới & Quy tắc áp dụng |
| :--- | :--- | :--- | :--- | :--- |
| **`PERSON`** | Họ tên | `GIVENNAME`, `SURNAME` | `PERSON`, `private_person` | Họ, tên đệm, tên riêng của cá nhân sống hoặc nhân vật trong văn bản. **Không** gộp danh xưng (`Ông`, `Bà`, `Mr.`, `Dr.` thuộc `TITLE`/`HONORIFIC`), không gộp tên công ty/tổ chức (`ORGANIZATION`). |
| **`EMAIL`** | Email | `EMAIL` | `EMAIL_ADDRESS`, `private_email` | Địa chỉ thư điện tử đúng cấu trúc RFC đơn giản (`local@domain.tld`, nhãn tên miền không chứa `..` hoặc dấu `-` ở đầu/cuối). |
| **`PHONE`** | Số điện thoại | `TELEPHONENUM` | `PHONE_NUMBER`, `private_phone` | SĐT di động/cố định Việt Nam (`+84`/`0` đầu mạng hợp lệ; cố định 11 số `024`/`028`/`02x`) và SĐT chuẩn Bắc Mỹ/quốc tế (`+1`, 10 số dạng `(NXX) NXX-XXXX`). **Phải tách biệt** khỏi CCCD 12 số đầu `02x` và số tham chiếu dài hơn 10 số. |
| **`ADDRESS`** | Địa chỉ | `BUILDINGNUM`, `STREET`, `CITY`, `ZIPCODE` | `LOCATION`, `COORDINATE`, `private_address` | Số nhà, tên đường, thành phố/tỉnh, mã bưu chính, địa chỉ đầy đủ, tọa độ địa lý cụ thể gắn với cá nhân/tài liệu. Không áp dụng cho tên quốc gia đứng độc lập không kèm ngữ cảnh cư trú hoặc tên tổ chức. |
| **`DATE`** | Ngày tháng | `DATE` | `DATE_TIME`, `private_date` | Ngày lịch Gregory hợp lệ (`1900–2100`, gồm `DD/MM/YYYY`, `YYYY-MM-DD`, `MM/DD/YYYY`, `ngày D tháng M năm YYYY`, `Month DD, YYYY`). Các ngày có tiền tố ngày sinh (`Ngày sinh`, `DOB`, `born on`) được tăng điểm tin cậy trong rules. |
| **`ID_NUMBER`** | Mã số / Giấy tờ | `IDCARDNUM`, `TAXNUM`, `SOCIALNUM`, `PASSPORTNUM`, `DRIVERLICENSENUM`, `CREDITCARDNUMBER` | `US_SSN`, `US_PASSPORT`, `US_DRIVER_LICENSE`, `US_ITIN`, `CREDIT_CARD`, `IBAN_CODE`, `US_BANK_NUMBER`, `US_LICENSE_PLATE`, `PASSWORD`, `account_number`, `secret` | Mọi mã định danh cá nhân chính phủ, tài chính/thẻ thanh toán, tài khoản ngân hàng, biển số xe (US), mật khẩu/secret bị lộ trong nội dung văn bản. **Chỉ** xác thực checksum với các hệ mã có thuật toán chính thức (Mục 3). |
| **`MANUAL`** *(UI/API only)* | Vùng thủ công | — | — | Dùng riêng cho vùng reviewer vẽ tay trên PDF (`provenance = "manual"`): chữ viết tay, chữ ký, con dấu, mã QR/VietQR có PII, hoặc PII nằm ngoài phạm vi tự động của `v1.0.0`. |

---

## 3. Quyết Định Phạm Vi Mã Định Danh (`ID_NUMBER` Scope)

Nhóm `ID_NUMBER` trong `v1.0.0` bao gồm **đúng các hệ mã sau** cùng điều kiện ngữ cảnh và kiểm chứng (đối chiếu `app/ml_service/rules/validators.py`, `vn_rules.py`, `en_rules.py`):

| Mã gốc (`raw_label`) | Loại định danh | Cơ chế kiểm chứng & Neo ngữ cảnh (`ML-04`) | Ghi nhận phạm vi (`In-Scope` vs `Out-of-Scope`) |
| :--- | :--- | :--- | :--- |
| `IDCARDNUM` | CCCD (12 số) / CMND (9 số) VN | CCCD 12 số bắt buộc khớp 63 mã tỉnh chính thức (`VALID_VN_PROVINCE_CODES`); dạng standalone yêu cầu tiền tố `0`; CMND 9 số bắt buộc có ngữ cảnh (`CCCD`, `CMND`, `căn cước công dân`, `số định danh`). | Hỗ trợ tự động VN; tránh đụng độ số máy bàn `024`/`02x`. |
| `TAXNUM` | Mã số thuế cá nhân VN (10 hoặc 10-3 số) | Bắt buộc có ngữ cảnh (`MST`, `mã số thuế`, `tax id/code`); checksum weighted 10 số (`is_valid_vn_tax_checksum`) dùng để nâng điểm tin cậy (`0.98` vs `0.95`). | Không tự động gán cho chuỗi 10 số đứng trơ không ngữ cảnh để tránh che nhầm số đơn hàng/SĐT. |
| `SOCIALNUM` | Số BHXH VN (10 số) | Bắt buộc có ngữ cảnh (`BHXH`, `số bhxh`, `bảo hiểm xã hội`). | Thẻ BHYT 15 ký tự chưa có rule/nhãn tách riêng ở `v1.0.0` (cần khoanh `MANUAL` nếu gặp dạng 15 ký tự). |
| `PASSPORTNUM` / `US_PASSPORT` | Số hộ chiếu VN / US | VN: `[BCGHIKLM]\d{7,8}`. EN: có ngữ cảnh `passport (no/number/#)` + chuỗi 8–10 ký tự chữ-số chứa ít nhất 1 chữ số. | Hộ chiếu mẫu chữ hoàn toàn không có chữ số bị loại để tránh bắt nhầm từ tiếng Anh. |
| `DRIVERLICENSENUM` / `US_DRIVER_LICENSE` | Giấy phép lái xe | VN: từ mô hình NER (`spacy_vn_19_ner`). EN: ngữ cảnh `driver's license` / `dl no` + chuỗi 6–15 ký tự có ít nhất 1 chữ số. | Các mã bằng lái không có nhãn/ngữ cảnh rõ cần rà soát thủ công. |
| `CREDITCARDNUMBER` / `CREDIT_CARD` | Số thẻ thanh toán (13–19 số, Amex 4-6-5) | Bắt buộc qua **Luhn checksum** (`is_valid_luhn`) và từ chối chuỗi lặp một chữ số (`0000...0000`). | Số đơn hàng/mã thẻ giả không qua Luhn bị từ chối. |
| `US_SSN` | US Social Security Number (`XXX-XX-XXXX`) | Kiểm tra cấu trúc SSA (`is_valid_us_ssn`): `area` không thuộc `{000, 666, 900–999}`, `group != 00`, `serial != 0000`. | Dạng không gạch nối chỉ nhận khi có ngữ cảnh `SSN` / `Social Security`. |
| `US_ITIN` | IRS ITIN (`9XX-XX-XXXX`) | Bắt buộc đầu `9`, 2 số giữa thuộc dải IRS (`50–65`, `70–88`, `90–92`, `94–99`), `serial != 0000`. | Kiểm tra trước `US_SSN` để dải `9XX` không bị bỏ sót hoặc gán nhầm. |
| `IBAN_CODE` | Mã tài khoản ngân hàng quốc tế IBAN | Kiểm tra cấu trúc ISO 13616 (15–34 ký tự) + **MOD-97 == 1** (`is_valid_iban`). | Số tài khoản nội địa Việt Nam không dùng chuẩn IBAN → ngoài phạm vi tự động `v1.0.0`. |
| `US_BANK_NUMBER` | Số tài khoản ngân hàng (EN) | Bắt buộc có ngữ cảnh (`bank account`, `account no/number`, `acct #`) + 6–17 chữ số. | Chỉ áp dụng khi có ngữ cảnh ngân hàng/tài khoản rõ ràng. |
| `US_LICENSE_PLATE` | Biển số xe (EN / Gravitee) | Nhận qua mô hình/tập đánh giá Gravitee. | Biển số xe Việt Nam (`29A-123.45`) chưa thuộc phạm vi tự động `v1.0.0`. |
| `PASSWORD` / `secret` | Mật khẩu / khóa bí mật dạng text trong PDF | Ngữ cảnh `password / passcode / pin code / secret key` theo sau dấu `is` / `:` / `=`; loại từ văn xuôi (`PASSWORD_PROSE_STOPWORDS` như `required`, `expired`, `rotated`, `encrypted`,...) và cụm `is <chữ-thường>`. | Bảo vệ chống lộ mật khẩu đính kèm trong tài liệu hướng dẫn/biên bản nội bộ. |
| `account_number` | Nhãn gộp từ OPF | Nhận từ mô hình OPF (`v2` 8 nhãn); ưu tiên phân rã hoặc kết hợp cùng rule chuyên biệt trong `HybridArbiter`. | Không giữ nhãn gộp khi rule/validator đã xác định được loại ID cụ thể. |

---

## 4. Danh Mục 13 Nhãn Loại Trừ Mặc Định (`EXCLUDED_LABELS`)

Các nhãn sau **không** được tự động đề xuất che ở cấu hình mặc định `v1.0.0` nhằm tránh nhiễu nặng trên hợp đồng, công văn và tài liệu kỹ thuật:

| STT | Nhãn (`EXCLUDED_LABELS`) | Nguồn | Lý do loại trừ mặc định | Ví dụ không tự động che (Negative) | Ngoại lệ xử lý |
| :-: | :--- | :--- | :--- | :--- | :--- |
| 1 | `AGE` | VI-19 / EN-25 | Tuổi đứng lẻ dễ trùng số lượng/chỉ số; không định danh duy nhất khi đã che tên/ngày sinh. | `"35 tuổi"`, `"Age: 40"` | Khoanh `MANUAL` nếu hồ sơ y tế/nhân sự yêu cầu che cả tuổi. |
| 2 | `GENDER` | VI-19 | Thuộc tính nhân khẩu học phổ biến trong biểu mẫu hành chính. | `"Giới tính: Nam"`, `"Genderfluid"` | Khoanh `MANUAL` theo yêu cầu nghiệp vụ đặc thù. |
| 3 | `SEX` | VI-19 | Tương tự `GENDER`; phần lớn là nhãn tiêu đề cột biểu mẫu. | `"Giới tính sinh học: Male"` | Khoanh `MANUAL` nếu là hồ sơ bảo mật y khoa. |
| 4 | `TITLE` | VI-19 / EN-25 | Danh xưng/chức danh xã giao (`Ông`, `Bà`, `Cô`, `Giám đốc`). Che `TITLE` gây mất ngữ nghĩa câu không cần thiết. | `"Ông"`, `"Bà"`, `"Dr."` | Chỉ che phần họ tên đi kèm (`PERSON`). |
| 5 | `HONORIFIC` | EN-25 | Kính ngữ tiếng Anh tương đương `TITLE`. | `"Mr."`, `"Mrs."`, `"Ms."` | Giữ nguyên ngữ cảnh câu, chỉ che `PERSON`. |
| 6 | `NRP` | EN-25 | Quốc tịch, tôn giáo, nhóm chính trị (`Vietnamese`, `American`). | `"Nationality: Vietnamese"` | Khoanh `MANUAL` nếu tài liệu cấm lộ quốc tịch. |
| 7 | `ORGANIZATION` | EN-25 | Tên công ty, cơ quan phát hành hợp đồng/biểu mẫu là bên giao dịch, không mặc định là PII cá nhân. | `"Meridian Corp"`, `"Công ty XYZ"` | Nếu là doanh nghiệp tư nhân gắn tên cá nhân hoặc yêu cầu NDA, khoanh `MANUAL`. |
| 8 | `URL` | EN-25 | Liên kết website công khai, đường dẫn tham chiếu pháp quy/tài liệu. | `"https://example.org/terms"` | Nếu URL chứa token/query cá nhân, reviewer khoanh `MANUAL`. |
| 9 | `private_url` | OPF-8 | Tương ứng `URL` từ mô hình OpenAI Privacy Filter. | `"https://portal.example.com"` | Đồng bộ chính sách loại trừ với `URL`. |
| 10 | `IP_ADDRESS` | EN-25 | Địa chỉ IP server/endpoint kỹ thuật xuất hiện nhiều trong tài liệu IT/log. | `"198.51.100.1"`, `"10.0.0.1"` | Khoanh `MANUAL` nếu xuất hiện trong log sự cố định danh người dùng. |
| 11 | `MAC_ADDRESS` | EN-25 | Định danh phần cứng mạng trong tài liệu cấu hình thiết bị. | `"00:1B:44:11:3A:B7"` | Khoanh `MANUAL` với biên bản bàn giao thiết bị cá nhân. |
| 12 | `IMEI` | EN-25 | Số sê-ri thiết bị phần cứng. | `"356938035643809"` | Khoanh `MANUAL` với hồ sơ bảo hành/thu hồi máy cá nhân. |
| 13 | `FINANCIAL` | EN-25 | Số tiền, tỷ giá, mã tiền tệ, chỉ số tài chính không phải mã định danh cá nhân (đã có `CREDIT_CARD`, `IBAN_CODE`, `US_BANK_NUMBER`). | `"$1,250.00"`, `"SWIFT/BIC"` | Khoanh `MANUAL` nếu số tiền/thu nhập là thông tin lương cần ẩn. |

---

## 5. Ví Dụ Dương & Ví Dụ Âm (Positive vs Negative / Near-Miss Examples)

*(Tất cả ví dụ dưới đây hoàn toàn là dữ liệu tổng hợp / synthetic dùng để kiểm định rule và training/review).*

| Nhóm / Mã | Ví dụ Dương (PHẢI phát hiện & giữ ranh giới sạch) | Ví dụ Âm / Near-Miss (KHÔNG được gán vào nhóm hoặc phải từ chối) |
| :--- | :--- | :--- |
| **`PERSON`** | `"Ông Nguyễn Văn An"` → chỉ gắn `"Nguyễn Văn An"`; `"Full Legal Name: Evelyn Vance"` → `"Evelyn Vance"`. | `"Ông"` (`TITLE`), `"Công ty TNHH An Bình"` (`ORGANIZATION`), hoặc khoảng trắng thừa ở biên `' Monica L. Delgado'`. |
| **`EMAIL`** | `"an.nguyen@example.vn"`, `"jane.doe+work@sub.company.co.uk"`. | `"user@bad..com"` (hai dấu chấm liên tiếp), `"user@-bad.com"` (gạch ngang đầu label), `"v09.12.3456"`. |
| **`PHONE`** | `"(+84) 912 345 678"`, `"024-3825-1234"`, `"0203-382-1234"`, `"(415) 555-0199"`. | `"024095012345"` (CCCD 12 số tỉnh Bắc Giang, không phải SĐT), `"Ref 991-555-234-5678"` (chuỗi tham chiếu dài hơn 10 số), `"1234-567-8901"`. |
| **`ADDRESS`** | `"123 Nguyễn Trãi, Thanh Xuân, Hà Nội"`, `"742 Evergreen Terrace, Springfield, IL 62704"`. | `"Hà Nội"` đứng trong cụm `"Hội nghị tại Hà Nội"` không gắn địa chỉ cư trú cá nhân (cần cân nhắc ngữ cảnh khi review); tên tổ chức. |
| **`DATE`** | `"ngày 15 tháng 08 năm 1995"`, `"01/12/2026"`, `"1990-04-12"`, `"Jan 15, 2026"`. | `"31/02/2025"`, `"2025-13-45"`, `"02/31/2025"` (ngày không tồn tại trên lịch Gregory). |
| **`ID_NUMBER` (CCCD/CMND)** | `"CCCD: 001095012345"`, `"CCCD Bắc Giang 024095012345"`, `"CMND: 012345678"`. | `"003095012345"`, `"099095012345"` (mã tỉnh `003`/`099` không thuộc 63 tỉnh VN), `"123456789"` đứng trơ không có ngữ cảnh CMND. |
| **`ID_NUMBER` (BHXH / MST)** | `"Số BHXH: 7912345678"`, `"MST: 0100109106"`, `"MST: 0100109106-001"`. | `"số đơn hàng 7912345678"` (không có neo BHXH), `"mã vận đơn: 1234567890"` (bị lọc bởi `NON_PII_NUMERIC_CONTEXT_RE`). |
| **`ID_NUMBER` (Thẻ / IBAN / SSN / ITIN)** | Visa `"4111-1111-1111-1111"`, Amex `"3782-822463-10005"`, IBAN `"DE89 3704 0044 0532 0130 00"`, SSN `"123-45-6789"`, ITIN `"912-75-1234"`. | `"1234-5678-9012-3456"` (sai Luhn), `"0000-0000-0000-0000"`, `"DE89 ... 0130 01"` (sai MOD-97), SSN `"000-45-6789"` / `"666-45-6789"` / `"900-45-6789"` / `"123-00-6789"`, ITIN `"912-68-1234"` (68 ngoài dải IRS). |
| **`ID_NUMBER` (Passport / DL / Password)** | `"Passport No: P12345678"`, `"Driver's License: D9876543"`, `"Password: MyPass123"`. | `"Your password is required."`, `"Note: secret key is rotated daily."` (bị chặn bởi guard văn xuôi). |

---

## 6. Quy Tắc Xóa Nhạy Cảm & Vòng Đời Bảo Vệ PII (`Redaction & Deletion Policy`)

1. **Nguyên tắc Human-in-the-Loop, Không tự động Chữ viết tay & Mã QR:**
   - Hệ thống **không** tự động chạy OCR hay NER cho **chữ viết tay và chữ ký**, và **không** giải mã tự động **mã QR / VietQR / mã vạch** trên ảnh PDF (`v1.0.0` chưa tích hợp QR decoder); mọi vùng này bắt buộc reviewer kiểm tra trực quan và khoanh bằng **`MANUAL`**.
   - UI phải hiển thị nhắc nhở rõ cho reviewer đối với tài liệu có PII Việt ngoài phạm vi tự động (biển số xe, số tài khoản ngân hàng nội địa / VietQR, thẻ BHYT 15 ký tự, chữ viết tay/chữ ký).
   - Mọi tài liệu (kể cả tài liệu trả về `0` gợi ý PII) đều bắt buộc được đánh dấu duyệt trực quan đủ toàn bộ số trang trước khi chuyển trạng thái revision từ `DRAFT` sang `LOCKED`.
   - Điểm `score` của mô hình/luật **không** được hiển thị hay hiểu nhầm là xác suất hiệu chỉnh (`is_calibrated_probability = False`).
2. **Chuẩn hóa chuỗi trước xử lý:**
   - Văn bản trích xuất và dữ liệu annotation bắt buộc ở dạng Unicode **NFC** để không làm lệch `char_start:char_end`.
3. **Quy tắc Xóa Phá Hủy Giữ Nguyên Định Dạng (*Format-Preserving Destructive Redaction*):**
   - **Hình thức hiển thị:** Che bằng hộp đen đặc `(0, 0, 0)`, `text=None` (cấm chèn chuỗi thay thế kiểu `[EMAIL]` vào PDF vì làm vỡ bố cục và lộ loại thực thể; cấm rasterize toàn bộ trang làm mất text chọn/tìm kiếm ngoài vùng xóa).
   - **Padding & Hợp nhất vùng:** Áp dụng đệm an toàn mặc định (`1.0 pt` ngang, `0.5 pt` dọc) kẹp trong `CropBox`; chỉ gộp các vùng cùng dòng, tuyệt đối không gộp xuyên dòng gây xóa nhầm văn bản sạch kế cận.
   - **Phá hủy dữ liệu gốc tại vùng chọn:**
     - Với vùng native: xóa glyph/ký tự khỏi content stream (`PDF_REDACT_TEXT_REMOVE`); xóa vector/outlined paths giao cắt vùng thủ công/chữ ký.
     - Với vùng raster/scan/mixed: tách độc lập các shared Image XObjects, shared `/SMask`, shared `/Resources`, và shared Form XObjects (`xref_copy`) trước khi bôi đen pixel (`PDF_REDACT_IMAGE_PIXELS`); xóa toàn bộ lớp text OCR ẩn (`3 Tr`) chồng lấn vùng xóa.
   - **Làm sạch dữ liệu ẩn & ghi sạch non-incremental:** Xóa content stream của hidden OCG layers trước khi xóa `/OCProperties`; xóa đệ quy `/Info`, XMP `/Metadata`, `/PieceInfo`, annotations/widgets, `/AcroForm`, `/XFA`, `/EmbeddedFiles`, active actions (`/JavaScript`/`/JS`/`/OpenAction`/`/AA`/`/URI`/`/Launch`), `/Outlines`, `/StructTreeRoot` (`/ActualText`/`/Alt`), `/Thumb`, `/DSS`; lưu với `garbage=4, deflate=True, clean=True, incremental=False` (bắt buộc đúng `1` marker `%%EOF`).
4. **Bất biến bản gốc, kiểm định độc lập & chống rò rỉ trong log/báo cáo:**
   - Bản gốc PDF lưu dưới UUID tại `storage/private` không bao giờ bị ghi đè.
   - Artifact xuất phải đi qua bộ kiểm định độc lập **Zero-PyMuPDF** (`VER-01..06`, fail-closed `FAIL > INCONCLUSIVE > PASS`). Nếu `VER-06` phát hiện ứng viên PII mới nằm ngoài vùng đã chọn (chưa bị đánh dấu `REJECTED` trên nội dung không đổi), cổng export đánh **`FAIL`** và **chặn phát hành PDF** (chỉ ghi finding PII-free gồm `sha256_text`, loại nhãn và số trang vào `VerificationReport`), đồng thời **giữ nguyên trạng thái `LOCKED`** trên revision hiện tại để reviewer tự quay lại Studio mở chỉnh sửa mới (không tự tạo `DRAFT` từ worker).
   - Khi người dùng xóa tài liệu hoặc hết `RETENTION_DAYS=7`, thực hiện tombstone deletion (`BE-11`): hủy job đang chạy, xóa sạch bản ghi chứa PII trong DB và xóa mọi file trên đĩa.
   - Log ứng dụng (`SafeFormatter` trong `config/logger.py`), `audit_logs` (`BE-12`, với 12 `_FORBIDDEN_METADATA_KEYS` trong `app/security/audit.py`), và `VerificationReport` **tuyệt đối không** lưu plaintext PII, token, mật khẩu hay `original_filename`. Lưu ý `SafeFormatter` chỉ là lớp defense-in-depth cho 6 mẫu PII dạng chuỗi số/email/passport và secret (không tự mask họ tên người, địa chỉ hay tên file gốc), nên mọi caller tuyệt đối không truyền PII thô vào log.

---

## 7. Xác Nhận Ký Duyệt (`CORE-01` Sign-Off)

| Vai trò | Thành viên | Trạng thái | Nội dung xác nhận |
| :--- | :--- | :---: | :--- |
| **Owner (`CS1`)** | Nguyễn Quang Anh | **Đã rà soát & ký duyệt `v1.0.0`** | Xác nhận `app/contracts/pii_taxonomy.py` khớp chính sách 6 nhóm, 13 `EXCLUDED_LABELS`, phạm vi `ID_NUMBER` và quy tắc xóa phá hủy ở trên. |
| **Reviewer (`ML1`)** | Nguyễn Đăng Đạt | Chờ xác nhận PR | Xác nhận đồng bộ với tập nhãn `spacy_vn_19_ner`, `opf_vn_19` và `en_core_web_lg` / Presidio. |
| **Contributor (`SE4`)** | Dương Minh Đức | Chờ xác nhận PR | Xác nhận đồng bộ với `app/ml_service/rules/`, `hybrid.py` và `app/redaction/`. |
