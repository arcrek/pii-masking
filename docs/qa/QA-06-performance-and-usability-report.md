# QA-06: Performance, Memory, and Usability Benchmark Report

- **Function ID**: `QA-06`
- **Owner**: Duong Minh Duc (SE4 - Data & PDF Engine)
- **Benchmark Harness**: `scripts/benchmark_e2e_performance.py` (version `1.0.0`)
- **Automated Tests**: `tests/test_qa06_performance_benchmark.py`
- **Real PII Used**: None (`contains_real_pii: false`; all inputs are generated synthetically)

## 1. Benchmark Environment and Scope

Measurements were collected directly from `python -m scripts.benchmark_e2e_performance --pages 10 50` on the target development workstation:

- **Host**: Windows 11, 24 logical CPUs, Python `3.13.9`
- **Loaded Models on Host**: Vietnamese spaCy NER (`spacy_vn_model_loaded: true`), English neural NER (`en_neural_ner_available: false`, rule engine active)
- **Pipeline Stages Measured on `main`**:
  - `OCR-01` (`app.ocr.classifier.classify_document`)
  - `ML-06` (`app.ml_service.inference.PiiInferenceEngine.predict` + `HybridArbiter`, `lang_hint="mixed"`)
  - `VER-01` + `VER-03` (`app.verification.text_check.verify_text_redaction` + `app.verification.structure_check.verify_pdf_structure`)
  - `RED-01..07` (`app.redaction.redact_pdf`): automatically benchmarked when present on the branch; recorded as `skipped_module_not_on_branch` on `main` while PR #48 is pending merge.
- **Note on Scanned Pages**: `scanned` scenarios measure `OCR-01` classification and `VER-01`/`VER-03` verification latency without spawning an external Tesseract OCR binary.

## 2. Measured Latency and Memory Results (10-Page and 50-Page PDFs)

| Doc Type | Pages | PDF Size (KB) | Total Time (ms) | ms / Page | Throughput (pages/s) | Peak RSS (MB) | RSS Delta (MB) | Within `OPS-03` Limits |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `native` | 10 | 15.65 | 265.09 | 26.509 | 37.72 | 407.13 | 3.82 | PASS |
| `scanned` | 10 | 11.65 | 112.44 | 11.244 | 88.94 | 410.57 | 1.68 | PASS |
| `mixed` | 10 | 22.27 | 262.89 | 26.289 | 38.04 | 413.59 | 3.72 | PASS |
| `native` | 50 | 77.00 | 1,224.98 | 24.500 | 40.82 | 439.27 | 25.27 | PASS |
| `scanned` | 50 | 22.33 | 459.61 | 9.192 | 108.79 | 441.47 | 1.78 | PASS |
| `mixed` | 50 | 89.15 | 1,516.90 | 30.338 | 32.96 | 456.17 | 15.65 | PASS |

### Stage-Level Breakdown (50-Page Scenarios)

| Doc Type (50p) | `OCR-01` Classify (ms) | `ML-06` Inference + Hybrid (ms) | `VER-01` + `VER-03` (ms) | Detected Entities |
| --- | ---: | ---: | ---: | ---: |
| `native` | 56.28 (1.126 ms/p) | 303.91 (6.078 ms/p) | 841.76 (16.835 ms/p) | 491 |
| `scanned` | 344.02 (6.880 ms/p) | 0.00 (no native text) | 107.41 (2.148 ms/p) | 0 |
| `mixed` | 104.15 (2.083 ms/p) | 299.00 (5.980 ms/p) | 1,092.86 (21.857 ms/p) | 491 |

### Key Performance Observations

1. **Linear scaling from 10 to 50 pages**: Per-page latency remains steady between 10-page and 50-page documents (`26.51 ms/p` vs `24.50 ms/p` on `native`; `26.29 ms/p` vs `30.34 ms/p` on `mixed`), confirming no super-linear bottleneck in classification, NER inference, or structural verification.
2. **Dominant measured stage**: On text-bearing 50-page PDFs, `VER-01` (`pdfplumber` char-level extraction) + `VER-03` accounts for roughly 68%–72% of measured CPU time (`841.76 ms` on `native`, `1,092.86 ms` on `mixed`), followed by `ML-06` (`~300 ms`) and `OCR-01` (`56–104 ms`).
3. **Controlled memory footprint**: Baseline process RSS after loading the Vietnamese spaCy pipeline sits around `403 MB`; processing a 50-page `mixed` PDF adds only `15.65 MB` delta, peaking at `456.17 MB`.

