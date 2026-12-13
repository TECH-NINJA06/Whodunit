"""Simulated detectives and the verifier, played offline through scripted models."""

import asyncio
import contextlib
import json
import re
import shutil
from types import SimpleNamespace

from whodunit.cases import load_case_dir
from whodunit.claims.extract import Extraction
from whodunit.llm.gateway import LLMError, LLMResponse, Usage, parse_structured
from whodunit.llm.metering import MeteredGateway
from whodunit.llm.roles import Role
from whodunit.verifier.detective import Detective, Move, Profile, Verdict, _pick, _resolve
from whodunit.verifier.proof import prove
from whodunit.verifier.verify import (
    IN_BAND,
    TOO_EASY,
    TOO_HARD,
    _clue_paths,
    _false_hints,
    band_outcome,
    killer_composure,
    verify,
)
from whodunit.world.models import Difficulty


def run(coro):
    return asyncio.run(coro)


class Scripted:
    """A gateway that answers each role with a function of the prompt."""

    def __init__(self, **handlers):
        self.handlers = {Role(k): v for k, v in handlers.items()}
        self.calls = []

    async def complete(self, role, messages, *, response_model=None, max_tokens=None):
        self.calls.append(role)
        if role not in self.handlers:
            raise LLMError(f"no handler for {role}")
        reply = self.handlers[role](messages)
        text = reply if isinstance(reply, str) else reply.model_dump_json()
        parsed = parse_structured(response_model, text) if response_model else None
        return LLMResponse(role=role, model="fake/x", text=text, parsed=parsed, usage=Usage())


def quiet_suspect(_messages):
    return "I have nothing more to say, Inspector."


def no_claims(_messages):
    return Extraction(claims=[])


def actions_left(messages):
    return int(re.search(r"ACTIONS LEFT: (\d+)", messages[-1].content).group(1))


def detective_policy(blackwood, *, killer_for, spend=18):
    """Search the study twice, then question until `spend` actions are used, then accuse
    whoever `killer_for(profile_text)` names, citing the pantry key."""
    options = blackwood.accusation
    method = options.methods.index(blackwood.world.case.method) + 1
    motive = options.motives.index(blackwood.world.case.motive) + 1

    def policy(messages):
        user = messages[-1].content
        if "Time to accuse" in user:
            return Verdict(
                killer=killer_for(messages[0].content),
                method=method,
                motive=motive,
                key_clues=["ev_pantry_key", "ev_not_found", "c1"],
                reasoning="The key was in the study.",
            )
        if "Study (searched thoroughly)" not in user:
            return Move(action="search", place="the study")
        if 40 - actions_left(messages) < spend:
            return Move(action="interrogate", suspect="Hobbs", question="Where were you?")
        return Move(action="accuse")

    return policy


def gateway(blackwood, **kw):
    return Scripted(
        suspect=quiet_suspect,
        extractor=no_claims,
        detective=detective_policy(blackwood, **kw),
    )


# --- one detective ------------------------------------------------------------------------


def test_a_detective_plays_a_whole_game(blackwood):
    gw = gateway(blackwood, killer_for=lambda _s: "butler")
    d = Detective(blackwood, gw, Profile.EVIDENCE_FIRST)
    r = run(d.play())
    assert r.solved and r.full_solve
    assert r.actions_used == 18
    assert "ev_pantry_key" in r.found_evidence
    assert d.session.examined >= set(r.found_evidence)  # examined for free
    assert r.key_clues == ["ev_pantry_key"]  # unknown ids and tags dropped
    assert d.session.status == "closed"
    assert r.fallbacks == 0 and r.invalid_moves == 0


def test_bad_moves_fall_back_to_safe_ones(blackwood):
    def confused(messages):
        if "Time to accuse" in messages[-1].content:
            return "not json at all"
        return Move(action="search", place="the ballroom on the moon")

    gw = Scripted(suspect=quiet_suspect, extractor=no_claims, detective=confused)
    d = Detective(blackwood, gw, Profile.EVIDENCE_FIRST, max_steps=6)
    r = run(d.play())
    assert r.invalid_moves >= 2 and r.fallbacks >= 1
    first_fallback = next(m for m in r.moves if m.fallback)
    assert first_fallback.action == "search"
    assert first_fallback.target == d.case.scene_location_id  # the scene first
    assert d.session.status == "closed"  # still accuses, with a fallback verdict


