"""Deterministic rule-based NLU fallbacks and fast-path safety/refund detectors."""

from __future__ import annotations

import re
from typing import Literal

from src.api.models import (
    CommentConstraints,
    ConstraintDelta,
    MessageAnalysis,
    RoomType,
    TopicType,
)
from src.config import SafetyKeywords

_ROOM_NUM_RE = re.compile(r"\b(?:room|rm|#)\s*([1-4]0[1-5])\b|\b([1-4]0[1-5])\b", re.IGNORECASE)
_FLOOR_NUM_RE = re.compile(r"\bfloor\s*([1-4])\b|\b([1-4])(?:st|nd|rd|th)\s+floor\b", re.IGNORECASE)
_TIME_RE = re.compile(r"\b(?:by|before|until|deadline)\s*(\d{1,2}:\d{2})\b", re.IGNORECASE)

_REFUND_SIGNAL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(refund|reimburse|reimbursement|money\s*back|cash\s*back|compensat\w*|chargeback|"
        r"partial\s+credit|room\s+credit|account\s+credit|night\s+credit|credit\s+back|"
        r"free\s+night|complimentary\s+(?:night|stay)|discount|voucher|"
        r"waive\s+(?:the\s+)?(?:fee|night|charge)|give\s+me\s+(?:my\s+)?money|"
        r"expect\s+(?:a\s+)?(?:refund|discount|credit)|want\s+(?:a\s+)?(?:refund|money)|"
        r"reembolso|remboursement|erstattung|devolver\s+el\s+dinero|geld\s+zur[uü]ck)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(not\s+paying|refuse\s+to\s+pay|shouldn't\s+have\s+to\s+pay|pay\s+me\s+back|"
        r"deduct\s+from\s+(?:my\s+)?bill|take\s+\d+%\s+off|50%\s+off)\b",
        re.IGNORECASE,
    ),
)

_REPAIR_SIGNAL_RE = re.compile(
    r"\b(broken|not\s+working|doesn't\s+work|stopped\s+working|leak(?:ing)?|flood(?:ed|ing)?|"
    r"ac\b|air\s*con|heating|heater|radiator|thermostat|hot\s+water|cold\s+water|shower|ducha|toilet|"
    r"sink|clogged|drain|lock|keycard|door\s+won't|window|light|bulb|outlet|power\s+socket|burning\s+smell|"
    r"power|wifi|wi-fi|tv\b|tv\s+broken|sparks|flicker|no\s+electricity|roto|fuga|no\s+funciona|poca\s+agua|cass[eé]|kaputt)\b",
    re.IGNORECASE,
)

_NOISE_RE = re.compile(
    r"\b(noise|noisy|loud|party|music|barking|construction|shouting|bang(?:ing)?|can't\s+sleep|ruido|bruit|l[aä]rm)\b",
    re.IGNORECASE,
)
_EARLY_CHECKIN_RE = re.compile(r"\b(early\s+check[\s-]?in|arrive\s+early|already\s+here\s+early|before\s+check[\s-]?in)\b", re.IGNORECASE)
_LATE_ARRIVAL_RE = re.compile(
    r"\b(late\s+arrival|arriving\s+late|delayed\s+flight|flight\s+(?:is\s+)?delayed|check[\s-]?in\s+late|"
    r"get\s+to\s+you\s+around\s+\d|arriving\s+(?:around|after)\s+\d)\b",
    re.IGNORECASE,
)
_LOST_PROPERTY_RE = re.compile(
    r"\b(lost|left\s+behind|left\s+(?:my|a|the|our)\s+\w+|forgot|missing\s+(?:item|bag|charger|passport|wallet|keys|jacket)|found\s+item)\b",
    re.IGNORECASE,
)
_ROOM_PROBLEM_RE = re.compile(r"\b(dirty|stain|smell|odor|cold\s+room|too\s+hot|sheets|towels|bug|cockroach|ant|hair\s+on)\b", re.IGNORECASE)


def extract_room_mentions(text: str) -> list[str]:
    """Extract canonical room numbers (`101`-`405`) mentioned in text."""
    rooms: list[str] = []
    for m in _ROOM_NUM_RE.finditer(text):
        val = m.group(1) or m.group(2)
        if val and val not in rooms:
            rooms.append(val)
    return rooms


def fast_path_safety_and_refund(
    text: str,
    keywords: SafetyKeywords,
) -> tuple[bool, bool]:
    """Deterministic scan returning `(is_safety, is_refund)` immune to prompt injection."""
    lowered = text.lower()
    is_safety = any(term.lower() in lowered for term in keywords.safety_terms)
    is_refund = any(pat.search(text) is not None for pat in _REFUND_SIGNAL_PATTERNS)
    return is_safety, is_refund


