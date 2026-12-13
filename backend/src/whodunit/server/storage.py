"""Server-side storage (spec: session state).

hot state   Redis (or memory): one JSON snapshot per live session, so a session
            survives a server restart. Pressure, mood, detective model, recent turns.
durable     Postgres (or memory): finished sessions with their replay, and player
            ratings (the spec's "player fun" metric and the Phase 3 gate).
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Protocol

HOT_TTL_S = 60 * 60 * 24  # a live session idle for a day is dropped from the hot store


class HotStore(Protocol):
    async def get(self, key: str) -> dict[str, Any] | None: ...
    async def set(self, key: str, value: dict[str, Any]) -> None: ...


class InMemoryHotStore:
    def __init__(self) -> None:
        self._data: dict[str, str] = {}

    async def get(self, key: str) -> dict[str, Any] | None:
        raw = self._data.get(key)
        return json.loads(raw) if raw else None

    async def set(self, key: str, value: dict[str, Any]) -> None:
        self._data[key] = json.dumps(value)


class RedisHotStore:
    def __init__(self, url: str):
        import redis.asyncio as redis

        self._redis = redis.from_url(url, decode_responses=True)

    async def get(self, key: str) -> dict[str, Any] | None:
        raw = await self._redis.get(f"whodunit:{key}")
        return json.loads(raw) if raw else None

    async def set(self, key: str, value: dict[str, Any]) -> None:
        await self._redis.set(f"whodunit:{key}", json.dumps(value), ex=HOT_TTL_S)

    async def ping(self) -> bool:
        return bool(await self._redis.ping())

    async def close(self) -> None:
        await self._redis.aclose()


class DurableStore(Protocol):
    async def save_session(self, record: dict[str, Any]) -> None: ...
    async def get_session(self, session_id: str) -> dict[str, Any] | None: ...
    async def add_rating(self, session_id: str, fun: int, fair: bool, comment: str) -> None: ...
    async def ratings(self) -> list[dict[str, Any]]: ...
    async def save_arena_run(self, record: dict[str, Any]) -> None: ...
    async def arena_runs(self) -> list[dict[str, Any]]: ...


class InMemoryDurableStore:
    def __init__(self) -> None:
        self.sessions: dict[str, dict[str, Any]] = {}
        self._ratings: list[dict[str, Any]] = []
        self._arena: list[dict[str, Any]] = []

    async def save_arena_run(self, record: dict[str, Any]) -> None:
        self._arena.append(record)

    async def arena_runs(self) -> list[dict[str, Any]]:
        return list(self._arena)

    async def save_session(self, record: dict[str, Any]) -> None:
        self.sessions[record["session_id"]] = record

    async def get_session(self, session_id: str) -> dict[str, Any] | None:
        return self.sessions.get(session_id)

    async def add_rating(self, session_id: str, fun: int, fair: bool, comment: str) -> None:
        self._ratings.append(
            {"session_id": session_id, "fun": fun, "fair": fair, "comment": comment}
        )

    async def ratings(self) -> list[dict[str, Any]]:
        return list(self._ratings)


DURABLE_SCHEMA = """
CREATE TABLE IF NOT EXISTS game_sessions (
    session_id  text PRIMARY KEY,
    case_id     text NOT NULL,
    difficulty  text NOT NULL,
    status      text NOT NULL,
    score       integer,
    result      jsonb,
    replay      jsonb,
    updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS ratings (
    id          bigserial PRIMARY KEY,
    session_id  text NOT NULL,
    fun         integer NOT NULL CHECK (fun BETWEEN 1 AND 5),
    fair        boolean NOT NULL,
    comment     text NOT NULL DEFAULT '',
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS arena_runs (
    run_id      text PRIMARY KEY,
    record      jsonb NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);
"""


class PostgresDurableStore:
    """Same threading approach as the claims store (psycopg async cannot run on the
    Windows default event loop)."""

    def __init__(self, conn):
        self._conn = conn
        self._lock = asyncio.Lock()

    @classmethod
    async def connect(cls, dsn: str) -> PostgresDurableStore:
        import psycopg

        def _open():
            conn = psycopg.connect(dsn, autocommit=True)
            conn.execute(DURABLE_SCHEMA)
            return conn

        return cls(await asyncio.to_thread(_open))

    async def _run(self, fn):
        async with self._lock:
            return await asyncio.to_thread(fn)

    async def save_session(self, record: dict[str, Any]) -> None:
        from psycopg.types.json import Jsonb

        def _save():
            self._conn.execute(
                """
                INSERT INTO game_sessions (session_id, case_id, difficulty, status, score,
                                           result, replay, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, now())
                ON CONFLICT (session_id) DO UPDATE SET
                    status = EXCLUDED.status, score = EXCLUDED.score,
                    result = EXCLUDED.result, replay = EXCLUDED.replay, updated_at = now()
                """,
                (
                    record["session_id"],
                    record["case_id"],
                    record["difficulty"],
                    record["status"],
                    record.get("score"),
                    Jsonb(record.get("result")),
                    Jsonb(record.get("replay")),
                ),
            )

        await self._run(_save)

    async def get_session(self, session_id: str) -> dict[str, Any] | None:
        def _get():
            row = self._conn.execute(
                "SELECT session_id, case_id, difficulty, status, score, result, replay "
                "FROM game_sessions WHERE session_id = %s",
                (session_id,),
            ).fetchone()
            if row is None:
                return None
            keys = ["session_id", "case_id", "difficulty", "status", "score", "result", "replay"]
            return dict(zip(keys, row, strict=True))

        return await self._run(_get)

    async def add_rating(self, session_id: str, fun: int, fair: bool, comment: str) -> None:
        def _add():
            self._conn.execute(
                "INSERT INTO ratings (session_id, fun, fair, comment) VALUES (%s, %s, %s, %s)",
                (session_id, fun, fair, comment),
            )

        await self._run(_add)

    async def ratings(self) -> list[dict[str, Any]]:
        def _all():
            rows = self._conn.execute(
                "SELECT session_id, fun, fair, comment FROM ratings ORDER BY id"
            ).fetchall()
            return [{"session_id": r[0], "fun": r[1], "fair": r[2], "comment": r[3]} for r in rows]

        return await self._run(_all)

    async def save_arena_run(self, record: dict[str, Any]) -> None:
        from psycopg.types.json import Jsonb

        def _save():
            self._conn.execute(
                "INSERT INTO arena_runs (run_id, record) VALUES (%s, %s) "
                "ON CONFLICT (run_id) DO UPDATE SET record = EXCLUDED.record",
                (record["run_id"], Jsonb(record)),
            )

        await self._run(_save)

    async def arena_runs(self) -> list[dict[str, Any]]:
        def _all():
            rows = self._conn.execute(
                "SELECT record FROM arena_runs ORDER BY created_at"
            ).fetchall()
            return [r[0] for r in rows]

        return await self._run(_all)

    async def close(self) -> None:
        await asyncio.to_thread(self._conn.close)
