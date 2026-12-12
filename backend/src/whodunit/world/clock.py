"""The case clock.

A case's timeline is one evening that may run past midnight (e.g. 18:00 -> 01:30), so
"HH:MM" strings do not sort correctly on their own. The clock maps every wall time to
minutes since the start of the evening; any wall time earlier than ``start`` is read as
belonging to the next day.

All interval logic in the engine works on these integer minutes.
"""

from __future__ import annotations

import re
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

MINUTES_PER_DAY = 24 * 60
_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _check_hhmm(value: str) -> str:
    if not _HHMM.match(value):
        raise ValueError(f"expected a 24h wall time 'HH:MM', got {value!r}")
    return value


WallTime = Annotated[str, AfterValidator(_check_hhmm)]
"""A wall-clock time string, 'HH:MM' in 24h format."""


def wall_to_day_minutes(t: str) -> int:
    """'23:05' -> 1385 (minutes since 00:00, no evening wrap)."""
    _check_hhmm(t)
    hours, minutes = t.split(":")
    return int(hours) * 60 + int(minutes)


class CaseClock(BaseModel):
    """Converts between wall times and minutes since the start of the evening."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    start: WallTime = "18:00"
    """Start of the evening. Wall times before this are read as the next day."""

    step_minutes: int = Field(default=5, ge=1, le=60)
    """One time step. Travel between non-adjacent locations costs one step per extra hop."""

    def to_minutes(self, t: str) -> int:
        """Minutes since ``start``; always in [0, 1440)."""
        return (wall_to_day_minutes(t) - wall_to_day_minutes(self.start)) % MINUTES_PER_DAY

    def to_wall(self, minutes: int) -> str:
        """Inverse of :meth:`to_minutes` for minutes in [0, 1440)."""
        if not 0 <= minutes < MINUTES_PER_DAY:
            raise ValueError(f"minutes out of range for one evening: {minutes}")
        total = (wall_to_day_minutes(self.start) + minutes) % MINUTES_PER_DAY
        return f"{total // 60:02d}:{total % 60:02d}"

    def interval(self, t_start: str, t_end: str) -> Interval:
        return Interval.from_minutes(self.to_minutes(t_start), self.to_minutes(t_end))


class Interval(BaseModel):
    """A half-open interval [start, end) in clock minutes.

    A point event (t_start == t_end) occupies its own minute, so it still collides with
    anything else happening in that minute.
    """

    model_config = ConfigDict(frozen=True)

    start: int
    end: int

    @classmethod
    def from_minutes(cls, start: int, end: int) -> Interval:
        if end < start:
            raise ValueError(f"interval ends before it starts: {start} > {end}")
        return cls(start=start, end=max(end, start + 1))

    def overlaps(self, other: Interval) -> bool:
        return self.start < other.end and other.start < self.end

    def gap_until(self, later: Interval) -> int:
        """Free minutes between the end of this interval and the start of ``later``."""
        return later.start - self.end
