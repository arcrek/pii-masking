# DATA-06: Dataset Versioning, Checksums, and Provenance Report

- **Function ID**: `DATA-06`
- **Owner**: Duong Minh Duc (SE4 - Data & PDF Engine)
- **Catalog Artifact**: `evaluation/dataset_catalog.json`
- **Catalog Schema Version**: `1.0.0`
- **Catalog Digest (`catalog_sha256`)**: `4ac3d660feeea44e4178b2a619726befca5808475539be2b10c6b1fb1afeea80`
- **Generator & Verifier**: `engine/data/dataset_catalog.py`

## 1. Executive Summary

This report consolidates version metadata, anchored SHA-256 integrity digests, per-class entity distributions, provenance separation, and known limitations across all five datasets tracked on `main` (`DATA-01` through `DATA-05`). Every dataset passes automated SHA-256 verification against its anchored manifest digest with zero real PII (`all_real_pii_free: true`, `pending_datasets: []`).

Re-verify on-disk integrity against the committed catalog at any time:

```bash
python -m engine.data.dataset_catalog --check
```

Regenerate the catalog after intentional dataset manifest updates:

```bash
python -m engine.data.dataset_catalog --output evaluation/dataset_catalog.json
```

## 2. Provenance Separation (`upstream_public` vs. `project_synthetic`)

To avoid ambiguity between public third-party synthetic corpora and project-authored test suites, the catalog separates datasets into two provenance buckets while also recording `is_synthetic` and `contains_real_pii` on every entry:

| Provenance Category | Datasets | Documents | Labeled Entities / Targets | Notes |
| --- | --- | ---: | ---: | --- |
| **`upstream_public`** | `ai4privacy/pii-masking-openpii-1.5m`, `gravitee-io/pii-detection-dataset` | 4,335 | 31,981 | Audited public HuggingFace benchmarks (`CC-BY-4.0`, `Apache-2.0`); upstream corpora are synthetic/anonymized (`is_synthetic: true`, `contains_real_pii: false`). |
| **`project_synthetic`** | `independent_business_holdout_60` (`DATA-03`), `gold_standard_pdf_suite_DATA-04` (`DATA-04`), `adversarial_redaction_security_suite_DATA-05` (`DATA-05`) | 113 | 781 | Authored in-repo strictly from fictional entities for leakage-free holdout evaluation, bilingual PDF layout testing, and adversarial redaction security verification. |

## 3. Dataset Inventory and Integrity Checksums

| Dataset ID | Function | Status | Provenance | License | Version / Revision | Languages | Docs | Entities | Manifest SHA-256 (LF-normalized) |
| --- | --- | --- | --- | --- | --- | --- | ---: | ---: | --- |
| `ai4privacy/pii-masking-openpii-1.5m` | `DATA-01` | `verified` | `upstream_public` | `CC-BY-4.0` | `a785eb528e28be2693c3718a27e066970de5dadb` | `vi` | 3,975 | 30,253 | `dcbde42310751faa9de343d5764e5c75189e618f3852a90393eb284dbc4d154e` |
| `gravitee-io/pii-detection-dataset` | `DATA-01` | `verified` | `upstream_public` | `Apache-2.0` | `rows:175881-seed42` | `en` | 360 | 1,728 | `06f7da843723d40503f6480287fedf5a506f02dd676046f741115d4df70a89ba` |
| `independent_business_holdout_60` | `DATA-03` | `verified` | `project_synthetic` | `MIT` | `a634d46d04b00e4bff6025c2dd0962bdc6d98748250f228b465bb90d96ba35f7` | `en` | 60 | 457 | `956b25faeaebb36aa0e2dddafb4fb7ecea147e175bed44a3ea0a5dd70bdc6bab` |
| `gold_standard_pdf_suite_DATA-04` | `DATA-04` | `verified` | `project_synthetic` | `CC-BY-4.0` | `1.0.0` | `vi`, `en` | 40 | 308 | `ea42dbab096f99d7eb05c309792ef31b3c59f7493afeb58e3c2cc54f87a9bc96` |
| `adversarial_redaction_security_suite_DATA-05` | `DATA-05` | `verified` | `project_synthetic` | `MIT` | `1.0.0` | `en` | 13 | 16 | `e957241319f15ea11a30901f9be2f3dd8133d8f919471e14c3ee0a08f2f39a75` |

