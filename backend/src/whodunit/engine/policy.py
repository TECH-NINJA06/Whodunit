"""The intent policy and the pressure model (spec: deterministic rules first).

Intent per question (spec table):
    question touches no hidden secret                         -> TRUTH
    touches a secret, detective has nothing on it             -> LIE (per cover story)
    touches a secret, detective has evidence, pressure < comp -> REPAIR (explain it away)
    same, pressure >= composure                               -> CRACK (admit that secret)
Cracking is layered: the least shameful exposed secret goes first, and the killer's crime
secret only goes once pressure is well past composure, so it always cracks last.

Pressure (0..1) rises on confrontations and caught contradictions and eases a little on
quiet questions. Mood follows pressure and drives tone.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from whodunit.engine.question import QuestionInfo
from whodunit.world.models import EventKind, WorldState


class Intent(StrEnum):
    TRUTH = "truth"
    LIE = "lie"
    REPAIR = "repair"
    CRACK = "crack"
    DEFLECT = "deflect"


class Mood(StrEnum):
    CALM = "calm"
    DEFENSIVE = "defensive"
    RATTLED = "rattled"
    HOSTILE = "hostile"
    COOPERATIVE = "cooperative"


# Pressure changes. Normal difficulty: "crack after 2-3 strong confrontations".
STRONG_CONFRONTATION = 0.25  # evidence that implicates the suspect
WEAK_CONFRONTATION = 0.05  # evidence that does not
WITNESS_CITED = 0.10  # "Mr Julian says he saw you ..."
CAUGHT_CONTRADICTION = 0.10  # a draft failed the checks
UNREPAIRABLE = 0.15  # still failing after the repair budget
EASE = 0.02  # a quiet question
#: The final secret (the crime itself) needs this much more pressure than composure.
FINAL_SECRET_MARGIN = 0.25


@dataclass
class SuspectState:
    """What the engine tracks for one suspect across a session."""

    suspect_id: str
    composure: float
    pressure: float = 0.0
    revealed: set[str] = field(default_factory=set)
    """Secrets already given up."""
    shown_evidence: list[str] = field(default_factory=list)
    """Detective model: evidence the suspect knows the detective has."""

    @property
    def mood(self) -> Mood:
        if self.revealed and self.pressure < self.composure:
            return Mood.COOPERATIVE
        if self.pressure < 0.25:
            return Mood.CALM
        if self.pressure < 0.5:
            return Mood.DEFENSIVE
        if self.pressure < self.composure + FINAL_SECRET_MARGIN:
            return Mood.RATTLED
        return Mood.HOSTILE

    def bump(self, amount: float) -> None:
        self.pressure = min(1.0, max(0.0, self.pressure + amount))


@dataclass(frozen=True)
class Decision:
    intent: Intent
    secret_id: str | None = None
    """For LIE/REPAIR: the secret being protected. For CRACK: the one being admitted."""
    reason: str = ""


def final_secrets(world: WorldState, suspect_id: str) -> set[str]:
    """Secrets tied to the crime itself: these crack last."""
    crime_ids = {e.id for e in world.events_of_kind(EventKind.CRIME)}
    return {s.id for s in world.secrets_of(suspect_id) if crime_ids & set(s.related_event_ids)}


def evidence_on(world: WorldState, secret_id: str, shown: list[str]) -> list[str]:
    """Shown evidence that bears on a secret (derived from one of its events)."""
    related = set(world.secret(secret_id).related_event_ids)
    return [ev for ev in shown if world.evidence_item(ev).derived_from_event_id in related]


def update_pressure(world: WorldState, state: SuspectState, q: QuestionInfo) -> None:
    """Apply the question's pressure and record shown evidence (detective model)."""
    if q.evidence_id:
        if q.evidence_id not in state.shown_evidence:
            state.shown_evidence.append(q.evidence_id)
        implicates = world.evidence_item(q.evidence_id).implicates
        state.bump(STRONG_CONFRONTATION if state.suspect_id in implicates else WEAK_CONFRONTATION)
    elif q.cites_witness:
        state.bump(WITNESS_CITED)
    else:
        state.bump(-EASE)


def decide_intent(world: WorldState, state: SuspectState, q: QuestionInfo) -> Decision:
    hidden = [s for s in q.touched_secrets if s not in state.revealed]
    if not hidden:
        return Decision(Intent.TRUTH, reason="the question touches no hidden secret")

    finals = final_secrets(world, state.suspect_id)
    exposed = [s for s in hidden if evidence_on(world, s, state.shown_evidence)]
    if not exposed:
        protect = _deepest(world, hidden)
        return Decision(
            Intent.LIE, protect, "a secret is in play but the detective has nothing on it"
        )

    # Layered cracking: the least shameful exposed secret goes first; a final (crime)
    # secret needs pressure well past composure.
    for secret_id in sorted(exposed, key=lambda s: world.secret(s).shame_level):
        threshold = state.composure + (FINAL_SECRET_MARGIN if secret_id in finals else 0.0)
        if state.pressure >= threshold:
            return Decision(
                Intent.CRACK,
                secret_id,
                f"pressure {state.pressure:.2f} >= {threshold:.2f} with evidence on it",
            )
    protect = _deepest(world, exposed)
    return Decision(
        Intent.REPAIR,
        protect,
        f"evidence bears on it, pressure {state.pressure:.2f} < composure {state.composure:.2f}",
    )


def crack_target(world: WorldState, state: SuspectState, touched: tuple[str, ...]) -> str | None:
    """When a lie cannot be repaired, which secret gives first (least shame, non-final)."""
    finals = final_secrets(world, state.suspect_id)
    candidates = [s for s in touched if s not in state.revealed]
    candidates.sort(key=lambda s: (s in finals, world.secret(s).shame_level))
    for s in candidates:
        threshold = state.composure + (FINAL_SECRET_MARGIN if s in finals else 0.0)
        if state.pressure >= threshold:
            return s
    return None


def _deepest(world: WorldState, secret_ids: list[str]) -> str:
    return max(secret_ids, key=lambda s: world.secret(s).shame_level)
