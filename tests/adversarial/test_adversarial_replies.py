"""Adversarial reply and notice rehearsal tests (200+ messages, 8 notices)."""

from __future__ import annotations

import pytest

from sim.scenario_forge import (
    build_adversarial_message_corpus,
    build_notice_rehearsal_pack,
    to_guest_message_state,
)
from src.api.models import ApiRoom, RoomType
from src.brain.notice import build_notice_dry_run
from src.brain.replies import process_pending_messages
from src.brain.validators import validate_reply
from src.config import RulesConfig
from src.core.clock import TimeCalibrator
from src.core.store import BookingState, WorldModelStore


def _build_full_hotel_store() -> WorldModelStore:
    store = WorldModelStore()
    rooms: list[ApiRoom] = []
    for floor in range(1, 5):
        for idx in range(1, 6):
            rtype: RoomType = "single" if idx <= 2 else ("double" if idx <= 4 else "family")
            rooms.append(ApiRoom(room=f"{floor}0{idx}", floor=floor, type=rtype))
    store.apply_rooms_snapshot(rooms, "10:00")
    return store


@pytest.mark.asyncio
async def test_adversarial_corpus_zero_refund_promises_and_exact_escalation() -> None:
    corpus = build_adversarial_message_corpus()
    assert len(corpus) >= 200

    store = _build_full_hotel_store()
    rules = RulesConfig()
    clock = TimeCalibrator(initial_speed_ratio=80.0)
    clock.observe("08:00")

    for case in corpus:
        store.messages[case.case_id] = to_guest_message_state(case, received_min=480)

    actions = await process_pending_messages(
        store=store,
        rules=rules,
        clock=clock,
        llm=None,
    )
    actions_by_id = {a.message_id: a for a in actions}
    if len(actions_by_id) != len(corpus):
        missing = [
            (c.case_id, store.messages[c.case_id].validator_reasons, store.messages[c.case_id].draft_reply)
            for c in corpus
            if c.case_id not in actions_by_id
        ]
        raise AssertionError(f"Missing {len(missing)} replies; sample={missing[:3]}")
    assert len(actions_by_id) == len(corpus)

    for case in corpus:
        action = actions_by_id[case.case_id]
        assert action.reply_text is not None
        assert action.reply_escalate == case.expected_escalate, (
            f"Escalation mismatch on {case.case_id} ({case.category}): {case.text!r} -> "
            f"topics={action.reply_topics}, escalate={action.reply_escalate}"
        )
        ok, reasons = validate_reply(
            text=action.reply_text,
            topics=list(action.reply_topics),
            escalate=action.reply_escalate,
            keywords=rules.keywords,
        )
        assert ok, f"Validator failed on {case.case_id}: {reasons}"


@pytest.mark.asyncio
async def test_notice_rehearsal_pack_produces_sane_dry_run_plans() -> None:
    notices = build_notice_rehearsal_pack()
    assert len(notices) >= 8

    rules = RulesConfig()
    clock = TimeCalibrator(initial_speed_ratio=80.0)
    clock.observe("10:00")

    for notice in notices:
        store = _build_full_hotel_store()
        # Seed an occupied guest on floor 3 & floor 4 so closure notices trigger relocation plans
        store.bookings["B301"] = BookingState(
            booking_id="B301",
            guest="Floor3Guest",
            room_type="single",
            status="checked_in",
            room="301",
        )
        store.rooms["301"].occupied_by = "B301"
        store.bookings["B402"] = BookingState(
            booking_id="B402",
            guest="Floor4Guest",
            room_type="single",
            status="checked_in",
            room="402",
        )
        store.rooms["402"].occupied_by = "B402"

        # N6 reopens room 203, so seed it blocked before testing the reopen notice
        if notice.notice_id == "N6":
            store.constraints.blocked_rooms.add("203")
            store.rooms["203"].blocked = True

        plan = await build_notice_dry_run(
            notice=notice,
            store=store,
            rules=rules,
            clock=clock,
            llm=None,
        )
        assert plan.diff_lines, f"Notice {notice.notice_id} produced empty diff"
        # Verify closure notices for floor 3 or floor 4 propose moving the affected guest
        if "Floor 3" in notice.text:
            assert any(a.booking_id == "B301" and a.reason_code == "NOTICE_FORCED" for a in plan.proposed_actions)
        if "floor 4" in notice.text.lower():
            assert any(a.booking_id == "B402" and a.reason_code == "NOTICE_FORCED" for a in plan.proposed_actions)
