"""CLI entry point to run Night Manager in live or local mock-hotel mode."""

from __future__ import annotations

import argparse
import asyncio
import contextlib

import httpx
import uvicorn

from sim.mock_server import MockHotelEngine, create_mock_app
from src.api.client import HotelApiClient
from src.config import Settings
from src.core.store import WorldModelStore
from src.engine import NightManagerEngine
from src.nlu.llm import LlmClient
from src.ui.server import create_dashboard_app


def _seed_demo_day(sim: MockHotelEngine) -> None:
    """Populate a realistic compressed day on the mock hotel for local demonstrations."""
    sim.rooms["102"].clean = False
    sim.rooms["201"].clean = False
    sim.schedule(365, "booking.created", {"booking_id": "B101", "guest": "Elena", "room_type": "single", "step_free": True, "arrival_min": 400})
    sim.schedule(370, "booking.created", {"booking_id": "B102", "guest": "Marcus", "room_type": "double", "comment": "Quiet high floor please", "arrival_min": 420})
    sim.schedule(375, "booking.created", {"booking_id": "B103", "guest": "Priya", "room_type": "family", "children": 2, "arrival_min": 450})
    sim.schedule(380, "message.received", {"message_id": "M1", "guest": "Marcus", "text": "The heater in room 303 is leaking and I demand a refund!"})
    sim.schedule(395, "guest.arrived", {"booking_id": "B101"})
    sim.schedule(410, "message.received", {"message_id": "M2", "guest": "Priya", "room": "205", "text": "Help, there is smoke near the outlet in 205!"})
    sim.schedule(425, "notice", {"notice_id": "N1", "text": "Floor 3 closed for inspection by 10:00.", "deadline": "10:00"})


async def _mock_clock_ticker(sim: MockHotelEngine, *, step_hotel_min: int = 3, interval_sec: float = 2.0) -> None:
    """Advance the mock hotel clock smoothly so live arrivals, cleanings, and notices unfold."""
    while sim.hotel_min < 1320:
        await asyncio.sleep(interval_sec)
        sim.advance_to(min(1320, sim.hotel_min + step_hotel_min))


async def run_app(*, mock: bool, port: int, dry_run: bool) -> None:
    """Boot Night Manager engine, API client, and dashboard web server."""
    settings = Settings()
    if dry_run:
        settings.night_manager_dry_run = True

    if mock:
        mock_db = settings.night_manager_log_dir / "mock_night_manager.db"
        if mock_db.exists():
            mock_db.unlink()
        store = WorldModelStore(db_path=mock_db)
    else:
        store = WorldModelStore(db_path=settings.night_manager_db)
    llm = LlmClient(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key.get_secret_value(),
        model=settings.llm_model,
        timeout_seconds=settings.llm_timeout_seconds,
    )

    transport: httpx.AsyncBaseTransport | None = None
    api_base = settings.hotel_api_base
    api_key = settings.hotel_api_key.get_secret_value()
    sim_engine: MockHotelEngine | None = None

    if mock:
        mock_app, sim_engine = create_mock_app(MockHotelEngine(api_key="mock_key"))
        _seed_demo_day(sim_engine)
        sim_engine.advance_to(385)
        transport = httpx.ASGITransport(app=mock_app)
        api_base = "http://mock.local"
        api_key = "mock_key"

    client = HotelApiClient(
        base_url=api_base,
        api_key=api_key,
        log_path=settings.night_manager_log_dir / "hotel_http.jsonl",
        transport=transport,
    )
    engine = NightManagerEngine(settings=settings, client=client, store=store, llm=llm)
    app = create_dashboard_app(engine)

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="info")
    server = uvicorn.Server(config)

    engine_task = asyncio.create_task(engine.run_forever())
    ticker_task = (
        asyncio.create_task(_mock_clock_ticker(sim_engine)) if sim_engine is not None else None
    )
    try:
        await server.serve()
    finally:
        engine.stop()
        engine_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await engine_task
        if ticker_task is not None:
            ticker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await ticker_task
        await client.close()
        await llm.close()


def main() -> None:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description="Run Night Manager copilot + dashboard.")
    parser.add_argument("--mock", action="store_true", help="Run against built-in mock hotel.")
    parser.add_argument("--dry-run", action="store_true", help="Start in DRY_RUN mode.")
    parser.add_argument("--port", type=int, default=8080, help="Local dashboard port.")
    args = parser.parse_args()
    asyncio.run(run_app(mock=args.mock, port=args.port, dry_run=args.dry_run))


if __name__ == "__main__":
    main()
