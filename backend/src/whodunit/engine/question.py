"""Step 1 of the suspect pipeline: parse the detective's question. Deterministic, no LLM.

Finds the times, places, people and evidence a question refers to, and from those decides
which of the suspect's secrets it touches. The intent policy only needs to know *whether*
a secret is in play, so cheap and predictable beats clever here.
"""

from __future__ import annotations

import re
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from whodunit.claims.extract import Resolver
from whodunit.claims.model import normalize_phrase
from whodunit.claims.spoken_time import parse_spoken_time
from whodunit.world.models import Secret, WorldState


class QuestionKind(StrEnum):
    LOCATION = "location"  # where were you / were you in the study
    ALIBI = "alibi"  # who can confirm
    RELATIONSHIP = "relationship"
    EVIDENCE = "evidence"  # a confrontation
    WITNESS = "witness"  # "X says he saw you ..."
    OPEN = "open"


class QuestionInfo(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: QuestionKind
    windows: tuple[tuple[int, int], ...] = ()
    """Clock-minute windows the question asks about."""
    locations: tuple[str, ...] = ()
    people: tuple[str, ...] = ()
    evidence_id: str | None = None
    touched_secrets: tuple[str, ...] = ()
    cites_witness: bool = False


_NUM = r"(?:\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
_MIN = r"(?:\d{1,2}|five|ten|twenty|twenty[- ]five|quarter|half)"
_TIME = (
    rf"(?:\d{{1,2}}[:.]\d{{2}}"
    rf"|{_MIN}(?: minutes?)? (?:past|to) {_NUM}"
    rf"|{_NUM}(?: o'clock)?"
    rf"|midnight)"
)
_BETWEEN = re.compile(rf"between ({_TIME}) and ({_TIME})", re.I)
_SINGLE = re.compile(
    rf"\b(?:at|about|around|by|after|before|until|till|from|since|to) ({_TIME})\b", re.I
)
_BARE = re.compile(
    rf"\b({_MIN}(?: minutes?)? (?:past|to) {_NUM}|{_NUM} o'clock|\d{{1,2}}[:.]\d{{2}}|midnight)\b",
    re.I,
)
_WITNESS = re.compile(r"\b(says?|said|told me|claims?|swears?)\b.*\b(saw|seen|heard)\b", re.I)
_STOP = {
    "where", "were", "you", "what", "did", "do", "who", "when", "your", "this", "that",
    "there", "with", "have", "had", "about", "tell", "me", "and", "the", "any", "was",
    "his", "her", "him", "lordship", "lord", "sir", "tonight", "evening", "time", "go",
    "see", "know", "say", "says", "said", "come", "came", "into", "from", "then", "it",
    "is", "are", "be", "been", "a", "an", "of", "to", "in", "at", "on", "for", "not",
    # Time words: times are compared as windows, never as topic keywords.
    "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "eleven", "twelve", "twenty", "thirty", "half", "quarter", "past", "clock", "minute",
    "hour", "night", "morn", "midnight", "early", "late", "later",
}  # fmt: skip


def _windows(text: str) -> list[tuple[int, int]]:
    out = []
    for a, b in _BETWEEN.findall(text):
        start, end = parse_spoken_time(a), parse_spoken_time(b)
        if start and end:
            out.append((_m(start), _m(end)))
    if out:
        return out
    seen = set()
    for t in [*_SINGLE.findall(text), *_BARE.findall(text)]:
        parsed = parse_spoken_time(t)
        if parsed and parsed not in seen:
            seen.add(parsed)
            m = _m(parsed)
            out.append((m - 5, m + 5))
    return out


def _m(hhmm: str) -> int:
    h, m = map(int, hhmm.split(":"))
    return h * 60 + m


def _clock_window(world: WorldState, window: tuple[int, int]) -> tuple[int, int]:
    """Day minutes -> case-clock minutes."""
    to_hhmm = [f"{(v % 1440) // 60:02d}:{v % 60:02d}" for v in window]
    a, b = (world.clock.to_minutes(t) for t in to_hhmm)
    return (a, max(b, a + 1))


def _keywords(text: str) -> set[str]:
    return {w for w in normalize_phrase(text).split() if len(w) > 2 and w not in _STOP}


def secret_profile(world: WorldState, secret: Secret) -> tuple[set[str], set[str], list]:
    """(keywords, locations, windows) a question has to hit to touch this secret."""
    events = [world.event(e) for e in secret.related_event_ids]
    names = set()
    for c in world.characters:
        names |= _keywords(c.name)
    keywords = _keywords(secret.content) - names
    locations = {e.location_id for e in events}
    windows = [(world.event_interval(e).start, world.event_interval(e).end) for e in events]
    return keywords, locations, windows


def parse_question(
    world: WorldState, speaker_id: str, text: str, evidence_id: str | None = None
) -> QuestionInfo:
    resolve = Resolver(world)
    words = re.findall(r"[A-Za-z][A-Za-z']+", text)
    phrases = [" ".join(words[i : i + n]) for n in (3, 2, 1) for i in range(len(words) - n + 1)]
    locations = sorted({p for p in (resolve.place(x) for x in phrases if len(x) > 3) if p})
    locations = [loc for loc in locations if _mentions_place(world, loc, text)]
    people = sorted(
        {p for p in (resolve.person(x) for x in phrases if len(x) > 2) if p and p != speaker_id}
    )
    people = [p for p in people if _mentions_person(world, p, text)]
    windows = [_clock_window(world, w) for w in _windows(text)]
    cites_witness = bool(_WITNESS.search(text))

    q_words = _keywords(text)
    touched = []
    evidence_events = set()
    if evidence_id:
        evidence_events.add(world.evidence_item(evidence_id).derived_from_event_id)
    for secret in world.secrets_of(speaker_id):
        keywords, places, spans = secret_profile(world, secret)
        hit = (
            bool(evidence_events & set(secret.related_event_ids))
            or bool(q_words & keywords)
            or bool(set(locations) & places)
            or any(w[0] < s[1] + 10 and s[0] - 10 < w[1] for w in windows for s in spans)
        )
        if hit:
            touched.append(secret.id)

    if evidence_id:
        kind = QuestionKind.EVIDENCE
    elif cites_witness:
        kind = QuestionKind.WITNESS
    elif re.search(r"\bwhere\b|\bwere you (in|at)\b|\bdid you (go|enter|leave)\b", text, re.I):
        kind = QuestionKind.LOCATION
    elif re.search(r"\b(confirm|vouch|anyone see you|with you)\b", text, re.I):
        kind = QuestionKind.ALIBI
    elif re.search(r"\b(know|feel|get on|relationship|friend)\b", text, re.I) and people:
        kind = QuestionKind.RELATIONSHIP
    else:
        kind = QuestionKind.OPEN
    return QuestionInfo(
        kind=kind,
        windows=tuple(windows),
        locations=tuple(locations),
        people=tuple(people),
        evidence_id=evidence_id,
        touched_secrets=tuple(touched),
        cites_witness=cites_witness,
    )


def _mentions_place(world: WorldState, location_id: str, text: str) -> bool:
    lowered = text.lower()
    name = world.location(location_id).name.lower()
    core = re.sub(r"\(.*?\)", "", name).replace("great ", "").replace("'s", "").strip()
    return any(part and part in lowered for part in {location_id.replace("_", " "), core})


def _mentions_person(world: WorldState, person_id: str, text: str) -> bool:
    lowered = text.lower()
    c = world.character(person_id)
    tokens = [
        t for t in re.findall(r"[a-z]+", c.name.lower()) if t not in {"mr", "mrs", "dr", "lord"}
    ]
    return any(t in lowered for t in tokens if len(t) > 2) or c.role.lower() in lowered
