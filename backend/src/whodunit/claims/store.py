"""The claims store: every claim every suspect has made, per session.

Two implementations behind one interface:
  * ``InMemoryClaimStore`` for tests, evals and single-process play;
  * ``PostgresClaimStore`` for durable sessions (spec: claims table in Postgres, indexed
    on case, speaker, predicate and time).
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Sequence
from typing import Protocol

from whodunit.claims.model import Claim
from whodunit.world.clock import CaseClock

SCHEMA = """
CREATE TABLE IF NOT EXISTS claims (
    claim_id         text PRIMARY KEY,
    case_id          text NOT NULL,
    session_id       text NOT NULL,
    speaker_id       text NOT NULL,
    turn             integer NOT NULL,
    subject_id       text NOT NULL,
    predicate        text NOT NULL,
    object           text NOT NULL,
    location_id      text,
    detail           text,
    t_start          text,
    t_end            text,
    t_start_min      integer,
    t_end_min        integer,
    approximate      boolean NOT NULL DEFAULT false,
    modality         text NOT NULL,
    truth_value      boolean,
    free_form        boolean NOT NULL DEFAULT false,
    source_utterance text NOT NULL DEFAULT '',
    created_at       timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE claims ADD COLUMN IF NOT EXISTS seq bigserial;
CREATE INDEX IF NOT EXISTS claims_case_speaker_pred_time
    ON claims (case_id, speaker_id, predicate, t_start_min);
CREATE INDEX IF NOT EXISTS claims_session_speaker ON claims (session_id, speaker_id, turn);
"""


class ClaimStore(Protocol):
    async def add(self, claims: Sequence[Claim]) -> None: ...

    async def session_claims(
        self, session_id: str, *, speaker_id: str | None = None
    ) -> list[Claim]:
        """Claims of a session in the order they were made, optionally one speaker's."""
        ...


class InMemoryClaimStore:
    def __init__(self) -> None:
        self._by_session: dict[str, list[Claim]] = defaultdict(list)

    async def add(self, claims: Sequence[Claim]) -> None:
        self._by_session_add(claims)

    def _by_session_add(self, claims: Sequence[Claim]) -> None:
        for claim in claims:
            self._by_session[claim.session_id].append(claim)

    async def session_claims(
        self, session_id: str, *, speaker_id: str | None = None
    ) -> list[Claim]:
        claims = self._by_session.get(session_id, [])
        return [c for c in claims if speaker_id is None or c.speaker_id == speaker_id]


_COLUMNS = [
    "claim_id",
    "case_id",
    "session_id",
    "speaker_id",
    "turn",
    "subject_id",
    "predicate",
    "object",
    "location_id",
    "detail",
    "t_start",
    "t_end",
    "approximate",
    "modality",
    "truth_value",
    "free_form",
    "source_utterance",
]


class PostgresClaimStore:
    """Durable store. Create with ``await PostgresClaimStore.connect(dsn, clock)``.

    Uses a synchronous psycopg connection, run in a worker thread behind a lock. psycopg's
    async mode cannot run on Windows' default (Proactor) event loop, which the rest of
    the app needs, so this keeps the store working on every OS without changing the loop.
    """

    def __init__(self, conn, clock: CaseClock):
        self._conn = conn
        self._clock = clock
        self._lock = asyncio.Lock()

    @classmethod
    async def connect(cls, dsn: str, clock: CaseClock) -> PostgresClaimStore:
        import psycopg

        def _open():
            conn = psycopg.connect(dsn, autocommit=True)
            conn.execute(SCHEMA)
            return conn

        return cls(await asyncio.to_thread(_open), clock)

    async def close(self) -> None:
        await asyncio.to_thread(self._conn.close)

    async def _run(self, fn):
        async with self._lock:  # one connection: never use it from two threads at once
            return await asyncio.to_thread(fn)

    def _minutes(self, t: str | None) -> int | None:
        return self._clock.to_minutes(t) if t else None

    async def add(self, claims: Sequence[Claim]) -> None:
        if not claims:
            return
        cols = [*_COLUMNS, "t_start_min", "t_end_min"]
        placeholders = ", ".join(["%s"] * len(cols))
        sql = f"INSERT INTO claims ({', '.join(cols)}) VALUES ({placeholders})"
        rows = [
            (
                *(
                    getattr(c, col).value if hasattr(getattr(c, col), "value") else getattr(c, col)
                    for col in _COLUMNS
                ),
                self._minutes(c.t_start),
                self._minutes(c.t_end),
            )
            for c in claims
        ]

        def _insert():
            with self._conn.cursor() as cur:
                cur.executemany(sql, rows)

        await self._run(_insert)

    async def session_claims(
        self, session_id: str, *, speaker_id: str | None = None
    ) -> list[Claim]:
        sql = f"SELECT {', '.join(_COLUMNS)} FROM claims WHERE session_id = %s"
        params: list = [session_id]
        if speaker_id is not None:
            sql += " AND speaker_id = %s"
            params.append(speaker_id)
        sql += " ORDER BY seq"

        def _select():
            with self._conn.cursor() as cur:
                cur.execute(sql, params)
                return cur.fetchall()

        rows = await self._run(_select)
        return [Claim.model_validate(dict(zip(_COLUMNS, row, strict=True))) for row in rows]
