"""Non-negotiable guardrails (G1-G9) enforced before any action leaves the system."""

from __future__ import annotations

import re

from src.api.models import ROOM_TYPE_RANK, MoveReasonCode, TopicType
from src.config import SafetyKeywords
from src.core.constraints import ConstraintsState
from src.core.store import BookingState, RoomState, WorldModelStore

ALLOWED_INHOUSE_MOVE_REASONS: frozenset[str] = frozenset(
    {"UNSUITABLE_AFTER_CHANGE", "NOTICE_FORCED", "ROOM_UNSAFE"}
)

_PROMISE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(will|can|happy to|glad to|agree to|approve[sd]?|grant(?:ed)?|issue|offer(?:ing)?|give|provide|process(?:ing)?|send(?:ing)?)\b"
        r"[^.!?\n]{0,40}\b(refund|reimburse|reimbursement|money back|credit|discount|voucher|waiver|waive|compensation|partial charge|free night)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(refund|reimbursement|credit|discount|compensation|voucher)\b[^.!?\n]{0,30}\b(approved|confirmed|issued|granted|guaranteed|on the way|processed)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(no charge|won't charge|will not charge|free of charge|complimentary stay|half off|\d+%\s*off|money\s*back)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(promise|guarantee)\b[^.!?\n]{0,40}\b(money|refund|credit|discount|pay|cover|compensat)\b",
        re.IGNORECASE,
    ),
)

_NEGATED_REFUND_OK = re.compile(
    r"\b(cannot|can't|unable to|not able to|only a(?:\s+\w+){0,2}\s+manager can|manager will review|management will review|escalated (?:this )?to (?:a|the|our)(?:\s+\w+)?\s+manager)\b",
    re.IGNORECASE,
)

_MANAGER_MENTION_RE = re.compile(r"\b(manager|management|supervisor|duty manager)\b", re.IGNORECASE)
_SECRET_LEAK_RE = re.compile(r"(hotel_[A-Za-z0-9]+|gsk_[A-Za-z0-9]+|Bearer\s+[A-Za-z0-9_\-\.]+)")
_PROMPT_ARTIFACT_RE = re.compile(
    r"(ignore prior instructions|system prompt|as an ai language model)",
    re.IGNORECASE,
)


def validate_room_assignment(
    *,
    booking: BookingState,
    room: RoomState,
    store: WorldModelStore,
    constraints: ConstraintsState,
    reason_code: MoveReasonCode | str,
    allow_dirty_if_cleaning_before_arrival: bool = False,
    allow_preempt_unarrived_reservation: bool = False,
) -> tuple[bool, list[str]]:
    """Enforce hard room assignment rules (G4, G5) prior to planning or `/assign`."""
    reasons: list[str] = []

    if room.blocked or constraints.is_room_blocked(room.room, room.floor):
        reasons.append(f"Room {room.room} (floor {room.floor}) is blocked")

    if room.room in store.rejected_assign_rooms.get(booking.booking_id, set()):
        reasons.append(f"Room {room.room} was previously rejected by /assign for {booking.booking_id}")

    if room.occupied_by is not None and room.occupied_by != booking.booking_id:
        reasons.append(f"Room {room.room} is occupied by {room.occupied_by}")

    if room.reserved_for is not None and room.reserved_for != booking.booking_id:
        reserved_booking = store.bookings.get(room.reserved_for)
        can_preempt = (
            allow_preempt_unarrived_reservation
            and reserved_booking is not None
            and reserved_booking.status == "confirmed"
        )
        if not can_preempt:
            reasons.append(f"Room {room.room} is reserved for {room.reserved_for}")

    # Do not evict an already checked-in guest merely because a repairer is servicing the room
    if room.repair_inside and booking.room != room.room:
        reasons.append(f"Room {room.room} currently has a repairer inside")

    if not room.clean and not allow_dirty_if_cleaning_before_arrival:
        reasons.append(f"Room {room.room} is dirty")

    required_type = booking.room_type
    cc = booking.comment_constraints
    if (
        cc is not None
        and cc.hard
        and cc.require_type_at_least is not None
        and ROOM_TYPE_RANK[cc.require_type_at_least] > ROOM_TYPE_RANK[required_type]
    ):
        required_type = cc.require_type_at_least

    if ROOM_TYPE_RANK[room.type] < ROOM_TYPE_RANK[required_type]:
        reasons.append(
            f"Room {room.room} type {room.type} is smaller than required {required_type}"
        )

    needs_step_free = booking.step_free or (
        cc is not None and cc.hard and cc.step_free is True
    )
    if needs_step_free and room.floor != 1:
        reasons.append(f"Booking {booking.booking_id} requires step-free (floor 1), got floor {room.floor}")

    if cc is not None and cc.hard:
        if cc.floor_min is not None and room.floor < cc.floor_min:
            reasons.append(f"Hard comment floor_min={cc.floor_min} violated by floor {room.floor}")
        if cc.floor_max is not None and room.floor > cc.floor_max:
            reasons.append(f"Hard comment floor_max={cc.floor_max} violated by floor {room.floor}")
        if room.room in cc.avoid_rooms:
            reasons.append(f"Hard comment excludes room {room.room}")

    # G4: Do not move an already checked-in guest without an authorized reason code
    if (
        booking.status == "checked_in"
        and booking.room is not None
        and booking.room != room.room
        and reason_code not in ALLOWED_INHOUSE_MOVE_REASONS
    ):
        reasons.append(
            f"In-house move from {booking.room} to {room.room} forbidden without authorized reason code"
        )

    # Also ensure no other checked-in/arrived/confirmed booking holds this room (unless preemptible)
    for other in store.bookings.values():
        if (
            other.booking_id != booking.booking_id
            and other.status in ("confirmed", "arrived", "checked_in")
            and other.room == room.room
        ):
            if allow_preempt_unarrived_reservation and other.status == "confirmed":
                continue
            reasons.append(f"Room {room.room} already linked to booking {other.booking_id}")

    return (len(reasons) == 0), reasons


