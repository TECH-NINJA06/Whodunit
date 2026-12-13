"""The playable game: rules, actions, hints, scoring, replay."""

import asyncio

import pytest

from whodunit.claims.extract import ExtractedClaim, Extraction
from whodunit.game.rules import (
    DIFFICULTY,
    EFFICIENCY_MAX,
    composure_for,
    score_accusation,
)
from whodunit.game.session import GameError, GameSession
from whodunit.llm import FakeGateway, Role
from whodunit.world.models import Difficulty

METHOD = "cyanide in the brandy decanter"
MOTIVE = "to stop an audit that would expose years of embezzlement"


def run(coro):
    return asyncio.run(coro)


def loc(subject, place, t0=None, t1=None):
    return ExtractedClaim(
        subject=subject, predicate="located_at", object=place, start_words=t0, end_words=t1
    )


def game(blackwood, difficulty=Difficulty.NORMAL, suspect=(), extract=()):
    gateway = FakeGateway({Role.SUSPECT: list(suspect), Role.EXTRACTOR: list(extract)})
    return GameSession(blackwood, gateway, difficulty=difficulty), gateway


# --- rules -------------------------------------------------------------------------------


@pytest.mark.parametrize(("difficulty", "budget"), [("easy", 60), ("normal", 40), ("hard", 30)])
def test_budgets(blackwood, difficulty, budget):
    g, _ = game(blackwood, Difficulty(difficulty))
    assert g.state()["actions_left"] == budget == DIFFICULTY[Difficulty(difficulty)].budget


def test_easy_suspects_crack_after_one_confrontation():
    assert composure_for(0.7, Difficulty.EASY) == 0.25
    assert composure_for(0.7, Difficulty.NORMAL) == 0.7
    assert composure_for(0.7, Difficulty.HARD) == 0.85


def test_scoring():
    full = score_accusation(
        killer_correct=True, method_correct=True, motive_correct=True, actions_left=20, budget=40
    )
    assert full.total == 60 + 20 + 20 + EFFICIENCY_MAX // 2
    wrong = score_accusation(
        killer_correct=False, method_correct=True, motive_correct=True, actions_left=40, budget=40
    )
    assert wrong.total == 0
    partial = score_accusation(
        killer_correct=True, method_correct=False, motive_correct=True, actions_left=0, budget=40
    )
    assert partial.total == 80


# --- search / examine --------------------------------------------------------------------


def test_search_reveals_visible_items_then_hidden_on_a_thorough_search(blackwood):
    g, _ = game(blackwood)
    first = run(g.search("study"))
    assert {e.id for e in first.found} == {"ev_decanter", "ev_will_note"}
    assert first.actions_left == 38 and not first.thorough
    second = run(g.search("study"))
    assert [e.id for e in second.found] == ["ev_pantry_key"] and second.thorough
    assert run(g.search("study")).found == []  # nothing left


def test_examine_shows_details_only_for_found_items(blackwood):
    g, _ = game(blackwood)
    with pytest.raises(GameError, match="not found"):
        run(g.examine("ev_decanter"))
    found = run(g.search("study")).found
    assert all(e.description is None for e in found)
    assert "bitter almonds" in run(g.examine("ev_decanter")).description
    assert g.state()["actions_left"] == 38  # examining is free


def test_unknown_location(blackwood):
    g, _ = game(blackwood)
    with pytest.raises(GameError) as e:
        run(g.search("ballroom"))
    assert e.value.code == "unknown_location"


# --- interrogate / confront ----------------------------------------------------------------


def test_interrogation_spends_an_action_and_returns_pinnable_claims(blackwood):
    g, _ = game(
        blackwood,
        suspect=["At ten I was at supper in the kitchen, sir."],
        extract=[Extraction(claims=[loc("butler", "kitchen", "ten")])],
    )
    r = run(g.interrogate("butler", "And at ten o'clock?"))
    assert r.actions_left == 39
    assert r.reply.startswith("At ten")
    assert [c.text for c in r.claims] == ["Hobbs: I was in the Kitchen at 22:00"]
    assert "truth" not in r.model_dump_json()  # never leaks truth values


def test_confront_needs_found_evidence(blackwood):
    g, _ = game(blackwood)
    with pytest.raises(GameError, match="found"):
        run(g.confront("butler", "ev_pantry_key"))


def test_questions_are_trimmed_and_capped(blackwood):
    g, gw = game(blackwood, suspect=["Indeed, sir."], extract=[Extraction()])
    run(g.interrogate("butler", "   Where   were\n you?  " + "x" * 2000))
    sent = [c for c in gw.calls if c.role is Role.SUSPECT][0].messages[-1].content
    assert "Where were you?" in sent and "x" * 600 not in sent


def test_running_out_of_actions_leaves_only_the_accusation(blackwood):
    g, _ = game(blackwood, Difficulty.HARD)
    for _ in range(15):
        run(g.search("garden"))
    assert g.actions_left == 0
    with pytest.raises(GameError) as e:
        run(g.search("study"))
    assert e.value.code == "out_of_actions"
    result = run(g.accuse("butler", METHOD, MOTIVE))
    assert result.score.total == 100  # correct, no actions left: no bonus


