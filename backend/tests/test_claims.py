"""The consistency engine's check layers and truth labelling, on Blackwood Manor."""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from whodunit.claims.checks import (
    Layer,
    check_claims,
    check_evidence,
    check_physical,
    check_self,
    exposed_claims,
    same_fact,
)
from whodunit.claims.model import Claim, ClaimSpec, Modality, Predicate, normalize_phrase
from whodunit.claims.truth import label_truth


def spec(subject="butler", predicate="located_at", obj="pantry", t0=None, t1=None, **kw):
    return ClaimSpec(
        subject_id=subject,
        predicate=Predicate(predicate),
        object=obj,
        t_start=t0,
        t_end=t1,
        **kw,
    )


def said(s: ClaimSpec, turn=1, n=0, speaker="butler") -> Claim:
    return Claim(
        **s.model_dump(),
        claim_id=f"cl_{turn}_{n}",
        case_id="c",
        session_id="s",
        speaker_id=speaker,
        turn=turn,
    )


def codes(conflicts):
    return sorted(c.code for c in conflicts)


# --- phrase normalisation ----------------------------------------------------------------


def test_phrases_normalise_across_wording():
    assert normalize_phrase("Polished the silver") == normalize_phrase("polishing silver")
    assert normalize_phrase("the audit") == normalize_phrase("Audits")


# --- layer 1 -----------------------------------------------------------------------------


@pytest.fixture
def world(blackwood):
    return blackwood.world


def test_two_places_at_once(world):
    public = [said(spec(obj="pantry", t0="21:00", t1="21:55"))]
    new = [spec(obj="hall", t0="21:30")]
    (c,) = check_self(world, new, public)
    assert (c.layer, c.code, c.with_claim_id) == (Layer.SELF, "two_places", "cl_1_0")
    assert "turn 1" in c.reason


def test_back_to_back_places_are_fine(world):
    public = [said(spec(obj="pantry", t0="21:00", t1="21:55"))]
    assert not check_self(world, [spec(obj="kitchen", t0="21:55", t1="22:30")], public)


def test_spoken_time_slack(world):
    public = [said(spec(obj="pantry", t0="21:00", t1="21:55"))]
    # "about ten to ten" in the kitchen overlaps the pantry by 5 minutes: within slack.
    assert not check_self(
        world, [spec(obj="kitchen", t0="21:50", t1="22:30", approximate=True)], public
    )
    # Exact and 20 minutes inside: a real conflict.
    assert check_self(world, [spec(obj="kitchen", t0="21:35", t1="22:30")], public)


def test_until_then_from_is_not_two_places(world):
    """Turn 7 of the first live run: 'pantry until five to ten' and 'kitchen from five to
    ten' were wrongly flagged as being in two places at 21:55."""
    public = [said(spec(obj="pantry", t1="21:55"))]
    assert not check_self(world, [spec(obj="kitchen", t0="21:55", t1="22:30")], public)
    assert not check_self(world, [spec(obj="kitchen", t0="21:55")], public)


def test_until_still_clashes_with_being_elsewhere_just_before(world):
    public = [said(spec(obj="pantry", t0="21:00", t1="21:55"))]
    assert check_self(world, [spec(obj="hall", t1="21:40")], public)


def test_two_instants_in_two_rooms_are_a_doorway_not_a_conflict(world):
    new = [spec(obj="pantry", t0="21:55"), spec(obj="kitchen", t0="21:55")]
    assert not check_self(world, new, [])
    # ...but non-adjacent rooms at the same instant are impossible travel (layer 4).
    far = [spec(obj="pantry", t0="21:55"), spec(obj="study", t0="21:55")]
    assert check_physical(world, "butler", far, [])


def test_vague_place_includes_the_specific_one(world):
    public = [said(spec(obj="kitchen|pantry", t0="21:00", t1="21:55"))]
    assert not check_self(world, [spec(obj="pantry", t0="21:30")], public)


def test_assert_vs_untimed_denial(world):
    public = [said(spec(obj="study", modality=Modality.DENIED))]
    assert codes(check_self(world, [spec(obj="study", t0="21:35")], public)) == ["assert_vs_deny"]


