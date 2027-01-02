# QA-06: Performance, Memory, and Usability Benchmark Report

- **Function ID**: `QA-06`
- **Owner**: Duong Minh Duc (SE4 - Data & PDF Engine)
- **Benchmark Harness**: `scripts/benchmark_e2e_performance.py` (version `2.0.0`)
- **Automated Tests**: `tests/test_qa06_performance_benchmark.py`
- **Real PII Used**: None (`contains_real_pii: false`; all inputs are synthetic)

## 1. Benchmark Scope and Host Profiles

Measurements below were collected from `python -m scripts.benchmark_e2e_performance --pages 10 50 --with-review-effort` across the full merged 5-stage pipeline (`OCR-01`, `OCR-03/04`, `ML-06`, `RED-01..07`, and `VER-01..06`) with process-tree RSS sampling (`parent + recursive children`):

- **Measured Workstation Profile**: Windows 11, 24 logical CPUs, Python `3.13.9`
  - Loaded models: Vietnamese spaCy NER (`spacy_vn_model_loaded: true`), English neural NER (`en_neural_ner_available: false`, rule engine active).
  - External PDF/OCR binaries on this Windows host: `qpdf_available: false`, `pdftoppm_available: false`, `tesseract_available: false`.
  - Consequence on Windows host: `ocr_03_04_scanned_ocr` measures real 300 DPI page rasterization (`render_only_tesseract_unavailable`) without spawning Tesseract; `VER-03` returns `INCONCLUSIVE` solely for `QPDF_UNAVAILABLE` (0 leaks); `VER-01`, `VER-02`, `VER-04`, and `VER-06` all execute and return `PASS`.
- **Target Linux CI / Production Profile (`ubuntu-latest`, Python `3.11`)**:
  - `.github/workflows/ci.yml` installs `qpdf`, `poppler-utils` (`pdftoppm`), `tesseract-ocr`, `tesseract-ocr-vie`, and `tesseract-ocr-eng`.
  - `tests/test_qa06_performance_benchmark.py` executes the full 5-stage harness on Ubuntu CI with real `tesseract`, `pdftoppm`, and `qpdf` active and asserts `VER-01..06` pass with zero leaks.
  - Note on English neural NER RSS: when `en_core_web_lg` + Presidio are loaded alongside `spacy_vn_19_ner` in the target Linux container, baseline ML RSS increases relative to the Windows workstation measurement below (`~405 MB` VN-only baseline); Issue #76 tracks the unified Compose `<= 5.6 GB` RAM profile across `backend`, `worker`, `ml-service`, and `postgres`.

## 2. Measured End-to-End Latency and Process-Tree RSS (10-Page & 50-Page PDFs)

| Doc Type | Pages | PDF Size (KB) | Total Time (ms) | ms / Page | Throughput (pages/s) | Peak Process-Tree RSS (MB) | RSS Delta (MB) | `VER-01/02/04/06` | `VER-03` (Win / no `qpdf`) | Leaks |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | ---: |
| `native` | 10 | 15.57 | 358.48 | 35.848 | 27.90 | 407.73 | 3.02 | PASS | INCONCLUSIVE | 0 |
| `scanned` | 10 | 11.62 | 1,015.95 | 101.595 | 9.84 | 461.73 | 52.92 | PASS | INCONCLUSIVE | 0 |
| `mixed` | 10 | 22.17 | 682.84 | 68.284 | 14.64 | 463.48 | 49.88 | PASS | INCONCLUSIVE | 0 |
| `native` | 50 | 76.56 | 1,471.05 | 29.421 | 33.99 | 416.75 | 2.82 | PASS | INCONCLUSIVE | 0 |
| `scanned` | 50 | 22.30 | 4,629.27 | 92.585 | 10.80 | 494.77 | 78.03 | PASS | INCONCLUSIVE | 0 |
| `mixed` | 50 | 88.69 | 3,398.24 | 67.965 | 14.71 | 469.88 | 49.82 | PASS | INCONCLUSIVE | 0 |

### Stage-Level Breakdown (50-Page Scenarios)

| Doc Type (50p) | `OCR-01` Classify | `OCR-03/04` 300 DPI Render / OCR | `ML-06` Inference + Hybrid | `RED-01..07` Redaction | `VER-01..06` Verification |
| --- | ---: | ---: | ---: | ---: | ---: |
| `native` | 58.37 ms (1.17 ms/p) | N/A | 406.54 ms (8.13 ms/p, 536 entities) | 516.09 ms (10.32 ms/p) | 441.33 ms (8.83 ms/p) |
| `scanned` | 369.59 ms (7.39 ms/p) | 1,459.86 ms (29.20 ms/p, render-only) | 0.00 ms (no Tesseract on Win host) | 1,078.28 ms (21.57 ms/p) | 1,663.42 ms (33.27 ms/p) |
| `mixed` | 111.80 ms (2.24 ms/p) | 703.07 ms (14.06 ms/p, render-only) | 569.31 ms (11.39 ms/p, 536 entities) | 760.94 ms (15.22 ms/p) | 1,137.68 ms (22.75 ms/p) |

### Key Performance Findings

