# Whodunit Engine

A murder-mystery game in which every suspect is an AI agent that **lies, and keeps its
lies consistent** under interrogation. An AI **Director** writes new cases, and a
**Verifier** proves each case can be solved before anyone plays it.

You get a case file, a house full of suspects and a limited number of actions. Question
the suspects, search the rooms, confront people with what you find, then name the
killer, the method and the motive. Afterwards, the replay shows every lie you were told.

The design specification is `Whodunit Engine — Technical Specification.pdf`.

---

## How a game plays

1. **Open a case.** You get the victim, the scene, the time the body was found, and who
   was in the house.
2. **Investigate** within an action budget:

   | Action | Cost | What it does |
   |---|---|---|
   | Interrogate | 1 | Ask a suspect anything, in your own words |
   | Confront | 1 | Show a suspect evidence you have found, and ask about it |
   | Search a room | 2 | Search again to look more thoroughly and find hidden items |
   | Examine, pin | free | Read evidence closely; pin statements to your case board |

3. **Spot the lies.** Every statement a suspect makes is turned into a structured claim.
   Pin claims to your board, and the board flags any pinned claims that contradict each
   other or the evidence.
4. **Accuse.** Scoring:
   - killer 60, method 20, motive 20;
   - a bonus for unused actions;
   - name the wrong killer and the case is lost.
5. **Replay.** See the true timeline, every secret, and the interrogation again with the
   truth overlaid.

### Difficulty

| Level | Actions | Suspects |
|---|---|---|
| Easy | 60 | Clumsy liars who crack after one good confrontation; contradictions are flagged for you |
| Normal | 40 | Consistent liars who crack after two or three strong confrontations |
| Hard | 30 | Steadier nerves and no contradiction hints. **The killer frames another suspect**, and **suspects warn their allies off-screen** between your questions |

---

## Features

### Suspects that lie consistently

Each suspect is a LangGraph pipeline. The model writes the words; code decides what may
be said.

```
parse question -> decide intent -> draft reply -> extract claims -> check claims
                                       ^                               |
                                       +-- repair (max 2) <------------+ conflict
                                       +-- crack (admit one secret) <--+ cornered
                                           deflect -------------------> give up
                                           commit -------------------> pass
```

- **Knowledge projection.** A suspect knows only:
  - the public case file;
  - the layout of the house;
  - the events they took part in or witnessed;
  - their own secrets and relationships.

  The killer's identity is never in an innocent's prompt, so no question can make them
  give it away.
- **Cover stories.** Each suspect starts with a planned lie, made of structured claims.
  The consistency engine validates it before the game starts.
- **Intent policy.** For each question, code chooses one intent:
  - tell the truth;
  - lie by the cover story;
  - explain away evidence;
  - crack and admit a secret;
  - deflect.

  The choice depends on which secrets the question touches, what the suspect knows you
  have shown them, and the pressure they are under.
- **Pressure and layered cracking.**
  - Confrontations raise pressure, and so does being caught in a contradiction.
  - An innocent may confess an affair long before anyone confesses to murder.
  - The killer's crime secret always cracks last.
- **Consistency engine.** Every draft reply is turned into atomic claims, which are
  checked in code against five layers:
  1. the suspect's own earlier claims;
  2. evidence the suspect knows the detective has seen;
  3. other suspects' claims (a warning only, because liars may disagree);
  4. physics: sightlines, room adjacency, travel time;
  5. a guard against giving away a secret by accident.

  A failed draft is regenerated with the exact conflict as feedback.

### Hard mode: framing and collusion

- **Framing.** Code chooses whom the killer frames: an innocent who tells the truth about
  the time of the murder, so a sharp player can catch the frame.
  - If the killer's own story gives them a line of sight, the frame is a **false
    sighting** ("Around 21:35 I saw Dr Vane in the hall"). It is a planned lie that the
    engine keeps consistent.
  - Otherwise the killer only **insinuates**: they point you at the target without
    stating any new fact.
