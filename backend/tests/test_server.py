"""The game server: REST endpoints and the WebSocket protocol, with scripted models."""

import asyncio
import os

import pytest
from fastapi.testclient import TestClient

from conftest import BLACKWOOD_DIR
from whodunit.claims.extract import ExtractedClaim, Extraction
from whodunit.claims.store import InMemoryClaimStore
from whodunit.llm import FakeGateway, Role
from whodunit.server.app import create_app
from whodunit.server.manager import SessionManager, discover_cases
from whodunit.server.storage import InMemoryDurableStore, InMemoryHotStore

METHOD = "cyanide in the brandy decanter"
MOTIVE = "to stop an audit that would expose years of embezzlement"


def loc(subject, place, t0=None, t1=None):
    return ExtractedClaim(
        subject=subject, predicate="located_at", object=place, start_words=t0, end_words=t1
    )


@pytest.fixture
def setup():
    gateway = FakeGateway(
        {
            Role.SUSPECT: [
                "Mr Hobbs was in my kitchen from nine till twenty to ten.",
                "I was in the pantry from nine until five to ten, sir.",
            ],
            Role.EXTRACTOR: [
                Extraction(claims=[loc("butler", "kitchen", "nine", "twenty to ten")]),
                Extraction(claims=[loc("butler", "pantry", "nine", "five to ten")]),
            ],
        }
    )
    manager = SessionManager(
        discover_cases(BLACKWOOD_DIR.parent),
        gateway,
        claims=InMemoryClaimStore(),
        hot=InMemoryHotStore(),
        durable=InMemoryDurableStore(),
    )
    with TestClient(create_app(manager, stream_delay_s=0)) as client:
        yield client, manager


def _start(client, difficulty="normal"):
    r = client.post("/sessions", json={"case_id": "c_blackwood_manor", "difficulty": difficulty})
    assert r.status_code == 201
    return r.json()


def _until(ws, kind):
    """Receive messages until one of the given type; return all received."""
    seen = []
    while True:
        msg = ws.receive_json()
        seen.append(msg)
        if msg["type"] == kind:
            return seen


def test_cases_and_opening(setup):
    client, _ = setup
    (case,) = client.get("/cases").json()
    assert case["case_id"] == "c_blackwood_manor" and case["suspects"] == 5
    opening = _start(client)
    assert opening["budget"] == 40
    assert opening["case_file"]["victim"]["name"] == "Lord Edmund Ashworth"
    assert {s["id"] for s in opening["suspects"]} == {"butler", "maid", "cook", "nephew", "doctor"}
    assert METHOD in opening["accusation_options"]["methods"]
    assert "killer" not in str(opening["case_file"]).lower()


def test_full_websocket_game(setup):
    client, _ = setup
    sid = _start(client)["session_id"]
    with client.websocket_connect(f"/sessions/{sid}/ws") as ws:
        assert ws.receive_json() == {"type": "world.tick", "actions_left": 40}

        # Interrogate the cook: thinking indicator, streamed text, done, tick.
        ws.send_json({"type": "interrogate", "suspect_id": "cook", "text": "Where was Hobbs?"})
        msgs = _until(ws, "world.tick")
        kinds = [m["type"] for m in msgs]
        assert kinds[0] == "reply.thinking" and msgs[0]["mood"] == "calm"
        assert "reply.delta" in kinds and kinds[-2] == "reply.done"
        streamed = "".join(m["text"] for m in msgs if m["type"] == "reply.delta")
        done = next(m for m in msgs if m["type"] == "reply.done")
        assert streamed == done["reply"]
        assert msgs[-1]["actions_left"] == 39
        cook_claim = done["claims"][0]["claim_id"]

        ws.send_json({"type": "pin", "claim_id": cook_claim})
        assert _until(ws, "pin.done")[-1]["pinned"][0]["claim_id"] == cook_claim
        ws.receive_json()  # tick

        # The butler's story clashes with the pinned claim: a hint arrives.
        ws.send_json({"type": "interrogate", "suspect_id": "butler", "text": "And you?"})
        msgs = _until(ws, "world.tick")
        hints = [m for m in msgs if m["type"] == "contradiction.hint"]
        assert hints and hints[0]["conflicts_with"] == cook_claim

        ws.send_json({"type": "search", "location_id": "study"})
        found = _until(ws, "evidence.found")[-1]
        assert {e["id"] for e in found["evidence"]} == {"ev_decanter", "ev_will_note"}
        assert ws.receive_json()["actions_left"] == 36

        ws.send_json({"type": "examine", "evidence_id": "ev_decanter"})
        examined = _until(ws, "evidence.examined")[-1]
        assert "bitter almonds" in examined["evidence"]["description"]
        ws.receive_json()

        ws.send_json({"type": "search", "location_id": "ballroom"})
        assert _until(ws, "error")[-1]["code"] == "unknown_location"

    board = client.get(f"/sessions/{sid}").json()["board"]
    assert [t["reply"][:9] for t in board["transcripts"]["cook"]] == ["Mr Hobbs "]
    assert board["pinned"][0]["claim_id"] == cook_claim

    r = client.post(
        f"/sessions/{sid}/accuse", json={"killer_id": "butler", "method": METHOD, "motive": MOTIVE}
    )
    assert r.status_code == 200 and r.json()["score"]["total"] > 100
    replay = client.get(f"/sessions/{sid}/replay").json()
    assert {c["truth_value"] for c in replay["claims"]} == {False}  # both stories were lies
    assert client.post(f"/sessions/{sid}/rating", json={"fun": 4, "fair": True}).status_code == 201
    summary = client.get("/ratings").json()
    assert summary["count"] == 1 and summary["average_fun"] == 4


