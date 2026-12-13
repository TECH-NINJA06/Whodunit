"""Deterministic parsing of spoken times ("twenty to eleven", "half past nine").

Small models are unreliable at clock arithmetic, so the extractor copies the time words
and this parser turns them into case-clock HH:MM. Everything is read as evening: an hour
from 6 to 11 is pm, 12 is midnight, and 1 to 5 are the small hours after midnight.
"""

from __future__ import annotations

import re

_UNITS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
}  # fmt: skip
_FRACTIONS = {"quarter": 15, "half": 30}
_HEDGES = (
    r"\b(about|around|approximately|roughly|nearly|almost|just|shortly|exactly|precisely|"
    r"some|a|at|by|until|till|til|from|since|before|after|gone|the|of|the evening|"
    r"in the evening|at night|tonight|pm|p\.m\.|o'clock|oclock|o clock|hours?)\b"
)


def _number(text: str) -> int | None:
    """'twenty-five' -> 25, '7' -> 7, 'ten' -> 10."""
    text = text.strip().replace("-", " ")
    if text.isdigit():
        return int(text)
    total = 0
    for word in text.split():
        if word not in _UNITS:
            return None
        total += _UNITS[word]
    return total or None


def _evening_hour(hour: int) -> int | None:
    if hour == 12 or hour == 0 or hour == 24:
        return 0
    if 1 <= hour <= 5:
        return hour  # after midnight
    if 6 <= hour <= 11:
        return hour + 12
    if 13 <= hour <= 23:
        return hour
    return None


def _fmt(hour: int, minute: int) -> str:
    return f"{hour % 24:02d}:{minute:02d}"


_RELATIVE = re.compile(
    r"^(?P<amount>[a-z0-9\- ]+?)\s*(?:minutes?\s+)?(?P<dir>past|after|to|before|till)\s*(?P<hour>[a-z0-9\- ]*)$"
)


def parse_spoken_time(phrase: str, *, after: str | None = None) -> str | None:
    """Parse a spoken time into evening HH:MM, or None if it is not a time.

    ``after`` (HH:MM) resolves a missing hour: "until half past", said after starting at
    21:50, means 22:30.
    """
    text = phrase.lower().strip()
    if not text:
        return None
    if "midnight" in text:
        return "00:00"
    # Already a clock time: 21:30, 9:30, 9.30
    m = re.search(r"\b(\d{1,2})[:.](\d{2})\b", text)
    if m:
        hour, minute = int(m.group(1)), int(m.group(2))
        h = _evening_hour(hour)
        return _fmt(h, minute) if h is not None and minute < 60 else None
    text = re.sub(_HEDGES, " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return None

    rel = _RELATIVE.match(text)
    if rel:
        amount_text = rel.group("amount").strip()
        amount = _FRACTIONS.get(amount_text, _number(amount_text))
        if amount is None or amount >= 60:
            return None
        hour_text = rel.group("hour").strip()
        direction = rel.group("dir")
        if hour_text:
            hour = _number(hour_text)
            if hour is None:
                return None
            h = _evening_hour(hour)
            if h is None:
                return None
        else:
            h = _next_hour_for(amount, direction, after)
            if h is None:
                return None
        if direction in {"past", "after"}:
            return _fmt(h, amount)
        return _fmt(h - 1, 60 - amount)

    # "nine thirty", "seven-thirty", "twenty-two forty": try the longest valid hour first,
    # so "twenty two forty" is 22:40, not 20 and "two forty".
    parts = text.replace("-", " ").split()
    for cut in range(len(parts) - 1, 0, -1):
        hour = _number(" ".join(parts[:cut]))
        minute = _number(" ".join(parts[cut:]))
        if hour is not None and hour <= 23 and minute is not None and minute < 60:
            h = _evening_hour(hour)
            if h is not None:
                return _fmt(h, minute)
    hour = _number(text)
    if hour is not None:
        h = _evening_hour(hour)
        return _fmt(h, 0) if h is not None else None
    return None


_HOUR_WORDS = ["twelve", "one", "two", "three", "four", "five", "six", "seven", "eight",
               "nine", "ten", "eleven"]  # fmt: skip
_MIN_WORDS = {5: "five", 10: "ten", 20: "twenty", 25: "twenty-five"}


def to_spoken(hhmm: str) -> str:
    """'21:30' -> 'half past nine'; '21:55' -> 'five to ten'; '21:07' -> '9:07'."""
    h, m = map(int, hhmm.split(":"))
    word = _HOUR_WORDS[h % 12]
    nxt = _HOUR_WORDS[(h + 1) % 12]
    if m == 0:
        return "midnight" if h == 0 else f"{word} o'clock"
    if m == 15:
        return f"a quarter past {word}"
    if m == 30:
        return f"half past {word}"
    if m == 45:
        return f"a quarter to {nxt}"
    if m in _MIN_WORDS:
        return f"{_MIN_WORDS[m]} past {word}"
    if 60 - m in _MIN_WORDS:
        return f"{_MIN_WORDS[60 - m]} to {nxt}"
    return f"{h % 12 or 12}:{m:02d}"


def _next_hour_for(amount: int, direction: str, after: str | None) -> int | None:
    """The hour that makes '<amount> past/to' fall first after the anchor."""
    if after is None:
        return None
    ah, am = map(int, after.split(":"))
    anchor = ah * 60 + am
    for offset in range(0, 25):
        hour = (ah + offset) % 24
        minutes = hour * 60 + amount if direction in {"past", "after"} else hour * 60 - amount
        # compare on the evening clock (wrap past midnight)
        if (minutes - anchor) % (24 * 60) < 12 * 60 and (minutes - anchor) % (24 * 60) > 0:
            return hour
    return None
