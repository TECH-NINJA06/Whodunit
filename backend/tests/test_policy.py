"""Question parsing, intent policy and pressure model, on the Butler."""

import pytest

from whodunit.engine.policy import (
    FINAL_SECRET_MARGIN,
    STRONG_CONFRONTATION,
    Intent,
    Mood,
    SuspectState,
    crack_target,
    decide_intent,
    final_secrets,
    update_pressure,
)
from whodunit.engine.question import QuestionKind, parse_question


@pytest.fixture
def world(blackwood):
    return blackwood.world


def ask(world, text, evidence=None, speaker="butler"):
    return parse_question(world, speaker, text, evidence)


# --- question parsing --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "minute"),
    [
        ("Where were you at a quarter past nine?", 21 * 60 + 15),
        ("And at ten o'clock?", 22 * 60),
        ("Go back to half past eight. What were you doing then?", 20 * 60 + 30),
        ("Where were you at twenty to ten?", 21 * 60 + 40),
    ],
)
def test_question_times(world, text, minute):
    q = ask(world, text)
    clock = world.clock.to_minutes(f"{minute // 60:02d}:{minute % 60:02d}")
    assert any(a <= clock <= b for a, b in q.windows)


def test_between_gives_a_window(world):
    q = ask(world, "Between nine and ten o'clock, account for every minute.")
    start, end = q.windows[0]
    assert end - start == 60


def test_places_people_and_kinds(world):
    q = ask(world, "Did you go into the study at any point this evening?")
    assert q.locations == ("study",) and q.kind is QuestionKind.LOCATION
    q = ask(world, "Did you see Mr Julian after dinner?")
    assert "nephew" in q.people
    q = ask(world, "Mr Julian says that at half past nine he saw you cross the hall.")
    assert q.cites_witness and q.kind is QuestionKind.WITNESS
    q = ask(world, "Is this yours?", "ev_pantry_key")
    assert q.kind is QuestionKind.EVIDENCE


@pytest.mark.parametrize(
    ("text", "evidence", "touched"),
    [
        ("And at ten o'clock?", None, set()),  # supper with the cook: nothing to hide
        ("Where were you at twenty to ten?", None, {"s_murder"}),  # the poisoning
        ("Who looks after the estate accounts?", None, {"s_embezzle"}),
        ("Is there anything kept in the pantry that could poison a man?", None, {"s_murder"}),
        ("Explain this.", "ev_ledger", {"s_embezzle", "s_murder"}),
        ("Explain these.", "ev_footprints", set()),  # the tryst is not his secret
    ],
)
def test_touched_secrets(world, text, evidence, touched):
    assert set(ask(world, text, evidence).touched_secrets) >= touched
    if not touched:
        assert ask(world, text, evidence).touched_secrets == ()


# --- intent policy -----------------------------------------------------------------------


def state(world, pressure=0.0, shown=(), revealed=()):
    return SuspectState(
        suspect_id="butler",
        composure=0.7,
        pressure=pressure,
        shown_evidence=list(shown),
        revealed=set(revealed),
    )


def test_truth_when_no_secret_is_touched(world):
    assert (
        decide_intent(world, state(world), ask(world, "And at ten o'clock?")).intent is Intent.TRUTH
    )


def test_lie_when_the_detective_has_nothing(world):
    d = decide_intent(world, state(world), ask(world, "Where were you at twenty to ten?"))
    assert (d.intent, d.secret_id) == (Intent.LIE, "s_murder")


def test_repair_when_evidence_bears_but_composure_holds(world):
    s = state(world, pressure=0.3, shown=["ev_pantry_key"])
    d = decide_intent(world, s, ask(world, "How did your key get there?", "ev_pantry_key"))
    assert d.intent is Intent.REPAIR


def test_layered_cracking(world):
    # Ledger shown, pressure past composure: the embezzlement goes, the murder holds.
    s = state(world, pressure=0.75, shown=["ev_ledger"])
    d = decide_intent(world, s, ask(world, "Whose handwriting?", "ev_ledger"))
    assert (d.intent, d.secret_id) == (Intent.CRACK, "s_embezzle")
    # Once embezzlement is out, the murder needs pressure well past composure.
    s.revealed.add("s_embezzle")
    d = decide_intent(world, s, ask(world, "And the poison?", "ev_wasp_bottle"))
    assert d.intent is Intent.REPAIR
    s.pressure = 0.7 + FINAL_SECRET_MARGIN
    d = decide_intent(world, s, ask(world, "And the poison?", "ev_wasp_bottle"))
    assert (d.intent, d.secret_id) == (Intent.CRACK, "s_murder")


def test_revealed_secrets_are_no_longer_protected(world):
    s = state(world, revealed=["s_murder", "s_embezzle"])
    assert (
        decide_intent(world, s, ask(world, "Where were you at twenty to ten?")).intent
        is Intent.TRUTH
    )


def test_final_secret_is_the_crime(world):
    assert final_secrets(world, "butler") == {"s_murder"}
    assert final_secrets(world, "maid") == set()


def test_crack_target_prefers_lesser_secrets(world):
    s = state(world, pressure=0.8)
    assert crack_target(world, s, ("s_murder", "s_embezzle")) == "s_embezzle"
    s.revealed.add("s_embezzle")
    assert crack_target(world, s, ("s_murder",)) is None


# --- pressure ----------------------------------------------------------------------------


def test_pressure_rises_on_implicating_evidence_and_eases_otherwise(world):
    s = state(world)
    update_pressure(world, s, ask(world, "Is this yours?", "ev_pantry_key"))
    assert s.pressure == pytest.approx(STRONG_CONFRONTATION)
    assert s.shown_evidence == ["ev_pantry_key"]
    update_pressure(world, s, ask(world, "Explain these.", "ev_footprints"))
    assert s.pressure == pytest.approx(STRONG_CONFRONTATION + 0.05)
    update_pressure(world, s, ask(world, "How are you?"))
    assert s.pressure < STRONG_CONFRONTATION + 0.05


def test_three_strong_confrontations_crack_a_normal_suspect(world):
    s = state(world)
    for ev in ["ev_pantry_key", "ev_ledger", "ev_wasp_bottle"]:
        update_pressure(world, s, ask(world, "Explain this.", ev))
    assert s.pressure >= s.composure
    assert s.mood in {Mood.RATTLED, Mood.HOSTILE}
