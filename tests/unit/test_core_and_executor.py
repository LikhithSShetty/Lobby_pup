"""Unit tests for TimeCalibrator, WorldModelStore crash resume, and ActionExecutor verification."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from sim.mock_server import MockHotelEngine, create_mock_app
from src.api.client import HotelApiClient
from src.api.models import ApiEvent
from src.core.clock import TimeCalibrator, format_hotel_minutes, parse_hotel_minutes
from src.core.reconcile import reconcile_rooms
from src.core.store import WorldModelStore
from src.exec.executor import ActionExecutor, PlannedAction


def test_clock_calibration_and_deadline_budget() -> None:
    assert parse_hotel_minutes("06:30") == 390
    assert format_hotel_minutes(390) == "06:30"

    clock = TimeCalibrator(initial_speed_ratio=80.0)
    clock.observe("06:00", wall_now=100.0)
    clock.observe("06:40", wall_now=130.0)  # 40 hotel min = 2400 hotel sec / 30 real sec = 80x
    assert pytest.approx(clock.speed_ratio, rel=0.01) == 80.0
    assert pytest.approx(clock.hotel_minutes_to_real_seconds(40.0), rel=0.01) == 30.0


def test_store_persists_cursor_and_idempotency_across_restart(tmp_path: Path) -> None:
    db_path = tmp_path / "hotel.db"
    store1 = WorldModelStore(db_path=db_path)
    store1.apply_event(
        ApiEvent(
            id=1,
            type="booking.created",
            hotel_time="06:10",
            data={"booking_id": "B100", "guest": "Ada", "room_type": "double"},
        )
    )
    store1.record_idempotent_action("assign:B100:203", "CONFIRMED", {"room": "203"})
    store1.save_snapshot()

    store2 = WorldModelStore(db_path=db_path)
    assert store2.events_cursor == 1
    assert "B100" in store2.bookings
    assert store2.has_executed_action("assign:B100:203") is True


@pytest.mark.asyncio
async def test_executor_assigns_and_verifies_against_mock_server(tmp_path: Path) -> None:
    app, sim = create_mock_app(MockHotelEngine(api_key="mock_secret"))
    sim.schedule(365, "booking.created", {"booking_id": "B1", "guest": "Alice", "room_type": "single"})
    sim.schedule(370, "guest.arrived", {"booking_id": "B1"})
    sim.advance_to(370)

    store = WorldModelStore(db_path=tmp_path / "exec.db")
    clock = TimeCalibrator(initial_speed_ratio=80.0)
    transport = httpx.ASGITransport(app=app)

    async with HotelApiClient(
        base_url="http://mock.test",
        api_key="mock_secret",
        max_req_per_sec=100.0,
        transport=transport,
    ) as client:
        rooms_payload = await client.get_rooms()
        reconcile_rooms(store, rooms_payload)
        events_payload = await client.get_events(after=0)
        for raw_evt in events_payload["events"]:  # type: ignore[union-attr]
            store.apply_event(ApiEvent.model_validate(raw_evt))

        executor = ActionExecutor(
            client=client,
            store=store,
            clock=clock,
            verify_poll_delay_sec=0.01,
            verify_attempts=2,
        )
        action = PlannedAction(
            action_type="assign",
            idempotency_key="assign:B1:101",
            target="B1->101",
            reason_code="INITIAL_ASSIGN",
            why="Best single room on floor 1",
            booking_id="B1",
            room="101",
        )
        record = await executor.execute(action)
        assert record.verification == "CONFIRMED"
        assert store.rooms["101"].occupied_by == "B1"

        # Duplicate execution is skipped via idempotency ledger
        dup = await executor.execute(action)
        assert dup.why.startswith("[SKIPPED_DUPLICATE]")
