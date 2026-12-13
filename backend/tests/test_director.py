"""The Director, driven by scripted model output for a small four-suspect case."""

import asyncio

from whodunit.cases import check_bundle, load_case_dir
from whodunit.director.director import Director
from whodunit.director.drafts import (
    BeatDraft,
    BeatsDraft,
    CastDraft,
    CoverPhrasingDraft,
    DecoysDraft,
    EvidenceDraft,
    EvidenceSetDraft,
    MapDraft,
    PremiseDraft,
    RelationshipDraft,
    RoomDraft,
    SuspectDraft,
)
from whodunit.game.session import GameSession
from whodunit.llm import FakeGateway, Role
from whodunit.world.models import EventKind

METHOD = "arsenic in the sherry glass"


def premise():
    return PremiseDraft(
        title="The Sherry at Blackfen",
        setting="Blackfen Hall, a fenland house",
        era="autumn 1928",
        tone="damp and watchful",
        victim_name="Silas Crane",
        victim_role="owner of Blackfen Hall",
        method=METHOD,
        motive="to stop the audit that would expose the stolen rents",
    )


def suspect(id, name, role, secret, motive, killer=False):
    return SuspectDraft(
        id=id, name=name, role=role, secret=secret, apparent_motive=motive, is_killer=killer
    )


def cast(killers=1):
    return CastDraft(
        suspects=[
            suspect("steward", "Edgar Fell", "steward", "has been stealing the rents",
                    "stealing from the estate", killer=True),
            suspect("cook", "Martha Dunn", "cook", "sells the hall's food in the village",
                    "about to be dismissed", killer=killers > 1),
            suspect("niece", "Ivy Crane", "niece", "is secretly engaged to a fisherman",
                    "to inherit the hall"),
            suspect("doctor", "Dr Amos Rook", "physician", "forges prescriptions",
                    "owes the victim money"),
        ],
        relationships=[
            RelationshipDraft(from_id="niece", to_id="crane", kind="uncle", sentiment=-0.2),
            RelationshipDraft(from_id="cook", to_id="steward", kind="colleague", sentiment=0.4),
            RelationshipDraft(from_id="ghost", to_id="cook", kind="dropped"),  # filtered out
        ],
    )  # fmt: skip


def floor_plan():
    rooms = ["hall", "study", "library", "kitchen", "garden", "parlour", "cellar"]
    return MapDraft(
        rooms=[RoomDraft(id=r, name=r.title()) for r in rooms],
        doors=[("hall", "study"), ("hall", "library"), ("hall", "kitchen"), ("hall", "parlour"),
               ("kitchen", "cellar"), ("kitchen", "garden"), ("parlour", "garden"),
               ("library", "study")],
        sightlines=[("garden", "parlour"), ("parlour", "garden"), ("kitchen", "garden")],
        crime_room="study",
    )  # fmt: skip


def b(id, kind, room, who, around, minutes, secret_of=None):
    return BeatDraft(id=id, kind=kind, room=room, participants=who, description=id.replace("_", " "),
                     around=around, minutes=minutes, secret_of=secret_of)  # fmt: skip


def beats():
    return BeatsDraft(
        beats=[
            b("dinner", "conversation", "hall", ["crane", "steward", "niece", "doctor"], "19:00", 60),
            b("cooking", "activity", "kitchen", ["cook"], "19:00", 90),
            b("audit_talk", "conversation", "library", ["crane", "steward"], "20:10", 15, "steward"),
            b("letter", "activity", "parlour", ["niece"], "20:20", 25, "niece"),
            b("selling", "activity", "cellar", ["cook"], "20:40", 15, "cook"),
            b("forgery", "activity", "library", ["doctor"], "20:30", 25, "doctor"),
            b("approach", "movement", "hall", ["steward"], "20:55", 3),
            b("poisoning", "crime", "study", ["steward"], "21:00", 5),
            b("crane_drinks", "activity", "study", ["crane"], "21:15", 30),
            b("supper", "conversation", "kitchen", ["steward", "cook"], "21:20", 30),
            b("smoke", "activity", "garden", ["doctor"], "21:00", 20),
            b("reading", "activity", "parlour", ["niece"], "21:30", 20),
            b("found", "discovery", "study", ["niece"], "22:00", 5),
        ]
    )  # fmt: skip


def evidence():
    def ev(id, beat, room, kind, implicates=(), hidden=False):
        return EvidenceDraft(id=id, beat=beat, room=room, kind=kind, description=f"a {kind}",
                             implicates=list(implicates), hidden=hidden)  # fmt: skip

    return EvidenceSetDraft(
        items=[
            ev("glass", "poisoning", "study", "residue"),
            ev("cufflink", "poisoning", "study", "cufflink", ["steward"], hidden=True),
            ev("ledger", "audit_talk", "library", "ledger", ["steward"]),
            ev("crate", "selling", "cellar", "crate", ["cook"]),
            ev("letter", "letter", "parlour", "letter", ["niece"]),
            ev("pads", "forgery", "library", "prescription pad", ["doctor"]),
        ]
    )


def covers():
    """The planner only phrases; empty lines fall back to the code-written templates."""
    return [
        CoverPhrasingDraft(
            notes="Stick to the kitchen.",
            lines=["I was in the kitchen all the while, sir.", "I never went near the study."],
        ),
        CoverPhrasingDraft(notes="Busy all night.", lines=[]),  # wrong count: templates
        CoverPhrasingDraft(notes="Say little.", lines=["I sat in the hall after dinner."]),
        CoverPhrasingDraft(notes="Stay calm.", lines=["I stayed in the hall."]),
    ]


