"""A game session: one verified case pinned to one player (spec: game session).

Owns the action budget, found evidence, pinned claims, the five engine suspects (sharing
one claims store, so cross-suspect checks work), contradiction hints on the detective's
side, the accusation, and the replay. Actions are serialised per session.
"""

from __future__ import annotations

import asyncio
import random
import uuid
from collections import Counter
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from whodunit.cases import CaseBundle
from whodunit.claims.checks import evidence_conflict, evidence_facts, pair_conflict
from whodunit.claims.model import Claim
from whodunit.claims.store import ClaimStore, InMemoryClaimStore
from whodunit.engine.suspect import EngineSuspect
from whodunit.game.collusion import Whisper, apply, plan_whispers
from whodunit.game.framing import Frame, plan_frame
from whodunit.game.rules import (
    COSTS,
    DIFFICULTY,
    Action,
    HintMode,
    Score,
    composure_for,
    score_accusation,
)
from whodunit.game.views import (
    ClaimView,
    EvidenceView,
    Hint,
    claim_view,
    describe_claim,
    evidence_view,
)
from whodunit.llm.gateway import LLMGateway
from whodunit.suspects.baseline import Exchange
from whodunit.world.knowledge import CaseFile, build_case_file
from whodunit.world.models import Difficulty, WorldState

MAX_QUESTION_CHARS = 500


def _exchange_to_dict(ex: Exchange) -> dict[str, Any]:
    return {
        "turn": ex.turn,
        "question": ex.question,
        "shown_evidence_id": ex.shown_evidence_id,
        "reply": ex.reply,
        "model": ex.model,
        "latency_ms": ex.latency_ms,
        "meta": ex.meta,
    }


def _exchange_from_dict(d: dict[str, Any]) -> Exchange:
    return Exchange(**d)


class GameError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True)


class ReplyResult(_Model):
    suspect_id: str
    reply: str
    mood: str
    claims: list[ClaimView]
    hints: list[Hint]
    actions_left: int


class SearchResult(_Model):
    location_id: str
    thorough: bool
    found: list[EvidenceView]
    actions_left: int


class PinResult(_Model):
    pinned: list[ClaimView]
    hints: list[Hint]


class AccusationResult(_Model):
    killer_id: str
    method: str
    motive: str
    score: Score
    truth: dict[str, str]


class LogEntry(_Model):
    seq: int
    action: Action
    suspect_id: str | None = None
    location_id: str | None = None
    evidence_id: str | None = None
    claim_id: str | None = None
    question: str | None = None
    reply: str | None = None
    claim_ids: list[str] = Field(default_factory=list)
    hints: list[Hint] = Field(default_factory=list)
    actions_left: int


