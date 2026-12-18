"""Async HTTP client for the Azzurro Hotels API.

Enforces a strict token-bucket rate limit (<=4 req/s), redacts credentials
from all logs, trips a circuit breaker on sustained upstream failures, and
refuses blind retries on non-idempotent POST mutations.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

import httpx

from src.api.errors import (
    AmbiguousMutationError,
    CircuitOpenError,
    HotelApiError,
    RateLimitError,
)

JsonScalar = str | int | float | bool | None
JsonValue = JsonScalar | list["JsonValue"] | dict[str, "JsonValue"]
JsonObject = dict[str, JsonValue]

_SECRET_PATTERN = re.compile(r"(Bearer\s+)[A-Za-z0-9_\-\.]+", re.IGNORECASE)


def redact_secrets(text: str, extra_secrets: tuple[str, ...] = ()) -> str:
    """Scrub Bearer tokens and explicit secret strings before logging or display."""
    cleaned = _SECRET_PATTERN.sub(r"\1[REDACTED]", text)
    for secret in extra_secrets:
        if secret:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned


class TokenBucketLimiter:
    """Async token-bucket rate limiter protecting the 5 req/s API ceiling."""

    def __init__(self, rate_per_sec: float = 4.0, capacity: float = 4.0) -> None:
        if rate_per_sec <= 0:
            raise ValueError("rate_per_sec must be positive")
        self._rate = rate_per_sec
        self._capacity = capacity
        self._tokens = capacity
        self._last_refill = time.monotonic()
        self._lock = asyncio.Lock()

    @property
    def current_rate(self) -> float:
        """Configured sustained requests-per-second ceiling."""
        return self._rate

    async def acquire(self) -> None:
        """Wait until one request token is available."""
        while True:
            async with self._lock:
                now = time.monotonic()
                elapsed = now - self._last_refill
                self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)
                self._last_refill = now
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
                wait_sec = (1.0 - self._tokens) / self._rate
            await asyncio.sleep(wait_sec)


class HotelApiClient:
    """Observable, rate-limited async client for the Azzurro Hotel API."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        max_req_per_sec: float = 4.0,
        timeout_seconds: float = 10.0,
        log_path: Path | None = None,
        circuit_failure_threshold: int = 5,
        circuit_cooldown_seconds: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._limiter = TokenBucketLimiter(rate_per_sec=max_req_per_sec, capacity=max_req_per_sec)
        self._log_path = log_path
        self._circuit_threshold = circuit_failure_threshold
        self._circuit_cooldown = circuit_cooldown_seconds
        self._consecutive_failures = 0
        self._circuit_open_until = 0.0
        self._request_timestamps: list[float] = []
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=httpx.Timeout(timeout_seconds),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Accept": "application/json",
            },
            transport=transport,
        )

    async def __aenter__(self) -> HotelApiClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def close(self) -> None:
        """Close the underlying HTTP connection pool."""
        await self._client.aclose()

    @property
    def is_circuit_open(self) -> bool:
        """Return True while the upstream circuit breaker is actively blocking calls."""
        return time.monotonic() < self._circuit_open_until

    def recent_req_per_sec(self, window_seconds: float = 5.0) -> float:
        """Measure actual request rate over the recent sliding window."""
        now = time.monotonic()
        cutoff = now - window_seconds
        self._request_timestamps = [ts for ts in self._request_timestamps if ts >= cutoff]
        return len(self._request_timestamps) / window_seconds

    def _record_success(self) -> None:
        self._consecutive_failures = 0
        self._circuit_open_until = 0.0

    def _record_failure(self) -> None:
        self._consecutive_failures += 1
        if self._consecutive_failures >= self._circuit_threshold:
            self._circuit_open_until = time.monotonic() + self._circuit_cooldown

    def _write_audit_log(
        self,
        *,
        method: str,
        path: str,
        params: Mapping[str, str | int] | None,
        payload: JsonObject | None,
        status_code: int | None,
        duration_ms: float,
        response_body: str,
        error: str | None = None,
    ) -> None:
        if self._log_path is None:
            return
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        entry: dict[str, object] = {
            "ts": datetime.now(UTC).isoformat(),
            "method": method,
            "path": path,
            "params": dict(params) if params else None,
            "payload": payload,
            "status_code": status_code,
            "duration_ms": round(duration_ms, 2),
            "response_preview": redact_secrets(response_body[:2000], (self._api_key,)),
            "error": redact_secrets(error, (self._api_key,)) if error else None,
        }
        with self._log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")

    async def _raw_request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str | int] | None = None,
        json_body: JsonObject | None = None,
    ) -> tuple[int, JsonValue, Mapping[str, str]]:
        if self.is_circuit_open:
            raise CircuitOpenError(f"Circuit breaker open for {method} {path}")

        await self._limiter.acquire()
        self._request_timestamps.append(time.monotonic())
        start = time.monotonic()

        try:
            response = await self._client.request(
                method,
                path,
                params=params,
                json=json_body,
            )
        except httpx.HTTPError as exc:
            duration_ms = (time.monotonic() - start) * 1000.0
            self._record_failure()
            safe_err = redact_secrets(str(exc), (self._api_key,))
            self._write_audit_log(
                method=method,
                path=path,
                params=params,
                payload=json_body,
                status_code=None,
                duration_ms=duration_ms,
                response_body="",
                error=safe_err,
            )
            if method == "POST":
                raise AmbiguousMutationError(
                    f"Transport error during POST {path}: {safe_err}",
                    endpoint=path,
                    detail=safe_err,
                ) from exc
            raise HotelApiError(
                f"Transport error during {method} {path}: {safe_err}",
                endpoint=path,
                detail=safe_err,
            ) from exc

        duration_ms = (time.monotonic() - start) * 1000.0
        raw_text = response.text
        self._write_audit_log(
            method=method,
            path=path,
            params=params,
            payload=json_body,
            status_code=response.status_code,
            duration_ms=duration_ms,
            response_body=raw_text,
        )

        if response.status_code == 429:
            retry_after_raw = response.headers.get("Retry-After", "1.0")
            try:
                retry_after = float(retry_after_raw)
            except ValueError:
                retry_after = 1.0
            raise RateLimitError(
                f"Rate limited on {method} {path}",
                status_code=429,
                endpoint=path,
                detail=f"retry_after={retry_after}",
            )

        if response.status_code >= 500:
            self._record_failure()
            safe_detail = redact_secrets(raw_text[:500], (self._api_key,))
            if method == "POST":
                raise AmbiguousMutationError(
                    f"Upstream {response.status_code} during POST {path}",
                    status_code=response.status_code,
                    endpoint=path,
                    detail=safe_detail,
                )
            raise HotelApiError(
                f"Upstream {response.status_code} on {method} {path}",
                status_code=response.status_code,
                endpoint=path,
                detail=safe_detail,
            )

        if response.status_code >= 400:
            safe_detail = redact_secrets(raw_text[:500], (self._api_key,))
            raise HotelApiError(
                f"Client error {response.status_code} on {method} {path}: {safe_detail}",
                status_code=response.status_code,
                endpoint=path,
                detail=safe_detail,
            )

        self._record_success()
        try:
            parsed: JsonValue = response.json()
        except ValueError as exc:
            raise HotelApiError(
                f"Non-JSON response from {method} {path}",
                status_code=response.status_code,
                endpoint=path,
                detail=raw_text[:300],
            ) from exc

        return response.status_code, parsed, response.headers

    async def get_json(
        self,
        path: str,
        *,
        params: Mapping[str, str | int] | None = None,
        max_attempts: int = 3,
    ) -> JsonObject:
        """Execute an idempotent GET with exponential backoff + jitter on 429/5xx/timeouts."""
        last_exc: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                _, parsed, _ = await self._raw_request("GET", path, params=params)
                if not isinstance(parsed, dict):
                    raise HotelApiError(
                        f"Expected JSON object from GET {path}, got {type(parsed).__name__}",
                        endpoint=path,
                    )
                return parsed
            except RateLimitError as exc:
                last_exc = exc
                wait = min(4.0, (0.6 * (2 ** (attempt - 1))) + random.uniform(0.05, 0.25))
            except HotelApiError as exc:
                if exc.status_code is not None and 400 <= exc.status_code < 500:
                    raise
                last_exc = exc
                wait = min(3.0, (0.3 * (2 ** (attempt - 1))) + random.uniform(0.05, 0.2))

            if attempt < max_attempts:
                await asyncio.sleep(wait)

        assert last_exc is not None
        raise last_exc

    async def post_json(self, path: str, payload: JsonObject) -> JsonObject:
        """Execute a non-idempotent POST mutation once (handles only 429 retry cleanly)."""
        for attempt in range(1, 3):
            try:
                _, parsed, _ = await self._raw_request("POST", path, json_body=payload)
                if not isinstance(parsed, dict):
                    raise HotelApiError(
                        f"Expected JSON object from POST {path}, got {type(parsed).__name__}",
                        endpoint=path,
                    )
                return parsed
            except RateLimitError:
                if attempt == 2:
                    raise
                await asyncio.sleep(1.1 + random.uniform(0.05, 0.25))
        raise AssertionError("Unreachable post_json loop exit")

    # ---- High-level typed endpoint wrappers ----

    async def get_status(self) -> JsonObject:
        """Fetch `/status`."""
        return await self.get_json("/status")

    async def get_rooms(self) -> JsonObject:
        """Fetch `/rooms`."""
        return await self.get_json("/rooms")

    async def get_bookings(self, *, page: int | None = None) -> JsonObject:
        """Fetch `/bookings` (hourly-stale snapshot, optionally paginated)."""
        params = {"page": page} if page is not None else None
        return await self.get_json("/bookings", params=params)

    async def get_all_bookings_pages(self) -> list[JsonObject]:
        """Fetch all pages of `/bookings`."""
        first = await self.get_bookings()
        pages_raw = first.get("pages", 1)
        total_pages = pages_raw if isinstance(pages_raw, int) and pages_raw > 1 else 1
        results: list[JsonObject] = [first]
        for page_num in range(2, total_pages + 1):
            results.append(await self.get_bookings(page=page_num))
        return results

    async def get_events(self, after: int = 0) -> JsonObject:
        """Fetch `/events?after=N`."""
        return await self.get_json("/events", params={"after": after})

    async def assign_room(self, booking_id: str, room: str) -> JsonObject:
        """Assign or move a booking to `room` via `POST /assign`."""
        room_val: int | str = int(room) if room.isdigit() else room
        return await self.post_json("/assign", {"booking_id": booking_id, "room": room_val})

    async def start_clean(self, room: str) -> JsonObject:
        """Dispatch a cleaner to `room` via `POST /clean`."""
        room_val: int | str = int(room) if room.isdigit() else room
        return await self.post_json("/clean", {"room": room_val})

    async def start_repair(self, room: str) -> JsonObject:
        """Dispatch the repairer to `room` via `POST /repair`."""
        room_val: int | str = int(room) if room.isdigit() else room
        return await self.post_json("/repair", {"room": room_val})

    async def send_reply(
        self,
        *,
        message_id: str,
        text: str,
        topics: list[str],
        escalate: bool,
    ) -> JsonObject:
        """Send a single-shot reply to a guest message via `POST /reply`."""
        return await self.post_json(
            "/reply",
            {
                "message_id": message_id,
                "text": text,
                "topics": list[JsonValue](topics),
                "escalate": escalate,
            },
        )