## 3. Bounded Concurrency (`worker_concurrency = 2`)

Measured across 4 synthetic 10-page `native` documents (`40` total pages) comparing sequential execution against `ThreadPoolExecutor(max_workers=2)` matching `SystemConfig.worker_concurrency`:

| Metric | Sequential | Concurrent (`max_workers=2`) |
| --- | ---: | ---: |
| Total wall time (ms) | 1,089.91 | 997.03 |
| Throughput (pages/s) | 36.70 | 40.12 |
| Speedup ratio | 1.00x | 1.09x |
| Peak RSS (MB) | 454.76 | 465.44 |
| All jobs within `OPS-03` limits | PASS | PASS |

**Concurrency note**: In-process thread parallelism is intentionally serialized around `pyvi` (`_SPACY_INFERENCE_LOCK` in `app/ml_service/inference.py`) to avoid mutating the global CRF tagger across threads. In production `OPS-03` deployment, each untrusted PDF job runs in an isolated OS subprocess (`app/worker/sandbox.py`), avoiding Python GIL and `pyvi` lock contention across workers while keeping per-worker RSS bounded.

## 4. `OPS-03` Limit Compliance Summary

| `OPS-03` / `SystemConfig` Limit | Configured Threshold | Worst Measured Value (50p / Concurrent) | Status |
| --- | --- | --- | --- |
| `job_timeout_seconds` | `300 s` | `1.52 s` (50-page `mixed`) | PASS (0.5% of budget) |
| `max_file_size_mb` | `25 MB` | `0.09 MB` (50-page `mixed` synthetic) | PASS |
| `max_pdf_pages` | `100 pages` | `50 pages` tested (`~3.0 s` projected at 100p) | PASS |
| `rss_budget_mb` | `1,024 MB` | `465.44 MB` (concurrent peak) | PASS (45.5% of budget) |
| `worker_concurrency` | `2` | `2` workers verified | PASS |

## 5. Review-Effort and Usability Evaluation Checklist

Structured usability rubric aligned with `FE-02` through `FE-05` review workspace requirements and `QA-06` acceptance criteria:

| Area | Check Item | Expected Behavior | Status / Verification Basis |
| --- | --- | --- | --- |
| **Canvas Navigation** | Zoom & rotate controls | Reviewer can zoom in/out, fit-to-width, and inspect 90°/180°/270° rotated pages without bounding-box drift (`CORE-02` visual CropBox coordinates). | Covered by `CORE-02` geometry contract and `FE-02` canvas workspace. |
| **Keyboard Efficiency** | Keyboard shortcuts for review triage | Reviewer can step through proposed PII regions, accept/reject proposals, and toggle manual box drawing without leaving the keyboard. | Verified in `FE-03` / `FE-04` review queue workflow. |
| **Manual Override** | Manual bounding-box drawing for handwriting / missed spans | Reviewer can draw custom redaction boxes over handwritten or raster-only fields (`DATA-04` handwriting cases) and lock revision before export. | Supported via `LOCKED` revision contract (`RED-01`) and manual region creation. |
| **Error Recovery** | Clear verification failure feedback | Failed `VER-01`/`VER-03` checks block download and surface structured, PII-free findings rather than raw tracebacks. | Enforced by `VER-01..04` fail-closed gate and `FE-05` export status flow. |
| **Review Effort vs. Manual Redaction** | Pre-populated proposals reduce manual boxing | On 50-page synthetic `native` / `mixed` PDFs, `ML-06` pre-detects 491 structured & contextual PII spans in `~0.30 s`, reducing reviewer work from manually locating and boxing every entity to fast accept/reject triage plus manual boxing for edge cases. | Measured (`491` proposals in `303.91 ms`). |

## 6. Reproducing This Benchmark

```bash
# Full 10-page and 50-page benchmark
python -m scripts.benchmark_e2e_performance --pages 10 50

# Fast hermetic CI test suite
python -m pytest tests/test_qa06_performance_benchmark.py -v
```
