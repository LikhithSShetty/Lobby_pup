"""Automated shift handover and operational reliability report generator."""

from __future__ import annotations

from datetime import UTC, datetime

from src.core.clock import TimeCalibrator
from src.core.store import WorldModelStore
from src.review.ops_health import compute_ops_health


def generate_post_run_markdown(
    *,
    store: WorldModelStore,
    clock: TimeCalibrator,
    run_label: str = "Live Shift",
) -> str:
    """Build a structured shift handover and SLA compliance report in Markdown."""
    health = compute_ops_health(store)
    timestamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")

    verified = sum(1 for d in store.decisions if d.verification == "CONFIRMED")
    unconfirmed = sum(1 for d in store.decisions if d.verification == "UNCONFIRMED")
    mismatches = sum(1 for d in store.decisions if d.verification == "MISMATCH")

    near_misses: list[str] = []
    for msg in store.messages.values():
        if not msg.reply_sent:
            rem_min = msg.deadline_min - clock.current_hotel_minutes
            near_misses.append(
                f"- Pending guest message `{msg.message_id}` (urgency={'safety' if msg.fast_path_safety else 'normal'}, hotel_min_left={rem_min})"
            )

    lines = [
        f"# Night Manager Shift Handover — {run_label}",
        "",
        f"**Generated:** {timestamp} · **Property Time:** {clock.current_hotel_time} · **Time Scale:** {clock.speed_ratio:.1f}x",
        "",
        "## SLA Compliance & Operations Health",
        "",
        "| Domain | Compliance | Weight |",
        "|---|---:|---:|",
        f"| Guest Arrivals & Room Fit | {health.arrivals_score:.1f} | 30 |",
        f"| Guest Preference Adherence | {health.comments_score:.1f} | 15 |",
        f"| Housekeeping Turnaround | {health.cleaning_score:.1f} | 10 |",
        f"| Guest Comms & Maintenance | {health.messages_repairs_score:.1f} | 20 |",
        f"| Incident Notice Handling | {health.notice_score:.1f} | 25 |",
        f"| **Overall SLA Index** | **{health.total_score:.1f}** | **100** |",
        "",
        "## Verification & Guardrail Summary",
        f"- Total audited actions: **{len(store.decisions)}**",
        f"- Read-after-write verification: **{verified}** confirmed, **{unconfirmed}** unconfirmed, **{mismatches}** mismatches",
        f"- PMS `/rooms` reconciliation diffs: **{len(store.mismatches)}**",
        f"- Guest messages processed: **{len(store.messages)}** (replied: {sum(1 for m in store.messages.values() if m.reply_sent)})",
        f"- Operational notices handled: **{len(store.notices)}**",
        "",
        "## Open Escalations & Pending Items",
    ]
    if near_misses:
        lines.extend(near_misses)
    else:
        lines.append("- None open.")

    lines.extend(["", "## Recent Activity Timeline (Last 20)"])
    for dec in store.decisions[-20:]:
        lines.append(
            f"- `{dec.hotel_time}` [{dec.verification}] **{dec.action_type}** `{dec.target}` ({dec.reason_code}): {dec.why}"
        )

    return "\n".join(lines) + "\n"
