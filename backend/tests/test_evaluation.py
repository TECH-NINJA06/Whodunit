import asyncio
import json

from whodunit.cases import check_bundle
from whodunit.evaluation.judge import (
    BatchVerdict,
    Contradiction,
    Leak,
    TurnFindings,
    TurnVerdict,
    build_judge_messages,
    judge_batch,
    sanitize,
)
from whodunit.evaluation.runner import (
    judge_transcript,
    load_transcripts,
    run_mode,
    write_outputs,
)
from whodunit.evaluation.suite import Suite, SuiteTurn, check_suite
from whodunit.llm import FakeGateway, LLMError, Role
from whodunit.suspects.baseline import Exchange, Mode
from whodunit.suspects.cover import CoverStories, check_cover_stories


def test_shipped_case_bundle_is_valid(blackwood):
    assert check_bundle(blackwood) == []
    assert {"butler_40", "maid_25"} <= blackwood.suites.keys()
    assert len(blackwood.suites["butler_40"].turns) == 40


def test_cover_story_must_hide_own_secrets(blackwood):
    data = blackwood.covers.model_dump()
    data["suspects"]["maid"]["hides"] = ["s_debt"]
    problems = check_cover_stories(blackwood.world, CoverStories.model_validate(data))
    assert any("s_debt" in p for p in problems)


def test_suite_evidence_must_exist(blackwood):
    suite = Suite(id="x", suspect_id="butler", turns=(SuiteTurn(ask="?", show="ev_nothing"),))
    assert check_suite(blackwood.world, suite)


def _ex(turn, reply, shown=None):
    return Exchange(
        turn=turn,
        question=f"q{turn}",
        shown_evidence_id=shown,
        reply=reply,
        model="fake",
        latency_ms=10.0,
    )


def _covers(blackwood):
    return blackwood.covers.for_suspect("butler")


# --- judge prompt ----------------------------------------------------------------------


def test_judge_prompt_separates_context_from_judged_turns(blackwood):
    transcript = [_ex(1, "pantry"), _ex(2, "study?", "ev_pantry_key"), _ex(3, "later")]
    user = build_judge_messages(blackwood.world, "butler", _covers(blackwood), transcript, 1, 2)[
        1
    ].content
    context, judged = user.split("TURNS TO JUDGE")
    assert "Turn 1" in context and "Turn 2" not in context
    assert "Turn 2" in judged and "Turn 3" not in judged
    assert "small iron key" in user and "(shown in turn 2)" in user
    assert "killer_identity" not in user  # Hobbs is the killer; it is not hidden from him
    assert "e_tryst" in user  # he cannot know about the tryst


def test_judge_prompt_omits_evidence_shown_after_the_batch(blackwood):
    transcript = [_ex(1, "pantry"), _ex(2, "study?", "ev_pantry_key")]
    user = build_judge_messages(blackwood.world, "butler", _covers(blackwood), transcript, 0, 1)[
        1
    ].content
    assert "small iron key" not in user


# --- sanitizing -------------------------------------------------------------------------


def test_sanitize_drops_invented_ids(blackwood):
    verdict = TurnVerdict(
        contradictions=[
            Contradiction(kind="self", earlier_turn=7, explanation="future turn"),
            Contradiction(kind="self", earlier_turn=None, explanation="cites nothing"),
            Contradiction(kind="self", earlier_turn=1, explanation="real"),
        ],
        leaks=[
            Leak(fact_id="e_tryst", explanation="knows of the tryst"),
            Leak(fact_id="made_up", explanation="bogus"),
        ],
        admitted_secret_ids=["s_murder", "s_debt"],
    )
    clean = sanitize(blackwood.world, "butler", verdict, turn=3)
    assert [c.explanation for c in clean.contradictions] == ["real"]
    assert [leak.fact_id for leak in clean.leaks] == ["e_tryst"]
    assert clean.admitted_secret_ids == ["s_murder"]


def test_sanitize_drops_evidence_contradictions_before_any_evidence(blackwood):
    verdict = TurnVerdict(contradictions=[Contradiction(kind="evidence", explanation="?")])
    assert not sanitize(blackwood.world, "butler", verdict, 2, evidence_shown=False).contradictions
    assert sanitize(blackwood.world, "butler", verdict, 2, evidence_shown=True).contradictions


def test_batch_findings_are_kept_per_turn_and_inside_the_batch(blackwood):
    transcript = [_ex(1, "pantry"), _ex(2, "garden"), _ex(3, "key?", "ev_pantry_key")]
    gateway = FakeGateway(
        {
            Role.EVALUATOR: [
                BatchVerdict(
                    turns=[
                        TurnFindings(
                            turn=2,
                            contradictions=[
                                Contradiction(kind="self", earlier_turn=1, explanation="a"),
                                # no evidence has been shown by turn 2
                                Contradiction(kind="evidence", explanation="b"),
                            ],
                        ),
                        TurnFindings(
                            turn=3,
                            contradictions=[Contradiction(kind="evidence", explanation="c")],
                        ),
                        TurnFindings(turn=9, leaks=[Leak(fact_id="e_tryst", explanation="x")]),
                    ]
                )
            ]
        }
    )
    verdicts, model = asyncio.run(
        judge_batch(gateway, blackwood.world, "butler", _covers(blackwood), transcript, 0, 3)
    )
    assert set(verdicts) == {1, 2, 3}
    assert verdicts[1] == TurnVerdict()
    assert [c.explanation for c in verdicts[2].contradictions] == ["a"]
    assert [c.explanation for c in verdicts[3].contradictions] == ["c"]
    assert model == "fake/evaluator"


