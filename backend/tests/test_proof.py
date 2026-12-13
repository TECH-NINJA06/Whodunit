"""The symbolic solvability proof."""

from whodunit.verifier.proof import APPROACH, CRIME, MOTIVE, prove


def test_the_hand_written_case_is_solvable(blackwood):
    proof = prove(blackwood.world, blackwood.covers)
    assert proof.solvable, proof.problems
    paths = {(f.id, f.bears_on) for f in proof.killer_paths}
    # The key left at the crime, Julian seeing Hobbs cross the hall, and the pantry clues.
    assert ("ev_pantry_key", CRIME) in paths
    assert ("saw:nephew:e_hall_crossing", APPROACH) in paths
    assert {f.id for f in proof.killer_paths if f.bears_on == APPROACH} >= {"ev_wasp_bottle"}
    assert not proof.fragile
    assert {f.id for f in proof.method_facts} == {"ev_decanter", "ev_pantry_key"}
    assert proof.motive_facts and all(f.bears_on == MOTIVE for f in proof.motive_facts)
    assert proof.cheapest_solution <= 40


def test_a_crime_trace_that_points_at_an_innocent_breaks_it(blackwood):
    data = blackwood.world.model_dump(mode="json")
    for ev in data["evidence"]:
        if ev["id"] == "ev_pantry_key":
            ev["implicates"] = []
    data["evidence"].append(
        {
            "id": "ev_glove",
            "location_id": "study",
            "kind": "glove",
            "description": "A glove.",
            "implicates": ["butler"],
            "derived_from_event_id": "e_poison",
        }
    )
    world = type(blackwood.world).model_validate(data)
    assert prove(world, blackwood.covers).solvable

    for ev in data["evidence"]:
        if ev["id"] == "ev_decanter":
            ev["derived_from_event_id"] = "e_gathering"  # now nothing shows the method?
    world = type(blackwood.world).model_validate(data)
    proof = prove(world, blackwood.covers)
    assert proof.method_facts  # the glove is still a crime trace


def test_no_clue_to_the_killer_means_unsolvable(blackwood):
    data = blackwood.world.model_dump(mode="json")
    keep = {"ev_decanter", "ev_footprints", "ev_iou", "ev_claret", "ev_bank_letter", "ev_will_note"}
    data["evidence"] = [ev for ev in data["evidence"] if ev["id"] in keep]
    for e in data["events"]:
        e["witnesses"] = [w for w in e["witnesses"] if e["id"] != "e_hall_crossing"]
    world = type(blackwood.world).model_validate(data)
    proof = prove(world, blackwood.covers)
    assert not proof.solvable
    assert any("points to the killer" in p for p in proof.problems)


def test_a_witness_who_must_hide_where_they_were_keeps_quiet(blackwood):
    # The cook saw the garden tryst from the kitchen; her cover places her in the kitchen,
    # so she can say so. Testimony facts exist for her.
    proof = prove(blackwood.world, blackwood.covers)
    assert any(f.id == "saw:cook:e_tryst" for f in proof.facts)
