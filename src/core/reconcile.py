"""State normalization and reconciliation between the world model and live API snapshots."""

from __future__ import annotations

from src.api.client import JsonObject, JsonValue
from src.api.models import ApiBooking, ApiEvent, ApiRoom
from src.core.store import ReconcileMismatch, WorldModelStore


def _extract_list(payload: JsonObject, candidate_keys: tuple[str, ...]) -> list[JsonObject]:
    for key in candidate_keys:
        val: JsonValue = payload.get(key)
        if isinstance(val, list):
            return [item for item in val if isinstance(item, dict)]
    return []


def parse_rooms_payload(payload: JsonObject) -> tuple[str, list[ApiRoom]]:
    """Parse `/rooms` response payload into `(hotel_time, list[ApiRoom])`."""
    hotel_time = str(payload.get("hotel_time", ""))
    raw_items = _extract_list(payload, ("rooms", "data", "items"))
    return hotel_time, [ApiRoom.model_validate(item) for item in raw_items]


def parse_bookings_payload(payload: JsonObject) -> tuple[str, list[ApiBooking]]:
    """Parse `/bookings` response payload into `(hotel_time, list[ApiBooking])`."""
    hotel_time = str(payload.get("hotel_time", ""))
    raw_items = _extract_list(payload, ("bookings", "data", "items"))
    return hotel_time, [ApiBooking.model_validate(item) for item in raw_items]


def parse_events_payload(payload: JsonObject) -> tuple[str, list[ApiEvent]]:
    """Parse `/events` response payload into `(hotel_time, list[ApiEvent])`."""
    hotel_time = str(payload.get("hotel_time", ""))
    raw_items = _extract_list(payload, ("events", "data", "items"))
    parsed: list[ApiEvent] = []
    for item in raw_items:
        normalized = dict(item)
        # Live Azzurro API uses integer `seq` for cursor and `occurred_at` for hotel_time
        if "seq" in normalized and isinstance(normalized["seq"], int):
            normalized["id"] = normalized["seq"]
        elif "id" not in normalized and "event_id" in normalized:
            normalized["id"] = normalized["event_id"]
        if "hotel_time" not in normalized and "occurred_at" in normalized:
            normalized["hotel_time"] = normalized["occurred_at"]
        if "data" not in normalized:
            data_fields = {
                k: v
                for k, v in normalized.items()
                if k not in ("id", "seq", "event_id", "type", "hotel_time", "occurred_at")
            }
            normalized["data"] = data_fields
        parsed.append(ApiEvent.model_validate(normalized))
    parsed.sort(key=lambda evt: evt.id)
    return hotel_time, parsed


def reconcile_rooms(store: WorldModelStore, payload: JsonObject) -> list[ReconcileMismatch]:
    """Reconcile world model rooms against a live `/rooms` payload."""
    hotel_time, api_rooms = parse_rooms_payload(payload)
    return store.apply_rooms_snapshot(api_rooms, hotel_time=hotel_time)
