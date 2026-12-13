"""Simulated detectives (spec: Verifier, N detective agents with different strategies).

A detective plays a real GameSession: the same rules, budget and suspects a person gets.
Each step it reads its notebook (the case file, evidence found, what every suspect has
claimed, contradictions spotted) and chooses one move. Bookkeeping a careful player does
for free is done in code: every item found is examined and every claim is pinned, so the
board's contradiction hints appear. At the end it accuses and names the clues that
convinced it, which is how the verifier tells clue paths apart.

A move the model gets wrong (unknown target, an unaffordable search, a failed call) is
noted in the notebook; two in a row and a fallback move is played instead. Fallbacks use
only what the detective can see, never the hidden truth.
"""

from __future__ import annotations

import contextlib
import difflib
import random
import re
from collections import Counter
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from whodunit.cases import CaseBundle
from whodunit.claims.store import ClaimStore
from whodunit.game.rules import COSTS, Action
from whodunit.game.session import GameError, GameSession, ReplyResult
from whodunit.llm.gateway import LLMError, LLMGateway, Message
from whodunit.llm.roles import Role
from whodunit.world.models import Difficulty


class Profile(StrEnum):
    METHODICAL = "methodical"
    AGGRESSIVE = "aggressive"
    EVIDENCE_FIRST = "evidence_first"
    GOSSIP_FIRST = "gossip_first"


STYLE: dict[Profile, str] = {
    Profile.METHODICAL: (
        "You are methodical. Establish where every suspect was around the time of death, "
        "then test each account against the others and against the evidence."
    ),
    Profile.AGGRESSIVE: (
        "You are aggressive. Confront suspects with evidence as soon as you have any, "
        "challenge every contradiction directly, and keep pressing the most suspicious one."
    ),
    Profile.EVIDENCE_FIRST: (
        "You trust evidence over talk. Search the scene and nearby rooms first, then "
        "confront suspects with what you found."
    ),
    Profile.GOSSIP_FIRST: (
        "You work through people. Ask each suspect about the others: who they saw, who "
        "quarrelled with the victim, who had reason. Search only to check a lead."
    ),
}

PROFILES: tuple[Profile, ...] = tuple(Profile)


class Move(BaseModel):
    model_config = ConfigDict(extra="ignore")

    action: Literal["interrogate", "confront", "search", "accuse"]
    suspect: str | None = None
    place: str | None = None
    evidence: str | None = None
    question: str | None = None


class Verdict(BaseModel):
    model_config = ConfigDict(extra="ignore")

    killer: str
    method: int | str
    motive: int | str
    key_clues: list[str] = []
    reasoning: str = ""


@dataclass
class MoveRecord:
    step: int
    action: str
    target: str | None
    ok: bool
    fallback: bool = False
    error: str | None = None


@dataclass
class DetectiveRun:
    profile: Profile
    solved: bool
    """The right killer."""
    full_solve: bool
    """Killer, method and motive."""
    score: int
    actions_used: int
    budget: int
    killer_named: str
    key_clues: list[str]
    """Evidence ids and claim ids the detective cited, checked against what it had."""
    found_evidence: list[str]
    moves: list[MoveRecord] = field(default_factory=list)
    hints: list[dict[str, str]] = field(default_factory=list)
    """Every contradiction the board raised (recorded on every difficulty)."""
    detective_calls: int = 0
    fallbacks: int = 0
    invalid_moves: int = 0
    reasoning: str = ""
    session_id: str = ""
    verdict_raw: dict[str, Any] | None = None
    """The model's verdict as written, for diagnosing misread accusations."""
    verdict_fallbacks: list[str] = field(default_factory=list)
    """Which accusation parts the model's verdict did not settle (killer/method/motive)."""

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile": self.profile.value,
            "solved": self.solved,
            "full_solve": self.full_solve,
            "score": self.score,
            "actions_used": self.actions_used,
            "budget": self.budget,
            "killer_named": self.killer_named,
            "key_clues": self.key_clues,
            "found_evidence": self.found_evidence,
            "detective_calls": self.detective_calls,
            "fallbacks": self.fallbacks,
            "invalid_moves": self.invalid_moves,
            "reasoning": self.reasoning,
            "verdict_raw": self.verdict_raw,
            "verdict_fallbacks": self.verdict_fallbacks,
            "hints": self.hints,
            "moves": [m.__dict__ for m in self.moves],
            "session_id": self.session_id,
        }


