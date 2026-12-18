"""Read-only reconnaissance script for Milestone 0.

Fetches `/status`, `/rooms`, `/bookings`, and `/events?after=0` using GET only,
writes sanitized JSON fixtures into `sim/fixtures/`, and prints a concise schema
summary without leaking API credentials.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from src.api.client import HotelApiClient, JsonObject
from src.config import Settings


def _summarize_payload(name: str, payload: JsonObject) -> str:
    keys = list(payload.keys())
    lines = [f"[{name}] top-level keys={keys}"]
    for key, value in payload.items():
        if isinstance(value, list):
            sample_keys: list[str] = []
            if value and isinstance(value[0], dict):
                sample_keys = list(value[0].keys())
            lines.append(f"  - {key}: list(len={len(value)}), item_keys={sample_keys}")
        elif isinstance(value, dict):
            lines.append(f"  - {key}: dict(keys={list(value.keys())})")
        else:
            lines.append(f"  - {key}: {type(value).__name__} = {value!r}")
    return "\n".join(lines)


async def run_recon() -> None:
    """Execute read-only GET recon against the configured hotel API."""
    settings = Settings()
    api_key = settings.hotel_api_key.get_secret_value()
    if not api_key:
        raise RuntimeError("HOTEL_API_KEY is empty in .env")

    fixtures_dir = Path("sim/fixtures")
    fixtures_dir.mkdir(parents=True, exist_ok=True)
    log_path = settings.night_manager_log_dir / "recon_http.jsonl"

    async with HotelApiClient(
        base_url=settings.hotel_api_base,
        api_key=api_key,
        max_req_per_sec=3.0,
        log_path=log_path,
    ) as client:
        endpoints: list[tuple[str, JsonObject]] = [
            ("status", await client.get_status()),
            ("rooms", await client.get_rooms()),
            ("bookings", await client.get_bookings()),
            ("events", await client.get_events(after=0)),
        ]

    for name, payload in endpoints:
        out_path = fixtures_dir / f"recon_{name}.json"
        out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        print(_summarize_payload(name, payload))


if __name__ == "__main__":
    asyncio.run(run_recon())
