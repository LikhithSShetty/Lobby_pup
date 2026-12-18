"""Deterministic min-cost bipartite room assignment engine."""

from __future__ import annotations

import numpy as np
from scipy.optimize import linear_sum_assignment

from src.api.models import ROOM_TYPE_RANK, MoveReasonCode
from src.brain.validators import validate_room_assignment
from src.config import RulesConfig
from src.core.constraints import ConstraintsState
from src.core.store import BookingState, RoomState, WorldModelStore
from src.exec.executor import PlannedAction

_INFEASIBLE_COST = 1e9


def _room_ready_minutes(room: RoomState, *, now_min: int, clean_duration: int) -> int | None:
    """Return estimated hotel minute when `room` is clean, or None if not projected clean."""
    if room.clean:
        return now_min
    if room.cleaner_inside and room.clean_started_min is not None:
        return max(now_min, room.clean_started_min + clean_duration)
    return None


def _score_pair(
    *,
    booking: BookingState,
    room: RoomState,
    store: WorldModelStore,
    constraints: ConstraintsState,
    rules: RulesConfig,
    now_min: int,
    reason_code: MoveReasonCode,
) -> tuple[float, list[str]]:
    """Compute assignment cost for `(booking, room)` or return `_INFEASIBLE_COST`."""
    arrival_min = booking.arrival_min or now_min
    ready_min = _room_ready_minutes(
        room,
        now_min=now_min,
        clean_duration=rules.horizons.clean_duration_hotel_min,
    )
    can_use_projected = (
        ready_min is not None
        and booking.status != "arrived"
        and ready_min <= (arrival_min - rules.horizons.clean_buffer_hotel_min)
    )

    ok, hard_reasons = validate_room_assignment(
        booking=booking,
        room=room,
        store=store,
        constraints=constraints,
        reason_code=reason_code,
        allow_dirty_if_cleaning_before_arrival=can_use_projected,
        allow_preempt_unarrived_reservation=(booking.status == "arrived"),
    )
    if not ok:
        return _INFEASIBLE_COST, hard_reasons

    # If guest already arrived, room MUST be clean right now
    if booking.status == "arrived" and not room.clean:
        return _INFEASIBLE_COST, [f"Arrived guest requires already-clean room ({room.room} dirty)"]

    weights = rules.weights
    cost = 0.0
    notes: list[str] = []

    # 1. Type-excess waste: preserve bigger rooms for larger bookings
    type_gap = ROOM_TYPE_RANK[room.type] - ROOM_TYPE_RANK[booking.room_type]
    if type_gap > 0:
        cost += type_gap * weights.type_excess_step
        notes.append(f"type_waste={type_gap}")

    # 2. Preserve scarce family & floor-1 step-free inventory
    if room.type == "family" and booking.room_type != "family" and booking.children == 0:
        cost += weights.scarce_family_penalty
    if room.floor == 1 and not booking.step_free:
        cc = booking.comment_constraints
        wants_low = cc is not None and (cc.step_free is True or cc.prefer_floor == "low")
        if not wants_low:
            cost += weights.scarce_floor1_penalty

    # 3. Children soft preference toward family/double
    if booking.children > 0 and room.type == "single":
        cost += 20.0
    if booking.children > 0 and room.type == "family":
        cost -= 5.0

    # 4. Soft comment constraints
    cc = booking.comment_constraints
    if cc is not None:
        if cc.floor_min is not None and room.floor < cc.floor_min:
            cost += weights.soft_comment_violation
        if cc.floor_max is not None and room.floor > cc.floor_max:
            cost += weights.soft_comment_violation
        if cc.prefer_floor == "high":
            cost += (4 - room.floor) * 4.0
        elif cc.prefer_floor == "low":
            cost += (room.floor - 1) * 4.0
        if cc.quiet is True:
            cost += (4 - room.floor) * 3.0
        if room.room in cc.avoid_rooms:
            cost += weights.soft_comment_violation * 2.0
        if (
            cc.require_type_at_least is not None
            and ROOM_TYPE_RANK[room.type] < ROOM_TYPE_RANK[cc.require_type_at_least]
        ):
            cost += weights.soft_comment_violation * 2.0

    # 5. Dirtiness delay (prefer already clean rooms over cleaning-in-progress)
    if not room.clean and ready_min is not None:
        delay = max(1, ready_min - now_min)
        cost += delay * weights.dirtiness_delay_per_min

    # 6. Penalize moving an already-assigned confirmed guest or preempting an unarrived reservation
    if booking.room is not None and booking.room != room.room:
        cost += 50.0 if booking.status == "confirmed" else weights.move_inhouse_penalty
    if (
        booking.status == "arrived"
        and room.reserved_for is not None
        and room.reserved_for != booking.booking_id
    ):
        cost += 40.0

    # Deterministic tie-breaker on room number
    cost += int(room.room) * 0.001 if room.room.isdigit() else 0.0
    return cost, notes


