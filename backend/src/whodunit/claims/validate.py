"""Cover-story validation: a suspect must never start the game with a broken lie."""

from __future__ import annotations

from whodunit.claims.checks import check_physical, check_self
from whodunit.suspects.cover import CoverStories
from whodunit.world.models import WorldState


def check_cover_consistency(world: WorldState, covers: CoverStories) -> list[str]:
    """Each cover story must be self-consistent and physically possible (layers 1 and 4)."""
    problems = []
    for suspect_id, story in covers.suspects.items():
        claims = list(story.claims)
        for conflict in [
            *check_self(world, claims, []),
            *check_physical(world, suspect_id, claims, []),
        ]:
            if conflict.blocking:
                text = claims[conflict.new_index].text
                problems.append(
                    f"{suspect_id!r} cover story breaks itself: {conflict.reason} ({text!r})"
                )
    return problems
