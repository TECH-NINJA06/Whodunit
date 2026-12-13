"""Each invariant gets a targeted mutation of the valid manor case that must trip it."""

from __future__ import annotations

import copy
import random
from collections.abc import Callable
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from conftest import _MANOR_RAW, find
from whodunit.world.invariants import Stage, check_world
from whodunit.world.loader import parse_world

Data = dict[str, Any]


def test_valid_case_has_no_violations(manor_data):
    assert check_world(parse_world(manor_data)) == []


# --- mutations ---------------------------------------------------------------------


def duplicate_event(d: Data) -> None:
    d["events"].append(copy.deepcopy(d["events"][0]))


def unknown_participant(d: Data) -> None:
    find(d["events"], "e_dinner")["participants"].append("ghost")


def killer_is_victim(d: Data) -> None:
    d["case"]["killer_id"] = "ashworth"


def self_adjacent(d: Data) -> None:
    find(d["locations"], "hall")["adjacency"].append("hall")


def duplicate_participant(d: Data) -> None:
    find(d["events"], "e_poison")["participants"].append("butler")


def witness_is_participant(d: Data) -> None:
    find(d["events"], "e_tryst")["witnesses"].append("nephew")


def event_ends_before_start(d: Data) -> None:
    find(d["events"], "e_dinner")["t_end"] = "18:30"


def secret_not_listed_by_owner(d: Data) -> None:
    find(d["characters"], "cook")["secrets"] = []


def secret_listed_by_wrong_character(d: Data) -> None:
    find(d["characters"], "maid")["secrets"].append("s_wine")


def self_relationship(d: Data) -> None:
    d["relationships"].append({"from_id": "cook", "to_id": "cook", "kind": "self"})


def too_many_suspects(d: Data) -> None:
    for i in range(4):  # 5 suspects + 4 = 9, one over the limit
        d["characters"].append(
            {"id": f"guest_{i}", "name": f"Guest {i}", "role": "guest", "secrets": [f"s_g{i}"]}
        )
        d["secrets"].append({"id": f"s_g{i}", "owner_id": f"guest_{i}", "content": "a secret"})


def innocent_without_secret(d: Data) -> None:
    find(d["characters"], "cook")["secrets"] = []
    d["secrets"] = [s for s in d["secrets"] if s["id"] != "s_wine"]


def one_way_door(d: Data) -> None:
    find(d["locations"], "library")["adjacency"] = ["study"]


def maid_in_two_places(d: Data) -> None:
    d["events"].append(
        {
            "id": "e_errand",
            "t_start": "20:50",
            "t_end": "21:00",
            "location_id": "kitchen",
            "participants": ["maid"],
            "kind": "activity",
        }
    )


def ashworth_teleports(d: Data) -> None:
    # dining_room -> library is two hops (via the hall), so it needs one 5-minute step.
    find(d["events"], "e_argument")["t_start"] = "20:31"


def unreachable_cellar(d: Data) -> None:
    d["locations"].append({"id": "cellar", "name": "Cellar"})
    d["events"].append(
        {
            "id": "e_cellar",
            "t_start": "21:30",
            "t_end": "21:40",
            "location_id": "cellar",
            "participants": ["cook"],
            "kind": "activity",
        }
    )


def witness_nowhere(d: Data) -> None:
    find(d["events"], "e_poison")["witnesses"] = ["nephew"]


def witness_behind_a_wall(d: Data) -> None:
    # The cook is in the kitchen, which looks onto the garden, not the library.
    find(d["events"], "e_argument")["witnesses"] = ["cook"]


def _add_sound(d: Data, *, loud: bool, witness: str) -> None:
    d["events"].append(
        {
            "id": "e_bang",
            "t_start": "20:50",
            "t_end": "20:50",
            "location_id": "study",
            "participants": ["butler"],
            "kind": "sound",
            "loud": loud,
            "witnesses": [witness],
        }
    )


def quiet_sound_heard_from_afar(d: Data) -> None:
    # The cook is in the kitchen, two rooms from the study: a quiet sound does not carry.
    _add_sound(d, loud=False, witness="cook")


def loud_flag_on_a_sight(d: Data) -> None:
    find(d["events"], "e_tryst")["loud"] = True


def no_crime(d: Data) -> None:
    find(d["events"], "e_poison")["kind"] = "activity"


def no_discovery(d: Data) -> None:
    find(d["events"], "e_found")["kind"] = "activity"


def killer_elsewhere(d: Data) -> None:
    d["case"]["killer_id"] = "doctor"


def traceless_crime(d: Data) -> None:
    d["evidence"] = [ev for ev in d["evidence"] if ev["derived_from_event_id"] != "e_poison"]


def body_found_too_early(d: Data) -> None:
    find(d["events"], "e_found").update(t_start="21:30", t_end="21:35")


def evidence_frames_bystander(d: Data) -> None:
    find(d["evidence"], "ev_iou")["implicates"].append("cook")


