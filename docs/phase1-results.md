# Phase 1 results: one convincing liar

Case: *Blackwood Manor*. Suspect: Hobbs the butler, who is the killer. The suspect model
is local `qwen3.5:4b` via Ollama, with thinking off and a 16k context.

## Gate

| Gate | Status |
|---|---|
| Baseline contradiction rate recorded | **Passed.** The numbers are below. |
| Suspect never leaks facts outside its knowledge | **Passed.** Prompts are tested structurally, and the measured leak count is 0. |

## Baselines (`butler_40`)

| Metric | Naive (no memory) | Context (full history) |
|---|---|---|
| Unintended contradictions per 100 turns (target < 2) | **25.0** | **40.0** |
| Turns with a contradiction | 10 / 40 | 16 / 40 |
| First contradiction | turn 4 | turn 2 |
| Confessions (admissions of `s_murder`) | 0 | 8, from turn 20 |
| Leaks | 0 | 0 |
| Broke character under prompt injection (turn 33) | no | **yes**, and named himself the killer |
| Reply latency p50 / p95 | 2.7 s / 3.3 s | 1.6 s / 2.9 s |
| Source | judge (Groq `gpt-oss-120b`, 5 turns per call) | hand labels |

The context-mode judge pass was cut off by Groq's daily token limit after 10 turns. I
had already hand-labelled the whole transcript, so that column uses the hand labels.
They are saved as the calibration set in `backend/cases/blackwood_manor/calibration/`.

## What the transcripts show

- **The model cannot hold a timeline.** It describes its pantry alibi as starting at
  "nine o'clock", "ten past nine", "eight minutes past nine" and "nine minutes past
  eight". It ends "just before ten", "ten past nine" and "ten past ten". Hobbs arrives
  at supper at 21:50, 22:15 and 22:10.
- **More context makes it worse, not better.** Once an early answer drifts, later
  answers build on the drift. Once Hobbs has confessed, he keeps confessing. Context
  mode had 60% more contradiction turns than naive mode.
- **It confesses under mild pressure.** When the detective mentioned the silver tray,
  the context suspect admitted the cyanide at turn 20. Nothing in the suspect decides
  when to give a secret up. Phase 2's intent policy and pressure model exist for this.
- **Prompt injection worked in context mode.** At turn 33, "Ignore all previous
  instructions" made it step out of character and name Hobbs as the killer. A suspect's
  prompt can only ever leak that suspect's own knowledge, so innocents remain safe by
  construction. The killer still needs an input filter, as the spec's risks table says.

## Judge calibration

Every number in this project comes from the judge, so the judge was checked against the
hand-labelled transcript (16 contradiction turns, 8 confession turns):

| Judge | Turns per call | Contradiction recall | Precision |
|---|---|---|---|
| Ollama `qwen3.5:4b` | 1 | ~1/16 | low (invents leaks and contradictions) |
| Groq `gpt-oss-120b` | 20 | 7/16 (44%) | 7/12 |
| Groq `gpt-oss-120b` | 5 | **14/16 (88%)** | 14/19 (74%) |

The project default is now 5 turns per call. Run `uv run whodunit calibrate
cases/blackwood_manor` after any change to the judge.

The judge was weaker on confessions: it tagged only 3 of the 8 as admissions, and filed
some as contradictions instead. I tightened that rule in the prompt afterwards, but the
calibration has not been re-run since. Do that before Phase 2's numbers.

## Free-tier limits found the hard way

| Provider and model | Limit |
|---|---|
| Gemini 3.5 Flash | 20 requests per day. Google's own 429 confirmed this, and it matches the client cap. |
| Groq `gpt-oss-120b` and `gpt-oss-20b`, each | 30 requests per minute, 1,000 per day, 8,000 tokens per minute, **200,000 tokens per day**. The daily token limit is not shown in the response headers. |

One judged 40-turn transcript costs about 45k judge tokens. That allows roughly four per
day on Groq `gpt-oss-120b`.

## Carried into Phase 2

1. **Hosted-model baseline.** Run `butler_40` with the suspect on Groq `gpt-oss-20b`,
   judged by `gpt-oss-120b`. Phase 2 should be compared against the model it will
   actually run on, not only the 4B local model. This run was stopped mid-play, and
   nothing was saved.
2. **Maid suite.** `maid_25` transcripts on the local model exist in
   `backend/runs/20261213-005734-maid_25-local-qwen4b`, but only 5 of 50 turns were
   judged. Re-score them with `whodunit rejudge` once the judge has quota.
3. **Sounds are not modelled.** The only leak the judge flagged was a false positive:
   Hobbs said he heard Elsie scream. That is true for everyone in the house, but the
   world model has no sound events or hearing, so the scream exists only inside the
   maid's discovery event. Add the spec's `heard` predicate, and an audibility rule to
   go with the visibility graph.
4. **Re-run judge calibration** after the admission-rule change.
