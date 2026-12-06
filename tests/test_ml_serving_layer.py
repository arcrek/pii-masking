"""Comprehensive tests for the ML serving layer (FastAPI server + MlServiceClient SDK).

Covers:
1. GET /health liveness probe
2. GET /ready with real spacy_vn_19_ner checkpoint loaded
3. Fail-closed missing checkpoint (allow_rule_only_fallback=False)
4. Opt-in rule-only fallback (allow_rule_only_fallback=True)
5. Fail-closed missing or weak ML_SERVICE_TOKEN configuration
6. Constant-time Bearer authentication enforcement (including unready fail-closed ordering)
7. Offset-only bilingual batch detection and slice accuracy
8. Request validation bounds and PII-free HTTP 422 error responses
9. PII-free and token-free server logs
10. MlServiceClient end-to-end integration, error mapping, bounded retries, and recovery
"""

from __future__ import annotations

import logging
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List

import httpx
from fastapi.testclient import TestClient

from app.contracts.ml_service import (
    MAX_CHARS_PER_BLOCK,
    MAX_DETECT_BLOCKS,
    MAX_TOTAL_CHARS,
    DetectBlockInput,
    DetectResponse,
    HealthResponse,
    ReadyResponse,
)
from app.ml_service.client import (
    MlServiceAuthError,
    MlServiceClient,
    MlServiceError,
    MlServiceUnavailableError,
    MlServiceValidationError,
)
from app.ml_service.inference import PiiInferenceEngine
from app.ml_service.main import create_app
from config.system_config import SystemConfig

VALID_TEST_TOKEN = "test-ml-service-token-0123456789abcdef"
WRONG_TEST_TOKEN = "test-wrong-service-token-fedcba987654321"
SHORT_TEST_TOKEN = "test-short"
DEFAULT_PLACEHOLDER_TEST_TOKEN = "change-this-test-ml-service-token-for-dev-only-32bytes"


