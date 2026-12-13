"""Claim extraction: turn a suspect's reply into structured claims (EXTRACTOR role).

The extractor sees the detective's question too, because replies lean on it: "And at
ten o'clock?" / "In the pantry, sir." is a claim about 22:00.

Small models are good at reading and bad at arithmetic, so the work is split:
  * the model copies the time words it read ("twenty to eleven") and names places and
    people however it likes;
  * code turns time words into HH:MM (``spoken_time``), resolves names to ids, and drops
    or downgrades anything it cannot validate. Statements outside the vocabulary become
    free-form claims, which only the LLM judge can check, so nothing is silently lost.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

from whodunit.claims.model import ClaimSpec, Modality, Predicate
from whodunit.claims.spoken_time import parse_spoken_time
from whodunit.llm.gateway import Attempt, LLMGateway, Message
from whodunit.llm.roles import Role
from whodunit.world.models import WorldState

PredicateOrOther = Literal[
    "located_at", "saw", "heard", "with", "did", "relationship", "knows_of", "other"
]
_EMPTY = {"", "null", "none", "other", "unknown", "n/a", "-"}


class ExtractedClaim(BaseModel):
    """One claim as the model returns it, before validation."""

    subject: str = Field(description="Character id the claim is about.")
    predicate: PredicateOrOther
    object: str = Field(description="See the vocabulary for what goes here.")
    location: str | None = Field(default=None, description="Location id, for saw/heard/did.")
    detail: str | None = None
    start_words: str | None = Field(
        default=None, description="The time words for when it began, copied from the text."
    )
    end_words: str | None = Field(
        default=None, description="The time words for when it ended, copied from the text."
    )
    t_start: str | None = Field(default=None, description="Your HH:MM reading of start_words.")
    t_end: str | None = Field(default=None, description="Your HH:MM reading of end_words.")
    approximate: bool = False
    denied: bool = Field(default=False, description="True if the speaker says it is NOT so.")

    @field_validator("location", "detail", "start_words", "end_words", "t_start", "t_end")
    @classmethod
    def _blank_is_none(cls, v: str | None) -> str | None:
        return None if v is None or v.strip().lower() in _EMPTY else v.strip()


class Extraction(BaseModel):
    claims: list[ExtractedClaim] = Field(default_factory=list)


class ExtractedResult(BaseModel):
    specs: list[ClaimSpec]
    free_form: list[str]
    """Paraphrases of statements outside the vocabulary."""
    dropped: list[str]
    """Why some extracted claims were rejected or downgraded."""
    model: str = ""
    attempts: list[Attempt] = Field(default_factory=list)


SYSTEM = """You extract atomic factual claims from what a suspect says in a murder-mystery interrogation.
Return every factual statement the reply makes about who was where, when, with whom, what they
saw, heard, did or know. Do not include opinions, feelings, politeness or guesses.

PREDICATES (what goes in "object"):
- located_at: the location id where the subject was. Vague ("around the kitchen"): join candidate
  ids with |, e.g. "kitchen|pantry".
- with: the character id the subject was with.
- saw: the character id the subject saw; "location" = where that person was.
- heard: a short description of the sound or words; "location" = where it came from, if said.
- did: a short action phrase, e.g. "polish silver", "pour brandy".
- relationship: a character id; "detail" = the kind, e.g. "niece", "sweetheart", "acquaintance".
- knows_of: a short fact phrase, e.g. "audit", "debt", "will change".
- other: a factual statement that fits nothing above; object = a short paraphrase.

RULES:
- "subject" is a character id. "I" and "me" mean the speaker.
- NEGATION: if the speaker says something did NOT happen, set "denied": true and keep the same
  predicate and object as the positive version. "I never went into the study" = located_at study,
  denied. "I know nothing of any debt" = knows_of debt, denied. "I hardly know him" = relationship
  denied.
- TIMES: copy the exact time words into start_words / end_words ("twenty to eleven", "half past",
  "nine o'clock") and also give your HH:MM reading in t_start / t_end. A moment ("at ten") has
  only a start. "Until ten" with no start has only an end. approximate = true for "about",
  "around", "just before", "shortly after".