MUTATIONS: list[tuple[Callable[[Data], None], str, Stage]] = [
    (duplicate_event, "duplicate_id", Stage.TIMELINE),
    (unknown_participant, "unknown_reference", Stage.TIMELINE),
    (killer_is_victim, "killer_is_victim", Stage.CAST),
    (self_adjacent, "self_adjacent", Stage.MAP),
    (duplicate_participant, "duplicate_participant", Stage.TIMELINE),
    (witness_is_participant, "witness_is_participant", Stage.TIMELINE),
    (event_ends_before_start, "event_ends_before_start", Stage.TIMELINE),
    (secret_not_listed_by_owner, "secret_owner_mismatch", Stage.CAST),
    (secret_listed_by_wrong_character, "secret_owner_mismatch", Stage.CAST),
    (self_relationship, "self_relationship", Stage.CAST),
    (too_many_suspects, "cast_size", Stage.CAST),
    (innocent_without_secret, "innocent_without_secret", Stage.CAST),
    (one_way_door, "adjacency_not_symmetric", Stage.MAP),
    (maid_in_two_places, "double_presence", Stage.TIMELINE),
    (ashworth_teleports, "travel_too_fast", Stage.TIMELINE),
    (unreachable_cellar, "unreachable_location", Stage.TIMELINE),
    (witness_nowhere, "witness_whereabouts_unknown", Stage.TIMELINE),
    (witness_behind_a_wall, "witness_cannot_see", Stage.TIMELINE),
    (quiet_sound_heard_from_afar, "witness_cannot_hear", Stage.TIMELINE),
    (loud_flag_on_a_sight, "loud_non_sound", Stage.TIMELINE),
    (no_crime, "crime_event_count", Stage.CRIME),
    (no_discovery, "discovery_event_count", Stage.CRIME),
    (killer_elsewhere, "killer_absent_from_crime", Stage.CRIME),
    (traceless_crime, "crime_leaves_no_trace", Stage.EVIDENCE),
    (body_found_too_early, "discovery_before_crime", Stage.CRIME),
    (evidence_frames_bystander, "evidence_implicates_non_participant", Stage.EVIDENCE),
]


@pytest.mark.parametrize(
    ("mutate", "code", "stage"), MUTATIONS, ids=[m[0].__name__ for m in MUTATIONS]
)
def test_mutation_is_caught(manor_data, mutate, code, stage):
    mutate(manor_data)
    violations = check_world(parse_world(manor_data))
    matching = [v for v in violations if v.code == code]
    assert matching, f"expected {code!r}, got {[str(v) for v in violations]}"
    assert all(v.stage == stage for v in matching)


def test_loud_sound_carries_across_the_house(manor_data):
    _add_sound(manor_data, loud=True, witness="cook")
    assert check_world(parse_world(manor_data)) == []


def test_reference_errors_short_circuit_semantic_checks(manor_data):
    unknown_participant(manor_data)
    no_crime(manor_data)  # would be a semantic violation, but references are broken
    codes = {v.code for v in check_world(parse_world(manor_data))}
    assert codes == {"unknown_reference"}


def test_violations_come_back_in_stage_order(manor_data):
    evidence_frames_bystander(manor_data)
    one_way_door(manor_data)
    innocent_without_secret(manor_data)
    stages = [v.stage for v in check_world(parse_world(manor_data))]
    assert stages == sorted(stages, key=list(Stage).index)


# --- properties --------------------------------------------------------------------


@settings(max_examples=200, deadline=None)
@given(start=st.integers(0, 6 * 60), duration=st.integers(0, 90))
def test_double_presence_reported_iff_intervals_overlap(start, duration):
    """Drop the maid into the kitchen at a random time; it must clash exactly when it
    overlaps one of her other events (garden 20:45-21:15, study 22:40-22:45)."""
    data = copy.deepcopy(_MANOR_RAW)
    world_clock = parse_world(data).clock
    t_start = world_clock.to_wall(start)
    t_end = world_clock.to_wall(min(start + duration, 24 * 60 - 1))
    data["events"].append(
        {
            "id": "e_probe",
            "t_start": t_start,
            "t_end": t_end,
            "location_id": "kitchen",
            "participants": ["maid"],
            "kind": "activity",
        }
    )
    world = parse_world(data)
    probe = world.event_interval(world.event("e_probe"))
    expected = any(
        probe.overlaps(world.event_interval(world.event(eid))) for eid in ("e_tryst", "e_found")
    )
    reported = any(
        v.code == "double_presence" and "e_probe" in v.entity_ids for v in check_world(world)
    )
    assert reported == expected


@settings(max_examples=25, deadline=None)
@given(seed=st.integers(0, 10_000))
def test_result_does_not_depend_on_list_order(seed):
    base = copy.deepcopy(_MANOR_RAW)
    ashworth_teleports(base)
    witness_behind_a_wall(base)
    shuffled = copy.deepcopy(base)
    rng = random.Random(seed)
    for key in ("characters", "locations", "events", "evidence", "secrets", "relationships"):
        rng.shuffle(shuffled[key])

    def key(world_data: Data) -> set[tuple[str, tuple[str, ...]]]:
        return {(v.code, v.entity_ids) for v in check_world(parse_world(world_data))}

    assert key(base) == key(shuffled)