def test_an_early_accusation_is_sent_back_once(blackwood):
    seen = []

    def hasty(messages):
        user = messages[-1].content
        if "Time to accuse" in user:
            return Verdict(killer="cook", method=1, motive=1)
        seen.append("NOTE: You have barely investigated" in user)
        return Move(action="accuse")

    gw = Scripted(suspect=quiet_suspect, extractor=no_claims, detective=hasty)
    r = run(Detective(blackwood, gw, Profile.AGGRESSIVE).play())
    assert seen == [False, True]
    assert r.actions_used == 0 and not r.solved


def test_names_resolve_to_ids():
    people = [("butler", "Mr Hobbs"), ("cook", "Mrs Agnes Pratt"), ("nephew", "Julian Ashby")]
    assert _resolve("butler", people) == "butler"
    assert _resolve("Hobbs", people) == "butler"
    assert _resolve("mrs agnes pratt", people) == "cook"
    assert _resolve("Mr Julian", people) == "nephew"
    assert _resolve("someone", people) is None
    assert _pick(2, ("a", "b", "c")) == "b"
    assert _pick("9", ("a", "b")) is None  # out of range: unclear, never option 1
    assert _pick("zzzz", ("a knife", "a rope")) is None
    assert _pick("poison in the brandy", ("a knife", "poison in the brandy decanter")) == (
        "poison in the brandy decanter"
    )


# --- the verifier ------------------------------------------------------------------------


def test_band_outcome_decides_early_only_when_certain():
    band = (0.25, 0.75)
    assert band_outcome(0, 7, 8, band) == TOO_HARD  # 1/8 at best
    assert band_outcome(0, 6, 8, band) is None  # 2/8 still possible
    assert band_outcome(7, 7, 8, band) == TOO_EASY
    assert band_outcome(1, 4, 8, band) is None  # 1/8 to 5/8
    assert band_outcome(2, 4, 8, band) == IN_BAND  # 2/8 to 6/8 either way
    assert band_outcome(3, 6, 8, band) == IN_BAND  # 3/8 to 5/8
    assert band_outcome(4, 8, 8, band) == IN_BAND


def test_an_unsolvable_case_is_rejected_without_model_calls(blackwood):
    data = blackwood.world.model_dump(mode="json")
    keep = {"ev_decanter", "ev_footprints", "ev_iou", "ev_claret", "ev_bank_letter", "ev_will_note"}
    data["evidence"] = [ev for ev in data["evidence"] if ev["id"] in keep]
    for e in data["events"]:
        if e["id"] == "e_hall_crossing":
            e["witnesses"] = []
    world = type(blackwood.world).model_validate(data)
    bundle = type(blackwood)(path=blackwood.path, world=world, covers=blackwood.covers,
                             accusation=blackwood.accusation)  # fmt: skip
    gw = Scripted()
    v = run(verify(bundle, gw, write=False))
    assert not v.accepted and v.reason.startswith("not solvable")
    assert gw.calls == [] and v.rounds == []


def test_half_the_detectives_solve_it_and_it_is_verified(blackwood, tmp_path):
    case_dir = tmp_path / "blackwood"
    shutil.copytree(blackwood.path, case_dir)
    data = json.loads((case_dir / "case.json").read_text(encoding="utf-8"))
    data["case"]["status"] = "draft"
    (case_dir / "case.json").write_text(json.dumps(data), encoding="utf-8")
    bundle = load_case_dir(case_dir)

    # Methodical and evidence-first detectives get it; the others blame the cook.
    def killer_for(system):
        return "butler" if ("methodical" in system or "trust evidence" in system) else "cook"

    events = []
    v = run(
        verify(
            bundle,
            gateway(blackwood, killer_for=killer_for),
            runs=4,
            on_progress=lambda kind, d: events.append(kind),
        )
    )
    assert v.accepted, v.reason
    assert v.final.solve_rate == 0.5
    assert v.final.clue_paths == [["ev_pantry_key"]]
    assert events[0] == "proof" and events.count("run") == 4
    assert v.meter.calls["detective"] > 0 and v.meter.calls["suspect"] > 0
    saved = json.loads((case_dir / "verification.json").read_text(encoding="utf-8"))
    assert saved["accepted"] and saved["cost"]["calls"] == v.meter.total_calls
    reloaded = load_case_dir(case_dir)
    assert reloaded.world.case.status.value == "verified"


def test_too_easy_raises_composure_then_rejects(blackwood):
    gw = gateway(blackwood, killer_for=lambda _s: "butler")
    before = killer_composure(blackwood.covers, "butler")
    v = run(verify(blackwood, gw, runs=8, max_rounds=1, write=False))
    assert not v.accepted
    assert [r.outcome for r in v.rounds] == [TOO_EASY, TOO_EASY]
    assert v.rounds[0].stopped_early and len(v.rounds[0].runs) == 7  # 7/8 > 75%: certain
    assert v.rounds[1].composure == round(before + 0.15, 3)