class _MemoryLogHandler(logging.Handler):
    """In-memory logging handler recording raw and formatted messages."""

    def __init__(self) -> None:
        super().__init__()
        self.raw_messages: List[str] = []
        self.formatted_messages: List[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.raw_messages.append(record.getMessage())
        self.formatted_messages.append(self.format(record))


class TestMlServingLayer(unittest.TestCase):
    """End-to-end verification suite for app.ml_service.main and app.ml_service.client."""

    _shared_real_engine: PiiInferenceEngine

    @classmethod
    def setUpClass(cls) -> None:
        cls._shared_real_engine = PiiInferenceEngine(model_version="1.0.0")

    def _auth_headers(self, token: str = VALID_TEST_TOKEN) -> Dict[str, str]:
        return {"Authorization": f"Bearer {token}"}

    def _make_config(
        self,
        *,
        app_env: str = "development",
        ml_service_token: str = VALID_TEST_TOKEN,
        ml_max_concurrency: int = 2,
        allow_rule_only_fallback: bool = False,
    ) -> SystemConfig:
        return SystemConfig(
            app_env=app_env,
            ml_service_token=ml_service_token,
            ml_max_concurrency=ml_max_concurrency,
            allow_rule_only_fallback=allow_rule_only_fallback,
        )

    def _ready_app(self) -> Any:
        cfg = self._make_config()
        return create_app(
            config=cfg,
            engine_factory=lambda _cfg: self._shared_real_engine,
        )

    def test_01_health_returns_ok_unauthenticated(self) -> None:
        """GET /health returns 200 OK with expected HealthResponse schema without auth."""
        cfg = SystemConfig(
            app_env="development",
            ml_service_token=VALID_TEST_TOKEN,
            allow_rule_only_fallback=False,
        )
        app = create_app(config=cfg, engine_factory=lambda _cfg: self._shared_real_engine)

        with TestClient(app) as client:
            resp = client.get("/health")
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            parsed = HealthResponse.model_validate(body)
            self.assertEqual(parsed.status, "ok")
            self.assertEqual(parsed.service, "ml-service")
            self.assertEqual(parsed.version, cfg.system_version)

    def test_02_ready_returns_200_with_real_spacy_checkpoint(self) -> None:
        """GET /ready returns 200 when real spacy_vn_19_ner checkpoint and valid token are loaded."""
        cfg = SystemConfig(
            app_env="development",
            ml_service_token=VALID_TEST_TOKEN,
            allow_rule_only_fallback=False,
        )
        # Exercise default engine_factory against the real repository checkpoints/spacy_vn_19_ner
        app = create_app(config=cfg)

        with TestClient(app) as client:
            resp = client.get("/ready")
            self.assertEqual(resp.status_code, 200)
            parsed = ReadyResponse.model_validate(resp.json())
            self.assertEqual(parsed.status, "ready")
            self.assertTrue(parsed.ready)
            self.assertFalse(parsed.degraded)
            self.assertIn("spacy_vn_19_ner", parsed.loaded_models)
            self.assertTrue(parsed.model_version.startswith("spacy_vn_19_ner:"))
            self.assertIsNone(parsed.reason)

    def test_03_fail_closed_missing_checkpoint(self) -> None:
        """Missing checkpoint with allow_rule_only_fallback=False returns 503 on /ready and /v1/detect."""
        with tempfile.TemporaryDirectory() as empty_root:
            cfg = SystemConfig(
                app_env="development",
                ml_service_token=VALID_TEST_TOKEN,
                allow_rule_only_fallback=False,
            )
            app = create_app(
                config=cfg,
                engine_factory=lambda c: PiiInferenceEngine(
                    model_version=c.default_ner_version,
                    repo_root=empty_root,
                ),
            )

            with TestClient(app) as client:
                ready_resp = client.get("/ready")
                self.assertEqual(ready_resp.status_code, 503)
                ready_data = ReadyResponse.model_validate(ready_resp.json())
                self.assertEqual(ready_data.status, "not_ready")
                self.assertFalse(ready_data.ready)
                self.assertFalse(ready_data.degraded)
                self.assertNotIn("spacy_vn_19_ner", ready_data.loaded_models)
                self.assertIsNotNone(ready_data.reason)
                # Internal host directory path must not leak via unauthenticated /ready
                self.assertNotIn(empty_root, ready_data.reason or "")

                detect_resp = client.post(
                    "/v1/detect",
                    headers=self._auth_headers(),
                    json={"blocks": [{"block_id": "b1", "text": "email test@example.vn"}]},
                )
                self.assertEqual(detect_resp.status_code, 503)

    def test_04_opt_in_rule_only_fallback(self) -> None:
        """Missing checkpoint with allow_rule_only_fallback=True serves degraded rule-only detection."""
        with tempfile.TemporaryDirectory() as empty_root:
            cfg = SystemConfig(
                app_env="development",
                ml_service_token=VALID_TEST_TOKEN,
                allow_rule_only_fallback=True,
            )
            app = create_app(
                config=cfg,
                engine_factory=lambda c: PiiInferenceEngine(
                    model_version=c.default_ner_version,
                    repo_root=empty_root,
                ),
            )

            with TestClient(app) as client:
                ready_resp = client.get("/ready")
                self.assertEqual(ready_resp.status_code, 200)
                ready_data = ReadyResponse.model_validate(ready_resp.json())
                self.assertEqual(ready_data.status, "ready")
                self.assertTrue(ready_data.ready)
                self.assertTrue(ready_data.degraded)
                self.assertNotIn("spacy_vn_19_ner", ready_data.loaded_models)
                self.assertTrue(ready_data.model_version.startswith("rules_only:"))

                sample_text = "Liên hệ qua thư điện tử fallback.user@example.vn hoặc 0912 345 678."
                detect_resp = client.post(
                    "/v1/detect",
                    headers=self._auth_headers(),
                    json={"blocks": [{"block_id": "b1", "text": sample_text}]},
                )
                self.assertEqual(detect_resp.status_code, 200)
                raw = detect_resp.json()
                parsed = DetectResponse.model_validate(raw)
                self.assertTrue(parsed.degraded)
                self.assertTrue(parsed.model_version.startswith("rules_only:"))
                self.assertEqual(len(parsed.results), 1)

                groups = {s.canonical_group for s in parsed.results[0].spans}
                self.assertIn("EMAIL", groups)
                self.assertIn("PHONE", groups)
                for raw_span in raw["results"][0]["spans"]:
                    self.assertNotIn("text", raw_span)

    def test_05_fail_closed_missing_or_weak_token(self) -> None:
        """Empty token or short/placeholder token in production fails closed with 503."""
        bad_configs = [
            SystemConfig(app_env="development", ml_service_token=""),
            SystemConfig(app_env="production", ml_service_token=SHORT_TEST_TOKEN),
            SystemConfig(app_env="production", ml_service_token=DEFAULT_PLACEHOLDER_TEST_TOKEN),
        ]

        for cfg in bad_configs:
            app = create_app(
                config=cfg,
                engine_factory=lambda _cfg: self._shared_real_engine,
            )
            with TestClient(app) as client:
                ready_resp = client.get("/ready")
                self.assertEqual(ready_resp.status_code, 503)
                ready_data = ReadyResponse.model_validate(ready_resp.json())
                self.assertFalse(ready_data.ready)
                self.assertEqual(ready_data.status, "not_ready")

                detect_no_auth = client.post(
                    "/v1/detect",
                    json={"blocks": [{"block_id": "b1", "text": "hello"}]},
                )
                self.assertEqual(detect_no_auth.status_code, 503)

                detect_with_auth = client.post(
                    "/v1/detect",
                    headers=self._auth_headers(cfg.ml_service_token or VALID_TEST_TOKEN),
                    json={"blocks": [{"block_id": "b1", "text": "hello"}]},
                )
                self.assertEqual(detect_with_auth.status_code, 503)

    def test_06_bearer_auth_enforcement_and_order(self) -> None:
        """Missing, non-Bearer, malformed, and wrong tokens return 401 even when unready."""
        payload = {"blocks": [{"block_id": "b1", "text": "test@example.vn"}]}

        # Case 1: Ready server
        with TestClient(self._ready_app()) as client:
            for headers in (
                {},
                {"Authorization": "Basic dGVzdDp0ZXN0"},
                {"Authorization": "Bearer"},
                {"Authorization": "Bearer    "},
                self._auth_headers(WRONG_TEST_TOKEN),
            ):
                resp = client.post("/v1/detect", headers=headers, json=payload)
                self.assertEqual(resp.status_code, 401)
                self.assertEqual(resp.headers.get("www-authenticate"), "Bearer")

        # Case 2: Valid token configured, but checkpoint missing -> unauthenticated callers MUST still get 401
        with tempfile.TemporaryDirectory() as empty_root:
            cfg = SystemConfig(
                app_env="development",
                ml_service_token=VALID_TEST_TOKEN,
                allow_rule_only_fallback=False,
            )
            unready_app = create_app(
                config=cfg,
                engine_factory=lambda c: PiiInferenceEngine(
                    model_version=c.default_ner_version,
                    repo_root=empty_root,
                ),
            )
            with TestClient(unready_app) as client:
                missing_resp = client.post("/v1/detect", json=payload)
                self.assertEqual(missing_resp.status_code, 401)

                wrong_resp = client.post(
                    "/v1/detect",
                    headers=self._auth_headers(WRONG_TEST_TOKEN),
                    json=payload,
                )
                self.assertEqual(wrong_resp.status_code, 401)

                valid_resp = client.post(
                    "/v1/detect",
                    headers=self._auth_headers(VALID_TEST_TOKEN),
                    json=payload,
                )
                self.assertEqual(valid_resp.status_code, 503)

    def test_07_offset_only_batch_detection_and_accuracy(self) -> None:
        """Batch Vietnamese + English detection returns offset-only spans slicing exact PII values."""
        vn_text = (
            "Ông Nguyễn Văn An có số CCCD 079095001234, thư điện tử "
            "an.nguyen@example.vn và số điện thoại 0912 345 678."
        )
        en_text = (
            "Please transfer fees to IBAN: DE89 3704 0044 0532 0130 00 "
            "or call +1-202-555-0199."
        )
        blocks_by_id = {"vn-1": vn_text, "en-1": en_text}

        with TestClient(self._ready_app()) as client:
            resp = client.post(
                "/v1/detect",
                headers=self._auth_headers(),
                json={
                    "request_id": "req-bilingual-01",
                    "blocks": [
                        {"block_id": "vn-1", "text": vn_text, "lang_hint": "auto"},
                        {"block_id": "en-1", "text": en_text, "lang_hint": "auto"},
                    ],
                },
            )
            self.assertEqual(resp.status_code, 200)
            raw = resp.json()
            parsed = DetectResponse.model_validate(raw)
            self.assertEqual(parsed.request_id, "req-bilingual-01")
            self.assertFalse(parsed.degraded)
            self.assertTrue(parsed.model_version.startswith("spacy_vn_19_ner:"))
            self.assertEqual(len(parsed.results), 2)

            # Assert strictly offset-only raw JSON (no "text" key anywhere in spans)
            for raw_block in raw["results"]:
                block_text = blocks_by_id[raw_block["block_id"]]
                for raw_span in raw_block["spans"]:
                    self.assertNotIn("text", raw_span)
                    self.assertGreaterEqual(raw_span["start"], 0)
                    self.assertLess(raw_span["start"], raw_span["end"])
                    self.assertLessEqual(raw_span["end"], len(block_text))

            results_by_id = {r.block_id: r for r in parsed.results}

            vn_res = results_by_id["vn-1"]
            self.assertEqual(vn_res.detected_lang, "vi")
            vn_slices = {vn_text[s.start : s.end] for s in vn_res.spans}
            vn_groups = {s.canonical_group for s in vn_res.spans}
            self.assertIn("079095001234", vn_slices)
            self.assertIn("an.nguyen@example.vn", vn_slices)
            self.assertIn("0912 345 678", vn_slices)
            self.assertTrue({"ID_NUMBER", "EMAIL", "PHONE"}.issubset(vn_groups))
            self.assertIn("PERSON", vn_groups)
            person_slices = [
                vn_text[s.start : s.end]
                for s in vn_res.spans
                if s.canonical_group == "PERSON"
            ]
            self.assertTrue(any("Nguyễn" in s for s in person_slices))

            en_res = results_by_id["en-1"]
            self.assertEqual(en_res.detected_lang, "en")
            en_slices = {en_text[s.start : s.end] for s in en_res.spans}
            en_groups = {s.canonical_group for s in en_res.spans}
            self.assertIn("DE89 3704 0044 0532 0130 00", en_slices)
            self.assertIn("+1-202-555-0199", en_slices)
            self.assertTrue({"ID_NUMBER", "PHONE"}.issubset(en_groups))

    def test_08_validation_bounds_and_pii_free_422_errors(self) -> None:
        """Invalid payloads return 422 with sanitized details that never echo raw PII sentinels."""
        sentinel_cccd = "079095001234"
        sentinel_email = "secret.pii@example.vn"

        invalid_payloads: List[Dict[str, Any]] = [
            # Duplicate block_id
            {
                "blocks": [
                    {"block_id": "dup-id", "text": f"CCCD {sentinel_cccd}"},
                    {"block_id": "dup-id", "text": f"Email {sentinel_email}"},
                ]
            },
            # Empty block_id
            {
                "blocks": [
                    {"block_id": "", "text": f"CCCD {sentinel_cccd} {sentinel_email}"}
                ]
            },
            # Extra forbidden field
            {
                "blocks": [
                    {"block_id": "b1", "text": f"CCCD {sentinel_cccd}"}
                ],
                "unexpected_extra": sentinel_email,
            },
            # Exceeding MAX_DETECT_BLOCKS
            {
                "blocks": [
                    {"block_id": f"b-{i}", "text": f"{sentinel_cccd} {sentinel_email}"}
                    for i in range(MAX_DETECT_BLOCKS + 1)
                ]
            },
            # Exceeding MAX_CHARS_PER_BLOCK
            {
                "blocks": [
                    {
                        "block_id": "oversize",
                        "text": f"{sentinel_cccd} {sentinel_email} " + ("x" * MAX_CHARS_PER_BLOCK),
                    }
                ]
            },
        ]

        with TestClient(self._ready_app()) as client:
            for payload in invalid_payloads:
                resp = client.post(
                    "/v1/detect",
                    headers=self._auth_headers(),
                    json=payload,
                )
                self.assertEqual(resp.status_code, 422)
                self.assertNotIn(sentinel_cccd, resp.text)
                self.assertNotIn(sentinel_email, resp.text)

                body = resp.json()
                self.assertIn("detail", body)
                self.assertIsInstance(body["detail"], list)
                self.assertGreater(len(body["detail"]), 0)
                for err in body["detail"]:
                    self.assertEqual(set(err.keys()), {"loc", "msg", "type"})
                    self.assertNotIn("input", err)
                    self.assertNotIn("ctx", err)

    def test_09_server_logs_are_pii_and_token_free(self) -> None:
        """Server logs emitted during POST /v1/detect contain metadata only, never PII or tokens."""
        server_logger = logging.getLogger("app.ml_service.main")
        mem_handler = _MemoryLogHandler()
        server_logger.addHandler(mem_handler)

        pii_name = "Nguyễn Văn An"
        pii_cccd = "079095001234"
        pii_email = "secret.pii@example.vn"

        try:
            with TestClient(self._ready_app()) as client:
                resp = client.post(
                    "/v1/detect",
                    headers=self._auth_headers(VALID_TEST_TOKEN),
                    json={
                        "request_id": "req-log-hygiene-01",
                        "blocks": [
                            {
                                "block_id": "b1",
                                "text": f"Ông {pii_name}, CCCD {pii_cccd}, email {pii_email}.",
                            }
                        ],
                    },
                )
                self.assertEqual(resp.status_code, 200)
        finally:
            server_logger.removeHandler(mem_handler)

        self.assertGreater(len(mem_handler.raw_messages), 0)
        self.assertTrue(
            any("detect_completed" in msg for msg in mem_handler.raw_messages),
            "Expected detect_completed metadata log entry.",
        )
        all_logged = "\n".join(mem_handler.raw_messages + mem_handler.formatted_messages)
        for forbidden in (pii_name, pii_cccd, pii_email, VALID_TEST_TOKEN):
            self.assertNotIn(forbidden, all_logged)

    def test_10_ml_service_client_integration_errors_and_retries(self) -> None:
        """MlServiceClient integrates end-to-end with FastAPI and enforces error/retry semantics."""
        with TestClient(self._ready_app()) as test_client:
            # 10a. End-to-end health, ready, detect_blocks, detect_text via injected TestClient
            with MlServiceClient(
                base_url="http://testserver",
                token=VALID_TEST_TOKEN,
                max_retries=2,
                retry_backoff_seconds=0.0,
                http_client=test_client,
            ) as sdk:
                health = sdk.health()
                self.assertEqual(health.status, "ok")
                self.assertEqual(health.service, "ml-service")

                ready = sdk.ready()
                self.assertTrue(ready.ready)
                self.assertFalse(ready.degraded)
                self.assertIn("spacy_vn_19_ner", ready.loaded_models)

                vn_text = "Thư điện tử contact.sdk@example.vn và CCCD 079095001234."
                batch_resp = sdk.detect_blocks(
                    [DetectBlockInput(block_id="sdk-1", text=vn_text, lang_hint="auto")],
                    request_id="req-sdk-batch",
                )
                self.assertEqual(batch_resp.request_id, "req-sdk-batch")
                self.assertEqual(len(batch_resp.results), 1)
                slices = {vn_text[s.start : s.end] for s in batch_resp.results[0].spans}
                self.assertIn("contact.sdk@example.vn", slices)
                self.assertIn("079095001234", slices)

                single_res = sdk.detect_text(vn_text, block_id="sdk-single")
                self.assertEqual(single_res.block_id, "sdk-single")
                single_slices = {vn_text[s.start : s.end] for s in single_res.spans}
                self.assertIn("contact.sdk@example.vn", single_slices)

            # Injected http_client must remain open after exiting MlServiceClient context manager
            self.assertEqual(test_client.get("/health").status_code, 200)

            # 10b. Live server 401 -> MlServiceAuthError and 422 -> MlServiceValidationError
            bad_auth_sdk = MlServiceClient(
                base_url="http://testserver",
                token=WRONG_TEST_TOKEN,
                max_retries=2,
                retry_backoff_seconds=0.0,
                http_client=test_client,
            )
            with self.assertRaises(MlServiceAuthError) as auth_ctx:
                bad_auth_sdk.detect_text("email test@example.vn")
            self.assertEqual(auth_ctx.exception.status_code, 401)

            good_sdk = MlServiceClient(
                base_url="http://testserver",
                token=VALID_TEST_TOKEN,
                max_retries=2,
                retry_backoff_seconds=0.0,
                http_client=test_client,
            )
            with self.assertRaises(MlServiceValidationError) as val_ctx:
                good_sdk.detect_blocks(
                    [
                        {"block_id": "dup", "text": "one"},
                        {"block_id": "dup", "text": "two"},
                    ]
                )
            self.assertEqual(val_ctx.exception.status_code, 422)

            # 10c. 401 does NOT retry (attempts == 1)
            attempts_401 = 0

            def handle_401(_request: httpx.Request) -> httpx.Response:
                nonlocal attempts_401
                attempts_401 += 1
                return httpx.Response(401, json={"detail": "Invalid bearer token."})

            with MlServiceClient(
                base_url="http://testserver",
                token=VALID_TEST_TOKEN,
                max_retries=2,
                retry_backoff_seconds=0.0,
                transport=httpx.MockTransport(handle_401),
            ) as client_401:
                with self.assertRaises(MlServiceAuthError) as ctx:
                    client_401.detect_text("hello")
                self.assertEqual(ctx.exception.status_code, 401)
            self.assertEqual(attempts_401, 1)

            # 10d. 422 does NOT retry (attempts == 1)
            attempts_422 = 0

            def handle_422(_request: httpx.Request) -> httpx.Response:
                nonlocal attempts_422
                attempts_422 += 1
                return httpx.Response(
                    422,
                    json={"detail": [{"loc": ["body", "blocks"], "msg": "Invalid", "type": "value_error"}]},
                )

            with MlServiceClient(
                base_url="http://testserver",
                token=VALID_TEST_TOKEN,
                max_retries=2,
                retry_backoff_seconds=0.0,
                transport=httpx.MockTransport(handle_422),
            ) as client_422:
                with self.assertRaises(MlServiceValidationError) as ctx:
                    client_422.detect_text("hello")
                self.assertEqual(ctx.exception.status_code, 422)
            self.assertEqual(attempts_422, 1)

            # 10e. Persistent 503 retries exactly 1 + max_retries times then raises MlServiceUnavailableError
            attempts_503 = 0

            def handle_503(_request: httpx.Request) -> httpx.Response:
                nonlocal attempts_503
                attempts_503 += 1
                return httpx.Response(503, json={"detail": "Service temporarily unavailable"})

            with MlServiceClient(
                base_url="http://testserver",
                token=VALID_TEST_TOKEN,
                max_retries=2,
                retry_backoff_seconds=0.0,
                transport=httpx.MockTransport(handle_503),
            ) as client_503:
                with self.assertRaises(MlServiceUnavailableError) as ctx:
                    client_503.detect_text("hello")
                self.assertEqual(ctx.exception.status_code, 503)
            self.assertEqual(attempts_503, 3)

            # 10f. Transient 503 followed by live 200 succeeds via retry recovery
            attempts_recovery = 0

            def handle_recovery(request: httpx.Request) -> httpx.Response:
                nonlocal attempts_recovery
                attempts_recovery += 1
                if attempts_recovery == 1:
                    return httpx.Response(503, json={"detail": "Warming up"})
                forwarded = test_client.request(
                    method=request.method,
                    url=request.url.path,
                    headers=dict(request.headers),
                    content=request.content,
                )
                return httpx.Response(
                    status_code=forwarded.status_code,
                    headers=forwarded.headers,
                    content=forwarded.content,
                )

            with MlServiceClient(
                base_url="http://testserver",
                token=VALID_TEST_TOKEN,
                max_retries=2,
                retry_backoff_seconds=0.0,
                transport=httpx.MockTransport(handle_recovery),
            ) as client_recovery:
                recovery_text = "Liên hệ recovery@example.vn ngay."
                recovered = client_recovery.detect_text(recovery_text, block_id="rec-1")
                self.assertEqual(attempts_recovery, 2)
                recovered_slices = {
                    recovery_text[s.start : s.end] for s in recovered.spans
                }
                self.assertIn("recovery@example.vn", recovered_slices)

            # 10g. Transport ConnectError retries 1 + max_retries times then raises MlServiceUnavailableError
            attempts_conn = 0

            def handle_conn_error(request: httpx.Request) -> httpx.Response:
                nonlocal attempts_conn
                attempts_conn += 1
                raise httpx.ConnectError("connection refused", request=request)

            with MlServiceClient(
                base_url="http://testserver",
                token=VALID_TEST_TOKEN,
                max_retries=2,
                retry_backoff_seconds=0.0,
                transport=httpx.MockTransport(handle_conn_error),
            ) as client_conn:
                with self.assertRaises(MlServiceUnavailableError) as ctx:
                    client_conn.ready()
                self.assertIsNone(ctx.exception.status_code)
            self.assertEqual(attempts_conn, 3)

        # 10h. ready() against an unready FastAPI app raises MlServiceUnavailableError (503)
        with tempfile.TemporaryDirectory() as empty_root:
            unready_cfg = SystemConfig(
                app_env="development",
                ml_service_token=VALID_TEST_TOKEN,
                allow_rule_only_fallback=False,
            )
            unready_app = create_app(
                config=unready_cfg,
                engine_factory=lambda c: PiiInferenceEngine(
                    model_version=c.default_ner_version,
                    repo_root=empty_root,
                ),
            )
            with TestClient(unready_app) as unready_test_client:
                with MlServiceClient(
                    base_url="http://testserver",
                    token=VALID_TEST_TOKEN,
                    max_retries=1,
                    retry_backoff_seconds=0.0,
                    http_client=unready_test_client,
                ) as unready_sdk:
                    with self.assertRaises(MlServiceUnavailableError) as ready_ctx:
                        unready_sdk.ready()
                    self.assertEqual(ready_ctx.exception.status_code, 503)

    def test_11_concurrent_vietnamese_detection_is_thread_safe(self) -> None:
        """Concurrent Vietnamese /v1/detect calls under ml_max_concurrency=2 must not race in spaCy/pyvi."""
        cfg = self._make_config(ml_max_concurrency=2)
        app = create_app(config=cfg)
        vn_text = "Khách hàng Nguyễn Văn An, CCCD 079095001234, email an.nguyen@example.vn, ĐT 0912 345 678."

        with TestClient(app) as client:
            def call_once(idx: int) -> Dict[str, Any]:
                resp = client.post(
                    "/v1/detect",
                    headers=self._auth_headers(),
                    json={
                        "request_id": f"req-concurrent-{idx}",
                        "blocks": [{"block_id": f"b-{idx}", "text": vn_text, "lang_hint": "auto"}],
                    },
                )
                self.assertEqual(resp.status_code, 200)
                return resp.json()

            with ThreadPoolExecutor(max_workers=6) as pool:
                responses = list(pool.map(call_once, range(6)))

        self.assertEqual(len(responses), 6)
        for idx, body in enumerate(responses):
            self.assertEqual(body["request_id"], f"req-concurrent-{idx}")
            spans = body["results"][0]["spans"]
            slices = {vn_text[s["start"] : s["end"]] for s in spans}
            self.assertIn("079095001234", slices)
            self.assertIn("an.nguyen@example.vn", slices)
            self.assertTrue(all("text" not in s for s in spans))

    def test_12_whitespace_padded_token_consistency_and_internal_whitespace_rejected(self) -> None:
        """Leading/trailing token whitespace is stripped consistently; internal whitespace fails closed."""
        padded_token = f"  {VALID_TEST_TOKEN}\n"
        cfg = self._make_config(ml_service_token=padded_token)
        app = create_app(config=cfg)

        with TestClient(app) as test_client:
            self.assertEqual(test_client.get("/ready").status_code, 200)
            with MlServiceClient(
                base_url="http://testserver",
                token=padded_token,
                http_client=test_client,
            ) as sdk:
                res = sdk.detect_text("Email: padded@example.vn", block_id="pad-1")
                self.assertEqual(res.block_id, "pad-1")
                self.assertTrue(
                    any("Email: padded@example.vn"[s.start : s.end] == "padded@example.vn" for s in res.spans)
                )

        bad_cfg = self._make_config(ml_service_token="test-token with-internal-space-1234567890")
        bad_app = create_app(config=bad_cfg)
        with TestClient(bad_app) as bad_client:
            self.assertEqual(bad_client.get("/ready").status_code, 503)

    def test_13_detect_text_validation_error_is_typed_and_pii_free(self) -> None:
        """MlServiceClient.detect_text() wraps Pydantic validation errors as PII-free MlServiceValidationError."""
        sentinel_pii = "079095001234 secret.pii@example.vn"
        with MlServiceClient(
            base_url="http://testserver",
            token=VALID_TEST_TOKEN,
            transport=httpx.MockTransport(lambda req: httpx.Response(200)),
        ) as sdk:
            with self.assertRaises(MlServiceValidationError) as ctx_empty_id:
                sdk.detect_text(sentinel_pii, block_id="")
            self.assertNotIn("079095001234", str(ctx_empty_id.exception))
            self.assertNotIn("secret.pii@example.vn", str(ctx_empty_id.exception))
            self.assertNotIn("079095001234", ctx_empty_id.exception.detail or "")

            oversized = sentinel_pii + ("x" * MAX_CHARS_PER_BLOCK)
            with self.assertRaises(MlServiceValidationError) as ctx_over:
                sdk.detect_text(oversized, block_id="too-big")
            self.assertNotIn("079095001234", str(ctx_over.exception))
            self.assertNotIn("secret.pii@example.vn", ctx_over.exception.detail or "")

    def test_14_client_preserves_base_url_path_prefix_and_no_retry_on_500(self) -> None:
        """MlServiceClient preserves path prefixes on base_url and never retries HTTP 500."""
        seen_urls: List[str] = []
        attempts_500 = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts_500
            seen_urls.append(str(request.url))
            if request.url.path.endswith("/health"):
                return httpx.Response(200, json={"status": "ok", "service": "ml-service", "version": "0.1.0"})
            attempts_500 += 1
            return httpx.Response(500, json={"detail": "Internal server error."})

        with MlServiceClient(
            base_url="http://proxy.internal/ml-api",
            token=VALID_TEST_TOKEN,
            max_retries=2,
            retry_backoff_seconds=0.0,
            transport=httpx.MockTransport(handler),
        ) as sdk:
            health = sdk.health()
            self.assertEqual(health.status, "ok")
            self.assertEqual(seen_urls[0], "http://proxy.internal/ml-api/health")

            with self.assertRaises(MlServiceError) as ctx:
                sdk.detect_text("Hello world", block_id="b0")
            self.assertEqual(ctx.exception.status_code, 500)
            self.assertEqual(attempts_500, 1)
            self.assertEqual(seen_urls[1], "http://proxy.internal/ml-api/v1/detect")

    def test_15_auth_before_body_parsing_bounds_and_sanitized_500(self) -> None:
        """Malformed JSON without auth returns 401; log-injection request_id, MAX_TOTAL_CHARS, empty text, and 500 behave safely."""
        cfg = self._make_config()
        app = create_app(config=cfg)

        with TestClient(app) as client:
            # Unauthenticated malformed JSON must get 401 (middleware runs before body parsing)
            resp_malformed_unauth = client.post(
                "/v1/detect",
                content="{bad json",
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(resp_malformed_unauth.status_code, 401)

            # Log-injection request_id rejected with 422
            resp_bad_req_id = client.post(
                "/v1/detect",
                headers=self._auth_headers(),
                json={
                    "request_id": "req-1\nfake_log=true",
                    "blocks": [{"block_id": "b1", "text": "hello"}],
                },
            )
            self.assertEqual(resp_bad_req_id.status_code, 422)

            # Extra forbidden key containing PII must be scrubbed in 422 loc
            resp_pii_key = client.post(
                "/v1/detect",
                headers=self._auth_headers(),
                json={
                    "blocks": [{"block_id": "b1", "text": "hello"}],
                    "secret.pii@example.vn": 1,
                },
            )
            self.assertEqual(resp_pii_key.status_code, 422)
            self.assertNotIn("secret.pii@example.vn", resp_pii_key.text)

            # Empty blocks list rejected with 422
            resp_empty_blocks = client.post(
                "/v1/detect",
                headers=self._auth_headers(),
                json={"blocks": []},
            )
            self.assertEqual(resp_empty_blocks.status_code, 422)

            # MAX_TOTAL_CHARS exceeded across multiple valid-length blocks rejected with 422
            chunk_len = MAX_CHARS_PER_BLOCK - 10
            num_blocks = (MAX_TOTAL_CHARS // chunk_len) + 1
            resp_over_total = client.post(
                "/v1/detect",
                headers=self._auth_headers(),
                json={
                    "blocks": [
                        {"block_id": f"big-{i}", "text": "a" * chunk_len}
                        for i in range(num_blocks)
                    ]
                },
            )
            self.assertEqual(resp_over_total.status_code, 422)

            # Empty text string inside valid block returns 200 with empty spans
            resp_empty_text = client.post(
                "/v1/detect",
                headers=self._auth_headers(),
                json={"blocks": [{"block_id": "empty-1", "text": ""}]},
            )
            self.assertEqual(resp_empty_text.status_code, 200)
            self.assertEqual(resp_empty_text.json()["results"][0]["spans"], [])

        # Unhandled inference failure returns clean JSON 500 without leaking PII or re-raising
        class _ExplodingEngine(PiiInferenceEngine):
            def predict(self, text: str, lang_hint: str = "auto"):  # type: ignore[override]
                raise RuntimeError(f"boom on {text}")

        exploding_app = create_app(
            config=self._make_config(allow_rule_only_fallback=True),
            engine_factory=lambda c: _ExplodingEngine(model_version=c.default_ner_version),
        )
        with TestClient(exploding_app, raise_server_exceptions=True) as exploding_client:
            resp_500 = exploding_client.post(
                "/v1/detect",
                headers=self._auth_headers(),
                json={
                    "request_id": "req-boom-1",
                    "blocks": [{"block_id": "b1", "text": "CCCD 079095001234"}],
                },
            )
            self.assertEqual(resp_500.status_code, 500)
            self.assertEqual(resp_500.json()["detail"], "Internal server error.")
            self.assertEqual(resp_500.json()["request_id"], "req-boom-1")
            self.assertNotIn("079095001234", resp_500.text)


if __name__ == "__main__":
    unittest.main()
