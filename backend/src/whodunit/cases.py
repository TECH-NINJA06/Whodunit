"""A case directory bundles the world state with everything authored around it:

cases/<name>/case.json            world state (required)
cases/<name>/cover_stories.json   one cover story per suspect
cases/<name>/suites/*.json        adversarial interrogation suites
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from whodunit.evaluation.suite import Suite, check_suite
from whodunit.suspects.cover import CoverStories, check_cover_stories
from whodunit.world.invariants import check_world
from whodunit.world.loader import load_world
from whodunit.world.models import WorldState


@dataclass(frozen=True)
class CaseBundle:
    path: Path
    world: WorldState
    covers: CoverStories
    suites: dict[str, Suite] = field(default_factory=dict)


def load_case_dir(path: str | Path, *, check: bool = True) -> CaseBundle:
    root = Path(path)
    world = load_world(root / "case.json", check=check)
    covers = CoverStories.model_validate_json(
        (root / "cover_stories.json").read_text(encoding="utf-8")
    )
    suites = {}
    for suite_path in sorted((root / "suites").glob("*.json")):
        suite = Suite.model_validate_json(suite_path.read_text(encoding="utf-8"))
        suites[suite.id] = suite
    return CaseBundle(path=root, world=world, covers=covers, suites=suites)


def check_bundle(bundle: CaseBundle) -> list[str]:
    problems = [str(v) for v in check_world(bundle.world)]
    problems += check_cover_stories(bundle.world, bundle.covers)
    for suite in bundle.suites.values():
        problems += check_suite(bundle.world, suite)
    return problems
