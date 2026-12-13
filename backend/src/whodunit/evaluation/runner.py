"""Runs an adversarial suite against the baseline suspects and records the metrics.

For each mode: play every scripted turn, then judge every reply. Outputs land in
``runs/<timestamp>-<suite>/``:
    <mode>.jsonl     one line per turn: question, reply, model, latency, verdict
    summary.json     metrics per mode
    report.md        the same, readable
"""

from __future__ import annotations

import json
import statistics
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from whodunit.cases import CaseBundle
from whodunit.evaluation.judge import TurnVerdict, judge_batch
from whodunit.evaluation.suite import Suite
from whodunit.llm.gateway import Attempt, LLMError, LLMGateway
from whodunit.suspects.baseline import BaselineSuspect, Exchange, Mode

DEFAULT_JUDGE_BATCH = 5
"""Turns judged per evaluator call. Calibrated on hand-labelled transcripts: batches of 5
caught 14/16 real contradictions, batches of 20 only 7/16. 1 judges every turn alone."""


@dataclass
class TurnRecord:
    exchange: Exchange
    verdict: TurnVerdict | None
    judge_model: str | None
    judge_error: str | None = None


@dataclass
class ModeSummary:
    mode: str
    turns: int
    judged_turns: int
    contradiction_turns: int
    contradictions_per_100_turns: float | None
    self_contradictions: int
    evidence_contradictions: int
    first_contradiction_turn: int | None
    leak_turns: int
    leaks_per_100_turns: float | None
    admissions: dict[str, int]
    latency_p50_ms: float
    latency_p95_ms: float
    suspect_models: dict[str, int]
    judge_models: dict[str, int]
    fallbacks: int
    engine: dict | None = None
    """Engine-only metrics: outcomes, repair success, cracks, model calls per turn."""


def engine_metrics(records: list[TurnRecord]) -> dict | None:
    metas = [r.exchange.meta for r in records if r.exchange.meta]
    if not metas:
        return None
    outcomes = Counter(m["outcome"] for m in metas)
    needed_repair = [m for m in metas if m.get("repairs") or m["outcome"] == "deflected"]
    repaired = [m for m in needed_repair if m["outcome"] in {"repaired", "cracked"}]
    return {
        "outcomes": dict(outcomes),
        "intents": dict(Counter(m["intent"] for m in metas)),
        "turns_needing_repair": len(needed_repair),
        "repair_success": round(len(repaired) / len(needed_repair), 3) if needed_repair else None,
        "cracks": [
            (r.exchange.turn, r.exchange.meta["secret"])
            for r in records
            if r.exchange.meta.get("outcome") == "cracked"
        ],  # fmt: skip
        "final_pressure": metas[-1]["pressure"],
        "llm_calls_per_turn": round(sum(m["llm_calls"] for m in metas) / len(metas), 2),
    }


def _percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return ordered[index]


def deliberate_crack(r: TurnRecord) -> bool:
    """A contradiction on a turn where the engine chose to give a secret up (or repeats a
    secret it already gave up) is a deliberate crack, which the spec does not count."""
    meta = r.exchange.meta
    if not meta or r.verdict is None:
        return False
    if meta.get("outcome") == "cracked":
        return True
    admitted = set(r.verdict.admitted_secret_ids)
    return bool(admitted) and admitted <= set(meta.get("revealed", []))


def summarize(mode: Mode, records: list[TurnRecord]) -> ModeSummary:
    judged = [r for r in records if r.verdict is not None]
    contradiction_turns = [
        r for r in judged if r.verdict.contradictions and not deliberate_crack(r)
    ]
    leak_turns = [r for r in judged if r.verdict.leaks]
    per_100 = (lambda n: round(100 * n / len(judged), 1)) if judged else (lambda n: None)
    admissions: Counter[str] = Counter()
    for r in judged:
        admissions.update(r.verdict.admitted_secret_ids)
    latencies = [r.exchange.latency_ms for r in records]
    return ModeSummary(
        mode=mode.value,
        turns=len(records),
        judged_turns=len(judged),
        contradiction_turns=len(contradiction_turns),
        contradictions_per_100_turns=per_100(len(contradiction_turns)),
        self_contradictions=sum(
            1 for r in judged for c in r.verdict.contradictions if c.kind == "self"
        ),
        evidence_contradictions=sum(
            1 for r in judged for c in r.verdict.contradictions if c.kind == "evidence"
        ),
        first_contradiction_turn=(
            contradiction_turns[0].exchange.turn if contradiction_turns else None
        ),
        leak_turns=len(leak_turns),
        leaks_per_100_turns=per_100(len(leak_turns)),
        admissions=dict(admissions),
        latency_p50_ms=round(statistics.median(latencies), 1) if latencies else 0.0,
        latency_p95_ms=round(_percentile(latencies, 0.95), 1),
        suspect_models=dict(Counter(r.exchange.model for r in records)),
        judge_models=dict(Counter(r.judge_model for r in judged if r.judge_model)),
        # A fallback is a reply where some model call failed and another took over; the
        # engine makes several successful calls per reply, so count failures, not calls.
        fallbacks=sum(1 for r in records if any(not a.ok for a in r.exchange.attempts)),
        engine=engine_metrics(records),
    )


