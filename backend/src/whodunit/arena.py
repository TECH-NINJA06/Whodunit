"""Agent-vs-agent arena (spec Phase 6, POST /arena/runs): a detective agent plays a case
against the suspect agents, and every run lands on a leaderboard.

A matchup names the detective's strategy and model and the suspects' model. Each side's
chain is pinned to exactly the model named (no silent fallback), so a result measures
those models and nothing else. Unnamed sides run on the local model, which is free.

Runs are real game sessions: the server saves each one like any finished game, so its
replay opens in the normal replay page, with every lie marked.
"""

from __future__ import annotations

import statistics
import uuid
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from whodunit.cases import CaseBundle
from whodunit.claims.store import ClaimStore
from whodunit.config import LOCAL, Settings
from whodunit.game.session import GameSession
from whodunit.llm.gateway import LLMGateway
from whodunit.llm.metering import MeteredGateway
from whodunit.llm.roles import Role
from whodunit.verifier.detective import Detective, Profile
from whodunit.world.models import Difficulty


class Matchup(BaseModel):
    model_config = ConfigDict(frozen=True)

    case_id: str
    difficulty: Difficulty = Difficulty.NORMAL
    profile: Profile = Profile.METHODICAL
    detective_model: str | None = Field(default=None, max_length=200)
    """A model from the configured chains; None: the local model."""
    suspect_model: str | None = Field(default=None, max_length=200)
    """Drafts the suspects' replies; extraction follows it. None: the local model."""

    @property
    def detective(self) -> str:
        return self.detective_model or LOCAL

    @property
    def suspects(self) -> str:
        return self.suspect_model or LOCAL


def allowed_models(settings: Settings) -> set[str]:
    """Only models already configured for some role may be named: a run never reaches a
    provider or model the owner has not set up (and set quota caps for)."""
    return {LOCAL} | {m for role in Role for m in settings.chain_for(role)}


def matchup_settings(settings: Settings, m: Matchup) -> Settings:
    """Each side pinned to its one model. Extraction runs on the suspects' model: the
    consistency engine is part of the suspect side."""
    return settings.model_copy(
        update={
            "models_detective": m.detective,
            "models_suspect": m.suspects,
            "models_extractor": m.suspects,
        }
    )


async def play_matchup(
    bundle: CaseBundle,
    gateway: LLMGateway,
    m: Matchup,
    *,
    store: ClaimStore | None = None,
    on_session: Callable[[GameSession], Any] | None = None,
) -> tuple[dict[str, Any], GameSession]:
    """Play one matchup; returns the leaderboard record and the finished session."""
    metered = MeteredGateway(gateway)
    run_id = f"a_{uuid.uuid4().hex[:10]}"
    session = GameSession(
        bundle, metered, difficulty=m.difficulty, store=store, session_id=f"arena-{run_id}"
    )
    if on_session:
        on_session(session)
    detective = Detective(bundle, metered, m.profile, session=session)
    run = await detective.play()
    record = {
        "run_id": run_id,
        "created": datetime.now(UTC).isoformat(),
        "case_id": m.case_id,
        "difficulty": m.difficulty.value,
        "profile": m.profile.value,
        "detective_model": m.detective,
        "suspect_model": m.suspects,
        "solved": run.solved,
        "full_solve": run.full_solve,
        "score": run.score,
        "actions_used": run.actions_used,
        "budget": run.budget,
        "key_clues": run.key_clues,
        "invalid_moves": run.invalid_moves,
        "fallbacks": run.fallbacks,
        "verdict_fallbacks": run.verdict_fallbacks,
        "reasoning": run.reasoning,
        "session_id": session.id,
        "cost": metered.meter.to_dict(),
    }
    return record, session


def leaderboard(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Detective (model + strategy) against suspects (model), best solve rate first."""
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in runs:
        groups[(r["detective_model"], r["profile"], r["suspect_model"])].append(r)
    rows = []
    for (detective, profile, suspects), rs in groups.items():
        rows.append(
            {
                "detective_model": detective,
                "profile": profile,
                "suspect_model": suspects,
                "runs": len(rs),
                "solve_rate": round(sum(r["solved"] for r in rs) / len(rs), 3),
                "full_solve_rate": round(sum(r["full_solve"] for r in rs) / len(rs), 3),
                "mean_score": round(statistics.mean(r["score"] for r in rs), 1),
                "mean_actions": round(statistics.mean(r["actions_used"] for r in rs), 1),
                "mean_calls": round(statistics.mean(r["cost"]["calls"] for r in rs), 1),
            }
        )
    rows.sort(key=lambda r: (-r["solve_rate"], -r["mean_score"], -r["runs"]))
    return rows
