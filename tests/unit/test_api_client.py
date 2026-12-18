"""Unit tests for the HotelApiClient rate limiter, redaction, and retry policy."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from src.api.client import HotelApiClient, redact_secrets
from src.api.errors import AmbiguousMutationError, CircuitOpenError, HotelApiError


def test_redact_secrets_strips_bearer_and_literal_keys() -> None:
    secret = "hotel_super_secret_123"
    raw = f"Authorization: Bearer {secret} failed with key={secret}"
    cleaned = redact_secrets(raw, (secret,))
    assert secret not in cleaned
    assert "[REDACTED]" in cleaned


@pytest.mark.asyncio
async def test_client_retries_get_on_500_and_redacts_logs(tmp_path: Path) -> None:
    attempts = 0
    secret = "hotel_test_secret_abc"

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        assert request.headers["Authorization"] == f"Bearer {secret}"
        if attempts == 1:
            return httpx.Response(500, json={"error": f"oops Bearer {secret}"})
        return httpx.Response(200, json={"hotel_time": "08:00", "ok": True})

    log_path = tmp_path / "http.jsonl"
    async with HotelApiClient(
        base_url="https://example.test/api/hotel/v1",
        api_key=secret,
        max_req_per_sec=100.0,
        log_path=log_path,
        transport=httpx.MockTransport(handler),
    ) as client:
        data = await client.get_status()

    assert data["ok"] is True
    assert attempts == 2
    logged = log_path.read_text(encoding="utf-8")
    assert secret not in logged
    lines = [json.loads(line) for line in logged.strip().splitlines()]
    assert len(lines) == 2


@pytest.mark.asyncio
async def test_post_does_not_blind_retry_on_500() -> None:
    attempts = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(502, json={"error": "bad gateway"})

    async with HotelApiClient(
        base_url="https://example.test/api/hotel/v1",
        api_key="hotel_k",
        max_req_per_sec=100.0,
        transport=httpx.MockTransport(handler),
    ) as client:
        with pytest.raises(AmbiguousMutationError):
            await client.assign_room("B1", "101")

    assert attempts == 1


@pytest.mark.asyncio
async def test_circuit_breaker_opens_after_threshold() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "down"})

    async with HotelApiClient(
        base_url="https://example.test/api/hotel/v1",
        api_key="hotel_k",
        max_req_per_sec=100.0,
        circuit_failure_threshold=2,
        circuit_cooldown_seconds=30.0,
        transport=httpx.MockTransport(handler),
    ) as client:
        with pytest.raises(HotelApiError):
            await client.get_json("/status", max_attempts=1)
        with pytest.raises(HotelApiError):
            await client.get_json("/status", max_attempts=1)
        assert client.is_circuit_open is True
        with pytest.raises(CircuitOpenError):
            await client.get_status()
