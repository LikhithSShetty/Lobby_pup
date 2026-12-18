"""Event-sourced world model with SQLite persistence and crash-safe resume.

Maintains authoritative hotel state from `GET /events` + `GET /rooms` rather than
relying on hourly-stale `GET /bookings`. Persists the event cursor and action
idempotency ledger so restarts never replay completed side effects.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from src.api.models import (
    ApiBooking,
    ApiEvent,
    ApiRoom,
    CommentConstraints,
    MessageAnalysis,
    MoveReasonCode,
    RoomType,
    TopicType,
)
from src.core.clock import parse_hotel_minutes
from src.core.constraints import ConstraintsState


class RoomState(BaseModel):
    """Live state of a single physical room derived from `/rooms` and events."""

    room: str
    floor: int
    type: RoomType
    occupied_by: str | None = None
    clean: bool = True
    cleaner_inside: bool = False
    repair_inside: bool = False
    blocked: bool = False
    reserved_for: str | None = None
    last_checkout_min: int | None = None
    dirty_since_min: int | None = None
    clean_started_min: int | None = None
    repair_started_min: int | None = None
    needs_repair: bool = False


class BookingState(BaseModel):
    """Authoritative booking state merged from events and `/bookings` fallback."""

    booking_id: str
    guest: str = ""
    room_type: RoomType = "single"
    children: int = 0
    step_free: bool = False
    nights: int = 1
    status: Literal["confirmed", "arrived", "checked_in", "checked_out", "cancelled"] = "confirmed"
    room: str | None = None
    comment: str = ""
    arrival_min: int | None = None
    checkout_due_min: int | None = None
    arrived_min: int | None = None
    checked_out_min: int | None = None
    comment_constraints: CommentConstraints | None = None


class GuestMessageState(BaseModel):
    """Lifecycle state of an incoming guest message from receipt to verified reply."""

    message_id: str
    booking_id: str | None = None
    room: str | None = None
    guest: str = ""
    text: str
    received_min: int
    deadline_min: int
    analysis: MessageAnalysis | None = None
    fast_path_safety: bool = False
    draft_reply: str | None = None
    reply_sent: bool = False
    reply_verified: bool = False
    reply_topics: list[TopicType] = Field(default_factory=list)
    reply_escalate: bool = False
    validator_passed: bool | None = None
    validator_reasons: list[str] = Field(default_factory=list)


class JobState(BaseModel):
    """Cleaning or repair job tracked in the world model."""

    job_id: str
    kind: Literal["clean", "repair"]
    room: str
    created_min: int
    deadline_min: int
    started_min: int | None = None
    finished_min: int | None = None
    safety_priority: bool = False
    status: Literal["queued", "in_progress", "completed", "cancelled"] = "queued"


class NoticeRecord(BaseModel):
    """Operational mid-day notice tracked for operator approval and deadline countdown."""

    notice_id: str
    text: str
    received_min: int
    deadline_min: int
    status: Literal["pending", "approved", "rejected", "auto_executed"] = "pending"
    summary: str = ""
    unsure_about: list[str] = Field(default_factory=list)
    diff_lines: list[str] = Field(default_factory=list)


class DecisionRecord(BaseModel):
    """Explainable decision and verification audit entry for the Why Feed."""

    decision_id: str
    hotel_time: str
    real_time: str
    action_type: str
    target: str
    reason_code: MoveReasonCode | str
    why: str
    inputs: dict[str, object] = Field(default_factory=dict)
    rejected: list[str] = Field(default_factory=list)
    verification: Literal["PENDING", "CONFIRMED", "UNCONFIRMED", "MISMATCH", "DRY_RUN", "BLOCKED"] = (
        "PENDING"
    )
    verification_detail: str = ""


class ReconcileMismatch(BaseModel):
    """Detected difference between event-projected state and `/rooms` truth."""

    room: str
    field: str
    expected: str
    actual: str
    hotel_time: str


def _safe_parse_min(raw: object) -> int | None:
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            return parse_hotel_minutes(raw)
        except ValueError:
            return None
    return None


def _normalize_booking_status(
    raw: object,
) -> Literal["confirmed", "arrived", "checked_in", "checked_out", "cancelled"]:
    if raw in ("expected", "confirmed"):
        return "confirmed"
    if raw in ("in_house", "checked_in"):
        return "checked_in"
    if raw == "arrived":
        return "arrived"
    if raw == "checked_out":
        return "checked_out"
    if raw == "cancelled":
        return "cancelled"
    return "confirmed"


def _normalize_room_type(raw: object) -> RoomType:
    if raw == "single":
        return "single"
    if raw == "double":
        return "double"
    if raw == "family":
        return "family"
    return "single"


class WorldModelStore:
    """In-memory hotel state backed by SQLite snapshots and an idempotency ledger."""

    def __init__(self, db_path: Path | None = None) -> None:
        self._db_path = db_path
        self.events_cursor: int = 0
        self.rooms: dict[str, RoomState] = {}
        self.bookings: dict[str, BookingState] = {}
        self.messages: dict[str, GuestMessageState] = {}
        self.jobs: dict[str, JobState] = {}
        self.notices: dict[str, NoticeRecord] = {}
        self.decisions: list[DecisionRecord] = []
        self.mismatches: list[ReconcileMismatch] = []
        self.constraints = ConstraintsState()
        self.idempotency_ledger: dict[str, dict[str, object]] = {}
        self.seen_event_ids: set[int] = set()
        self.seen_event_fingerprints: set[str] = set()
        self.rejected_assign_rooms: dict[str, set[str]] = {}

        if self._db_path is not None:
            self._init_db()
            self._load_from_db()

    def _connect(self) -> sqlite3.Connection:
        assert self._db_path is not None
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS snapshot (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    payload TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS idempotency (
                    action_key TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events_log (
                    event_id INTEGER PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    hotel_time TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                """
            )

    def _load_from_db(self) -> None:
        with self._connect() as conn:
            row = conn.execute("SELECT payload FROM snapshot WHERE id = 1").fetchone()
            if row is not None:
                data = json.loads(str(row["payload"]))
                self.events_cursor = int(data.get("events_cursor", 0))
                self.rooms = {
                    k: RoomState.model_validate(v) for k, v in data.get("rooms", {}).items()
                }
                self.bookings = {
                    k: BookingState.model_validate(v) for k, v in data.get("bookings", {}).items()
                }
                self.messages = {
                    k: GuestMessageState.model_validate(v)
                    for k, v in data.get("messages", {}).items()
                }
                self.jobs = {
                    k: JobState.model_validate(v) for k, v in data.get("jobs", {}).items()
                }
                self.notices = {
                    k: NoticeRecord.model_validate(v) for k, v in data.get("notices", {}).items()
                }
                self.decisions = [
                    DecisionRecord.model_validate(item) for item in data.get("decisions", [])
                ]
                self.constraints = ConstraintsState.model_validate(
                    data.get("constraints", {})
                )
                self.seen_event_ids = set(int(eid) for eid in data.get("seen_event_ids", []))
                self.seen_event_fingerprints = set(
                    str(fp) for fp in data.get("seen_event_fingerprints", [])
                )

            ledger_rows = conn.execute("SELECT action_key, status, payload FROM idempotency").fetchall()
            for ledger_row in ledger_rows:
                self.idempotency_ledger[str(ledger_row["action_key"])] = {
                    "status": str(ledger_row["status"]),
                    "payload": json.loads(str(ledger_row["payload"])),
                }

    def save_snapshot(self) -> None:
        """Persist current world state and cursor atomically to SQLite."""
        if self._db_path is None:
            return
        payload = {
            "events_cursor": self.events_cursor,
            "rooms": {k: v.model_dump(mode="json") for k, v in self.rooms.items()},
            "bookings": {k: v.model_dump(mode="json") for k, v in self.bookings.items()},
            "messages": {k: v.model_dump(mode="json") for k, v in self.messages.items()},
            "jobs": {k: v.model_dump(mode="json") for k, v in self.jobs.items()},
            "notices": {k: v.model_dump(mode="json") for k, v in self.notices.items()},
            "decisions": [d.model_dump(mode="json") for d in self.decisions[-500:]],
            "constraints": self.constraints.model_dump(mode="json"),
            "seen_event_ids": sorted(self.seen_event_ids),
            "seen_event_fingerprints": sorted(self.seen_event_fingerprints),
        }
        now_iso = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO snapshot (id, payload, updated_at)
                VALUES (1, ?, ?)
                ON CONFLICT(id) DO UPDATE SET payload = excluded.payload, updated_at = excluded.updated_at
                """,
                (json.dumps(payload, ensure_ascii=False), now_iso),
            )

    def record_idempotent_action(
        self,
        action_key: str,
        status: str,
        payload: dict[str, object],
    ) -> None:
        """Persist an executed or in-flight action key so restarts do not duplicate it."""
        self.idempotency_ledger[action_key] = {"status": status, "payload": payload}
        if self._db_path is None:
            return
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO idempotency (action_key, status, payload, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(action_key) DO UPDATE SET status = excluded.status, payload = excluded.payload
                """,
                (
                    action_key,
                    status,
                    json.dumps(payload, ensure_ascii=False),
                    datetime.now(UTC).isoformat(),
                ),
            )

    def has_executed_action(self, action_key: str) -> bool:
        """Return True if `action_key` has already been dispatched or completed."""
        return action_key in self.idempotency_ledger

    def clear_idempotent_action(self, action_key: str) -> None:
        """Remove a retryable failed action from the idempotency ledger."""
        self.idempotency_ledger.pop(action_key, None)
        if self._db_path is None:
            return
        with self._connect() as conn:
            conn.execute("DELETE FROM idempotency WHERE action_key = ?", (action_key,))

    def record_rejected_assign(self, booking_id: str, room_id: str) -> None:
        """Remember a `(booking_id, room_id)` rejected by `/assign` so the solver picks another room."""
        self.rejected_assign_rooms.setdefault(booking_id, set()).add(room_id)

    def add_decision(self, record: DecisionRecord) -> None:
        """Append an explainability record to the Why Feed."""
        self.decisions.append(record)
        if len(self.decisions) > 1000:
            self.decisions = self.decisions[-1000:]

    def apply_rooms_snapshot(self, api_rooms: list[ApiRoom], hotel_time: str) -> list[ReconcileMismatch]:
        """Update room inventory and physical flags from `/rooms`, reporting drift."""
        found_mismatches: list[ReconcileMismatch] = []
        now_min = _safe_parse_min(hotel_time) or 360

        for api_room in api_rooms:
            existing = self.rooms.get(api_room.room)
            if existing is None:
                self.rooms[api_room.room] = RoomState(
                    room=api_room.room,
                    floor=api_room.floor,
                    type=api_room.type,
                    occupied_by=api_room.occupied_by,
                    clean=api_room.clean,
                    cleaner_inside=api_room.cleaner_inside,
                    repair_inside=api_room.repair_inside,
                    blocked=api_room.blocked,
                    dirty_since_min=None if api_room.clean else now_min,
                )
                if not api_room.clean:
                    self._ensure_clean_job(
                        api_room.room, created_min=now_min, deadline_min=now_min + 240
                    )
                if api_room.occupied_by and api_room.occupied_by in self.bookings:
                    b = self.bookings[api_room.occupied_by]
                    b.status = "checked_in"
                    b.room = api_room.room
                continue

            if existing.occupied_by != api_room.occupied_by:
                found_mismatches.append(
                    ReconcileMismatch(
                        room=api_room.room,
                        field="occupied_by",
                        expected=str(existing.occupied_by),
                        actual=str(api_room.occupied_by),
                        hotel_time=hotel_time,
                    )
                )
            if existing.clean != api_room.clean:
                found_mismatches.append(
                    ReconcileMismatch(
                        room=api_room.room,
                        field="clean",
                        expected=str(existing.clean),
                        actual=str(api_room.clean),
                        hotel_time=hotel_time,
                    )
                )

            existing.floor = api_room.floor
            existing.type = api_room.type
            existing.occupied_by = api_room.occupied_by
            existing.clean = api_room.clean
            existing.cleaner_inside = api_room.cleaner_inside
            existing.repair_inside = api_room.repair_inside or existing.repair_inside
            existing.blocked = api_room.blocked or self.constraints.is_room_blocked(
                api_room.room, api_room.floor
            )
            if not api_room.clean and existing.dirty_since_min is None:
                existing.dirty_since_min = now_min
            if not api_room.clean:
                self._ensure_clean_job(
                    api_room.room,
                    created_min=existing.dirty_since_min or now_min,
                    deadline_min=(existing.dirty_since_min or now_min) + 240,
                )
            if api_room.clean:
                existing.dirty_since_min = None
                existing.clean_started_min = None

            # Sync reservation & checked-in booking state if occupied_by matches a booking
            if api_room.occupied_by:
                existing.reserved_for = None
                if api_room.occupied_by in self.bookings:
                    occ_booking = self.bookings[api_room.occupied_by]
                    occ_booking.status = "checked_in"
                    occ_booking.room = api_room.room

        self.mismatches.extend(found_mismatches)
        if len(self.mismatches) > 200:
            self.mismatches = self.mismatches[-200:]
        return found_mismatches

    def apply_bookings_snapshot(self, api_bookings: list[ApiBooking]) -> None:
        """Merge hourly-stale `/bookings` records without overwriting fresher event truth."""
        for item in api_bookings:
            existing = self.bookings.get(item.booking_id)
            arrival_min = _safe_parse_min(item.arrival_time)
            checkout_min = _safe_parse_min(item.checkout_due)
            if existing is None:
                status_val = _normalize_booking_status(item.status)
                self.bookings[item.booking_id] = BookingState(
                    booking_id=item.booking_id,
                    guest=item.guest,
                    room_type=item.room_type,
                    children=item.children,
                    step_free=item.step_free,
                    nights=item.nights,
                    status=status_val,
                    room=item.room,
                    comment=item.comment,
                    arrival_min=arrival_min,
                    checkout_due_min=checkout_min,
                )
            else:
                # Only backfill missing metadata; event log remains authoritative for status/room
                if not existing.guest and item.guest:
                    existing.guest = item.guest
                if not existing.comment and item.comment:
                    existing.comment = item.comment
                if existing.arrival_min is None and arrival_min is not None:
                    existing.arrival_min = arrival_min
                if existing.checkout_due_min is None and checkout_min is not None:
                    existing.checkout_due_min = checkout_min
                if existing.room is None and item.room is not None and existing.status != "cancelled":
                    existing.room = item.room

    def apply_event(self, event: ApiEvent) -> None:
        """Reduce a single event idempotently into the world model."""
        if event.id in self.seen_event_ids:
            return
        self.seen_event_ids.add(event.id)
        self.events_cursor = max(self.events_cursor, event.id)

        fingerprint = (
            f"eid:{event.event_id}"
            if event.event_id
            else f"{event.type}|{event.hotel_time}|{json.dumps(event.data, sort_keys=True)}"
        )
        content_fp = f"{event.type}|{event.hotel_time}|{json.dumps(event.data, sort_keys=True)}"
        if fingerprint in self.seen_event_fingerprints or content_fp in self.seen_event_fingerprints:
            return
        self.seen_event_fingerprints.add(fingerprint)
        self.seen_event_fingerprints.add(content_fp)

        if self._db_path is not None:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO events_log (event_id, event_type, hotel_time, payload)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        event.id,
                        event.type,
                        event.hotel_time,
                        json.dumps(event.data, ensure_ascii=False),
                    ),
                )

        now_min = _safe_parse_min(event.hotel_time) or 360
        data = event.data

        if event.type in ("booking.created", "booking.changed"):
            self._handle_booking_upsert(data)
        elif event.type == "booking.cancelled":
            booking_id = str(data.get("booking_id", ""))
            if booking_id in self.bookings:
                booking = self.bookings[booking_id]
                booking.status = "cancelled"
                if booking.room and booking.room in self.rooms:
                    room = self.rooms[booking.room]
                    if room.reserved_for == booking_id:
                        room.reserved_for = None
                booking.room = None
        elif event.type == "guest.arrived":
            booking_id = str(data.get("booking_id", ""))
            existing_booking = self.bookings.get(booking_id)
            if existing_booking is None:
                raw_children = data.get("children")
                children_val = raw_children if isinstance(raw_children, int) else 0
                self.bookings[booking_id] = BookingState(
                    booking_id=booking_id,
                    guest=str(data.get("guest", "")),
                    room_type=_normalize_room_type(data.get("room_type")),
                    children=children_val,
                    step_free=bool(data.get("step_free", False)),
                    comment=str(data.get("comment", "")),
                    arrival_min=now_min,
                    status="arrived",
                    arrived_min=now_min,
                )
            else:
                if existing_booking.status != "checked_in":
                    existing_booking.status = "arrived"
                existing_booking.arrived_min = existing_booking.arrived_min or now_min
                if data.get("room"):
                    assigned_room = str(data["room"])
                    existing_booking.room = assigned_room
                    existing_booking.status = "checked_in"
                    if assigned_room in self.rooms:
                        self.rooms[assigned_room].occupied_by = booking_id
                        self.rooms[assigned_room].reserved_for = None
        elif event.type == "guest.checked_out":
            booking_id = str(data.get("booking_id", ""))
            raw_room = data.get("room")
            room_id = str(raw_room) if raw_room is not None else ""
            if booking_id in self.bookings:
                booking = self.bookings[booking_id]
                booking.status = "checked_out"
                booking.checked_out_min = now_min
                if not room_id and booking.room:
                    room_id = booking.room
            if room_id in self.rooms:
                room = self.rooms[room_id]
                # Guard against stale/out-of-order checkout clobbering a newer occupant
                if room.occupied_by in (None, booking_id):
                    room.occupied_by = None
                    room.clean = False
                    room.last_checkout_min = now_min
                    room.dirty_since_min = now_min
                    room.reserved_for = None
                    self._ensure_clean_job(
                        room_id, created_min=now_min, deadline_min=now_min + 240
                    )
        elif event.type == "message.received":
            msg_id = str(data.get("message_id", f"evt-{event.id}"))
            if msg_id not in self.messages:
                room_val = data.get("room")
                booking_val = data.get("booking_id")
                self.messages[msg_id] = GuestMessageState(
                    message_id=msg_id,
                    booking_id=str(booking_val) if booking_val else None,
                    room=str(room_val) if room_val else None,
                    guest=str(data.get("guest", "")),
                    text=str(data.get("text", "")),
                    received_min=now_min,
                    deadline_min=now_min + 120,
                )
        elif event.type == "cleaning.finished":
            room_id = str(data.get("room", ""))
            if room_id in self.rooms:
                room = self.rooms[room_id]
                room.clean = True
                room.cleaner_inside = False
                room.dirty_since_min = None
                room.clean_started_min = None
            for job in self.jobs.values():
                if job.kind == "clean" and job.room == room_id and job.status == "in_progress":
                    job.status = "completed"
                    job.finished_min = now_min
        elif event.type == "repair.finished":
            raw_room = data.get("room")
            room_id = str(raw_room) if raw_room is not None else ""
            if room_id in self.rooms:
                room = self.rooms[room_id]
                room.repair_inside = False
                room.repair_started_min = None
                room.needs_repair = False
            for job in self.jobs.values():
                if (
                    job.kind == "repair"
                    and job.room == room_id
                    and job.status in ("queued", "in_progress")
                ):
                    job.status = "completed"
                    job.finished_min = now_min
        elif event.type == "notice":
            notice_id = str(data.get("notice_id", f"notice-{event.id}"))
            deadline_min = _safe_parse_min(data.get("deadline")) or (now_min + 60)
            if notice_id not in self.notices:
                self.notices[notice_id] = NoticeRecord(
                    notice_id=notice_id,
                    text=str(data.get("text", "")),
                    received_min=now_min,
                    deadline_min=deadline_min,
                )

    def _handle_booking_upsert(self, data: dict[str, object]) -> None:
        booking_id = str(data.get("booking_id", ""))
        if not booking_id:
            return
        existing = self.bookings.get(booking_id)
        arrival_min = _safe_parse_min(data.get("arrival_time"))
        checkout_min = _safe_parse_min(data.get("checkout_due"))
        children_raw = data.get("children", 0)
        children = int(children_raw) if isinstance(children_raw, int) else 0
        nights_raw = data.get("nights", 1)
        nights = int(nights_raw) if isinstance(nights_raw, int) else 1

        if existing is None:
            self.bookings[booking_id] = BookingState(
                booking_id=booking_id,
                guest=str(data.get("guest", "")),
                room_type=_normalize_room_type(data.get("room_type")),
                children=children,
                step_free=bool(data.get("step_free", False)),
                nights=nights,
                status=_normalize_booking_status(data.get("status")),
                room=str(data["room"]) if data.get("room") is not None else None,
                comment=str(data.get("comment", "")),
                arrival_min=arrival_min,
                checkout_due_min=checkout_min,
            )
            return

        if "guest" in data:
            existing.guest = str(data["guest"])
        if "room_type" in data:
            existing.room_type = _normalize_room_type(data["room_type"])
        if "children" in data:
            existing.children = children
        if "step_free" in data:
            existing.step_free = bool(data["step_free"])
        if "nights" in data:
            existing.nights = nights
        if "comment" in data:
            new_comment = str(data["comment"])
            if new_comment != existing.comment:
                existing.comment = new_comment
                existing.comment_constraints = None
        if arrival_min is not None:
            existing.arrival_min = arrival_min
        if checkout_min is not None:
            existing.checkout_due_min = checkout_min
        if data.get("room"):
            existing.room = str(data["room"])

    def _ensure_clean_job(self, room_id: str, *, created_min: int, deadline_min: int) -> None:
        for job in self.jobs.values():
            if job.kind == "clean" and job.room == room_id and job.status in ("queued", "in_progress"):
                job.deadline_min = min(job.deadline_min, deadline_min)
                return
        job_id = f"clean-{room_id}-{created_min}"
        self.jobs[job_id] = JobState(
            job_id=job_id,
            kind="clean",
            room=room_id,
            created_min=created_min,
            deadline_min=deadline_min,
        )

    def ensure_repair_job(
        self,
        room_id: str,
        *,
        created_min: int,
        deadline_min: int,
        safety_priority: bool,
    ) -> JobState | None:
        """Queue a repair job for `room_id` if no active repair job already exists."""
        for job in self.jobs.values():
            if job.kind == "repair" and job.room == room_id and job.status in ("queued", "in_progress"):
                if safety_priority:
                    job.safety_priority = True
                job.deadline_min = min(job.deadline_min, deadline_min)
                return None
        job_id = f"repair-{room_id}-{created_min}"
        job = JobState(
            job_id=job_id,
            kind="repair",
            room=room_id,
            created_min=created_min,
            deadline_min=deadline_min,
            safety_priority=safety_priority,
        )
        self.jobs[job_id] = job
        if room_id in self.rooms:
            self.rooms[room_id].needs_repair = True
        return job

    def active_cleaners_busy(self) -> int:
        """Count rooms currently undergoing cleaning."""
        return sum(1 for r in self.rooms.values() if r.cleaner_inside)

    def active_repairers_busy(self) -> int:
        """Count rooms currently undergoing repair."""
        return sum(1 for r in self.rooms.values() if r.repair_inside)
