"""FastAPI ML inference serving application for bilingual PII detection.

Provides an isolated internal HTTP serving layer with:
- Singleton PiiInferenceEngine initialization via FastAPI lifespan
- Fail-closed readiness gating (requires valid ML_SERVICE_TOKEN and loaded spaCy model
  unless ALLOW_RULE_ONLY_FALLBACK=true is explicitly enabled)
- Constant-time Bearer token authentication on POST /v1/detect
- Bounded concurrency via asyncio.Semaphore + asyncio.to_thread offloading
- Strictly offset-only span responses (no raw PII text in responses, 422 errors, or logs)
"""

from __future__ import annotations

import asyncio
import hmac
import re
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any, Callable, Dict, List, Optional, Union

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.contracts.ml_service import (
    DetectBlockResult,
    DetectedSpanDTO,
    DetectRequest,
    DetectResponse,
    HealthResponse,
    ReadyResponse,
)
from app.ml_service.inference import PiiInferenceEngine
from config.logger import (
    PII_LOG_PATTERNS,
    SECRET_PATTERNS,
    configure_global_logging,
    get_logger,
)
from config.system_config import SYSTEM_VERSION, SystemConfig

EngineFactory = Callable[[SystemConfig], PiiInferenceEngine]

_ABS_PATH_RE = re.compile(r"(?<!\w)(?:/[A-Za-z0-9_.\-]+){2,}|[A-Za-z]:\\[^\s,;]+")


def _scrub_text(value: str) -> str:
    """Scrub secrets, raw PII patterns, and host filesystem paths from a message."""
    sanitized = value
    for pattern, replacement in SECRET_PATTERNS:
        sanitized = pattern.sub(replacement, sanitized)
    for pattern, replacement in PII_LOG_PATTERNS:
        sanitized = pattern.sub(replacement, sanitized)
    sanitized = _ABS_PATH_RE.sub("[REDACTED_PATH]", sanitized)
    return sanitized


def _sanitize_reason(reason: Optional[str]) -> Optional[str]:
    """Return a safe, human-readable readiness reason without tokens or sensitive paths."""
    if not reason:
        return None
    return _scrub_text(str(reason))


def _default_engine_factory(cfg: SystemConfig) -> PiiInferenceEngine:
    """Instantiate PiiInferenceEngine using SystemConfig checkpoint settings."""
    return PiiInferenceEngine(
        model_version=cfg.default_ner_version,
        checkpoints_dir=cfg.checkpoints_dir,
    )


def _resolve_model_version(
    cfg: SystemConfig,
    engine: Optional[PiiInferenceEngine],
) -> str:
    """Build canonical serving model version identifier."""
    if engine is None:
        return f"uninitialized:{cfg.default_ner_version}"
    if engine.is_spacy_loaded:
        return f"{cfg.default_ner_model}:{engine.model_version}"
    return f"rules_only:{engine.model_version}"


def _run_batch_inference(
    engine: PiiInferenceEngine,
    payload: DetectRequest,
) -> List[DetectBlockResult]:
    """Run synchronous PII detection across request blocks and emit offset-only spans."""
    results: List[DetectBlockResult] = []
    for block in payload.blocks:
        detected_lang = (
            engine.detect_language(block.text)
            if block.lang_hint == "auto"
            else block.lang_hint
        )
        entities = engine.predict(block.text, lang_hint=detected_lang)
        spans = [
            DetectedSpanDTO(
                entity_id=entity.entity_id,
                start=entity.start,
                end=entity.end,
                raw_label=entity.raw_label,
                canonical_group=entity.canonical_group,
                score=float(entity.score),
                source=entity.source,
                model_version=entity.model_version,
                attribution=entity.attribution,
            )
            for entity in entities
        ]
        results.append(
            DetectBlockResult(
                block_id=block.block_id,
                detected_lang=detected_lang,
                spans=spans,
            )
        )
    return results