- If the reply leaves the time or place implicit, take it from the detective's question.
- Use the ids from the tables. Write null for anything not stated.

EXAMPLE (ids from another house):
Question: "And at ten o'clock?"
Reply: "In the scullery, sir, scrubbing pots with Agnes until a quarter past. I never set foot in
the ballroom."
Claims:
{"subject": "groom", "predicate": "located_at", "object": "scullery", "start_words": "ten o'clock", "end_words": "a quarter past", "t_start": "22:00", "t_end": "22:15"}
{"subject": "groom", "predicate": "with", "object": "agnes", "start_words": "ten o'clock", "end_words": "a quarter past", "t_start": "22:00", "t_end": "22:15"}
{"subject": "groom", "predicate": "did", "object": "scrub pots", "start_words": "ten o'clock", "t_start": "22:00"}
{"subject": "groom", "predicate": "located_at", "object": "ballroom", "denied": true}"""


def _tables(world: WorldState) -> str:
    people = "\n".join(f"- {c.id}: {c.name} ({c.role})" for c in world.characters)
    places = "\n".join(f"- {loc.id}: {loc.name}" for loc in world.locations)
    return f"CHARACTERS:\n{people}\n\nLOCATIONS:\n{places}"


def build_extraction_messages(
    world: WorldState, speaker_id: str, question: str, reply: str
) -> list[Message]:
    speaker = world.character(speaker_id)
    user = f"""{_tables(world)}

SPEAKER: {speaker.id} ({speaker.name})

DETECTIVE'S QUESTION: {question}

SUSPECT'S REPLY: {reply}"""
    return [Message(role="system", content=SYSTEM), Message(role="user", content=user)]


# --- resolving names to ids ------------------------------------------------------------

_TITLES = re.compile(r"\b(the|mr|mrs|miss|ms|dr|doctor|lord|lady|sir|master|young)\b\.?")


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]+", _TITLES.sub(" ", text.lower())))


class Resolver:
    """Maps what the model wrote ('Mrs Pratt', 'the linen room', 'Dining Room') to ids."""

    def __init__(self, world: WorldState):
        self._people = {c.id: c for c in world.characters}
        self._places = {loc.id: loc for loc in world.locations}

    def _resolve(self, text: str, table: dict, extra_words) -> str | None:
        raw = text.strip().lower()
        if raw in table:
            return raw
        snake = re.sub(r"[^a-z0-9]+", "_", _TITLES.sub(" ", raw)).strip("_")
        if snake in table:
            return snake
        words = _words(text)
        if not words:
            return None
        best, best_score = None, 0
        for key, entity in table.items():
            score = len(words & (_words(entity.name) | set(key.split("_")) | extra_words(entity)))
            if score > best_score:
                best, best_score = key, score
            elif score == best_score:
                best = None if score else best  # ambiguous
        return best if best_score else None

    def person(self, text: str) -> str | None:
        return self._resolve(text, self._people, lambda c: _words(c.role))

    def place(self, text: str) -> str | None:
        return self._resolve(text, self._places, lambda loc: set())

    def places(self, text: str) -> str | None:
        """A '|'-joined set of places; None if any part is unknown."""
        parts = [self.place(p) for p in text.split("|") if p.strip()]
        if not parts or any(p is None for p in parts):
            return None
        return "|".join(dict.fromkeys(parts))  # dedupe, keep order


# --- times -----------------------------------------------------------------------------


def _clock(value: str | None) -> str | None:
    """The model's own HH:MM, read as an evening time."""
    if value is None:
        return None
    m = re.match(r"^(\d{1,2}):(\d{2})$", value.strip())
    if not m:
        return None
    return parse_spoken_time(f"{int(m.group(1))}:{m.group(2)}")


def _times(item: ExtractedClaim) -> tuple[str | None, str | None]:
    start = parse_spoken_time(item.start_words) if item.start_words else None
    start = start or _clock(item.t_start)
    end = parse_spoken_time(item.end_words, after=start) if item.end_words else None
    end = end or _clock(item.t_end)
    return start, end  # "until ten" keeps only its end: it means up to 22:00


