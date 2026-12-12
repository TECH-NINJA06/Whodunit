from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from whodunit.world.loader import load_world
from whodunit.world.models import WorldState

BLACKWOOD_DIR = Path(__file__).parent.parent / "cases" / "blackwood_manor"
FIXTURES = Path(__file__).parent / "fixtures"
MANOR_PATH = FIXTURES / "manor_minimal.json"
_MANOR_RAW: dict[str, Any] = json.loads(MANOR_PATH.read_text(encoding="utf-8"))


@pytest.fixture
def manor_data() -> dict[str, Any]:
    """A fresh, mutable copy of the valid minimal manor case."""
    return copy.deepcopy(_MANOR_RAW)


@pytest.fixture
def manor(manor_data: dict[str, Any]) -> WorldState:
    return load_world(manor_data)


@pytest.fixture(scope="session")
def blackwood():
    from whodunit.cases import load_case_dir

    return load_case_dir(BLACKWOOD_DIR)


def find(items: list[dict[str, Any]], entity_id: str, key: str = "id") -> dict[str, Any]:
    """The dict with the given id from a list in raw case data."""
    return next(item for item in items if item[key] == entity_id)
