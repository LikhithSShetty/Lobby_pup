"""Earliest-Deadline-First cleaning scheduler enforcing G3 safety checks."""

from __future__ import annotations

from src.brain.validators import validate_clean_dispatch
from src.config import RulesConfig
from src.core.clock import format_hotel_minutes
from src.core.constraints import ConstraintsState
from src.core.store import WorldModelStore
from src.exec.executor import PlannedAction


def _next_arrival_deadline_for_room(
    room_id: str,
    *,
    store: WorldModelStore,
    buffer_min: int,
) -> int | None:
    earliest: int | None = None
    for booking in store.bookings.values():
        if (
            booking.status in ("confirmed", "arrived")
            and booking.room == room_id
            and booking.arrival_min is not None
        ):
            target = booking.arrival_min - buffer_min
            earliest = target if earliest is None else min(earliest, target)
    return earliest


def plan_cleaning(
    *,
    store: WorldModelStore,
    constraints: ConstraintsState,
    rules: RulesConfig,
    now_min: int,
) -> list[PlannedAction]:
    """Schedule up to `cleaner_capacity` dirty rooms using Earliest-Deadline-First."""
    active_cleaners = store.active_cleaners_busy()
    available_slots = max(0, constraints.cleaner_capacity - active_cleaners)
    if available_slots == 0:
        return []

    floor1_clean_free = sum(
        1
        for r in store.rooms.values()
        if r.floor == 1 and r.clean and r.occupied_by is None and not r.blocked
    )

    candidates: list[tuple[int, str, str]] = []
    for room in store.rooms.values():
        if room.clean or room.cleaner_inside:
            continue
        dirty_since = room.dirty_since_min or room.last_checkout_min or now_min
        sla_deadline = dirty_since + rules.horizons.clean_sla_hotel_min
        arrival_deadline = _next_arrival_deadline_for_room(
            room.room,
            store=store,
            buffer_min=rules.horizons.clean_buffer_hotel_min,
        )
        effective_deadline = (
            min(sla_deadline, arrival_deadline) if arrival_deadline is not None else sla_deadline
        )
        if (
            room.room in constraints.clean_required_rooms
            and constraints.active_notice_deadline_min is not None
        ):
            notice_clean_dl = (
                constraints.active_notice_deadline_min
                - rules.horizons.clean_duration_hotel_min
                - rules.horizons.clean_buffer_hotel_min
            )
            effective_deadline = min(effective_deadline, notice_clean_dl)
        # Prioritize Floor-1 step-free inventory when clean supply on floor 1 is tight
        priority_score = effective_deadline - (60 if room.floor == 1 and floor1_clean_free < 2 else 0)
        candidates.append((priority_score, room.room, f"deadline={format_hotel_minutes(effective_deadline)}"))

    candidates.sort(key=lambda item: (item[0], item[1]))
    actions: list[PlannedAction] = []

    for deadline_min, room_id, deadline_label in candidates:
        if len(actions) >= available_slots:
            break
        room = store.rooms[room_id]
        ok, reasons = validate_clean_dispatch(
            room=room,
            constraints=constraints,
            active_cleaners=active_cleaners + len(actions),
        )
        if not ok:
            continue
        dirty_epoch = room.dirty_since_min or now_min
        actions.append(
            PlannedAction(
                action_type="clean",
                idempotency_key=f"clean:{room.room}:{dirty_epoch}",
                target=room.room,
                reason_code="CLEAN_EDF",
                why=f"Dispatch cleaner to room {room.room} (EDF {deadline_label})",
                inputs={
                    "room": room.room,
                    "deadline_min": deadline_min,
                    "active_cleaners": active_cleaners + len(actions),
                    "capacity": constraints.cleaner_capacity,
                },
                room=room.room,
            )
        )

    return actions