MAX_REPLY_CHARS = 240
RECENT_ACTIONS = 6
EARLY_ACCUSE_FRACTION = 0.25
"""An accusation before this much of the budget is spent is sent back once: a careful
player does not accuse on a hunch."""


class Detective:
    def __init__(
        self,
        bundle: CaseBundle,
        gateway: LLMGateway,
        profile: Profile,
        *,
        difficulty: Difficulty = Difficulty.NORMAL,
        store: ClaimStore | None = None,
        session_id: str | None = None,
        max_steps: int | None = None,
        session: GameSession | None = None,
    ):
        """Pass ``session`` to play one the caller owns (the arena registers it with the
        server, so its replay can be opened like any other game)."""
        self.bundle = bundle
        self.world = bundle.world
        self.gateway = gateway
        self.profile = profile
        self.session = session or GameSession(
            bundle, gateway, difficulty=difficulty, store=store, session_id=session_id
        )
        self.budget = self.session.settings.budget
        self.max_steps = max_steps or self.budget * 2
        self.case = self.session.case_file()
        self.claim_tags: dict[str, str] = {}
        """Short tag (c1, c2...) -> claim id, so the model can cite claims."""
        self.claims_by_suspect: dict[str, list[tuple[str, str]]] = {}
        self.replies: dict[str, list[str]] = {}
        self.asked: set[str] = set()
        self.recent: list[str] = []
        self.note: str | None = None
        self.early_warned = False
        self.focus: Counter[str] = Counter()
        """How hard the detective has worked each suspect (a confrontation counts double)."""
        self.last_target: dict[str, int] = {}
        self.rng = random.Random(self.session.id)
        """For accusation parts the model leaves unclear: never a fixed default, which could
        line up with the truth (a case listing the true method first)."""
        self.run = DetectiveRun(
            profile=profile,
            solved=False,
            full_solve=False,
            score=0,
            actions_used=0,
            budget=self.budget,
            killer_named="",
            key_clues=[],
            found_evidence=[],
            session_id=self.session.id,
        )

    # --- the game loop -----------------------------------------------------------------

    async def play(self) -> DetectiveRun:
        bad_streak = 0
        for step in range(1, self.max_steps + 1):
            if self.session.actions_left <= 0:
                break
            move, fallback = None, False
            if bad_streak < 2:
                move = await self._choose()
            if move is None:
                move, fallback = self._fallback(), True
                self.run.fallbacks += 1
            if move.action == "accuse":
                if self._accuse_too_early() and not fallback:
                    self.early_warned = True
                    self.note = "You have barely investigated. Gather more before you accuse."
                    continue
                self.run.moves.append(MoveRecord(step, "accuse", None, True, fallback))
                break
            try:
                target = await self._play(move)
            except GameError as e:
                self.run.invalid_moves += 1
                bad_streak += 1
                self.note = f"Your last move failed: {e.message}. Choose another."
                self.run.moves.append(
                    MoveRecord(step, move.action, None, False, fallback, e.message)
                )
                continue
            bad_streak = 0
            self.note = None
            self.run.moves.append(MoveRecord(step, move.action, target, True, fallback))
        await self._accuse()
        return self.run

    def _accuse_too_early(self) -> bool:
        spent = self.budget - self.session.actions_left
        return not self.early_warned and spent < self.budget * EARLY_ACCUSE_FRACTION

    async def _choose(self) -> Move | None:
        self.run.detective_calls += 1
        try:
            response = await self.gateway.complete(
                Role.DETECTIVE,
                [
                    Message(role="system", content=self._system()),
                    Message(role="user", content=self._notebook() + MOVE_INSTRUCTION),
                ],
                response_model=Move,
                max_tokens=400,
            )
        except LLMError:
            return None
        return response.parsed

    async def _play(self, move: Move) -> str:
        s = self.session
        if move.action == "search":
            place = self._resolve_place(move.place)
            if COSTS[Action.SEARCH] > s.actions_left:
                raise GameError("out_of_actions", "a search costs 2 and you have 1 left")
            result = await s.search(place)
            for ev in result.found:
                await s.examine(ev.id)
            found = ", ".join(s._evidence(ev.id).kind for ev in result.found) or "nothing new"
            self._remember(
                f"searched the {self._place_name(place)}"
                f"{' thoroughly' if result.thorough else ''}: {found}"
            )
            return place
        suspect = self._resolve_suspect(move.suspect)
        question = (move.question or "").strip() or "Walk me through your evening."
        if move.action == "confront":
            evidence = self._resolve_evidence(move.evidence)
            reply = await s.confront(suspect, evidence, question)
            self.focus[suspect] += 1
            self._remember(
                f"showed {self._name(suspect)} the {s._evidence(evidence).kind}: {question}"
            )
        else:
            reply = await s.interrogate(suspect, question)
            self._remember(f"asked {self._name(suspect)}: {question}")
        await self._file(reply)
        return suspect

    async def _file(self, reply: ReplyResult) -> None:
        """Record a reply and pin its claims (free), which raises contradiction hints."""
        sid = reply.suspect_id
        self.asked.add(sid)
        self.focus[sid] += 1
        self.last_target[sid] = len(self.run.moves)
        self.replies.setdefault(sid, []).append(_clip(reply.reply))
        for c in reply.claims:
            tag = f"c{len(self.claim_tags) + 1}"
            self.claim_tags[tag] = c.claim_id
            self.claims_by_suspect.setdefault(sid, []).append((tag, _strip_speaker(c.text)))
            with contextlib.suppress(GameError):
                await self.session.pin(c.claim_id)

    async def _accuse(self) -> None:
        methods, motives = self.session.options()
        verdict = await self._verdict()
        s, r = self.session, self.run
        r.verdict_raw = verdict.model_dump() if verdict else None
        killer = self._resolve_suspect(verdict.killer, strict=False) if verdict else None
        if killer is None:
            killer = self._most_suspicious()
            r.verdict_fallbacks.append("killer")
        method = _pick(verdict.method, methods) if verdict else None
        if method is None:
            method = self.rng.choice(methods)
            r.verdict_fallbacks.append("method")
        motive = _pick(verdict.motive, motives) if verdict else None
        if motive is None:
            motive = self.rng.choice(motives)
            r.verdict_fallbacks.append("motive")
        result = await self.session.accuse(killer, method, motive)
        r.solved = result.score.killer_correct
        r.full_solve = (
            result.score.killer_correct and result.score.method_correct
            and result.score.motive_correct
        )  # fmt: skip
        r.score = result.score.total
        r.actions_used = self.budget - s.actions_left
        r.killer_named = killer
        r.found_evidence = list(s.found)
        r.hints = [h.model_dump() for h in s.hints]
        r.reasoning = verdict.reasoning[:600] if verdict else ""
        r.key_clues = self._clues(verdict.key_clues if verdict else [])

    async def _verdict(self) -> Verdict | None:
        self.run.detective_calls += 1
        try:
            response = await self.gateway.complete(
                Role.DETECTIVE,
                [
                    Message(role="system", content=self._system()),
                    Message(role="user", content=self._notebook() + self._verdict_instruction()),
                ],
                response_model=Verdict,
                max_tokens=600,
            )
        except LLMError:
            return None
        return response.parsed

    def _clues(self, cited: list[str]) -> list[str]:
        out = []
        for raw in cited:
            token = raw.strip().strip("[]").lower()
            if token in self.claim_tags:
                out.append(self.claim_tags[token])
            elif token in self.session.found:
                out.append(token)
        return list(dict.fromkeys(out))

    # --- fallbacks (only what the detective can see) -----------------------------------

    def _fallback(self) -> Move:
        s = self.session
        unsearched = [loc.id for loc in self.case.locations if s.searches[loc.id] == 0]
        scene = self.case.scene_location_id
        if scene in unsearched:
            unsearched.remove(scene)
            unsearched.insert(0, scene)
        unasked = [c.id for c in self.case.suspects if c.id not in self.asked]
        question = (
            f"Walk me through your evening before {self.case.discovered_at}: where were you, "
            "and who did you see?"
        )
        can_search = s.actions_left >= COSTS[Action.SEARCH]
        people_first = self.profile in {Profile.GOSSIP_FIRST, Profile.AGGRESSIVE}
        if unasked and (people_first or not (unsearched and can_search)):
            return Move(action="interrogate", suspect=unasked[0], question=question)
        if unsearched and can_search:
            return Move(action="search", place=unsearched[0])
        if unasked:
            return Move(action="interrogate", suspect=unasked[0], question=question)
        return Move(action="accuse")

    def _most_suspicious(self) -> str:
        """Who the detective's own work points at, when its verdict names nobody: most
        contradicted claims, then most questioned and confronted, then most recent. Never
        the suspect list order, which could line up with the truth; with nothing to go on
        at all, a random suspect."""
        speaker = {
            self.claim_tags[tag]: sid
            for sid, items in self.claims_by_suspect.items()
            for tag, _ in items
        }
        contradicted: Counter[str] = Counter()
        for h in self.session.hints:
            if h.claim_id in speaker:
                contradicted[speaker[h.claim_id]] += 1
        ids = [c.id for c in self.case.suspects]
        if not contradicted and not self.focus:
            return self.rng.choice(ids)
        return max(ids, key=lambda k: (contradicted[k], self.focus[k], self.last_target.get(k, -1)))

    # --- prompts -----------------------------------------------------------------------

    def _system(self) -> str:
        return (
            "You are a detective solving a murder in a country house by questioning "
            "suspects and searching rooms. Suspects may lie to protect secrets; the "
            "murderer lies about the crime. Catch lies by comparing what people say with "
            "each other and with the evidence. " + STYLE[self.profile]
        )

    def _notebook(self) -> str:
        s, cf = self.session, self.case
        lines = [
            f"CASE: {cf.theme}. {cf.victim.name} ({cf.victim.role}) was found dead in the "
            f"{cf.scene_name} at {cf.discovered_at}, discovered by "
            + ", ".join(p.name for p in cf.discovered_by)
            + ".",
            "",
            "SUSPECTS:",
            *[f"- {c.id}: {c.name} ({c.role})" for c in cf.suspects],
            "",
            "PLACES:",
            *[f"- {loc.id}: {loc.name}" + _searched(s.searches[loc.id]) for loc in cf.locations],
            "",
            f"ACTIONS LEFT: {s.actions_left} of {self.budget}. Costs: interrogate 1, "
            "confront 1, search 2 (a second search of a place finds hidden items).",
            "",
            "EVIDENCE FOUND:",
        ]
        if s.found:
            for eid in s.found:
                ev = s._evidence(eid)
                lines.append(f"- {eid}: {ev.kind} in the {ev.location_name}. {ev.description}")
        else:
            lines.append("- none yet")
        lines += ["", "STATEMENTS:"]
        if not self.asked:
            lines.append("- nobody questioned yet")
        for c in cf.suspects:
            if c.id not in self.asked:
                continue
            lines.append(f"{c.name}:")
            lines += [f"  [{tag}] {text}" for tag, text in self.claims_by_suspect.get(c.id, [])]
            last = self.replies[c.id][-1]
            lines.append(f'  last answer: "{last}"')
        tags = {v: k for k, v in self.claim_tags.items()}
        if s.hints:
            lines += ["", "CONTRADICTIONS SPOTTED:"]
            for h in s.hints[-10:]:
                a = tags.get(h.claim_id, h.claim_id)
                b = tags.get(h.conflicts_with, h.conflicts_with)
                lines.append(f"- [{a}] vs [{b}]: {h.reason}")
        if self.recent:
            lines += ["", "YOUR LAST ACTIONS:", *[f"- {r}" for r in self.recent]]
        if self.note:
            lines += ["", f"NOTE: {self.note}"]
        return "\n".join(lines) + "\n\n"

    def _verdict_instruction(self) -> str:
        method_options, motive_options = self.session.options()
        methods = "\n".join(f"{i}. {m}" for i, m in enumerate(method_options, 1))
        motives = "\n".join(f"{i}. {m}" for i, m in enumerate(motive_options, 1))
        return (
            "Time to accuse. Name the killer (a suspect id), the method and the motive by "
            "number, and the clues that prove it (evidence ids and statement tags like c3).\n"
            f"METHODS:\n{methods}\nMOTIVES:\n{motives}\n"
            'Reply with JSON: {"killer": "<suspect id>", "method": <number>, '
            '"motive": <number>, "key_clues": ["<id or tag>", ...], "reasoning": "<two '
            'sentences>"}'
        )

    # --- resolution --------------------------------------------------------------------

    def _resolve_suspect(self, value: str | None, *, strict: bool = True) -> str | None:
        hit = _resolve(value, [(c.id, c.name) for c in self.case.suspects])
        if hit is None and strict:
            raise GameError("unknown_suspect", f"no suspect called {value!r}")
        return hit

    def _resolve_place(self, value: str | None) -> str:
        hit = _resolve(value, [(loc.id, loc.name) for loc in self.case.locations])
        if hit is None:
            raise GameError("unknown_location", f"no place called {value!r}")
        return hit

    def _resolve_evidence(self, value: str | None) -> str:
        found = [(e, self.session._evidence(e).kind) for e in self.session.found]
        hit = _resolve(value, found)
        if hit is None:
            raise GameError("evidence_not_found", f"you have not found {value!r}")
        return hit

    def _name(self, suspect_id: str) -> str:
        return next(c.name for c in self.case.suspects if c.id == suspect_id)

    def _place_name(self, location_id: str) -> str:
        return next(loc.name for loc in self.case.locations if loc.id == location_id)

    def _remember(self, line: str) -> None:
        self.recent = [*self.recent, line][-RECENT_ACTIONS:]


