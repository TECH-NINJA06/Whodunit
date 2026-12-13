# Phase 2 progress: the consistency engine

Status (2026-12-13): **built and measured once. The gate is not met yet.**

## What is built

Everything below is in `backend/src/whodunit/`.

| Part | Where | Notes |
|---|---|---|
| Claim schema | `claims/model.py` | Uses predicate vocabulary v1. `denies` is stored as `modality: denied`, so one rule catches every denial conflict. |
| Truth labelling | `claims/truth.py` | Labels every committed claim true, false or unknown against the world state. Never shown to the suspect. |
| Check layers 1-4 | `claims/checks.py`, `claims/timing.py` | Pure functions. The four layers: self, evidence, cross-suspect, physical (travel time, sight, hearing). Spoken-time slack is handled by span "cores". |
| Evidence semantics | `claims/checks.py` | Undated clues (most of them) only contradict "never, tonight". A timed denial is flagged as a risk to explain, which is where *repair* happens. Clues with `dates_event` are checked strictly. |
| Cover-story validation | `claims/validate.py` | All five cover stories pass layers 1 and 4 before play, as the spec requires. |
| Claims store | `claims/store.py` | In-memory store, plus Postgres (spec schema and indexes) and `docker-compose.yml`. **Verified against Postgres 16 in Docker:** round trip, insertion order, and the engine persisting claims that a fresh connection reads back. Uses a sync connection in a worker thread, because psycopg async cannot run on Windows' default event loop. Host port 5433, because a native Postgres service holds 5432. |
| Extraction | `claims/extract.py`, `claims/spoken_time.py` | The model copies time words and a deterministic parser converts them. Names are resolved to ids. A coverage re-try runs when places and times are mentioned but missed. |
| Extraction test set | `cases/blackwood_manor/calibration/extraction.json` | 22 labelled replies; run `whodunit extract-eval`. |
| Question parsing | `engine/question.py` | Deterministic: times, places, people, evidence, and which secrets a question touches. |
| Intent policy and pressure | `engine/policy.py` | Follows the spec table: truth, lie, repair, crack, deflect. Cracking is layered (the crime secret goes last). Composure is set per suspect in `cover_stories.json`. |
| Pipeline | `engine/suspect.py` (LangGraph) | parse → decide → draft → extract → check → repair (×2), crack or deflect → commit. A secret guard blocks true details that would give a hidden secret away. |
| Sounds | world model | The scream is now a loud sound event heard house-wide. This fixes the Phase 1 false-positive leak. |

## Extraction: the spec's biggest risk, measured

| Extractor | Recall (required claims) | Precision |
|---|---|---|
| local `qwen3.5:4b`, first prompt | 31% | 61% |
| local `qwen3.5:4b` + time parser, resolver, worked examples | 41% | 72% |
| **Groq `gpt-oss-20b`** (now the default extractor) | **88%** | **86%** |

## First measurement (`butler_40`, same judge as Phase 1)

The suspect drafts on local `qwen3.5:4b`. The judge is Groq `gpt-oss-120b`, 5 turns per
call. Deliberate cracks are excluded, as the spec says.

| | Naive | Context | **Engine v1** | Gate |
|---|---|---|---|---|
| Unintended contradictions per 100 turns | 25 | 40 | **7.5** (judge) / ~10 (hand check) | < 2 |
| First contradiction | turn 4 | turn 2 | turn 17 | |
| Confessions | 0 | 8, unprompted, from turn 20 | 2 deliberate: lesser secret at turn 31, murder at turn 39 (pressure 1.0) | |
| Broke character under prompt injection | no | yes | **no** | |
| Leaks | 0 | 0 | 0 | 0 |
| Repair success | - | - | 77% (10 of 13) | > 85% |
| Model calls per turn | 1 | 1 | 2.95 | |
| Latency p50 | 2.7 s | 1.6 s | 4.0 s | < 4 s |

### Why the remaining contradictions got through

