"""PII Model Serving and Inference package (ML-03)."""

from app.ml_service.inference import DetectedEntitySpan, PiiInferenceEngine

__all__ = ["PiiInferenceEngine", "DetectedEntitySpan"]

try:
    from app.ml_service.client import (
        MlServiceAuthError as MlServiceAuthError,
    )
    from app.ml_service.client import (
        MlServiceClient as MlServiceClient,
    )
    from app.ml_service.client import (
        MlServiceError as MlServiceError,
    )
    from app.ml_service.client import (
        MlServiceUnavailableError as MlServiceUnavailableError,
    )
    from app.ml_service.client import (
        MlServiceValidationError as MlServiceValidationError,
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
