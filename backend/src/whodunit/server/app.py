"""The game server (spec: FastAPI gateway, REST + one WebSocket per session).

REST
    GET  /cases                     playable cases
    POST /sessions                  start a session; returns the case file
    GET  /sessions/{id}             session state
    POST /sessions/{id}/accuse      killer, method, motive -> score and the truth
    GET  /sessions/{id}/replay      timeline, every claim with its truth value (after accusing)
    POST /sessions/{id}/rating      post-game 1-5 fun rating and "felt fair" (Phase 3 gate)
    GET  /ratings                   rating summary
    POST /cases/generate            generate a case (a job); it joins the pool as a draft
    POST /cases/{id}/verify         verify a case with simulated detectives (a job); on
                                    success it joins the playable pool as verified
    GET  /jobs/{id}                 a job's status, progress lines and result
    POST /arena/runs                agent-vs-agent: a detective agent plays a case (a job)
    GET  /arena/runs                every arena run and the leaderboard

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
from whodunit.server.jobs import JobQueue
from whodunit.server.manager import SessionManager
from whodunit.world.models import Difficulty

STATUS = {
    "unknown_case": 404,
    "unknown_session": 404,
    "unknown_suspect": 404,
    "unknown_location": 404,
    "unknown_claim": 404,
    "unknown_job": 404,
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


class GenerateCase(BaseModel):
    theme: str | None = Field(default=None, max_length=300)
    seed: int | None = None
    suspects: int = Field(default=5, ge=4, le=8)


class ArenaRequest(BaseModel):
    case_id: str
    difficulty: Difficulty = Difficulty.NORMAL
    profile: str = "methodical"
    detective_model: str | None = Field(default=None, max_length=200)
    suspect_model: str | None = Field(default=None, max_length=200)
    repeat: int = Field(default=1, ge=1, le=8)


class VerifyCase(BaseModel):
    runs: int = Field(default=8, ge=1, le=16)
    difficulty: Difficulty | None = None
    rounds: int = Field(default=2, ge=0, le=3)


def _job_runner(manager: SessionManager, director_factory, verifier_gateway, arena_gateway):
    """Runs both kinds of job: generating a case (added to the pool as a draft) and
    verifying one (re-read into the pool, now verified, when it passes)."""

    async def generate(params: dict[str, Any], report) -> dict[str, Any]:
        from whodunit.cases import load_case_dir

        director = director_factory(params.get("suspects", 5), report)
        result = await director.generate(seed=params.get("seed"), theme=params.get("theme"))
        if result.ok:
            manager.register(load_case_dir(result.case_dir))
        return result.to_json()

    async def verify_case(params: dict[str, Any], report) -> dict[str, Any]:
        from whodunit.cases import load_case_dir
        from whodunit.verifier.verify import verify

        bundle = manager.bundle(params["case_id"])
        lines: list[str] = []

        def progress(kind: str, data: dict[str, Any]) -> None:
            if kind == "run":
                lines.append(
                    f"round {data['round']} detective {data['run']}/{data['of']} "
                    f"({data['profile']}): {'solved' if data['solved'] else 'missed'}"
                )
            elif kind == "revise":
                lines.append(f"{data['outcome']}: killer composure -> {data['composure']}")
            elif kind == "proof":
                lines.append("proof: " + ("solvable" if data["solvable"] else "NOT solvable"))

        async def flush() -> None:
            while lines:
                await report(lines.pop(0))

        difficulty = params.get("difficulty")
        task = asyncio.create_task(
            verify(
                bundle,
                verifier_gateway(),
                runs=params.get("runs", 8),
                difficulty=Difficulty(difficulty) if difficulty else None,
                max_rounds=params.get("rounds", 2),
                on_progress=progress,
            )
        )
        while not task.done():
            await flush()
            await asyncio.sleep(0.05)
        await flush()
        v = task.result()
        if v.accepted:
            manager.register(load_case_dir(bundle.path))
        return {"ok": v.accepted, **v.to_dict()}

    async def arena(params: dict[str, Any], report) -> dict[str, Any]:
        from whodunit.arena import Matchup, play_matchup

        m = Matchup.model_validate({k: v for k, v in params.items() if k in Matchup.model_fields})
        bundle = manager.bundle(m.case_id)
        records = []
        for i in range(params.get("repeat", 1)):
            await report(f"game {i + 1}/{params.get('repeat', 1)}: {m.profile.value} detective")
            record, session = await play_matchup(
                bundle, arena_gateway(m), m, store=manager.claims, on_session=manager.adopt
            )
            await manager.save(session)
            await manager.durable.save_arena_run(record)
            records.append(record)
            await report(
                f"game {i + 1}: {'solved' if record['solved'] else 'missed'}, "
                f"score {record['score']}, {record['actions_used']} actions"
            )
        return {"ok": True, "runs": records}

    async def run(params: dict[str, Any], report) -> dict[str, Any]:
        if params.get("kind") == "verify":
            return await verify_case(params, report)
        if params.get("kind") == "arena":
            return await arena(params, report)
        return await generate(params, report)

    return run


def create_app(
    manager: SessionManager | None = None,
    *,
    stream_delay_s: float = 0.03,
    director_factory=None,
    verifier_gateway=None,
    arena_gateway=None,
) -> FastAPI:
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

    if director_factory is None:

        def director_factory(n_suspects: int, report):
            from whodunit.config import get_settings
            from whodunit.director.director import Director

            return Director(
                app.state.manager.gateway,
                out_dir=Path(get_settings().cases_dir) / "generated",
                n_suspects=n_suspects,
                on_progress=report,
            )

    if verifier_gateway is None:

        def verifier_gateway():
            from whodunit.config import get_settings
            from whodunit.llm.litellm_gateway import LiteLLMGateway
            from whodunit.verifier.verify import local_settings

            return LiteLLMGateway(local_settings(get_settings()))

    if arena_gateway is None:

        def arena_gateway(m):
            from whodunit.arena import matchup_settings
            from whodunit.config import get_settings
            from whodunit.llm.litellm_gateway import LiteLLMGateway

            return LiteLLMGateway(matchup_settings(get_settings(), m))

    app = FastAPI(title="Whodunit Engine", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        # This machine and private networks (LAN playtests); never public origins.
        allow_origin_regex=(
            r"http://(localhost|127\.0\.0\.1|10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+"
            r"|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+)(:\d+)?"
        ),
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
    async def list_cases(difficulty: Difficulty | None = None, include_drafts: bool = False):
        """The playable pool. Generated cases are drafts until the Verifier (Phase 5) signs
        them off; pass include_drafts=true to play them anyway."""
        return [
            {
                "case_id": b.world.case.id,
                "theme": b.world.case.theme,
                "victim": b.world.victim.name,
                "suspects": len(b.world.suspects),
                "status": b.world.case.status.value,
                "difficulties": [d.value for d in Difficulty],
            }
            for b in mgr().cases.values()
            if include_drafts or b.world.case.status.value != "draft"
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

    @app.post("/cases/generate", status_code=202)
    async def generate(body: GenerateCase):
        job_id = await jobs().submit({"kind": "generate", **body.model_dump()})
        return {"job_id": job_id}

    @app.post("/cases/{case_id}/verify", status_code=202)
    async def verify_case(case_id: str, body: VerifyCase | None = None):
        mgr().bundle(case_id)  # 404 for an unknown case, before queueing anything
        params = (body or VerifyCase()).model_dump(mode="json")
        job_id = await jobs().submit({"kind": "verify", "case_id": case_id, **params})
        return {"job_id": job_id}

    @app.get("/jobs/{job_id}")
    async def job(job_id: str):
        record = await jobs().get(job_id)
        if record is None:
            raise GameError("unknown_job", f"no such job: {job_id}")
        return record

    def jobs() -> JobQueue:
        if getattr(app.state, "jobs", None) is None:
            app.state.jobs = JobQueue(
                mgr().hot,
                _job_runner(mgr(), director_factory, verifier_gateway, arena_gateway),
            )
        return app.state.jobs

    @app.post("/arena/runs", status_code=202)
    async def arena(body: ArenaRequest):
        from whodunit.arena import allowed_models
        from whodunit.config import get_settings
        from whodunit.verifier.detective import Profile

        mgr().bundle(body.case_id)  # 404 before queueing
        if body.profile not in {p.value for p in Profile}:
            raise GameError("bad_choice", f"strategy must be one of {[p.value for p in Profile]}")
        allowed = allowed_models(get_settings())
        for model in (body.detective_model, body.suspect_model):
            if model is not None and model not in allowed:
                raise GameError("bad_choice", f"{model!r} is not a configured model")
        job_id = await jobs().submit({"kind": "arena", **body.model_dump(mode="json")})
        return {"job_id": job_id}

    @app.get("/arena/runs")
    async def arena_runs():
        from whodunit.arena import leaderboard

        runs = await mgr().durable.arena_runs()
        return {"leaderboard": leaderboard(runs), "runs": runs[::-1]}

    @app.get("/arena/models")
    async def arena_models():
        from whodunit.arena import allowed_models
        from whodunit.config import get_settings
        from whodunit.verifier.detective import Profile

        return {
            "models": sorted(allowed_models(get_settings())),
            "profiles": [p.value for p in Profile],
        }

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
