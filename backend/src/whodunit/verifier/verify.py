"""The Verifier (spec Phase 5): prove a case solvable, play it with simulated detectives,
check the solve rate against the difficulty band, and revise until it fits.

Order of work, cheapest first:
  1. the symbolic proof (pure code): an unsolvable case, or one with a single clue path to
     the killer, is rejected without any model call;
  2. detective runs, stopped early once the case is certain to miss the band;
  3. a broken check on what was played: a contradiction hint raised against a claim that
     is true means the case misleads honest play (the evidence or the truth labels are
     wrong), and the case is rejected;
  4. revision: too hard lowers the killer's composure (they crack sooner under pressure),
     too easy raises it; up to ``max_rounds`` revisions, then verified or rejected.

Writes ``verification.json`` into the case directory and, when accepted, sets the case
status to ``verified`` (with the revised composure saved to ``cover_stories.json``).
"""

from __future__ import annotations

import json
import statistics
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from whodunit.cases import CaseBundle
from whodunit.claims.model import Claim
from whodunit.claims.store import InMemoryClaimStore
from whodunit.config import LOCAL, Settings
from whodunit.llm.gateway import LLMGateway
from whodunit.llm.metering import Meter, MeteredGateway
from whodunit.suspects.cover import CoverStories
from whodunit.verifier.detective import PROFILES, Detective, DetectiveRun
from whodunit.verifier.proof import Proof, prove
from whodunit.world.models import Difficulty

BANDS: dict[Difficulty, tuple[float, float]] = {
    Difficulty.EASY: (0.5, 0.9),
    Difficulty.NORMAL: (0.25, 0.75),
    Difficulty.HARD: (0.15, 0.5),
}
"""Per-case solve-rate bands. Wider than the spec's population target (Normal 40-60%)
because 8 detectives give a coarse estimate per case; the gate is measured over the pool."""

MIN_MEDIAN_EFFORT = 0.4
"""Winners must have spent at least this share of the budget (median): a case solved in a
handful of actions is too easy whatever the rate."""

COMPOSURE_STEP_DOWN = 0.2
COMPOSURE_STEP_UP = 0.15
COMPOSURE_RANGE = (0.15, 0.95)

TOO_HARD, TOO_EASY, IN_BAND = "too_hard", "too_easy", "in_band"


def local_settings(settings: Settings) -> Settings:
    """Every role a verification uses on the local model: free and unlimited. One
    verification is about a thousand calls, far past the free hosted quotas (Groq's
    200k tokens a day alone covers about a hundred extractions)."""
    return settings.model_copy(
        update={"models_suspect": LOCAL, "models_extractor": LOCAL, "models_detective": LOCAL}
    )


@dataclass
class Round:
    composure: float
    runs: list[DetectiveRun] = field(default_factory=list)
    outcome: str = ""
    stopped_early: bool = False
    false_hints: list[dict[str, str]] = field(default_factory=list)
    clue_paths: list[list[str]] = field(default_factory=list)

    @property
    def solve_rate(self) -> float:
        return sum(r.solved for r in self.runs) / len(self.runs) if self.runs else 0.0

    @property
    def full_solve_rate(self) -> float:
        return sum(r.full_solve for r in self.runs) / len(self.runs) if self.runs else 0.0

    @property
    def median_winner_effort(self) -> float | None:
        won = [r.actions_used / r.budget for r in self.runs if r.solved]
        return statistics.median(won) if won else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "killer_composure": self.composure,
            "outcome": self.outcome,
            "stopped_early": self.stopped_early,
            "runs_played": len(self.runs),
            "solve_rate": round(self.solve_rate, 3),
            "full_solve_rate": round(self.full_solve_rate, 3),
            "median_winner_effort": self.median_winner_effort,
            "clue_paths": self.clue_paths,
            "false_hints": self.false_hints,
            "runs": [r.to_dict() for r in self.runs],
        }


