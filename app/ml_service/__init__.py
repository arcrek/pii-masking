"""PII Model Serving and Inference package (ML-03)."""

from app.ml_service.inference import DetectedEntitySpan, PiiInferenceEngine

__all__ = ["PiiInferenceEngine", "DetectedEntitySpan"]

try:
    from app.ml_service.client import (
        MlServiceAuthError,
        MlServiceClient,
        MlServiceError,
        MlServiceUnavailableError,
        MlServiceValidationError,
    )

    __all__.extend(
        [
            "MlServiceClient",
            "MlServiceError",
            "MlServiceAuthError",
            "MlServiceValidationError",
            "MlServiceUnavailableError",
        ]
    )
except ImportError:
    pass
