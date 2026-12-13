"""The LangGraph suspect pipeline, driven by scripted models."""

import asyncio

import pytest

from whodunit.claims.extract import ExtractedClaim, Extraction
from whodunit.engine.prompting import DEFLECTION
from whodunit.engine.suspect import EngineSuspect
from whodunit.llm import FakeGateway, Role


def loc(place, t0=None, t1=None, subject="butler", denied=False):
    return ExtractedClaim(
        subject=subject,
        predicate="located_at",
        object=place,
        start_words=t0,
        end_words=t1,
        denied=denied,
    )


def claims(*items):
    return Extraction(claims=list(items))


def make(blackwood, suspect_replies, extractions):
    gateway = FakeGateway({Role.SUSPECT: suspect_replies, Role.EXTRACTOR: extractions})
    suspect = EngineSuspect(
        blackwood.world, "butler", blackwood.covers.for_suspect("butler"), gateway
    )
    return suspect, gateway


def run(coro):
    return asyncio.run(coro)


def test_truthful_answer_is_sent_and_stored(blackwood):
    suspect, gw = make(
        blackwood,
        ["At ten I was at supper in the kitchen with Mrs Pratt, sir."],
        [
            claims(
                loc("kitchen", "ten"),
                ExtractedClaim(
                    subject="butler", predicate="with", object="Mrs Pratt", start_words="ten"
                ),
            )
        ],
    )
    ex = run(suspect.ask("And at ten o'clock?"))
    assert ex.meta["intent"] == "truth"
    assert ex.meta["outcome"] == "sent"
    assert ex.meta["path"][-1] == "commit"
    stored = run(suspect.public_claims())
    assert [(c.predicate.value, c.object, c.truth_value) for c in stored] == [
        ("located_at", "kitchen", True),
        ("with", "cook", True),
    ]


def test_contradiction_is_repaired_with_feedback(blackwood):
    suspect, gw = make(
        blackwood,
        [
            "From nine until five to ten I was in the pantry, sir.",
            "At half past nine I was crossing the hall.",  # contradicts turn 1
            "At half past nine I was still in the pantry, sir.",
        ],
        [
            claims(loc("pantry", "nine", "five to ten")),
            claims(loc("hall", "half past nine")),
            claims(loc("pantry", "half past nine")),
        ],
    )
    run(suspect.ask("Where were you after dinner?"))
    ex = run(suspect.ask("Where were you at half past nine?"))
    assert ex.reply == "At half past nine I was still in the pantry, sir."
    assert ex.meta["outcome"] == "repaired" and ex.meta["repairs"] == 1
    repair_prompt = gw.calls[-2].messages[-1].content
    assert "YOUR LAST DRAFT CANNOT BE USED" in repair_prompt
    assert "Butler's Pantry" in repair_prompt  # the claims checklist names the place


def test_secret_guard_blocks_a_true_giveaway(blackwood):
    suspect, _ = make(
        blackwood,
        ["At twenty-five to ten I was in the study.", "I was in the pantry then, sir."],
        [claims(loc("study", "twenty-five to ten")), claims(loc("pantry", "twenty-five to ten"))],
    )
    ex = run(suspect.ask("Where were you at twenty to ten?"))
    assert ex.meta["intent"] == "lie"
    assert ex.meta["outcome"] == "repaired"
    assert ex.reply == "I was in the pantry then, sir."


def test_unrepairable_answer_deflects(blackwood):
    bad = "I was in the study at twenty-five to ten."
    suspect, _ = make(
        blackwood,
        [bad, bad, bad],
        [claims(loc("study", "twenty-five to ten"))] * 3,
    )
    ex = run(suspect.ask("Where were you at twenty to ten?"))
    assert ex.reply == DEFLECTION
    assert ex.meta["outcome"] == "deflected"
    assert ex.meta["claims"] == []
    assert ex.meta["pressure"] > 0


def test_layered_crack_under_pressure(blackwood):
    plain = "I cannot say, sir."
    confession = "Very well. I have been altering the estate ledger for years."
    suspect, _ = make(
        blackwood,
        [plain, plain, confession],
        [
            claims(),
            claims(),
            claims(ExtractedClaim(subject="butler", predicate="did", object="alter ledger")),
        ],
    )
    run(suspect.ask("Is this your key?", "ev_pantry_key"))
    run(suspect.ask("And this shelf?", "ev_wasp_bottle"))
    ex = run(suspect.ask("Whose handwriting is this?", "ev_ledger"))
    assert ex.meta["intent"] == "crack" and ex.meta["secret"] == "s_embezzle"
    assert ex.meta["outcome"] == "cracked"
    assert ex.meta["revealed"] == ["s_embezzle"]  # the murder stays hidden


def test_missed_extraction_is_retried(blackwood):
    """Turn 8 of the first full run: the reply named the pantry and half past nine, but
    the extractor returned nothing, so the checks were blind."""
    suspect, gw = make(
        blackwood,
        ["I left the pantry at half past nine, sir."],
        [claims(), claims(loc("pantry", None, "half past nine"))],
    )
    ex = run(suspect.ask("Where were you going?"))
    stored = run(suspect.public_claims())
    assert [c.object for c in stored] == ["pantry"]
    assert sum(1 for c in gw.calls if c.role is Role.EXTRACTOR) == 2
    assert ex.meta["outcome"] == "sent"


def test_prior_statements_about_the_asked_time_are_quoted_back(blackwood):
    suspect, gw = make(
        blackwood,
        ["From nine until five to ten I was in the pantry, sir.", "In the pantry, sir."],
        [claims(loc("pantry", "nine", "five to ten")), claims(loc("pantry", "half past nine"))],
    )
    run(suspect.ask("Where were you after dinner?"))
    run(suspect.ask("Where were you at half past nine?"))
    prompt = [c for c in gw.calls if c.role is Role.SUSPECT][-1].messages[-1].content
    assert "YOU HAVE ALREADY SAID" in prompt
    assert "From nine until five to ten I was in the pantry" in prompt


def test_session_claims_are_isolated_per_suspect(blackwood):
    a, _ = make(blackwood, ["At ten, the kitchen."], [claims(loc("kitchen", "ten"))])
    b, _ = make(blackwood, ["At ten, the kitchen."], [claims(loc("kitchen", "ten"))])
    run(a.ask("And at ten o'clock?"))
    assert run(b.public_claims()) == []
    assert a.session_id != b.session_id


@pytest.mark.parametrize("evidence", ["ev_footprints", "ev_claret"])
def test_irrelevant_evidence_barely_moves_pressure(blackwood, evidence):
    suspect, _ = make(blackwood, ["I know nothing of these, sir."], [claims()])
    ex = run(suspect.ask("Explain this.", evidence))
    assert ex.meta["pressure"] <= 0.05
    assert ex.meta["intent"] == "truth"