@dataclass
class Verification:
    case_id: str
    difficulty: Difficulty
    band: tuple[float, float]
    proof: Proof
    accepted: bool = False
    reason: str = ""
    rounds: list[Round] = field(default_factory=list)
    meter: Meter = field(default_factory=Meter)
    covers: CoverStories | None = None
    """The cover stories of the accepted round (with any revised composure)."""

    @property
    def final(self) -> Round | None:
        return self.rounds[-1] if self.rounds else None

    def to_dict(self) -> dict[str, Any]:
        p = self.proof
        return {
            "case_id": self.case_id,
            "difficulty": self.difficulty.value,
            "band": list(self.band),
            "accepted": self.accepted,
            "reason": self.reason,
            "proof": {
                "solvable": p.solvable,
                "problems": p.problems,
                "killer_paths": [f.id for f in p.killer_paths],
                "method_facts": [f.id for f in p.method_facts],
                "motive_facts": [f.id for f in p.motive_facts],
                "identifying_paths": [f.id for f in p.identifying_paths],
                "fragile": p.fragile,
                "cheapest_solution": p.cheapest_solution,
            },
            "rounds": [r.to_dict() for r in self.rounds],
            "cost": self.meter.to_dict(),
        }


Progress = Callable[[str, dict[str, Any]], None]


def band_outcome(solved: int, played: int, total: int, band: tuple[float, float]) -> str | None:
    """The band verdict once it can no longer change, else None (keep playing)."""
    low, high = band
    remaining = total - played
    if solved / total > high:
        return TOO_EASY
    if (solved + remaining) / total < low:
        return TOO_HARD
    if solved / total >= low and (solved + remaining) / total <= high:
        return IN_BAND
    return None


def killer_composure(covers: CoverStories, killer_id: str) -> float:
    return covers.for_suspect(killer_id).composure


def with_composure(covers: CoverStories, suspect_id: str, value: float) -> CoverStories:
    data = covers.model_dump(mode="json")
    data["suspects"][suspect_id]["composure"] = round(value, 3)
    return CoverStories.model_validate(data)


async def verify(
    bundle: CaseBundle,
    gateway: LLMGateway,
    *,
    runs: int = 8,
    difficulty: Difficulty | None = None,
    max_rounds: int = 2,
    early_stop: bool = True,
    write: bool = True,
    on_progress: Progress | None = None,
) -> Verification:
    world = bundle.world
    difficulty = difficulty or world.case.difficulty
    band = BANDS[difficulty]
    metered = MeteredGateway(gateway)
    progress = on_progress or (lambda _kind, _data: None)
    proof = prove(world, bundle.covers)
    v = Verification(world.case.id, difficulty, band, proof, meter=metered.meter)
    progress("proof", {"solvable": proof.solvable, "problems": proof.problems})

    if not proof.solvable:
        v.reason = "not solvable: " + "; ".join(proof.problems)
        return _finish(v, bundle, write)
    if proof.fragile:
        v.reason = "fragile: only one clue path leads to the killer"
        return _finish(v, bundle, write)

    killer = world.case.killer_id
    covers = bundle.covers
    for round_no in range(max_rounds + 1):
        rnd = Round(composure=killer_composure(covers, killer))
        v.rounds.append(rnd)
        current = replace(bundle, covers=covers)
        store = InMemoryClaimStore()
        for i in range(runs):
            profile = PROFILES[i % len(PROFILES)]
            detective = Detective(
                current,
                metered,
                profile,
                difficulty=difficulty,
                store=store,
                session_id=f"v{round_no}-{i}-{profile.value}",
            )
            run = await detective.play()
            rnd.runs.append(run)
            solved = sum(r.solved for r in rnd.runs)
            progress(
                "run",
                {
                    "round": round_no,
                    "run": i + 1,
                    "of": runs,
                    "profile": profile.value,
                    "solved": run.solved,
                    "actions": run.actions_used,
                    "calls": metered.meter.total_calls,
                },
            )
            decided = band_outcome(solved, i + 1, runs, band)
            # Stop early only when the case is out of band: an in-band case plays every
            # run, because the extra wins are what show distinct clue paths.
            if early_stop and decided in {TOO_HARD, TOO_EASY} and i + 1 < runs:
                rnd.stopped_early = True
                break
        rnd.outcome = (
            band_outcome(sum(r.solved for r in rnd.runs), len(rnd.runs), len(rnd.runs), band)
            or IN_BAND
        )
        claims = await _claims_by_id(store, rnd.runs)
        rnd.false_hints = _false_hints(rnd.runs, claims)
        rnd.clue_paths = _clue_paths(rnd.runs, claims, proof, killer)
        progress("round", rnd.to_dict() | {"runs": len(rnd.runs)})

        if rnd.false_hints:
            v.reason = "broken: true statements were flagged as contradictions"
            return _finish(v, bundle, write)
        effort = rnd.median_winner_effort
        if rnd.outcome == IN_BAND and effort is not None and effort < MIN_MEDIAN_EFFORT:
            rnd.outcome = TOO_EASY
        if rnd.outcome == IN_BAND:
            v.accepted = True
            v.covers = covers
            distinct = len(rnd.clue_paths)
            v.reason = (
                f"solve rate {rnd.solve_rate:.0%} within {band[0]:.0%}-{band[1]:.0%}, "
                f"{distinct} distinct winning clue path{'s' if distinct != 1 else ''}"
            )
            return _finish(v, bundle, write)
        if round_no == max_rounds:
            break
        revised = _revise(covers, killer, rnd.outcome)
        if revised is None:
            break
        covers = revised
        progress("revise", {"outcome": rnd.outcome, "composure": killer_composure(covers, killer)})

    last = v.final
    v.reason = (
        f"{last.outcome.replace('_', ' ')} after {len(v.rounds)} round(s): "
        f"solve rate {last.solve_rate:.0%}, band {band[0]:.0%}-{band[1]:.0%}"
    )
    return _finish(v, bundle, write)


