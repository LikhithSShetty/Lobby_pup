"""Mutable operational constraint state applied across all deterministic planners."""

from __future__ import annotations

from pydantic import BaseModel, Field

from src.api.models import ConstraintDelta, ForcedMove


class ConstraintsState(BaseModel):
    """Live operational constraints updated by mid-day notices and operator overrides."""

    blocked_rooms: set[str] = Field(default_factory=set)
    blocked_floors: set[int] = Field(default_factory=set)
    clean_required_rooms: set[str] = Field(default_factory=set)
    cleaner_capacity: int = 2
    repairer_capacity: int = 1
    forced_moves: list[ForcedMove] = Field(default_factory=list)
    extra_rules: list[str] = Field(default_factory=list)
    active_notice_deadline_min: int | None = None
    active_notice_text: str | None = None

    def is_room_blocked(self, room: str, floor: int) -> bool:
        """Return True if either the specific room or its floor is currently closed to guests."""
        return room in self.blocked_rooms or floor in self.blocked_floors

    def is_clean_allowed(self, room: str, floor: int) -> bool:
        """Return True if cleaners may enter `room` (allowed for empty-and-clean inspection blocks)."""
        if floor in self.blocked_floors:
            return False
        if room in self.blocked_rooms:
            return room in self.clean_required_rooms
        return True

    def apply_delta(
        self,
        delta: ConstraintDelta,
        *,
        deadline_min: int | None = None,
        notice_text: str | None = None,
    ) -> tuple[ConstraintsState, list[str]]:
        """Return a new `ConstraintsState` with `delta` applied and a human-readable diff."""
        updated = self.model_copy(deep=True)
        diffs: list[str] = []

        lowered_notice = (notice_text or "").lower()
        requires_clean = any(
            kw in lowered_notice for kw in ("clean", "inspection", "inspector", "empty and clean")
        )

        for room in delta.blocked_rooms:
            if room not in updated.blocked_rooms:
                updated.blocked_rooms.add(room)
                diffs.append(f"Block room {room}")
            if requires_clean and room not in updated.clean_required_rooms:
                updated.clean_required_rooms.add(room)

        for room in delta.unblocked_rooms:
            if room in updated.blocked_rooms:
                updated.blocked_rooms.remove(room)
                diffs.append(f"Unblock room {room}")
            updated.clean_required_rooms.discard(room)

        for floor in delta.blocked_floors:
            if floor not in updated.blocked_floors:
                updated.blocked_floors.add(floor)
                diffs.append(f"Close floor {floor}")

        if delta.cleaner_capacity is not None and delta.cleaner_capacity != updated.cleaner_capacity:
            diffs.append(f"Cleaner capacity: {updated.cleaner_capacity} -> {delta.cleaner_capacity}")
            updated.cleaner_capacity = max(0, delta.cleaner_capacity)

        if (
            delta.repairer_capacity is not None
            and delta.repairer_capacity != updated.repairer_capacity
        ):
            diffs.append(
                f"Repairer capacity: {updated.repairer_capacity} -> {delta.repairer_capacity}"
            )
            updated.repairer_capacity = max(0, delta.repairer_capacity)

        if delta.forced_moves:
            updated.forced_moves.extend(delta.forced_moves)
            for move in delta.forced_moves:
                diffs.append(
                    f"Forced move: booking={move.booking_id or '?'} "
                    f"{move.from_room or '?'} -> {move.to_room or '?'} ({move.reason})"
                )

        for rule in delta.new_rules:
            if rule not in updated.extra_rules:
                updated.extra_rules.append(rule)
                diffs.append(f"New rule: {rule}")

        if deadline_min is not None:
            updated.active_notice_deadline_min = deadline_min
        if notice_text is not None:
            updated.active_notice_text = notice_text

        return updated, diffs