def test_session_resumes_after_the_process_forgets_it(setup):
    client, manager = setup
    sid = _start(client)["session_id"]
    with client.websocket_connect(f"/sessions/{sid}/ws") as ws:
        ws.receive_json()
        ws.send_json({"type": "search", "location_id": "study"})
        _until(ws, "world.tick")
    manager.forget(sid)  # simulate a restart: only the hot store remembers
    body = client.get(f"/sessions/{sid}").json()
    assert body["board"] == {"transcripts": {}, "pinned": []}
    state = body["state"]
    assert state["actions_left"] == 38
    assert {e["id"] for e in state["found_evidence"]} == {"ev_decanter", "ev_will_note"}


def test_replay_locked_until_accused_and_errors_are_json(setup):
    client, _ = setup
    sid = _start(client)["session_id"]
    r = client.get(f"/sessions/{sid}/replay")
    assert r.status_code == 409 and r.json()["code"] == "case_open"
    assert client.get("/sessions/nope").status_code == 404
    assert client.post("/sessions", json={"case_id": "nope"}).status_code == 404
    bad = client.post(
        f"/sessions/{sid}/accuse", json={"killer_id": "butler", "method": "x", "motive": "y"}
    )
    assert bad.status_code == 400 and bad.json()["code"] == "bad_choice"
    assert client.post(f"/sessions/{sid}/rating", json={"fun": 9, "fair": True}).status_code == 422


@pytest.mark.parametrize(
    ("origin", "allowed"),
    [
        ("http://localhost:3000", True),
        ("http://192.168.1.20:3000", True),  # a playtester on the same Wi-Fi
        ("http://10.0.0.5:3000", True),
        ("http://172.20.1.1:3000", True),
        ("http://evil.example.com", False),
        ("http://172.40.1.1:3000", False),  # not a private range
    ],
)
def test_cors_allows_this_machine_and_the_lan_only(setup, origin, allowed):
    client, _ = setup
    r = client.get("/health", headers={"Origin": origin})
    assert (r.headers.get("access-control-allow-origin") == origin) is allowed


def test_unknown_jobs_and_bad_arena_requests(setup):
    client, _ = setup
    assert client.get("/jobs/nope").status_code == 404
    assert client.post("/arena/runs", json={"case_id": "nope"}).status_code == 404
    bad = {"case_id": "c_blackwood_manor", "detective_model": "openai/gpt-5"}
    r = client.post("/arena/runs", json=bad)
    assert r.status_code == 400 and "not a configured model" in r.json()["message"]
    r = client.post("/arena/runs", json={"case_id": "c_blackwood_manor", "profile": "psychic"})
    assert r.status_code == 400
    assert "methodical" in client.get("/arena/models").json()["profiles"]


def test_arena_run_lands_on_the_leaderboard_with_a_replay(tmp_path, blackwood):
    import time

    from test_verifier import gateway as scripted

    manager = SessionManager(
        discover_cases(BLACKWOOD_DIR.parent),
        FakeGateway(),
        claims=InMemoryClaimStore(),
        hot=InMemoryHotStore(),
        durable=InMemoryDurableStore(),
    )
    seen = []

    def arena_gateway(m):
        seen.append((m.detective, m.suspects))
        return scripted(blackwood, killer_for=lambda _s: "butler")

    app = create_app(manager, stream_delay_s=0, arena_gateway=arena_gateway)
    with TestClient(app) as client:
        r = client.post(
            "/arena/runs",
            json={"case_id": "c_blackwood_manor", "profile": "evidence_first", "repeat": 2},
        )
        assert r.status_code == 202
        job_id = r.json()["job_id"]
        for _ in range(400):
            job = client.get(f"/jobs/{job_id}").json()
            if job["status"] in {"done", "failed"}:
                break
            time.sleep(0.05)
        assert job["status"] == "done", job
        assert seen == [("ollama_chat/qwen3.5:4b", "ollama_chat/qwen3.5:4b")] * 2  # local
        board = client.get("/arena/runs").json()
        assert len(board["runs"]) == 2
        (row,) = board["leaderboard"]
        assert row["profile"] == "evidence_first" and row["runs"] == 2 and row["solve_rate"] == 1
        # Each run is a real finished game: its replay opens like any other.
        replay = client.get(f"/sessions/{board['runs'][0]['session_id']}/replay").json()
        assert replay["result"]["score"]["killer_correct"]