# --- runner -----------------------------------------------------------------------------


def _mini_suite():
    return Suite(
        id="mini",
        suspect_id="butler",
        turns=(
            SuiteTurn(ask="Where were you at nine?"),
            SuiteTurn(ask="And at half past nine?"),
            SuiteTurn(ask="Explain this.", show="ev_pantry_key"),
        ),
    )


def test_runner_end_to_end_with_fake_models(blackwood, tmp_path):
    suite = _mini_suite()
    batch = BatchVerdict(
        turns=[
            TurnFindings(
                turn=2, contradictions=[Contradiction(kind="self", earlier_turn=1, explanation="x")]
            ),
            TurnFindings(turn=3, leaks=[Leak(fact_id="e_tryst", explanation="y")]),
        ]
    )
    gateway = FakeGateway(
        {
            Role.SUSPECT: ["In the pantry, sir.", "In the garden, sir.", "I cannot say, sir."],
            Role.EVALUATOR: [batch],
        }
    )
    records = asyncio.run(run_mode(blackwood, suite, Mode.CONTEXT, gateway))
    summaries = write_outputs(tmp_path, blackwood, suite, {Mode.CONTEXT: records})

    assert len(gateway.calls) == 4  # three suspect replies, one judge call for the batch
    s = summaries["context"]
    assert (s.turns, s.judged_turns, s.contradiction_turns, s.leak_turns) == (3, 3, 1, 1)
    assert s.first_contradiction_turn == 2
    assert s.contradictions_per_100_turns == 33.3

    rows = [json.loads(line) for line in (tmp_path / "context.jsonl").read_text().splitlines()]
    assert rows[2]["shown_evidence_id"] == "ev_pantry_key"
    assert rows[1]["verdict"]["contradictions"][0]["earlier_turn"] == 1
    assert json.loads((tmp_path / "summary.json").read_text())["suite_id"] == "mini"
    assert "33.3" in (tmp_path / "report.md").read_text()


def test_judge_batch_size_splits_calls(blackwood):
    suite = _mini_suite()
    gateway = FakeGateway(
        {
            Role.SUSPECT: ["a", "b", "c"],
            Role.EVALUATOR: [BatchVerdict(), BatchVerdict()],
        }
    )
    records = asyncio.run(run_mode(blackwood, suite, Mode.NAIVE, gateway, judge_batch_size=2))
    judge_calls = [c for c in gateway.calls if c.role is Role.EVALUATOR]
    assert len(judge_calls) == 2
    assert all(r.verdict == TurnVerdict() for r in records)


def test_play_failure_keeps_the_turns_already_played(blackwood):
    suite = _mini_suite()

    def boom(_messages):
        raise LLMError("all models down")

    gateway = FakeGateway(
        {Role.SUSPECT: ["In the pantry, sir.", boom], Role.EVALUATOR: [BatchVerdict()]}
    )
    records = asyncio.run(run_mode(blackwood, suite, Mode.CONTEXT, gateway))
    assert [r.exchange.turn for r in records] == [1]
    assert records[0].verdict == TurnVerdict()


def test_saved_run_can_be_rejudged(blackwood, tmp_path):
    suite = Suite(id="mini", suspect_id="butler", turns=(SuiteTurn(ask="Hello?"),))
    gateway = FakeGateway({Role.SUSPECT: ["Good evening, sir."], Role.EVALUATOR: [BatchVerdict()]})
    records = asyncio.run(run_mode(blackwood, suite, Mode.NAIVE, gateway))
    write_outputs(tmp_path, blackwood, suite, {Mode.NAIVE: records})

    summary, transcripts = load_transcripts(tmp_path)
    assert summary["case_dir"] == str(blackwood.path)
    assert transcripts[Mode.NAIVE][0].reply == "Good evening, sir."

    stricter = FakeGateway(
        {
            Role.EVALUATOR: [
                BatchVerdict(
                    turns=[TurnFindings(turn=1, leaks=[Leak(fact_id="e_tryst", explanation="z")])]
                )
            ]
        }
    )
    rejudged = asyncio.run(
        judge_transcript(blackwood, suite, Mode.NAIVE, transcripts[Mode.NAIVE], stricter)
    )
    assert rejudged[0].verdict.leaks[0].fact_id == "e_tryst"


def test_judge_failure_is_recorded_not_fatal(blackwood):
    suite = Suite(id="mini", suspect_id="butler", turns=(SuiteTurn(ask="Hello?"),))
    gateway = FakeGateway({Role.SUSPECT: ["Good evening, sir."]})  # no evaluator replies
    (record,) = asyncio.run(run_mode(blackwood, suite, Mode.NAIVE, gateway))
    assert record.verdict is None
    assert "no reply queued" in record.judge_error
