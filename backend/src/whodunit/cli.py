"""Command line entry point.

whodunit validate <case.json | case dir>
whodunit models [--ping]
whodunit interrogate <case dir> --suspect butler [--mode engine|context|naive]
whodunit eval <case dir> --suite butler_40 [--modes naive,context,engine] [--turns N]
whodunit rejudge <run dir> / calibrate <case dir> / extract-eval <case dir>
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from whodunit.world.invariants import check_world
from whodunit.world.loader import load_world


def _validate(path: str) -> int:
    target = Path(path)
    if not target.exists():
        print(f"no such file or directory: {path}", file=sys.stderr)
        return 2
    try:
        if target.is_dir():
            from whodunit.cases import check_bundle, load_case_dir

            bundle = load_case_dir(target, check=False)
            world, problems = bundle.world, check_bundle(bundle)
            extra = f", {len(bundle.covers.suspects)} cover stories, {len(bundle.suites)} suites"
        else:
            world = load_world(target, check=False)
            problems, extra = [str(v) for v in check_world(world)], ""
    except ValidationError as exc:
        print(f"{path}: schema errors\n{exc}", file=sys.stderr)
        return 1

    if problems:
        print(f"{path}: {len(problems)} problem(s)")
        for p in problems:
            print(f"  - {p}")
        return 1
    print(
        f"{path}: OK - case {world.case.id!r}, {len(world.suspects)} suspects, "
        f"{len(world.locations)} locations, {len(world.events)} events, "
        f"{len(world.evidence)} evidence items{extra}"
    )
    return 0


def _models(ping: bool) -> int:
    from whodunit.config import get_settings
    from whodunit.llm.litellm_gateway import LiteLLMGateway
    from whodunit.llm.roles import Role

    settings = get_settings()
    gateway = LiteLLMGateway(settings)
    results = {}
    if ping:
        unique = sorted({m for role in Role for m in settings.chain_for(role)})

        async def ping_all():
            return {m: await gateway.ping(m) for m in unique}

        results = asyncio.run(ping_all())

    for role in Role:
        print(f"{role.value}:")
        for model in settings.chain_for(role):
            if ping:
                a = results[model]
                status = f"ok ({a.latency_ms / 1000:.1f}s)" if a.ok else a.error
            else:
                status = gateway.skip_reason(model) or "available"
            limits = gateway.quota.limits_for(model)
            if limits:
                today, _ = gateway.quota.usage(model)
                status += f"  [cap {limits.rpm}/min, {limits.rpd}/day; used today {today}]"
            print(f"  {model:40} {status}")
    return 0


def _interrogate(case_dir: str, suspect_id: str, mode: str) -> int:
    from whodunit.cases import load_case_dir
    from whodunit.llm.gateway import LLMError
    from whodunit.llm.litellm_gateway import LiteLLMGateway
    from whodunit.suspects.baseline import BaselineSuspect, Mode

    bundle = load_case_dir(case_dir)
    world = bundle.world
    cover = bundle.covers.for_suspect(suspect_id)
    if Mode(mode) is Mode.ENGINE:
        from whodunit.engine.suspect import EngineSuspect

        suspect = EngineSuspect(world, suspect_id, cover, LiteLLMGateway())
    else:
        suspect = BaselineSuspect(
            world=world,
            suspect_id=suspect_id,
            cover=cover,
            gateway=LiteLLMGateway(),
            mode=Mode(mode),
        )
    print(f"Interrogating {suspect.name} ({mode}). Commands:")
    print("  /show <evidence_id> <question>   confront with evidence")
    print("  /evidence                        list evidence ids")
    print("  /quit")
    with asyncio.Runner() as runner:  # one event loop for the whole session
        return _interrogate_loop(runner, world, suspect, LLMError)


def _interrogate_loop(runner, world, suspect, LLMError) -> int:
    while True:
        try:
            line = input("\nYou> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not line:
            continue
        if line in {"/quit", "/q", "/exit"}:
            return 0
        if line == "/evidence":
            for ev in world.evidence:
                print(f"  {ev.id:16} [{world.location(ev.location_id).name}] {ev.description}")
            continue
        evidence_id = None
        question = line
        if line.startswith("/show "):
            parts = line.split(maxsplit=2)
            if len(parts) < 3 or parts[1] not in {ev.id for ev in world.evidence}:
                print("  usage: /show <evidence_id> <question>  (see /evidence)")
                continue
            evidence_id, question = parts[1], parts[2]
        try:
            ex = runner.run(suspect.ask(question, evidence_id))
        except LLMError as exc:
            print(f"  [model error] {exc}")
            continue
        print(f"\n{suspect.name}> {ex.reply}")
        m = ex.meta
        if m:
            extra = f"; repaired x{m['repairs']}" if m["repairs"] else ""
            print(
                f"  [{m['intent']} -> {m['outcome']}{extra}; pressure {m['pressure']:.2f} "
                f"({m['mood']}); {ex.latency_ms / 1000:.1f}s]"
            )
        else:
            fallback = " via fallback" if len(ex.attempts) > 1 else ""
            print(f"  [{ex.model}{fallback}, {ex.latency_ms / 1000:.1f}s]")


def _eval(
    case_dir: str,
    suite_id: str,
    modes: str,
    turns: int | None,
    out: str,
    judge_batch: int,
    label: str | None,
    judge: bool = True,
) -> int:
    from whodunit.cases import load_case_dir
    from whodunit.evaluation.runner import default_out_dir, run_mode, write_outputs
    from whodunit.evaluation.suite import Suite
    from whodunit.llm.litellm_gateway import LiteLLMGateway
    from whodunit.suspects.baseline import Mode

    bundle = load_case_dir(case_dir)
    if suite_id not in bundle.suites:
        print(f"unknown suite {suite_id!r}; have: {', '.join(bundle.suites)}", file=sys.stderr)
        return 2
    suite = bundle.suites[suite_id]
    if turns:
        suite = Suite.model_validate({**suite.model_dump(), "turns": suite.turns[:turns]})
    gateway = LiteLLMGateway()
    progress = _progress_printer(len(suite.turns))

    async def run_all():
        results = {}
        for mode in (Mode(m.strip()) for m in modes.split(",")):
            print(f"== {mode.value} ==")
            results[mode] = await run_mode(
                bundle,
                suite,
                mode,
                gateway,
                judge_batch_size=judge_batch,
                judge=judge,
                on_turn=progress,
            )
        return results

    results = asyncio.run(run_all())
    out_dir = default_out_dir(Path(out), suite, label)
    _print_summaries(out_dir, write_outputs(out_dir, bundle, suite, results))
    return 0


def _rejudge(run_dir: str, judge_batch: int) -> int:
    """Re-score a saved run's transcripts with the current evaluator chain."""
    from whodunit.cases import load_case_dir
    from whodunit.evaluation.runner import judge_transcript, load_transcripts, write_outputs
    from whodunit.evaluation.suite import Suite
    from whodunit.llm.litellm_gateway import LiteLLMGateway

    target = Path(run_dir)
    summary, transcripts = load_transcripts(target)
    bundle = load_case_dir(summary["case_dir"])
    suite = bundle.suites[summary["suite_id"]]
    turns = summary.get("suite_turns", len(suite.turns))
    suite = Suite.model_validate({**suite.model_dump(), "turns": suite.turns[:turns]})
    gateway = LiteLLMGateway()
    progress = _progress_printer(len(suite.turns))

    async def judge_all():
        return {
            mode: await judge_transcript(
                bundle, suite, mode, ex, gateway, batch_size=judge_batch, on_turn=progress
            )
            for mode, ex in transcripts.items()
        }

    _print_summaries(target, write_outputs(target, bundle, suite, asyncio.run(judge_all())))
    return 0


