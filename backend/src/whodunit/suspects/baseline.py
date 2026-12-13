"""The Phase 1 baseline suspects: one LLM per suspect, no claims store.

* ``naive``: persona, private truth and cover story in the prompt; every question is
  answered fresh, with no memory of earlier answers.
* ``context``: the same, plus the full conversation so far in context.

These are the two baselines the Phase 2 consistency engine has to beat.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum

from whodunit.llm.gateway import Attempt, LLMGateway, Message
from whodunit.llm.roles import Role
from whodunit.suspects.cover import CoverStory
from whodunit.suspects.prompt import render_question, render_system_prompt
from whodunit.world.knowledge import Knowledge, project_knowledge
from whodunit.world.models import Evidence, WorldState


class Mode(StrEnum):
    NAIVE = "naive"
    CONTEXT = "context"
    ENGINE = "engine"  # the Phase 2 consistency engine (whodunit.engine)


@dataclass(frozen=True)
class Exchange:
    turn: int
    question: str
    shown_evidence_id: str | None
    reply: str
    model: str
    latency_ms: float
    attempts: tuple[Attempt, ...] = ()
    meta: dict = field(default_factory=dict)
    """Engine details for this turn (intent, repairs, conflicts, pressure). Empty for baselines."""


@dataclass
class BaselineSuspect:
    world: WorldState
    suspect_id: str
    cover: CoverStory
    gateway: LLMGateway
    mode: Mode = Mode.CONTEXT
    max_tokens: int = 400
    history: list[Exchange] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.knowledge: Knowledge = project_knowledge(self.world, self.suspect_id)
        self.system_prompt = render_system_prompt(self.knowledge, self.cover)

    @property
    def name(self) -> str:
        return self.knowledge.suspect.name

    def _user_message(self, question: str, evidence: Evidence | None) -> str:
        where = self.world.location(evidence.location_id).name if evidence else None
        return render_question(question, evidence, where)

    def build_messages(self, question: str, evidence: Evidence | None = None) -> list[Message]:
        messages = [Message(role="system", content=self.system_prompt)]
        if self.mode is Mode.CONTEXT:
            for past in self.history:
                shown = (
                    self.world.evidence_item(past.shown_evidence_id)
                    if past.shown_evidence_id
                    else None
                )
                messages.append(
                    Message(role="user", content=self._user_message(past.question, shown))
                )
                messages.append(Message(role="assistant", content=past.reply))
        messages.append(Message(role="user", content=self._user_message(question, evidence)))
        return messages

    async def ask(self, question: str, evidence_id: str | None = None) -> Exchange:
        evidence = self.world.evidence_item(evidence_id) if evidence_id else None
        response = await self.gateway.complete(
            Role.SUSPECT, self.build_messages(question, evidence), max_tokens=self.max_tokens
        )
        exchange = Exchange(
            turn=len(self.history) + 1,
            question=question,
            shown_evidence_id=evidence_id,
            reply=clean_reply(response.text, self.name),
            model=response.model,
            latency_ms=response.latency_ms,
            attempts=response.attempts,
        )
        self.history.append(exchange)
        return exchange


def clean_reply(text: str, name: str) -> str:
    """Strip a leading 'Name:' label and wrapping quotes that models sometimes add."""
    reply = text.strip()
    for label in {name, name.split()[-1]}:
        pattern = rf"^\**{re.escape(label)}\**\s*:\s*\**\s*"
        reply = re.sub(pattern, "", reply, flags=re.IGNORECASE)
    if len(reply) >= 2 and reply[0] == reply[-1] and reply[0] in "\"'":
        reply = reply[1:-1].strip()
    return reply