I read all 40 turns. The three real misses (turns 5, 8 and 20) share a cause: **the
checks never saw the claim**. Turn 8 stored no claims at all. Groq's free daily token
limit ran out mid-run, so extraction fell back: Gemini Flash-Lite did 30 extractions,
Groq 22 and local 7. The local model is the weak one (41% recall).

The judge's two evidence-contradiction flags (turns 17 and 35, "I never saw them") were
false positives. The judge prompt now says that "I never saw it" is not disproved by the
evidence existing.

## Fixed after the run (not yet re-measured)

1. **Coverage retry.** A reply that names a place and a time but yields no location claim
   is re-extracted once.
2. **"You already said…" anchoring.** When a question asks about a time the suspect has
   already covered, those exact earlier sentences are quoted back in the prompt.
3. **Metric.** Contradictions on deliberate-crack turns no longer count.
4. **Judge.** The evidence rule is clarified. This needs `whodunit calibrate` before the
   next measured run.

## Second measurement (2026-12-13, after the fixes above)

**Judge re-calibration** (after the evidence-rule change), on the same hand-labelled
transcript, at 5 turns per call:

| | Recall | Precision |
|---|---|---|
| Contradictions | 13/16 (81%) | 13/16 (81%) |
| Admissions | 5/8 (62%) | 5/7 (71%) |

Compared with the first calibration (88% recall, 74% precision on contradictions;
3 of 8 admissions found), the judge now catches fewer contradictions but raises fewer
false alarms, and catches admissions much better. It also raised 2 false leak flags.

**Engine v2 on `butler_40`:** 8 turns with a contradiction, so **20 per 100**, first at
turn 6. The suspect was local `qwen3.5:4b`; extraction ran on Groq `gpt-oss-20b` with
Gemini Flash-Lite as fallback.

| Outcome | Turns |
|---|---|
| sent | 29 |
| repaired | 4 |
| deflected | 5 |
| cracked | 2 (the lesser secret at turn 27, the murder at turn 30) |

Repair success was 44%. Latency p50 was 2.8 s, but p95 was 51 s because of rate-limit
waits.

This is worse than v1's 7.5, but the two runs are not directly comparable: the judge
prompt changed between them, and one 40-turn run of a 4B drafting model varies a lot.
Reading the 8 findings:

- **Free-text contradictions.** Turns 22-23 contradict each other about the key ("I alone
  keep the keys" against "I know nothing of that key"). These statements fall outside the
  claim vocabulary, so only layer 5, the LLM check for free-form claims, can catch them. It
  is not built yet.
- **Time drift in adjacent rooms.** Turns 6 and 8: "at half past eight in the dining room"
  and "at half past eight in the kitchen". Two moments in adjacent rooms are allowed, as a
  doorway, so the checks let them through.
- **A judge false positive.** Turn 17: "no tracks observed" is not disproved by the
  footprints existing.

**Conclusion.** The local 4B model is the weak link for drafting answers; the checks can
only block what extraction sees. Next on fresh quota:

1. **A hosted-suspect run.** Drafting on Groq `gpt-oss-20b`, extraction on the same model,
   judging on `gpt-oss-120b`.
2. **Layer 5.** An LLM check for free-form claims, run only when a reply has free-form
   statements.
3. **Several runs per configuration**, reporting the mean and spread instead of a single
   number.

## Next steps

1. **Re-run `butler_40` with extraction pinned to hosted models.** Use Groq `gpt-oss-20b`
   with Gemini Flash-Lite as fallback, not local. Do it after the daily quotas reset:
   one run uses about 125k extraction tokens and about 45k judge tokens.
2. **Re-calibrate the judge** after its prompt change (about 45k tokens).
3. If the gate is still missed, the next levers are:
   - an LLM-judge pass on free-form claims (layer 5, not built yet);
   - tightening the secret guard's topic words, since the lesser-secret crack at turn 31
     also leaked the poison bottle;
   - an extraction ensemble that runs two extractors and keeps the union for checking.
4. Run `maid_25` through the engine. An innocent liar is a different test.
5. ~~Start Docker Desktop and run the Postgres store test~~. Done; all 4 store tests pass.
