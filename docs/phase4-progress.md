# Phase 4 progress: the Director

Status (2026-12-13): **built, generating valid cases live. The gate is not measured yet**
(it needs about 20 cases, and Groq's free daily quota allows only a few cases a day).

## Design decisions

1. **Models.**
   - The Director runs on Groq `gpt-oss-120b`, falling back to Gemini Flash, then local.
     Writing a whole mystery is the hardest reasoning job in the system.
   - The planner, which only phrases cover stories, runs on Groq `gpt-oss-20b` and its own
     daily quota.
2. **Code owns everything that has a right answer; the LLM owns the story.**
   - The LLM writes the story: premise, cast, rooms, story beats, evidence, and the wording.
   - **CP-SAT schedules the timeline exactly:** no one is in two places at once, people get
     time to walk between rooms, no one can see the crime, the victim is alive until found,
     and every beat sits on a 5-minute grid.
   - **Code works out every witness** from the sightlines.
   - **Code plans every cover story.** Each alibi fills a gap between the suspect's innocent
     beats, so it hides every secret moment and never clashes with their own honest answers.
3. **Story-arc templates** (embezzlement, inheritance, affair, debt, revenge) anchor the
   plot. The spec names them as its answer to "timelines feel mechanical".
4. **At least two trails to the killer** are enforced at the evidence stage, ready for
   Phase 5's gate on winning clue paths.
5. **Feedback and repair at every stage.**
   - The LLM's draft is validated, and safe slips are repaired in code:
     - doors made two-way, and doorless rooms connected;
     - duplicate ids;
     - a missing method trace;
     - extra "discoveries";
     - missing secret tags.
   - Anything else goes back to the model as exact feedback, up to 3 attempts.
   - The gate counts a case as passing only if every stage succeeded within 2 attempts.
6. **Generated cases are drafts.** They are written to `backend/cases/generated/<id>/` and
   listed with `?include_drafts=true`, which makes them playable. Phase 5's Verifier will
   promote them to the main pool.
7. **Jobs run in the server process**, with their status in Redis or memory. The spec
   suggests Arq, but Arq's worker needs Unix signal handling that Windows lacks.

## Stages

```
premise -> cast -> map -> beats (CP-SAT) -> evidence (+ assembly + invariants)
        -> cover stories (planned by code, phrased by the planner) -> accusation choices
```

The finished case passes the same validators as the hand-written one: world invariants,
cover-story consistency, and the accusation choices.

## Interfaces

- **CLI:** `uv run whodunit generate --count N [--seed S] [--theme "..."] [--suspects 5]`.
  It writes the cases plus `runs/<stamp>-director/report.json`, with attempts per stage
  and the gate metric.
- **API:**
  - `POST /cases/generate {theme?, seed?, suspects?}` returns `{job_id}`;
  - `GET /jobs/{id}` shows status and stage-by-stage progress;
  - `GET /cases?include_drafts=true` lists the drafts.
- **Front end:** a "Commission a new case" panel on the home page, with live progress.
  Drafts are labelled in the case list.

## Live runs so far (2026-12-13)

| Batch | Valid | Within the gate | What failed, and the fix |
|---|---|---|---|
| seed 101 | 0/1 | 0/1 | Cover story: the planner fell back to weak models while Track A held the Groq quota. **Fix: cover stories are now planned by code.** |
| seeds 201-203 | 1/3 | 0/3 | Cover plan edge case: a secret at the very start of the evening sat inside the slack for spoken times; caught by the safety net. **Fixed:** an earlier alibi start, plus pinpoint claims. Evidence needed 3 attempts. **Fix: a per-requirement checklist, plus repairing the method trace in code.** |
| seeds 301-303 | 1/3 | 1/3 | The 120b daily quota ran out mid-batch and the beats stage fell back to the local model. Missing secret tags, a double discovery and a doorless room. **Fix: a per-suspect checklist, plus code repairs for each.** |

Every failure so far was either fixed in code or due to quota. The fixes since the last
batch have not been measured live yet.

## Quality fixes from reading a generated case

`cases/generated/c_gen_201`, Ravenwick Manor, 1974, valid and playable:

| Problem | Fix |
|---|---|
| The true method was long and detailed ("…leaving a faint bitter almond residue on the rim"), so it stood out among short, outlandish decoys. | The method is limited to 10 words with no traces described; decoys must match its style and length. |
| Alibis used odd minutes ("from 8:11"). | CP-SAT schedules on a 5-minute grid. |
| One cover story had overlapping claims in the same room, which the phrasing model rendered as "Correction, my dear officer…". | Same-room alibis are merged. |
| No event had a witness. | The beats prompt now asks for 2-3 moments seen from another room through sightlines. |

## Next

1. **Measure the gate.** Generate about 20 cases over the next quota days with
   `whodunit generate --count 5`; the gate is over 90% within two attempts per stage.
2. **Read and play a few generated cases** for quality, not just validity.
3. **Phase 5 (Verifier):** a symbolic solvability proof plus simulated detectives. It will
   move drafts to `verified`.