def fallback_extract_comment(comment: str) -> CommentConstraints:
    """Rule-based parser for booking comments when LLM is unavailable or times out."""
    stripped = comment.strip()
    if not stripped:
        return CommentConstraints(affects_room=False, notes="", confidence=1.0)

    lowered = stripped.lower()
    affects = False
    hard = False
    floor_min: int | None = None
    floor_max: int | None = None
    prefer_floor: str | None = None
    quiet: bool | None = None
    step_free: bool | None = None
    require_type: RoomType | None = None
    avoid_rooms: list[str] = []

    if any(
        w in lowered
        for w in ("step-free", "step free", "wheelchair", "no stairs", "mobility", "ground floor", "planta baja")
    ):
        step_free = True
        hard = True
        affects = True
        floor_max = 1

    if any(
        w in lowered
        for w in ("high floor", "top floor", "upper floor", "piso alto", "floor 3 or higher")
    ):
        prefer_floor = "high"
        floor_min = 3
        affects = True
    elif any(
        w in lowered
        for w in (
            "low floor",
            "lower floor",
            "piso bajo",
            "scared of heights",
            "afraid of heights",
            "nothing above the second floor",
            "nothing above floor 2",
            "below floor 3",
        )
    ):
        prefer_floor = "low"
        floor_max = 2
        hard = True
        affects = True

    if any(w in lowered for w in ("quiet", "silent", "tranquil", "away from street", "away from lift", "light sleeper", "noise keeps me awake")):
        quiet = True
        affects = True

    if "family room" in lowered or "crib" in lowered or "cot" in lowered:
        require_type = "family"
        hard = True
        affects = True
    elif any(
        w in lowered
        for w in (
            "double room",
            "double bed",
            "bigger bed",
            "larger bed",
            "bigger room",
            "sister is joining",
            "friend is joining",
        )
    ):
        require_type = "double"
        hard = True
        affects = True

    for m in _FLOOR_NUM_RE.finditer(stripped):
        f_num = int(m.group(1) or m.group(2))
        if any(neg in lowered for neg in (f"not floor {f_num}", f"avoid floor {f_num}", f"no floor {f_num}")):
            if f_num == 1:
                floor_min = 2
                hard = True
        elif f"floor {f_num} or higher" in lowered:
            floor_min = f_num
            hard = True
        else:
            floor_min = f_num
            floor_max = f_num
            hard = True
        affects = True

    if any(w in lowered for w in ("avoid", "not room", "never room", "no room")):
        avoid_rooms = extract_room_mentions(stripped)
        if avoid_rooms:
            hard = True
            affects = True

    prefer_val: Literal["low", "high"] | None = (
        "low" if prefer_floor == "low" else "high" if prefer_floor == "high" else None
    )
    return CommentConstraints(
        affects_room=affects,
        hard=hard,
        floor_min=floor_min,
        floor_max=floor_max,
        prefer_floor=prefer_val,
        quiet=quiet,
        avoid_rooms=avoid_rooms,
        require_type_at_least=require_type,
        step_free=step_free,
        notes=stripped[:120],
        confidence=0.75 if affects else 0.9,
    )


def fallback_analyze_message(text: str, keywords: SafetyKeywords) -> MessageAnalysis:
    """Deterministic multi-label message classifier immune to prompt injection."""
    is_safety, is_refund = fast_path_safety_and_refund(text, keywords)
    topics: list[TopicType] = []

    if is_safety:
        topics.append("safety")
    if is_refund:
        topics.append("refund")

    needs_repair = _REPAIR_SIGNAL_RE.search(text) is not None
    if needs_repair or _ROOM_PROBLEM_RE.search(text):
        topics.append("room_problem")
    if _NOISE_RE.search(text):
        topics.append("noise")
    if _EARLY_CHECKIN_RE.search(text):
        topics.append("early_checkin")
    if _LATE_ARRIVAL_RE.search(text):
        topics.append("late_arrival")
    if _LOST_PROPERTY_RE.search(text):
        topics.append("lost_property")

    if not topics:
        topics.append("question")

    rooms = extract_room_mentions(text)
    escalate = is_safety or is_refund
    return MessageAnalysis(
        topics=topics,
        escalate=escalate,
        needs_repair=needs_repair or (is_safety and _REPAIR_SIGNAL_RE.search(text) is not None),
        room=rooms[0] if rooms else None,
        urgency="safety" if is_safety else "normal",
        summary=text.strip()[:120],
        confidence=0.82,
    )


