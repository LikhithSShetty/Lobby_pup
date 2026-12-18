"""Time-scale calibrator converting property clock deltas into wall-clock SLA budgets.

Supports both 1x real-time property deployments and accelerated simulation
environments by measuring hotel-to-wall speed ratios dynamically at runtime.
"""

from __future__ import annotations

import re
import time

_HHMM_RE = re.compile(r"(\d{1,2}):(\d{2})(?:\s*(am|pm))?", re.IGNORECASE)


def parse_hotel_minutes(hotel_time: str) -> int:
    """Parse an API `hotel_time` string (e.g. '08:45', '3:00pm', or ISO) into minutes since 00:00."""
    match = _HHMM_RE.search(hotel_time)
    if match is None:
        raise ValueError(f"Invalid hotel_time format: {hotel_time!r}")
    hours = int(match.group(1))
    minutes = int(match.group(2))
    meridiem = match.group(3).lower() if match.group(3) else None
    if meridiem == "pm" and 1 <= hours <= 11:
        hours += 12
    elif meridiem == "am" and hours == 12:
        hours = 0
    if not (0 <= hours <= 47 and 0 <= minutes <= 59):
        raise ValueError(f"Out-of-range hotel_time: {hotel_time!r}")
    return hours * 60 + minutes


def format_hotel_minutes(total_minutes: int) -> str:
    """Format minutes since midnight back into zero-padded `HH:MM`."""
    clamped = max(0, total_minutes)
    hours, minutes = divmod(clamped, 60)
    return f"{hours:02d}:{minutes:02d}"


class TimeCalibrator:
    """Estimates live hotel-to-wall speed ratio and converts hotel deadlines to real seconds."""

    def __init__(self, initial_speed_ratio: float = 80.0) -> None:
        if initial_speed_ratio <= 0:
            raise ValueError("initial_speed_ratio must be positive")
        self._speed_ratio = initial_speed_ratio
        self._first_wall: float | None = None
        self._first_hotel_sec: float | None = None
        self._last_wall: float | None = None
        self._last_hotel_min: int | None = None
        self._last_hotel_str: str = "06:00"
        self._last_event_lag_real_sec: float = 0.0

    @property
    def speed_ratio(self) -> float:
        """Current estimated hotel-seconds per real-second multiplier."""
        return self._speed_ratio

    @property
    def current_hotel_time(self) -> str:
        """Most recently observed `hotel_time` string."""
        return self._last_hotel_str

    @property
    def current_hotel_minutes(self) -> int:
        """Current hotel time in minutes since 00:00 (estimated forward between polls)."""
        if self._last_hotel_min is None or self._last_wall is None:
            return 360
        elapsed_real = max(0.0, time.monotonic() - self._last_wall)
        elapsed_hotel_min = int((elapsed_real * self._speed_ratio) / 60.0)
        return self._last_hotel_min + elapsed_hotel_min

    @property
    def last_poll_age_real_sec(self) -> float:
        """Real seconds elapsed since the latest server clock observation."""
        if self._last_wall is None:
            return 0.0
        return max(0.0, time.monotonic() - self._last_wall)

    @property
    def is_polling_lagging(self) -> bool:
        """True if poll age exceeds 5 real seconds during an active run."""
        return self._last_wall is not None and self.last_poll_age_real_sec > 5.0

    def observe(self, hotel_time: str, *, wall_now: float | None = None) -> None:
        """Record a server `hotel_time` observation and update the speed ratio when time advances."""
        if not hotel_time:
            return
        now = time.monotonic() if wall_now is None else wall_now
        hotel_min = parse_hotel_minutes(hotel_time)
        hotel_sec = float(hotel_min * 60)

        if self._first_wall is None or self._first_hotel_sec is None:
            self._first_wall = now
            self._first_hotel_sec = hotel_sec
        else:
            wall_delta = now - self._first_wall
            hotel_delta = hotel_sec - self._first_hotel_sec
            # Only recalibrate once at least 1 real second and 1 hotel minute have passed
            if wall_delta >= 1.0 and hotel_delta >= 60.0:
                measured = hotel_delta / wall_delta
                if 1.0 <= measured <= 500.0:
                    self._speed_ratio = measured

        self._last_wall = now
        self._last_hotel_min = hotel_min
        self._last_hotel_str = format_hotel_minutes(hotel_min)

    def hotel_minutes_to_real_seconds(self, hotel_minutes: float) -> float:
        """Convert a hotel-minute duration into real wall-clock seconds."""
        if hotel_minutes <= 0:
            return 0.0
        return (hotel_minutes * 60.0) / self._speed_ratio

    def real_seconds_until(self, deadline_hotel_min: int) -> float:
        """Compute remaining real seconds until `deadline_hotel_min`."""
        remaining_hotel_min = deadline_hotel_min - self.current_hotel_minutes
        return self.hotel_minutes_to_real_seconds(float(remaining_hotel_min))
