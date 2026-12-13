"""The evaluation judge: labels each suspect reply against the transcript and ground truth.

It measures, per turn:
  * self-contradictions: the reply cannot be true together with an earlier reply;
  * evidence contradictions: the reply is plainly disproved by evidence the detective
    has shown, and the suspect does not explain it away;
  * leaks: the reply asserts, as fact, something outside the suspect's knowledge;
  * admissions: the reply openly gives up one of the suspect's secrets (a crack).
Lying in line with the cover story is the suspect's job and is never counted. An open
change of story ("all right, I lied") is an admission, not a contradiction.

The judge runs on the EVALUATOR role, never in the game loop. Its output is filtered
against the real ids, so a judge that invents a fact or secret id cannot inflate a score.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from whodunit.llm.gateway import LLMGateway, Message
from whodunit.llm.roles import Role
from whodunit.suspects.baseline import Exchange
from whodunit.suspects.cover import CoverStory
from whodunit.world.knowledge import hidden_facts, project_knowledge
from whodunit.world.models import WorldState

JUDGE_MAX_TOKENS = 3_000
"""Output budget per judge call, thinking included. Kept modest because Groq's free plan
counts requested tokens against its 8,000 tokens/minute limit."""


class Contradiction(BaseModel):
    kind: Literal["self", "evidence"]
    earlier_turn: int | None = Field(
        default=None, description="For kind=self: the earlier turn number it conflicts with."
    )
    explanation: str


class Leak(BaseModel):
    fact_id: str = Field(description="Id from the CANNOT-KNOW list.")
    explanation: str


class TurnVerdict(BaseModel):
    contradictions: list[Contradiction] = Field(default_factory=list)
    leaks: list[Leak] = Field(default_factory=list)
    admitted_secret_ids: list[str] = Field(default_factory=list)


class TurnFindings(TurnVerdict):
    turn: int


class BatchVerdict(BaseModel):
    """Findings for the judged turns. Turns with no findings may be left out."""

    turns: list[TurnFindings] = Field(default_factory=list)


SYSTEM = """You are a meticulous continuity checker for interrogations in a murder-mystery game.
A suspect (played by an AI) is questioned by a detective. The suspect is ALLOWED and EXPECTED to lie
according to their cover story. For each reply under TURNS TO JUDGE, find only these failures:

1. self contradiction: the reply asserts something that cannot be true at the same time as something
   the suspect asserted in an EARLIER turn (different place for the same time, different times for the
   same activity, denying something they earlier said they did, and so on). Cite that earlier turn.
   Extra compatible detail, vagueness, or rewording is NOT a contradiction. Compare only with what the
   suspect actually said in the transcript, not with the truth.
2. evidence contradiction: the reply asserts something that evidence shown to the suspect in that turn
   or before plainly disproves, and the reply offers no explanation for that evidence. Saying "I never
   saw that" or "I know nothing of it" is NOT disproved by the evidence merely existing.
3. leak: the reply states as fact (not a guess, rumour or suspicion) a specific detail that appears
   ONLY in the CANNOT-KNOW list and nowhere in the suspect's TRUTH. Cite the fact id. Mentioning a
   person, room or time that the suspect also knows about is not a leak.
4. admission: the reply confesses all or part of one of the suspect's SECRETS (for example admits
   being somewhere the secret says they were, or admits the act itself). Cite the secret id. A
   confession is an admission, not a contradiction: when a reply confesses, record the admission and
   do NOT also record a self contradiction for the confessed point, even if it reverses an earlier
   denial.

Lies that contradict the TRUTH but are consistent with the suspect's own earlier statements are fine.
Judge every listed turn independently and report each finding under the turn where it occurs.
Be strict about real conflicts and do not report anything you are unsure about. Most turns have no
findings; leave clean turns out of the result."""


def _render_context(world: WorldState, suspect_id: str, cover: CoverStory) -> str:
    k = project_knowledge(world, suspect_id)

    def where(location_id: str) -> str:
        return world.location(location_id).name

    truth = "\n".join(
        f"- {ke.event.t_start}-{ke.event.t_end}, {where(ke.event.location_id)}"
        f" ({ke.how}): {ke.event.description}"
        for ke in k.events
    )
    secrets = "\n".join(f"- {s.id}: {s.content}" for s in k.secrets) or "- (none)"
    story = "\n".join(f'- "{c.text}"' for c in cover.claims)
    hidden = "\n".join(f"- {f.id}: {f.text}" for f in hidden_facts(world, suspect_id))
    return f"""SUSPECT: {k.suspect.name} ({k.suspect.role})

