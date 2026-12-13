"""Game rules from the spec: action costs, difficulty levels, scoring."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from whodunit.world.models import Difficulty


class Action(StrEnum):
    INTERROGATE = "interrogate"
    CONFRONT = "confront"
    SEARCH = "search"
    EXAMINE = "examine"
    PIN = "pin"
    ACCUSE = "accuse"


COSTS: dict[Action, int] = {
    Action.INTERROGATE: 1,
    Action.CONFRONT: 1,
    Action.SEARCH: 2,
    Action.EXAMINE: 0,
    Action.PIN: 0,
    Action.ACCUSE: 0,
}


class HintMode(StrEnum):
    HIGHLIGHT = "highlight"  # the case board flags contradictions as they happen
    RECORD = "record"  # contradictions are only recorded, shown in the replay


class DifficultySettings(BaseModel):
    model_config = ConfigDict(frozen=True)

    budget: int
    hints: HintMode
    composure_offset: float
    """Added to each suspect's composure (Easy suspects crack after one confrontation)."""
    composure_cap: float | None = None
    framing: bool = False
    """The killer frames another suspect (spec: Hard)."""
    collusion: bool = False
    """Suspects warn their allies off-screen between questions (spec: Hard)."""


DIFFICULTY: dict[Difficulty, DifficultySettings] = {
    Difficulty.EASY: DifficultySettings(
        budget=60, hints=HintMode.HIGHLIGHT, composure_offset=0.0, composure_cap=0.25
    ),
    Difficulty.NORMAL: DifficultySettings(
        budget=40, hints=HintMode.HIGHLIGHT, composure_offset=0.0
    ),
    Difficulty.HARD: DifficultySettings(
        budget=30,
        hints=HintMode.RECORD,
        composure_offset=0.15,
        framing=True,
        collusion=True,
    ),
}


def composure_for(base: float, difficulty: Difficulty) -> float:
    s = DIFFICULTY[difficulty]
    value = base + s.composure_offset
    if s.composure_cap is not None:
        value = min(value, s.composure_cap)
    return round(min(max(value, 0.05), 0.95), 3)


# --- scoring (spec) ---------------------------------------------------------------------

KILLER_POINTS = 60
METHOD_POINTS = 20
MOTIVE_POINTS = 20
EFFICIENCY_MAX = 20
"""Bonus for unused actions, paid only with the right killer."""


class Score(BaseModel):
    model_config = ConfigDict(frozen=True)

    killer_correct: bool
    method_correct: bool
    motive_correct: bool
    killer_points: int
    method_points: int
    motive_points: int
    efficiency_bonus: int
    total: int


def score_accusation(
    *,
    killer_correct: bool,
    method_correct: bool,
    motive_correct: bool,
    actions_left: int,
    budget: int,
) -> Score:
    """Spec: killer 60, method 20, motive 20, bonus for unused actions; a wrong killer
    scores zero."""
    if not killer_correct:
        return Score(
            killer_correct=False,
            method_correct=method_correct,
            motive_correct=motive_correct,
            killer_points=0,
            method_points=0,
            motive_points=0,
            efficiency_bonus=0,
            total=0,
        )
    method = METHOD_POINTS if method_correct else 0
    motive = MOTIVE_POINTS if motive_correct else 0
    bonus = round(EFFICIENCY_MAX * max(actions_left, 0) / budget) if budget else 0
    return Score(
        killer_correct=True,
        method_correct=method_correct,
        motive_correct=motive_correct,
        killer_points=KILLER_POINTS,
        method_points=method,
        motive_points=motive,
        efficiency_bonus=bonus,
        total=KILLER_POINTS + method + motive + bonus,
    )
