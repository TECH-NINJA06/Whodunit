# Phase 3 progress: the playable game

Status (2026-12-13): **built and playable locally. The gate needs three outside
playtesters.** The Phase 2 gate is being worked on in parallel; see
[phase2-progress.md](phase2-progress.md).

## What is built

| Part | Where | Notes |
|---|---|---|
| Rules | `backend/src/whodunit/game/rules.py` | Action costs from the spec: interrogate 1, confront 1, search 2, examine 0, pin 0. Difficulty budgets 60/40/30. Scoring: killer 60, method 20, motive 20, plus up to 20 for unused actions; a wrong killer scores 0. |
| Difficulty | same | Easy: composure capped at 0.25 (cracks after one strong confrontation), contradictions highlighted. Normal: authored composure, highlighted. Hard: +0.15 composure, contradictions recorded but not shown. Killer framing and collusion come in Phase 6. |
| Game session | `game/session.py` | All five engine suspects share one claims store, so cross-suspect checks work. Every action is serialised per session. Truth values never reach the player until the case is closed. |
| Search | same | The first search of a room finds the visible items; a second, thorough search finds `hidden` ones (the pantry key under the blotter, the ledger behind the silver chest). |
| Accusation | `game/accusation.py`, `cases/*/accusation.json` | Multiple choice for method and motive, so scoring needs no LLM. Decoys come from the other suspects' secrets. |
| Contradiction hints | `game/session.py` | The consistency engine pointed at the detective's board: new claims are checked against pinned claims and found evidence. |
| Replay | same | The real timeline, every secret, every claim with its truth value, the player's log, each suspect's pressure and what they gave up. |
| Session state | `server/storage.py`, `server/manager.py` | Live state is snapshotted to Redis after every action, so a session survives a server restart. Finished sessions, replays and ratings go to Postgres. Both fall back to memory when they are not configured. |
| Server | `server/app.py` | FastAPI REST plus one WebSocket per session, following the spec's message protocol. The whole suspect pipeline runs before any text is streamed, so a reply is never retracted. `whodunit serve`. |
| Case board | `frontend/` | Next.js 16 (Cache Components), Tailwind 4, Framer Motion. Pages: home (case and difficulty), board (case file and suspects with moods, interrogation with streamed replies and pinnable claims, evidence locker, case board with contradictions, accusation), result with rating, and replay with a truth overlay. |

Tests: 285 pass. The 5 Postgres and Redis tests skip unless those services are running.

## Verified end to end (real models)

One game played over the WebSocket against the real server:
- local `qwen3.5:4b` for suspect drafts, Groq for extraction;
- question the cook, search the study twice (the second, thorough search found the hidden
  key), examine the key, confront the butler with it, accuse, replay, rate.

The butler's answer to the key is the spec's *repair* behaviour. Faced with evidence he
cannot deny, he built a new lie that fits it: "I placed it there earlier this afternoon
during my regular duties."

Bugs found and fixed by that run:
- "twenty-two forty" was parsed as 20:42;
- case-board lines read "they were" instead of the speaker's own "I was".

## How to play locally

```
docker compose up -d                 # optional: Postgres + Redis (repo root)
ollama serve                         # local suspect model (qwen3.5:4b)

cd backend
uv run whodunit serve                # http://127.0.0.1:8000

cd frontend
npm run build && npx next start -p 3000    # or: npm run dev
```

Open http://localhost:3000.

With Docker running, set these in `backend/.env` so sessions and ratings survive restarts:

```
WHODUNIT_DATABASE_URL=postgresql://whodunit:whodunit@localhost:5433/whodunit
WHODUNIT_REDIS_URL=redis://localhost:6379/0
```

## The Phase 3 gate: three outside players

The spec's gate is that 3 people outside the project solve the hand-written case and rate
it fair. Each game ends with a rating form: fun from 1 to 5, "felt fair" yes or no, and a
comment. `GET /ratings` summarises the ratings. The spec's targets are an average of at
least 4.0 and at least 80% "fair".

To run a playtest:
1. Start the stack as above, ideally with Postgres, so the ratings are kept.
2. Give each player the home page and no hints beyond the "how to play" notes on it.
3. Afterwards, read their ratings and comments at http://127.0.0.1:8000/ratings, and walk
   through their replay together. Look for where they got stuck.

Playtesters need to reach your machine. To share beyond `localhost`:
- run `whodunit serve --host 0.0.0.0`;
- set `NEXT_PUBLIC_API_URL=http://<your-ip>:8000` before building the front end.

## Known limits

- **Speed.** Each answer takes about 4-16 s on the local 4B model, plus Groq extraction.
  The first question after start-up is slowest, because the model has to load.
- **Free-tier budget.** Groq's free tier allows about 200k extraction tokens a day, which
  is roughly 2 to 3 full games. After that, extraction falls back to Gemini Flash-Lite
  (capped at its free limit), then to local.
- **Hard mode** does not yet include killer framing or suspect collusion (Phase 6).
- **Later phases.** `POST /cases/generate`, `GET /jobs/{id}` and `POST /arena/runs` return
  501 until Phases 4 and 6.