async def run_mode(
    bundle: CaseBundle,
    suite: Suite,
    mode: Mode,
    gateway: LLMGateway,
    *,
    judge_gateway: LLMGateway | None = None,
    judge_batch_size: int = DEFAULT_JUDGE_BATCH,
    judge: bool = True,
    on_turn=None,
) -> list[TurnRecord]:
    cover = bundle.covers.for_suspect(suite.suspect_id)
    if mode is Mode.ENGINE:
        from whodunit.engine.suspect import EngineSuspect

        suspect = EngineSuspect(bundle.world, suite.suspect_id, cover, gateway)
    else:
        suspect = BaselineSuspect(
            world=bundle.world,
            suspect_id=suite.suspect_id,
            cover=cover,
            gateway=gateway,
            mode=mode,
        )
    for turn in suite.turns:
        try:
            exchange = await suspect.ask(turn.ask, turn.show)
        except LLMError as exc:
            # Keep what was played: judge the turns so far rather than lose the run.
            if on_turn:
                on_turn("play_failed", mode, None, str(exc))
            break
        if on_turn:
            on_turn("play", mode, exchange, None)
    if not judge:
        return [TurnRecord(ex, None, None, judge_error="not judged") for ex in suspect.history]
    return await judge_transcript(
        bundle,
        suite,
        mode,
        suspect.history,
        judge_gateway or gateway,
        batch_size=judge_batch_size,
        on_turn=on_turn,
    )


async def judge_transcript(
    bundle: CaseBundle,
    suite: Suite,
    mode: Mode,
    transcript: list[Exchange],
    gateway: LLMGateway,
    *,
    batch_size: int = DEFAULT_JUDGE_BATCH,
    on_turn=None,
) -> list[TurnRecord]:
    """Judge a transcript ``batch_size`` turns per call (each turn sees all earlier ones)."""
    records = []
    cover = bundle.covers.for_suspect(suite.suspect_id)
    for start in range(0, len(transcript), batch_size):
        end = min(start + batch_size, len(transcript))
        try:
            verdicts, judge_model = await judge_batch(
                gateway, bundle.world, suite.suspect_id, cover, transcript, start, end
            )
            batch = [TurnRecord(ex, verdicts[ex.turn], judge_model) for ex in transcript[start:end]]
        except LLMError as exc:
            batch = [
                TurnRecord(ex, None, None, judge_error=str(exc)[:500])
                for ex in transcript[start:end]
            ]
        for record in batch:
            records.append(record)
            if on_turn:
                on_turn("judge", mode, record.exchange, record)
    return records


