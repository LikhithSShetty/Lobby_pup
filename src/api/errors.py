"""Typed domain exceptions for Night Manager.

Provides explicit error types so callers never rely on silent exception drops
or untyped generic error strings.
"""

from __future__ import annotations


class NightManagerError(Exception):
    """Base domain error for all Night Manager subsystems."""


class HotelApiError(NightManagerError):
    """Raised when the hotel API returns an unexpected HTTP error or invalid payload."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        endpoint: str = "",
        detail: str = "",
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.endpoint = endpoint
        self.detail = detail


class RateLimitError(HotelApiError):
    """Raised when HTTP 429 persists beyond retry allowance."""


class CircuitOpenError(NightManagerError):
    """Raised when the API circuit breaker is open due to consecutive upstream failures."""


class AmbiguousMutationError(HotelApiError):
    """Raised when a non-idempotent POST outcome is uncertain due to timeout or 5xx.

    Callers must inspect `/rooms` and `/events` before retrying to prevent duplicate
    assignments, cleanings, repairs, or replies.
    """


class GuardrailViolationError(NightManagerError):
    """Raised when a proposed action violates a non-negotiable G1-G9 safety rule."""