def director(tmp_path, director_replies, planner_replies=None):
    gw = FakeGateway({Role.DIRECTOR: director_replies, Role.PLANNER: planner_replies or covers()})
    return Director(gw, out_dir=tmp_path, n_suspects=4), gw


def run(coro):
    return asyncio.run(coro)


DECOYS = DecoysDraft(methods=["a blow from a candlestick", "strangled with a scarf",
                              "a fall down the stairs", "an overdose of sleeping draught"])  # fmt: skip


def test_generates_a_valid_playable_case(tmp_path):
    d, _ = director(tmp_path, [premise(), cast(), floor_plan(), beats(), evidence(), DECOYS])
    result = run(d.generate(seed=7))
    assert result.ok, result.error
    assert result.within_gate
    assert result.case_id == "c_gen_7"

    bundle = load_case_dir(result.case_dir)
    assert check_bundle(bundle) == []
    world = bundle.world
    assert world.case.status.value == "draft"
    assert world.case.killer_id == "steward" and world.case.method == METHOD
    # Exact times came from the solver; the scream was added and heard by code.
    assert any(e.id == "e_scream" and e.loud for e in world.events)
    # Doors work both ways even though the model listed each once.
    assert "hall" in world.location("study").adjacency
    # The dropped relationship (unknown id) did not make it in.
    assert all(r.from_id != "ghost" for r in world.relationships)
    # Decoy motives come from the innocents' apparent motives.
    assert "about to be dismissed" in bundle.accusation.motives
    assert METHOD in bundle.accusation.methods
    # It plays: the game accepts it.
    GameSession(bundle, FakeGateway())
    assert (tmp_path / "c_gen_7" / "generation.json").exists()


def test_a_bad_stage_is_retried_with_feedback(tmp_path):
    d, gw = director(
        tmp_path, [premise(), cast(killers=2), cast(), floor_plan(), beats(), evidence(), DECOYS]
    )
    result = run(d.generate(seed=7))
    assert result.ok
    assert result.stages["cast"].attempts == 2 and result.within_gate
    retry = [c for c in gw.calls if c.role is Role.DIRECTOR][2].messages[-1].content
    assert "exactly one suspect must have is_killer true, got 2" in retry


def test_cover_stories_are_planned_by_code_and_phrased_by_the_model(tmp_path):
    d, _ = director(tmp_path, [premise(), cast(), floor_plan(), beats(), evidence(), DECOYS])
    result = run(d.generate(seed=7))
    assert result.ok, result.error
    covers_ = load_case_dir(result.case_dir).covers
    steward = covers_.for_suspect("steward").claims
    assert [c.text for c in steward] == [
        "I was in the kitchen all the while, sir.",
        "I never went near the study.",
    ]
    assert steward[0].object == "kitchen" and steward[1].modality.value == "denied"
    cook = covers_.for_suspect("cook").claims  # model gave no lines: template text
    assert cook[0].text.startswith("I was in the Kitchen from")


def test_evidence_repairs_a_missing_method_trace_and_duplicate_ids(tmp_path):
    thin = evidence()
    thin.items = [ev for ev in thin.items if ev.id != "glass"]  # crime leaves only the cufflink
    thin.items.append(thin.items[-1].model_copy())  # a duplicate id
    d, _ = director(tmp_path, [premise(), cast(), floor_plan(), beats(), thin, DECOYS])
    result = run(d.generate(seed=7))
    assert result.ok, result.error
    assert result.stages["evidence"].attempts == 1
    world = load_case_dir(result.case_dir).world
    assert any(ev.id == "ev_method_trace" and METHOD in ev.description for ev in world.evidence)
    assert len({ev.id for ev in world.evidence}) == len(world.evidence)


def test_beats_and_map_slips_are_repaired_in_code(tmp_path):
    """Live runs: the model forgot secret tags, wrote two discoveries, left a room doorless."""
    sloppy = beats()
    for bt in sloppy.beats:
        if bt.secret_of in {"cook", "doctor"}:
            bt.secret_of = None  # their selling/forgery beats are private: repairable
    sloppy.beats.append(b("second_find", "discovery", "hall", ["cook"], "22:30", 5))
    plan_ = floor_plan()
    plan_.rooms.append(RoomDraft(id="attic", name="Attic"))  # no door anywhere
    d, _ = director(tmp_path, [premise(), cast(), plan_, sloppy, evidence(), DECOYS])
    result = run(d.generate(seed=7))
    assert result.ok, result.error
    assert result.stages["beats"].attempts == 1 and result.stages["map"].attempts == 1
    world = load_case_dir(result.case_dir).world
    assert len(world.events_of_kind(EventKind.DISCOVERY)) == 1
    assert world.location("attic").adjacency  # it got a door
    secrets = {s.owner_id: s.related_event_ids for s in world.secrets}
    assert secrets["cook"] == ("e_selling",) and secrets["doctor"] == ("e_forgery",)


def test_failing_three_times_stops_with_the_reason(tmp_path):
    d, _ = director(tmp_path, [premise(), cast(2), cast(2), cast(2)])
    result = run(d.generate(seed=7))
    assert not result.ok and not result.within_gate
    assert result.stages["cast"].attempts == 3
    assert "cast" in result.error