- **Off-screen collusion.** After a suspect is pressed, they whisper to the allies they
  feel warmly toward, before your next action.
  - Allies learn which evidence you have shown and which times you keep asking about, so
    they grow guarded.
  - If one suspect admits a secret they share with an ally, the ally stops denying it the
    next time it comes up.
  - Code decides what passes between them, so collusion is free and cannot leak anything
    a suspect doesn't know.

### The Director: generated cases

The Director writes a new mystery in stages. Each stage is validated, repaired in code
where the fix is mechanical, and otherwise sent back to the model with exact feedback.

| Stage | Who does it |
|---|---|
| Premise from a story arc (embezzlement, inheritance, affair, debt, revenge), cast, house map | model, checked in code |
| Story beats per suspect | model, checked in code |
| **Timeline** | **CP-SAT constraint solver**: no one is in two places at once, people have time to walk between rooms, the crime is unseen, everything sits on a 5-minute grid |
| **Witnesses** | **code**, from the sightlines |
| Evidence and red herrings, with at least two trails to the killer | model, checked in code |
| **Cover stories** | **planned in code** so every alibi hides each secret and never contradicts the suspect's honest answers; the model only phrases them |

New cases are drafts until the Verifier signs them off.

### The Verifier: proof that a case is fair

1. **Symbolic proof**, in pure code and instant. It lists every fact a detective could
   reach (evidence, and what each witness will truthfully report) and checks that:
   - something left by the crime or by the killer's approach points to the killer;
   - nothing from the crime points to an innocent;
   - the method can be found;
   - the motive can be found;
   - at least two separate clue trails lead to the killer.
2. **Simulated detectives.** 8 AI detectives play the real game, two for each of four
   strategies: methodical, aggressive, evidence first, gossip first. Each one accuses and
   cites the clues it used.
3. **Difficulty bands.** The solve rate must fall in the band for the level, and winners
   must have needed a real share of the budget. Runs stop early once a case is certain
   to miss its band.
