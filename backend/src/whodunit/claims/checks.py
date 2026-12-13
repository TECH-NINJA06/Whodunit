"""The consistency engine's deterministic check layers.

    1. self       new claims vs the speaker's own public claims (and each other)
    2. evidence   new claims vs evidence the detective has shown
    3. cross      new claims vs other suspects' public claims (a warning, not a block:
                  liars are allowed to disagree)
    4. physical   travel time between rooms, what can be seen and heard from where

All pure functions over claims and the world graph. Layer 5, the LLM judge for free-form
claims, lives in ``claims.judge``.

A conflict is *blocking* when the reply cannot be sent as is; non-blocking conflicts are
risks the suspect is told about so it can pick a smarter lie.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from whodunit.claims.model import ENTITY_OBJECT, Claim, ClaimSpec, Modality, Predicate
from whodunit.claims.timing import clash, evening, is_point, span, tolerance
from whodunit.world import graph
from whodunit.world.models import EventKind, Evidence, WorldState


class Layer(StrEnum):
    SELF = "self"
    EVIDENCE = "evidence"
    CROSS = "cross"
    PHYSICAL = "physical"
    SECRET = "secret"  # engine-side guard: a true detail that would give a secret away
    JUDGE = "judge"


class Conflict(BaseModel):
    model_config = ConfigDict(frozen=True)

    layer: Layer
    code: str
    new_index: int
    """Which of the new claims (position in the batch) is in conflict."""
    with_claim_id: str | None = None
    with_new_index: int | None = None
    with_evidence_id: str | None = None
    reason: str
    blocking: bool = True


# --- matching --------------------------------------------------------------------------


def same_fact(a: ClaimSpec, b: ClaimSpec) -> bool:
    """Do two claims talk about the same fact (ignoring time and modality)?"""
    if a.subject_id != b.subject_id or a.predicate is not b.predicate:
        return False
    if a.predicate is Predicate.LOCATED_AT:
        return bool(a.objects & b.objects)
    if a.predicate in ENTITY_OBJECT:
        return a.object == b.object
    return bool(a.object_key) and a.object_key == b.object_key


def _times_clash_for_denial(world: WorldState, asserted: ClaimSpec, denied: ClaimSpec) -> bool:
    deny_span = span(world, denied)
    if deny_span is None:
        return True  # "never, tonight" denies every assertion of the fact
    assert_span = span(world, asserted)
    if assert_span is None:
        return False  # "at some point tonight" can fall outside the denied window
    return clash(assert_span, deny_span, tolerance(asserted, denied))


def pair_conflict(world: WorldState, new: ClaimSpec, old: ClaimSpec) -> tuple[str, str] | None:
    """(code, reason) if the two claims cannot both be true, else None."""
    if new.subject_id != old.subject_id:
        return None
    # Two places at once.
    if (
        new.predicate is old.predicate is Predicate.LOCATED_AT
        and new.modality is old.modality is Modality.ASSERTED
        and not (new.objects & old.objects)
    ):
        a, b = span(world, new), span(world, old)
        if a and b and is_point(a) and is_point(b):
            return None  # two instants: a doorway, not two places; layer 4 judges travel
        if a and b and clash(a, b, tolerance(new, old)):
            return (
                "two_places",
                f"'{_where(new)}' at {_when(new)} vs '{_where(old)}' at {_when(old)}",
            )
        return None
    # Asserting what was denied, or denying what was asserted.
    if new.modality is not old.modality and same_fact(new, old):
        asserted, denied = (new, old) if new.modality is Modality.ASSERTED else (old, new)
        if _times_clash_for_denial(world, asserted, denied):
            return (
                "assert_vs_deny",
                f"{_describe(asserted)} vs denied {_describe(denied)}",
            )
    return None


# --- layer 1: self ---------------------------------------------------------------------


def check_self(
    world: WorldState, new: Sequence[ClaimSpec], public: Iterable[Claim]
) -> list[Conflict]:
    out = []
    public = list(public)
    for i, claim in enumerate(new):
        for old in public:
            hit = pair_conflict(world, claim, old)
            if hit:
                out.append(
                    Conflict(
                        layer=Layer.SELF,
                        code=hit[0],
                        new_index=i,
                        with_claim_id=old.claim_id,
                        reason=f"{hit[1]} (said in turn {old.turn})",
                    )
                )
        for j in range(i):  # a reply contradicting itself
            hit = pair_conflict(world, claim, new[j])
            if hit:
                out.append(
                    Conflict(
                        layer=Layer.SELF,
                        code=hit[0],
                        new_index=i,
                        with_new_index=j,
                        reason=f"{hit[1]} (in the same reply)",
                    )
                )
    return out


# --- layer 2: evidence -----------------------------------------------------------------


class EvidenceFact(BaseModel):
    """What a shown piece of evidence establishes about one person."""

    model_config = ConfigDict(frozen=True)

    evidence_id: str
    subject_id: str
    location_id: str
    window: tuple[int, int]
    dated: bool
    true_window: tuple[int, int]
    """When it really happened. Only used for the suspect-side risk warning."""


def evidence_facts(world: WorldState, shown: Iterable[str]) -> list[EvidenceFact]:
    out = []
    tonight = evening(world)
    for ev_id in shown:
        ev: Evidence = world.evidence_item(ev_id)
        event = world.event(ev.derived_from_event_id)
        iv = world.event_interval(event)
        for subject in ev.implicates:
            out.append(
                EvidenceFact(
                    evidence_id=ev.id,
                    subject_id=subject,
                    location_id=event.location_id,
                    window=(iv.start, iv.end) if ev.dates_event else tonight,
                    dated=ev.dates_event,
                    true_window=(iv.start, iv.end),
                )
            )
    return out


def evidence_conflict(
    world: WorldState, claim: ClaimSpec, fact: EvidenceFact
) -> tuple[str, str, bool] | None:
    """(code, reason, blocking) if the claim fights the evidence."""
    if claim.subject_id != fact.subject_id or claim.predicate is not Predicate.LOCATED_AT:
        return None
    place = world.location(fact.location_id).name
    claim_span = span(world, claim)
    tol = tolerance(claim)
    if claim.modality is Modality.DENIED and fact.location_id in claim.objects:
        if claim_span is None or (
            claim_span[0] <= fact.window[0] + tol and claim_span[1] >= fact.window[1] - tol
        ):
            return (
                "denied_vs_evidence",
                f"denied being in the {place} {_when(claim)}, but {fact.evidence_id} puts "
                f"{fact.subject_id} there",
                True,
            )
        if clash(fact.true_window, claim_span, tol):
            # Not a strict contradiction (the clue cannot be dated), but the detective will
            # ask how it got there: tell the suspect so it can prepare an explanation.
            return (
                "evidence_risk",
                f"{fact.evidence_id} puts {fact.subject_id} in the {place} at some point; "
                f"the denial {_when(claim)} needs an explanation of how it got there",
                False,
            )
    if (
        claim.modality is Modality.ASSERTED
        and fact.dated
        and fact.location_id not in claim.objects
        and claim_span
        and clash(claim_span, fact.window, tol)
    ):
        return (
            "elsewhere_vs_evidence",
            f"claimed '{_where(claim)}' {_when(claim)}, but {fact.evidence_id} places "
            f"{fact.subject_id} in the {place} then",
            True,
        )
    return None


def check_evidence(
    world: WorldState, new: Sequence[ClaimSpec], shown: Iterable[str]
) -> list[Conflict]:
    out = []
    facts = evidence_facts(world, shown)
    for i, claim in enumerate(new):
        for fact in facts:
            hit = evidence_conflict(world, claim, fact)
            if hit:
                out.append(
                    Conflict(
                        layer=Layer.EVIDENCE,
                        code=hit[0],
                        new_index=i,
                        with_evidence_id=fact.evidence_id,
                        reason=hit[1],
                        blocking=hit[2],
                    )
                )
    return out


def exposed_claims(world: WorldState, public: Iterable[Claim], shown: Iterable[str]) -> list[str]:
    """Ids of already-spoken claims that shown evidence now contradicts or puts at risk."""
    facts = evidence_facts(world, shown)
    return [c.claim_id for c in public if any(evidence_conflict(world, c, f) for f in facts)]


# --- layer 3: cross-suspect ------------------------------------------------------------


def check_cross(
    world: WorldState, new: Sequence[ClaimSpec], others: Iterable[Claim]
) -> list[Conflict]:
    out = []
    others = list(others)
    for i, claim in enumerate(new):
        for other in others:
            hit = pair_conflict(world, claim, other)
            if hit:
                out.append(
                    Conflict(
                        layer=Layer.CROSS,
                        code=hit[0],
                        new_index=i,
                        with_claim_id=other.claim_id,
                        reason=f"{other.speaker_id} said otherwise: {hit[1]}",
                        blocking=False,
                    )
                )
    return out


# --- layer 4: physical -----------------------------------------------------------------


def _own_places(
    world: WorldState, speaker_id: str, claims: Iterable[ClaimSpec]
) -> list[tuple[tuple[int, int], ClaimSpec]]:
    out = []
    for c in claims:
        if (
            c.subject_id == speaker_id
            and c.predicate is Predicate.LOCATED_AT
            and c.modality is Modality.ASSERTED
            and len(c.objects) == 1
        ):
            s = span(world, c)
            if s:
                out.append((s, c))
    return sorted(out, key=lambda x: x[0])


def check_physical(
    world: WorldState,
    speaker_id: str,
    new: Sequence[ClaimSpec],
    public: Iterable[Claim],
) -> list[Conflict]:
    out = []
    public = list(public)
    places = _own_places(world, speaker_id, [*public, *new])
    new_ids = {id(c) for c in new}

    # Travel: consecutive places on the speaker's own story must be reachable in time.
    for (a_span, a), (b_span, b) in zip(places, places[1:], strict=False):
        if id(a) not in new_ids and id(b) not in new_ids:
            continue  # only judge pairs that involve something new
        (loc_a,), (loc_b,) = a.objects, b.objects
        both_instants = is_point(a_span) and is_point(b_span)
        if loc_a == loc_b or (clash(a_span, b_span, tolerance(a, b)) and not both_instants):
            continue  # same place, or a span overlap that layer 1 reports
        need = graph.min_travel_minutes(world, loc_a, loc_b)
        gap = b_span[0] - a_span[1]
        slack = tolerance(a, b)
        if need is None or gap + slack < need:
            changed = b if id(b) in new_ids else a
            out.append(
                Conflict(
                    layer=Layer.PHYSICAL,
                    code="unreachable" if need is None else "travel_too_fast",
                    new_index=next(i for i, c in enumerate(new) if c is changed),
                    reason=(
                        f"from the {world.location(loc_a).name} at {_when(a)} to the "
                        f"{world.location(loc_b).name} at {_when(b)} "
                        + ("is impossible" if need is None else f"needs {need} min")
                    ),
                )
            )

    # Perception: seeing or hearing into a room must be possible from where you said you were.
    for i, claim in enumerate(new):
        if claim.subject_id != speaker_id or claim.modality is not Modality.ASSERTED:
            continue
        if claim.predicate not in {Predicate.SAW, Predicate.HEARD} or not claim.location_id:
            continue
        when = span(world, claim)
        if when is None:
            continue
        for s, place in places:
            if not clash(s, when, 0) and not (s[0] <= when[0] < s[1]):
                continue
            (here,) = place.objects
            target = claim.location_id
            if claim.predicate is Predicate.SAW:
                ok = graph.can_see(world, here, target)
            else:
                loud = any(
                    e.loud and e.location_id == target
                    for e in world.events_of_kind(EventKind.SOUND)
                )
                ok = graph.can_hear(world, here, target, loud)
            if not ok:
                verb = "see" if claim.predicate is Predicate.SAW else "hear"
                out.append(
                    Conflict(
                        layer=Layer.PHYSICAL,
                        code=f"cannot_{verb}",
                        new_index=i,
                        reason=(
                            f"cannot {verb} the {world.location(target).name} from the "
                            f"{world.location(here).name}, where you said you were"
                        ),
                    )
                )
    return out


# --- all layers ------------------------------------------------------------------------


def check_claims(
    world: WorldState,
    speaker_id: str,
    new: Sequence[ClaimSpec],
    *,
    public: Iterable[Claim] = (),
    others: Iterable[Claim] = (),
    shown_evidence: Iterable[str] = (),
) -> list[Conflict]:
    """Run layers 1-4. ``public`` is the speaker's own earlier claims; ``others`` are
    other suspects' claims."""
    public = list(public)
    return [
        *check_self(world, new, public),
        *check_evidence(world, new, shown_evidence),
        *check_cross(world, new, others),
        *check_physical(world, speaker_id, new, public),
    ]


# --- wording ---------------------------------------------------------------------------


def _when(c: ClaimSpec) -> str:
    if c.t_start is None:
        return f"until {c.t_end}" if c.t_end else "tonight"
    if c.t_end and c.t_end != c.t_start:
        return f"{c.t_start}-{c.t_end}"
    return f"at {c.t_start}"


def _where(c: ClaimSpec) -> str:
    return " or ".join(sorted(c.objects))


def _describe(c: ClaimSpec) -> str:
    extra = f" ({c.detail})" if c.detail else ""
    return f"{c.subject_id} {c.predicate.value} {c.object}{extra} {_when(c)}"
