"""Live Night Manager orchestrator loop connecting API, planners, NLU, and UI."""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from src.api.client import HotelApiClient
from src.api.errors import HotelApiError
from src.api.models import MoveReasonCode
from src.brain.assign import plan_assignments
from src.brain.clean import plan_cleaning
from src.brain.notice import NoticeDryRunPlan, build_notice_dry_run, should_auto_execute_notice
from src.brain.repair import plan_repairs
from src.brain.replies import process_pending_messages
from src.brain.validators import (
    validate_clean_dispatch,
    validate_repair_dispatch,
    validate_reply,
    validate_room_assignment,
)
from src.config import RulesConfig, Settings, load_rules
from src.core.clock import TimeCalibrator, format_hotel_minutes
from src.core.reconcile import (
    parse_bookings_payload,
    parse_events_payload,
    reconcile_rooms,
)
from src.core.store import DecisionRecord, WorldModelStore
from src.exec.executor import ActionExecutor, PlannedAction
from src.nlu.extract_comment import extract_comment_constraints
from src.nlu.llm import LlmClient
from src.review.ops_health import compute_ops_health


class NightManagerEngine:
    """Coordinates polling, NLU extraction, deterministic planning, execution, and UI state."""

    def __init__(
        self,
        *,
        settings: Settings,
        client: HotelApiClient,
        store: WorldModelStore,
        llm: LlmClient | None = None,
        rules_path: Path = Path("rules.yaml"),
    ) -> None:
        self.settings = settings
        self.client = client
        self.store = store
        self.llm = llm
        self._rules_path = rules_path
        self._rules_mtime: float = 0.0
        self.rules: RulesConfig = load_rules(rules_path)
        self.clock = TimeCalibrator(initial_speed_ratio=80.0)

        initial_dry = settings.night_manager_dry_run or (self.rules.default_mode == "DRY_RUN")
        self.executor = ActionExecutor(
            client=client,
            store=store,
            clock=self.clock,
            dry_run=initial_dry,
            paused=False,
        )

        self.start_wall = time.monotonic()
        self.last_events_poll = 0.0
        self.last_rooms_poll = 0.0
        self.last_bookings_hotel_min: int = -999
        self.api_error_banner: str | None = None
        self.day_finished: bool = False
        self.has_seen_active_day: bool = False
        self.pending_notice_plans: dict[str, NoticeDryRunPlan] = {}
        self._subscribers: set[asyncio.Queue[dict[str, object]]] = set()
        self._running = False

    @property
    def mode_label(self) -> Literal["LIVE", "DRY_RUN", "PAUSED"]:
        """Current operator automation mode."""
        if self.executor.paused:
            return "PAUSED"
        if self.executor.dry_run:
            return "DRY_RUN"
        return "LIVE"

    def set_mode(self, mode: Literal["LIVE", "DRY_RUN", "PAUSED"]) -> None:
        """Switch automation mode immediately."""
        if mode == "PAUSED":
            self.executor.paused = True
        elif mode == "DRY_RUN":
            self.executor.paused = False
            self.executor.dry_run = True
        else:
            self.executor.paused = False
            self.executor.dry_run = False

    def subscribe(self) -> asyncio.Queue[dict[str, object]]:
        """Register an SSE subscriber queue for dashboard updates."""
        q: asyncio.Queue[dict[str, object]] = asyncio.Queue(maxsize=16)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, object]]) -> None:
        """Remove an SSE subscriber queue."""
        self._subscribers.discard(q)

    def _broadcast_snapshot(self) -> None:
        if not self._subscribers:
            return
        snap = self.build_dashboard_snapshot()
        for q in list(self._subscribers):
            if q.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    q.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait(snap)

    def _maybe_reload_rules(self) -> None:
        if not self._rules_path.exists():
            return
        mtime = self._rules_path.stat().st_mtime
        if mtime > self._rules_mtime:
            self._rules_mtime = mtime
            self.rules = load_rules(self._rules_path)

    async def step_once(self, *, force_poll: bool = False) -> None:
        """Run one deterministic poll-plan-execute-verify cycle."""
        self._maybe_reload_rules()
        now_wall = time.monotonic()

        # 1. Poll `/rooms` on cadence (if day finished after active run, stay quiet unless restarted)
        if self.day_finished:
            self._broadcast_snapshot()
            return

        # Gate on `/status` until an active unfinished hotel day is confirmed
        if not self.has_seen_active_day:
            try:
                status_payload = await self.client.get_status()
                if status_payload.get("finished") is True:
                    self.api_error_banner = "Waiting for Final Run to start on Azzurro..."
                    self._broadcast_snapshot()
                    return
                self.has_seen_active_day = True
            except HotelApiError as exc:
                if exc.status_code in (409, 410):
                    self.api_error_banner = "Waiting for Final Run to start on Azzurro..."
                    self._broadcast_snapshot()
                    return
                self.api_error_banner = str(exc)

        if (
            force_poll
            or now_wall - self.last_rooms_poll >= self.rules.polling.rooms_poll_real_sec
            or not self.store.rooms
        ):
            try:
                rooms_payload = await self.client.get_rooms()
                self.has_seen_active_day = True
                ht = str(rooms_payload.get("hotel_time", ""))
                if ht:
                    self.clock.observe(ht)
                reconcile_rooms(self.store, rooms_payload)
                self.last_rooms_poll = now_wall
                self.api_error_banner = None
            except HotelApiError as exc:
                if exc.status_code == 410:
                    if self.has_seen_active_day:
                        self.day_finished = True
                        self.api_error_banner = None
                    else:
                        self.api_error_banner = "Waiting for hotel day to start on Azzurro..."
                    self._broadcast_snapshot()
                    return
                self.api_error_banner = str(exc)

        # 2. Poll `/events` on cadence (draining batches up to 50)
        if force_poll or now_wall - self.last_events_poll >= self.rules.polling.events_poll_real_sec:
            try:
                while True:
                    events_payload = await self.client.get_events(after=self.store.events_cursor)
                    ht, events = parse_events_payload(events_payload)
                    if ht:
                        self.clock.observe(ht)
                    if not events:
                        break
                    for evt in events:
                        self.store.apply_event(evt)
                    if len(events) < 50:
                        break
                self.last_events_poll = now_wall
                self.api_error_banner = None
            except HotelApiError as exc:
                if exc.status_code == 410:
                    self.day_finished = True
                    self.api_error_banner = None
                    self._broadcast_snapshot()
                    return
                self.api_error_banner = str(exc)

        # 3. Poll `/bookings` hourly (or initial bootstrap) across all pages
        now_hotel_min = self.clock.current_hotel_minutes
        if now_hotel_min - self.last_bookings_hotel_min >= self.rules.polling.bookings_poll_hotel_min:
            try:
                booking_pages = await self.client.get_all_bookings_pages()
                for bookings_payload in booking_pages:
                    ht, api_bookings = parse_bookings_payload(bookings_payload)
                    if ht:
                        self.clock.observe(ht)
                    self.store.apply_bookings_snapshot(api_bookings)
                self.last_bookings_hotel_min = self.clock.current_hotel_minutes
            except HotelApiError as exc:
                if exc.status_code == 410:
                    self.day_finished = True
                    self.api_error_banner = None
                    self._broadcast_snapshot()
                    return
                self.api_error_banner = str(exc)

        # 4. Extract structured CommentConstraints for bookings with unparsed comments
        for booking in self.store.bookings.values():
            if booking.comment.strip() and booking.comment_constraints is None:
                booking.comment_constraints = await extract_comment_constraints(
                    booking.comment,
                    llm=self.llm,
                    timeout_budget_sec=2.5,
                )

        # 4b. Safety valve: clear stale repair_inside if repair.finished event was missed past expected duration
        repair_timeout = self.rules.horizons.repair_duration_hotel_min + 15
        for room in self.store.rooms.values():
            if (
                room.repair_inside
                and room.repair_started_min is not None
                and (self.clock.current_hotel_minutes - room.repair_started_min) > repair_timeout
            ):
                room.repair_inside = False
                room.repair_started_min = None

        # 5. Prepare dry-run plans for pending notices (auto-execute inside safety margin)
        for notice in list(self.store.notices.values()):
            if notice.status == "pending":
                if notice.notice_id not in self.pending_notice_plans:
                    self.pending_notice_plans[notice.notice_id] = await build_notice_dry_run(
                        notice=notice,
                        store=self.store,
                        rules=self.rules,
                        clock=self.clock,
                        llm=self.llm,
                    )
                plan = self.pending_notice_plans[notice.notice_id]
                if should_auto_execute_notice(
                    notice=notice,
                    plan=plan,
                    clock=self.clock,
                    rules=self.rules,
                ):
                    await self.approve_notice(notice.notice_id, auto=True)

        # 6. Run deterministic planners + reply pipeline
        planned_actions: list[PlannedAction] = []
        planned_actions.extend(
            await process_pending_messages(
                store=self.store,
                rules=self.rules,
                clock=self.clock,
                llm=self.llm,
            )
        )
        planned_actions.extend(
            plan_assignments(
                store=self.store,
                constraints=self.store.constraints,
                rules=self.rules,
                now_min=self.clock.current_hotel_minutes,
            )
        )
        planned_actions.extend(
            plan_cleaning(
                store=self.store,
                constraints=self.store.constraints,
                rules=self.rules,
                now_min=self.clock.current_hotel_minutes,
            )
        )
        planned_actions.extend(
            plan_repairs(
                store=self.store,
                constraints=self.store.constraints,
                rules=self.rules,
            )
        )

        # 7. Execute actions through idempotent verified executor
        for action in planned_actions:
            await self.executor.execute(action)

        self.store.save_snapshot()
        self._broadcast_snapshot()

    async def run_forever(self, *, tick_sleep_sec: float = 0.5) -> None:
        """Continuously run the Night Manager loop until stopped."""
        self._running = True
        while self._running:
            await self.step_once()
            await asyncio.sleep(tick_sleep_sec)

    def stop(self) -> None:
        """Signal the background loop to terminate cleanly."""
        self._running = False

    async def approve_notice(self, notice_id: str, *, auto: bool = False) -> list[DecisionRecord]:
        """Recompute against current state, apply ConstraintDelta, and execute planned actions."""
        notice = self.store.notices.get(notice_id)
        if notice is None:
            return []
        plan = await build_notice_dry_run(
            notice=notice,
            store=self.store,
            rules=self.rules,
            clock=self.clock,
            llm=self.llm,
        )

        self.store.constraints = plan.next_constraints
        for r_id, room in self.store.rooms.items():
            room.blocked = self.store.constraints.is_room_blocked(r_id, room.floor)

        notice.status = "auto_executed" if auto else "approved"
        results: list[DecisionRecord] = []
        for action in plan.proposed_actions:
            results.append(await self.executor.execute(action))

        self.store.add_decision(
            DecisionRecord(
                decision_id=f"dec-{uuid.uuid4().hex[:10]}",
                hotel_time=self.clock.current_hotel_time,
                real_time=datetime.now(UTC).strftime("%H:%M:%S"),
                action_type="notice",
                target=notice_id,
                reason_code="NOTICE_AUTO" if auto else "NOTICE_APPROVED",
                why=f"Applied notice {notice_id}: {'; '.join(plan.diff_lines)}",
                verification="CONFIRMED",
                verification_detail=f"Executed {len(results)} follow-up actions",
            )
        )
        self.pending_notice_plans.pop(notice_id, None)
        self.store.save_snapshot()
        self._broadcast_snapshot()
        return results

    def reject_notice(self, notice_id: str) -> None:
        """Reject a pending notice proposal without applying its constraints."""
        notice = self.store.notices.get(notice_id)
        if notice is not None:
            notice.status = "rejected"
            self.pending_notice_plans.pop(notice_id, None)
            self.store.save_snapshot()
            self._broadcast_snapshot()

    async def manual_assign(
        self, *, booking_id: str, room_id: str, force: bool = False
    ) -> tuple[bool, list[str], DecisionRecord | None]:
        """Operator-triggered manual assignment with validator check (and optional force)."""
        booking = self.store.bookings.get(booking_id)
        room = self.store.rooms.get(room_id)
        if booking is None or room is None:
            return False, ["Unknown booking_id or room"], None

        reason: MoveReasonCode = (
            "NOTICE_FORCED" if booking.status == "checked_in" else "INITIAL_ASSIGN"
        )
        ok, reasons = validate_room_assignment(
            booking=booking,
            room=room,
            store=self.store,
            constraints=self.store.constraints,
            reason_code=reason,
        )
        if not ok and not force:
            return False, reasons, None

        action = PlannedAction(
            action_type="assign",
            idempotency_key=f"manual-assign:{booking_id}:{room_id}:{self.clock.current_hotel_minutes}",
            target=f"{booking_id}->{room_id}",
            reason_code=reason,
            why=f"Manual operator assign {booking_id} -> {room_id}" + (" (FORCED)" if force else ""),
            booking_id=booking_id,
            room=room_id,
        )
        rec = await self.executor.execute(action)
        self._broadcast_snapshot()
        return True, reasons, rec

    async def manual_clean(
        self, *, room_id: str, force: bool = False
    ) -> tuple[bool, list[str], DecisionRecord | None]:
        """Operator-triggered manual clean dispatch with G3 warning."""
        room = self.store.rooms.get(room_id)
        if room is None:
            return False, ["Unknown room"], None
        ok, reasons = validate_clean_dispatch(
            room=room,
            constraints=self.store.constraints,
            active_cleaners=self.store.active_cleaners_busy(),
        )
        if not ok and not force:
            return False, reasons, None
        action = PlannedAction(
            action_type="clean",
            idempotency_key=f"manual-clean:{room_id}:{self.clock.current_hotel_minutes}",
            target=room_id,
            reason_code="MANUAL_CLEAN",
            why=f"Manual operator clean on {room_id}",
            room=room_id,
        )
        rec = await self.executor.execute(action)
        self._broadcast_snapshot()
        return True, reasons, rec

    async def manual_repair(
        self, *, room_id: str, force: bool = False
    ) -> tuple[bool, list[str], DecisionRecord | None]:
        """Operator-triggered manual repair dispatch."""
        room = self.store.rooms.get(room_id)
        if room is None:
            return False, ["Unknown room"], None
        ok, reasons = validate_repair_dispatch(
            room=room,
            constraints=self.store.constraints,
            active_repairers=self.store.active_repairers_busy(),
        )
        if not ok and not force:
            return False, reasons, None
        action = PlannedAction(
            action_type="repair",
            idempotency_key=f"manual-repair:{room_id}:{self.clock.current_hotel_minutes}",
            target=room_id,
            reason_code="MANUAL_REPAIR",
            why=f"Manual operator repair on {room_id}",
            room=room_id,
        )
        rec = await self.executor.execute(action)
        self._broadcast_snapshot()
        return True, reasons, rec

    async def manual_reply(self, *, message_id: str, text: str) -> tuple[bool, list[str], DecisionRecord | None]:
        """Operator-edited reply still checked by blocking G1/G2/G6 validator."""
        msg = self.store.messages.get(message_id)
        if msg is None:
            return False, ["Unknown message_id"], None
        topics = msg.reply_topics or (msg.analysis.topics if msg.analysis else ["question"])
        escalate = ("refund" in topics) or ("safety" in topics)
        ok, reasons = validate_reply(
            text=text,
            topics=list(topics),
            escalate=escalate,
            keywords=self.rules.keywords,
        )
        if not ok:
            return False, reasons, None
        action = PlannedAction(
            action_type="reply",
            idempotency_key=f"reply:{message_id}",
            target=message_id,
            reason_code="MANUAL_REPLY",
            why=f"Operator-approved reply to {message_id}",
            message_id=message_id,
            reply_text=text,
            reply_topics=list(topics),
            reply_escalate=escalate,
        )
        rec = await self.executor.execute(action)
        self._broadcast_snapshot()
        return True, [], rec

    def _build_deadlines(self) -> list[dict[str, object]]:
        items: list[dict[str, object]] = []
        now_min = self.clock.current_hotel_minutes

        for b in self.store.bookings.values():
            if b.status == "arrived" and b.arrived_min is not None:
                dl = b.arrived_min + self.rules.horizons.guest_wait_limit_hotel_min
                rem_sec = self.clock.real_seconds_until(dl)
                items.append(
                    {
                        "kind": "arrival",
                        "label": f"Arrived guest {b.guest or b.booking_id}",
                        "hotel_deadline": format_hotel_minutes(dl),
                        "real_seconds_left": round(rem_sec, 1),
                        "severity": "CRITICAL" if rem_sec < 20 else ("SOON" if rem_sec < 45 else "OK"),
                    }
                )

        for r in self.store.rooms.values():
            if not r.clean and not r.cleaner_inside:
                dl = (r.dirty_since_min or now_min) + self.rules.horizons.clean_sla_hotel_min
                rem_sec = self.clock.real_seconds_until(dl)
                items.append(
                    {
                        "kind": "clean",
                        "label": f"Clean room {r.room}",
                        "hotel_deadline": format_hotel_minutes(dl),
                        "real_seconds_left": round(rem_sec, 1),
                        "severity": "CRITICAL" if rem_sec < 30 else ("SOON" if rem_sec < 90 else "OK"),
                    }
                )

        for m in self.store.messages.values():
            if not m.reply_sent:
                rem_sec = self.clock.real_seconds_until(m.deadline_min)
                items.append(
                    {
                        "kind": "safety_msg" if m.fast_path_safety else "message",
                        "label": f"{'SAFETY ' if m.fast_path_safety else ''}Reply {m.guest or m.message_id}",
                        "hotel_deadline": format_hotel_minutes(m.deadline_min),
                        "real_seconds_left": round(rem_sec, 1),
                        "severity": "CRITICAL"
                        if (m.fast_path_safety or rem_sec < 30)
                        else ("SOON" if rem_sec < 90 else "OK"),
                    }
                )

        for j in self.store.jobs.values():
            if j.kind == "repair" and j.status in ("queued", "in_progress"):
                rem_sec = self.clock.real_seconds_until(j.deadline_min)
                items.append(
                    {
                        "kind": "repair",
                        "label": f"Repair room {j.room}",
                        "hotel_deadline": format_hotel_minutes(j.deadline_min),
                        "real_seconds_left": round(rem_sec, 1),
                        "severity": "CRITICAL" if (j.safety_priority or rem_sec < 30) else ("SOON" if rem_sec < 90 else "OK"),
                    }
                )

        items.sort(key=lambda x: float(x["real_seconds_left"]))  # type: ignore[arg-type]
        return items

    def build_dashboard_snapshot(self) -> dict[str, object]:
        """Build full JSON snapshot consumed by the SSE stream and REST state endpoint."""
        elapsed_real = int(time.monotonic() - self.start_wall)
        score = compute_ops_health(self.store)

        pending_notices = [
            {
                "notice_id": n.notice_id,
                "text": n.text,
                "deadline_hotel": format_hotel_minutes(n.deadline_min),
                "real_seconds_left": round(self.clock.real_seconds_until(n.deadline_min), 1),
                "summary": n.summary,
                "unsure_about": n.unsure_about,
                "diff_lines": n.diff_lines,
                "proposed_actions": [
                    a.model_dump(mode="json")
                    for a in self.pending_notice_plans[n.notice_id].proposed_actions
                ]
                if n.notice_id in self.pending_notice_plans
                else [],
            }
            for n in self.store.notices.values()
            if n.status == "pending"
        ]

        return {
            "telemetry": {
                "hotel_time": self.clock.current_hotel_time,
                "real_elapsed_sec": elapsed_real,
                "speed_ratio": round(self.clock.speed_ratio, 1),
                "mode": self.mode_label,
                "api_req_per_sec": round(self.client.recent_req_per_sec(), 2),
                "circuit_open": self.client.is_circuit_open,
                "llm_healthy": self.llm.healthy if self.llm else False,
                "llm_error": self.llm.last_error if self.llm else "fallback mode: rules only",
                "polling_lagging": self.clock.is_polling_lagging,
                "reconcile_mismatches": len(self.store.mismatches),
                "api_error_banner": self.api_error_banner,
            },
            "rooms": [r.model_dump(mode="json") for r in sorted(self.store.rooms.values(), key=lambda x: x.room)],
            "bookings": [b.model_dump(mode="json") for b in self.store.bookings.values()],
            "deadlines": self._build_deadlines(),
            "messages": [
                m.model_dump(mode="json")
                for m in sorted(
                    self.store.messages.values(),
                    key=lambda x: (x.reply_sent, 0 if x.fast_path_safety else 1, x.deadline_min),
                )
            ],
            "pending_notices": pending_notices,
            "decisions": [d.model_dump(mode="json") for d in reversed(self.store.decisions[-100:])],
            "score": score.model_dump(mode="json"),
        }
