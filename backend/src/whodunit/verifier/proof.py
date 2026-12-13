"""Symbolic solvability proof (spec: before any agent plays, a symbolic check confirms the
case is deducible in principle).

From the ground truth, collect every fact a detective can reach:
  * evidence: every item, by searching (hidden items by searching twice);
  * testimony: what each suspect will say truthfully, i.e. every event they know that their
    cover story does not hide; a witness truthfully reports who they saw.
Then classify facts by what they bear on:
  * crime   evidence left by the crime itself;
  * approach the killer's movements toward the crime (evidence, or a witness who saw them);
  * motive  evidence or testimony from the killer's motive events.

The case is solvable when:
  * some crime or approach fact points to the killer (the killer can be identified);
  * no crime or approach fact points to an innocent (no innocent is framed by the crime
    itself; red herrings must come from their own secrets);
  * the method can be found (a trace left by the crime) and so can the motive.
Every distinct fact pointing to the killer is a clue path; a case with fewer than two that
come from the crime or the approach is fragile (the spec asks for two distinct paths).

Why not "every innocent has a corroborated alibi"? Real mysteries do not need it: even the
hand-written case has innocents alone at the time of the murder. It is solved by what
points to the killer, which is what this proof checks.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from whodunit.claims.checks import pair_conflict
from whodunit.claims.model import ClaimSpec, Predicate
from whodunit.suspects.cover import CoverStories
from whodunit.world.models import Event, EventKind, WorldState

CRIME, APPROACH, MOTIVE, OTHER = "crime", "approach", "motive", "other"


@dataclass(frozen=True)
class Fact:
    id: str
    source: str
    """'evidence' or 'testimony'."""
    bears_on: str
    """crime / approach / motive / other."""
    points_to: tuple[str, ...]
    detail: str
    cost: int
    """Fewest actions to reach it: a search is 2, a hidden item 4, a question 1."""


@dataclass
class Proof:
    solvable: bool
    killer_paths: list[Fact] = field(default_factory=list)
    method_facts: list[Fact] = field(default_factory=list)
    motive_facts: list[Fact] = field(default_factory=list)
    framed_innocents: dict[str, list[str]] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    facts: list[Fact] = field(default_factory=list)

    @property
    def identifying_paths(self) -> list[Fact]:
        """Paths that name the killer from the crime or the approach (a motive alone
        says who had reason, not who did it)."""
        return [f for f in self.killer_paths if f.bears_on in {CRIME, APPROACH}]

    @property
    def fragile(self) -> bool:
        """Spec: at least two distinct clue paths to the killer."""
        return len(self.identifying_paths) < 2

    @property
    def cheapest_solution(self) -> int | None:
        """Fewest actions to hold a killer path, a method fact and a motive fact."""
        if not (self.killer_paths and self.method_facts and self.motive_facts):
            return None
        return (
            min(f.cost for f in self.killer_paths)
            + min(f.cost for f in self.method_facts)
            + min(f.cost for f in self.motive_facts)
        )


def _murder_events(world: WorldState) -> tuple[set[str], set[str], set[str]]:
    """(crime event ids, approach event ids, motive event ids) for the killer."""
    killer = world.case.killer_id
    crime = {e.id for e in world.events_of_kind(EventKind.CRIME)}
    approach, motive = set(), set()
    for secret in world.secrets_of(killer):
        related = set(secret.related_event_ids)
        if related & crime:  # the murder secret: its other events are the approach
            approach |= related - crime
        else:
            motive |= related
    approach = {e for e in approach if killer in world.event(e).participants}
    motive -= crime | approach
    return crime, approach, motive


def _hidden_by_cover(world: WorldState, covers: CoverStories, suspect_id: str, e: Event) -> bool:
    """Does this suspect's cover story deny being at this event?"""
    if suspect_id not in covers.suspects or suspect_id not in e.participants:
        return False
    there = ClaimSpec(
        subject_id=suspect_id,
        predicate=Predicate.LOCATED_AT,
        object=e.location_id,
        t_start=e.t_start,
        t_end=e.t_end,
    )
    return any(pair_conflict(world, there, c) for c in covers.for_suspect(suspect_id).claims)


def reachable_facts(world: WorldState, covers: CoverStories) -> list[Fact]:
    crime, approach, motive = _murder_events(world)

    def bears(event_id: str) -> str:
        if event_id in crime:
            return CRIME
        if event_id in approach:
            return APPROACH
        if event_id in motive:
            return MOTIVE
        return OTHER

    facts = [
        Fact(
            id=ev.id,
            source="evidence",
            bears_on=bears(ev.derived_from_event_id),
            points_to=tuple(ev.implicates),
            detail=ev.description,
            cost=4 if ev.hidden else 2,
        )
        for ev in world.evidence
    ]
    # Testimony: what a suspect saw others do, told truthfully unless their own cover
    # story hides where they were at the time.
    for e in world.events:
        for witness in e.witnesses:
            if witness not in {c.id for c in world.suspects}:
                continue
            vantage = [
                v
                for v in world.events_with(witness)
                if world.event_interval(v).overlaps(world.event_interval(e))
            ]
            if any(_hidden_by_cover(world, covers, witness, v) for v in vantage):
                continue  # they would have to admit where they were: they keep quiet
            facts.append(
                Fact(
                    id=f"saw:{witness}:{e.id}",
                    source="testimony",
                    bears_on=bears(e.id),
                    points_to=tuple(p for p in e.participants if p != world.case.victim_id),
                    detail=f"{witness} saw: {e.description}",
                    cost=1,
                )
            )
    # Testimony: what a suspect says about the killer's motive scene they took part in.
    for event_id in motive:
        e = world.event(event_id)
        for p in e.participants:
            if p in {world.case.killer_id, world.case.victim_id}:
                continue
            if not _hidden_by_cover(world, covers, p, e):
                facts.append(
                    Fact(
                        id=f"told:{p}:{e.id}",
                        source="testimony",
                        bears_on=MOTIVE,
                        points_to=(world.case.killer_id,),
                        detail=f"{p} was there: {e.description}",
                        cost=1,
                    )
                )
    return facts


def prove(world: WorldState, covers: CoverStories) -> Proof:
    killer = world.case.killer_id
    facts = reachable_facts(world, covers)
    proof = Proof(solvable=False, facts=facts)

    proof.killer_paths = [
        f for f in facts if f.bears_on in {CRIME, APPROACH, MOTIVE} and killer in f.points_to
    ]
    proof.method_facts = [f for f in facts if f.source == "evidence" and f.bears_on == CRIME]
    proof.motive_facts = [f for f in facts if f.bears_on == MOTIVE]
    for f in facts:
        if f.bears_on in {CRIME, APPROACH}:
            for s in f.points_to:
                if s != killer:
                    proof.framed_innocents.setdefault(s, []).append(f.id)

    if not any(f.bears_on in {CRIME, APPROACH} for f in proof.killer_paths):
        proof.problems.append("nothing left by the crime or the approach points to the killer")
    if proof.framed_innocents:
        proof.problems.append(
            "the crime itself points to innocents: "
            + ", ".join(f"{s} ({', '.join(ids)})" for s, ids in proof.framed_innocents.items())
        )
    if not proof.method_facts:
        proof.problems.append("no trace of the method can be found")
    if not proof.motive_facts:
        proof.problems.append("nothing reveals the killer's motive")
    proof.solvable = not proof.problems
    return proof
