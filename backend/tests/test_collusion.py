"""Off-screen collusion on Hard: who warns whom, what passes, how the ally adjusts."""

import asyncio

from whodunit.claims.extract import Extraction
from whodunit.game.collusion import allies, apply, plan_whispers, shared_secrets
from whodunit.game.session import GameSession
from whodunit.llm import FakeGateway, Role
from whodunit.suspects.baseline import Exchange
from whodunit.world.models import Difficulty


def run(coro):
    return asyncio.run(coro)


def game(blackwood, difficulty=Difficulty.HARD, replies=6):
    gateway = FakeGateway(
        {
            Role.SUSPECT: ["I have nothing to say about that."] * replies,
            Role.EXTRACTOR: [Extraction(claims=[])] * (replies * 2),
        }
    )
    return GameSession(blackwood, gateway, difficulty=difficulty), gateway


def test_allies_follow_warm_relationships(blackwood):
    w = blackwood.world
    assert allies(w, "butler") == ["cook"]
    assert allies(w, "maid") == ["nephew"] and allies(w, "nephew") == ["maid"]
    assert allies(w, "cook") == ["butler"]
    assert shared_secrets(w, "s_affair_nephew", "maid") == ["s_affair_maid"]


def test_a_confronted_suspect_warns_their_ally(blackwood):
    g, gw = game(blackwood)
    run(g.search("study"))
    run(g.confront("nephew", "ev_decanter", "Explain this decanter."))
    (w,) = g.offscreen
    assert (w.from_id, w.to_id, w.evidence) == ("nephew", "maid", ["ev_decanter"])
    maid = g.suspect("maid")
    assert "ev_decanter" in maid.state.shown_evidence  # the detective model spreads
    assert maid.state.pressure > 0  # panic
    run(g.interrogate("maid", "Where were you this evening?"))
    prompt = [c for c in gw.calls if c.role is Role.SUSPECT][-1].messages[-1].content
    kind = blackwood.world.evidence_item("ev_decanter").kind
    assert "OFF THE RECORD" in prompt and f"The detective has the {kind}" in prompt

    # Nothing new: no second whisper about the same thing.
    run(g.confront("nephew", "ev_decanter", "Again: the decanter."))
    assert len(g.offscreen) == 1


def test_collusion_is_hard_only_and_in_the_replay(blackwood):
    g, _ = game(blackwood, Difficulty.NORMAL)
    run(g.search("study"))
    run(g.confront("nephew", "ev_decanter", "Explain this decanter."))
    assert g.offscreen == []

    g, _ = game(blackwood)
    run(g.search("study"))
    run(g.confront("nephew", "ev_decanter", "Explain this decanter."))
    run(g.accuse("butler", blackwood.accusation.methods[0], blackwood.accusation.motives[0]))
    (entry,) = run(g.replay())["offscreen"]
    assert entry["from"] == blackwood.world.character("nephew").name
    assert entry["text"].startswith(blackwood.world.character("nephew").name + ", quietly:")


def test_a_shared_secret_once_admitted_is_conceded_by_the_ally(blackwood):
    g, gw = game(blackwood)
    nephew, maid = g.suspect("nephew"), g.suspect("maid")
    cracked = Exchange(
        turn=1, question="Were you in the garden at a quarter to nine?", shown_evidence_id=None,
        reply="Yes. I met Elsie there.", model="fake", latency_ms=0,
        meta={"intent": "crack", "secret": "s_affair_nephew"},
    )  # fmt: skip
    (w,) = plan_whispers(blackwood.world, nephew, cracked, g.suspects, seq=1)
    assert w.secrets_out == ["s_affair_maid"] and "20:40-20:50" in w.times
    apply(blackwood.world, maid, w)
    assert maid.conceded == {"s_affair_maid"} and "s_affair_maid" not in maid.state.revealed

    # Asked about it, the maid owns up through the crack path (which allows taking back
    # her earlier story) instead of denying what her sweetheart already admitted.
    ex = run(maid.ask("Were you in the garden at a quarter to nine?"))
    assert ex.meta["intent"] == "crack" and ex.meta["secret"] == "s_affair_maid"
    assert "s_affair_maid" in maid.state.revealed and not maid.conceded


def test_whispers_survive_a_restart(blackwood):
    g, gw = game(blackwood)
    run(g.search("study"))
    run(g.confront("nephew", "ev_decanter", "Explain this decanter."))
    restored = GameSession.restore(g.snapshot(), blackwood, gw, g.store)
    assert [w.to_dict() for w in restored.offscreen] == [w.to_dict() for w in g.offscreen]
    maid = restored.suspect("maid")
    assert maid.whispers == g.suspect("maid").whispers and maid.whispers
