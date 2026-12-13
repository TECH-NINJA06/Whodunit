"""Story-arc templates: the Director's scaffolding (spec risk: "generated timelines feel
mechanical"). An arc fixes why the killer kills and what the innocents are hiding, so the
LLM fills in a shape that already makes a fair mystery."""

from __future__ import annotations

import random

from pydantic import BaseModel, ConfigDict


class Arc(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    killer_motive: str
    """The shape of the killer's motive."""
    killer_secret: str
    """What the killer hides besides the murder itself."""
    trigger: str
    """What happened tonight that forced the killer's hand."""


ARCS: tuple[Arc, ...] = (
    Arc(
        id="embezzlement",
        name="The books do not balance",
        killer_motive="stop the victim exposing money the killer has been stealing",
        killer_secret="has been quietly stealing money from the victim or the household",
        trigger="the victim announced tonight that the accounts will be examined",
    ),
    Arc(
        id="inheritance",
        name="The changed will",
        killer_motive="inherit before the victim changes the will",
        killer_secret="is desperate for money the victim's will would provide",
        trigger="the victim told someone tonight that the will is about to change",
    ),
    Arc(
        id="affair",
        name="The secret lovers",
        killer_motive="silence the victim, who discovered an affair that would ruin the killer",
        killer_secret="is having an affair the victim discovered",
        trigger="the victim threatened tonight to make the affair public",
    ),
    Arc(
        id="debt",
        name="The debt called in",
        killer_motive="escape a ruinous debt the victim was calling in",
        killer_secret="owes the victim a sum they cannot repay",
        trigger="the victim demanded tonight that the debt be repaid at once",
    ),
    Arc(
        id="revenge",
        name="The old wrong",
        killer_motive="avenge an old wrong the victim did to the killer or their family",
        killer_secret="hides their true identity or their connection to the victim's past",
        trigger="the victim recognised the killer tonight, or let slip the old wrong",
    ),
)


def pick_arc(seed: int) -> Arc:
    return random.Random(seed).choice(ARCS)