# --- normalisation ---------------------------------------------------------------------


def normalize(world: WorldState, speaker_id: str, raw: Extraction) -> ExtractedResult:
    resolve = Resolver(world)
    specs: list[ClaimSpec] = []
    free: list[str] = []
    dropped: list[str] = []
    speaker_words = {"i", "me", "myself", "speaker", "self"}

    for item in raw.claims:
        if item.predicate == "other":
            free.append(item.object)
            continue
        predicate = Predicate(item.predicate)
        subject = (
            speaker_id
            if item.subject.strip().lower() in speaker_words
            else resolve.person(item.subject)
        )
        if subject is None:
            dropped.append(f"unknown subject {item.subject!r}")
            free.append(f"{item.subject} {item.predicate} {item.object}")
            continue

        obj: str | None = item.object.strip()
        if predicate is Predicate.LOCATED_AT:
            obj = resolve.places(item.object)
        elif predicate in {Predicate.WITH, Predicate.SAW, Predicate.RELATIONSHIP}:
            obj = resolve.person(item.object)
        location = resolve.place(item.location) if item.location else None
        if obj is None:
            dropped.append(f"unknown {predicate.value} object {item.object!r}")
            free.append(f"{subject} {item.predicate} {item.object}")
            continue
        if predicate in {Predicate.WITH, Predicate.SAW} and obj == subject:
            dropped.append(f"{subject} {predicate.value} themselves")
            continue

        t_start, t_end = _times(item)
        try:
            specs.append(
                ClaimSpec(
                    subject_id=subject,
                    predicate=predicate,
                    object=obj,
                    location_id=location,
                    detail=item.detail,
                    t_start=t_start,
                    t_end=t_end,
                    approximate=item.approximate,
                    modality=Modality.DENIED if item.denied else Modality.ASSERTED,
                )
            )
        except ValidationError as exc:
            dropped.append(f"invalid claim: {exc.errors()[0]['msg']}")
    return ExtractedResult(specs=_dedupe(specs), free_form=free, dropped=dropped)


def _dedupe(specs: list[ClaimSpec]) -> list[ClaimSpec]:
    seen, out = set(), []
    for s in specs:
        key = s.model_dump_json()
        if key not in seen:
            seen.add(key)
            out.append(s)
    return out


COVERAGE_HINT = (
    "Your previous extraction of this reply returned no location claims, but the reply "
    "names places and times. Extract every place the speaker says anyone was, with times."
)


def coverage_gap(world: WorldState, reply: str, result: ExtractedResult) -> bool:
    """The reply names a place and a time, yet no location claim came out: the extractor
    probably missed something, and the checks would be blind to it."""
    from whodunit.engine.question import _mentions_place, _windows

    if any(s.predicate is Predicate.LOCATED_AT for s in result.specs):
        return False
    names_place = any(_mentions_place(world, loc.id, reply) for loc in world.locations)
    return names_place and bool(_windows(reply))


async def extract_claims(
    gateway: LLMGateway,
    world: WorldState,
    speaker_id: str,
    question: str,
    reply: str,
    *,
    hint: str | None = None,
) -> ExtractedResult:
    messages = build_extraction_messages(world, speaker_id, question, reply)
    if hint:
        messages = [*messages, Message(role="user", content=hint)]
    response = await gateway.complete(
        Role.EXTRACTOR, messages, response_model=Extraction, max_tokens=2_000
    )
    assert response.parsed is not None
    result = normalize(world, speaker_id, response.parsed)
    return result.model_copy(update={"model": response.model, "attempts": list(response.attempts)})


async def extract_with_coverage(
    gateway: LLMGateway, world: WorldState, speaker_id: str, question: str, reply: str
) -> ExtractedResult:
    """Extract, and if the result misses places the reply clearly names, try once more."""
    first = await extract_claims(gateway, world, speaker_id, question, reply)
    if not coverage_gap(world, reply, first):
        return first
    second = await extract_claims(gateway, world, speaker_id, question, reply, hint=COVERAGE_HINT)
    best = second if len(second.specs) > len(first.specs) else first
    return best.model_copy(update={"attempts": [*first.attempts, *second.attempts]})