# --- detective-side contradiction hints ----------------------------------------------------


def _two_stories(blackwood, difficulty=Difficulty.NORMAL):
    return game(
        blackwood,
        difficulty,
        suspect=[
            "Mr Hobbs was in my kitchen from nine till twenty to ten.",
            "I was in the pantry from nine until five to ten, sir.",
        ],
        extract=[
            Extraction(claims=[loc("butler", "kitchen", "nine", "twenty to ten")]),
            Extraction(claims=[loc("butler", "pantry", "nine", "five to ten")]),
        ],
    )


def test_pinned_claims_that_clash_raise_a_hint(blackwood):
    g, _ = _two_stories(blackwood)
    cook = run(g.interrogate("cook", "Where was Mr Hobbs this evening?"))
    run(g.pin(cook.claims[0].claim_id))
    butler = run(g.interrogate("butler", "Where were you after dinner?"))
    assert len(butler.hints) == 1
    hint = butler.hints[0]
    assert hint.conflicts_with == cook.claims[0].claim_id
    assert "Kitchen" in hint.reason and "Pantry" in hint.reason


def test_hard_mode_records_hints_without_showing_them(blackwood):
    g, _ = _two_stories(blackwood, Difficulty.HARD)
    cook = run(g.interrogate("cook", "Where was Mr Hobbs this evening?"))
    run(g.pin(cook.claims[0].claim_id))
    butler = run(g.interrogate("butler", "Where were you after dinner?"))
    assert butler.hints == [] and g.state()["hints"] == []
    assert len(g.hints) == 1  # recorded for the replay


def test_claim_ids_are_unique_across_suspects(blackwood):
    """Regression: every suspect numbered its own turns, so the cook's and the butler's
    first claims shared an id and one silently replaced the other."""
    g, _ = _two_stories(blackwood)
    cook = run(g.interrogate("cook", "Where was Mr Hobbs this evening?"))
    butler = run(g.interrogate("butler", "Where were you after dinner?"))
    assert cook.claims[0].claim_id != butler.claims[0].claim_id
    assert len(run(g.store.session_claims(g.id))) == 2


def test_cannot_pin_unknown_claims(blackwood):
    g, _ = game(blackwood)
    with pytest.raises(GameError):
        run(g.pin("nope"))


# --- accusation / replay -------------------------------------------------------------------


def test_correct_accusation_with_efficiency_bonus(blackwood):
    g, _ = game(blackwood)
    run(g.search("study"))
    result = run(g.accuse("butler", METHOD, MOTIVE))
    assert result.score.killer_correct and result.score.efficiency_bonus == 19
    assert result.score.total == 119
    assert g.status == "closed"


def test_wrong_accusation_scores_zero_and_reveals_the_truth(blackwood):
    g, _ = game(blackwood)
    result = run(g.accuse("doctor", METHOD, "to escape a debt he could not repay"))
    assert result.score.total == 0
    assert result.truth["killer_id"] == "butler"


def test_accusation_must_use_the_offered_choices(blackwood):
    g, _ = game(blackwood)
    with pytest.raises(GameError) as e:
        run(g.accuse("butler", "lead piping", MOTIVE))
    assert e.value.code == "bad_choice"


def test_no_actions_after_the_case_closes(blackwood):
    g, _ = game(blackwood)
    run(g.accuse("butler", METHOD, MOTIVE))
    with pytest.raises(GameError) as e:
        run(g.search("study"))
    assert e.value.code == "case_closed"


def test_replay_only_after_accusing_and_shows_truth_values(blackwood):
    g, _ = game(
        blackwood,
        suspect=["I was in the pantry from nine until five to ten, sir."],
        extract=[Extraction(claims=[loc("butler", "pantry", "nine", "five to ten")])],
    )
    run(g.interrogate("butler", "Where were you after dinner?"))
    with pytest.raises(GameError):
        run(g.replay())
    run(g.accuse("butler", METHOD, MOTIVE))
    replay = run(g.replay())
    (claim,) = replay["claims"]
    assert claim["truth_value"] is False  # the cover story
    assert any(e["kind"] == "crime" for e in replay["timeline"])
    assert replay["suspects"]["butler"]["turns"][0]["intent"]


def test_case_without_accusation_options_is_unplayable(blackwood):
    from dataclasses import replace

    with pytest.raises(GameError):
        GameSession(replace(blackwood, accusation=None), FakeGateway())


def test_accusation_options_are_shuffled_per_session(blackwood):
    # Blackwood's file lists the true method and motive first; no session may show that
    # order as a giveaway, and one session keeps the same order across reloads.
    firsts = set()
    for i in range(12):
        g = GameSession(blackwood, FakeGateway(), session_id=f"g_order_{i}")
        opts = g.state()["accusation_options"]
        assert sorted(opts["methods"]) == sorted(blackwood.accusation.methods)
        assert opts == g.state()["accusation_options"]
        firsts.add((opts["methods"][0], opts["motives"][0]))
    truth = (blackwood.world.case.method, blackwood.world.case.motive)
    assert len(firsts) > 3 and any(f != truth for f in firsts)
