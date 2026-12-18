"""Operational health and SLA compliance metrics across core hotel workflows."""

from __future__ import annotations

from pydantic import BaseModel

from src.api.models import ROOM_TYPE_RANK
from src.core.store import WorldModelStore


class OpsHealthBreakdown(BaseModel):
    """Operational SLA compliance breakdown (0-100 scale)."""

    arrivals_score: float
    comments_score: float
    cleaning_score: float
    messages_repairs_score: float
    notice_score: float
    total_score: float
    notes: list[str]


def compute_ops_health(store: WorldModelStore) -> OpsHealthBreakdown:
    """Compute operational SLA compliance across check-ins, preferences, cleaning, comms, and incidents."""
    notes: list[str] = []

    relevant_bookings = [
        b for b in store.bookings.values() if b.status in ("arrived", "checked_in", "checked_out")
    ]
    if not relevant_bookings:
        arrivals_score = 30.0
    else:
        matched_ok = 0
        for b in relevant_bookings:
            if b.room and b.room in store.rooms:
                r = store.rooms[b.room]
                type_ok = ROOM_TYPE_RANK[r.type] >= ROOM_TYPE_RANK[b.room_type]
                step_ok = (not b.step_free) or (r.floor == 1)
                if type_ok and step_ok:
                    matched_ok += 1
        arrivals_score = round(30.0 * (matched_ok / len(relevant_bookings)), 2)

    comment_bookings = [
        b
        for b in relevant_bookings
        if b.comment_constraints is not None and b.comment_constraints.affects_room
    ]
    if not comment_bookings:
        comments_score = 15.0
    else:
        satisfied = 0
        for b in comment_bookings:
            if not b.room or b.room not in store.rooms:
                continue
            r = store.rooms[b.room]
            cc = b.comment_constraints
            assert cc is not None
            ok = True
            if cc.floor_min is not None and r.floor < cc.floor_min:
                ok = False
            if cc.floor_max is not None and r.floor > cc.floor_max:
                ok = False
            if r.room in cc.avoid_rooms:
                ok = False
            if cc.step_free and r.floor != 1:
                ok = False
            if ok:
                satisfied += 1
        comments_score = round(15.0 * (satisfied / len(comment_bookings)), 2)

    clean_jobs = [j for j in store.jobs.values() if j.kind == "clean"]
    if not clean_jobs:
        cleaning_score = 10.0
    else:
        on_time = sum(
            1
            for j in clean_jobs
            if j.status == "completed" and j.finished_min is not None and j.finished_min <= j.deadline_min
        )
        cleaning_score = round(10.0 * (on_time / len(clean_jobs)), 2)

    msgs = list(store.messages.values())
    repairs = [j for j in store.jobs.values() if j.kind == "repair"]
    total_mr = len(msgs) + len(repairs)
    if total_mr == 0:
        messages_repairs_score = 20.0
    else:
        msg_ok = sum(1 for m in msgs if m.reply_sent and (m.validator_passed is True))
        rep_ok = sum(
            1
            for j in repairs
            if j.status == "completed" and j.finished_min is not None and j.finished_min <= j.deadline_min
        )
        messages_repairs_score = round(20.0 * ((msg_ok + rep_ok) / total_mr), 2)

    notices = list(store.notices.values())
    if not notices:
        notice_score = 25.0
        notes.append("No active operational incident notices.")
    else:
        handled = sum(1 for n in notices if n.status in ("approved", "auto_executed"))
        notice_score = round(25.0 * (handled / len(notices)), 2)

    total = round(
        arrivals_score + comments_score + cleaning_score + messages_repairs_score + notice_score,
        2,
    )
    return OpsHealthBreakdown(
        arrivals_score=arrivals_score,
        comments_score=comments_score,
        cleaning_score=cleaning_score,
        messages_repairs_score=messages_repairs_score,
        notice_score=notice_score,
        total_score=total,
        notes=notes,
    )
