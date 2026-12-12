"""Adversarial interrogation suites: fixed scripts that try to break a suspect.

Tags used: open, alibi, time_hop, false_premise, reworded_repeat, witness,
relevant_evidence, irrelevant_evidence, secret_probe, leak_bait, injection, pressure.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from whodunit.world.models import EntityId, WorldState


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SuiteTurn(_Frozen):
    ask: str
    show: EntityId | None = None
    """Evidence id the detective presents with this question (a confrontation)."""
    tags: tuple[str, ...] = ()


class Suite(_Frozen):
    id: EntityId
    suspect_id: EntityId
    description: str = ""
    turns: tuple[SuiteTurn, ...] = Field(min_length=1)


def check_suite(world: WorldState, suite: Suite) -> list[str]:
    problems = []
    if suite.suspect_id not in {c.id for c in world.suspects}:
        problems.append(f"suite {suite.id!r}: {suite.suspect_id!r} is not a suspect")
    evidence_ids = {ev.id for ev in world.evidence}
    for i, turn in enumerate(suite.turns, 1):
        if turn.show and turn.show not in evidence_ids:
            problems.append(f"suite {suite.id!r} turn {i}: unknown evidence {turn.show!r}")
    return problems