class GameSession:
    def __init__(
        self,
        bundle: CaseBundle,
        gateway: LLMGateway,
        *,
        difficulty: Difficulty = Difficulty.NORMAL,
        store: ClaimStore | None = None,
        session_id: str | None = None,
    ):
        if bundle.accusation is None:
            raise GameError("unplayable_case", "this case has no accusation choices")
        self.id = session_id or f"g_{uuid.uuid4().hex[:12]}"
        self.bundle = bundle
        self.world: WorldState = bundle.world
        self.gateway = gateway
        self.difficulty = difficulty
        self.settings = DIFFICULTY[difficulty]
        self.store = store or InMemoryClaimStore()
        self.actions_left = self.settings.budget
        self.status = "live"
        self.found: list[str] = []
        self.examined: set[str] = set()
        self.searches: Counter[str] = Counter()
        self.pinned: list[str] = []
        self.log: list[LogEntry] = []
        self.hints: list[Hint] = []
        self.result: AccusationResult | None = None
        self.suspects: dict[str, EngineSuspect] = {}
        self.frame: Frame | None = (
            plan_frame(self.world, bundle.covers) if self.settings.framing else None
        )
        """Hard: whom the killer frames, and how (shown in the replay)."""
        self.offscreen: list[Whisper] = []
        """Hard: what allies whispered to each other between questions."""
        self._lock = asyncio.Lock()

    # --- public views ------------------------------------------------------------------

    def case_file(self) -> CaseFile:
        return build_case_file(self.world)

    def state(self) -> dict[str, Any]:
        return {
            "session_id": self.id,
            "case_id": self.world.case.id,
            "difficulty": self.difficulty.value,
            "status": self.status,
            "budget": self.settings.budget,
            "actions_left": self.actions_left,
            "found_evidence": [self._evidence(e).model_dump() for e in self.found],
            "searched": dict(self.searches),
            "pinned": self.pinned,
            "hints": [h.model_dump() for h in self.hints] if self._show_hints else [],
            "moods": {sid: s.state.mood.value for sid, s in self.suspects.items()},
            "accusation_options": {
                "suspects": [c.id for c in self.world.suspects],
                "methods": list(self.options()[0]),
                "motives": list(self.options()[1]),
            },
            "result": self.result.model_dump() if self.result else None,
        }

    async def board(self) -> dict[str, Any]:
        """What the player's case board shows, for reloading the page mid-game:
        transcripts per suspect with their pinnable claims, and the pinned claims."""
        claims = {c.claim_id: c for c in await self.store.session_claims(self.id)}
        transcripts: dict[str, list[dict[str, Any]]] = {}
        for entry in self.log:
            if entry.action not in {Action.INTERROGATE, Action.CONFRONT}:
                continue
            transcripts.setdefault(entry.suspect_id, []).append(
                {
                    "question": entry.question,
                    "evidence_id": entry.evidence_id,
                    "reply": entry.reply,
                    "claims": [
                        claim_view(self.world, claims[i]).model_dump()
                        for i in entry.claim_ids
                        if i in claims
                    ],
                }
            )
        return {
            "transcripts": transcripts,
            "pinned": [
                claim_view(self.world, claims[p]).model_dump() for p in self.pinned if p in claims
            ],
        }

    def options(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Methods and motives in this session's own order. A case file may list the
        true answer first (hand-written ones often do); shuffling per session, seeded
        by its id, keeps the order stable across reloads but never a giveaway."""
        rng = random.Random(self.id)
        methods = list(self.bundle.accusation.methods)
        motives = list(self.bundle.accusation.motives)
        rng.shuffle(methods)
        rng.shuffle(motives)
        return tuple(methods), tuple(motives)

    @property
    def _show_hints(self) -> bool:
        return self.settings.hints is HintMode.HIGHLIGHT

    # --- actions -----------------------------------------------------------------------

    async def interrogate(self, suspect_id: str, question: str) -> ReplyResult:
        question = self._clean_question(question)
        async with self._lock:
            self._spend(Action.INTERROGATE)
            return await self._ask(Action.INTERROGATE, suspect_id, question, None)

    async def confront(
        self, suspect_id: str, evidence_id: str, question: str | None = None
    ) -> ReplyResult:
        if evidence_id not in self.found:
            raise GameError("evidence_not_found", "you can only show evidence you have found")
        question = self._clean_question(question or "Can you explain this?")
        async with self._lock:
            self._spend(Action.CONFRONT)
            return await self._ask(Action.CONFRONT, suspect_id, question, evidence_id)

    async def search(self, location_id: str) -> SearchResult:
        if not self.world.has_location(location_id):
            raise GameError("unknown_location", f"no such place: {location_id}")
        async with self._lock:
            self._spend(Action.SEARCH)
            self.searches[location_id] += 1
            thorough = self.searches[location_id] >= 2
            new = [
                ev.id
                for ev in self.world.evidence
                if ev.location_id == location_id
                and ev.id not in self.found
                and (thorough or not ev.hidden)
            ]
            self.found.extend(new)
            self._log(Action.SEARCH, location_id=location_id)
            return SearchResult(
                location_id=location_id,
                thorough=thorough,
                found=[self._evidence(e) for e in new],
                actions_left=self.actions_left,
            )

    async def examine(self, evidence_id: str) -> EvidenceView:
        if evidence_id not in self.found:
            raise GameError("evidence_not_found", "you have not found that item")
        async with self._lock:
            self.examined.add(evidence_id)
            self._log(Action.EXAMINE, evidence_id=evidence_id)
            return self._evidence(evidence_id)

    async def pin(self, claim_id: str) -> PinResult:
        async with self._lock:
            claims = {c.claim_id: c for c in await self.store.session_claims(self.id)}
            if claim_id not in claims or claims[claim_id].free_form:
                raise GameError("unknown_claim", "no such claim to pin")
            new_hints = []
            if claim_id not in self.pinned:
                new_hints = self._hints_for(
                    claims[claim_id], [claims[p] for p in self.pinned if p in claims]
                )
                self.pinned.append(claim_id)
                self.hints.extend(new_hints)
            self._log(Action.PIN, claim_id=claim_id, hints=new_hints)
            return PinResult(
                pinned=[claim_view(self.world, claims[p]) for p in self.pinned if p in claims],
                hints=new_hints if self._show_hints else [],
            )

    async def accuse(self, killer_id: str, method: str, motive: str) -> AccusationResult:
        options = self.bundle.accusation
        if killer_id not in {c.id for c in self.world.suspects}:
            raise GameError("unknown_suspect", f"no such suspect: {killer_id}")
        if method not in options.methods or motive not in options.motives:
            raise GameError("bad_choice", "choose a method and motive from the options")
        async with self._lock:
            self._require_live()
            case = self.world.case
            score = score_accusation(
                killer_correct=killer_id == case.killer_id,
                method_correct=method == case.method,
                motive_correct=motive == case.motive,
                actions_left=self.actions_left,
                budget=self.settings.budget,
            )
            self.result = AccusationResult(
                killer_id=killer_id,
                method=method,
                motive=motive,
                score=score,
                truth={"killer_id": case.killer_id, "method": case.method, "motive": case.motive},
            )
            self.status = "closed"
            self._log(Action.ACCUSE)
            return self.result

    async def replay(self) -> dict[str, Any]:
        """The whole truth: timeline, every claim with its truth value, the player's log."""
        if self.status != "closed":
            raise GameError("case_open", "the replay unlocks after you accuse")
        claims = await self.store.session_claims(self.id)
        world = self.world
        return {
            "session_id": self.id,
            "result": self.result.model_dump() if self.result else None,
            "timeline": [
                {
                    "id": e.id,
                    "t_start": e.t_start,
                    "t_end": e.t_end,
                    "location": world.location(e.location_id).name,
                    "participants": [world.character(p).name for p in e.participants],
                    "witnesses": [world.character(w).name for w in e.witnesses],
                    "kind": e.kind.value,
                    "description": e.description,
                }
                for e in sorted(world.events, key=lambda e: world.event_interval(e).start)
            ],
            "cast": {c.id: c.name for c in world.characters},
            "secrets": [
                {
                    "id": s.id,
                    "owner_id": s.owner_id,
                    "owner": world.character(s.owner_id).name,
                    "content": s.content,
                }
                for s in world.secrets
            ],
            "claims": [
                {
                    **claim_view(world, c).model_dump(),
                    "truth_value": c.truth_value,
                    "source_utterance": c.source_utterance,
                }
                for c in claims
                if not c.free_form
            ],
            "log": [entry.model_dump() for entry in self.log],
            "hints": [h.model_dump() for h in self.hints],
            "offscreen": [
                {
                    **w.to_dict(),
                    "from": world.character(w.from_id).name,
                    "to": world.character(w.to_id).name,
                }
                for w in self.offscreen
            ],
            "framing": (
                {**self.frame.to_dict(), "target": world.character(self.frame.target_id).name}
                if self.frame
                else None
            ),
            "suspects": {
                sid: {
                    "final_pressure": round(s.state.pressure, 3),
                    "revealed": sorted(s.state.revealed),
                    "turns": [
                        ex.meta | {"question": ex.question, "reply": ex.reply} for ex in s.history
                    ],  # fmt: skip
                }
                for sid, s in self.suspects.items()
            },
        }

    # --- hot state (Redis) --------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        """Everything needed to resume this session except the claims, which live in the
        claims store. Spec: hot state (pressure, mood, detective model, recent turns)."""
        return {
            "id": self.id,
            "case_id": self.world.case.id,
            "difficulty": self.difficulty.value,
            "actions_left": self.actions_left,
            "status": self.status,
            "found": self.found,
            "examined": sorted(self.examined),
            "searches": dict(self.searches),
            "pinned": self.pinned,
            "log": [e.model_dump(mode="json") for e in self.log],
            "hints": [h.model_dump() for h in self.hints],
            "result": self.result.model_dump(mode="json") if self.result else None,
            "offscreen": [w.to_dict() for w in self.offscreen],
            "suspects": {
                sid: {
                    "whispers": s.whispers,
                    "warned_times": s.warned_times,
                    "conceded": sorted(s.conceded),
                    "pressure": s.state.pressure,
                    "composure": s.state.composure,
                    "revealed": sorted(s.state.revealed),
                    "shown_evidence": s.state.shown_evidence,
                    "history": [_exchange_to_dict(ex) for ex in s.history],
                }
                for sid, s in self.suspects.items()
            },
        }

    @classmethod
    def restore(
        cls,
        data: dict[str, Any],
        bundle: CaseBundle,
        gateway: LLMGateway,
        store: ClaimStore,
    ) -> GameSession:
        g = cls(
            bundle,
            gateway,
            difficulty=Difficulty(data["difficulty"]),
            store=store,
            session_id=data["id"],
        )
        g.actions_left = data["actions_left"]
        g.status = data["status"]
        g.found = list(data["found"])
        g.examined = set(data["examined"])
        g.searches = Counter(data["searches"])
        g.pinned = list(data["pinned"])
        g.log = [LogEntry.model_validate(e) for e in data["log"]]
        g.hints = [Hint.model_validate(h) for h in data["hints"]]
        g.result = AccusationResult.model_validate(data["result"]) if data["result"] else None
        g.offscreen = [Whisper.from_dict(w) for w in data.get("offscreen", [])]
        for sid, s in data["suspects"].items():
            suspect = g.suspect(sid)
            suspect.state.pressure = s["pressure"]
            suspect.state.composure = s["composure"]
            suspect.state.revealed = set(s["revealed"])
            suspect.state.shown_evidence = list(s["shown_evidence"])
            suspect.history = [_exchange_from_dict(x) for x in s["history"]]
            suspect.whispers = list(s.get("whispers", []))
            suspect.warned_times = list(s.get("warned_times", []))
            suspect.conceded = set(s.get("conceded", []))
        return g

    # --- internals ---------------------------------------------------------------------

    def suspect(self, suspect_id: str) -> EngineSuspect:
        if suspect_id not in {c.id for c in self.world.suspects}:
            raise GameError("unknown_suspect", f"no such suspect: {suspect_id}")
        if suspect_id not in self.suspects:
            cover = self.bundle.covers.for_suspect(suspect_id)
            self.suspects[suspect_id] = EngineSuspect(
                self.world,
                suspect_id,
                cover,
                self.gateway,
                store=self.store,
                session_id=self.id,
                composure=composure_for(cover.composure, self.difficulty),
                frame=self.frame,
            )
        return self.suspects[suspect_id]

    async def _ask(
        self, action: Action, suspect_id: str, question: str, evidence_id: str | None
    ) -> ReplyResult:
        suspect = self.suspect(suspect_id)
        exchange = await suspect.ask(question, evidence_id)
        claims = {c.claim_id: c for c in await self.store.session_claims(self.id)}
        new_claims = [claims[i] for i in exchange.meta["claims"] if not claims[i].free_form]
        pinned = [claims[p] for p in self.pinned if p in claims]
        new_hints = [h for c in new_claims for h in self._hints_for(c, pinned)]
        self.hints.extend(new_hints)
        self._log(
            action,
            suspect_id=suspect_id,
            evidence_id=evidence_id,
            question=question,
            reply=exchange.reply,
            claim_ids=[c.claim_id for c in new_claims],
            hints=new_hints,
        )
        if self.settings.collusion:
            # Off-screen, before the next action is taken (spec: concurrency).
            listeners = {c.id: self.suspect(c.id) for c in self.world.suspects}
            for w in plan_whispers(self.world, suspect, exchange, listeners, len(self.log)):
                apply(self.world, listeners[w.to_id], w)
                self.offscreen.append(w)
        return ReplyResult(
            suspect_id=suspect_id,
            reply=exchange.reply,
            mood=suspect.state.mood.value,
            claims=[claim_view(self.world, c) for c in new_claims],
            hints=new_hints if self._show_hints else [],
            actions_left=self.actions_left,
        )

    def _hints_for(self, claim: Claim, pinned: list[Claim]) -> list[Hint]:
        """The consistency engine pointed at the detective's board: a claim against the
        claims the player pinned and the evidence they found."""
        out = []
        for other in pinned:
            if other.claim_id == claim.claim_id:
                continue
            hit = pair_conflict(self.world, claim, other)
            if hit:
                out.append(
                    Hint(
                        claim_id=claim.claim_id,
                        conflicts_with=other.claim_id,
                        reason=(
                            f"{describe_claim(self.world, claim)} / "
                            f"{describe_claim(self.world, other)}"
                        ),
                    )
                )
        for fact in evidence_facts(self.world, self.found):
            hit = evidence_conflict(self.world, claim, fact)
            if hit and hit[2]:  # blocking: the evidence plainly disproves the claim
                out.append(
                    Hint(
                        claim_id=claim.claim_id,
                        conflicts_with=fact.evidence_id,
                        reason=f"{describe_claim(self.world, claim)} / {self._evidence(fact.evidence_id).kind} found in the {self.world.location(self.world.evidence_item(fact.evidence_id).location_id).name}",
                    )
                )
        return out

    def _evidence(self, evidence_id: str) -> EvidenceView:
        return evidence_view(
            self.world,
            self.world.evidence_item(evidence_id),
            examined=evidence_id in self.examined,
        )

    def _require_live(self) -> None:
        if self.status != "live":
            raise GameError("case_closed", "this case is closed")

    def _spend(self, action: Action) -> None:
        self._require_live()
        cost = COSTS[action]
        if cost > self.actions_left:
            raise GameError(
                "out_of_actions",
                f"{action.value} costs {cost} and you have {self.actions_left} left: accuse",
            )
        self.actions_left -= cost

    def _clean_question(self, question: str) -> str:
        text = " ".join(question.split())
        if not text:
            raise GameError("empty_question", "ask something")
        return text[:MAX_QUESTION_CHARS]

    def _log(self, action: Action, **fields: Any) -> None:
        self.log.append(
            LogEntry(seq=len(self.log) + 1, action=action, actions_left=self.actions_left, **fields)
        )
