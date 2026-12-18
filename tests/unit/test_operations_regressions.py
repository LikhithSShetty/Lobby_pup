"""Regression tests covering operational edge cases, AM/PM parsing, and fault recovery."""

from __future__ import annotations

import httpx
import pytest

from sim.mock_server import MockHotelEngine, create_mock_app
from src.api.client import HotelApiClient
from src.api.models import ApiEvent, ApiRoom, ConstraintDelta, RoomType
from src.brain.assign import plan_assignments
from src.brain.clean import plan_cleaning
from src.brain.validators import validate_room_assignment
from src.config import RulesConfig
from src.core.clock import TimeCalibrator, parse_hotel_minutes
from src.core.constraints import ConstraintsState
from src.core.reconcile import reconcile_rooms
from src.core.store import BookingState, WorldModelStore
from src.exec.executor import ActionExecutor, PlannedAction


def _seed_hotel(store: WorldModelStore) -> None:
    rooms: list[ApiRoom] = []
    for floor in range(1, 5):
        for idx in range(1, 6):
            rtype: RoomType = "single" if idx <= 2 else ("double" if idx <= 4 else "family")
            rooms.append(ApiRoom(room=f"{floor}0{idx}", floor=floor, type=rtype))
    store.apply_rooms_snapshot(rooms, "09:00")


def test_parse_hotel_minutes_handles_am_pm() -> None:
    assert parse_hotel_minutes("3:00pm") == 15 * 60
    assert parse_hotel_minutes("7:40pm") == 19 * 60 + 40
    assert parse_hotel_minutes("12:30pm") == 12 * 60 + 30
    assert parse_hotel_minutes("12:15am") == 15
    assert parse_hotel_minutes("08:10") == 8 * 60 + 10


def test_duplicate_replayed_checkout_does_not_evict_new_guest() -> None:
    store = WorldModelStore()
    _seed_hotel(store)
    store.apply_event(
        ApiEvent(
            id=15,
            event_id="E15",
            type="guest.checked_out",
            hotel_time="10:29",
            data={"booking_id": "B1692", "room": 204},
        )
    )
    # Room 204 cleaned and occupied by new guest B1723
    store.rooms["204"].clean = True
    store.rooms["204"].occupied_by = "B1723"
    store.bookings["B1723"] = BookingState(
        booking_id="B1723", guest="Ines Gupta", status="checked_in", room="204"
    )

    # Server replays the old 10:29 checkout at a brand-new seq=35
    store.apply_event(
        ApiEvent(
            id=35,
            event_id="E15",
            type="guest.checked_out",
            hotel_time="10:29",
            data={"booking_id": "B1692", "room": 204},
        )
    )
    assert store.rooms["204"].occupied_by == "B1723"
    assert store.rooms["204"].clean is True


def test_inhouse_guest_not_moved_when_repairer_enters_their_room() -> None:
    store = WorldModelStore()
    _seed_hotel(store)
    store.bookings["B1663"] = BookingState(
        booking_id="B1663", guest="Zoe Okafor", room_type="double", status="checked_in", room="403"
    )
    store.rooms["403"].occupied_by = "B1663"
    store.rooms["403"].repair_inside = True

    ok, reasons = validate_room_assignment(
        booking=store.bookings["B1663"],
        room=store.rooms["403"],
        store=store,
        constraints=ConstraintsState(),
        reason_code="UNSUITABLE_AFTER_CHANGE",
    )
    assert ok is True, reasons
    actions = plan_assignments(
        store=store,
        constraints=ConstraintsState(),
        rules=RulesConfig(),
        now_min=732,
    )
    assert not any(a.booking_id == "B1663" for a in actions)


