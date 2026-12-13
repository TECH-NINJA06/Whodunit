"""Time arithmetic for claims, on the case clock (minutes since the start of the evening)."""

from __future__ import annotations

from whodunit.claims.model import ClaimSpec
from whodunit.world.models import WorldState

#: Slack when comparing spoken times. People say "nine" for 20:58; "about" widens it.
TOLERANCE_EXACT = 5
TOLERANCE_APPROX = 15

Span = tuple[int, int]
"""Half-open [start, end) in clock minutes."""


def span(world: WorldState, claim: ClaimSpec) -> Span | None:
    """The claim's time as a span, or None if it names no time ("at some point tonight").
    A point in time ("at ten") occupies one minute. "Until ten" (end only) is the minute
    just before ten, so it never clashes with "from ten" somewhere else."""
    if claim.t_start is None:
        if claim.t_end is None:
            return None
        end = world.clock.to_minutes(claim.t_end)
        return (max(end - 1, 0), max(end, 1))
    start = world.clock.to_minutes(claim.t_start)
    end = world.clock.to_minutes(claim.t_end) if claim.t_end else start
    if end < start:  # "from ten till nine": treat as a point rather than guess
        end = start
    return (start, max(end, start + 1))


def is_point(s: Span) -> bool:
    return s[1] - s[0] <= 1


def overlap(a: Span, b: Span) -> int:
    return max(0, min(a[1], b[1]) - max(a[0], b[0]))


def tolerance(*claims: ClaimSpec) -> int:
    return TOLERANCE_APPROX if any(c.approximate for c in claims) else TOLERANCE_EXACT


def core(s: Span, tol: int) -> Span:
    """The part of a span that survives the slack of spoken times: a long span loses
    ``tol`` minutes at each end ("nine till ten" might be 9:05-9:55); a short one shrinks
    to its middle minute."""
    if s[1] - s[0] > 2 * tol:
        return (s[0] + tol, s[1] - tol)
    mid = (s[0] + s[1] - 1) // 2
    return (mid, mid + 1)


def clash(a: Span, b: Span, tol: int) -> bool:
    """Two spans genuinely overlap, beyond the slack of spoken times.

    Both are reduced to their cores first, so a brief real event (three minutes crossing
    the hall) still clashes with a long claim it sits inside, while two times that only
    touch within the slack ("till ten" / "from five to ten") do not.
    """
    return overlap(core(a, tol), core(b, tol)) > 0


def evening(world: WorldState) -> Span:
    """From the first event to the end of the last: 'tonight'."""
    spans = [world.event_interval(e) for e in world.events]
    return (min(s.start for s in spans), max(s.end for s in spans))