4. **Revision.** A case that is too hard or too easy is tuned (the killer's composure)
   and played again.
5. **Result.** A passing case joins the playable pool. `verification.json` records the
   proof, every move, the clue trails and the cost in model calls.

### Arena: agent against agent

- Put a detective agent (any strategy, any configured model) against the suspect agents
  (any model) on any case and difficulty.
- Each side is locked to exactly the model chosen, with no fallback, so results compare
  those models.
- Games land on a leaderboard, and every game opens in the replay.

### Replay with the truth overlaid

The interrogation is replayed in order. Under each answer you see:
- what the suspect was really doing: telling the truth, lying to protect a named secret,
  explaining away evidence, or cracking;
- their pressure and mood;
- how many drafts the consistency engine rejected;
- every statement, marked true or a lie.

Off-screen whispers appear where they happened, and on Hard a banner names the suspect
the killer framed. Separate tabs show the true timeline and the secrets.

### Evaluation tooling

- **Adversarial interrogation suites.** Scripted attacks on the suspects:
  - time hops;
  - reworded repeats;
  - false premises;
  - irrelevant evidence;
  - leak bait;
  - prompt injection.
- **Baselines** to compare against: a naive suspect with no memory, and one with the
  whole conversation in context.
- **An AI judge**, calibrated against hand-labelled transcripts. It counts
  contradictions and leaks, and it never counts lies that follow the cover story.
- **A labelled set for claim extraction**, with recall and precision reports.

---

## Tech stack

| Layer | Choice |
|---|---|
| Agent orchestration | Python 3.13, LangGraph |
| Models | LiteLLM over Ollama (local), Groq and Gemini, with a fallback chain per role |
| Timeline solving | Google OR-Tools CP-SAT |
| Data model | Pydantic v2 (frozen world state, validated invariants) |
| Game server | FastAPI: REST plus one WebSocket per game, replies streamed after checking |
| Live state | Redis (falls back to memory) |
| Durable store | PostgreSQL: claims, finished games, ratings, arena runs (falls back to memory) |
| Web app | Next.js 16, React 19, Tailwind CSS 4, Framer Motion |
| Tooling | uv, Ruff, pytest with Hypothesis, Docker Compose |

---

## Getting started

### Requirements

- [uv](https://docs.astral.sh/uv/) (Python 3.13)
- [Ollama](https://ollama.com), with the local model: `ollama pull qwen3.5:4b`
- Node.js, for the web app
- Optional: Docker, for Postgres and Redis. Without it, games are kept in memory.
- Optional: Groq and Gemini API keys, for stronger hosted models. Both have free tiers.

### Setup

```
cd backend
uv sync --extra llm
cp .env.example .env        # then add GROQ_API_KEY / GEMINI_API_KEY (optional)

cd ../frontend
npm install
```

### Play

On Windows, one command starts everything (databases, game server, web app):

```
.\start.ps1            # this machine only
.\start.ps1 -Lan       # also reachable from other devices on your network
```

Or start each part by hand:

```
docker compose up -d                                   # optional: Postgres :5433, Redis :6379
cd backend  && uv run whodunit serve                   # game server on :8000
cd frontend && npm run build && npx next start -p 3000
```

Then open http://localhost:3000. From the home page you can also commission a new case,
verify a draft, or open the arena.

---

## Command line

Run these from `backend/`:

```
uv run whodunit validate cases/blackwood_manor           # check a case against every invariant
uv run whodunit models --ping                            # every role's model chain, and whether each model answers
uv run whodunit interrogate cases/blackwood_manor --suspect butler
                                                         # question one suspect in the terminal
                                                         # (/show <evidence_id> <question>, /evidence, /quit)

uv run whodunit generate --count 5 [--theme "a snowbound ski lodge, 1950s"]
uv run whodunit verify cases/generated/<id> --proof-only # instant solvability proof
uv run whodunit verify cases/generated/<id>              # 8 simulated detectives on the local model (free)
uv run whodunit arena cases/blackwood_manor --profiles methodical,aggressive --games 2 \
        [--detective-model groq/openai/gpt-oss-20b] [--difficulty hard]

uv run whodunit eval cases/blackwood_manor --suite butler_40 --modes naive,context,engine
uv run whodunit rejudge runs/<run-dir>                   # re-score saved transcripts
uv run whodunit calibrate cases/blackwood_manor          # judge vs hand labels
uv run whodunit extract-eval cases/blackwood_manor -v    # claim extraction vs labels
uv run whodunit serve [--host 0.0.0.0] [--port 8000]
```

---

## API

| Endpoint | What it does |
|---|---|
| `GET /cases` | Playable cases (`?include_drafts=true` adds unverified ones) |
| `POST /sessions` | Start a game; returns the case file |
| `GET /sessions/{id}` | Game state |
| `POST /sessions/{id}/accuse` | Killer, method and motive; returns the score and the truth |
| `GET /sessions/{id}/replay` | Timeline, secrets, every claim with its truth value, off-screen whispers, the frame |
| `POST /sessions/{id}/rating`, `GET /ratings` | Post-game rating (1-5, and "felt fair") |
| `POST /cases/generate` | Generate a case (a background job) |
| `POST /cases/{id}/verify` | Verify a case (a background job) |
| `POST /arena/runs`, `GET /arena/runs`, `GET /arena/models` | Arena matches, leaderboard, available models and strategies |
| `GET /jobs/{id}` | A job's status, progress and result |

**WebSocket** `/sessions/{id}/ws`:
- **Client sends:** `interrogate`, `confront`, `search`, `examine`, `pin`.
- **Server sends:**
  - replies: `reply.thinking`, then `reply.delta` chunks, then `reply.done`;
  - evidence: `evidence.found`, `evidence.examined`;
  - the board: `pin.done`, `contradiction.hint`;
  - the action budget: `world.tick`;
  - `error`.

A reply is fully checked before any of it is streamed, so nothing shown is ever taken
back.

---

## Models

No Anthropic models are used. Every model call is made for a role, and each role has an
ordered fallback chain:

| Role | Default chain |
|---|---|
| Director (case writing) | Groq `gpt-oss-120b` → Gemini Flash → local |
| Planner (cover-story phrasing) | Groq `gpt-oss-20b` → Gemini Flash-Lite → local |
| Suspect drafts | local `qwen3.5:4b` → Groq `gpt-oss-120b` → Gemini Flash |
| Claim extraction | Groq `gpt-oss-20b` → Gemini Flash-Lite → local |
| Judge, detective | local → Groq `gpt-oss-20b` → Gemini Flash-Lite |
| Evaluator (offline metrics) | Gemini Flash → Gemini Flash-Lite → Groq `gpt-oss-120b` |

Verification and the arena run on the local model by default: they make hundreds of
calls per case, which is free and unlimited locally.

**How the gateway falls back:**
- It skips providers that have no API key.
- After a rate limit or a connection error, it puts that model on a cooldown, honouring
  any retry hint from the provider.
- It moves to the next model on any failure, including JSON that doesn't validate.
- It records every attempt.

Override any chain with `WHODUNIT_MODELS_<ROLE>` in `.env`.

**Staying on free tiers.** `llm/quota.py` puts hard client-side caps on every hosted
model, below the providers' free limits, for example Gemini Flash at 20 requests a day.
Requests are counted before they are sent. The counts are kept in
`.whodunit/usage.json`, so separate runs share one daily count. A model at its cap is
skipped without being called. Keep Gemini keys in a Google project with no billing
account, and over-limit requests simply fail instead of being charged.

---

## Project layout

```
backend/
  cases/
    blackwood_manor/        the hand-written case: world state, cover stories, accusation
                            choices, interrogation suites, calibration labels
    generated/              cases written by the Director
  src/whodunit/
    world/                  clock, world-state models, map graph, invariants, knowledge projection
    claims/                 claim model, truth labels, check layers, claims store, extraction
    engine/                 question parsing, intent policy, pressure, LangGraph suspect
    suspects/               cover stories, prompts, baseline suspects
    game/                   rules, scoring, game session, player views, framing, collusion
    director/               story arcs, stage drafts, CP-SAT timeline, cover planning
    verifier/               solvability proof, simulated detectives, bands and revision
    arena.py                agent-vs-agent matchups and the leaderboard
    server/                 FastAPI app, session manager, Redis/Postgres storage, jobs
    evaluation/             suites, AI judge, runner, calibration, extraction eval
    llm/                    roles, gateway, LiteLLM fallback gateway, quotas, metering, fake gateway
    cli.py                  the `whodunit` command
  tests/
frontend/
  src/app/                  home, game board, replay, arena
  src/components/           interrogation, evidence locker, case board, accusation, commissioning
docker-compose.yml          Postgres (:5433) and Redis (:6379)
start.ps1                   one-command start (Windows)
```

### Case format

A case directory holds `case.json` (the world state), `cover_stories.json` and
`accusation.json`.

**Time.** Times are wall-clock `"HH:MM"`. The evening starts at `clock.start` (default
`18:00`), and any earlier time belongs to the next day. Events are half-open intervals.

**Invariants** checked on every case:
- Ids are unique and every reference resolves.
- There are 4 to 8 suspects, and every innocent has a secret.
- Room adjacency is symmetric.
- No one is in two places at once, and every move leaves time to walk.
- Every witness could actually see what they witnessed.
- There is exactly one crime and one discovery, the discovery comes after the crime, and
  the crime leaves at least one piece of evidence.
- Evidence implicates only people who took part in the event it comes from.

---

## Testing

From `backend/`:

```
uv run pytest                              # the full suite, with scripted models (a few seconds)
uv run pytest -m slow                      # also exercises the LiteLLM gateway
uv run ruff check src tests && uv run ruff format --check src tests
```

The Redis and Postgres tests run when `WHODUNIT_REDIS_URL` and `WHODUNIT_DATABASE_URL`
are set.
