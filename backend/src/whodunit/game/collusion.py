"""Off-screen collusion (spec: between player turns, suspects with a positive relationship
exchange messages; one who was just interrogated may warn an ally, and the ally may adjust
their cover story; exchanges are logged for the replay).

What passes between allies is decided in code, so it is free, deterministic and cannot
leak anything a suspect does not know:

* **The detective model is shared through gossip** (the spec's open question). The ally
  learns which evidence the detective has shown the speaker. If that evidence bears on
  the ally's own secret, their policy moves from lying to explaining it away, exactly as
  if they had been shown it.
* **The times the detective is pressing on.** They go into the ally's prompt as a
  warning, so the ally is careful about them.
* **Shared secrets that are out.** If the speaker has just admitted a secret the ally
  shares (the same event behind both), the ally concedes it the next time it comes up,
  through the crack path, which is what allows taking back an earlier lie: their story
  adjusts to fit what is now known.
* **Panic.** A warning raises the ally's pressure a little.

A whisper names only things the ally can know: evidence (the detective showed it to the
speaker; it is not a secret) and clock times. A shared secret is only mentioned to someone
who holds it too.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from whodunit.engine.question import parse_question
from whodunit.world.models import WorldState

if TYPE_CHECKING:
    from whodunit.engine.suspect import EngineSuspect
    from whodunit.suspects.baseline import Exchange

ALLY_SENTIMENT = 0.3
WARNED = 0.05
"""Pressure an ally gains from a warning (spec: warnings, panic)."""


@dataclass
class Whisper:
    after_seq: int
    """The log entry (player action) this followed."""
    from_id: str
    to_id: str
    evidence: list[str] = field(default_factory=list)
    times: list[str] = field(default_factory=list)
    secrets_out: list[str] = field(default_factory=list)
    """The ally's own secrets that are now out, because the speaker admitted them."""
    text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Whisper:
        return cls(**d)


def allies(world: WorldState, suspect_id: str) -> list[str]:
    """Suspects this one feels warmly enough about to warn."""
    suspects = {c.id for c in world.suspects}
    return [
        r.to_id
        for r in world.relationships
        if r.from_id == suspect_id
        and r.to_id in suspects
        and r.to_id != suspect_id
        and r.sentiment >= ALLY_SENTIMENT
    ]


def shared_secrets(world: WorldState, secret_id: str, other_id: str) -> list[str]:
    """The other's secrets about the same events as this one."""
    events = set(world.secret(secret_id).related_event_ids)
    return [s.id for s in world.secrets_of(other_id) if events & set(s.related_event_ids)]


def plan_whispers(
    world: WorldState,
    speaker: EngineSuspect,
    exchange: Exchange,
    listeners: dict[str, EngineSuspect],
    seq: int,
) -> list[Whisper]:
    """What the speaker tells each ally after this exchange; only what is new to them."""
    meta = exchange.meta
    pressed = exchange.shown_evidence_id is not None or meta.get("intent") != "truth"
    if not pressed:
        return []
    info = parse_question(world, speaker.suspect_id, exchange.question, exchange.shown_evidence_id)
    times = [
        f"{world.clock.to_wall(a)}-{world.clock.to_wall(b)}"
        if b - a > 1
        else world.clock.to_wall(a)
        for a, b in info.windows
    ]
    cracked = meta.get("secret") if meta.get("intent") == "crack" else None
    out = []
    for ally_id in allies(world, speaker.suspect_id):
        ally = listeners[ally_id]
        evidence = [e for e in speaker.state.shown_evidence if e not in ally.state.shown_evidence]
        secrets_out = (
            [
                s
                for s in shared_secrets(world, cracked, ally_id)
                if s not in ally.state.revealed and s not in ally.conceded
            ]
            if cracked
            else []
        )
        new_times = [t for t in times if t not in ally.warned_times]
        if not (evidence or secrets_out or new_times):
            continue
        w = Whisper(seq, speaker.suspect_id, ally_id, evidence, new_times, secrets_out)
        w.text = render(world, w)
        out.append(w)
    return out


def apply(world: WorldState, ally: EngineSuspect, w: Whisper) -> None:
    ally.state.shown_evidence.extend(e for e in w.evidence if e not in ally.state.shown_evidence)
    ally.conceded.update(s for s in w.secrets_out if s not in ally.state.revealed)
    ally.warned_times.extend(t for t in w.times if t not in ally.warned_times)
    ally.whispers.append(w.text)
    ally.state.bump(WARNED)


def render(world: WorldState, w: Whisper) -> str:
    speaker = world.character(w.from_id).name
    parts = []
    if w.evidence:
        kinds = ", ".join(
            f"the {world.evidence_item(e).kind} from the "
            f"{world.location(world.evidence_item(e).location_id).name}"
            for e in w.evidence
        )
        parts.append(f"The detective has {kinds}.")
    if w.times:
        parts.append(f"They kept asking about {', '.join(w.times)}.")
    if w.secrets_out:
        parts.append("I had to own up to what we kept quiet about. There is no use denying it now.")
    parts.append("Mind what you say.")
    return f"{speaker}, quietly: " + " ".join(parts)