1. **Linear scaling from 10 to 50 pages**: Per-page latency remains stable (`35.85` -> `29.42 ms/p` on `native`; `101.60` -> `92.59 ms/p` on `scanned`; `68.28` -> `67.97 ms/p` on `mixed`).
2. **Real destructive redaction and full verification overhead**: On 50-page `native` PDFs, `RED-01..07` takes `516.09 ms` (`10.32 ms/p`) and full `VER-01..06` takes `441.33 ms` (`8.83 ms/p`), verifying zero residual text or outside-target PII leaks.
3. **Rasterization dominates scanned memory delta**: 300 DPI rendering on 50-page `scanned` PDFs raises process-tree RSS by `+78.03 MB` (peaking at `494.77 MB`), compared to only `+2.82 MB` on 50-page `native` PDFs.

## 3. Bounded Concurrency (`worker_concurrency = 2`)

Measured across 4 synthetic 10-page `native` documents (`40` total pages, full 5-stage pipeline) comparing sequential execution against in-process `ThreadPoolExecutor(max_workers=2)`:

| Metric | Sequential | In-Process Threads (`max_workers=2`) |
| --- | ---: | ---: |
| Total wall time (ms) | 1,940.03 | 2,923.27 |
| Throughput (pages/s) | 20.62 | 13.68 |
| Speedup ratio | 1.00x | 0.66x |
| Peak process-tree RSS (MB) | 424.89 | 427.03 |
| Total verification leaks | 0 | 0 |
| All jobs within `OPS-03` limits | PASS | PASS |

**Architectural takeaway**: In-process Python threads show lock contention (`0.66x`) because both `_SPACY_INFERENCE_LOCK` (protecting `pyvi`'s process-global CRF tagger) and `_REDACTION_LOCK` (protecting `pymupdf.TOOLS.set_small_glyph_heights`) serialize concurrent threads. This confirms why `OPS-03` (`app/worker/sandbox.py`) isolates every PDF job in a dedicated OS subprocess rather than sharing one Python worker process across threads.

## 4. `OPS-03` Limit Compliance Summary

| `OPS-03` / `SystemConfig` Limit | Configured Threshold | Worst Measured Value (50p / Concurrent) | Status |
| --- | --- | --- | --- |
| `job_timeout_seconds` | `300 s` | `4.63 s` (50-page `scanned`, render-only) | PASS |
| `max_file_size_mb` | `25 MB` | `0.09 MB` (50-page `mixed` synthetic) | PASS |
| `max_pdf_pages` | `100 pages` | `50 pages` tested (`~9.3 s` projected at 100p render-only) | PASS |
| `rss_budget_mb` | `1,024 MB` | `494.77 MB` (50-page `scanned`, VN-only host) | PASS (48.3% of budget) |
| `worker_concurrency` | `2` | `2` workers verified | PASS |

## 5. Measured Review Effort & Usability vs. Manual Redaction Baseline

Measured directly by `measure_review_effort_baseline()` (`--with-review-effort`) running `PiiInferenceEngine` (`ML-06`) against all **24** `native` and `mixed` PDFs in `evaluation/gold_suite/manifest.json` (`DATA-04`, **194** ground-truth entities total):

| Metric | Manual Redaction Baseline | Assisted Review (`ML-06` Proposals) |
| --- | ---: | ---: |
| Documents evaluated (`DATA-04` `native` + `mixed`) | 24 | 24 |
| Ground-truth PII entities | 194 | 194 |
| Auto-detected proposals accepted (`1.5 s` triage/entity) | 0 | 66 (`34.02%` recall, VN-only host) |
| False-positive proposals rejected (`1.5 s` triage/entity) | 0 | 69 |
| Manual bounding boxes drawn (`8.0 s`/entity) | 194 | 128 |
| ML inference wall time | 0.00 s | 0.15 s (`149.33 ms`) |
| Modeled total reviewer duration (`12 s`/page scan for manual) | **1,840.00 s** (30.7 min) | **1,226.65 s** (20.4 min) |
| Estimated reviewer time reduction | — | **33.33%** |

*Note*: On this Windows host `en_neural_ner_available` is `false`, so English contextual entities (`PERSON`, `LOCATION`) in the English half of `DATA-04` fall back to manual box drawing, lowering recall to `34.02%`. On the target Linux deployment with both `spacy_vn_19_ner` and English `en_core_web_lg` active, auto-accepted proposals increase and manual box additions drop further.

### Usability Rubric Checklist (`FE-02..FE-05` & `QA-02`)

| Area | Check Item | Verification Basis |
| --- | --- | --- |
| **Canvas Navigation** | Zoom & 90°/180°/270° rotation without bounding-box drift | `CORE-02` visual CropBox transforms + `FE-02` canvas workspace |
| **Keyboard Efficiency** | Keyboard triage shortcuts (step / accept / reject / draw) | `FE-03` / `FE-04` review queue workflow |
| **Manual Override** | Manual bounding-box creation for handwritten or missed fields | `DATA-04` handwriting cases + `RED-01` `LOCKED` revision contract |
| **Error Recovery** | Fail-closed verification blocks export with PII-free findings | `VER-01..06` runner + `FE-05` export gate |

## 6. Reproducing This Benchmark

```bash
# Full 10-page and 50-page benchmark with DATA-04 review-effort baseline
python -m scripts.benchmark_e2e_performance --pages 10 50 --with-review-effort

# Fast hermetic CI test suite (runs real Tesseract, pdftoppm, and qpdf on Ubuntu CI)
python -m pytest tests/test_qa06_performance_benchmark.py -v
```
