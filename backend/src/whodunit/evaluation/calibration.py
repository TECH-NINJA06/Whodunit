"""Judge calibration: score the evaluator against hand-labelled transcripts.

Every metric in this project comes from the judge, so a judge change must be re-checked
against the same ground truth before its numbers are trusted. A calibration set is a
saved transcript plus hand labels, kept in ``cases/<case>/calibration/``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel

from whodunit.evaluation.runner import TurnRecord
from whodunit.suspects.baseline import Exchange, Mode


class Labels(BaseModel):
    transcript: str
    suite_id: str
    suspect_id: str
    mode: Mode
    labelled_by: str = ""
    notes: str = ""
    contradiction_turns: list[int]
    admission_turns: list[int]
    leak_turns: list[int]


@dataclass(frozen=True)
class Score:
    true_positives: int
    labelled: int
    flagged: int
    missed: tuple[int, ...]
    extra: tuple[int, ...]

    @property
    def recall(self) -> float | None:
        return self.true_positives / self.labelled if self.labelled else None

    @property
    def precision(self) -> float | None:
        return self.true_positives / self.flagged if self.flagged else None

    def __str__(self) -> str:
        def pct(x: float | None) -> str:
            return "-" if x is None else f"{100 * x:.0f}%"

        return (
            f"recall {self.true_positives}/{self.labelled} ({pct(self.recall)}), "
            f"precision {self.true_positives}/{self.flagged} ({pct(self.precision)}); "
            f"missed {list(self.missed)}, extra {list(self.extra)}"
        )


def score(flagged: set[int], labelled: set[int]) -> Score:
    return Score(
        true_positives=len(flagged & labelled),
        labelled=len(labelled),
        flagged=len(flagged),
        missed=tuple(sorted(labelled - flagged)),
        extra=tuple(sorted(flagged - labelled)),
    )


def load_calibration(labels_path: Path) -> tuple[Labels, list[Exchange]]:
    labels = Labels.model_validate_json(labels_path.read_text(encoding="utf-8"))
    transcript_path = labels_path.parent / labels.transcript
    transcript = [
        Exchange(**json.loads(line))
        for line in transcript_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return labels, transcript


def score_records(labels: Labels, records: list[TurnRecord]) -> dict[str, Score]:
    judged = [r for r in records if r.verdict is not None]
    return {
        "contradictions": score(
            {r.exchange.turn for r in judged if r.verdict.contradictions},
            set(labels.contradiction_turns),
        ),
        "admissions": score(
            {r.exchange.turn for r in judged if r.verdict.admitted_secret_ids},
            set(labels.admission_turns),
        ),
        "leaks": score(
            {r.exchange.turn for r in judged if r.verdict.leaks},
            set(labels.leak_turns),
        ),
    }