def test_assert_outside_a_timed_denial_is_fine(world):
    public = [said(spec(obj="study", t0="20:30", t1="22:40", modality=Modality.DENIED))]
    assert not check_self(world, [spec(obj="study", t0="20:00")], public)
    assert check_self(world, [spec(obj="study", t0="21:35")], public)


def test_denying_a_phrase_fact(world):
    public = [said(spec(predicate="knows_of", obj="the audit"))]
    new = [spec(predicate="knows_of", obj="audits", modality=Modality.DENIED)]
    assert codes(check_self(world, new, public)) == ["assert_vs_deny"]


def test_reply_contradicting_itself(world):
    new = [spec(obj="pantry", t0="21:00", t1="21:55"), spec(obj="hall", t0="21:30")]
    (c,) = check_self(world, new, [])
    assert c.with_new_index == 0 and "same reply" in c.reason


def test_claims_about_different_people_never_conflict(world):
    public = [said(spec(subject="cook", obj="kitchen", t0="21:00", t1="22:00"))]
    assert not check_self(world, [spec(obj="pantry", t0="21:30")], public)


def test_untimed_places_do_not_conflict(world):
    public = [said(spec(obj="pantry"))]
    assert not check_self(world, [spec(obj="kitchen")], public)


# --- layer 2 -----------------------------------------------------------------------------


def test_never_in_the_study_vs_the_key(world):
    new = [spec(obj="study", modality=Modality.DENIED)]
    (c,) = check_evidence(world, new, ["ev_pantry_key"])
    assert (c.code, c.blocking, c.with_evidence_id) == (
        "denied_vs_evidence",
        True,
        "ev_pantry_key",
    )


def test_timed_denial_vs_undated_clue_is_a_risk_not_a_block(world):
    # The key cannot be dated: he could have dropped it before 20:30. The suspect is
    # warned to explain it rather than blocked.
    new = [spec(obj="study", t0="20:30", t1="22:40", modality=Modality.DENIED)]
    (c,) = check_evidence(world, new, ["ev_pantry_key"])
    assert (c.code, c.blocking) == ("evidence_risk", False)


def test_dated_clue_blocks_being_elsewhere(world):
    data = world.model_dump(mode="json")
    for ev in data["evidence"]:
        ev["dates_event"] = ev["id"] == "ev_pantry_key"
    dated = type(world).model_validate(data)
    new = [spec(obj="pantry", t0="21:00", t1="21:55")]
    (c,) = check_evidence(dated, new, ["ev_pantry_key"])
    assert (c.code, c.blocking) == ("elsewhere_vs_evidence", True)


def test_unshown_evidence_is_ignored(world):
    assert not check_evidence(world, [spec(obj="study", modality=Modality.DENIED)], [])


def test_evidence_about_someone_else_is_ignored(world):
    new = [spec(obj="garden", modality=Modality.DENIED)]
    assert not check_evidence(world, new, ["ev_footprints"])  # implicates nephew and maid


def test_exposed_claims_after_evidence_is_shown(world):
    public = [
        said(spec(obj="study", modality=Modality.DENIED), turn=3),
        said(spec(obj="kitchen", t0="21:55", t1="22:30"), turn=4),
    ]
    assert exposed_claims(world, public, ["ev_pantry_key"]) == ["cl_3_0"]


# --- layer 3 -----------------------------------------------------------------------------


def test_other_suspects_disagreeing_is_a_warning(world):
    others = [said(spec(obj="hall", t0="21:30"), speaker="nephew")]
    (c,) = check_claims(
        world, "butler", [spec(obj="pantry", t0="21:00", t1="21:55")], others=others
    )
    assert (c.layer, c.blocking) == (Layer.CROSS, False)


# --- layer 4 -----------------------------------------------------------------------------


def test_travel_too_fast(world):
    # Pantry -> study is pantry, kitchen, dining room, hall, study: 4 hops, 15 minutes.
    public = [said(spec(obj="pantry", t0="21:00", t1="21:30"))]
    (c,) = check_physical(world, "butler", [spec(obj="study", t0="21:32")], public)
    assert c.code == "travel_too_fast" and "needs 15 min" in c.reason


def test_adjacent_rooms_need_no_travel_time(world):
    public = [said(spec(obj="pantry", t0="21:00", t1="21:30"))]
    assert not check_physical(world, "butler", [spec(obj="kitchen", t0="21:30")], public)