MOVE_INSTRUCTION = (
    "Choose your next move. Reply with JSON, one of:\n"
    '{"action": "search", "place": "<place id>"}\n'
    '{"action": "interrogate", "suspect": "<suspect id>", "question": "<your question>"}\n'
    '{"action": "confront", "suspect": "<suspect id>", "evidence": "<evidence id>", '
    '"question": "<your question>"}\n'
    '{"action": "accuse"}  (when you are confident, or actions are running out)\n'
    "Ask about specific times and places; never repeat a question you already asked."
)


def _searched(n: int) -> str:
    return "" if n == 0 else " (searched)" if n == 1 else " (searched thoroughly)"


def _clip(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= MAX_REPLY_CHARS else text[: MAX_REPLY_CHARS - 3] + "..."


def _strip_speaker(text: str) -> str:
    return text.split(": ", 1)[1] if ": " in text else text


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _resolve(value: str | None, options: list[tuple[str, str]]) -> str | None:
    """An id from what a model wrote: the id itself, the name, or a unique part of it."""
    if not value:
        return None
    v = _norm(value)
    for oid, name in options:
        if v in {_norm(oid), _norm(name)}:
            return oid
    partial = [oid for oid, name in options if v in _norm(name) or v in _norm(oid)]
    if len(partial) == 1:
        return partial[0]
    words = set(v.split())
    by_word = [oid for oid, name in options if words & set(_norm(name).split()) - {"the", "mr", "mrs", "miss", "dr", "lady", "lord", "sir"}]  # fmt: skip
    return by_word[0] if len(by_word) == 1 else None


def _pick(value: int | str, options: tuple[str, ...]) -> str | None:
    """An accusation option by number, or the closest text; None when unclear."""
    if isinstance(value, int) or (isinstance(value, str) and value.strip().isdigit()):
        i = int(value) - 1
        return options[i] if 0 <= i < len(options) else None
    best = difflib.get_close_matches(str(value), list(options), n=1, cutoff=0.4)
    return best[0] if best else None