def test_too_easy_when_winners_barely_work(blackwood):
    # Half solve (in band by rate) but each winner spent only 12 of 40 actions.
    def killer_for(system):
        return "butler" if ("methodical" in system or "trust evidence" in system) else "cook"

    gw = gateway(blackwood, killer_for=killer_for, spend=12)
    v = run(verify(blackwood, gw, runs=4, max_rounds=0, write=False))
    assert not v.accepted and v.final.outcome == TOO_EASY


def test_false_hints_and_clue_paths():
    claims = {
        "true_a": SimpleNamespace(truth_value=True, speaker_id="cook", subject_id="cook"),
        "true_b": SimpleNamespace(truth_value=True, speaker_id="maid", subject_id="maid"),
        "lie": SimpleNamespace(truth_value=False, speaker_id="butler", subject_id="butler"),
        "seen": SimpleNamespace(truth_value=True, speaker_id="nephew", subject_id="butler"),
    }
    runs = [
        SimpleNamespace(
            session_id="s1",
            solved=True,
            key_clues=["ev_pantry_key", "lie"],
            hints=[
                {"claim_id": "lie", "conflicts_with": "true_a", "reason": "fine"},
                {"claim_id": "true_a", "conflicts_with": "true_b", "reason": "broken"},
                {"claim_id": "true_b", "conflicts_with": "ev_decanter", "reason": "broken"},
            ],
        ),
        SimpleNamespace(session_id="s2", solved=True, key_clues=["seen"], hints=[]),
        SimpleNamespace(session_id="s3", solved=False, key_clues=["ev_iou"], hints=[]),
    ]
    bad = _false_hints(runs, claims)
    assert [h["reason"] for h in bad] == ["broken", "broken"]
    proof = SimpleNamespace(killer_paths=[SimpleNamespace(id="ev_pantry_key", source="evidence")])
    assert _clue_paths(runs, claims, proof, "butler") == [
        ["ev_pantry_key", "lie:butler"],
        ["testimony:nephew"],
    ]


def test_metering_counts_calls_and_failures():
    gw = MeteredGateway(Scripted(suspect=quiet_suspect))
    run(gw.complete(Role.SUSPECT, []))
    with contextlib.suppress(LLMError):
        run(gw.complete(Role.DETECTIVE, []))
    m = gw.meter.to_dict()
    assert m["calls"] == 2 and m["failures"] == {"detective": 1}
    assert m["calls_by_model"] == {"fake/x": 1} and m["hosted_calls"] == 0


def test_a_single_clue_path_is_rejected_before_any_play(blackwood):
    data = blackwood.world.model_dump(mode="json")
    drop = {"ev_ledger", "ev_wasp_bottle"}
    data["evidence"] = [ev for ev in data["evidence"] if ev["id"] not in drop]
    for e in data["events"]:
        if e["id"] == "e_hall_crossing":
            e["witnesses"] = []
    world = type(blackwood.world).model_validate(data)
    bundle = type(blackwood)(path=blackwood.path, world=world, covers=blackwood.covers,
                             accusation=blackwood.accusation)  # fmt: skip
    proof = prove(world, blackwood.covers)
    assert proof.solvable and proof.fragile
    assert [f.id for f in proof.identifying_paths] == ["ev_pantry_key"]
    gw = Scripted()
    v = run(verify(bundle, gw, write=False))
    assert not v.accepted and v.reason.startswith("fragile") and gw.calls == []
    assert Difficulty.NORMAL is blackwood.world.case.difficulty


def test_an_unclear_verdict_never_defaults_to_the_first_suspect(blackwood):
    # The model names nobody; the detective only ever questioned the cook. The fallback
    # follows its focus, not the suspect list (where the killer, the butler, is first).
    def focused(messages):
        user = messages[-1].content
        if "Time to accuse" in user:
            return Verdict(killer="the person who did it", method=99, motive="???")
        if 40 - actions_left(messages) < 12:
            return Move(action="interrogate", suspect="cook", question="Where were you?")
        return Move(action="accuse")

    gw = Scripted(suspect=quiet_suspect, extractor=no_claims, detective=focused)
    r = run(Detective(blackwood, gw, Profile.METHODICAL).play())
    assert r.killer_named == "cook" and not r.solved
    assert r.verdict_fallbacks == ["killer", "method", "motive"]
