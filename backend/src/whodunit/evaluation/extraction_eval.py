"""Score claim extraction against a hand-labelled set (spec: extraction gets its own
labelled test set from Phase 2 onward, because it is the engine's biggest risk).

Matching is lenient where speech is fuzzy and strict where checks depend on it:
subject, predicate and modality must agree; locations must overlap; people must be the
same; phrases must share a word; times must be within 15 minutes unless the label says
any_time. Recall counts required claims; precision counts the checkable predicates the
extractor returned (did/other are free text and not penalised).
"""

from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel

from whodunit.claims.extract import ExtractedResult, extract_claims
from whodunit.claims.model import ENTITY_OBJECT, ClaimSpec, Predicate
from whodunit.llm.gateway import LLMError, LLMGateway
from whodunit.world.models import WorldState

TIME_SLACK = 15
SCORED = {
    Predicate.LOCATED_AT,
    Predicate.WITH,
    Predicate.SAW,
    Predicate.HEARD,
    Predicate.RELATIONSHIP,
    Predicate.KNOWS_OF,
}


class Expected(ClaimSpec):
    any_time: bool = False


class Item(BaseModel):
    id: str
    speaker: str
    question: str
    reply: str
    required: list[Expected]
    optional: list[Expected] = []


class ExtractionSet(BaseModel):
    description: str = ""
    labelled_by: str = ""
    items: list[Item]


def load_set(path: Path) -> ExtractionSet:
    return ExtractionSet.model_validate_json(path.read_text(encoding="utf-8"))


def _anchors(world: WorldState, c: ClaimSpec) -> list[int]:
    return [world.clock.to_minutes(t) for t in (c.t_start, c.t_end) if t]


def matches(world: WorldState, got: ClaimSpec, want: Expected) -> bool:
    if (got.subject_id, got.predicate, got.modality) != (
        want.subject_id,
        want.predicate,
        want.modality,
    ):
        return False
    if got.predicate is Predicate.LOCATED_AT:
        if not got.objects & want.objects:
            return False
    elif got.predicate in ENTITY_OBJECT:
        if got.object != want.object:
            return False
    elif not set(got.object_key.split()) & set(want.object_key.split()):
        return False
    if want.any_time:
        return True
    want_t, got_t = _anchors(world, want), _anchors(world, got)
    if not want_t:
        return True
    return any(abs(a - b) <= TIME_SLACK for a in want_t for b in got_t)


@dataclass
class ItemScore:
    item_id: str
    found: int
    required: int
    correct: int
    returned: int
    missed: list[str] = field(default_factory=list)
    wrong: list[str] = field(default_factory=list)
    error: str | None = None


def score_item(world: WorldState, item: Item, result: ExtractedResult) -> ItemScore:
    got = [c for c in result.specs if c.predicate in SCORED]
    found = 0
    missed = []
    for want in item.required:
        if any(matches(world, g, want) for g in result.specs):
            found += 1
        else:
            missed.append(_show(want))
    acceptable = [*item.required, *item.optional]
    correct = [g for g in got if any(matches(world, g, w) for w in acceptable)]
    wrong = [_show(g) for g in got if g not in correct]
    return ItemScore(
        item_id=item.id,
        found=found,
        required=len(item.required),
        correct=len(correct),
        returned=len(got),
        missed=missed,
        wrong=wrong,
    )


@dataclass
class SetScore:
    items: list[ItemScore]

    @property
    def recall(self) -> float:
        req = sum(i.required for i in self.items)
        return sum(i.found for i in self.items) / req if req else 1.0

    @property
    def precision(self) -> float:
        ret = sum(i.returned for i in self.items)
        return sum(i.correct for i in self.items) / ret if ret else 1.0

    def by_predicate(self, labelled: ExtractionSet) -> dict[str, tuple[int, int]]:
        found: Counter[str] = Counter()
        total: Counter[str] = Counter()
        missed = {i.item_id: set(i.missed) for i in self.items}
        for item in labelled.items:
            for want in item.required:
                total[want.predicate.value] += 1
                if _show(want) not in missed.get(item.id, set()):
                    found[want.predicate.value] += 1
        return {p: (found[p], total[p]) for p in total}


async def run_set(
    gateway: LLMGateway, world: WorldState, labelled: ExtractionSet, concurrency: int = 1
) -> SetScore:
    sem = asyncio.Semaphore(concurrency)

    async def one(item: Item) -> ItemScore:
        async with sem:
            try:
                result = await extract_claims(
                    gateway, world, item.speaker, item.question, item.reply
                )
            except LLMError as exc:
                return ItemScore(item.id, 0, len(item.required), 0, 0, error=str(exc)[:300])
            return score_item(world, item, result)

    return SetScore(items=list(await asyncio.gather(*(one(i) for i in labelled.items))))


def _show(c: ClaimSpec) -> str:
    neg = "NOT " if c.modality.value == "denied" else ""
    when = f" {c.t_start or ''}-{c.t_end or ''}" if (c.t_start or c.t_end) else ""
    return f"{neg}{c.subject_id} {c.predicate.value} {c.object}{when}"
