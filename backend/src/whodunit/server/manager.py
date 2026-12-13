"""Session manager: creates, caches, persists and resumes game sessions.

A session lives in this process while it is being played, its snapshot is written to
the hot store after every action, and a finished session (with its replay) is written to
the durable store. If the process restarts, the next request resumes from the hot store.
"""

from __future__ import annotations

from pathlib import Path

from whodunit.cases import CaseBundle, check_bundle, load_case_dir
from whodunit.claims.store import ClaimStore
from whodunit.game.session import GameError, GameSession
from whodunit.llm.gateway import LLMGateway
from whodunit.server.storage import DurableStore, HotStore
from whodunit.world.models import Difficulty


def discover_cases(cases_dir: Path) -> dict[str, CaseBundle]:
    """Every valid case directory under ``cases_dir`` (hand-written ones, and generated
    drafts one level down in ``cases_dir/generated``), by case id."""
    cases = {}
    paths = sorted(
        {p.parent for p in [*cases_dir.glob("*/case.json"), *cases_dir.glob("*/*/case.json")]}
    )
    for path in paths:
        try:
            bundle = load_case_dir(path)
        except (OSError, ValueError):
            continue  # a broken or half-written case directory is skipped, not fatal
        if bundle.accusation is None or check_bundle(bundle):
            continue
        cases[bundle.world.case.id] = bundle
    return cases


class SessionManager:
    def __init__(
        self,
        cases: dict[str, CaseBundle],
        gateway: LLMGateway,
        *,
        claims: ClaimStore,
        hot: HotStore,
        durable: DurableStore,
    ):
        self.cases = cases
        self.gateway = gateway
        self.claims = claims
        self.hot = hot
        self.durable = durable
        self._live: dict[str, GameSession] = {}

    def register(self, bundle: CaseBundle) -> None:
        """Add a newly generated case to the pool."""
        self.cases[bundle.world.case.id] = bundle

    def bundle(self, case_id: str) -> CaseBundle:
        if case_id not in self.cases:
            raise GameError("unknown_case", f"no such case: {case_id}")
        return self.cases[case_id]

    async def create(self, case_id: str, difficulty: Difficulty) -> GameSession:
        session = GameSession(
            self.bundle(case_id), self.gateway, difficulty=difficulty, store=self.claims
        )
        self._live[session.id] = session
        await self.save(session)
        return session

    async def get(self, session_id: str) -> GameSession:
        if session_id in self._live:
            return self._live[session_id]
        snapshot = await self.hot.get(f"session:{session_id}")
        if snapshot is None:
            raise GameError("unknown_session", f"no such session: {session_id}")
        session = GameSession.restore(
            snapshot, self.bundle(snapshot["case_id"]), self.gateway, self.claims
        )
        self._live[session_id] = session
        return session

    async def save(self, session: GameSession) -> None:
        await self.hot.set(f"session:{session.id}", session.snapshot())
        if session.status == "closed":
            await self.durable.save_session(
                {
                    "session_id": session.id,
                    "case_id": session.world.case.id,
                    "difficulty": session.difficulty.value,
                    "status": session.status,
                    "score": session.result.score.total if session.result else None,
                    "result": session.result.model_dump(mode="json") if session.result else None,
                    "replay": await session.replay(),
                }
            )

    def adopt(self, session: GameSession) -> None:
        """Track a session created elsewhere (an arena run), so it can be saved and its
        replay opened like any other game."""
        self._live[session.id] = session

    def forget(self, session_id: str) -> None:
        """Drop the in-process copy (used by tests to prove resuming works)."""
        self._live.pop(session_id, None)