def test_generate_a_case_through_the_job_api(tmp_path):
    import time

    from test_director import DECOYS, beats, cast, covers, evidence, floor_plan, premise

    from whodunit.director.director import Director

    gateway = FakeGateway(
        {
            Role.DIRECTOR: [premise(), cast(), floor_plan(), beats(), evidence(), DECOYS],
            Role.PLANNER: covers(),
        }
    )
    manager = SessionManager(
        discover_cases(BLACKWOOD_DIR.parent),
        gateway,
        claims=InMemoryClaimStore(),
        hot=InMemoryHotStore(),
        durable=InMemoryDurableStore(),
    )

    def factory(n, report):
        return Director(gateway, out_dir=tmp_path, n_suspects=4, on_progress=report)

    with TestClient(create_app(manager, stream_delay_s=0, director_factory=factory)) as client:
        r = client.post("/cases/generate", json={"seed": 7, "suspects": 4})
        assert r.status_code == 202
        job_id = r.json()["job_id"]
        for _ in range(100):
            job = client.get(f"/jobs/{job_id}").json()
            if job["status"] in {"done", "failed"}:
                break
            time.sleep(0.05)
        assert job["status"] == "done", job
        assert job["result"]["case_id"] == "c_gen_7" and job["result"]["within_gate"]
        assert any("beats: attempt 1" in line for line in job["progress"])

        # A draft: hidden from the pool by default, playable on request.
        assert all(c["case_id"] != "c_gen_7" for c in client.get("/cases").json())
        drafts = client.get("/cases", params={"include_drafts": True}).json()
        assert {"c_gen_7", "c_blackwood_manor"} <= {c["case_id"] for c in drafts}
        opening = client.post("/sessions", json={"case_id": "c_gen_7"}).json()
        assert opening["case_file"]["victim"]["name"] == "Silas Crane"


def test_verify_a_draft_through_the_job_api(tmp_path, blackwood):
    import json
    import shutil
    import time

    from test_verifier import gateway as scripted

    case_dir = tmp_path / "blackwood"
    shutil.copytree(BLACKWOOD_DIR, case_dir)
    data = json.loads((case_dir / "case.json").read_text(encoding="utf-8"))
    data["case"]["status"] = "draft"
    (case_dir / "case.json").write_text(json.dumps(data), encoding="utf-8")

    def killer_for(system):
        return "butler" if ("methodical" in system or "trust evidence" in system) else "cook"

    manager = SessionManager(
        discover_cases(tmp_path),
        FakeGateway(),
        claims=InMemoryClaimStore(),
        hot=InMemoryHotStore(),
        durable=InMemoryDurableStore(),
    )
    app = create_app(
        manager,
        stream_delay_s=0,
        verifier_gateway=lambda: scripted(blackwood, killer_for=killer_for),
    )
    with TestClient(app) as client:
        assert client.get("/cases").json() == []  # a draft: not in the pool yet
        assert client.post("/cases/nope/verify").status_code == 404
        r = client.post("/cases/c_blackwood_manor/verify", json={"runs": 4})
        assert r.status_code == 202
        job_id = r.json()["job_id"]
        for _ in range(400):
            job = client.get(f"/jobs/{job_id}").json()
            if job["status"] in {"done", "failed"}:
                break
            time.sleep(0.05)
        assert job["status"] == "done", job
        assert job["result"]["accepted"] and job["result"]["rounds"][0]["solve_rate"] == 0.5
        assert job["progress"][1] == "proof: solvable"
        assert any("detective 4/4" in line for line in job["progress"])
        pool = client.get("/cases").json()
        assert [c["case_id"] for c in pool] == ["c_blackwood_manor"]  # now verified


@pytest.mark.skipif(not os.environ.get("WHODUNIT_REDIS_URL"), reason="no Redis configured")
def test_redis_hot_store_round_trip():
    from whodunit.server.storage import RedisHotStore

    async def go():
        store = RedisHotStore(os.environ["WHODUNIT_REDIS_URL"])
        try:
            assert await store.ping()
            await store.set("test:key", {"a": [1, 2], "b": "x"})
            return await store.get("test:key"), await store.get("test:missing")
        finally:
            await store.close()

    got, missing = asyncio.run(go())
    assert got == {"a": [1, 2], "b": "x"} and missing is None


@pytest.mark.skipif(not os.environ.get("WHODUNIT_DATABASE_URL"), reason="no Postgres configured")
def test_postgres_durable_store_round_trip():
    import uuid

    from whodunit.server.storage import PostgresDurableStore

    async def go():
        store = await PostgresDurableStore.connect(os.environ["WHODUNIT_DATABASE_URL"])
        sid = f"g_{uuid.uuid4().hex[:8]}"
        try:
            record = {
                "session_id": sid, "case_id": "c", "difficulty": "normal", "status": "closed",
                "score": 100, "result": {"x": 1}, "replay": {"claims": []},
            }  # fmt: skip
            await store.save_session(record)
            await store.save_session({**record, "score": 110})  # upsert
            await store.add_rating(sid, 5, True, "great")
            return await store.get_session(sid), await store.ratings()
        finally:
            await store.close()

    session, ratings = asyncio.run(go())
    assert session["score"] == 110 and session["replay"] == {"claims": []}
    assert any(r["comment"] == "great" for r in ratings)
