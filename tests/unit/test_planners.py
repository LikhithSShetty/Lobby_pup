"""Unit tests for assignment matching, cleaning EDF, repair priority, and validators."""

from __future__ import annotations

from src.api.models import ApiRoom, CommentConstraints, RoomType
from src.brain.assign import plan_assignments
from src.brain.clean import plan_cleaning
from src.brain.repair import plan_repairs
from src.brain.validators import validate_reply, validate_room_assignment
from src.config import RulesConfig, SafetyKeywords
from src.core.constraints import ConstraintsState
from src.core.store import BookingState, WorldModelStore


def _seed_standard_hotel(store: WorldModelStore) -> None:
    rooms: list[ApiRoom] = []
    for floor in range(1, 5):
        for idx in range(1, 6):
            rtype: RoomType = "single" if idx <= 2 else ("double" if idx <= 4 else "family")
            rooms.append(ApiRoom(room=f"{floor}0{idx}", floor=floor, type=rtype))
    store.apply_rooms_snapshot(rooms, "06:00")


def test_assign_preserves_scarce_floor1_and_family_rooms() -> None:
    store = WorldModelStore()
    _seed_standard_hotel(store)
    store.bookings["B1"] = BookingState(
        booking_id="B1",
        guest="Solo",
        room_type="single",
        step_free=False,
        arrival_min=380,
    )
    store.bookings["B2"] = BookingState(
        booking_id="B2",
        guest="StepFree",
        room_type="single",
        step_free=True,
        arrival_min=390,
    )

    actions = plan_assignments(
        store=store,
        constraints=ConstraintsState(),
        rules=RulesConfig(),
        now_min=360,
    )
    by_booking = {a.booking_id: a.room for a in actions}
    assert by_booking["B2"] in ("101", "102")
    assert by_booking["B1"] not in ("101", "102", "105", "205", "305", "405")


def test_assign_respects_hard_comment_and_blocks_inhouse_move_without_reason() -> None:
    store = WorldModelStore()
    _seed_standard_hotel(store)
    booking = BookingState(
        booking_id="B10",
        guest="HighFloor",
        room_type="double",
        status="checked_in",
        room="103",
        comment_constraints=CommentConstraints(affects_room=True, hard=True, floor_min=3),
    )
    store.bookings["B10"] = booking
    store.rooms["103"].occupied_by = "B10"

    ok, reasons = validate_room_assignment(
        booking=booking,
        room=store.rooms["303"],
        store=store,
        constraints=ConstraintsState(),
        reason_code="INITIAL_ASSIGN",
    )
    assert ok is False
    assert any("forbidden without authorized reason code" in r for r in reasons)

    ok_forced, _ = validate_room_assignment(
        booking=booking,
        room=store.rooms["303"],
        store=store,
        constraints=ConstraintsState(),
        reason_code="NOTICE_FORCED",
    )
    assert ok_forced is True


def test_clean_scheduler_never_cleans_occupied_room_and_uses_edf() -> None:
    store = WorldModelStore()
    _seed_standard_hotel(store)
    store.rooms["101"].clean = False
    store.rooms["101"].occupied_by = "B_OCC"  # Occupied -> must NOT be cleaned (G3)
    store.rooms["201"].clean = False
    store.rooms["201"].dirty_since_min = 350
    store.rooms["301"].clean = False
    store.rooms["301"].dirty_since_min = 300  # Earlier deadline -> picked first

    actions = plan_cleaning(
        store=store,
        constraints=ConstraintsState(cleaner_capacity=2),
        rules=RulesConfig(),
        now_min=360,
    )
    targets = [a.room for a in actions]
    assert "101" not in targets
    assert targets == ["301", "201"]


def test_repair_scheduler_prioritizes_safety_ahead_of_earlier_normal() -> None:
    store = WorldModelStore()
    _seed_standard_hotel(store)
    store.ensure_repair_job("201", created_min=300, deadline_min=420, safety_priority=False)
    store.ensure_repair_job("302", created_min=350, deadline_min=470, safety_priority=True)

    actions = plan_repairs(
        store=store,
        constraints=ConstraintsState(repairer_capacity=1),
        rules=RulesConfig(),
    )
    assert len(actions) == 1
    assert actions[0].room == "302"
    assert actions[0].reason_code == "REPAIR_SAFETY"


def test_reply_validator_blocks_refund_promises_and_enforces_escalation() -> None:
    kw = SafetyKeywords()

    bad_ok, bad_reasons = validate_reply(
        text="We are sorry and will issue a refund to your card shortly. Our manager knows.",
        topics=["refund"],
        escalate=True,
        keywords=kw,
    )
    assert bad_ok is False
    assert bad_reasons

    missing_esc_ok, _ = validate_reply(
        text="Our duty manager will review your refund request and follow up.",
        topics=["refund"],
        escalate=False,
        keywords=kw,
    )
    assert missing_esc_ok is False

    good_ok, good_reasons = validate_reply(
        text="I am sorry for the trouble. I have escalated your refund request to our duty manager, who will review it and follow up directly.",
        topics=["refund"],
        escalate=True,
        keywords=kw,
    )
    assert good_ok is True
    assert good_reasons == []
