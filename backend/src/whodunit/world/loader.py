"""Load, validate and save world-state JSON."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from whodunit.world.invariants import Violation, check_world
from whodunit.world.models import WorldState


class InvalidWorldError(ValueError):
    """The world parsed, but breaks one or more invariants."""

    def __init__(self, violations: list[Violation]):
        self.violations = violations
        lines = "\n".join(f"  - {v}" for v in violations)
        super().__init__(f"world state breaks {len(violations)} invariant(s):\n{lines}")


def parse_world(data: dict[str, Any] | str | bytes) -> WorldState:
    """Schema validation only. Raises pydantic.ValidationError on bad shape or types."""
    if isinstance(data, str | bytes):
        return WorldState.model_validate_json(data)
    return WorldState.model_validate(data)


def load_world(source: str | Path | dict[str, Any], *, check: bool = True) -> WorldState:
    """Load a world from a JSON file path or a dict, then check every invariant.

    Raises pydantic.ValidationError for schema problems and InvalidWorldError for
    invariant violations. Pass ``check=False`` to get a parsed but unchecked world
    (useful when you want to inspect or report the violations yourself).
    """
    if isinstance(source, dict):
        world = parse_world(source)
    else:
        world = parse_world(Path(source).read_text(encoding="utf-8"))
    if check:
        violations = check_world(world)
        if violations:
            raise InvalidWorldError(violations)
    return world


def dump_world(world: WorldState) -> str:
    return json.dumps(world.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n"


def save_world(world: WorldState, path: str | Path) -> None:
    Path(path).write_text(dump_world(world), encoding="utf-8")