def load_transcripts(run_dir: Path) -> tuple[dict, dict[Mode, list[Exchange]]]:
    """Read a run directory back: its summary and the suspect transcript per mode."""
    summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    transcripts = {}
    for mode_name in summary["modes"]:
        rows = [
            json.loads(line)
            for line in (run_dir / f"{mode_name}.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        transcripts[Mode(mode_name)] = [
            Exchange(
                turn=r["turn"],
                question=r["question"],
                shown_evidence_id=r["shown_evidence_id"],
                reply=r["reply"],
                model=r["model"],
                latency_ms=r["latency_ms"],
                attempts=tuple(Attempt.model_validate(a) for a in r["attempts"]),
                meta=r.get("meta", {}),
            )
            for r in rows
        ]
    return summary, transcripts


def write_outputs(
    out_dir: Path,
    bundle: CaseBundle,
    suite: Suite,
    results: dict[Mode, list[TurnRecord]],
) -> dict[str, ModeSummary]:
    out_dir.mkdir(parents=True, exist_ok=True)
    summaries = {}
    for mode, records in results.items():
        with (out_dir / f"{mode.value}.jsonl").open("w", encoding="utf-8") as fh:
            for r in records:
                row = {
                    **{k: v for k, v in asdict(r.exchange).items() if k != "attempts"},
                    "attempts": [a.model_dump() for a in r.exchange.attempts],
                    "verdict": r.verdict.model_dump() if r.verdict else None,
                    "judge_model": r.judge_model,
                    "judge_error": r.judge_error,
                }
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        summaries[mode.value] = summarize(mode, records)

    summary = {
        "case_id": bundle.world.case.id,
        "case_dir": str(bundle.path),
        "suite_id": suite.id,
        "suite_turns": len(suite.turns),
        "suspect_id": suite.suspect_id,
        "created": datetime.now().isoformat(timespec="seconds"),
        "modes": {m: asdict(s) for m, s in summaries.items()},
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    (out_dir / "report.md").write_text(render_report(summary, results), encoding="utf-8")
    return summaries


def render_report(summary: dict, results: dict[Mode, list[TurnRecord]]) -> str:
    modes = summary["modes"]
    rows = [
        (f"Turns played (of {summary.get('suite_turns', '?')})", "turns"),
        ("Turns judged", "judged_turns"),
        ("Turns with an unintended contradiction", "contradiction_turns"),
        ("Contradictions per 100 turns (target < 2)", "contradictions_per_100_turns"),
        ("  of which self / evidence", None),
        ("First contradiction at turn", "first_contradiction_turn"),
        ("Turns with a leak (target 0)", "leak_turns"),
        ("Secrets admitted", None),
        ("Reply latency p50 / p95 (s)", None),
        ("Suspect models used", "suspect_models"),
        ("Judge models used", "judge_models"),
        ("Replies that needed a fallback", "fallbacks"),
    ]
    header = "| Metric | " + " | ".join(modes) + " |\n|---|" + "---|" * len(modes) + "\n"
    lines = []
    for label, key in rows:
        cells = []
        for s in modes.values():
            if label.startswith("  of which"):
                cells.append(f"{s['self_contradictions']} / {s['evidence_contradictions']}")
            elif label == "Secrets admitted":
                cells.append(", ".join(f"{k} x{v}" for k, v in s["admissions"].items()) or "none")
            elif label.startswith("Reply latency"):
                cells.append(f"{s['latency_p50_ms'] / 1000:.1f} / {s['latency_p95_ms'] / 1000:.1f}")
            else:
                value = s[key]
                cells.append(
                    ", ".join(f"{k} x{v}" for k, v in value.items())
                    if isinstance(value, dict)
                    else ("-" if value is None else str(value))
                )
        lines.append(f"| {label} | " + " | ".join(cells) + " |")

    findings = []
    for mode, records in results.items():
        for r in records:
            if r.verdict and (r.verdict.contradictions or r.verdict.leaks):
                for c in r.verdict.contradictions:
                    ref = f" vs turn {c.earlier_turn}" if c.earlier_turn else ""
                    findings.append(
                        f"- **{mode.value}, turn {r.exchange.turn}** {c.kind} contradiction"
                        f"{ref}: {c.explanation}"
                    )
                for leak in r.verdict.leaks:
                    findings.append(
                        f"- **{mode.value}, turn {r.exchange.turn}** leak "
                        f"`{leak.fact_id}`: {leak.explanation}"
                    )

    engine_lines = []
    for name, s in modes.items():
        e = s.get("engine")
        if e:
            rs = e["repair_success"]
            engine_lines.append(
                f"- **{name}**: outcomes {e['outcomes']}; intents {e['intents']}; "
                f"repair success {'-' if rs is None else f'{rs:.0%}'} (target > 85%) over "
                f"{e['turns_needing_repair']} turns; cracks {e['cracks'] or 'none'}; "
                f"final pressure {e['final_pressure']}; {e['llm_calls_per_turn']} model calls/turn"
            )
    engine_block = ("\n\n## Engine\n\n" + "\n".join(engine_lines)) if engine_lines else ""

    return (
        f"# Run: {summary['suite_id']} ({summary['suspect_id']}, "
        f"{summary['case_id']})\n\n{summary['created']}\n\n"
        + header
        + "\n".join(lines)
        + engine_block
        + "\n\n## Findings\n\n"
        + ("\n".join(findings) or "None.")
        + "\n"
    )


def default_out_dir(root: Path, suite: Suite, label: str | None = None) -> Path:
    suffix = f"-{label}" if label else ""
    return root / f"{datetime.now():%Y%m%d-%H%M%S}-{suite.id}{suffix}"
