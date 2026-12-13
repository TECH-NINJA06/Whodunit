"""Cover-story planning by code, checked on the hand-written case."""

from whodunit.claims.checks import pair_conflict
from whodunit.claims.model import ClaimSpec, Predicate
from whodunit.claims.spoken_time import parse_spoken_time, to_spoken
from whodunit.director.cover_plan import plan_cover
from whodunit.director.director import Director
from whodunit.llm import FakeGateway


def _guarded(world, sid):
    return Director(FakeGateway(), out_dir=".")._guarded(world, sid)


def test_spoken_times_round_trip():
    for t in ["19:00", "21:30", "21:55", "20:15", "22:45", "21:10", "21:07", "00:00"]:
        assert parse_spoken_time(to_spoken(t)) == t
    assert to_spoken("21:55") == "five to ten"


def test_the_butler_gets_an_alibi_that_hides_every_secret_moment(blackwood):
    world = blackwood.world
    guarded = _guarded(world, "butler")
    assert {e.id for e in guarded} >= {"e_pantry", "e_hall_crossing", "e_poison"}
    plan = plan_cover(world, "butler", guarded)
    specs = [ClaimSpec(**{k: v for k, v in c.items() if k != "text"}) for c in plan]
    for e in guarded:
        there = ClaimSpec(
            subject_id="butler",
            predicate=Predicate.LOCATED_AT,
            object=e.location_id,
            t_start=e.t_start,
            t_end=e.t_end,
        )
        assert any(pair_conflict(world, there, c) for c in specs), e.id


def test_alibis_never_overlap_moments_the_suspect_tells_the_truth_about(blackwood):
    world = blackwood.world
    for sid in [c.id for c in world.suspects]:
        guarded = _guarded(world, sid)
        guarded_ids = {e.id for e in guarded}
        honest = [
            e for e in world.events_with(sid) if e.id not in guarded_ids and e.kind.value != "sound"
        ]
        for claim in plan_cover(world, sid, guarded):
            if claim["modality"] != "asserted":
                continue
            spec = ClaimSpec(**{k: v for k, v in claim.items() if k != "text"})
            for e in honest:
                truth = ClaimSpec(
                    subject_id=sid,
                    predicate=Predicate.LOCATED_AT,
                    object=e.location_id,
                    t_start=e.t_start,
                    t_end=e.t_end,
                )
                assert not pair_conflict(world, spec, truth), (sid, claim["text"], e.id)


def test_a_secret_at_the_very_start_of_the_evening_is_still_hidden(blackwood):
    """Regression from live generation: a short secret beat at the start of an alibi sat inside the
    slack for spoken times, so the alibi did not clearly hide it."""
    world = blackwood.world
    for sid in [c.id for c in world.suspects]:
        first = world.events_with(sid)[0]  # pretend the first beat of the evening is secret
        plan = plan_cover(world, sid, [first])
        specs = [ClaimSpec(**{k: v for k, v in c.items() if k != "text"}) for c in plan]
        there = ClaimSpec(
            subject_id=sid,
            predicate=Predicate.LOCATED_AT,
            object=first.location_id,
            t_start=first.t_start,
            t_end=first.t_end,
        )
        assert any(pair_conflict(world, there, c) for c in specs), sid


def test_the_killer_denies_the_crime_room_only_without_an_innocent_reason(blackwood):
    world = blackwood.world
    # Hobbs was in the study innocently at the gathering, so no blanket denial.
    plan = plan_cover(world, "butler", _guarded(world, "butler"))
    assert all(c["modality"] == "asserted" for c in plan)


def test_alibis_in_the_same_room_are_merged(blackwood):
    from whodunit.director.cover_plan import _merge

    world = blackwood.world

    def alibi(t0, t1, room="pantry"):
        return {"text": "", "subject_id": "butler", "predicate": "located_at", "object": room,
                "t_start": t0, "t_end": t1, "approximate": False, "modality": "asserted"}  # fmt: skip

    merged = _merge(
        world, [alibi("19:10", "20:05"), alibi("19:35", "20:40"), alibi("21:00", "21:30", "hall")]
    )
    assert [(c["object"], c["t_start"], c["t_end"]) for c in merged] == [
        ("pantry", "19:10", "20:40"),
        ("hall", "21:00", "21:30"),
    ]
    assert (
        merged[0]["text"]
        == "I was in the Butler's Pantry from ten past seven until twenty to nine."
    )


def test_nothing_to_hide_means_no_lies(blackwood):
    assert plan_cover(blackwood.world, "cook", []) == []
