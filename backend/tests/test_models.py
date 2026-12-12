import pytest
from pydantic import ValidationError

from whodunit.world.loader import parse_world
from whodunit.world.models import CaseStatus, EventKind


def test_world_is_frozen(manor):
    with pytest.raises(ValidationError):
        manor.case.killer_id = "maid"
    with pytest.raises(ValidationError):
        manor.events[0].location_id = "garden"
    # Collections are tuples, so they cannot be appended to either.
    assert isinstance(manor.events, tuple)
    assert isinstance(manor.events[0].participants, tuple)


def test_status_change_makes_a_new_object(manor):
    verified = manor.model_copy(
        update={"case": manor.case.model_copy(update={"status": CaseStatus.VERIFIED})}
    )
    assert manor.case.status == CaseStatus.DRAFT
    assert verified.case.status == CaseStatus.VERIFIED


def test_lookups_and_derived_views(manor):
    assert manor.killer.name == "Hobbs"
    assert manor.victim.id == "ashworth"
    assert {c.id for c in manor.suspects} == {"butler", "maid", "cook", "nephew", "doctor"}
    assert "butler" not in {c.id for c in manor.innocent_suspects}
    assert [e.id for e in manor.events_of_kind(EventKind.CRIME)] == ["e_poison"]
    assert [e.id for e in manor.events_with("ashworth")] == ["e_dinner", "e_argument", "e_nightcap"]
    assert {ev.id for ev in manor.evidence_from("e_poison")} == {"ev_decanter", "ev_pantry_key"}
    assert manor.location("study").name == "Study"


def test_unknown_id_raises_clear_key_error(manor):
    with pytest.raises(KeyError, match="unknown character id 'nobody'"):
        manor.character("nobody")


def test_unknown_fields_are_rejected(manor_data):
    manor_data["characters"][0]["favourite_colour"] = "teal"
    with pytest.raises(ValidationError, match="favourite_colour"):
        parse_world(manor_data)


@pytest.mark.parametrize("bad_id", ["Butler", "the butler", "1butler", "butler-2"])
def test_ids_must_be_snake_case(manor_data, bad_id):
    manor_data["characters"][1]["id"] = bad_id
    with pytest.raises(ValidationError):
        parse_world(manor_data)


def test_event_needs_a_participant(manor_data):
    manor_data["events"][0]["participants"] = []
    with pytest.raises(ValidationError):
        parse_world(manor_data)


def test_unknown_event_kind_is_rejected(manor_data):
    manor_data["events"][0]["kind"] = "seance"
    with pytest.raises(ValidationError):
        parse_world(manor_data)
