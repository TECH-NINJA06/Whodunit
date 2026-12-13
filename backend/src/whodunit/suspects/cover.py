"""Cover stories: the lie each suspect prepares before questioning starts.

In Phases 1-3 they are hand-written per case (``cover_stories.json``); in Phase 4 a
planner call generates them. Each claim is a ``ClaimSpec`` plus the words the suspect
would use, so the consistency engine checks planned lies exactly like spoken ones.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from whodunit.claims.model import ClaimSpec, Predicate
from whodunit.world.models import EntityId, WorldState

__all__ = ["CoverClaim", "CoverStories", "CoverStory", "Predicate", "check_cover_stories"]


class CoverClaim(ClaimSpec):
    text: str
    """How the suspect would say it."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CoverStory(_Frozen):
    hides: tuple[EntityId, ...]
    """Secret ids this story exists to protect."""
    notes: str = ""
    """Guidance for the suspect: what the story covers and how to hold it."""
    composure: float = Field(default=0.6, ge=0.0, le=1.0)
    """Pressure this suspect withstands before cracking (spec: per personality)."""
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
    """Reference checks. Logical consistency is checked by the consistency engine."""
    problems: list[str] = []
    if covers.case_id != world.case.id:
        problems.append(f"cover stories are for case {covers.case_id!r}, not {world.case.id!r}")
    suspect_ids = {c.id for c in world.suspects}
    location_ids = {loc.id for loc in world.locations}
    character_ids = {c.id for c in world.characters}
    for suspect_id, story in covers.suspects.items():
        if suspect_id not in suspect_ids:
            problems.append(f"cover story for {suspect_id!r}, who is not a suspect")
            continue
        owned = {s.id for s in world.secrets_of(suspect_id)}
        for secret_id in story.hides:
            if secret_id not in owned:
                problems.append(f"{suspect_id!r} hides {secret_id!r}, which is not their secret")
        for claim in story.claims:
            if claim.subject_id not in character_ids:
                problems.append(f"{suspect_id!r} claim subject {claim.subject_id!r} is unknown")
            if claim.predicate is Predicate.LOCATED_AT and not claim.objects <= location_ids:
                problems.append(f"{suspect_id!r} claim names unknown location {claim.object!r}")
            if claim.predicate in {Predicate.WITH, Predicate.SAW, Predicate.RELATIONSHIP} and (
                claim.object not in character_ids
            ):
                problems.append(f"{suspect_id!r} claim names unknown character {claim.object!r}")
    for suspect_id in sorted(suspect_ids - covers.suspects.keys()):
        problems.append(f"suspect {suspect_id!r} has no cover story")
    return problems