def plan_assignments(
    *,
    store: WorldModelStore,
    constraints: ConstraintsState,
    rules: RulesConfig,
    now_min: int,
) -> list[PlannedAction]:
    """Produce deterministic room assignment actions using Hungarian min-cost matching."""
    horizon_end = now_min + rules.horizons.assign_commit_horizon_hotel_min
    actions: list[PlannedAction] = []

    # 1. Handle any forced moves or unsuitable in-house guests first
    unsuitable_bookings: list[tuple[BookingState, MoveReasonCode]] = []
    for move in constraints.forced_moves:
        if move.booking_id and move.booking_id in store.bookings:
            b = store.bookings[move.booking_id]
            if b.status in ("confirmed", "arrived", "checked_in"):
                unsuitable_bookings.append((b, "NOTICE_FORCED"))

    for b in store.bookings.values():
        if b.status == "checked_in" and b.room and b.room in store.rooms:
            current_room = store.rooms[b.room]
            still_valid, _ = validate_room_assignment(
                booking=b,
                room=current_room,
                store=store,
                constraints=constraints,
                reason_code="UNSUITABLE_AFTER_CHANGE",
            )
            if not still_valid and not any(ub.booking_id == b.booking_id for ub, _ in unsuitable_bookings):
                reason: MoveReasonCode = (
                    "NOTICE_FORCED"
                    if constraints.is_room_blocked(current_room.room, current_room.floor)
                    else "UNSUITABLE_AFTER_CHANGE"
                )
                unsuitable_bookings.append((b, reason))

    # 2. Collect arriving/waiting bookings inside horizon needing a clean commit now
    candidates_bookings: list[tuple[BookingState, MoveReasonCode]] = list(unsuitable_bookings)
    seen_bids = {b.booking_id for b, _ in candidates_bookings}

    for b in store.bookings.values():
        if b.booking_id in seen_bids or b.status not in ("confirmed", "arrived"):
            continue
        if b.room is not None and b.room in store.rooms:
            # Verify existing planned assignment is still valid and clean (or cleaning in time)
            r = store.rooms[b.room]
            still_ok, _ = validate_room_assignment(
                booking=b,
                room=r,
                store=store,
                constraints=constraints,
                reason_code="INITIAL_ASSIGN",
                allow_dirty_if_cleaning_before_arrival=(b.status != "arrived"),
            )
            if still_ok:
                continue
        arr_min = b.arrival_min if b.arrival_min is not None else now_min
        if b.status == "arrived" or arr_min <= horizon_end:
            reason_code: MoveReasonCode = "ARRIVAL_EMERGENCY" if b.status == "arrived" else "INITIAL_ASSIGN"
            candidates_bookings.append((b, reason_code))

    if not candidates_bookings:
        return actions

    # Sort arrived guests strictly first, then earliest arrival
    candidates_bookings.sort(
        key=lambda item: (
            0 if item[0].status == "arrived" else 1,
            item[0].arrival_min if item[0].arrival_min is not None else now_min,
            item[0].booking_id,
        )
    )

    candidate_rooms = sorted(store.rooms.values(), key=lambda r: r.room)
    if not candidate_rooms:
        return actions

    # 3. Build cost matrix and run Hungarian algorithm
    n_b = len(candidates_bookings)
    n_r = len(candidate_rooms)
    cost_matrix = np.full((n_b, n_r), _INFEASIBLE_COST, dtype=float)
    rejection_notes: dict[tuple[int, int], list[str]] = {}

    for i, (booking, reason_code) in enumerate(candidates_bookings):
        for j, room in enumerate(candidate_rooms):
            cost, notes = _score_pair(
                booking=booking,
                room=room,
                store=store,
                constraints=constraints,
                rules=rules,
                now_min=now_min,
                reason_code=reason_code,
            )
            cost_matrix[i, j] = cost
            if cost >= _INFEASIBLE_COST:
                rejection_notes[(i, j)] = notes

    row_ind, col_ind = linear_sum_assignment(cost_matrix)
    for r_idx, c_idx in zip(row_ind, col_ind, strict=True):
        chosen_cost = float(cost_matrix[r_idx, c_idx])
        if chosen_cost >= _INFEASIBLE_COST:
            continue
        booking, reason_code = candidates_bookings[r_idx]
        room = candidate_rooms[c_idx]
        # Only commit via /assign if room is clean right now (otherwise wait until clean finishes)
        if not room.clean:
            continue

        rejected_summary: list[str] = []
        for alt_j, alt_room in enumerate(candidate_rooms):
            if alt_j == c_idx:
                continue
            alt_cost = float(cost_matrix[r_idx, alt_j])
            if alt_cost < _INFEASIBLE_COST:
                rejected_summary.append(f"{alt_room.room}(cost={alt_cost:.1f})")
            if len(rejected_summary) >= 3:
                break

        actions.append(
            PlannedAction(
                action_type="assign",
                idempotency_key=f"assign:{booking.booking_id}:{room.room}:{reason_code}",
                target=f"{booking.booking_id}->{room.room}",
                reason_code=reason_code,
                why=(
                    f"Assigned {booking.guest or booking.booking_id} ({booking.room_type}"
                    f"{', step-free' if booking.step_free else ''}) to {room.room} "
                    f"({room.type}, floor {room.floor}, cost={chosen_cost:.2f})"
                ),
                inputs={
                    "booking_id": booking.booking_id,
                    "booked_type": booking.room_type,
                    "step_free": booking.step_free,
                    "children": booking.children,
                    "room": room.room,
                    "cost": round(chosen_cost, 3),
                },
                rejected=rejected_summary,
                booking_id=booking.booking_id,
                room=room.room,
            )
        )

    return actions
