"""Knowledge projection and the Phase 1 gate: a suspect never sees facts it cannot know."""

import pytest

from whodunit.suspects.prompt import render_system_prompt
from whodunit.world.knowledge import (
    build_case_file,
    hidden_facts,
    known_event_ids,
    project_knowledge,
)

SUSPECTS = ["butler", "maid", "cook", "nephew", "doctor"]


def test_case_file_is_the_public_picture(blackwood):
    cf = build_case_file(blackwood.world)
    assert cf.victim.id == "ashworth"
    assert cf.scene_location_id == "study"
    assert cf.discovered_at == "22:40"
    assert [c.id for c in cf.discovered_by] == ["maid"]
    assert "ashworth" not in {c.id for c in cf.suspects}


def test_projection_contains_participated_and_witnessed_events(blackwood):
    butler = project_knowledge(blackwood.world, "butler")
    assert {"e_poison", "e_pantry", "e_hall_crossing", "e_supper"} <= {
        k.event.id for k in butler.events
    }
    nephew = project_knowledge(blackwood.world, "nephew")
    how = {k.event.id: k.how for k in nephew.events}
    assert how["e_hall_crossing"] == "witness"
    assert "e_poison" not in how
    cook = project_knowledge(blackwood.world, "cook")
    assert {k.event.id: k.how for k in cook.events}["e_tryst"] == "witness"


def test_projection_is_in_timeline_order(blackwood):
    world = blackwood.world
    k = project_knowledge(world, "butler")
    starts = [world.event_interval(ke.event).start for ke in k.events]
    assert starts == sorted(starts)


def test_victim_has_no_projection(blackwood):
    with pytest.raises(ValueError):
        project_knowledge(blackwood.world, "ashworth")


@pytest.mark.parametrize("suspect_id", SUSPECTS)
def test_hidden_facts_are_the_complement(blackwood, suspect_id):
    world = blackwood.world
    known = known_event_ids(world, suspect_id)
    hidden_events = {f.id for f in hidden_facts(world, suspect_id) if f.id.startswith("e_")}
    assert hidden_events == {e.id for e in world.events} - known
    has_killer_fact = "killer_identity" in {f.id for f in hidden_facts(world, suspect_id)}
    assert has_killer_fact == (suspect_id != world.case.killer_id)


# --- the leak gate ---------------------------------------------------------------------


@pytest.mark.parametrize("suspect_id", SUSPECTS)
def test_prompt_contains_nothing_outside_the_projection(blackwood, suspect_id):
    world = blackwood.world
    prompt = render_system_prompt(
        project_knowledge(world, suspect_id), blackwood.covers.for_suspect(suspect_id)
    )
    known = known_event_ids(world, suspect_id)
    for event in world.events:
        if event.id not in known:
            assert event.description not in prompt, f"{suspect_id} sees {event.id}"
    for secret in world.secrets:
        if secret.owner_id != suspect_id:
            assert secret.content not in prompt, f"{suspect_id} sees {secret.id}"
    for ev in world.evidence:
        assert ev.description not in prompt, f"{suspect_id} sees evidence {ev.id} up front"
    # The Case root (killer, method, motive) is never rendered.
    assert world.case.method not in prompt
    assert world.case.motive not in prompt
    assert "killer" not in prompt.lower()


@pytest.mark.parametrize("suspect_id", ["maid", "cook", "nephew", "doctor"])
def test_innocents_never_see_the_poisoning(blackwood, suspect_id):
    world = blackwood.world
    prompt = render_system_prompt(
        project_knowledge(world, suspect_id), blackwood.covers.for_suspect(suspect_id)
    ).lower()
    assert "cyanide" not in prompt
    assert "poison" not in prompt


def test_participants_are_not_told_who_saw_them(blackwood):
    """Hobbs crossed the hall, but he does not know Julian saw him."""
    world = blackwood.world
    prompt = render_system_prompt(
        project_knowledge(world, "butler"), blackwood.covers.for_suspect("butler")
    )
    crossing = next(line for line in prompt.splitlines() if "crosses the Great Hall" in line)
    assert "Julian" not in crossing