### Key Artifact SHA-256 Digests

- `evaluation/data/vn_train.jsonl`: `a222caad82a7a0613acac3c8ddfdfae591d5970df08b671b67252a952f9f0b3a` (3,000 docs, 22,095 spans)
- `evaluation/data/vn_opf_train.jsonl`: `5be8316ee67a68cb1059132665bc69465865c2ffdbc0cf6830e496ec27f9b7e3`
- `evaluation/data/vn_dev.jsonl`: `76620643ddb5a778ff6a622bc5b30409a857a7423339925b32cc065662cb145f` (300 docs, 2,500 spans)
- `evaluation/data/vn_opf_dev.jsonl`: `85218ea7210b52902de056f9495cba33dd77d93c8816493f19747f8ebb9f914e`
- `evaluation/data/vn_test.jsonl`: `dfe10148792bf436e95ae47a97e814379942e6ea949dbfcc815fdf04acbc3004` (600 docs, 4,758 spans)
- `evaluation/data/vn_independent_holdout.jsonl`: `294fdcc5ce41dadee5af0decfc67ddafef4ceaaddc2a89f2beb26f39631f7404` (75 docs: 60 positive + 15 negative, 900 spans)
- `gravitee_split_manifest.json` (`dev_indices` / `test_indices`): `70dffd951dccb8c2130a48e2c9650466582118b86f5588b0ad41fbd980152166` (120 docs, 597 spans) / `43bb69ad6468610173584a57c7db5a88d4d6d93d8816aaf0d23d2f833f7d1a5c` (240 docs, 1,131 spans)
- `evaluation/data/business_holdout_60.jsonl`: `a634d46d04b00e4bff6025c2dd0962bdc6d98748250f228b465bb90d96ba35f7` (60 docs: 20 form, 20 invoice, 20 correspondence; 457 spans)
- `evaluation/gold_suite/pdfs/*.pdf` (40 PDFs bundle digest, verified against per-file manifest digests): `c4a1c0195840fbd7f3cbe503067602043400a4c34107300abc6922e89123d62a` (16 native, 12 scanned, 8 mixed, 4 handwriting; 308 ground-truth entities)
- `evaluation/adversarial_suite/pdfs/*.pdf` (13 PDFs bundle digest, verified against per-file manifest digests): `15a8d0e6ae1df6d8dfd904a6121336abd902bfa8273b363a732760866ec3b442` (13 fixtures, 16 redaction targets across XObject sharing, `/SMask`, nested Form XObjects, `3 Tr` invisible OCR, ligatures/TJ kerning, tight leading, rotated `/CropBox`, hidden metadata, incremental `%%EOF`, fake overlay, and vector-outlined text)

## 4. Per-Class Entity Counts

### 4.1 Vietnamese Canonical 19-Label Corpus (`ai4privacy/pii-masking-openpii-1.5m`)

| Label | Train | Dev | Test | Independent Holdout | Total |
| --- | ---: | ---: | ---: | ---: | ---: |
| `AGE` | 1,008 | 124 | 219 | 40 | 1,391 |
| `BUILDINGNUM` | 1,077 | 137 | 227 | 60 | 1,501 |
| `CITY` | 1,517 | 173 | 319 | 60 | 2,069 |
| `CREDITCARDNUMBER` | 756 | 77 | 159 | 20 | 1,012 |
| `DATE` | 2,478 | 286 | 543 | 60 | 3,367 |
| `DRIVERLICENSENUM` | 518 | 62 | 112 | 40 | 732 |
| `EMAIL` | 1,662 | 174 | 352 | 60 | 2,248 |
| `GENDER` | 574 | 73 | 122 | 40 | 809 |
| `GIVENNAME` | 2,777 | 292 | 589 | 60 | 3,718 |
| `IDCARDNUM` | 786 | 88 | 165 | 40 | 1,079 |
| `PASSPORTNUM` | 454 | 51 | 102 | 40 | 647 |
| `SEX` | 541 | 63 | 116 | 20 | 740 |
| `SOCIALNUM` | 532 | 70 | 122 | 20 | 744 |
| `STREET` | 1,087 | 135 | 224 | 60 | 1,506 |
| `SURNAME` | 2,095 | 231 | 466 | 60 | 2,852 |
| `TAXNUM` | 658 | 81 | 153 | 40 | 932 |
| `TELEPHONENUM` | 1,304 | 117 | 265 | 60 | 1,746 |
| `TITLE` | 1,381 | 163 | 314 | 60 | 1,918 |
| `ZIPCODE` | 890 | 103 | 189 | 60 | 1,242 |
| **Total** | **22,095** | **2,500** | **4,758** | **900** | **30,253** |

