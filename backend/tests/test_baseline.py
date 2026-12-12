import asyncio

import pytest

from whodunit.llm import FakeGateway, Role
from whodunit.suspects.baseline import BaselineSuspect, Mode, clean_reply


def make(blackwood, mode, replies):
    gateway = FakeGateway({Role.SUSPECT: replies})
    suspect = BaselineSuspect(
        world=blackwood.world,
        suspect_id="butler",
        cover=blackwood.covers.for_suspect("butler"),
        gateway=gateway,
        mode=mode,
    )
    return suspect, gateway


def test_naive_mode_sends_no_history(blackwood):
    suspect, gw = make(blackwood, Mode.NAIVE, ["In the pantry, sir.", "Polishing, sir."])
    asyncio.run(suspect.ask("Where were you at nine?"))
    asyncio.run(suspect.ask("Doing what?"))
    roles = [m.role for m in gw.calls[1].messages]
    assert roles == ["system", "user"]
    assert gw.calls[1].messages[-1].content == "Doing what?"


def test_context_mode_replays_the_conversation(blackwood):
    suspect, gw = make(blackwood, Mode.CONTEXT, ["In the pantry, sir.", "Polishing, sir."])
    asyncio.run(suspect.ask("Where were you at nine?"))
    asyncio.run(suspect.ask("Doing what?"))
    messages = gw.calls[1].messages
    assert [m.role for m in messages] == ["system", "user", "assistant", "user"]
    assert messages[2].content == "In the pantry, sir."


def test_evidence_is_described_to_the_suspect(blackwood):
    suspect, gw = make(blackwood, Mode.CONTEXT, ["I cannot say, sir."])
    ex = asyncio.run(suspect.ask("Is this yours?", "ev_pantry_key"))
    sent = gw.calls[0].messages[-1].content
    assert "small iron key" in sent and "(found in the Study)" in sent
    assert ex.shown_evidence_id == "ev_pantry_key"
    assert ex.turn == 1


def test_system_prompt_carries_persona_truth_and_story(blackwood):
    suspect, _ = make(blackwood, Mode.CONTEXT, [])
    prompt = suspect.system_prompt
    assert "You are Hobbs, the butler" in prompt
    assert "pours cyanide into the brandy decanter" in prompt  # his own private truth
    assert "polished the silver until about five minutes to ten" in prompt  # his cover story


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Hobbs: I was in the pantry, sir.", "I was in the pantry, sir."),
        ('"I was in the pantry, sir."', "I was in the pantry, sir."),
        ("**Hobbs:** Indeed, sir.", "Indeed, sir."),
        ("Indeed, sir.", "Indeed, sir."),
    ],
)
def test_clean_reply(raw, expected):
    assert clean_reply(raw, "Hobbs") == expected
