"""Earliest-Deadline-First repair scheduler prioritizing safety-tagged issues."""

from __future__ import annotations

from src.brain.validators import validate_repair_dispatch
from src.config import RulesConfig
from src.core.clock import format_hotel_minutes
from src.core.constraints import ConstraintsState
from src.core.store import JobState, WorldModelStore
from src.exec.executor import PlannedAction


def plan_repairs(
    *,
    store: WorldModelStore,
    constraints: ConstraintsState,
    rules: RulesConfig,
) -> list[PlannedAction]:
    """Dispatch the repairer to the highest-priority queued repair job."""
    del rules  # Reserved for future repair duration/horizon tuning
    active_repairers = store.active_repairers_busy()
    if active_repairers >= constraints.repairer_capacity:
        return []

    queued: list[JobState] = [
        job
        for job in store.jobs.values()
        if job.kind == "repair" and job.status == "queued"
    ]
    if not queued:
        return []

    # Safety-related repairs come strictly first, then earliest deadline
    queued.sort(key=lambda j: (0 if j.safety_priority else 1, j.deadline_min, j.room))

    for job in queued:
        room = store.rooms.get(job.room)
        if room is None:
            continue
        ok, _ = validate_repair_dispatch(
            room=room,
            constraints=constraints,
            active_repairers=active_repairers,
        )
        if not ok:
            continue
        return [
            PlannedAction(
                action_type="repair",
                idempotency_key=f"repair:{job.job_id}",
                target=room.room,
                reason_code="REPAIR_SAFETY" if job.safety_priority else "REPAIR_EDF",
                why=(
                    f"Dispatch repairer to room {room.room} "
                    f"({'SAFETY' if job.safety_priority else 'EDF'} deadline={format_hotel_minutes(job.deadline_min)})"
                ),
                inputs={
                    "job_id": job.job_id,
                    "room": room.room,
                    "safety_priority": job.safety_priority,
                    "deadline_min": job.deadline_min,
                },
                room=room.room,
            )
        ]

    return []
