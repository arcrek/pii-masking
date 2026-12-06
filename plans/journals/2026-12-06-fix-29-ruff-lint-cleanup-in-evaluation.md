---
title: "Fix #29 ruff lint cleanup in evaluation/"
date: 2026-12-06
summary: "Cleaned up 21 ruff lint errors across evaluation/ modules and notebook, and removed extend-exclude from pyproject.toml"
---

# Fix #29 ruff lint cleanup in evaluation/

## What happened
Issue #29 tracked pre-existing ruff lint errors in `evaluation/` that had required `extend-exclude = ["evaluation"]` in `pyproject.toml` during PR #30.

Reproducing with ruff 0.17.6 (`ruff check --config 'exclude = []' --config 'extend-exclude = []' --select E,F,W,I --ignore E501 evaluation/`) reported 21 errors across 10 files (including 2 in `evaluation/pii_evaluation_benchmark.ipynb`):
- `I001` unsorted/unformatted import blocks (`colab_train_and_infer_vn.py`, `generate_business_holdout.py`, `generate_reports.py`, `hybrid_rules.py`, `metrics.py`, `pii_evaluation_benchmark.ipynb`, `run_vn_benchmark.py`, `test_vn_evaluation.py`)
- `F401` unused imports (`collections.defaultdict`, `torch`, `evaluation.metrics.f1_score` in `run_vn_benchmark.py`; `json`, `pathlib.Path` in `test_evaluation.py`; `generate_documents` in `pii_evaluation_benchmark.ipynb`)
- `F841` unused locals (`text` in `generate_business_holdout.py:49`, `slices_grav` in `generate_reports.py:41`)
- `E741` ambiguous variable name `l` (`generate_reports.py:114,120,336,342`, `prepare_vn_data.py:170`)

## Decision
- Fixed all 21 violations in-place with minimal edits (removed unused imports/locals, sorted import blocks, renamed loop/lambda variable `l` to `lbl`).
- Also updated `evaluation/build_notebook.py` to match the cleaned import cell in `evaluation/pii_evaluation_benchmark.ipynb` so regenerating the notebook will not re-introduce lint violations.
- Removed `extend-exclude = ["evaluation"]` from `[tool.ruff]` in `pyproject.toml` so CI enforces uniform zero-error linting across the entire repository.

## Verification
- `.venv/bin/ruff check --no-cache .` -> `All checks passed!`
- `.venv/bin/pytest evaluation/test_evaluation.py evaluation/test_vn_evaluation.py -v` -> `10 passed in 0.59s`
- `python3 -m py_compile evaluation/*.py` and `generate_reports.py` report-builder smoke check -> passed
- `python3 scripts/check_secrets.py --path .` -> passed (277 files scanned)

## Next steps
- Shipped on branch `chore/evaluation-ruff-lint` (synced cleanly with `origin/main` at `e8f4c1e`) after fresh-context pre-landing review approved with 0 critical findings.

> Historical work record — not durable authority. Prefer docs/specs/ADRs for current decisions.
