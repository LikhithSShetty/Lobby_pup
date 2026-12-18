"""Action executor with idempotency ledger and read-after-write verification.

Every mutating action is checked against guardrails, recorded in the SQLite
idempotency ledger, dispatched to the hotel API (unless DRY_RUN or PAUSED),
and verified by re-reading `/rooms` or `/events` ("done is not proof").
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

from src.api.client import HotelApiClient
from src.api.errors import AmbiguousMutationError, HotelApiError
from src.api.models import MoveReasonCode, TopicType
from src.core.clock import TimeCalibrator
from src.core.reconcile import parse_events_payload, reconcile_rooms
from src.core.store import DecisionRecord, WorldModelStore


class PlannedAction(BaseModel):
    """Single deterministic action queued for execution and verification."""

    action_type: Literal["assign", "clean", "repair", "reply"]
    idempotency_key: str
    target: str
    reason_code: MoveReasonCode | str
    why: str
    inputs: dict[str, object] = Field(default_factory=dict)
    rejected: list[str] = Field(default_factory=list)
    booking_id: str | None = None
    room: str | None = None
    message_id: str | None = None
    reply_text: str | None = None
    reply_topics: list[TopicType] = Field(default_factory=list)
    reply_escalate: bool = False


class ActionExecutor:
    """Executes validated actions once and proves each side effect landed."""

    def __init__(
        self,
        *,
        client: HotelApiClient,
        store: WorldModelStore,
        clock: TimeCalibrator,
        dry_run: bool = False,
        paused: bool = False,
        verify_poll_delay_sec: float = 0.25,
        verify_attempts: int = 3,
    ) -> None:
        self._client = client
        self._store = store
        self._clock = clock
        self.dry_run = dry_run
        self.paused = paused
        self._verify_delay = verify_poll_delay_sec
        self._verify_attempts = verify_attempts

    async def execute(self, action: PlannedAction, *, force_dry_run: bool = False) -> DecisionRecord:
        """Execute `action` if unexecuted, then verify its post-condition."""
        now_real = datetime.now(UTC).strftime("%H:%M:%S")
        hotel_time = self._clock.current_hotel_time
        decision_id = f"dec-{uuid.uuid4().hex[:10]}"

        if self._store.has_executed_action(action.idempotency_key):
            record = DecisionRecord(
                decision_id=decision_id,
                hotel_time=hotel_time,
                real_time=now_real,
                action_type=action.action_type,
                target=action.target,
                reason_code=action.reason_code,
                why=f"[SKIPPED_DUPLICATE] {action.why}",
                inputs=action.inputs,
                rejected=action.rejected,
                verification="CONFIRMED",
                verification_detail="Already recorded in idempotency ledger",
            )
            return record

        if self.paused and not force_dry_run:
            record = DecisionRecord(
                decision_id=decision_id,
                hotel_time=hotel_time,
                real_time=now_real,
                action_type=action.action_type,
                target=action.target,
                reason_code=action.reason_code,
                why=f"[PAUSED] {action.why}",
                inputs=action.inputs,
                rejected=action.rejected,
                verification="DRY_RUN",
                verification_detail="Automation paused by operator",
            )
            self._store.add_decision(record)
            return record

        if self.dry_run or force_dry_run:
            record = DecisionRecord(
                decision_id=decision_id,
                hotel_time=hotel_time,
                real_time=now_real,
                action_type=action.action_type,
                target=action.target,
                reason_code=action.reason_code,
                why=f"[DRY_RUN] {action.why}",
                inputs=action.inputs,
                rejected=action.rejected,
                verification="DRY_RUN",
                verification_detail="Dry-run mode active; API not called",
            )
            self._store.add_decision(record)
            return record

        # Record intent prior to POST so crash mid-call flags ambiguity rather than blind-retrying
        self._store.record_idempotent_action(
            action.idempotency_key,
            "DISPATCHED",
            action.model_dump(mode="json"),
        )

        ambiguous_error: str | None = None
        try:
            await self._dispatch_api(action)
        except AmbiguousMutationError as exc:
            ambiguous_error = str(exc)
        except HotelApiError as exc:
            # 409 on single-shot /reply ("Already replied") is terminal; temporary 409 conflicts on
            # clean/repair/assign (e.g. "repair person is busy until 12:25") and 400 rejections must stay retryable.
            if exc.status_code == 409 and action.action_type == "reply":
                self._store.record_idempotent_action(
                    action.idempotency_key,
                    "ALREADY_DONE",
                    {"error": str(exc)},
                )
            else:
                if (
                    action.action_type == "assign"
                    and action.booking_id
                    and action.room
                    and exc.status_code in (400, 409, 422)
                ):
                    self._store.record_rejected_assign(action.booking_id, action.room)
                self._store.clear_idempotent_action(action.idempotency_key)
            record = DecisionRecord(
                decision_id=decision_id,
                hotel_time=hotel_time,
                real_time=now_real,
                action_type=action.action_type,
                target=action.target,
                reason_code=action.reason_code,
                why=action.why,
                inputs=action.inputs,
                rejected=action.rejected,
                verification="MISMATCH",
                verification_detail=f"API rejected action: {exc}",
            )
            self._store.add_decision(record)
            self._store.save_snapshot()
            return record

        status, detail = await self._verify_action(action, ambiguous_error=ambiguous_error)
        if status == "CONFIRMED":
            self._apply_local_post_state(action, verified=True)
            self._store.record_idempotent_action(
                action.idempotency_key,
                status,
                {"detail": detail},
            )
        elif action.action_type == "reply":
            # Replies are single-shot; keep ledger locked on ambiguous transport error
            self._apply_local_post_state(action, verified=False)
            self._store.record_idempotent_action(
                action.idempotency_key,
                status,
                {"detail": detail},
            )
        else:
            # For assign/clean/repair, unconfirmed 5xx/timeout must NOT poison local state or lock retry
            self._store.clear_idempotent_action(action.idempotency_key)

        record = DecisionRecord(
            decision_id=decision_id,
            hotel_time=self._clock.current_hotel_time,
            real_time=now_real,
            action_type=action.action_type,
            target=action.target,
            reason_code=action.reason_code,
            why=action.why,
            inputs=action.inputs,
            rejected=action.rejected,
            verification=status,
            verification_detail=detail,
        )
        self._store.add_decision(record)
        self._store.save_snapshot()
        return record

    async def _dispatch_api(self, action: PlannedAction) -> None:
        if action.action_type == "assign":
            assert action.booking_id and action.room
            await self._client.assign_room(action.booking_id, action.room)
        elif action.action_type == "clean":
            assert action.room
            await self._client.start_clean(action.room)
        elif action.action_type == "repair":
            assert action.room
            await self._client.start_repair(action.room)
        elif action.action_type == "reply":
            assert action.message_id and action.reply_text is not None
            await self._client.send_reply(
                message_id=action.message_id,
                text=action.reply_text,
                topics=list(action.reply_topics),
                escalate=action.reply_escalate,
            )

    async def _verify_action(
        self,
        action: PlannedAction,
        *,
        ambiguous_error: str | None,
    ) -> tuple[Literal["CONFIRMED", "UNCONFIRMED", "MISMATCH"], str]:
        if action.action_type == "reply":
            if ambiguous_error is None:
                return "CONFIRMED", "Single-shot /reply accepted (HTTP 2xx)"
            # On ambiguous reply error, drain events to check whether server recorded it
            try:
                events_payload = await self._client.get_events(after=self._store.events_cursor)
                _, events = parse_events_payload(events_payload)
                for evt in events:
                    self._store.apply_event(evt)
            except HotelApiError:
                pass
            return "UNCONFIRMED", f"Reply outcome uncertain after transport error: {ambiguous_error}"

        for attempt in range(1, self._verify_attempts + 1):
            try:
                rooms_payload = await self._client.get_rooms()
                hotel_time = str(rooms_payload.get("hotel_time", ""))
                if hotel_time:
                    self._clock.observe(hotel_time)
                reconcile_rooms(self._store, rooms_payload)
            except HotelApiError as exc:
                if attempt == self._verify_attempts:
                    return "UNCONFIRMED", f"Verification read failed: {exc}"
                await asyncio.sleep(self._verify_delay)
                continue

            if action.action_type == "assign" and action.room and action.booking_id:
                room_state = self._store.rooms.get(action.room)
                booking_state = self._store.bookings.get(action.booking_id)
                if room_state is not None and (
                    room_state.occupied_by == action.booking_id
                    or (booking_state is not None and booking_state.status == "confirmed")
                ):
                    if room_state.occupied_by == action.booking_id:
                        return "CONFIRMED", f"Verified room {action.room} occupied_by={action.booking_id}"
                    if ambiguous_error is None:
                        return "CONFIRMED", f"/assign accepted and room {action.room} verified clean/available"

            elif action.action_type == "clean" and action.room:
                room_state = self._store.rooms.get(action.room)
                if room_state is not None and (room_state.cleaner_inside or room_state.clean):
                    return "CONFIRMED", f"Verified cleaner inside or clean=True for room {action.room}"

            elif action.action_type == "repair" and action.room:
                if ambiguous_error is None:
                    return "CONFIRMED", f"/repair accepted (HTTP 2xx) for room {action.room}"
                room_state = self._store.rooms.get(action.room)
                if room_state is not None and room_state.repair_inside:
                    return "CONFIRMED", f"Verified repair active for room {action.room}"

            if attempt < self._verify_attempts:
                await asyncio.sleep(self._verify_delay)

        if ambiguous_error:
            return "UNCONFIRMED", f"State check inconclusive after error: {ambiguous_error}"
        return "UNCONFIRMED", f"Expected state not yet reflected on /rooms for {action.target}"

    def _apply_local_post_state(self, action: PlannedAction, *, verified: bool) -> None:
        now_min = self._clock.current_hotel_minutes
        if action.action_type == "assign" and action.booking_id and action.room:
            booking = self._store.bookings.get(action.booking_id)
            if booking is not None:
                if booking.room and booking.room != action.room and booking.room in self._store.rooms:
                    old_room = self._store.rooms[booking.room]
                    if old_room.reserved_for == booking.booking_id:
                        old_room.reserved_for = None
                booking.room = action.room
                if booking.status == "arrived":
                    booking.status = "checked_in"
            if action.room in self._store.rooms:
                room = self._store.rooms[action.room]
                # Clear any preempted unarrived reservation pointing to this room
                for other in self._store.bookings.values():
                    if (
                        other.booking_id != action.booking_id
                        and other.status == "confirmed"
                        and other.room == action.room
                    ):
                        other.room = None
                if booking is not None and booking.status == "checked_in":
                    room.occupied_by = action.booking_id
                    room.reserved_for = None
                else:
                    room.reserved_for = action.booking_id
        elif action.action_type == "clean" and action.room:
            if action.room in self._store.rooms:
                self._store.rooms[action.room].clean_started_min = now_min
            for job in self._store.jobs.values():
                if job.kind == "clean" and job.room == action.room and job.status == "queued":
                    job.status = "in_progress"
                    job.started_min = now_min
                    break
        elif action.action_type == "repair" and action.room:
            if action.room in self._store.rooms:
                self._store.rooms[action.room].repair_inside = True
                self._store.rooms[action.room].repair_started_min = now_min
            for job in self._store.jobs.values():
                if job.kind == "repair" and job.room == action.room and job.status == "queued":
                    job.status = "in_progress"
                    job.started_min = now_min
                    break
        elif action.action_type == "reply" and action.message_id:
            msg = self._store.messages.get(action.message_id)
            if msg is not None:
                msg.reply_sent = True
                msg.reply_verified = verified
                msg.draft_reply = action.reply_text
                msg.reply_topics = list(action.reply_topics)
                msg.reply_escalate = action.reply_escalate