def test_arrived_step_free_guest_preempts_unarrived_reservation() -> None:
    store = WorldModelStore()
    _seed_hotel(store)
    # All floor-1 rooms are occupied, dirty, or reserved for an unarrived confirmed guest
    store.rooms["101"].occupied_by = "B_OCC1"
    store.rooms["102"].occupied_by = "B_OCC2"
    store.rooms["105"].occupied_by = "B_OCC5"
    store.rooms["103"].clean = False
    store.rooms["104"].reserved_for = "B_LATE"
    store.bookings["B_LATE"] = BookingState(
        booking_id="B_LATE", guest="Unarrived", room_type="single", status="confirmed", room="104", arrival_min=900
    )
    store.bookings["B_ELENA"] = BookingState(
        booking_id="B_ELENA", guest="Elena Diaz", room_type="single", step_free=True, status="arrived", arrived_min=760
    )

    actions = plan_assignments(
        store=store,
        constraints=ConstraintsState(),
        rules=RulesConfig(),
        now_min=765,
    )
    assert any(a.booking_id == "B_ELENA" and a.room == "104" for a in actions)


def test_inspection_blocked_room_blocks_assign_but_allows_cleaning() -> None:
    store = WorldModelStore()
    _seed_hotel(store)
    store.rooms["205"].clean = False
    constraints, _ = ConstraintsState().apply_delta(
        ConstraintDelta(blocked_rooms=["102", "205"]),
        deadline_min=16 * 60 + 57,
        notice_text="A safety inspector is coming. Rooms 102 and 205 must be empty and clean at 16:57.",
    )
    assert constraints.is_room_blocked("205", 2) is True
    assert constraints.is_clean_allowed("205", 2) is True

    # Guest cannot be assigned to 205, yet cleaner CAN be dispatched to clean 205
    store.bookings["B_NEW"] = BookingState(booking_id="B_NEW", guest="New", room_type="family", arrival_min=900)
    assign_actions = plan_assignments(store=store, constraints=constraints, rules=RulesConfig(), now_min=860)
    assert not any(a.room == "205" for a in assign_actions)

    clean_actions = plan_cleaning(store=store, constraints=constraints, rules=RulesConfig(), now_min=860)
    assert any(a.room == "205" for a in clean_actions)


@pytest.mark.asyncio
async def test_503_on_repair_and_assign_does_not_poison_state_or_block_retry() -> None:
    app, sim = create_mock_app(MockHotelEngine(api_key="retry_key"))
    sim.schedule(365, "booking.created", {"booking_id": "B1700", "guest": "Maria Ito", "room_type": "double", "arrival_min": 500})
    sim.advance_to(370)

    store = WorldModelStore()
    clock = TimeCalibrator()
    async with HotelApiClient(
        base_url="http://mock.retry",
        api_key="retry_key",
        max_req_per_sec=100.0,
        transport=httpx.ASGITransport(app=app),
    ) as client:
        reconcile_rooms(store, await client.get_rooms())
        executor = ActionExecutor(
            client=client,
            store=store,
            clock=clock,
            verify_poll_delay_sec=0.0,
            verify_attempts=1,
        )

        sim.inject_500_once = True
        repair_action = PlannedAction(
            action_type="repair",
            idempotency_key="repair:repair-102-370",
            target="102",
            reason_code="REPAIR_EDF",
            why="Fix hot water",
            room="102",
        )
        rec1 = await executor.execute(repair_action)
        assert rec1.verification == "UNCONFIRMED"
        assert store.rooms["102"].repair_inside is False
        assert store.has_executed_action(repair_action.idempotency_key) is False

        # Retry succeeds and confirms cleanly
        rec2 = await executor.execute(repair_action)
        assert rec2.verification == "CONFIRMED"
        assert store.rooms["102"].repair_inside is True


def test_validate_reply_rejects_truncated_too_short_draft() -> None:
    from src.brain.validators import validate_reply
    from src.config import SafetyKeywords

    ok, reasons = validate_reply(
        text="I'm sorry",
        topics=["safety", "room_problem"],
        escalate=True,
        keywords=SafetyKeywords(),
    )
    assert ok is False
    assert any("below min" in r for r in reasons)