def _revise(covers: CoverStories, killer: str, outcome: str) -> CoverStories | None:
    lo, hi = COMPOSURE_RANGE
    now = killer_composure(covers, killer)
    target = now - COMPOSURE_STEP_DOWN if outcome == TOO_HARD else now + COMPOSURE_STEP_UP
    target = min(max(target, lo), hi)
    if abs(target - now) < 1e-6:
        return None  # nothing left to turn
    return with_composure(covers, killer, target)


async def _claims_by_id(store: InMemoryClaimStore, runs: list[DetectiveRun]) -> dict[str, Claim]:
    out: dict[str, Claim] = {}
    for r in runs:
        for c in await store.session_claims(r.session_id):
            out[c.claim_id] = c
    return out


def _false_hints(runs: list[DetectiveRun], claims: dict[str, Claim]) -> list[dict[str, str]]:
    """Hints that flag a true claim: against evidence, or against another true claim."""
    out = []
    for r in runs:
        for h in r.hints:
            a = claims.get(h["claim_id"])
            if a is None or a.truth_value is not True:
                continue
            b = claims.get(h["conflicts_with"])
            if b is None or b.truth_value is True:  # evidence (b is None), or a true claim
                out.append({"session": r.session_id, **h})
    return out


def _clue_paths(
    runs: list[DetectiveRun], claims: dict[str, Claim], proof: Proof, killer: str
) -> list[list[str]]:
    """Distinct sets of killer-pointing clues the winners cited.

    An evidence id counts when the proof lists it as a path to the killer; a statement
    counts as testimony about the killer (another suspect places them) or as a caught lie
    (the killer's own false statement)."""
    killer_evidence = {f.id for f in proof.killer_paths if f.source == "evidence"}
    paths: list[list[str]] = []
    for r in runs:
        if not r.solved:
            continue
        key = set()
        for clue in r.key_clues:
            if clue in killer_evidence:
                key.add(clue)
            elif clue in claims:
                c = claims[clue]
                if c.speaker_id != killer and c.subject_id == killer:
                    key.add(f"testimony:{c.speaker_id}")
                elif c.speaker_id == killer and c.truth_value is False:
                    key.add(f"lie:{killer}")
        path = sorted(key)
        if path and path not in paths:
            paths.append(path)
    return paths


def _finish(v: Verification, bundle: CaseBundle, write: bool) -> Verification:
    if write:
        write_verification(v, bundle.path)
    return v


def write_verification(v: Verification, case_dir: Path) -> None:
    (case_dir / "verification.json").write_text(json.dumps(v.to_dict(), indent=2), encoding="utf-8")
    if not v.accepted:
        return
    if v.covers is not None:
        (case_dir / "cover_stories.json").write_text(
            v.covers.model_dump_json(indent=2), encoding="utf-8"
        )
    case_path = case_dir / "case.json"
    data = json.loads(case_path.read_text(encoding="utf-8"))
    data["case"]["status"] = "verified"
    case_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
