"""The world state: the canonical, immutable ground truth of one case.

Written once by the Director (or by hand), then frozen. Every model here is
``frozen=True`` and every collection is a tuple, so nothing can mutate a loaded world
during play. Status changes produce a new object via ``model_copy(update=...)``.

Schema validation (types, ranges, id format) happens here. Cross-entity rules
(references resolve, timeline is physically possible, every innocent has a secret, ...)
live in :mod:`whodunit.world.invariants`, so they can report *all* problems at once
and say which generation stage to redo.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, PrivateAttr

from whodunit.world.clock import CaseClock, Interval, WallTime

_ID = re.compile(r"^[a-z][a-z0-9_]*$")


def _check_id(value: str) -> str:
    if not _ID.match(value):
        raise ValueError(f"ids must be lowercase snake_case, got {value!r}")
    return value


EntityId = Annotated[str, AfterValidator(_check_id)]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Difficulty(StrEnum):
    EASY = "easy"
    NORMAL = "normal"
    HARD = "hard"


class CaseStatus(StrEnum):
    DRAFT = "draft"
    VERIFIED = "verified"
    LIVE = "live"
    CLOSED = "closed"


class EventKind(StrEnum):
    MOVEMENT = "movement"
    CONVERSATION = "conversation"
    ACTIVITY = "activity"
    SOUND = "sound"
    CRIME = "crime"
    DISCOVERY = "discovery"
    OTHER = "other"


class Case(_Frozen):
    """Root node of a case."""

    id: EntityId
    seed: int | None = None
    theme: str
    difficulty: Difficulty = Difficulty.NORMAL
    victim_id: EntityId
    killer_id: EntityId
    method: str
    motive: str
    status: CaseStatus = CaseStatus.DRAFT


class Character(_Frozen):
    """A person in the case. The victim is also a Character."""

    id: EntityId
    name: str
    role: str
    personality_traits: tuple[str, ...] = ()
    speech_style: str = ""
    secrets: tuple[EntityId, ...] = ()
    """Ids of the Secrets this character owns; must agree with ``Secret.owner_id``."""
    motive_strength: float = Field(default=0.0, ge=0.0, le=1.0)


class Location(_Frozen):
    id: EntityId
    name: str
    description: str = ""
    adjacency: tuple[EntityId, ...] = ()
    """Locations reachable in one move. Must be symmetric across the map."""
    visibility: tuple[EntityId, ...] = ()
    """Locations that can be seen from here. Need not be symmetric (a window, a balcony)."""


class Event(_Frozen):
    """One entry on the timeline.

    ``participants`` are at ``location_id`` for the whole of [t_start, t_end).
    ``witnesses`` are characters elsewhere who could see it happen.
    """

    id: EntityId
    t_start: WallTime
    t_end: WallTime
    location_id: EntityId
    participants: tuple[EntityId, ...] = Field(min_length=1)
    kind: EventKind
    description: str = ""
    witnesses: tuple[EntityId, ...] = ()
    """Characters elsewhere who saw it, or for a sound event, who heard it."""
    loud: bool = False
    """Sound events only: heard anywhere in the house, not just one room away."""


class Evidence(_Frozen):
    """A physical clue. Derived from exactly one event."""

    id: EntityId
    location_id: EntityId
    kind: str
    description: str = ""
    implicates: tuple[EntityId, ...] = ()
    derived_from_event_id: EntityId
    hidden: bool = False
    dates_event: bool = False
    """Whether the clue reveals *when* its event happened (a stopped clock, a dated note).
    Most traces only prove that the implicated people were there at some point."""


class Secret(_Frozen):
    """Something a character wants to hide; the reason innocent suspects also lie."""

    id: EntityId
    owner_id: EntityId
    content: str
    related_event_ids: tuple[EntityId, ...] = ()
    shame_level: float = Field(default=0.5, ge=0.0, le=1.0)


class Relationship(_Frozen):
    from_id: EntityId
    to_id: EntityId
    kind: str
    sentiment: float = Field(default=0.0, ge=-1.0, le=1.0)


class WorldState(_Frozen):
    """The whole case. Load with :func:`whodunit.world.loader.load_world`."""

    schema_version: int = 1
    case: Case
    clock: CaseClock = CaseClock()
    characters: tuple[Character, ...]
    locations: tuple[Location, ...]
    events: tuple[Event, ...]
    evidence: tuple[Evidence, ...] = ()
    secrets: tuple[Secret, ...] = ()
    relationships: tuple[Relationship, ...] = ()

    # Lookup indexes, built once after validation. If ids are duplicated the last one
    # wins here; the invariant checker reports duplicates separately.
    _characters: dict[str, Character] = PrivateAttr(default_factory=dict)
    _locations: dict[str, Location] = PrivateAttr(default_factory=dict)
    _events: dict[str, Event] = PrivateAttr(default_factory=dict)
    _evidence: dict[str, Evidence] = PrivateAttr(default_factory=dict)
    _secrets: dict[str, Secret] = PrivateAttr(default_factory=dict)

    def model_post_init(self, __context: object) -> None:
        self._characters = {c.id: c for c in self.characters}
        self._locations = {loc.id: loc for loc in self.locations}
        self._events = {e.id: e for e in self.events}
        self._evidence = {ev.id: ev for ev in self.evidence}
        self._secrets = {s.id: s for s in self.secrets}

    # --- lookups ---------------------------------------------------------------

    def character(self, character_id: str) -> Character:
        return _get(self._characters, character_id, "character")

    def location(self, location_id: str) -> Location:
        return _get(self._locations, location_id, "location")

    def event(self, event_id: str) -> Event:
        return _get(self._events, event_id, "event")

    def evidence_item(self, evidence_id: str) -> Evidence:
        return _get(self._evidence, evidence_id, "evidence")

    def secret(self, secret_id: str) -> Secret:
        return _get(self._secrets, secret_id, "secret")

    def has_character(self, character_id: str) -> bool:
        return character_id in self._characters

    def has_location(self, location_id: str) -> bool:
        return location_id in self._locations

    def has_event(self, event_id: str) -> bool:
        return event_id in self._events

    # --- derived views ---------------------------------------------------------

    @property
    def victim(self) -> Character:
        return self.character(self.case.victim_id)

    @property
    def killer(self) -> Character:
        return self.character(self.case.killer_id)

    @property
    def suspects(self) -> tuple[Character, ...]:
        """Everyone except the victim."""
        return tuple(c for c in self.characters if c.id != self.case.victim_id)

    @property
    def innocent_suspects(self) -> tuple[Character, ...]:
        return tuple(c for c in self.suspects if c.id != self.case.killer_id)

    def events_of_kind(self, kind: EventKind) -> tuple[Event, ...]:
        return tuple(e for e in self.events if e.kind == kind)

    def events_with(self, character_id: str) -> tuple[Event, ...]:
        """Events the character took part in, in timeline order."""
        found = [e for e in self.events if character_id in e.participants]
        return tuple(sorted(found, key=lambda e: (self.event_interval(e).start, e.id)))

    def event_interval(self, event: Event) -> Interval:
        return self.clock.interval(event.t_start, event.t_end)

    def secrets_of(self, character_id: str) -> tuple[Secret, ...]:
        return tuple(s for s in self.secrets if s.owner_id == character_id)

    def evidence_from(self, event_id: str) -> tuple[Evidence, ...]:
        return tuple(ev for ev in self.evidence if ev.derived_from_event_id == event_id)


def _get[T](index: dict[str, T], key: str, kind: str) -> T:
    try:
        return index[key]
    except KeyError:
        raise KeyError(f"unknown {kind} id {key!r}") from None