### 4.2 English Benchmarks (`gravitee-io/pii-detection-dataset` & `independent_business_holdout_60`)

- **Gravitee (`dev` + `test`, 360 docs, 1,728 spans across 25 labels)**: top classes are `PERSON` (270), `DATE_TIME` (261), `LOCATION` (241), `ORGANIZATION` (124), `EMAIL_ADDRESS` (85), `US_SSN` (76), and `PHONE_NUMBER` (66). Full 25-label counts are recorded in `evaluation/dataset_catalog.json`.
- **Independent Business Holdout (`DATA-03`, 60 docs, 457 spans across 6 labels)**: `DATE_TIME` (114), `PERSON` (94), `LOCATION` (65), `EMAIL_ADDRESS` (62), `PHONE_NUMBER` (61), and `US_SSN` (61).

### 4.3 Gold Standard PDF Suite (`DATA-04`, 40 PDFs, 308 entities)

- **Document types**: `native` (16, including 2 landscape and 2 rotated 90°/270°), `scanned` (12), `mixed` (8), `handwriting` (4).
- **Entity distribution**: spans 25 labels across both Vietnamese and English taxonomies (`PERSON`: 21, `LOCATION`: 21, `GIVENNAME`: 20, `STREET`: 19, `TITLE`/`SURNAME`/`BUILDINGNUM`/`CITY`/`ZIPCODE`/`EMAIL`/`DATE_TIME`: 18 each, `IDCARDNUM`: 14, `AGE`/`GENDER`/`PASSPORTNUM`/`DRIVERLICENSENUM`/`TAXNUM`: 12 each, `SEX`/`SOCIALNUM`/`CREDITCARDNUMBER`: 6 each, `DATE`/`TELEPHONENUM`/`US_SSN`/`PHONE_NUMBER`: 2 each, `EMAIL_ADDRESS`: 1).

### 4.4 Adversarial Redaction Security Suite (`DATA-05`, 13 PDFs, 16 targets)

- **Target types**: `native_text` (5), `invisible_3tr` (2), `raster_image` (2), `fake_overlay` (1), `form_xobject_text` (1), `hidden_data` (1), `incremental_history` (1), `kerning_tj_ligature` (1), `smask_image` (1), `vector_outlined_and_signature` (1).

## 5. Integrity Guarantees and Known Data Limitations

1. **Anchored digest & path-hygiene verification**: Both `DATA-04` and `DATA-05` PDFs are verified against per-file `sha256` digests anchored in their respective manifests (not re-hashed blindly on regeneration), and non-basename or path-traversal filenames are rejected fail-closed.
2. **Synthetic distribution bias**: All held-out business documents (`DATA-03`), gold PDFs (`DATA-04`), and adversarial PDFs (`DATA-05`) are synthetically generated to guarantee zero real PII exposure. Real-world customer PDFs can exhibit noisier scan artifacts, irregular multi-column tables, stamps, or skewed fonts not fully captured by synthetic templates.
3. **Taxonomy alignment between Vietnamese and English corpora**: The Vietnamese `openpii-1.5m` subset uses 19 fine-grained labels (`GIVENNAME`, `SURNAME`, `IDCARDNUM`, `TELEPHONENUM`, etc.), whereas the English `gravitee-io` benchmark uses 25 Presidio-style labels (`PERSON`, `LOCATION`, `PHONE_NUMBER`, `US_SSN`, etc.). Downstream evaluators map these into the shared `CORE-01` canonical taxonomy rather than comparing raw string labels directly.
4. **Handwriting scope**: `DATA-04` includes 4 synthetic handwriting PDFs (2 Vietnamese, 2 English) specifically to verify manual bounding-box review and destructive raster redaction (`RED-03..05`), not automated HTR accuracy.
