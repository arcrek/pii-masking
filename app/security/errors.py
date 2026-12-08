"""Structured API error exception for consistent ApiErrorResponse serialization."""

from __future__ import annotations

from typing import Any, Dict, Optional


class ApiException(Exception):
    """Application-level HTTP error carrying an ApiErrorResponse contract payload."""

    def __init__(
        self,
        *,
        status_code: int,
        error_code: str,
        message: str,
        details: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.message = message
        self.details = details
        self.headers = headers or {}
