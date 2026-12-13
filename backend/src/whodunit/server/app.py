"""The game server (spec: FastAPI gateway, REST + one WebSocket per session).

REST
    GET  /cases                     playable cases
    POST /sessions                  start a session; returns the case file
    GET  /sessions/{id}             session state
    POST /sessions/{id}/accuse      killer, method, motive -> score and the truth
    GET  /sessions/{id}/replay      timeline, every claim with its truth value (after accusing)
    POST /sessions/{id}/rating      post-game 1-5 fun rating and "felt fair" (Phase 3 gate)
    GET  /ratings                   rating summary
    POST /cases/generate, GET /jobs/{id}, POST /arena/runs: later phases (501)

WebSocket /sessions/{id}/ws
    client: interrogate {suspect_id, text} | confront {suspect_id, evidence_id, text?}
            search {location_id} | examine {evidence_id} | pin {claim_id}
    server: reply.thinking, reply.delta, reply.done, evidence.found, evidence.examined,
            pin.done, contradiction.hint, world.tick, error

Streaming follows the spec: the whole suspect pipeline (draft, extract, check, repair)
runs first, so nothing shown can be retracted; then the approved text is streamed.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from whodunit.game.session import GameError, GameSession
from whodunit.server.manager import SessionManager
from whodunit.world.models import Difficulty

STATUS = {
    "unknown_case": 404,
    "unknown_session": 404,
    "unknown_suspect": 404,
    "unknown_location": 404,
    "unknown_claim": 404,
    "evidence_not_found": 400,
    "out_of_actions": 409,
    "case_closed": 409,
    "case_open": 409,
}


class NewSession(BaseModel):
    case_id: str
    difficulty: Difficulty = Difficulty.NORMAL


class Accusation(BaseModel):
    killer_id: str
    method: str
    motive: str


class Rating(BaseModel):
    fun: int = Field(ge=1, le=5)
    fair: bool
    comment: str = Field(default="", max_length=2000)


def create_app(manager: SessionManager | None = None, *, stream_delay_s: float = 0.03) -> FastAPI:
    """Build the app. Pass a ready ``manager`` (tests); otherwise it is built from settings
    at startup."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        closers = []
        if manager is None:
            app.state.manager, closers = await build_manager_from_settings()
        else:
            app.state.manager = manager
        yield
        for close in closers:
            await close()

    app = FastAPI(title="Whodunit Engine", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"http://(localhost|127\.0\.0\.1)(:\d+)?",
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(GameError)
    async def _game_error(_, exc: GameError):
        return JSONResponse(
            status_code=STATUS.get(exc.code, 400),
            content={"code": exc.code, "message": exc.message},
        )

    def mgr() -> SessionManager:
        return app.state.manager

    @app.get("/health")
    async def health():
        return {"ok": True, "cases": len(mgr().cases)}

    @app.get("/cases")
    async def list_cases(difficulty: Difficulty | None = None):
        return [
            {
                "case_id": b.world.case.id,
                "theme": b.world.case.theme,
                "victim": b.world.victim.name,
                "suspects": len(b.world.suspects),
                "difficulties": [d.value for d in Difficulty],
            }
            for b in mgr().cases.values()
        ]

    @app.post("/sessions", status_code=201)
    async def new_session(body: NewSession):
        session = await mgr().create(body.case_id, body.difficulty)
        return opening(session)

    @app.get("/sessions/{session_id}")
    async def get_session(session_id: str):
        session = await mgr().get(session_id)
        return {**opening(session), "state": session.state(), "board": await session.board()}

    @app.post("/sessions/{session_id}/accuse")
    async def accuse(session_id: str, body: Accusation):
        session = await mgr().get(session_id)
        result = await session.accuse(body.killer_id, body.method, body.motive)
        await mgr().save(session)
        return result.model_dump()

    @app.get("/sessions/{session_id}/replay")
    async def replay(session_id: str):
        session = await mgr().get(session_id)
        return await session.replay()

    @app.post("/sessions/{session_id}/rating", status_code=201)
    async def rate(session_id: str, body: Rating):
        session = await mgr().get(session_id)
        if session.status != "closed":
            raise GameError("case_open", "rate the case after you accuse")
        await mgr().durable.add_rating(session_id, body.fun, body.fair, body.comment)
        return {"ok": True}

    @app.get("/ratings")
    async def ratings():
        rows = await mgr().durable.ratings()
        n = len(rows)
        return {
            "count": n,
            "average_fun": round(sum(r["fun"] for r in rows) / n, 2) if n else None,
            "felt_fair": round(sum(1 for r in rows if r["fair"]) / n, 3) if n else None,
            "ratings": rows,
        }

    @app.post("/cases/generate", status_code=501)
    async def generate():
        return {"message": "case generation arrives with the Director (Phase 4)"}

    @app.get("/jobs/{job_id}", status_code=501)
    async def job(job_id: str):
        return {"message": "case generation jobs arrive with the Director (Phase 4)"}

    @app.post("/arena/runs", status_code=501)
    async def arena():
        return {"message": "agent-vs-agent runs arrive in Phase 6"}

    @app.websocket("/sessions/{session_id}/ws")
    async def play(ws: WebSocket, session_id: str):
        await ws.accept()
        try:
            session = await mgr().get(session_id)
        except GameError as exc:
            await ws.send_json({"type": "error", "code": exc.code, "message": exc.message})
            await ws.close()
            return
        await ws.send_json({"type": "world.tick", "actions_left": session.actions_left})
        try:
            while True:
                msg = await ws.receive_json()
                try:
                    await handle(ws, session, msg, stream_delay_s)
                except GameError as exc:
                    await ws.send_json({"type": "error", "code": exc.code, "message": exc.message})
                finally:
                    await mgr().save(session)
        except WebSocketDisconnect:
            return

    return app


def opening(session: GameSession) -> dict[str, Any]:
    """The case file the player starts with (spec core loop, step 2)."""
    world = session.world
    cf = session.case_file()
    return {
        "session_id": session.id,
        "difficulty": session.difficulty.value,
        "budget": session.settings.budget,
        "case_file": cf.model_dump(),
        "suspects": [{"id": c.id, "name": c.name, "role": c.role} for c in world.suspects],
        "locations": [
            {"id": loc.id, "name": loc.name, "description": loc.description}
            for loc in world.locations
        ],
        "accusation_options": session.state()["accusation_options"],
    }


async def handle(ws: WebSocket, session: GameSession, msg: dict[str, Any], delay: float) -> None:
    kind = msg.get("type")
    if kind in {"interrogate", "confront"}:
        suspect_id = msg.get("suspect_id", "")
        mood = session.suspect(suspect_id).state.mood.value
        await ws.send_json({"type": "reply.thinking", "suspect_id": suspect_id, "mood": mood})
        if kind == "interrogate":
            result = await session.interrogate(suspect_id, msg.get("text", ""))
        else:
            result = await session.confront(suspect_id, msg.get("evidence_id", ""), msg.get("text"))
        for chunk in _chunks(result.reply):
            await ws.send_json({"type": "reply.delta", "suspect_id": suspect_id, "text": chunk})
            if delay:
                await asyncio.sleep(delay)
        await ws.send_json(
            {
                "type": "reply.done",
                "suspect_id": suspect_id,
                "mood": result.mood,
                "reply": result.reply,
                "claims": [c.model_dump() for c in result.claims],
            }
        )
        for hint in result.hints:
            await ws.send_json({"type": "contradiction.hint", **hint.model_dump()})
    elif kind == "search":
        result = await session.search(msg.get("location_id", ""))
        await ws.send_json(
            {
                "type": "evidence.found",
                "location_id": result.location_id,
                "thorough": result.thorough,
                "evidence": [e.model_dump() for e in result.found],
            }
        )
    elif kind == "examine":
        view = await session.examine(msg.get("evidence_id", ""))
        await ws.send_json({"type": "evidence.examined", "evidence": view.model_dump()})
    elif kind == "pin":
        result = await session.pin(msg.get("claim_id", ""))
        await ws.send_json({"type": "pin.done", "pinned": [c.model_dump() for c in result.pinned]})
        for hint in result.hints:
            await ws.send_json({"type": "contradiction.hint", **hint.model_dump()})
    else:
        raise GameError("bad_message", f"unknown message type {kind!r}")
    await ws.send_json({"type": "world.tick", "actions_left": session.actions_left})


def _chunks(text: str, words: int = 3) -> list[str]:
    parts = text.split(" ")
    return [" ".join(parts[i : i + words]) + (" " if i + words < len(parts) else "")
            for i in range(0, len(parts), words)]  # fmt: skip


async def build_manager_from_settings():
    """Real wiring: Postgres and Redis when configured, memory otherwise."""
    from whodunit.claims.store import InMemoryClaimStore, PostgresClaimStore
    from whodunit.config import get_settings
    from whodunit.llm.litellm_gateway import LiteLLMGateway
    from whodunit.server.manager import discover_cases
    from whodunit.server.storage import (
        InMemoryDurableStore,
        InMemoryHotStore,
        PostgresDurableStore,
        RedisHotStore,
    )

    settings = get_settings()
    cases = discover_cases(Path(settings.cases_dir))
    closers = []
    if settings.database_url:
        clock = next(iter(cases.values())).world.clock
        claims = await PostgresClaimStore.connect(settings.database_url, clock)
        durable = await PostgresDurableStore.connect(settings.database_url)
        closers += [claims.close, durable.close]
    else:
        claims, durable = InMemoryClaimStore(), InMemoryDurableStore()
    if settings.redis_url:
        hot = RedisHotStore(settings.redis_url)
        closers.append(hot.close)
    else:
        hot = InMemoryHotStore()
    manager = SessionManager(
        cases, LiteLLMGateway(settings), claims=claims, hot=hot, durable=durable
    )
    return manager, closers
