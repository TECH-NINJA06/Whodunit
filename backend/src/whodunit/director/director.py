"""The Director: generates a complete, checked case in stages (spec: Director and verifier
loop, generation stages).

    premise -> cast -> map -> beats (CP-SAT timeline) -> evidence -> cover stories -> accusation

Each stage asks the model for a small structured draft, validates and repairs it in code,
and retries with the exact problems as feedback. The finished case is assembled into the
same world-state format as the hand-written cases and checked with every validator the
project has (invariants, cover-story consistency, accusation choices). It is written as a
case directory with status ``draft``; Phase 5's Verifier promotes it to the playable pool.
"""

from __future__ import annotations

import json
import random
import re
import time
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

from whodunit.cases import CaseBundle, check_bundle
from whodunit.claims.checks import pair_conflict
from whodunit.claims.model import ClaimSpec, Predicate
from whodunit.claims.spoken_time import parse_spoken_time
from whodunit.claims.validate import check_cover_consistency
from whodunit.director.arcs import Arc, pick_arc
from whodunit.director.cover_plan import plan_cover
from whodunit.director.drafts import (
    BeatDraft,
    BeatsDraft,
    CastDraft,
    CoverPhrasingDraft,
    DecoysDraft,
    EvidenceDraft,
    EvidenceSetDraft,
    MapDraft,
    PremiseDraft,
)
from whodunit.director.timeline import present_at, schedule, witnesses_for
from whodunit.game.accusation import AccusationOptions
from whodunit.llm.gateway import LLMError, LLMGateway, Message
from whodunit.llm.roles import Role
from whodunit.suspects.cover import CoverStories, check_cover_stories
from whodunit.world.clock import CaseClock
from whodunit.world.invariants import check_world
from whodunit.world.models import EventKind, WorldState

MAX_METHOD_WORDS = 10
"""Methods are accusation choices: long, detailed ones stand out among the decoys."""
MAX_ATTEMPTS = 3
GATE_ATTEMPTS = 2
"""Spec gate: every stage must pass within two attempts."""

T = TypeVar("T", bound=BaseModel)

SYSTEM = """You are the Director of a murder-mystery game. You design fair, solvable mysteries:
every suspect has a believable reason to lie, the killer leaves physical traces, and the truth
can be reached by questioning and searching. Be original: invent your own people and places,
never reuse famous detective stories. Reply with JSON only."""


def _stems(text: str) -> set[str]:
    """Crude word stems (first 4 letters of longer words): 'sells' ~ 'selling'."""
    return {w[:4] for w in re.findall(r"[a-z]+", text.lower()) if len(w) >= 4}


def _reachable(adjacency: dict[str, set[str]], start: str) -> set[str]:
    reached, frontier = {start}, [start]
    while frontier:
        for nxt in adjacency[frontier.pop()]:
            if nxt not in reached:
                reached.add(nxt)
                frontier.append(nxt)
    return reached


def _dedupe_ids(items: list) -> list:
    """Give repeated evidence ids a numeric suffix instead of rejecting the whole list."""
    seen: dict[str, int] = {}
    for item in items:
        if item.id in seen:
            seen[item.id] += 1
            item.id = f"{item.id}_{seen[item.id]}"
        else:
            seen[item.id] = 0
    return items


def slug(text: str, prefix: str = "x") -> str:
    s = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    if not s or not s[0].isalpha():
        s = f"{prefix}_{s}".strip("_")
    return s[:40]


class GenerationError(Exception):
    def __init__(self, stage: str, problems: list[str]):
        self.stage = stage
        self.problems = problems
        super().__init__(f"stage {stage!r} failed: {'; '.join(problems[:3])}")


@dataclass
class StageLog:
    name: str
    attempts: int = 0
    problems: list[list[str]] = field(default_factory=list)
    models: list[str] = field(default_factory=list)


@dataclass
class GenerationResult:
    ok: bool
    seed: int
    arc: str
    case_id: str | None = None
    case_dir: str | None = None
    stages: dict[str, StageLog] = field(default_factory=dict)
    error: str | None = None
    elapsed_s: float = 0.0

    @property
    def within_gate(self) -> bool:
        """Spec Phase 4 gate: valid, and every stage passed within two attempts."""
        return self.ok and all(s.attempts <= GATE_ATTEMPTS for s in self.stages.values())

    def to_json(self) -> dict[str, Any]:
        return {**asdict(self), "within_gate": self.within_gate}


