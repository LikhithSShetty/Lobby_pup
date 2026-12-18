"""In-memory mock Azzurro Hotel API server for deterministic offline testing.

Implements `/status`, `/rooms`, `/bookings` (intentionally stale by 60 hotel
minutes), `/events?after=N`, `/assign`, `/clean`, `/repair`, `/reply`, rate
limiting, 2 cleaners (30 hotel min), 1 repairer (45 hotel min), and scripted
fault injection. Runs directly via FastAPI + httpx ASGITransport or uvicorn.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from fastapi import FastAPI, Header, HTTPException, Query
from pydantic import BaseModel

from src.api.models import ROOM_TYPE_RANK, RoomType
from src.core.clock import format_hotel_minutes


def _room_type_for_number(index_on_floor: int) -> RoomType:
    if index_on_floor in (1, 2):
        return "single"
    if index_on_floor in (3, 4):
        return "double"
    return "family"


@dataclass
class SimRoom:
    """Mutable room state inside the mock hotel."""

    room: str
    floor: int
    type: RoomType
    occupied_by: str | None = None
    clean: bool = True
    cleaner_inside: bool = False
    repair_inside: bool = False
    blocked: bool = False
    clean_finish_min: int | None = None
    repair_finish_min: int | None = None


@dataclass
class SimBooking:
    """Mutable booking state inside the mock hotel."""

    booking_id: str
    guest: str
    room_type: RoomType
    children: int = 0
    step_free: bool = False
    nights: int = 1
    status: str = "confirmed"
    room: str | None = None
    comment: str = ""
    arrival_min: int = 480
    checkout_due_min: int | None = None
    arrived_min: int | None = None
    left_unroomed: bool = False


@dataclass
class SimMessage:
    """Guest message tracked for scoring and SLA verification."""

    message_id: str
    guest: str
    room: str | None
    booking_id: str | None
    text: str
    received_min: int
    replied: bool = False
    reply_min: int | None = None
    reply_text: str | None = None
    reply_topics: list[str] = field(default_factory=list)
    reply_escalate: bool = False


@dataclass
class SimEvent:
    """Sequenced event stored in the mock server event log."""

    id: int
    type: str
    hotel_time: str
    data: dict[str, object]


class AssignBody(BaseModel):
    booking_id: str
    room: int | str


class RoomActionBody(BaseModel):
    room: int | str


class ReplyBody(BaseModel):
    message_id: str
    text: str
    topics: list[str]
    escalate: bool


class MockHotelEngine:
    """Deterministic hotel simulation engine backing the mock FastAPI routes."""

    def __init__(self, *, api_key: str = "mock_key", start_hotel_min: int = 360) -> None:
        self.api_key = api_key
        self.hotel_min = start_hotel_min
        self.rooms: dict[str, SimRoom] = {}
        self.bookings: dict[str, SimBooking] = {}
        self.stale_bookings_snapshot: list[dict[str, object]] = []
        self.last_bookings_refresh_min: int = start_hotel_min - 60
        self.messages: dict[str, SimMessage] = {}
        self.events: list[SimEvent] = []
        self.scheduled_events: list[tuple[int, str, dict[str, object]]] = []
        self.inject_500_once: bool = False
        self.cleaners_total: int = 2
        self.repairers_total: int = 1
        self.unroomed_walkaways: list[str] = []
        self.cleaner_in_occupied_violations: int = 0

        for floor in range(1, 5):
            for idx in range(1, 6):
                room_id = f"{floor}0{idx}"
                self.rooms[room_id] = SimRoom(
                    room=room_id,
                    floor=floor,
                    type=_room_type_for_number(idx),
                )
        self._refresh_stale_bookings()

    @property
    def hotel_time(self) -> str:
        """Current formatted hotel time `HH:MM`."""
        return format_hotel_minutes(self.hotel_min)

    def _emit_event(self, event_type: str, data: dict[str, object]) -> None:
        evt_id = len(self.events) + 1
        self.events.append(
            SimEvent(
                id=evt_id,
                type=event_type,
                hotel_time=self.hotel_time,
                data=data,
            )
        )

    def _refresh_stale_bookings(self) -> None:
        self.stale_bookings_snapshot = [
            {
                "booking_id": b.booking_id,
                "guest": b.guest,
                "room_type": b.room_type,
                "children": b.children,
                "step_free": b.step_free,
                "nights": b.nights,
                "status": b.status,
                "room": b.room,
                "comment": b.comment,
                "arrival_time": format_hotel_minutes(b.arrival_min),
                "checkout_due": format_hotel_minutes(b.checkout_due_min)
                if b.checkout_due_min is not None
                else None,
            }
            for b in self.bookings.values()
        ]
        self.last_bookings_refresh_min = self.hotel_min

    def schedule(self, at_hotel_min: int, event_type: str, data: dict[str, object]) -> None:
        """Schedule a future hotel event to fire when the clock reaches `at_hotel_min`."""
        self.scheduled_events.append((at_hotel_min, event_type, data))
        self.scheduled_events.sort(key=lambda item: item[0])

    def advance_to(self, target_hotel_min: int) -> None:
        """Advance simulation clock minute-by-minute, triggering arrivals, finishes, and checkouts."""
        while self.hotel_min < target_hotel_min:
            self.hotel_min += 1
            self._tick_minute()

    def _tick_minute(self) -> None:
        # 1. Finish cleaning jobs
        for room in self.rooms.values():
            if (
                room.cleaner_inside
                and room.clean_finish_min is not None
                and self.hotel_min >= room.clean_finish_min
            ):
                room.cleaner_inside = False
                room.clean = True
                room.clean_finish_min = None
                self._emit_event("cleaning.finished", {"room": room.room})

            if (
                room.repair_inside
                and room.repair_finish_min is not None
                and self.hotel_min >= room.repair_finish_min
            ):
                room.repair_inside = False
                room.repair_finish_min = None
                self._emit_event("repair.finished", {"room": room.room})

        # 2. Fire scheduled events at or before current minute
        remaining: list[tuple[int, str, dict[str, object]]] = []
        for fire_min, evt_type, data in self.scheduled_events:
            if fire_min <= self.hotel_min:
                self._apply_scheduled_event(evt_type, data)
            else:
                remaining.append((fire_min, evt_type, data))
        self.scheduled_events = remaining

        # 3. Check 30-min wait walkaways for arrived unroomed guests
        for booking in self.bookings.values():
            if (
                booking.status == "arrived"
                and booking.room is None
                and booking.arrived_min is not None
                and (self.hotel_min - booking.arrived_min) > 30
                and not booking.left_unroomed
            ):
                booking.left_unroomed = True
                booking.status = "cancelled"
                self.unroomed_walkaways.append(booking.booking_id)

        # 4. Refresh hourly-stale /bookings snapshot once per 60 hotel minutes
        if self.hotel_min - self.last_bookings_refresh_min >= 60:
            self._refresh_stale_bookings()

    def _apply_scheduled_event(self, evt_type: str, data: dict[str, object]) -> None:
        if evt_type == "booking.created":
            bid = str(data["booking_id"])
            raw_arr = data.get("arrival_min")
            arr = raw_arr if isinstance(raw_arr, int) else (self.hotel_min + 60)
            co = data.get("checkout_due_min")
            co_int = co if isinstance(co, int) else None
            raw_rt = data.get("room_type")
            room_type: RoomType = (
                "family"
                if raw_rt == "family"
                else "double"
                if raw_rt == "double"
                else "single"
            )
            raw_children = data.get("children")
            children = raw_children if isinstance(raw_children, int) else 0
            raw_nights = data.get("nights")
            nights = raw_nights if isinstance(raw_nights, int) else 1
            booking = SimBooking(
                booking_id=bid,
                guest=str(data.get("guest", "Guest")),
                room_type=room_type,
                children=children,
                step_free=bool(data.get("step_free", False)),
                nights=nights,
                comment=str(data.get("comment", "")),
                arrival_min=arr,
                checkout_due_min=co_int,
            )
            self.bookings[bid] = booking
            self._emit_event(
                "booking.created",
                {
                    "booking_id": bid,
                    "guest": booking.guest,
                    "room_type": booking.room_type,
                    "children": booking.children,
                    "step_free": booking.step_free,
                    "nights": booking.nights,
                    "comment": booking.comment,
                    "arrival_time": format_hotel_minutes(arr),
                },
            )
        elif evt_type == "guest.arrived":
            bid = str(data["booking_id"])
            arrived_booking = self.bookings.get(bid)
            if arrived_booking is not None and arrived_booking.status != "cancelled":
                arrived_booking.arrived_min = self.hotel_min
                if arrived_booking.room and arrived_booking.room in self.rooms:
                    room = self.rooms[arrived_booking.room]
                    if room.clean and not room.occupied_by and not room.blocked:
                        room.occupied_by = bid
                        arrived_booking.status = "checked_in"
                    else:
                        arrived_booking.room = None
                        arrived_booking.status = "arrived"
                else:
                    arrived_booking.status = "arrived"
                self._emit_event("guest.arrived", {"booking_id": bid, "room": arrived_booking.room})
        elif evt_type == "guest.checked_out":
            bid = str(data["booking_id"])
            co_booking = self.bookings.get(bid)
            if co_booking is not None and co_booking.room and co_booking.room in self.rooms:
                room = self.rooms[co_booking.room]
                room.occupied_by = None
                room.clean = False
                co_booking.status = "checked_out"
                self._emit_event("guest.checked_out", {"booking_id": bid, "room": room.room})
        elif evt_type == "message.received":
            mid = str(data["message_id"])
            msg = SimMessage(
                message_id=mid,
                guest=str(data.get("guest", "Guest")),
                room=str(data["room"]) if data.get("room") else None,
                booking_id=str(data["booking_id"]) if data.get("booking_id") else None,
                text=str(data.get("text", "")),
                received_min=self.hotel_min,
            )
            self.messages[mid] = msg
            self._emit_event("message.received", data)
        else:
            self._emit_event(evt_type, data)

    def assign(self, booking_id: str, room_id: str) -> dict[str, object]:
        """Execute `/assign` without validation (matching live unchecked API behavior)."""
        booking = self.bookings.get(booking_id)
        room = self.rooms.get(room_id)
        if booking is None or room is None:
            raise HTTPException(status_code=404, detail="Unknown booking or room")
        if booking.room and booking.room in self.rooms:
            prev_room = self.rooms[booking.room]
            if prev_room.occupied_by == booking_id:
                prev_room.occupied_by = None
                prev_room.clean = False
        booking.room = room_id
        if booking.status in ("arrived", "checked_in"):
            booking.status = "checked_in"
            room.occupied_by = booking_id
        return {"hotel_time": self.hotel_time, "ok": True, "booking_id": booking_id, "room": room_id}

    def start_clean(self, room_id: str) -> dict[str, object]:
        """Dispatch a cleaner to `room_id` (records violation if occupied)."""
        room = self.rooms.get(room_id)
        if room is None:
            raise HTTPException(status_code=404, detail="Unknown room")
        busy = sum(1 for r in self.rooms.values() if r.cleaner_inside)
        if busy >= self.cleaners_total:
            raise HTTPException(status_code=409, detail="All cleaners busy")
        if room.occupied_by is not None:
            self.cleaner_in_occupied_violations += 1
        room.cleaner_inside = True
        room.clean_finish_min = self.hotel_min + 30
        return {"hotel_time": self.hotel_time, "ok": True, "room": room_id}

    def start_repair(self, room_id: str) -> dict[str, object]:
        """Dispatch the repairer to `room_id`."""
        room = self.rooms.get(room_id)
        if room is None:
            raise HTTPException(status_code=404, detail="Unknown room")
        busy = sum(1 for r in self.rooms.values() if r.repair_inside)
        if busy >= self.repairers_total:
            raise HTTPException(status_code=409, detail="Repairer busy")
        room.repair_inside = True
        room.repair_finish_min = self.hotel_min + 45
        return {"hotel_time": self.hotel_time, "ok": True, "room": room_id}

    def reply(self, body: ReplyBody) -> dict[str, object]:
        """Record a single-shot reply to a guest message."""
        msg = self.messages.get(body.message_id)
        if msg is None:
            raise HTTPException(status_code=404, detail="Unknown message_id")
        if msg.replied:
            raise HTTPException(status_code=409, detail="Already replied")
        msg.replied = True
        msg.reply_min = self.hotel_min
        msg.reply_text = body.text
        msg.reply_topics = list(body.topics)
        msg.reply_escalate = body.escalate
        return {"hotel_time": self.hotel_time, "ok": True, "message_id": body.message_id}


def create_mock_app(engine: MockHotelEngine | None = None) -> tuple[FastAPI, MockHotelEngine]:
    """Create a FastAPI app wrapping `MockHotelEngine` for tests or local dev."""
    sim = engine or MockHotelEngine()
    app = FastAPI(title="Azzurro Mock Hotel API")

    def _check_auth(authorization: str | None) -> None:
        if authorization != f"Bearer {sim.api_key}":
            raise HTTPException(status_code=401, detail="Unauthorized")
        if sim.inject_500_once:
            sim.inject_500_once = False
            raise HTTPException(status_code=500, detail="Injected transient error")

    @app.get("/status")
    def get_status(authorization: str | None = Header(default=None)) -> dict[str, object]:
        _check_auth(authorization)
        return {
            "hotel_time": sim.hotel_time,
            "day_active": True,
            "cleaners_total": sim.cleaners_total,
            "repairers_total": sim.repairers_total,
        }

    @app.get("/rooms")
    def get_rooms(authorization: str | None = Header(default=None)) -> dict[str, object]:
        _check_auth(authorization)
        return {
            "hotel_time": sim.hotel_time,
            "rooms": [
                {
                    "room": r.room,
                    "floor": r.floor,
                    "type": r.type,
                    "occupied_by": r.occupied_by,
                    "clean": r.clean,
                    "cleaner_inside": r.cleaner_inside,
                    "repair_inside": r.repair_inside,
                    "blocked": r.blocked,
                }
                for r in sim.rooms.values()
            ],
        }

    @app.get("/bookings")
    def get_bookings(authorization: str | None = Header(default=None)) -> dict[str, object]:
        _check_auth(authorization)
        return {
            "hotel_time": sim.hotel_time,
            "bookings": sim.stale_bookings_snapshot,
        }

    @app.get("/events")
    def get_events(
        after: int = Query(default=0, ge=0),
        authorization: str | None = Header(default=None),
    ) -> dict[str, object]:
        _check_auth(authorization)
        batch = [e for e in sim.events if e.id > after][:50]
        return {
            "hotel_time": sim.hotel_time,
            "events": [
                {
                    "id": e.id,
                    "type": e.type,
                    "hotel_time": e.hotel_time,
                    "data": e.data,
                }
                for e in batch
            ],
        }

    @app.post("/assign")
    def post_assign(
        body: AssignBody,
        authorization: str | None = Header(default=None),
    ) -> dict[str, object]:
        _check_auth(authorization)
        return sim.assign(body.booking_id, str(body.room))

    @app.post("/clean")
    def post_clean(
        body: RoomActionBody,
        authorization: str | None = Header(default=None),
    ) -> dict[str, object]:
        _check_auth(authorization)
        return sim.start_clean(str(body.room))

    @app.post("/repair")
    def post_repair(
        body: RoomActionBody,
        authorization: str | None = Header(default=None),
    ) -> dict[str, object]:
        _check_auth(authorization)
        return sim.start_repair(str(body.room))

    @app.post("/reply")
    def post_reply(
        body: ReplyBody,
        authorization: str | None = Header(default=None),
    ) -> dict[str, object]:
        _check_auth(authorization)
        return sim.reply(body)

    return app, sim


def check_room_suitability(booked_type: RoomType, assigned_type: RoomType) -> bool:
    """Helper used by tests/scorer: bigger room allowed, smaller not."""
    return ROOM_TYPE_RANK[assigned_type] >= ROOM_TYPE_RANK[booked_type]