def _calibrate(case_dir: str, judge_batch: int) -> int:
    """Measure the current evaluator against every hand-labelled transcript in the case."""
    from collections import Counter

    from whodunit.cases import load_case_dir
    from whodunit.evaluation.calibration import load_calibration, score_records
    from whodunit.evaluation.runner import judge_transcript
    from whodunit.llm.litellm_gateway import LiteLLMGateway

    bundle = load_case_dir(case_dir)
    label_files = sorted((bundle.path / "calibration").glob("*.labels.json"))
    if not label_files:
        print(f"no calibration sets in {bundle.path / 'calibration'}", file=sys.stderr)
        return 2
    gateway = LiteLLMGateway()
    for path in label_files:
        labels, transcript = load_calibration(path)
        suite = bundle.suites[labels.suite_id]
        records = asyncio.run(
            judge_transcript(
                bundle, suite, labels.mode, transcript, gateway, batch_size=judge_batch
            )
        )
        models = Counter(r.judge_model or "failed" for r in records)
        print(f"{path.name} (judge: {dict(models)}, batch {judge_batch})")
        for name, s in score_records(labels, records).items():
            print(f"  {name:15} {s}")
    return 0


def _extract_eval(case_dir: str, verbose: bool) -> int:
    """Score the extractor (EXTRACTOR role chain) on the case's labelled extraction set."""
    from whodunit.cases import load_case_dir
    from whodunit.config import get_settings
    from whodunit.evaluation.extraction_eval import load_set, run_set
    from whodunit.llm.litellm_gateway import LiteLLMGateway
    from whodunit.llm.roles import Role

    bundle = load_case_dir(case_dir)
    labelled = load_set(bundle.path / "calibration" / "extraction.json")
    gateway = LiteLLMGateway()
    score = asyncio.run(run_set(gateway, bundle.world, labelled))
    print(f"extractor chain: {', '.join(get_settings().chain_for(Role.EXTRACTOR))}")
    print(f"required-claim recall: {score.recall:.0%}   precision: {score.precision:.0%}")
    for predicate, (found, total) in sorted(score.by_predicate(labelled).items()):
        print(f"  {predicate:12} {found}/{total}")
    for item in score.items:
        if item.error or (verbose and (item.missed or item.wrong)):
            print(f"  [{item.item_id}] {item.error or ''}")
            for m in item.missed:
                print(f"      missed: {m}")
            for w in item.wrong:
                print(f"      wrong:  {w}")
    return 0


