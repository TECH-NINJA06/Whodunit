"""Accusation choices for a case: the true method and motive among fair decoys.

Multiple choice keeps scoring deterministic (free text would need an LLM to grade).
Decoys should come from the case itself, e.g. other suspects' motives, so a choice is
earned by deduction rather than guessed from wording.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from whodunit.world.models import WorldState


class AccusationOptions(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    case_id: str
    methods: tuple[str, ...]
    motives: tuple[str, ...]


def check_accusation_options(world: WorldState, options: AccusationOptions) -> list[str]:
    problems = []
    if options.case_id != world.case.id:
        problems.append(f"accusation options are for {options.case_id!r}, not {world.case.id!r}")
    if world.case.method not in options.methods:
        problems.append("the true method is not among the accusation choices")
    if world.case.motive not in options.motives:
        problems.append("the true motive is not among the accusation choices")
    if len(options.methods) < 3 or len(options.motives) < 3:
        problems.append("accusations need at least 3 methods and 3 motives to be a real choice")
    for name, items in (("methods", options.methods), ("motives", options.motives)):
        if len(set(items)) != len(items):
            problems.append(f"duplicate accusation {name}")
    return problems