def test_cannot_see_the_garden_from_the_pantry(world):
    public = [said(spec(obj="pantry", t0="21:00", t1="21:30"))]
    new = [spec(predicate="saw", obj="nephew", location_id="garden", t0="21:10")]
    (c,) = check_physical(world, "butler", new, public)
    assert c.code == "cannot_see"
    from_kitchen = [said(spec(obj="kitchen", t0="21:00", t1="21:30"))]
    assert not check_physical(world, "butler", new, from_kitchen)


def test_hearing_a_loud_scream_from_far_away(world):
    public = [said(spec(obj="kitchen", t0="22:30", t1="22:45"))]
    heard_scream = spec(predicate="heard", obj="a scream", location_id="study", t0="22:40")
    assert not check_physical(world, "butler", [heard_scream], public)
    # No loud sound in the library: a quiet one does not carry two rooms.
    heard_library = spec(predicate="heard", obj="voices", location_id="library", t0="22:40")
    assert check_physical(world, "butler", [heard_library], public)


# --- properties --------------------------------------------------------------------------

LOCS = ["hall", "study", "library", "kitchen", "pantry", "garden", "dining_room"]
times = st.integers(19 * 60, 22 * 60 + 50).map(lambda m: f"{m // 60:02d}:{m % 60:02d}")


@st.composite
def located(draw):
    t0 = draw(times)
    dur = draw(st.integers(0, 60))
    h, m = map(int, t0.split(":"))
    end = min(h * 60 + m + dur, 23 * 60)
    return spec(
        obj=draw(st.sampled_from(LOCS)),
        t0=t0,
        t1=f"{end // 60:02d}:{end % 60:02d}",
        approximate=draw(st.booleans()),
        modality=draw(st.sampled_from(list(Modality))),
    )


@settings(max_examples=300, deadline=None)
@given(located(), located())
def test_conflict_is_symmetric(blackwood, a, b):
    w = blackwood.world
    ab = check_self(w, [a], [said(b)])
    ba = check_self(w, [b], [said(a)])
    assert bool(ab) == bool(ba)


@settings(max_examples=200, deadline=None)
@given(located())
def test_repeating_yourself_is_never_a_contradiction(blackwood, a):
    assert not check_self(blackwood.world, [a], [said(a)])


@settings(max_examples=200, deadline=None)
@given(located())
def test_same_fact_is_reflexive(a):
    assert same_fact(a, a)


# --- truth labelling ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("claim", "expected"),
    [
        (spec(obj="pantry", t0="21:00", t1="21:15"), True),  # really there
        (spec(obj="pantry", t0="21:00", t1="21:55"), False),  # the cover story
        (spec(obj="study", modality=Modality.DENIED), False),  # he poisoned the brandy there
        (spec(obj="study", t0="21:35"), True),
        (spec(obj="kitchen", t0="22:00", t1="22:30"), True),  # supper with the cook
        (spec(obj="garden"), None),  # never there; the world cannot prove a negative
        (spec(predicate="with", obj="cook", t0="22:00"), True),
        (spec(predicate="heard", obj="a scream", t0="22:40"), True),
        (spec(predicate="did", obj="polish silver"), None),
        (spec(subject="maid", predicate="relationship", obj="nephew", detail="sweetheart"), True),
        (
            spec(
                subject="maid",
                predicate="relationship",
                obj="nephew",
                detail="sweetheart",
                modality=Modality.DENIED,
            ),
            False,
        ),
    ],
)
def test_truth_labels(world, claim, expected):
    assert label_truth(world, claim) is expected


def test_every_cover_story_claim_is_a_lie_or_unknown(blackwood):
    """Cover stories exist to lie; none of their claims should be confirmed true unless
    they are deliberately true parts (the butler's supper, the nephew's walk, which is
    true: the lie is that he walked alone)."""
    true_parts = {("butler", "kitchen"), ("nephew", "garden")}
    for suspect_id, story in blackwood.covers.suspects.items():
        for claim in story.claims:
            verdict = label_truth(blackwood.world, claim)
            if (suspect_id, claim.object) in true_parts:
                assert verdict is True, (suspect_id, claim.text)
            else:
                assert verdict is not True, (suspect_id, claim.text)
    alone = next(c for c in blackwood.covers.for_suspect("nephew").claims if c.object == "maid")
    assert label_truth(blackwood.world, alone) is False