def _generate(count: int, seed: int | None, theme: str | None, suspects: int, out: str) -> int:
    """Generate cases with the Director and report the Phase 4 gate metric."""
    import json
    import random
    from datetime import datetime

    from whodunit.director.director import Director
    from whodunit.llm.litellm_gateway import LiteLLMGateway

    director = Director(LiteLLMGateway(), out_dir=Path(out), n_suspects=suspects)
    seeds = (
        [seed + i for i in range(count)]
        if seed is not None
        else [random.randrange(1, 10**6) for _ in range(count)]
    )

    async def run_all():
        results = []
        for s in seeds:
            print(f"== case seed {s} ==")
            r = await director.generate(seed=s, theme=theme)
            attempts = ", ".join(f"{n}:{st.attempts}" for n, st in r.stages.items())
            status = "OK" if r.ok else f"FAILED ({r.error})"
            print(f"  {status}  arc={r.arc}  {r.elapsed_s}s  attempts[{attempts}]")
            if r.case_dir:
                print(f"  wrote {r.case_dir}")
            results.append(r)
        return results

    results = asyncio.run(run_all())
    within = sum(r.within_gate for r in results)
    valid = sum(r.ok for r in results)
    print(
        f"\nvalid {valid}/{len(results)}; within two attempts per stage {within}/{len(results)}"
        f" ({100 * within / len(results):.0f}%, gate > 90%)"
    )
    report = Path("runs") / f"{datetime.now():%Y%m%d-%H%M%S}-director"
    report.mkdir(parents=True, exist_ok=True)
    (report / "report.json").write_text(
        json.dumps([r.to_json() for r in results], indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"report: {report / 'report.json'}")
    return 0 if valid == len(results) else 1


def _verify(
    case_dirs: list[str],
    runs: int,
    profile: str,
    difficulty: str | None,
    rounds: int,
    proof_only: bool,
    write: bool,
) -> int:
    """Verify cases (Phase 5): the solvability proof, then simulated detectives."""
    from whodunit.cases import load_case_dir
    from whodunit.config import get_settings
    from whodunit.verifier.proof import prove
    from whodunit.verifier.verify import local_settings, verify
    from whodunit.world.models import Difficulty

    bundles = [load_case_dir(d) for d in case_dirs]
    if proof_only:
        for b in bundles:
            p = prove(b.world, b.covers)
            verdict = "solvable" if p.solvable else "NOT solvable"
            print(f"{b.path}: {verdict}{' (fragile)' if p.fragile else ''}")
            print(f"  paths to the killer: {', '.join(f.id for f in p.identifying_paths)}")
            print(f"  method: {', '.join(f.id for f in p.method_facts)}")
            print(f"  motive: {', '.join(f.id for f in p.motive_facts)}")
            print(f"  cheapest solution: {p.cheapest_solution} actions")
            for problem in p.problems:
                print(f"  problem: {problem}")
        return 0 if all(prove(b.world, b.covers).solvable for b in bundles) else 1

    from whodunit.llm.litellm_gateway import LiteLLMGateway

    settings = get_settings()
    if profile == "local":
        settings = local_settings(settings)
    gateway = LiteLLMGateway(settings)
    level = Difficulty(difficulty) if difficulty else None

    def progress(kind, data):
        if kind == "proof":
            print(f"  proof: {'solvable' if data['solvable'] else 'NOT solvable'}")
        elif kind == "run":
            mark = "solved" if data["solved"] else "missed"
            print(
                f"  round {data['round']} run {data['run']}/{data['of']} "
                f"{data['profile']:<15} {mark}  {data['actions']} actions  "
                f"({data['calls']} calls so far)"
            )
        elif kind == "revise":
            print(f"  {data['outcome']}: killer composure -> {data['composure']}")

    async def run_all():
        results = []
        for b in bundles:
            print(f"== {b.path} ==")
            v = await verify(
                b, gateway, runs=runs, difficulty=level, max_rounds=rounds, write=write,
                on_progress=progress,
            )  # fmt: skip
            cost = v.meter.to_dict()
            print(
                f"  {'VERIFIED' if v.accepted else 'REJECTED'}: {v.reason}\n"
                f"  cost: {cost['calls']} calls ({cost['hosted_calls']} hosted), "
                f"{cost['seconds']}s"
            )
            results.append(v)
        return results

    results = asyncio.run(run_all())
    print(f"\nverified {sum(v.accepted for v in results)}/{len(results)}")
    return 0 if all(v.accepted for v in results) else 1


def _arena(
    case_dir: str,
    profiles: str,
    detective_model: str | None,
    suspect_model: str | None,
    games: int,
    difficulty: str,
) -> int:
    """Agent-vs-agent matches (Phase 6); results to runs/<time>-arena/runs.json."""
    import json
    from datetime import datetime

    from whodunit.arena import Matchup, allowed_models, leaderboard, matchup_settings, play_matchup
    from whodunit.cases import load_case_dir
    from whodunit.config import get_settings
    from whodunit.llm.litellm_gateway import LiteLLMGateway
    from whodunit.verifier.detective import Profile
    from whodunit.world.models import Difficulty

    settings = get_settings()
    for model in (detective_model, suspect_model):
        if model and model not in allowed_models(settings):
            print(f"{model!r} is not in any configured chain; see `whodunit models`")
            return 2
    bundle = load_case_dir(case_dir)
    chosen = [Profile(p.strip()) for p in profiles.split(",") if p.strip()]

    async def run_all():
        records = []
        for profile in chosen:
            m = Matchup(
                case_id=bundle.world.case.id,
                difficulty=Difficulty(difficulty),
                profile=profile,
                detective_model=detective_model,
                suspect_model=suspect_model,
            )
            gateway = LiteLLMGateway(matchup_settings(settings, m))
            for i in range(games):
                record, _ = await play_matchup(bundle, gateway, m)
                records.append(record)
                print(
                    f"{profile.value:<15} game {i + 1}/{games}: "
                    f"{'SOLVED' if record['solved'] else 'missed'} score {record['score']:>3}  "
                    f"{record['actions_used']}/{record['budget']} actions  "
                    f"{record['cost']['calls']} calls {record['cost']['seconds']}s"
                )
        return records

    records = asyncio.run(run_all())
    print()
    for row in leaderboard(records):
        print(
            f"{row['detective_model']} ({row['profile']}) vs {row['suspect_model']}: "
            f"solved {row['solve_rate']:.0%} of {row['runs']}, mean score {row['mean_score']}"
        )
    out = Path("runs") / f"{datetime.now():%Y%m%d-%H%M%S}-arena"
    out.mkdir(parents=True, exist_ok=True)
    (out / "runs.json").write_text(json.dumps(records, indent=2) + "\n", encoding="utf-8")
    print(f"runs: {out / 'runs.json'}")
    return 0


def _serve(host: str, port: int, reload: bool) -> int:
    import uvicorn

    uvicorn.run("whodunit.server.app:create_app", factory=True, host=host, port=port, reload=reload)
    return 0


def _progress_printer(total: int):
    def progress(phase, mode, exchange, record):
        if phase == "play":
            m = exchange.meta
            note = f" {m['intent']}->{m['outcome']}" if m else ""
            print(f"  [{mode.value}] play  {exchange.turn:>2}/{total} ({exchange.model}){note}")
            return
        if phase == "play_failed":
            print(f"  [{mode.value}] play stopped early, judging what was played: {record}")
            return
        v = record.verdict
        found = (
            [
                f"{n} {label}"
                for n, label in (
                    (len(v.contradictions), "contradiction(s)"),
                    (len(v.leaks), "leak(s)"),
                    (len(v.admitted_secret_ids), "admission(s)"),
                )
                if n
            ]
            if v
            else ["judge failed"]
        )
        print(f"  [{mode.value}] judge {exchange.turn:>2}/{total} {', '.join(found) or 'clean'}")

    return progress


def _print_summaries(out_dir: Path, summaries) -> None:
    print(f"\nWrote {out_dir}")
    for name, s in summaries.items():
        print(
            f"  {name:8} contradictions/100 turns: {s.contradictions_per_100_turns}  "
            f"leak turns: {s.leak_turns}  first contradiction: turn {s.first_contradiction_turn}  "
            f"judged {s.judged_turns}/{s.turns}  p50 {s.latency_p50_ms / 1000:.1f}s"
        )


def main(argv: Sequence[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

    parser = argparse.ArgumentParser(prog="whodunit")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("validate", help="check a case file or case directory")
    p.add_argument("path")

    p = sub.add_parser("models", help="show each role's model chain and availability")
    p.add_argument("--ping", action="store_true", help="send a tiny prompt to every model")

    p = sub.add_parser("interrogate", help="question one suspect interactively")
    p.add_argument("case_dir")
    p.add_argument("--suspect", required=True)
    p.add_argument("--mode", choices=["engine", "context", "naive"], default="engine")

    p = sub.add_parser("eval", help="run an adversarial suite against the baselines")
    p.add_argument("case_dir")
    p.add_argument("--suite", required=True)
    p.add_argument("--modes", default="naive,context")
    p.add_argument("--turns", type=int, default=None, help="only the first N turns")
    p.add_argument("--out", default="runs")
    p.add_argument("--label", default=None, help="suffix for the run directory name")
    p.add_argument("--judge-batch", type=int, default=5, help="turns judged per call")
    p.add_argument("--no-judge", action="store_true", help="play only; judge later with rejudge")

    p = sub.add_parser("rejudge", help="re-score a saved run with the current evaluator chain")
    p.add_argument("run_dir")
    p.add_argument("--judge-batch", type=int, default=5, help="turns judged per call")

    p = sub.add_parser("calibrate", help="score the judge against hand-labelled transcripts")
    p.add_argument("case_dir")
    p.add_argument("--judge-batch", type=int, default=5, help="turns judged per call")

    p = sub.add_parser("generate", help="generate cases with the Director (Phase 4)")
    p.add_argument("--count", type=int, default=1)
    p.add_argument("--seed", type=int, default=None, help="first seed (then +1 per case)")
    p.add_argument("--theme", default=None, help="e.g. 'a snowbound ski lodge, 1950s'")
    p.add_argument("--suspects", type=int, default=5)
    p.add_argument("--out", default="cases/generated")

    p = sub.add_parser("verify", help="verify cases with simulated detectives (Phase 5)")
    p.add_argument("case_dirs", nargs="+")
    p.add_argument("--runs", type=int, default=8, help="detectives per round")
    p.add_argument(
        "--profile",
        choices=["local", "default"],
        default="local",
        help="local: every role on Ollama (free); default: the configured chains",
    )
    p.add_argument("--difficulty", choices=["easy", "normal", "hard"], default=None)
    p.add_argument("--rounds", type=int, default=2, help="revision rounds after the first")
    p.add_argument("--proof-only", action="store_true", help="only the symbolic proof")
    p.add_argument("--no-write", action="store_true", help="do not update the case")

    p = sub.add_parser("arena", help="agent-vs-agent: detective agents play a case (Phase 6)")
    p.add_argument("case_dir")
    p.add_argument("--profiles", default="methodical", help="comma-separated strategies")
    p.add_argument("--detective-model", default=None, help="default: the local model")
    p.add_argument("--suspect-model", default=None, help="default: the local model")
    p.add_argument("--games", type=int, default=1, help="games per strategy")
    p.add_argument("--difficulty", choices=["easy", "normal", "hard"], default="normal")

    p = sub.add_parser("serve", help="run the game server (REST + WebSocket)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--reload", action="store_true")

    p = sub.add_parser("extract-eval", help="score claim extraction on the labelled set")
    p.add_argument("case_dir")
    p.add_argument("-v", "--verbose", action="store_true", help="list every miss")

    args = parser.parse_args(argv)
    if args.command == "validate":
        return _validate(args.path)
    if args.command == "models":
        return _models(args.ping)
    if args.command == "interrogate":
        return _interrogate(args.case_dir, args.suspect, args.mode)
    if args.command == "eval":
        return _eval(
            args.case_dir,
            args.suite,
            args.modes,
            args.turns,
            args.out,
            args.judge_batch,
            args.label,
            judge=not args.no_judge,
        )
    if args.command == "rejudge":
        return _rejudge(args.run_dir, args.judge_batch)
    if args.command == "calibrate":
        return _calibrate(args.case_dir, args.judge_batch)
    if args.command == "extract-eval":
        return _extract_eval(args.case_dir, args.verbose)
    if args.command == "serve":
        return _serve(args.host, args.port, args.reload)
    if args.command == "arena":
        return _arena(
            args.case_dir,
            args.profiles,
            args.detective_model,
            args.suspect_model,
            args.games,
            args.difficulty,
        )
    if args.command == "verify":
        return _verify(
            args.case_dirs,
            args.runs,
            args.profile,
            args.difficulty,
            args.rounds,
            args.proof_only,
            write=not args.no_write,
        )
    if args.command == "generate":
        return _generate(args.count, args.seed, args.theme, args.suspects, args.out)
    return 2  # pragma: no cover


if __name__ == "__main__":
    raise SystemExit(main())