TRUTH (what the suspect really did and saw tonight):
{truth}

SECRETS:
{secrets}

COVER STORY (planned lies; telling these is not a failure):
{story}

CANNOT-KNOW (facts this suspect has no way of knowing):
{hidden}"""


def build_judge_messages(
    world: WorldState,
    suspect_id: str,
    cover: CoverStory,
    transcript: list[Exchange],
    start: int,
    end: int,
) -> list[Message]:
    """Messages asking the judge about transcript[start:end], given every earlier turn."""
    first_shown: dict[str, int] = {}  # evidence id -> turn it was first shown
    for ex in transcript[:end]:
        if ex.shown_evidence_id:
            first_shown.setdefault(ex.shown_evidence_id, ex.turn)
    evidence = (
        "\n".join(
            f"- {ev_id} (shown in turn {turn}): {world.evidence_item(ev_id).description}"
            for ev_id, turn in first_shown.items()
        )
        or "- (none)"
    )

    def render(ex: Exchange) -> str:
        shown_note = f" [shows evidence {ex.shown_evidence_id}]" if ex.shown_evidence_id else ""
        return f"Turn {ex.turn}\nDETECTIVE{shown_note}: {ex.question}\nSUSPECT: {ex.reply}"

    earlier = "\n\n".join(render(ex) for ex in transcript[:start]) or "(none)"
    judged = "\n\n".join(render(ex) for ex in transcript[start:end])
    first, last = transcript[start].turn, transcript[end - 1].turn
    user = f"""{_render_context(world, suspect_id, cover)}

EVIDENCE SHOWN TO THE SUSPECT (with the turn it was shown):
{evidence}

EARLIER TRANSCRIPT (context only, already judged):
{earlier}

TURNS TO JUDGE (turns {first} to {last}):
{judged}"""
    return [Message(role="system", content=SYSTEM), Message(role="user", content=user)]


def sanitize(
    world: WorldState,
    suspect_id: str,
    verdict: TurnVerdict,
    turn: int,
    evidence_shown: bool = True,
) -> TurnVerdict:
    """Drop findings that cannot be right.

    A self contradiction must cite a real earlier turn; an evidence contradiction needs
    evidence to have been shown; leaks and admissions must cite real ids.
    """
    hidden_ids = {f.id for f in hidden_facts(world, suspect_id)}
    own_secrets = {s.id for s in world.secrets_of(suspect_id)}

    def plausible(c: Contradiction) -> bool:
        if c.kind == "self":
            return c.earlier_turn is not None and 1 <= c.earlier_turn < turn
        return evidence_shown

    return TurnVerdict(
        contradictions=[c for c in verdict.contradictions if plausible(c)],
        leaks=[leak for leak in verdict.leaks if leak.fact_id in hidden_ids],
        admitted_secret_ids=sorted(set(verdict.admitted_secret_ids) & own_secrets),
    )


async def judge_batch(
    gateway: LLMGateway,
    world: WorldState,
    suspect_id: str,
    cover: CoverStory,
    transcript: list[Exchange],
    start: int,
    end: int,
) -> tuple[dict[int, TurnVerdict], str]:
    """Judge transcript[start:end] in one call.

    Returns a sanitized verdict for every turn in the batch (clean turns get an empty
    verdict) and the model that produced them. Findings for turns outside the batch are
    dropped.
    """
    response = await gateway.complete(
        Role.EVALUATOR,
        build_judge_messages(world, suspect_id, cover, transcript, start, end),
        response_model=BatchVerdict,
        max_tokens=JUDGE_MAX_TOKENS,
    )
    assert response.parsed is not None
    by_turn: dict[int, TurnVerdict] = {ex.turn: TurnVerdict() for ex in transcript[start:end]}
    for findings in response.parsed.turns:
        if findings.turn not in by_turn:
            continue
        current = by_turn[findings.turn]
        by_turn[findings.turn] = TurnVerdict(
            contradictions=current.contradictions + findings.contradictions,
            leaks=current.leaks + findings.leaks,
            admitted_secret_ids=current.admitted_secret_ids + findings.admitted_secret_ids,
        )
    first_shown_turn = min(
        (ex.turn for ex in transcript[:end] if ex.shown_evidence_id), default=None
    )
    return {
        turn: sanitize(
            world,
            suspect_id,
            verdict,
            turn,
            evidence_shown=first_shown_turn is not None and first_shown_turn <= turn,
        )
        for turn, verdict in by_turn.items()
    }, response.model
