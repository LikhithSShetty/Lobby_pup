"""Mid-day notice engine: delta extraction, dry-run planning, and approval workflow."""

from __future__ import annotations

import contextlib

from pydantic import BaseModel, Field

from src.api.models import ConstraintDelta
from src.brain.assign import plan_assignments
from src.brain.clean import plan_cleaning
from src.brain.repair import plan_repairs
from src.config import RulesConfig
from src.core.clock import TimeCalibrator, parse_hotel_minutes
from src.core.constraints import ConstraintsState
from src.core.store import NoticeRecord, WorldModelStore
from src.exec.executor import PlannedAction
from src.nlu.llm import LlmClient
from src.nlu.parse_notice import parse_notice_delta


class NoticeDryRunPlan(BaseModel):
    """Preview of constraint changes and resulting actions before operator approval."""

    notice_id: str
    notice_text: str
    deadline_min: int
    delta: ConstraintDelta
    diff_lines: list[str] = Field(default_factory=list)
    proposed_actions: list[PlannedAction] = Field(default_factory=list)
    next_constraints: ConstraintsState


async def build_notice_dry_run(
    *,
    notice: NoticeRecord,
    store: WorldModelStore,
    rules: RulesConfig,
    clock: TimeCalibrator,
    llm: LlmClient | None,
) -> NoticeDryRunPlan:
    """Parse `notice`, simulate updated constraints, and generate a dry-run action plan."""
    remaining_real = clock.real_seconds_until(notice.deadline_min)
    delta = await parse_notice_delta(
        notice.text,
        llm=llm,
        all_rooms=sorted(store.rooms.keys()),
        timeout_budget_sec=max(1.0, min(3.5, remaining_real * 0.25)) if remaining_real > 0 else 2.5,
    )

    deadline_min = notice.deadline_min
    if delta.deadline_hotel_time:
        with contextlib.suppress(ValueError):
            deadline_min = parse_hotel_minutes(delta.deadline_hotel_time)

    next_constraints, diff_lines = store.constraints.apply_delta(
        delta,
        deadline_min=deadline_min,
        notice_text=notice.text,
    )

    now_min = clock.current_hotel_minutes
    proposed: list[PlannedAction] = []
    proposed.extend(
        plan_assignments(
            store=store,
            constraints=next_constraints,
            rules=rules,
            now_min=now_min,
        )
    )
    proposed.extend(
        plan_cleaning(
            store=store,
            constraints=next_constraints,
            rules=rules,
            now_min=now_min,
        )
    )
    proposed.extend(
        plan_repairs(
            store=store,
            constraints=next_constraints,
            rules=rules,
        )
    )

    notice.summary = delta.summary
    notice.unsure_about = list(delta.unsure_about)
    notice.diff_lines = list(diff_lines)
    notice.deadline_min = deadline_min

    return NoticeDryRunPlan(
        notice_id=notice.notice_id,
        notice_text=notice.text,
        deadline_min=deadline_min,
        delta=delta,
        diff_lines=diff_lines,
        proposed_actions=proposed,
        next_constraints=next_constraints,
    )


def should_auto_execute_notice(
    *,
    notice: NoticeRecord,
    plan: NoticeDryRunPlan,
    clock: TimeCalibrator,
    rules: RulesConfig,
) -> bool:
    """Return True if remaining time dropped inside the auto-execution safety margin."""
    if notice.status != "pending":
        return False
    total_hotel_window = max(1, notice.deadline_min - notice.received_min)
    total_real_window = clock.hotel_minutes_to_real_seconds(float(total_hotel_window))
    remaining_real = clock.real_seconds_until(notice.deadline_min)
    # High-confidence unambiguous notices auto-execute after a brief 50% margin so rooms are vacated before filling up
    margin_ratio = (
        max(0.65, rules.horizons.notice_auto_exec_margin_ratio)
        if (plan.delta.confidence >= 0.8 and not plan.delta.unsure_about)
        else rules.horizons.notice_auto_exec_margin_ratio
    )
    margin_real = max(3.0, total_real_window * margin_ratio)
    return remaining_real <= margin_real
