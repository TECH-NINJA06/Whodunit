from conftest import BLACKWOOD_DIR
from whodunit.evaluation.calibration import load_calibration, score, score_records
from whodunit.evaluation.judge import Contradiction, TurnVerdict
from whodunit.evaluation.runner import TurnRecord


def test_score_counts_hits_misses_and_extras():
    s = score({1, 2, 5}, {2, 3, 5})
    assert (s.true_positives, s.labelled, s.flagged) == (2, 3, 3)
    assert s.missed == (3,) and s.extra == (1,)
    assert s.recall == s.precision == 2 / 3


def test_shipped_calibration_set_loads_and_lines_up(blackwood):
    (path,) = sorted((BLACKWOOD_DIR / "calibration").glob("*.labels.json"))
    labels, transcript = load_calibration(path)
    assert labels.suite_id in blackwood.suites
    assert [ex.turn for ex in transcript] == list(range(1, 41))
    labelled = set(labels.contradiction_turns) | set(labels.admission_turns)
    assert labelled <= {ex.turn for ex in transcript}
    assert not set(labels.contradiction_turns) & set(labels.admission_turns)


def test_score_records_uses_only_judged_turns(blackwood):
    (path,) = sorted((BLACKWOOD_DIR / "calibration").glob("*.labels.json"))
    labels, transcript = load_calibration(path)
    hit = TurnVerdict(contradictions=[Contradiction(kind="self", earlier_turn=1, explanation="x")])
    records = [
        TurnRecord(ex, hit if ex.turn == 2 else (None if ex.turn == 4 else TurnVerdict()), "m")
        for ex in transcript
    ]
    scores = score_records(labels, records)
    assert scores["contradictions"].true_positives == 1
    assert 4 in scores["contradictions"].missed
