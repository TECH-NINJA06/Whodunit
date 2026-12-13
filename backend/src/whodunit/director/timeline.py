"""The Director's timeline solver (spec: OR-Tools CP-SAT rejects impossible schedules).

The LLM proposes story beats with rough times; CP-SAT assigns exact minutes so that,
by construction:
  * nobody is in two places at once, and walking between rooms takes its time;
  * no one else can see the crime being committed;
  * the victim is alive until the body is found;
  * the discovery comes at least 20 minutes after the crime;
while staying as close as possible to the story's own timing.

Witnesses are then computed by code from the sightlines, never written by the model.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from ortools.sat.python import cp_model

from whodunit.director.drafts import BeatDraft
from whodunit.world.clock import CaseClock

EVENING = (60, 330)  # 19:00 to 23:30 on an 18:00 clock
HINT_SLACK = 45
GRID = 5
CRIME_TO_DISCOVERY = 20


def hops_table(adjacency: dict[str, set[str]]) -> dict[tuple[str, str], int | None]:
    rooms = list(adjacency)
    table: dict[tuple[str, str], int | None] = {}
    for start in rooms:
        dist = {start: 0}
        queue = deque([start])
        while queue:
            here = queue.popleft()
            for nxt in adjacency.get(here, ()):
                if nxt not in dist:
                    dist[nxt] = dist[here] + 1
                    queue.append(nxt)
        for end in rooms:
            table[(start, end)] = dist.get(end)
    return table


def travel(hops: dict, a: str, b: str, step: int) -> int | None:
    h = hops.get((a, b))
    return None if h is None else max(0, h - 1) * step


@dataclass
class Schedule:
    times: dict[str, tuple[int, int]]
    """Beat id -> (start, end) in clock minutes, end exclusive."""
    problems: list[str]


def schedule(
    beats: list[BeatDraft],
    adjacency: dict[str, set[str]],
    visibility: dict[str, set[str]],
    clock: CaseClock,
    *,
    victim_id: str,
    killer_id: str,
    time_limit_s: float = 10.0,
) -> Schedule:
    hops = hops_table(adjacency)
    m = cp_model.CpModel()
    start: dict[str, cp_model.LinearExpr] = {}
    end: dict[str, cp_model.LinearExpr] = {}
    # People say round times ("ten past nine"), so beats start on a 5-minute grid and
    # last a whole number of grid steps.
    dur = {b.id: max(GRID, -(-b.minutes // GRID) * GRID) for b in beats}
    deviation = []
    for b in beats:
        try:
            hint = clock.to_minutes(b.around)
        except ValueError:
            hint = (EVENING[0] + EVENING[1]) // 2
        lo = max(EVENING[0], hint - HINT_SLACK)
        hi = min(EVENING[1] - dur[b.id], hint + HINT_SLACK)
        if lo > hi:
            lo, hi = EVENING[0], EVENING[1] - dur[b.id]
        k = m.new_int_var(-(-lo // GRID), hi // GRID, f"k_{b.id}")
        start[b.id] = k * GRID
        end[b.id] = start[b.id] + dur[b.id]
        dev = m.new_int_var(0, EVENING[1], f"d_{b.id}")
        m.add_abs_equality(dev, start[b.id] - hint)
        deviation.append(dev)

    problems: list[str] = []

    def apart(a: BeatDraft, b: BeatDraft, gap: int, label: str) -> None:
        """a and b must not overlap, with ``gap`` minutes between them either way."""
        first = m.new_bool_var(f"{label}_{a.id}_{b.id}")
        m.add(end[a.id] + gap <= start[b.id]).only_enforce_if(first)
        m.add(end[b.id] + gap <= start[a.id]).only_enforce_if(~first)

    # One person, one place: travel time between their beats.
    people = {p for b in beats for p in b.participants}
    for person in people:
        mine = [b for b in beats if person in b.participants]
        for i, a in enumerate(mine):
            for b in mine[i + 1 :]:
                gap = travel(hops, a.room, b.room, clock.step_minutes)
                if gap is None:
                    problems.append(
                        f"{person} goes between {a.room} and {b.room}, which are not connected"
                    )
                    continue
                apart(a, b, gap, f"p_{person}")

    crimes = [b for b in beats if b.kind == "crime"]
    discoveries = [b for b in beats if b.kind == "discovery"]
    if len(crimes) == 1 and len(discoveries) == 1:
        crime, discovery = crimes[0], discoveries[0]
        m.add(end[crime.id] + CRIME_TO_DISCOVERY <= start[discovery.id])
        # Nobody else can be where they could see the crime while it happens.
        for b in beats:
            if b.id == crime.id or set(b.participants) <= {killer_id, victim_id}:
                continue
            if b.room == crime.room or crime.room in visibility.get(b.room, set()):
                apart(b, crime, 0, "unseen")
        # The victim is alive until found.
        for b in beats:
            if victim_id in b.participants and b.kind != "crime":
                m.add(end[b.id] <= start[discovery.id])
    if problems:
        return Schedule({}, problems)

    m.minimize(sum(deviation))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit_s
    solver.parameters.num_workers = 4
    status = solver.solve(m)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return Schedule(
            {},
            [
                "the beats cannot be scheduled: too many beats for the same people in the same "
                "hour, or the crime room is in view of others at the time of the crime. Spread "
                "the beats out, shorten them, or move people away from the crime room."
            ],
        )
    times = {
        b.id: (solver.value(start[b.id]), solver.value(start[b.id]) + dur[b.id]) for b in beats
    }
    return Schedule(times, [])


def witnesses_for(
    beats: list[BeatDraft],
    times: dict[str, tuple[int, int]],
    visibility: dict[str, set[str]],
) -> dict[str, list[str]]:
    """Who saw each beat: anyone else whose own beat overlaps it in a room that can see it."""
    out: dict[str, list[str]] = {}
    for b in beats:
        if b.kind in {"crime", "discovery"}:
            out[b.id] = []
            continue
        s, e = times[b.id]
        seen = []
        for other in beats:
            if other.id == b.id or other.room == b.room:
                continue
            os_, oe = times[other.id]
            if os_ < e and s < oe and b.room in visibility.get(other.room, set()):
                seen += [p for p in other.participants if p not in b.participants]
        out[b.id] = sorted(set(seen))
    return out


def present_at(beats: list[BeatDraft], times: dict[str, tuple[int, int]], minute: int) -> set[str]:
    """Everyone whose beat spans this minute (for who hears a loud sound)."""
    return {p for b in beats for p in b.participants if times[b.id][0] <= minute < times[b.id][1]}