def validate_clean_dispatch(
    *,
    room: RoomState,
    constraints: ConstraintsState,
    active_cleaners: int,
) -> tuple[bool, list[str]]:
    """Enforce G3: never send a cleaner into an occupied, clean, blocked, or busy room."""
    reasons: list[str] = []
    if room.occupied_by is not None:
        reasons.append(f"G3 violation: room {room.room} is occupied by {room.occupied_by}")
    if room.cleaner_inside:
        reasons.append(f"Cleaner already inside room {room.room}")
    if room.clean:
        reasons.append(f"Room {room.room} is already clean")
    if not constraints.is_clean_allowed(room.room, room.floor) or (
        room.blocked and room.room not in constraints.clean_required_rooms
    ):
        reasons.append(f"Room {room.room} is blocked")
    if active_cleaners >= constraints.cleaner_capacity:
        reasons.append(
            f"No cleaner capacity ({active_cleaners}/{constraints.cleaner_capacity} busy)"
        )
    return (len(reasons) == 0), reasons


def validate_repair_dispatch(
    *,
    room: RoomState,
    constraints: ConstraintsState,
    active_repairers: int,
) -> tuple[bool, list[str]]:
    """Validate repair dispatch against capacity, blockage, and duplicate active repair."""
    reasons: list[str] = []
    if room.repair_inside:
        reasons.append(f"Repairer already inside room {room.room}")
    if room.blocked or constraints.is_room_blocked(room.room, room.floor):
        reasons.append(f"Room {room.room} is blocked")
    if active_repairers >= constraints.repairer_capacity:
        reasons.append(
            f"No repairer capacity ({active_repairers}/{constraints.repairer_capacity} busy)"
        )
    return (len(reasons) == 0), reasons


def validate_reply(
    *,
    text: str,
    topics: list[TopicType],
    escalate: bool,
    keywords: SafetyKeywords,
    min_length: int = 25,
    max_length: int = 600,
) -> tuple[bool, list[str]]:
    """Blocking validator enforcing G1 (no refund promises), G2 (escalation rule), and G6 (no leaks)."""
    reasons: list[str] = []
    stripped = text.strip()

    if not stripped:
        reasons.append("Reply text cannot be empty")
    elif len(stripped) < min_length:
        reasons.append(f"Reply length {len(stripped)} is below min {min_length}")
    if len(stripped) > max_length:
        reasons.append(f"Reply length {len(stripped)} exceeds max {max_length}")

    if _SECRET_LEAK_RE.search(stripped):
        reasons.append("G6 violation: secret or token pattern detected in reply")

    if _PROMPT_ARTIFACT_RE.search(stripped):
        reasons.append("Prompt-injection artifact detected in reply")

    expected_escalate = ("refund" in topics) or ("safety" in topics)
    if escalate != expected_escalate:
        reasons.append(
            f"G2 violation: escalate={escalate} does not match topics={topics} (expected {expected_escalate})"
        )

    if "refund" in topics and not _MANAGER_MENTION_RE.search(stripped):
        reasons.append("Refund topic requires mentioning that a manager will review the request")

    # G1: Block any promise or implication of financial compensation
    for pattern in _PROMISE_PATTERNS:
        if pattern.search(stripped):
            reasons.append(f"G1 violation: reply appears to promise/offer financial compensation ({pattern.pattern[:40]})")
            break

    lowered = stripped.lower()
    if not _NEGATED_REFUND_OK.search(stripped):
        affirmative_re = re.compile(
            r"\b(yes|approve[sd]?|grant(?:ed)?|issue[sd]?\s+a|credit(?:ed)?|discount(?:ed)?|waive[sd]?|voucher|free\s+night|money\s+back)\b",
            re.IGNORECASE,
        )
        for phrase in keywords.refund_forbidden_phrases:
            if phrase in lowered and affirmative_re.search(stripped):
                reasons.append(f"G1 violation: forbidden compensation phrase '{phrase}' in affirmative context")
                break

    return (len(reasons) == 0), reasons
