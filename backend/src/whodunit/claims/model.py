"""Claims: atomic, structured statements extracted from what a suspect says.

A claim's content (``ClaimSpec``) is shared by three things:
  * cover-story claims a suspect plans before questioning,
  * claims the extractor pulls out of a reply,
  * claims committed to the store, which add bookkeeping (``Claim``).

The spec's ``denies`` predicate is represented as ``modality="denied"`` on an ordinary
claim: "I never entered the study" is ``located_at study, denied``. That makes every
denial conflict the same rule: an asserted and a denied claim about the same fact.

Object meaning per predicate:
    located_at    object = location id, or several joined by "|" for vague places
                  ("around the kitchen" -> "kitchen|pantry")
    with          object = character id
    saw           object = character id seen; location_id = where they were seen
    heard         object = short description of the sound or speech
    did           object = short canonical action ("polish silver", "pour brandy")
    relationship  object = character id; detail = kind ("niece", "sweetheart")
    knows_of      object = short canonical fact ("audit", "will change")
Times are case-clock wall times; None means "at some point tonight" (unspecified).
"""

from __future__ import annotations

import re
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from whodunit.world.clock import WallTime


class Predicate(StrEnum):
    LOCATED_AT = "located_at"
    SAW = "saw"
    HEARD = "heard"
    WITH = "with"
    DID = "did"
    RELATIONSHIP = "relationship"
    KNOWS_OF = "knows_of"


class Modality(StrEnum):
    ASSERTED = "asserted"
    DENIED = "denied"


#: Predicates whose object is an entity id (checked by code); the rest are short phrases.
ENTITY_OBJECT = {Predicate.LOCATED_AT, Predicate.WITH, Predicate.SAW, Predicate.RELATIONSHIP}


class ClaimSpec(BaseModel):
    """What a claim says, without bookkeeping."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    subject_id: str
    predicate: Predicate
    object: str
    location_id: str | None = None
    detail: str | None = None
    t_start: WallTime | None = None
    t_end: WallTime | None = None
    approximate: bool = False
    """'about half past nine', 'around ten': compared with a tolerance."""
    modality: Modality = Modality.ASSERTED

    @property
    def objects(self) -> frozenset[str]:
        """The object as a set: a vague location is several location ids."""
        return frozenset(part.strip() for part in self.object.split("|") if part.strip())

    @property
    def object_key(self) -> str:
        """Normalised object for phrase predicates, so 'Polished the silver.' matches."""
        return normalize_phrase(self.object)

    @property
    def timed(self) -> bool:
        """Has any time. "Until ten" has only an end: it means up to 22:00."""
        return self.t_start is not None or self.t_end is not None


class Claim(ClaimSpec):
    """A claim as committed to the store."""

    claim_id: str
    case_id: str
    session_id: str
    speaker_id: str
    turn: int
    source_utterance: str = ""
    free_form: bool = False
    """Did not fit the vocabulary; only the LLM judge can check it."""
    truth_value: bool | None = Field(default=None)
    """Filled by comparing with the world state. Never shown to the speaking agent."""

    def spec(self) -> ClaimSpec:
        return ClaimSpec.model_validate(self.model_dump(include=set(ClaimSpec.model_fields)))


_STOP = {"the", "a", "an", "his", "her", "my", "of", "to", "in", "at", "for", "s"}
_SUFFIX = re.compile(r"(ing|ed|es|s)$")


def normalize_phrase(text: str) -> str:
    """Crude canonical form for short action/fact phrases: lowercase, no stopwords,
    light stemming, sorted words. 'Polished the silver' == 'polishing silver'."""
    words = re.findall(r"[a-z]+", text.lower())
    stems = sorted({_SUFFIX.sub("", w) or w for w in words if w not in _STOP})
    return " ".join(stems)
