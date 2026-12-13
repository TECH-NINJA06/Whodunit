"""Killer framing on Hard: the plan (pure code) and how the killer uses it."""

import asyncio

from whodunit.claims.extract import Extraction
from whodunit.claims.model import Predicate
from whodunit.claims.truth import label_truth
from whodunit.claims.validate import check_cover_consistency
from whodunit.game.framing import framed_cover, plan_frame
from whodunit.game.session import GameSession
from whodunit.llm import FakeGateway, Role
from whodunit.suspects.cover import CoverStories
from whodunit.world.models import Difficulty


def run(coro):
    return asyncio.run(coro)


def covers_with_butler_in(blackwood, place, t0="21:30", t1="21:45"):
    """Blackwood's covers, but Hobbs's story puts him somewhere at the time of the murder."""
    data = blackwood.covers.model_dump(mode="json")
    claims = [
        c for c in data["suspects"]["butler"]["claims"]
        if not (c["predicate"] == "located_at" and c["object"] == "pantry")
    ]  # fmt: skip
    claims.append(
        {
            "subject_id": "butler",
            "predicate": "located_at",
            "object": place,
            "t_start": t0,
            "t_end": t1,
            "text": f"I was in the {place}.",
        }  # fmt: skip
    )
    data["suspects"]["butler"]["claims"] = claims
    return CoverStories.model_validate(data)


def test_blackwood_frames_the_doctor_by_insinuation(blackwood):
    frame = plan_frame(blackwood.world, blackwood.covers)
    # The doctor tells the truth about the murder window and bears the victim a grudge;
    # Hobbs's story keeps him in the pantry, which looks onto nothing: no sighting.
    assert frame.target_id == "doctor" and frame.kind == "insinuation"
    assert frame.time == "21:35"
    assert framed_cover(blackwood.covers.for_suspect("butler"), frame) is (
        blackwood.covers.for_suspect("butler")
    )


def test_a_line_of_sight_gives_a_planned_false_sighting(blackwood):
    covers = covers_with_butler_in(blackwood, "drawing_room")  # it looks onto the hall
    frame = plan_frame(blackwood.world, covers)
    s = frame.sighting
    assert frame.kind == "sighting" and s.predicate is Predicate.SAW
    assert (s.subject_id, s.object, s.location_id, s.t_start) == (
        "butler",
        "doctor",
        "hall",
        "21:35",
    )
    assert label_truth(blackwood.world, s) is False  # a lie, marked as one in the replay
    framed = framed_cover(covers.for_suspect("butler"), frame)
    assert framed.claims[-1] == s
    # The planned lie fits the rest of Hobbs's story.
    data = covers.model_dump(mode="json")
    data["suspects"]["butler"] = framed.model_dump(mode="json")
    assert check_cover_consistency(blackwood.world, CoverStories.model_validate(data)) == []


def test_a_target_who_lies_about_the_window_is_passed_over(blackwood):
    # Make the doctor's story a lie at the time of the murder: he is no longer a clean
    # target, so the frame moves to someone who will tell the truth.
    data = blackwood.covers.model_dump(mode="json")
    data["suspects"]["doctor"]["claims"].append(
        {"subject_id": "doctor", "predicate": "located_at", "object": "garden",
         "t_start": "21:30", "t_end": "21:45", "text": "I took the air in the garden."}
    )  # fmt: skip
    frame = plan_frame(blackwood.world, CoverStories.model_validate(data))
    assert frame.target_id != "doctor"


def hard_game(blackwood, difficulty=Difficulty.HARD):
    gateway = FakeGateway(
        {
            Role.SUSPECT: ["I was in my pantry, sir."] * 5,
            Role.EXTRACTOR: [Extraction(claims=[])] * 10,
        }
    )
    return GameSession(blackwood, gateway, difficulty=difficulty), gateway


def last_prompt(gateway):
    return [c for c in gateway.calls if c.role is Role.SUSPECT][-1].messages[-1].content


def test_the_killer_steers_suspicion_on_hard_only(blackwood):
    doctor = blackwood.world.character("doctor").name
    g, gw = hard_game(blackwood)
    run(g.interrogate("butler", "Where were you at twenty-five to ten?"))
    assert f"steer suspicion toward {doctor}" in last_prompt(gw)

    run(g.interrogate("cook", "Where were you at twenty-five to ten?"))
    assert "steer suspicion" not in last_prompt(gw)  # innocents never frame

    g, gw = hard_game(blackwood, Difficulty.NORMAL)
    assert g.frame is None
    run(g.interrogate("butler", "Where were you at twenty-five to ten?"))
    assert "steer suspicion" not in last_prompt(gw)


def test_the_replay_shows_the_frame(blackwood):
    g, _ = hard_game(blackwood)
    run(g.accuse("doctor", blackwood.accusation.methods[0], blackwood.accusation.motives[0]))
    framing = run(g.replay())["framing"]
    assert framing["target_id"] == "doctor" and framing["kind"] == "insinuation"
    assert framing["target"] == blackwood.world.character("doctor").name