def _require_auth_and_ready(request: Request) -> None:
    """Enforce fail-closed auth and readiness checks in strict security order.

    1. Fail closed (503) if server ML_SERVICE_TOKEN configuration is invalid.
    2. Validate Bearer token with constant-time comparison (401 on missing/invalid).
    3. Fail closed (503) if service is not ready (only after caller is authenticated).
    """
    state = request.app.state

    if not getattr(state, "token_valid", False):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Service not ready: invalid ML_SERVICE_TOKEN configuration.",
        )

    auth_header = request.headers.get("authorization")
    if not auth_header:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Authorization header.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    scheme, sep, credentials = auth_header.strip().partition(" ")
    provided_token = credentials.strip()
    if scheme.lower() != "bearer" or not sep or not provided_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Authorization header format. Expected Bearer token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    expected_token: str = getattr(state, "expected_token", "")
    if not expected_token or not hmac.compare_digest(
        provided_token.encode("utf-8"),
        expected_token.encode("utf-8"),
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid bearer token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not getattr(state, "ready", False):
        reason = getattr(state, "not_ready_reason", None) or "ML service is not ready."
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=reason,
        )


def create_app(
    config: Optional[SystemConfig] = None,
    engine_factory: Optional[EngineFactory] = None,
) -> FastAPI:
    """Create and configure the ML serving FastAPI application."""
    factory = engine_factory or _default_engine_factory
    initial_version = config.system_version if config is not None else SYSTEM_VERSION

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        cfg = config if config is not None else SystemConfig.from_env()
        configure_global_logging(scrub_pii=cfg.safe_logging)
        cfg.validate_startup_security(require_jwt=False)
        logger = get_logger("app.ml_service.main", scrub_pii=cfg.safe_logging)

        engine = factory(cfg)
        semaphore = asyncio.Semaphore(max(1, int(cfg.ml_max_concurrency)))

        token_err = cfg.validate_ml_service_token()
        if token_err is not None:
            token_valid = False
            expected_token = ""
            is_ready = False
            is_degraded = False
            not_ready_reason = _sanitize_reason(token_err)
        else:
            token_valid = True
            expected_token = cfg.ml_service_token.strip()
            if engine.is_spacy_loaded:
                is_ready = True
                is_degraded = False
                not_ready_reason = None
            elif cfg.allow_rule_only_fallback:
                is_ready = True
                is_degraded = True
                not_ready_reason = None
            else:
                is_ready = False
                is_degraded = False
                not_ready_reason = _sanitize_reason(
                    engine.model_load_error
                    or "Required spacy_vn_19_ner model is not loaded."
                )

        application.state.config = cfg
        application.state.engine = engine
        application.state.semaphore = semaphore
        application.state.ready = is_ready
        application.state.degraded = is_degraded
        application.state.not_ready_reason = not_ready_reason
        application.state.token_valid = token_valid
        application.state.expected_token = expected_token

        model_version = _resolve_model_version(cfg, engine)
        if not is_ready:
            logger.error(
                "ml_service_not_ready model_version=%s reason=%s",
                model_version,
                not_ready_reason or "unknown",
            )
        elif is_degraded:
            logger.warning(
                "ml_service_degraded_mode allow_rule_only_fallback=true model_version=%s loaded_models=%s",
                model_version,
                engine.loaded_models,
            )
        else:
            logger.info(
                "ml_service_ready model_version=%s loaded_models=%s max_concurrency=%d",
                model_version,
                engine.loaded_models,
                max(1, int(cfg.ml_max_concurrency)),
            )

        try:
            yield
        finally:
            application.state.ready = False
            logger.info("ml_service_shutdown")

    application = FastAPI(
        title="PII Masking ML Serving API",
        version=initial_version,
        lifespan=lifespan,
    )

    # Safe fail-closed defaults prior to lifespan execution
    application.state.config = config
    application.state.engine = None
    application.state.semaphore = None
    application.state.ready = False
    application.state.degraded = False
    application.state.not_ready_reason = "ML service is initializing."
    application.state.token_valid = False
    application.state.expected_token = ""

    @application.middleware("http")
    async def v1_auth_and_ready_middleware(request: Request, call_next: Callable[..., Any]):
        """Run fail-closed auth and readiness checks on /v1/ routes before JSON body parsing."""
        if request.url.path.startswith("/v1/"):
            try:
                _require_auth_and_ready(request)
            except HTTPException as exc:
                return JSONResponse(
                    status_code=exc.status_code,
                    content={"detail": exc.detail},
                    headers=exc.headers or None,
                )
        return await call_next(request)

    @application.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        cfg = getattr(request.app.state, "config", None)
        scrub = cfg.safe_logging if cfg is not None else True
        logger = get_logger("app.ml_service.main", scrub_pii=scrub)

        sanitized_errors: List[Dict[str, Any]] = []
        for err in exc.errors():
            sanitized_loc = [
                part if isinstance(part, int) else _scrub_text(str(part))
                for part in err.get("loc", [])
            ]
            sanitized_errors.append(
                {
                    "loc": sanitized_loc,
                    "msg": _scrub_text(str(err.get("msg", "Invalid input"))),
                    "type": str(err.get("type", "value_error")),
                }
            )

        logger.warning(
            "request_validation_failed path=%s error_count=%d",
            request.url.path,
            len(sanitized_errors),
        )
        return JSONResponse(
            status_code=422,
            content={"detail": sanitized_errors},
        )

    @application.exception_handler(Exception)
    async def unhandled_exception_handler(
        request: Request,
        exc: Exception,
    ) -> JSONResponse:
        cfg = getattr(request.app.state, "config", None)
        scrub = cfg.safe_logging if cfg is not None else True
        logger = get_logger("app.ml_service.main", scrub_pii=scrub)
        req_id = getattr(request.state, "request_id", None)

        logger.error(
            "unhandled_server_error request_id=%s error_type=%s",
            req_id or "unknown",
            type(exc).__name__,
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "detail": "Internal server error.",
                "request_id": req_id,
            },
        )

    @application.get("/health", response_model=HealthResponse)
    async def health(request: Request) -> HealthResponse:
        cfg = getattr(request.app.state, "config", None) or SystemConfig.from_env()
        return HealthResponse(
            status="ok",
            service="ml-service",
            version=cfg.system_version,
        )

    @application.get("/ready", response_model=ReadyResponse)
    async def ready(request: Request) -> JSONResponse:
        state = request.app.state
        cfg = getattr(state, "config", None) or SystemConfig.from_env()
        engine: Optional[PiiInferenceEngine] = getattr(state, "engine", None)
        is_ready = bool(getattr(state, "ready", False))
        is_degraded = bool(getattr(state, "degraded", False))
        loaded_models = list(engine.loaded_models) if engine is not None else []
        model_version = _resolve_model_version(cfg, engine)
        reason = None if is_ready else _sanitize_reason(getattr(state, "not_ready_reason", None))

        payload = ReadyResponse(
            status="ready" if is_ready else "not_ready",
            ready=is_ready,
            degraded=is_degraded,
            loaded_models=loaded_models,
            model_version=model_version,
            reason=reason,
        )
        return JSONResponse(
            status_code=status.HTTP_200_OK
            if is_ready
            else status.HTTP_503_SERVICE_UNAVAILABLE,
            content=payload.model_dump(mode="json"),
        )

    @application.post(
        "/v1/detect",
        response_model=DetectResponse,
        dependencies=[Depends(_require_auth_and_ready)],
    )
    async def detect(
        request: Request, payload: DetectRequest
    ) -> Union[DetectResponse, JSONResponse]:
        state = request.app.state
        cfg: SystemConfig = state.config
        engine: Optional[PiiInferenceEngine] = state.engine
        semaphore: Optional[asyncio.Semaphore] = state.semaphore

        if engine is None or semaphore is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="ML service is not initialized.",
            )

        req_id = payload.request_id or str(uuid.uuid4())
        request.state.request_id = req_id
        start_ts = time.perf_counter()

        try:
            async with semaphore:
                results = await asyncio.to_thread(_run_batch_inference, engine, payload)
        except Exception as exc:
            logger = get_logger("app.ml_service.main", scrub_pii=cfg.safe_logging)
            logger.error(
                "detect_failed request_id=%s error_type=%s",
                req_id,
                type(exc).__name__,
            )
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content={
                    "detail": "Internal server error.",
                    "request_id": req_id,
                },
            )

        duration_ms = (time.perf_counter() - start_ts) * 1000.0
        span_count = sum(len(item.spans) for item in results)
        is_degraded = bool(state.degraded)
        model_version = _resolve_model_version(cfg, engine)

        logger = get_logger("app.ml_service.main", scrub_pii=cfg.safe_logging)
        logger.info(
            "detect_completed request_id=%s block_count=%d span_count=%d duration_ms=%.2f degraded=%s model_version=%s",
            req_id,
            len(payload.blocks),
            span_count,
            duration_ms,
            is_degraded,
            model_version,
        )

        return DetectResponse(
            request_id=req_id,
            model_version=model_version,
            degraded=is_degraded,
            results=results,
        )

    return application


app = create_app()
