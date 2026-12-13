"""Claims store: the in-memory store always; Postgres when WHODUNIT_DATABASE_URL is set (start it
with `docker compose up -d` from the repo root)."""

import asyncio
import os
import uuid

import pytest

from whodunit.claims.model import Claim, Modality, Predicate
from whodunit.claims.store import InMemoryClaimStore, PostgresClaimStore
from whodunit.world.clock import CaseClock


def _claim(session: str, n: int, speaker="butler", **kw) -> Claim:
    base = dict(
        claim_id=f"{session}-{n}",
        case_id="c_test",
        session_id=session,
        speaker_id=speaker,
        turn=n,
        subject_id=speaker,
        predicate=Predicate.LOCATED_AT,
        object="pantry",
        t_start="21:00",
        t_end="21:55",
        source_utterance="I was in the pantry.",
    )
    return Claim(**{**base, **kw})


async def _round_trip(store):
    session = f"s-{uuid.uuid4().hex[:8]}"
    claims = [
        _claim(session, 1),
        _claim(session, 2, object="study", modality=Modality.DENIED, t_start=None, t_end=None),
        _claim(session, 3, speaker="cook", object="kitchen", truth_value=True),
    ]
    await store.add(claims)
    everyone = await store.session_claims(session)
    butler = await store.session_claims(session, speaker_id="butler")
    other = await store.session_claims("no-such-session")
    return claims, everyone, butler, other


def test_in_memory_round_trip():
    claims, everyone, butler, other = asyncio.run(_round_trip(InMemoryClaimStore()))
    assert everyone == claims
    assert [c.claim_id for c in butler] == [claims[0].claim_id, claims[1].claim_id]
    assert other == []


needs_pg = pytest.mark.skipif(
    not os.environ.get("WHODUNIT_DATABASE_URL"), reason="no Postgres configured"
)


async def _pg():
    return await PostgresClaimStore.connect(
        os.environ["WHODUNIT_DATABASE_URL"], CaseClock(start="18:00")
    )


@needs_pg
def test_postgres_keeps_insertion_order_past_ten_claims():
    async def go():
        store = await _pg()
        try:
            session = f"s-{uuid.uuid4().hex[:8]}"
            # Ids that would sort wrongly as text: t1-10 before t1-2.
            claims = [_claim(session, 1, claim_id=f"{session}-t1-{i}") for i in range(12)]
            await store.add(claims)
            return claims, await store.session_claims(session)
        finally:
            await store.close()

    claims, back = asyncio.run(go())
    assert [c.claim_id for c in back] == [c.claim_id for c in claims]


@needs_pg
def test_engine_runs_on_postgres_and_claims_survive_a_new_connection(blackwood):
    from whodunit.claims.extract import ExtractedClaim, Extraction
    from whodunit.engine.suspect import EngineSuspect
    from whodunit.llm import FakeGateway, Role

    gateway = FakeGateway(
        {
            Role.SUSPECT: ["At ten I was at supper in the kitchen, sir."],
            Role.EXTRACTOR: [
                Extraction(
                    claims=[
                        ExtractedClaim(
                            subject="butler", predicate="located_at", object="kitchen",
                            start_words="ten",
                        )
                    ]
                )
            ],
        }
    )  # fmt: skip

    async def go():
        store = await _pg()
        try:
            suspect = EngineSuspect(
                blackwood.world,
                "butler",
                blackwood.covers.for_suspect("butler"),
                gateway,
                store=store,
            )
            await suspect.ask("And at ten o'clock?")
            session = suspect.session_id
        finally:
            await store.close()
        fresh = await _pg()
        try:
            return await fresh.session_claims(session, speaker_id="butler")
        finally:
            await fresh.close()

    (claim,) = asyncio.run(go())
    assert (claim.object, claim.t_start, claim.truth_value) == ("kitchen", "22:00", True)


@needs_pg
def test_postgres_round_trip():
    async def go():
        store = await PostgresClaimStore.connect(
            os.environ["WHODUNIT_DATABASE_URL"], CaseClock(start="18:00")
        )
        try:
            return await _round_trip(store)
        finally:
            await store.close()

    claims, everyone, butler, other = asyncio.run(go())
    assert everyone == claims
    assert [c.claim_id for c in butler] == [claims[0].claim_id, claims[1].claim_id]
    assert other == []
