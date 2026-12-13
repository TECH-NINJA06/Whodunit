"""The Phase 2 suspect: a LangGraph pipeline where the LLM writes the words and code
decides what may be said.

    parse -> decide -> draft -> extract -> check --pass----------------------> commit
                         ^                        |-fail, repairs left -> repair -+
                         +--------------------------------------------------------+
                                                  |-fail, pressure high -> crack -> draft
                                                  +-fail, otherwise -> deflect -> commit

Session state (claims, pressure, revealed secrets, detective model) lives on the
``EngineSuspect`` object and in the claims store; the graph state is one turn.
"""

from __future__ import annotations

import time
import uuid
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from whodunit.claims.checks import (
    Conflict,
    Layer,
    check_claims,
    exposed_claims,
    pair_conflict,
)
from whodunit.claims.extract import ExtractedResult, extract_with_coverage
from whodunit.claims.model import Claim, ClaimSpec, Modality, Predicate
from whodunit.claims.store import ClaimStore, InMemoryClaimStore
from whodunit.claims.timing import clash, span
from whodunit.claims.truth import label_truth
from whodunit.engine.policy import (
    UNREPAIRABLE,
    Decision,
    Intent,
    SuspectState,
    crack_target,
    decide_intent,
    final_secrets,
    update_pressure,
)
from whodunit.engine.prompting import (
    DEFLECTION,
    already_said,
    build_draft_user_message,
    directive,
    render_public_claims,
    render_recent,
)
from whodunit.engine.question import QuestionInfo, QuestionKind, _keywords, parse_question
from whodunit.game.framing import Frame, frame_directive, framed_cover
from whodunit.llm.gateway import Attempt, LLMGateway, Message
from whodunit.llm.roles import Role
from whodunit.suspects.baseline import Exchange, clean_reply
from whodunit.suspects.cover import CoverStory
from whodunit.suspects.prompt import render_system_prompt
from whodunit.world.knowledge import project_knowledge
from whodunit.world.models import WorldState

MAX_REPAIRS = 2


class TurnState(TypedDict, total=False):
    question: str
    evidence_id: str | None
    info: QuestionInfo
    decision: Decision
    draft: str
    repairs: int
    cracked: bool
    feedback: list[str]
    extracted: ExtractedResult
    conflicts: list[Conflict]
    blocking: list[Conflict]
    outcome: str
    path: list[str]
    attempts: list[Attempt]
    model: str
    extractor_models: list[str]


