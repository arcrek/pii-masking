---
title: "Internal FastAPI ML Serving Layer & Backend Client SDK"
date: 2026-12-04
summary: "Shipped PR #25 (issue #24): singleton fail-closed FastAPI ml-service, offset-only batch contracts, typed httpx MlServiceClient, zero-egress Compose wiring, and pyvi/thread-safety hardening."
---

# Internal FastAPI ML Serving Layer & Backend Client SDK

## What happened
- Completed `/ak-advise` + `/ak-atoz` end-to-end delivery for the internal model serving boundary connecting `PiiInferenceEngine` (`spacy_vn_19_ner` + VN/EN production rules) to backend/worker callers (tracked in issue `#24`, shipped in PR `#25`, merge commit `92f9e62`).
- Built shared Pydantic v2 offset-only batch contracts (`app/contracts/ml_service.py`), singleton FastAPI `ml-service` (`app/ml_service/main.py`), typed synchronous `httpx` SDK (`app/ml_service/client.py`), read-only readiness metadata on `PiiInferenceEngine` (`app/ml_service/inference.py`), system config/env templates (`config/system_config.py`, `.env.example`), and zero-egress `docker-compose.yml` wiring (`backend_internal` with `internal: true`, read-only `./checkpoints`, no `./storage`, `read_only: true`, `/ready` healthcheck).
- Real Python 3.11 Docker testing caught a critical latent runtime gap: `checkpoints/spacy_vn_19_ner/config.cfg` requires `pyvi` (`use_pyvi = true`), which was missing from `requirements.txt` and previously masked by `inference.py` catching `ImportError` as missing `spaCy`. Added `pyvi>=0.1.1,<1.0.0`, separated `spacy` vs dependency import errors, and wired `checkpoints_dir` directly from `SystemConfig`.
- Two rounds of isolated code review caught and resolved 3 blocking issues and 5 hardening gaps (`6b0ccea`): serialized `spacy` + `pyvi` (`pycrfsuite.Tagger`) inference via module-level `_SPACY_INFERENCE_LOCK` for thread safety under `ML_MAX_CONCURRENCY=2`, wrapped `MlServiceClient.detect_text()` Pydantic validation errors into PII-free `MlServiceValidationError`, aligned `.strip()` normalization and internal-whitespace rejection on `ML_SERVICE_TOKEN`, fixed path-prefixed `base_url` joining, moved `/v1/` auth/readiness checks into middleware before JSON body parsing, constrained `request_id` against log injection, scrubbed 422 `loc` entries, and returned sanitized `500` responses without re-raising raw tracebacks to Uvicorn.
- Verified `76 passed, 0 failed, 1 skipped` in Python 3.11 Docker (`tests/test_ml_serving_layer.py` 15/15 plus ML03/ML04/ML06/OPS01/Phase01 suites), `ruff check` clean (0 errors), `scripts/check_secrets.py` clean (266 files), and `docker compose config` valid.

## Decision
- Locked the HTTP serving contract (`POST /v1/detect` batch blocks returning strictly offset-only spans without raw PII `text`) and `MlServiceClient` as the narrow seam between backend/worker and ML models, keeping `main.py` concrete (no speculative multi-model plugin registry) while preserving forward compatibility for `opf_vn_19` and EN Presidio behind `PiiInferenceEngine`.
- Enforced fail-closed defaults on `/ready` and `/v1/detect` when `spacy_vn_19_ner` or `ML_SERVICE_TOKEN` is missing/invalid, requiring explicit `ALLOW_RULE_ONLY_FALLBACK=true` opt-in for dev/CI rule-only runs.

## Next steps
- Import `MlServiceClient` from `app.ml_service` when implementing Phase 2–3 `app/worker/analyze_job.py`, configuring `ML_SERVICE_URL` and `ML_SERVICE_TOKEN` in gitignored `.env`.
- Plug EN Presidio (`en_core_web_lg`) and optional `opf_vn_19` (`opf_high_ram`) behind `PiiInferenceEngine` in the next ML milestone without changing the HTTP contract or client SDK.
- Optional cleanup: widen `detect()` return type annotation in `app/ml_service/main.py` to `Union[DetectResponse, JSONResponse]` if strict `mypy` is enabled later.

> Historical work record — not durable authority. Prefer docs/specs/ADRs for current decisions.
