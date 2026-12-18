"""Fixture capture and fast deterministic replay harness."""

from __future__ import annotations

import json
from pathlib import Path

from src.api.models import ApiEvent, ApiRoom
from src.config import RulesConfig
from src.core.clock import TimeCalibrator
from src.core.store import WorldModelStore


def save_events_fixture(events: list[ApiEvent], path: Path) -> None:
    """Persist recorded events as a JSON fixture for offline replay."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = [evt.model_dump(mode="json") for evt in events]
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def replay_events_fixture(
    events_path: Path,
    rooms: list[ApiRoom] | None = None,
) -> tuple[WorldModelStore, TimeCalibrator, RulesConfig]:
    """Replay a recorded event fixture into a fresh WorldModelStore in milliseconds."""
    store = WorldModelStore()
    clock = TimeCalibrator(initial_speed_ratio=80.0)
    rules = RulesConfig()

    if rooms:
        store.apply_rooms_snapshot(rooms, "06:00")

    raw_items = json.loads(events_path.read_text(encoding="utf-8"))
    for raw in raw_items:
        evt = ApiEvent.model_validate(raw)
        if evt.hotel_time:
            clock.observe(evt.hotel_time)
        store.apply_event(evt)

    return store, clock, rules