@dataclass
class _Plan:
    """Everything decided so far, stage by stage."""

    seed: int
    arc: Arc
    theme: str
    clock: CaseClock = field(default_factory=lambda: CaseClock(start="18:00", step_minutes=5))
    premise: PremiseDraft | None = None
    victim_id: str = ""
    cast: CastDraft | None = None
    killer_id: str = ""
    rooms: dict[str, str] = field(default_factory=dict)
    room_desc: dict[str, str] = field(default_factory=dict)
    adjacency: dict[str, set[str]] = field(default_factory=dict)
    visibility: dict[str, set[str]] = field(default_factory=dict)
    crime_room: str = ""
    beats: list[BeatDraft] = field(default_factory=list)
    times: dict[str, tuple[int, int]] = field(default_factory=dict)
    evidence: EvidenceSetDraft | None = None


class Director:
    def __init__(
        self,
        gateway: LLMGateway,
        *,
        out_dir: Path,
        n_suspects: int = 5,
        on_progress=None,
    ):
        self.gateway = gateway
        self.out_dir = Path(out_dir)
        self.n_suspects = n_suspects
        self.on_progress = on_progress
        """Optional ``async (line: str) -> None`` called as each stage starts and retries."""
        self._world: WorldState | None = None

    # --- public ------------------------------------------------------------------------

    async def generate(
        self, *, seed: int | None = None, theme: str | None = None
    ) -> GenerationResult:
        seed = seed if seed is not None else random.randrange(1, 10**6)
        arc = pick_arc(seed)
        plan = _Plan(seed=seed, arc=arc, theme=theme or "")
        result = GenerationResult(ok=False, seed=seed, arc=arc.id)
        started = time.perf_counter()
        try:
            await self._premise(plan, result)
            await self._cast(plan, result)
            await self._map(plan, result)
            await self._beats(plan, result)
            await self._evidence(plan, result)
            world = self._world
            covers = await self._covers(plan, world, result)
            accusation = await self._accusation(plan, world, result)
            bundle = CaseBundle(
                path=self.out_dir / world.case.id,
                world=world,
                covers=covers,
                accusation=accusation,
            )
            problems = check_bundle(bundle)
            if problems:
                raise GenerationError("final", problems)
            self._write(bundle, result)
            result.ok = True
            result.case_id = world.case.id
            result.case_dir = str(bundle.path)
        except GenerationError as exc:
            result.error = str(exc)
        result.elapsed_s = round(time.perf_counter() - started, 1)
        return result

    # --- stage runner --------------------------------------------------------------------

    async def _stage(
        self,
        result: GenerationResult,
        name: str,
        schema: type[T],
        prompt: str,
        accept,
        *,
        role: Role = Role.DIRECTOR,
        max_tokens: int = 4_000,
    ):
        log = result.stages.setdefault(name, StageLog(name))
        feedback: list[str] = []
        for _ in range(MAX_ATTEMPTS):
            log.attempts += 1
            if self.on_progress:
                await self.on_progress(
                    f"{name}: attempt {log.attempts}" + (" (fixing problems)" if feedback else "")
                )
            user = prompt
            if feedback:
                user += "\n\nYOUR PREVIOUS ANSWER WAS REJECTED. Fix these problems:\n" + "\n".join(
                    f"- {p}" for p in feedback
                )
            try:
                response = await self.gateway.complete(
                    role,
                    [Message(role="system", content=SYSTEM), Message(role="user", content=user)],
                    response_model=schema,
                    max_tokens=max_tokens,
                )
            except LLMError as exc:
                feedback = [f"model error: {str(exc)[:300]}"]
                log.problems.append(feedback)
                continue
            log.models.append(response.model)
            value, problems = accept(response.parsed)
            log.problems.append(problems)
            if not problems:
                return value
            feedback = problems
        raise GenerationError(name, feedback)

    # --- 1. premise --------------------------------------------------------------------

    async def _premise(self, plan: _Plan, result: GenerationResult) -> None:
        theme = plan.theme or "a closed circle of suspects in an isolated house, any era"
        prompt = f"""Design the premise of a new murder mystery.
Theme or request: {theme}
Story arc: "{plan.arc.name}". The killer's motive: {plan.arc.killer_motive}.
What happened tonight: {plan.arc.trigger}.
Variety seed: {plan.seed} (use it to vary names, era and place).

The method must be something one person can do alone in a few minutes, and must leave physical
traces someone could find (a residue, a dropped object, a stain). Write "method" as a plain phrase
of at most 8 words, like "cyanide in the brandy decanter" or "struck with a fire iron". Do not
describe the traces in it: players choose the method from a list, and detail would give it away."""

        def accept(d: PremiseDraft):
            problems = []
            if not d.victim_name.strip():
                problems.append("the victim needs a name")
            d.method = d.method.strip().rstrip(".")
            if len(d.method.split()) > MAX_METHOD_WORDS:
                problems.append(
                    f"'method' must be at most {MAX_METHOD_WORDS} words, e.g. "
                    "'cyanide in the brandy decanter'; leave the traces out"
                )
            return d, problems

        plan.premise = await self._stage(
            result, "premise", PremiseDraft, prompt, accept, max_tokens=2_000
        )
        plan.victim_id = slug(plan.premise.victim_name.split()[-1], "victim")

    # --- 2. cast -----------------------------------------------------------------------

    async def _cast(self, plan: _Plan, result: GenerationResult) -> None:
        p = plan.premise
        prompt = f"""Premise: {p.title}. {p.setting}, {p.era}. Tone: {p.tone}.
Victim: {p.victim_name}, {p.victim_role}. Method: {p.method}. Motive: {p.motive}

Create exactly {self.n_suspects} suspects (the victim is NOT one of them). Exactly one is the killer
(is_killer: true); the killer's secret is that they {plan.arc.killer_secret}.
Every suspect needs an apparent motive (why the detective might suspect them) and a different
shameful secret that is NOT the murder: an affair, a theft, a debt, a hidden past, a lie about
who they are. Vary composure between 0.3 (nervous) and 0.8 (cool).
Give 5 to 10 relationships between suspects, or with the victim (use id "{plan.victim_id}")."""

        def accept(d: CastDraft):
            problems = []
            seen: set[str] = set()
            for s in d.suspects:
                s.id = slug(s.id or s.name, "suspect")
                if s.id in seen or s.id == plan.victim_id:
                    s.id = slug(f"{s.id}_{len(seen)}")
                seen.add(s.id)
                if not s.secret.strip():
                    problems.append(f"{s.name} needs a secret")
                if not s.apparent_motive.strip():
                    problems.append(f"{s.name} needs an apparent motive")
            if len(d.suspects) != self.n_suspects:
                problems.append(
                    f"there must be exactly {self.n_suspects} suspects, got {len(d.suspects)}"
                )
            killers = [s for s in d.suspects if s.is_killer]
            if len(killers) != 1:
                problems.append(f"exactly one suspect must have is_killer true, got {len(killers)}")
            known = seen | {plan.victim_id}
            d.relationships = [
                r
                for r in d.relationships
                if slug(r.from_id) in known
                and slug(r.to_id) in known
                and slug(r.from_id) != slug(r.to_id)
            ]
            for r in d.relationships:
                r.from_id, r.to_id = slug(r.from_id), slug(r.to_id)
            return d, problems

        plan.cast = await self._stage(result, "cast", CastDraft, prompt, accept)
        plan.killer_id = next(s.id for s in plan.cast.suspects if s.is_killer)

    # --- 3. map ------------------------------------------------------------------------

    async def _map(self, plan: _Plan, result: GenerationResult) -> None:
        p = plan.premise
        prompt = f"""Setting: {p.setting}, {p.era}. Victim: {p.victim_name}, {p.victim_role}. Method: {p.method}.
Suspects: {", ".join(f"{s.name} ({s.role})" for s in plan.cast.suspects)}.

Design the floor plan where the evening takes place: 7 to 10 rooms (an outdoor space counts),
connected by doors so every room can be reached. Add 2 to 5 sightlines (windows, archways) from
one room into another. Choose the crime room. Room ids are lowercase_snake_case."""

        def accept(d: MapDraft):
            problems = []
            rooms = {slug(r.id or r.name, "room"): r for r in d.rooms}
            if not 6 <= len(rooms) <= 12:
                problems.append(f"use 7 to 10 rooms, got {len(rooms)}")
            adjacency: dict[str, set[str]] = {r: set() for r in rooms}
            for a, b in d.doors:
                a, b = slug(a), slug(b)
                if a in rooms and b in rooms and a != b:
                    adjacency[a].add(b)
                    adjacency[b].add(a)  # doors work both ways
                else:
                    problems.append(f"door {a}-{b} names a room that does not exist")
            visibility: dict[str, set[str]] = defaultdict(set)
            for a, b in d.sightlines:
                a, b = slug(a), slug(b)
                if a in rooms and b in rooms and a != b:
                    visibility[a].add(b)
            if rooms:
                # Safe repair: a room nobody can reach gets a door to the house.
                start = max(rooms, key=lambda r: len(adjacency[r]))
                reached = _reachable(adjacency, start)
                for orphan in sorted(set(rooms) - reached):
                    if orphan in reached:
                        continue
                    hub = max(sorted(reached), key=lambda r: len(adjacency[r]))
                    adjacency[orphan].add(hub)
                    adjacency[hub].add(orphan)
                    reached = _reachable(adjacency, start)
            crime = slug(d.crime_room)
            if crime not in rooms:
                problems.append(f"crime_room {d.crime_room!r} is not one of the rooms")
            return (rooms, adjacency, dict(visibility), crime), problems

        rooms, adjacency, visibility, crime = await self._stage(
            result, "map", MapDraft, prompt, accept
        )
        plan.rooms = {rid: r.name for rid, r in rooms.items()}
        plan.room_desc = {rid: r.description for rid, r in rooms.items()}
        plan.adjacency = adjacency
        plan.visibility = visibility
        plan.crime_room = crime

    # --- 4. beats + CP-SAT ---------------------------------------------------------------

    async def _beats(self, plan: _Plan, result: GenerationResult) -> None:
        p, cast = plan.premise, plan.cast
        killer = next(s for s in cast.suspects if s.is_killer)
        doors = sorted({tuple(sorted((a, b))) for a, bs in plan.adjacency.items() for b in bs})
        sightlines = ", ".join(
            f"{a}->{b}" for a, bs in sorted(plan.visibility.items()) for b in sorted(bs)
        )
        prompt = f"""Premise: {p.title}. Victim {plan.victim_id} ({p.victim_name}). Method: {p.method}.
The killer is {killer.id} ({killer.name}). Tonight: {plan.arc.trigger}.

PEOPLE (id: role; secret):
{chr(10).join(f"- {s.id}: {s.role}; secret: {s.secret}" for s in cast.suspects)}
- {plan.victim_id}: the victim

ROOMS: {", ".join(f"{rid} ({name})" for rid, name in plan.rooms.items())}
DOORS: {", ".join(f"{a}-{b}" for a, b in doors)}
SIGHTLINES (from the first room you can see into the second): {sightlines or "none"}
CRIME ROOM: {plan.crime_room}

Write the evening as 14 to 22 beats between 19:00 and 23:00. Each beat: who is where, doing what,
roughly when ("around", HH:MM) and for how many minutes. Rules:
- exactly one beat of kind "crime": in {plan.crime_room}, participants just ["{killer.id}"] (add
  "{plan.victim_id}" only if the method needs the victim present), lasting 3 to 10 minutes;
- exactly one beat of kind "discovery": in {plan.crime_room}, an innocent suspect finds the body,
  at least 30 minutes after the crime;
- every suspect appears in 3 to 5 beats, so each has whereabouts to lie or tell the truth about;
- one beat where the killer's motive comes to a head tonight (secret_of: "{killer.id}");
- for EACH suspect, one beat where they act on their secret, alone or with one other person, with
  secret_of set to their id. Checklist, one line each:
{chr(10).join(f'  [ ] secret_of "{s.id}": {s.secret}' for s in cast.suspects)}
- one "movement" beat of the killer heading towards the crime room shortly before the crime;
- the victim appears in 2 or more beats before the crime; nobody else is in {plan.crime_room}
  during the crime;
- give the detective witnesses: in 2 or 3 places, have someone in a room with a sightline busy
  at the same time as a revealing beat in the room they can see (a secret meeting glimpsed from
  a window, the killer seen heading somewhere). Never let anyone see the crime itself.
Times are approximate: a solver will fix exact times so nobody is in two places at once."""

        people = {s.id for s in cast.suspects} | {plan.victim_id}

        def accept(d: BeatsDraft):
            problems = []
            seen: set[str] = set()
            for b in d.beats:
                b.id = slug(b.id, "beat")
                if b.id in seen:
                    b.id = f"{b.id}_{len(seen)}"
                seen.add(b.id)
                b.room = slug(b.room)
                b.participants = list(dict.fromkeys(slug(x) for x in b.participants))
                if b.secret_of:
                    b.secret_of = slug(b.secret_of)
                if b.room not in plan.rooms:
                    problems.append(f"beat {b.id}: room {b.room!r} does not exist")
                unknown = [x for x in b.participants if x not in people]
                if unknown:
                    problems.append(f"beat {b.id}: unknown people {unknown}")
                parsed = parse_spoken_time(b.around)
                if parsed is None:
                    problems.append(f"beat {b.id}: 'around' must be HH:MM, got {b.around!r}")
                else:
                    b.around = parsed
            crimes = [b for b in d.beats if b.kind == "crime"]
            finds = [b for b in d.beats if b.kind == "discovery"]
            if len(finds) > 1:
                # Safe repair: keep the discovery an innocent makes in the crime room; any
                # other "discovery" is an ordinary beat.
                keep = next(
                    (
                        f
                        for f in finds
                        if f.room == plan.crime_room
                        and plan.killer_id not in f.participants
                        and plan.victim_id not in f.participants
                    ),
                    finds[0],
                )
                for f in finds:
                    if f is not keep:
                        f.kind = "activity"
                finds = [keep]
            for s in cast.suspects:
                if any(b.secret_of == s.id for b in d.beats):
                    continue
                # Safe repair: the model forgot the tag; use their most private beat.
                private = [
                    b
                    for b in d.beats
                    if s.id in b.participants
                    and b.kind in {"activity", "conversation", "movement"}
                    and len(b.participants) <= 2
                    and not b.secret_of
                ]
                if private:
                    secret_words = _stems(s.secret)
                    best = max(
                        private,
                        key=lambda b: (
                            len(secret_words & _stems(f"{b.id} {b.description}")),
                            -b.minutes,  # secrets are usually brief
                        ),
                    )
                    best.secret_of = s.id
            if len(crimes) != 1:
                problems.append(f"need exactly one crime beat, got {len(crimes)}")
            elif plan.killer_id not in crimes[0].participants or crimes[0].room != plan.crime_room:
                problems.append(f"the crime beat must be the killer in {plan.crime_room}")
            elif set(crimes[0].participants) - {plan.killer_id, plan.victim_id}:
                problems.append("only the killer (and the victim) may take part in the crime beat")
            if len(finds) != 1:
                problems.append(f"need exactly one discovery beat, got {len(finds)}")
            elif finds[0].room != plan.crime_room or plan.killer_id in finds[0].participants:
                problems.append("the body is discovered in the crime room by an innocent suspect")
            elif plan.victim_id in finds[0].participants:
                problems.append("the victim cannot take part in the discovery")
            for s in cast.suspects:
                mine = [b for b in d.beats if s.id in b.participants]
                if len(mine) < 2:
                    problems.append(f"{s.id} must appear in at least 2 beats, got {len(mine)}")
                if not any(b.secret_of == s.id for b in d.beats):
                    problems.append(f"{s.id} needs a beat with secret_of '{s.id}'")
            if problems:
                return d, problems
            sched = schedule(
                d.beats,
                plan.adjacency,
                plan.visibility,
                plan.clock,
                victim_id=plan.victim_id,
                killer_id=plan.killer_id,
            )
            return (d.beats, sched.times), sched.problems

        plan.beats, plan.times = await self._stage(
            result, "beats", BeatsDraft, prompt, accept, max_tokens=6_000
        )

    # --- 5. evidence -------------------------------------------------------------------

    async def _evidence(self, plan: _Plan, result: GenerationResult) -> None:
        wall = plan.clock.to_wall
        listing = "\n".join(
            f"- {b.id} [{b.kind}] {wall(plan.times[b.id][0])}-{wall(plan.times[b.id][1])} in {b.room}"
            f" with {b.participants}"
            + (f" (secret of {b.secret_of})" if b.secret_of else "")
            + f": {b.description}"
            for b in sorted(plan.beats, key=lambda b: plan.times[b.id][0])
        )
        innocents = [s.id for s in plan.cast.suspects if not s.is_killer]
        crime_beat = next(b for b in plan.beats if b.kind == "crime")
        killer_other = [
            b.id
            for b in plan.beats
            if plan.killer_id in b.participants and b.kind not in {"crime", "discovery"}
        ]
        herrings = "\n".join(
            f"  [ ] a red herring implicating {s}, from beat "
            + (" or ".join(b.id for b in plan.beats if b.secret_of == s) or "any of their beats")
            for s in innocents
        )
        prompt = f"""Method: {plan.premise.method}. Killer: {plan.killer_id}.

THE EVENING (exact times):
{listing}

Place 8 to 12 pieces of physical evidence. Each item is left by one beat (its id) and is found in
that beat's room. "implicates" may only list people who took part in that beat.
Your list MUST satisfy every line of this checklist:
  [ ] an item from beat {crime_beat.id} that shows the method ({plan.premise.method})
  [ ] another item from beat {crime_beat.id} that implicates {plan.killer_id}
  [ ] an item implicating {plan.killer_id} from one of: {", ".join(killer_other)}
{herrings}
Mark the one or two most damning items hidden: true (found only by a thorough search).
Use a different id for every item."""

        beats = {b.id: b for b in plan.beats}

        def accept(d: EvidenceSetDraft):
            problems = []
            for ev in d.items:
                ev.id = slug(ev.id, "ev")
                ev.beat = slug(ev.beat)
                ev.room = slug(ev.room)
                b = beats.get(ev.beat)
                if b is None:
                    problems.append(f"evidence {ev.id}: no beat {ev.beat!r}")
                    continue
                if ev.room not in plan.rooms or (
                    ev.room != b.room and ev.room not in plan.adjacency[b.room]
                ):
                    ev.room = b.room  # repair: a trace is found where it was made
                ev.implicates = [slug(x) for x in ev.implicates if slug(x) in b.participants]
            crime = next(b for b in plan.beats if b.kind == "crime")
            from_crime = [ev for ev in d.items if ev.beat == crime.id]
            if len(from_crime) == 1:
                # Safe repair: the method is known, so its trace at the scene can be added.
                d.items.append(
                    EvidenceDraft(
                        id="method_trace",
                        beat=crime.id,
                        room=crime.room,
                        kind="trace",
                        description=f"Traces at the scene that point to {plan.premise.method}.",
                    )
                )
                from_crime = [ev for ev in d.items if ev.beat == crime.id]
            if len(from_crime) < 2:
                problems.append("the crime beat must leave at least 2 pieces of evidence")
            d.items = _dedupe_ids(d.items)
            trails = {ev.beat for ev in d.items if plan.killer_id in ev.implicates}
            if len(trails) < 2:
                problems.append(
                    f"evidence implicating {plan.killer_id} must come from at least 2 different beats"
                )
            for s in innocents:
                if not any(s in ev.implicates for ev in d.items):
                    problems.append(f"add a red herring implicating {s}")
            if len({ev.id for ev in d.items}) != len(d.items):
                problems.append("evidence ids must be unique")
            if problems:
                return d, problems
            # Assemble the whole case now: any invariant it breaks is this stage's to fix.
            plan.evidence = d
            try:
                world = self._assemble(plan)
            except GenerationError as exc:
                return d, exc.problems
            return (d, world), []

        plan.evidence, self._world = await self._stage(
            result, "evidence", EvidenceSetDraft, prompt, accept
        )

    # --- assembly ----------------------------------------------------------------------

    def _assemble(self, plan: _Plan, covers: CoverStories | None = None) -> WorldState:
        p, cast, clock = plan.premise, plan.cast, plan.clock
        wall = clock.to_wall
        killer = next(s for s in cast.suspects if s.is_killer)
        crime = next(b for b in plan.beats if b.kind == "crime")
        finding = next(b for b in plan.beats if b.kind == "discovery")
        eid = {b.id: f"e_{b.id}" for b in plan.beats}

        secrets = []
        for s in cast.suspects:
            related = [eid[b.id] for b in plan.beats if b.secret_of == s.id]
            secrets.append(
                {
                    "id": f"s_{s.id}",
                    "owner_id": s.id,
                    "content": s.secret,
                    "related_event_ids": related,
                    "shame_level": s.shame,
                }  # fmt: skip
            )
        approach = [
            eid[b.id]
            for b in plan.beats
            if plan.killer_id in b.participants
            and b.kind == "movement"
            and plan.times[b.id][1] <= plan.times[crime.id][0]
        ]
        secrets.append(
            {
                "id": f"s_{plan.killer_id}_murder",
                "owner_id": plan.killer_id,
                "content": f"{killer.name} killed {p.victim_name}: {p.method}.",
                "related_event_ids": [eid[crime.id], *approach],
                "shame_level": 1.0,
            }
        )
        secret_ids = defaultdict(list)
        for s in secrets:
            secret_ids[s["owner_id"]].append(s["id"])

        seen_by = witnesses_for(plan.beats, plan.times, plan.visibility)
        events = [
            {
                "id": eid[b.id],
                "t_start": wall(plan.times[b.id][0]),
                "t_end": wall(plan.times[b.id][1]),
                "location_id": b.room,
                "participants": b.participants,
                "kind": b.kind,
                "description": b.description,
                "witnesses": [w for w in seen_by[b.id] if w != plan.victim_id],
            }
            for b in plan.beats
        ]
        # The body is found with a scream the whole house hears.
        scream_at = plan.times[finding.id][0]
        hearers = present_at(plan.beats, plan.times, scream_at) - set(finding.participants)
        events.append(
            {
                "id": "e_scream",
                "t_start": wall(scream_at),
                "t_end": wall(scream_at),
                "location_id": plan.crime_room,
                "participants": finding.participants[:1],
                "kind": "sound",
                "loud": True,
                "description": f"A scream from the direction of the {plan.rooms[plan.crime_room]}.",
                "witnesses": sorted(hearers - {plan.victim_id}),
            }
        )

        data = {
            "case": {
                "id": f"c_gen_{plan.seed}",
                "seed": plan.seed,
                "theme": f"{p.setting}, {p.era}",
                "difficulty": "normal",
                "victim_id": plan.victim_id,
                "killer_id": plan.killer_id,
                "method": p.method,
                "motive": p.motive,
                "status": "draft",
            },
            "clock": clock.model_dump(),
            "characters": [
                {
                    "id": plan.victim_id,
                    "name": p.victim_name,
                    "role": p.victim_role,
                    "personality_traits": p.victim_traits,
                }  # fmt: skip
            ]
            + [
                {
                    "id": s.id,
                    "name": s.name,
                    "role": s.role,
                    "personality_traits": s.traits,
                    "speech_style": s.speech,
                    "secrets": secret_ids[s.id],
                    "motive_strength": 0.9 if s.is_killer else 0.5,
                }
                for s in cast.suspects
            ],
            "locations": [
                {
                    "id": rid,
                    "name": name,
                    "description": plan.room_desc.get(rid, ""),
                    "adjacency": sorted(plan.adjacency[rid]),
                    "visibility": sorted(plan.visibility.get(rid, set())),
                }
                for rid, name in plan.rooms.items()
            ],
            "events": events,
            "evidence": [
                {
                    "id": f"ev_{ev.id}" if not ev.id.startswith("ev_") else ev.id,
                    "location_id": ev.room,
                    "kind": ev.kind,
                    "description": ev.description,
                    "implicates": ev.implicates,
                    "derived_from_event_id": eid[ev.beat],
                    "hidden": ev.hidden,
                }
                for ev in plan.evidence.items
            ],
            "secrets": secrets,
            "relationships": [
                {"from_id": r.from_id, "to_id": r.to_id, "kind": r.kind, "sentiment": r.sentiment}
                for r in cast.relationships
            ],
        }
        world = WorldState.model_validate(data)
        violations = check_world(world)
        if violations:
            raise GenerationError("assembly", [str(v) for v in violations])
        return world

    # --- 6. cover stories: planned by code, phrased by the planner ------------------------

    async def _covers(
        self, plan: _Plan, world: WorldState, result: GenerationResult
    ) -> CoverStories:
        """Code plans each alibi so it is valid by construction; the planner model only
        puts the planned claims into the suspect's own words."""
        stories = {}
        for s in plan.cast.suspects:
            planned = plan_cover(world, s.id, self._guarded(world, s.id))
            hides = [sec.id for sec in world.secrets_of(s.id)]
            if not planned:
                stories[s.id] = {
                    "hides": hides,
                    "notes": "Your secret is not tied to a place tonight: deny it if asked.",
                    "composure": s.composure,
                    "claims": [],
                }
                continue
            plain = "\n".join(f"{i + 1}. {c['text']}" for i, c in enumerate(planned))
            prompt = f"""{s.name} ({s.role}) will tell the police this story tonight. Their manner of speech:
{s.speech or "plain"}. Their personality: {", ".join(s.traits) or "ordinary"}.

Rewrite each numbered line in {s.name}'s own voice: same places, same times, same meaning,
first person, one sentence each, in the same order. Then add one or two sentences of notes on
how {s.name} should hold this story under questioning.

{plain}"""

            def accept(d: CoverPhrasingDraft, s=s, planned=planned, hides=hides):
                lines = d.lines if len(d.lines) == len(planned) else [c["text"] for c in planned]
                claims = [
                    {**c, "text": line.strip() or c["text"]}
                    for c, line in zip(planned, lines, strict=True)
                ]
                story = {
                    "hides": hides,
                    "notes": d.notes,
                    "composure": s.composure,
                    "claims": claims,
                }
                single = CoverStories.model_validate(
                    {"case_id": world.case.id, "suspects": {s.id: story}}
                )
                problems = [
                    p for p in check_cover_stories(world, single) if "has no cover story" not in p
                ]
                problems += check_cover_consistency(world, single)
                # Safety net: the plan should always hide every secret moment.
                specs = [ClaimSpec(**{k: v for k, v in c.items() if k != "text"}) for c in claims]
                for e in self._guarded(world, s.id):
                    there = ClaimSpec(
                        subject_id=s.id, predicate=Predicate.LOCATED_AT, object=e.location_id,
                        t_start=e.t_start, t_end=e.t_end,
                    )  # fmt: skip
                    if not any(pair_conflict(world, there, c) for c in specs):
                        problems.append(
                            f"cover plan bug: does not hide {e.location_id} {e.t_start}-{e.t_end}"
                        )
                return story, problems

            stories[s.id] = await self._stage(
                result,
                f"cover:{s.id}",
                CoverPhrasingDraft,
                prompt,
                accept,
                role=Role.PLANNER,
                max_tokens=1_500,
            )
        return CoverStories.model_validate({"case_id": world.case.id, "suspects": stories})

    def _guarded(self, world: WorldState, suspect_id: str):
        """Events a cover story must hide: the suspect's own secret events, and for the
        killer the crime and the approach. Shared scenes (a dinner) are not secret."""
        out = []
        for sec in world.secrets_of(suspect_id):
            for event_id in sec.related_event_ids:
                e = world.event(event_id)
                if (
                    suspect_id in e.participants
                    and e.kind
                    in {
                        EventKind.CRIME,
                        EventKind.MOVEMENT,
                        EventKind.CONVERSATION,
                        EventKind.ACTIVITY,
                    }
                    and len(e.participants) <= 2
                ):
                    out.append(e)
        return out

    # --- 7. accusation -----------------------------------------------------------------

    async def _accusation(
        self, plan: _Plan, world: WorldState, result: GenerationResult
    ) -> AccusationOptions:
        true_method = world.case.method
        prompt = f"""The victim died by: {true_method}. Setting: {world.case.theme}.
Give 4 other plausible methods of death a detective might wrongly suspect in this setting. Each is
a plain phrase of 3 to 8 words in exactly the same style as the true one, everyday and believable
(no traps, no fantastic devices). None may be the true method."""

        def accept(d: DecoysDraft):
            decoys = [
                m.strip()
                for m in d.methods
                if m.strip() and m.strip().lower() != true_method.lower()
            ]
            decoys = list(dict.fromkeys(decoys))[:4]
            # A decoy much longer or shorter than the truth gives the answer away.
            decoys = [m.rstrip(".") for m in decoys if len(m.split()) <= MAX_METHOD_WORDS]
            problems = (
                []
                if len(decoys) >= 3
                else [f"give at least 3 distinct wrong methods of at most {MAX_METHOD_WORDS} words"]
            )
            return decoys, problems

        decoys = await self._stage(
            result, "accusation", DecoysDraft, prompt, accept, max_tokens=1_000
        )
        rng = random.Random(plan.seed)
        methods = [true_method, *decoys]
        rng.shuffle(methods)
        motives = [world.case.motive] + [
            s.apparent_motive for s in plan.cast.suspects if not s.is_killer and s.apparent_motive
        ]
        motives = list(dict.fromkeys(motives))
        rng.shuffle(motives)
        return AccusationOptions(
            case_id=world.case.id, methods=tuple(methods), motives=tuple(motives)
        )

    # --- output ------------------------------------------------------------------------

    def _write(self, bundle: CaseBundle, result: GenerationResult) -> None:
        bundle.path.mkdir(parents=True, exist_ok=True)

        def dump(name: str, model: BaseModel) -> None:
            (bundle.path / name).write_text(
                json.dumps(model.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

        dump("case.json", bundle.world)
        dump("cover_stories.json", bundle.covers)
        dump("accusation.json", bundle.accusation)
        (bundle.path / "generation.json").write_text(
            json.dumps(result.to_json(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
