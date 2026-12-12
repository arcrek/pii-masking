"""Thread-safe third-party PDF parser log suppression for zero-PII verification."""

from __future__ import annotations

import logging
import threading
from contextlib import contextmanager
from typing import Dict, Iterator, Tuple

_PARSER_LOGGER_PREFIXES: Tuple[str, ...] = (
    "pdfminer",
    "pdfplumber",
    "pikepdf",
)

_SUPPRESSED_LEVEL = logging.CRITICAL + 10


class _DenyAllLogFilter(logging.Filter):
    """Filter that drops all log records from suppressed third-party PDF parsers."""

    def filter(self, record: logging.LogRecord) -> bool:
        return False


_DENY_FILTER = _DenyAllLogFilter()
_LOCK = threading.RLock()
_ACTIVE_DEPTH = 0
_SAVED_STATES: Dict[str, Tuple[int, bool, bool]] = {}


def _iter_parser_loggers() -> Dict[str, logging.Logger]:
    """Return root and already-instantiated child loggers for third-party PDF parsers."""
    targets: Dict[str, logging.Logger] = {}
    for prefix in _PARSER_LOGGER_PREFIXES:
        targets[prefix] = logging.getLogger(prefix)
    for name, candidate in list(logging.root.manager.loggerDict.items()):
        if not isinstance(candidate, logging.Logger):
            continue
        if any(
            name == prefix or name.startswith(f"{prefix}.")
            for prefix in _PARSER_LOGGER_PREFIXES
        ):
            targets[name] = candidate
    return targets


def _apply_suppression() -> None:
    for name, logger in _iter_parser_loggers().items():
        if name not in _SAVED_STATES:
            _SAVED_STATES[name] = (logger.level, logger.propagate, logger.disabled)
        logger.setLevel(_SUPPRESSED_LEVEL)
        logger.propagate = False
        logger.disabled = True
        if _DENY_FILTER not in logger.filters:
            logger.addFilter(_DENY_FILTER)


def _restore_suppression() -> None:
    for name, (level, propagate, disabled) in list(_SAVED_STATES.items()):
        logger = logging.getLogger(name)
        logger.setLevel(level)
        logger.propagate = propagate
        logger.disabled = disabled
        if _DENY_FILTER in logger.filters:
            logger.removeFilter(_DENY_FILTER)
    _SAVED_STATES.clear()


@contextmanager
def suppress_parser_logs() -> Iterator[None]:
    """Suppress third-party pdfminer/pdfplumber/pikepdf logs across DEBUG..CRITICAL."""
    global _ACTIVE_DEPTH
    with _LOCK:
        _apply_suppression()
        _ACTIVE_DEPTH += 1
    try:
        yield
    finally:
        with _LOCK:
            # Also clean up any child loggers newly instantiated during parsing.
            for name, logger in _iter_parser_loggers().items():
                if _DENY_FILTER in logger.filters and name not in _SAVED_STATES:
                    logger.removeFilter(_DENY_FILTER)
            _ACTIVE_DEPTH = max(0, _ACTIVE_DEPTH - 1)
            if _ACTIVE_DEPTH == 0:
                _restore_suppression()


__all__ = ["suppress_parser_logs"]
