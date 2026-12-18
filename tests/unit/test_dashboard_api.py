"""Integration tests for FastAPI dashboard routes, mode switches, and manual overrides."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from sim.mock_server import MockHotelEngine, create_mock_app
from src.api.client import HotelApiClient
from src.config import Settings
from src.core.store import WorldModelStore
from src.engine import NightManagerEngine
from src.ui.server import create_dashboard_app


@pytest.mark.asyncio
async def test_dashboard_routes_and_manual_controls(tmp_path: Path) -> None:
    mock_app, sim = create_mock_app(MockHotelEngine(api_key="ui_key"))
    sim.schedule(365, "booking.created", {"booking_id": "B1", "guest": "Test", "room_type": "single", "arrival_min": 400})
    sim.advance_to(370)

    settings = Settings(
        hotel_api_base="http://mock.ui",
        hotel_api_key="ui_key",  # type: ignore[arg-type]
        llm_api_key="",  # type: ignore[arg-type]
        night_manager_db=tmp_path / "ui.db",
        night_manager_log_dir=tmp_path,
    )
    store = WorldModelStore(db_path=settings.night_manager_db)
    client = HotelApiClient(
        base_url="http://mock.ui",
        api_key="ui_key",
        max_req_per_sec=100.0,
        transport=httpx.ASGITransport(app=mock_app),
    )
    engine = NightManagerEngine(settings=settings, client=client, store=store, llm=None)
    await engine.step_once()

    dashboard_app = create_dashboard_app(engine)
    with TestClient(dashboard_app) as tc:
        home = tc.get("/")
        assert home.status_code == 200
        assert "LobbyPup" in home.text

        state = tc.get("/api/state")
        assert state.status_code == 200
        data = state.json()
        assert len(data["rooms"]) == 20

        mode_res = tc.post("/api/mode", json={"mode": "DRY_RUN"})
        assert mode_res.status_code == 200
        assert mode_res.json()["mode"] == "DRY_RUN"

        review_res = tc.get("/api/review")
        assert review_res.status_code == 200
        assert "Night Manager Shift Handover" in review_res.text

    await client.close()
