"""Strict Pydantic models for Azzurro Hotel API payloads and internal domain contracts."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field


def _coerce_room_str(value: object) -> str:
    return str(value)


def _coerce_optional_room_str(value: object) -> str | None:
    if value is None:
        return None
    return str(value)


RoomIdStr = Annotated[str, BeforeValidator(_coerce_room_str)]
OptionalRoomIdStr = Annotated[str | None, BeforeValidator(_coerce_optional_room_str)]

RoomType = Literal["single", "double", "family"]

ROOM_TYPE_RANK: dict[RoomType, int] = {
    "single": 1,
    "double": 2,
    "family": 3,
}

TopicType = Literal[
    "room_problem",
    "noise",
    "late_arrival",
    "early_checkin",
    "refund",
    "lost_property",
    "safety",
    "question",
]

EventType = Literal[
    "booking.created",
    "booking.changed",
    "booking.cancelled",
    "guest.arrived",
    "guest.checked_out",
    "message.received",
    "cleaning.finished",
    "repair.finished",
    "notice",
]

MoveReasonCode = Literal[
    "INITIAL_ASSIGN",
    "ARRIVAL_EMERGENCY",
    "UNSUITABLE_AFTER_CHANGE",
    "NOTICE_FORCED",
    "ROOM_UNSAFE",
]


class ApiRoom(BaseModel):
    """Canonical representation of a room returned by `GET /rooms`."""

    model_config = ConfigDict(extra="allow")

    room: RoomIdStr
    floor: int
    type: RoomType
    occupied_by: str | None = None
    clean: bool = True
    cleaner_inside: bool = False
    repair_inside: bool = False
    blocked: bool = False


class ApiBooking(BaseModel):
    """Booking record returned by `GET /bookings` or booking events."""

    model_config = ConfigDict(extra="allow")

    booking_id: str
    guest: str = ""
    room_type: RoomType = "single"
    children: int = 0
    step_free: bool = False
    nights: int = 1
    status: str = "confirmed"
    room: OptionalRoomIdStr = None
    comment: str = ""
    arrival_time: str | None = None
    checkout_due: str | None = None


class ApiEvent(BaseModel):
    """Single hotel event returned by `GET /events?after=N`."""

    model_config = ConfigDict(extra="allow")

    id: int = Field(alias="id")
    event_id: str | None = None
    type: str
    hotel_time: str = ""
    data: dict[str, object] = Field(default_factory=dict)


class ApiStatus(BaseModel):
    """Hotel status snapshot returned by `GET /status`."""

    model_config = ConfigDict(extra="allow")

    hotel_time: str
    day_active: bool = True
    cleaners_total: int = 2
    repairers_total: int = 1


class CommentConstraints(BaseModel):
    """Structured constraints extracted from a booking comment."""

    affects_room: bool = False
    hard: bool = False
    floor_min: int | None = None
    floor_max: int | None = None
    prefer_floor: Literal["low", "high"] | None = None
    quiet: bool | None = None
    avoid_rooms: list[str] = Field(default_factory=list)
    require_type_at_least: RoomType | None = None
    step_free: bool | None = None
    notes: str = ""
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class MessageAnalysis(BaseModel):
    """Structured classification of an incoming guest message."""

    topics: list[TopicType] = Field(default_factory=list)
    escalate: bool = False
    needs_repair: bool = False
    room: str | None = None
    urgency: Literal["normal", "safety"] = "normal"
    summary: str = ""
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class ForcedMove(BaseModel):
    """A forced room reassignment parsed from an operational notice."""

    booking_id: str | None = None
    from_room: str | None = Field(default=None, alias="from")
    to_room: str | None = Field(default=None, alias="to")
    reason: str = "NOTICE_FORCED"

    model_config = ConfigDict(populate_by_name=True)


class ConstraintDelta(BaseModel):
    """Operational constraint changes extracted from a mid-day notice."""

    blocked_rooms: list[str] = Field(default_factory=list)
    blocked_floors: list[int] = Field(default_factory=list)
    unblocked_rooms: list[str] = Field(default_factory=list)
    cleaner_capacity: int | None = None
    repairer_capacity: int | None = None
    forced_moves: list[ForcedMove] = Field(default_factory=list)
    new_rules: list[str] = Field(default_factory=list)
    deadline_hotel_time: str | None = None
    summary: str = ""
    unsure_about: list[str] = Field(default_factory=list)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
