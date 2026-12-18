"""Hypothesis property tests verifying G1-G9 invariants across random hotel states."""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from src.api.models import ROOM_TYPE_RANK, ApiRoom, RoomType
from src.brain.assign import plan_assignments
from src.brain.clean import plan_cleaning
from src.brain.validators import validate_room_assignment
from src.config import RulesConfig
from src.core.constraints import ConstraintsState
from src.core.store import BookingState, WorldModelStore


@settings(max_examples=40, deadline=None)
@given(
    dirty_flags=st.lists(st.booleans(), min_size=20, max_size=20),
    occupied_flags=st.lists(st.booleans(), min_size=20, max_size=20),
    blocked_rooms=st.sets(st.sampled_from(["101", "105", "203", "405"]), max_size=3),
    step_free=st.booleans(),
    booked_type=st.sampled_from(["single", "double", "family"]),
)
def test_property_planners_never_violate_hard_guardrails(
    dirty_flags: list[bool],
    occupied_flags: list[bool],
    blocked_rooms: set[str],
    step_free: bool,
    booked_type: RoomType,
) -> None:
    store = WorldModelStore()
    rooms: list[ApiRoom] = []
    idx_flat = 0
    for floor in range(1, 5):
        for idx in range(1, 6):
            rtype: RoomType = "single" if idx <= 2 else ("double" if idx <= 4 else "family")
            room_id = f"{floor}0{idx}"
            occ = f"OCC_{room_id}" if occupied_flags[idx_flat] else None
            rooms.append(
                ApiRoom(
                    room=room_id,
                    floor=floor,
                    type=rtype,
                    occupied_by=occ,
                    clean=not dirty_flags[idx_flat],
                    blocked=room_id in blocked_rooms,
                )
            )
            idx_flat += 1
    store.apply_rooms_snapshot(rooms, "09:00")

    booking = BookingState(
        booking_id="B_TEST",
        guest="Random Guest",
        room_type=booked_type,
        step_free=step_free,
        arrival_min=550,
    )
    store.bookings["B_TEST"] = booking
    constraints = ConstraintsState(blocked_rooms=blocked_rooms)
    rules = RulesConfig()

    assign_actions = plan_assignments(
        store=store,
        constraints=constraints,
        rules=rules,
        now_min=540,
    )
    for action in assign_actions:
        assert action.room is not None
        room = store.rooms[action.room]
        assert room.clean is True
        assert room.occupied_by is None
        assert room.room not in blocked_rooms
        assert ROOM_TYPE_RANK[room.type] >= ROOM_TYPE_RANK[booked_type]
        if step_free:
            assert room.floor == 1
        ok, reasons = validate_room_assignment(
            booking=booking,
            room=room,
            store=store,
            constraints=constraints,
            reason_code=action.reason_code,
        )
        assert ok, f"Invalid assignment emitted: {reasons}"

    clean_actions = plan_cleaning(
        store=store,
        constraints=constraints,
        rules=rules,
        now_min=540,
    )
    for action in clean_actions:
        assert action.room is not None
        room = store.rooms[action.room]
        assert room.occupied_by is None
        assert room.clean is False
        assert room.cleaner_inside is False
        assert room.room not in blocked_rooms