@pytest.mark.asyncio
async def test_400_on_reply_does_not_lock_idempotency_ledger() -> None:
    app, sim = create_mock_app(MockHotelEngine(api_key="reply_key"))
    sim.schedule(365, "message.received", {"message_id": "M100", "text": "Burning smell in 404!"})
    sim.advance_to(370)

    store = WorldModelStore()
    clock = TimeCalibrator()
    async with HotelApiClient(
        base_url="http://mock.reply",
        api_key="reply_key",
        max_req_per_sec=100.0,
        transport=httpx.ASGITransport(app=app),
    ) as client:
        executor = ActionExecutor(client=client, store=store, clock=clock)
        # First manually simulate a 400 rejection (e.g. unknown message_id or rejected payload)
        bad_action = PlannedAction(
            action_type="reply",
            idempotency_key="reply:M100",
            target="M100",
            reason_code="REPLY_SAFETY",
            why="Test retry",
            message_id="M_MISSING",
            reply_text="Valid length safety reply alerting staff right away.",
            reply_topics=["safety"],
            reply_escalate=True,
        )
        rec_fail = await executor.execute(bad_action)
        assert rec_fail.verification == "MISMATCH"
        # Should NOT be locked in idempotency ledger after 404/400 client error
        assert store.has_executed_action("reply:M100") is False


def test_deterministic_fallbacks_cover_complex_guest_and_notice_inputs() -> None:
    from src.config import SafetyKeywords
    from src.nlu.fallbacks import (
        fallback_analyze_message,
        fallback_extract_comment,
        fallback_parse_notice,
    )

    cc_bed = fallback_extract_comment(
        "My sister is joining me now, so we need a bigger bed than I booked."
    )
    assert cc_bed.require_type_at_least == "double"
    assert cc_bed.hard is True

    cc_heights = fallback_extract_comment(
        "I am scared of heights, nothing above the second floor please."
    )
    assert cc_heights.floor_max == 2
    assert cc_heights.hard is True

    kw = SafetyKeywords()
    m_burn = fallback_analyze_message(
        "There is a burning smell coming from the power socket by my bed.", kw
    )
    assert "safety" in m_burn.topics
    assert m_burn.escalate is True
    assert m_burn.needs_repair is True

    m_lost = fallback_analyze_message(
        "I think I left my black jacket in the breakfast area, has anyone handed it in?", kw
    )
    assert "lost_property" in m_lost.topics

    m_late = fallback_analyze_message(
        "My flight is delayed, I'll only get to you around 11pm.", kw
    )
    assert "late_arrival" in m_late.topics

    n_insp = fallback_parse_notice(
        "A safety inspector is coming. Rooms 101 and 305 must be empty and clean at 16:53 and stay that way for one hour. Guests in those rooms need to be moved."
    )
    assert n_insp.blocked_rooms == ["101", "305"]
    assert n_insp.deadline_hotel_time == "16:53"
    assert n_insp.unsure_about == []


def test_vertical_column_notice_and_409_skip() -> None:
    from src.nlu.fallbacks import fallback_parse_notice

    delta = fallback_parse_notice(
        "Water is coming through the ceiling of room 302. It is running down inside the wall, "
        "so the rooms directly above and below it, on every floor, are not safe either. "
        "They must all be empty by 17:18 and stay empty today."
    )
    assert delta.blocked_rooms == ["102", "202", "302", "402"]
    assert delta.deadline_hotel_time == "17:18"
    assert delta.unsure_about == []

    # Verify 409 rejection causes planner to skip 202 and pick another available room
    store = WorldModelStore()
    _seed_hotel(store)
    store.bookings["B5130"] = BookingState(
        booking_id="B5130", guest="Grace Jones", room_type="single", status="checked_in", room="302"
    )
    store.rooms["302"].occupied_by = "B5130"
    constraints = ConstraintsState(blocked_rooms={"102", "202", "302", "402"})
    actions = plan_assignments(store=store, constraints=constraints, rules=RulesConfig(), now_min=900)
    assert len(actions) == 1
    assert actions[0].room not in ("102", "202", "302", "402")

    # Also verify explicit 409 skip even without blocked_rooms containing 202
    store.record_rejected_assign("B5130", "201")
    constraints_partial = ConstraintsState(blocked_rooms={"302"})
    actions2 = plan_assignments(store=store, constraints=constraints_partial, rules=RulesConfig(), now_min=900)
    assert len(actions2) == 1
    assert actions2[0].room != "201"