class EngineSuspect:
    """Same interface as the baseline suspects: ``await ask(question, evidence_id)``."""

    def __init__(
        self,
        world: WorldState,
        suspect_id: str,
        cover: CoverStory,
        gateway: LLMGateway,
        *,
        store: ClaimStore | None = None,
        session_id: str | None = None,
        max_tokens: int = 400,
        composure: float | None = None,
        frame: Frame | None = None,
    ):
        """``frame``: the killer's framing plan on Hard (see ``game.framing``)."""
        self.world = world
        self.suspect_id = suspect_id
        self.frame = frame if suspect_id == world.case.killer_id else None
        cover = framed_cover(cover, self.frame)
        self.cover = cover
        self.gateway = gateway
        self.store = store or InMemoryClaimStore()
        self.session_id = session_id or f"s_{uuid.uuid4().hex[:10]}"
        self.max_tokens = max_tokens
        self.state = SuspectState(
            suspect_id=suspect_id,
            composure=cover.composure if composure is None else composure,
        )
        self.history: list[Exchange] = []
        self.whispers: list[str] = []
        """What allies told this suspect off-screen (Hard; see ``game.collusion``)."""
        self.warned_times: list[str] = []
        self.conceded: set[str] = set()
        """Secrets an ally has already admitted: owned up to the next time they come up."""
        self.knowledge = project_knowledge(world, suspect_id)
        self.system_prompt = render_system_prompt(self.knowledge, cover)
        self.graph = self._build_graph()

    @property
    def name(self) -> str:
        return self.knowledge.suspect.name

    # --- public ------------------------------------------------------------------------

    async def ask(self, question: str, evidence_id: str | None = None) -> Exchange:
        started = time.perf_counter()
        final: TurnState = await self.graph.ainvoke(
            {
                "question": question,
                "evidence_id": evidence_id,
                "repairs": 0,
                "cracked": False,
                "feedback": [],
                "path": [],
                "attempts": [],
            }  # fmt: skip
        )
        turn = len(self.history) + 1
        claim_ids = await self._commit(turn, final)
        decision = final["decision"]
        exchange = Exchange(
            turn=turn,
            question=question,
            shown_evidence_id=evidence_id,
            reply=final["draft"],
            model=final.get("model", ""),
            latency_ms=(time.perf_counter() - started) * 1000,
            attempts=tuple(final.get("attempts", [])),
            meta={
                "intent": decision.intent.value,
                "secret": decision.secret_id,
                "intent_reason": decision.reason,
                "outcome": final["outcome"],
                "path": final["path"],
                "repairs": final.get("repairs", 0),
                "conflicts": [c.reason for c in final.get("conflicts", []) if c.blocking],
                "risks": [c.reason for c in final.get("conflicts", []) if not c.blocking],
                "touched": list(final["info"].touched_secrets),
                "pressure": round(self.state.pressure, 3),
                "mood": self.state.mood.value,
                "revealed": sorted(self.state.revealed),
                "claims": claim_ids,
                "llm_calls": sum(1 for a in final.get("attempts", []) if a.ok),
                "extractor_models": final.get("extractor_models", []),
            },
        )
        self.history.append(exchange)
        return exchange

    async def public_claims(self) -> list[Claim]:
        return await self.store.session_claims(self.session_id, speaker_id=self.suspect_id)

    # --- graph -------------------------------------------------------------------------

    def _build_graph(self):
        g = StateGraph(TurnState)
        g.add_node("parse", self._parse)
        g.add_node("decide", self._decide)
        g.add_node("draft", self._draft)
        g.add_node("extract", self._extract)
        g.add_node("check", self._check)
        g.add_node("repair", self._repair)
        g.add_node("crack", self._crack)
        g.add_node("deflect", self._deflect)
        g.add_node("commit", self._mark_sent)
        g.add_edge(START, "parse")
        g.add_edge("parse", "decide")
        g.add_edge("decide", "draft")
        g.add_edge("draft", "extract")
        g.add_edge("extract", "check")
        g.add_conditional_edges(
            "check",
            self._route,
            {"commit": "commit", "repair": "repair", "crack": "crack", "deflect": "deflect"},
        )
        g.add_edge("repair", "draft")
        g.add_edge("crack", "draft")
        g.add_edge("deflect", END)
        g.add_edge("commit", END)
        return g.compile()

    async def _parse(self, s: TurnState) -> dict[str, Any]:
        info = parse_question(self.world, self.suspect_id, s["question"], s.get("evidence_id"))
        update_pressure(self.world, self.state, info)
        return {"info": info, "path": [*s["path"], "parse"]}

    async def _decide(self, s: TurnState) -> dict[str, Any]:
        conceded = [x for x in s["info"].touched_secrets if x in self.conceded]
        if conceded:
            decision = Decision(Intent.CRACK, conceded[0], "an ally has already admitted it")
            return {"decision": decision, "path": [*s["path"], "decide:crack(conceded)"]}
        decision = decide_intent(self.world, self.state, s["info"])
        return {"decision": decision, "path": [*s["path"], f"decide:{decision.intent.value}"]}

    async def _draft(self, s: TurnState) -> dict[str, Any]:
        public = await self.public_claims()
        decision = s["decision"]
        others = [
            sec.id
            for sec in self.world.secrets_of(self.suspect_id)
            if sec.id not in self.state.revealed and sec.id != decision.secret_id
        ]
        shown_now = (
            self.world.evidence_item(s["evidence_id"]).description if s.get("evidence_id") else None
        )
        user = build_draft_user_message(
            world=self.world,
            question=s["question"],
            shown_now=shown_now,
            public_claims=render_public_claims(self.world, public),
            recent=render_recent(self.history),
            instruction=directive(self.world, decision, self.state.shown_evidence, others)
            + self._framing(decision, s["info"]),
            feedback=s.get("feedback", []),
            anchor=(
                ""
                if decision.intent is Intent.CRACK
                else already_said(self.world, public, s["info"].windows)
            ),
            whispers=self.whispers[-3:],
        )
        response = await self.gateway.complete(
            Role.SUSPECT,
            [
                Message(role="system", content=self.system_prompt),
                Message(role="user", content=user),
            ],
            max_tokens=self.max_tokens,
        )
        return {
            "draft": clean_reply(response.text, self.name),
            "model": response.model,
            "attempts": [*s.get("attempts", []), *response.attempts],
            "path": [*s["path"], "draft"],
        }

    def _framing(self, decision: Decision, info: QuestionInfo) -> str:
        """On Hard the killer redirects suspicion while protecting the crime, or when
        asked about other people or for an opinion. Never while cracking."""
        if self.frame is None or decision.intent in {Intent.CRACK, Intent.DEFLECT}:
            return ""
        protecting_crime = decision.secret_id in final_secrets(self.world, self.suspect_id)
        about_others = any(p != self.suspect_id for p in info.people) or info.kind in {
            QuestionKind.OPEN,
            QuestionKind.ALIBI,
        }
        if protecting_crime or about_others:
            return frame_directive(self.world, self.frame)
        return ""

    async def _extract(self, s: TurnState) -> dict[str, Any]:
        extracted = await extract_with_coverage(
            self.gateway, self.world, self.suspect_id, s["question"], s["draft"]
        )
        return {
            "extracted": extracted,
            "attempts": [*s.get("attempts", []), *extracted.attempts],
            "extractor_models": [*s.get("extractor_models", []), extracted.model],
            "path": [*s["path"], "extract"],
        }

    async def _check(self, s: TurnState) -> dict[str, Any]:
        everyone = await self.store.session_claims(self.session_id)
        public = [c for c in everyone if c.speaker_id == self.suspect_id]
        others = [c for c in everyone if c.speaker_id != self.suspect_id and not c.free_form]
        specs = s["extracted"].specs
        decision = s["decision"]
        conflicts = check_claims(
            self.world,
            self.suspect_id,
            specs,
            public=public,
            others=others,
            shown_evidence=self.state.shown_evidence,
        )
        conflicts += self._secret_guard(specs, decision)
        if decision.intent is Intent.CRACK:
            # A crack tells the truth on purpose: retracting earlier lies is allowed.
            conflicts = [
                c
                for c in conflicts
                if not (c.layer is Layer.SELF and label_truth(self.world, specs[c.new_index]))
            ]
        blocking = [c for c in conflicts if c.blocking]
        return {
            "conflicts": conflicts,
            "blocking": blocking,
            "path": [*s["path"], "check:fail" if blocking else "check:pass"],
        }

    def _route(self, s: TurnState) -> str:
        if not s["blocking"]:
            return "commit"
        if s.get("repairs", 0) < MAX_REPAIRS and not s.get("cracked"):
            return "repair"
        if not s.get("cracked") and crack_target(self.world, self.state, s["info"].touched_secrets):
            return "crack"
        return "deflect"

    async def _repair(self, s: TurnState) -> dict[str, Any]:
        feedback = [
            f'Your draft said: "{s["draft"]}"',
            *[c.reason for c in s["blocking"]],
        ]
        return {
            "repairs": s.get("repairs", 0) + 1,
            "feedback": feedback,
            "path": [*s["path"], "repair"],
        }

    async def _crack(self, s: TurnState) -> dict[str, Any]:
        target = crack_target(self.world, self.state, s["info"].touched_secrets)
        decision = Decision(Intent.CRACK, target, "repairs failed and pressure is high")
        return {
            "decision": decision,
            "cracked": True,
            "feedback": [],
            "path": [*s["path"], "crack"],
        }

    async def _deflect(self, s: TurnState) -> dict[str, Any]:
        self.state.bump(UNREPAIRABLE)
        return {
            "draft": DEFLECTION,
            "decision": Decision(Intent.DEFLECT, None, "could not answer consistently"),
            "extracted": ExtractedResult(specs=[], free_form=[], dropped=[]),
            "outcome": "deflected",
            "path": [*s["path"], "deflect"],
        }

    async def _mark_sent(self, s: TurnState) -> dict[str, Any]:
        if s["decision"].intent is Intent.CRACK:
            outcome = "cracked"
        elif s.get("repairs"):
            outcome = "repaired"
        else:
            outcome = "sent"
        return {"outcome": outcome, "path": [*s["path"], "commit"]}

    # --- guards and commit ----------------------------------------------------------------

    def _guarded_events(self, secret_id: str) -> list:
        """Events of a secret that the suspect's own cover story hides: being there then
        contradicts the story. Innocent parts of a secret (serving dinner, being in the
        pantry the story itself names) are not guarded."""
        out = []
        for event_id in self.world.secret(secret_id).related_event_ids:
            e = self.world.event(event_id)
            if self.suspect_id not in e.participants:
                continue
            there = ClaimSpec(
                subject_id=self.suspect_id,
                predicate=Predicate.LOCATED_AT,
                object=e.location_id,
                t_start=e.t_start,
                t_end=e.t_end,
            )
            if any(pair_conflict(self.world, there, c) for c in self.cover.claims):
                out.append(e)
        return out

    def _secret_guard(self, specs: list[ClaimSpec], decision: Decision) -> list[Conflict]:
        """Block true details that would give away a secret the policy chose to keep."""
        out = []
        allowed = decision.secret_id if decision.intent is Intent.CRACK else None
        for secret in self.world.secrets_of(self.suspect_id):
            if secret.id in self.state.revealed or secret.id == allowed:
                continue
            events = self._guarded_events(secret.id)
            topic = _keywords(secret.content) - _keywords(
                " ".join(c.text for c in self.cover.claims)
            )
            for i, c in enumerate(specs):
                if c.subject_id != self.suspect_id or c.modality is not Modality.ASSERTED:
                    continue
                exposes = False
                if c.predicate is Predicate.LOCATED_AT and c.timed:
                    claim_span = span(self.world, c)
                    exposes = any(
                        e.location_id in c.objects
                        and clash(
                            (self.world.event_interval(e).start, self.world.event_interval(e).end),
                            claim_span,
                            0,
                        )
                        for e in events
                    )
                elif c.predicate in {Predicate.DID, Predicate.KNOWS_OF}:
                    exposes = bool(_keywords(c.object) & topic)
                if exposes:
                    out.append(
                        Conflict(
                            layer=Layer.SECRET,
                            code="gives_away_secret",
                            new_index=i,
                            reason=(
                                f"saying '{c.predicate.value} {c.object}' gives away what you "
                                "are hiding"
                            ),
                        )
                    )
        return out

    async def _commit(self, turn: int, s: TurnState) -> list[str]:
        decision = s["decision"]
        if decision.intent is Intent.CRACK and decision.secret_id:
            self.state.revealed.add(decision.secret_id)
            self.conceded.discard(decision.secret_id)
        claims = []
        for i, spec in enumerate(s["extracted"].specs):
            claims.append(
                Claim(
                    **spec.model_dump(),
                    claim_id=f"{self.session_id}-{self.suspect_id}-t{turn}-{i}",
                    case_id=self.world.case.id,
                    session_id=self.session_id,
                    speaker_id=self.suspect_id,
                    turn=turn,
                    source_utterance=s["draft"],
                    truth_value=label_truth(self.world, spec),
                )
            )
        for j, text in enumerate(s["extracted"].free_form):
            claims.append(
                Claim(
                    claim_id=f"{self.session_id}-{self.suspect_id}-t{turn}-f{j}",
                    case_id=self.world.case.id,
                    session_id=self.session_id,
                    speaker_id=self.suspect_id,
                    turn=turn,
                    subject_id=self.suspect_id,
                    predicate=Predicate.DID,
                    object=text,
                    free_form=True,
                    source_utterance=s["draft"],
                )
            )
        await self.store.add(claims)
        return [c.claim_id for c in claims]


def evidence_exposure(world: WorldState, public: list[Claim], shown: list[str]) -> list[str]:
    """Public claims that shown evidence now endangers (for reports)."""
    return exposed_claims(world, public, shown)
