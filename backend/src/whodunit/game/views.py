"""What the player is allowed to see. Truth values, intents and pressure numbers never
leave the server until the case is closed (the replay)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from whodunit.claims.model import Claim, Modality, Predicate
from whodunit.world.models import Evidence, WorldState


class _View(BaseModel):
    model_config = ConfigDict(frozen=True)


class ClaimView(_View):
    claim_id: str
    speaker_id: str
    turn: int
    text: str


class EvidenceView(_View):
    id: str
    kind: str
    location_id: str
    location_name: str
    description: str | None = None
    """Only after the item is examined."""


class Hint(_View):
    claim_id: str
    conflicts_with: str
    """A pinned claim id or an evidence id."""
    reason: str


def _when(c: Claim) -> str:
    if c.t_start and c.t_end:
        return f" from {c.t_start} to {c.t_end}"
    if c.t_start:
        return f" at {c.t_start}"
    if c.t_end:
        return f" until {c.t_end}"
    return ""


def describe_claim(world: WorldState, c: Claim) -> str:
    """A claim as a line on the case board, in the speaker's voice:
    'Hobbs: I was in the Butler's Pantry from 21:00 to 21:55',
    'Mrs Agnes Pratt: Hobbs was in the Kitchen at 21:30'."""
    speaker = world.character(c.speaker_id).name
    me = c.subject_id == c.speaker_id
    subject = "I" if me else world.character(c.subject_id).name
    neg = c.modality is Modality.DENIED
    when = _when(c)
    if c.predicate is Predicate.LOCATED_AT:
        places = " or ".join(world.location(p).name for p in c.objects)
        body = f"{subject} {'was NOT' if neg else 'was'} in the {places}{when}"
    elif c.predicate is Predicate.WITH:
        other = world.character(c.object).name
        body = f"{subject} {'was NOT' if neg else 'was'} with {other}{when}"
    elif c.predicate is Predicate.SAW:
        verb = "did NOT see" if neg else "saw"
        where = f" in the {world.location(c.location_id).name}" if c.location_id else ""
        body = f"{subject} {verb} {world.character(c.object).name}{where}{when}"
    elif c.predicate is Predicate.HEARD:
        body = f"{subject} {'did NOT hear' if neg else 'heard'} {c.object}{when}"
    elif c.predicate is Predicate.RELATIONSHIP:
        kind = f" ({c.detail})" if c.detail else ""
        have = ("have" if me else "has") if not neg else ("deny" if me else "denies")
        body = f"{subject} {have} a relationship with {world.character(c.object).name}{kind}"
    elif c.predicate is Predicate.KNOWS_OF:
        know = ("know" if me else "knows") + (" nothing of" if neg else " of")
        body = f"{subject} {know} {c.object}"
    else:
        body = f"{subject} {'did NOT: ' if neg else 'did: '}{c.object}{when}"
    return f"{speaker}: {body}"


def claim_view(world: WorldState, c: Claim) -> ClaimView:
    return ClaimView(
        claim_id=c.claim_id, speaker_id=c.speaker_id, turn=c.turn, text=describe_claim(world, c)
    )


def evidence_view(world: WorldState, ev: Evidence, *, examined: bool) -> EvidenceView:
    return EvidenceView(
        id=ev.id,
        kind=ev.kind,
        location_id=ev.location_id,
        location_name=world.location(ev.location_id).name,
        description=ev.description if examined else None,
    )