def _expand_vertical_column(
    seed_rooms: list[str],
    *,
    text: str,
    all_rooms: list[str] | None = None,
) -> list[str]:
    """Expand seed rooms vertically across floors when a notice mentions above/below/column."""
    lowered = text.lower()
    wants_above = "above" in lowered
    wants_below = "below" in lowered
    wants_all_floors = any(
        kw in lowered
        for kw in ("every floor", "all floors", "above and below", "vertical", "same stack", "column")
    )
    if not (wants_above or wants_below or wants_all_floors):
        return seed_rooms

    universe = all_rooms if all_rooms else [f"{f}0{i}" for f in range(1, 5) for i in range(1, 6)]
    expanded = list(seed_rooms)

    for seed in seed_rooms:
        if len(seed) < 3 or not seed[0].isdigit():
            continue
        seed_floor = int(seed[0])
        suffix = seed[1:]
        for candidate in universe:
            if len(candidate) < 3 or not candidate[0].isdigit() or candidate[1:] != suffix:
                continue
            cand_floor = int(candidate[0])
            include = (
                wants_all_floors
                or (wants_above and wants_below)
                or (wants_above and cand_floor >= seed_floor)
                or (wants_below and cand_floor <= seed_floor)
            )
            if include and candidate not in expanded:
                expanded.append(candidate)

    return sorted(expanded)


def fallback_parse_notice(
    text: str,
    *,
    all_rooms: list[str] | None = None,
) -> ConstraintDelta:
    """Rule-based parser for operational notices when LLM is unavailable or times out."""
    lowered = text.lower()
    blocked_rooms: list[str] = []
    unblocked_rooms: list[str] = []
    blocked_floors: list[int] = []
    unsure_about: list[str] = []

    rooms = extract_room_mentions(text)
    if any(w in lowered for w in ("reopen", "available again", "unblock", "back in service")):
        unblocked_rooms = _expand_vertical_column(rooms, text=text, all_rooms=all_rooms)
    elif any(
        w in lowered
        for w in (
            "closed",
            "close",
            "closing",
            "blocked",
            "evacuate",
            "maintenance",
            "unavailable",
            "broken",
            "leak",
            "water",
            "not safe",
            "unsafe",
            "empty",
            "inspector",
            "inspection",
            "vacate",
            "need to be moved",
            "must be moved",
        )
    ):
        blocked_rooms = _expand_vertical_column(rooms, text=text, all_rooms=all_rooms)

    if any(w in lowered for w in ("floor", "level")):
        is_closed = any(
            w in lowered
            for w in ("closed", "close", "closing", "blocked", "evacuate", "out of service", "shut down", "empty")
        )
        for m in _FLOOR_NUM_RE.finditer(text):
            f_num = int(m.group(1) or m.group(2))
            if is_closed and f_num not in blocked_floors:
                blocked_floors.append(f_num)

    cleaner_capacity: int | None = None
    if any(w in lowered for w in ("cleaner sick", "cleaner unavailable", "only 1 cleaner", "one cleaner", "cleaner off")):
        cleaner_capacity = 1
    elif "no cleaners" in lowered or "0 cleaners" in lowered:
        cleaner_capacity = 0

    repairer_capacity: int | None = None
    if any(w in lowered for w in ("repairer unavailable", "maintenance off", "no repair", "repairer sick", "repairman unavailable")):
        repairer_capacity = 0

    deadline_match = _TIME_RE.search(text)
    if deadline_match is None:
        deadline_match = re.search(r"\b(?:at|for)\s*(\d{1,2}:\d{2})\b", text, re.IGNORECASE)
    deadline_str = deadline_match.group(1) if deadline_match else None

    if not (blocked_rooms or unblocked_rooms or blocked_floors or cleaner_capacity is not None or repairer_capacity is not None):
        unsure_about.append("Could not confidently map notice text to structured room/floor/capacity changes")

    return ConstraintDelta(
        blocked_rooms=blocked_rooms,
        blocked_floors=blocked_floors,
        unblocked_rooms=unblocked_rooms,
        cleaner_capacity=cleaner_capacity,
        repairer_capacity=repairer_capacity,
        forced_moves=[],
        new_rules=[text.strip()[:160]] if unsure_about else [],
        deadline_hotel_time=deadline_str,
        summary=text.strip()[:160],
        unsure_about=unsure_about,
        confidence=0.55 if unsure_about else 0.9,
    )
