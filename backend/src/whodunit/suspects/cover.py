"""Cover stories: the lie each suspect prepares before questioning starts.

In Phase 1 they are hand-written per case (``cover_stories.json``). In Phase 4 a planner
call generates them. Claims carry the v1 predicate vocabulary so the Phase 2
consistency engine can check them without re-parsing the text.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from whodunit.world.clock import WallTime
from whodunit.world.models import EntityId, WorldState


class Predicate(StrEnum):
    """Predicate vocabulary v1 (spec: consistency engine)."""

    LOCATED_AT = "located_at"
    SAW = "saw"
    HEARD = "heard"
    WITH = "with"
    DID = "did"
    RELATIONSHIP = "relationship"
    KNOWS_OF = "knows_of"
    DENIES = "denies"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CoverClaim(_Frozen):
    text: str
    """How the suspect would say it."""
    predicate: Predicate | None = None
    subject: EntityId | None = None
    object: str | None = None
    t_start: WallTime | None = None
    t_end: WallTime | None = None


class CoverStory(_Frozen):
    hides: tuple[EntityId, ...]
    """Secret ids this story exists to protect."""
    notes: str = ""
    """Guidance for the suspect: what the story covers and how to hold it."""
    claims: tuple[CoverClaim, ...]


class CoverStories(_Frozen):
    case_id: EntityId
    suspects: dict[EntityId, CoverStory]

    def for_suspect(self, suspect_id: str) -> CoverStory:
        try:
            return self.suspects[suspect_id]
        except KeyError:
            raise KeyError(f"no cover story for suspect {suspect_id!r}") from None


def check_cover_stories(world: WorldState, covers: CoverStories) -> list[str]:
    """Reference checks. Logical consistency with evidence comes with Phase 2."""
    problems: list[str] = []
    if covers.case_id != world.case.id:
        problems.append(f"cover stories are for case {covers.case_id!r}, not {world.case.id!r}")
    suspect_ids = {c.id for c in world.suspects}
    for suspect_id, story in covers.suspects.items():
        if suspect_id not in suspect_ids:
            problems.append(f"cover story for {suspect_id!r}, who is not a suspect")
            continue
        owned = {s.id for s in world.secrets_of(suspect_id)}
        for secret_id in story.hides:
            if secret_id not in owned:
                problems.append(f"{suspect_id!r} hides {secret_id!r}, which is not their secret")
        for claim in story.claims:
            if claim.subject and not world.has_character(claim.subject):
                problems.append(f"{suspect_id!r} claim subject {claim.subject!r} is unknown")
    for suspect_id in sorted(suspect_ids - covers.suspects.keys()):
        problems.append(f"suspect {suspect_id!r} has no cover story")
    return problems
