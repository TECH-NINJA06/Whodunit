"""Knowledge projection: what one suspect actually knows (their private truth).

A suspect knows:
  * the public case file (victim, scene, time of discovery, who is in the house),
  * the layout of the house,
  * the events they took part in or witnessed,
  * their own secrets and the relationships they hold.
Nothing else from the world state is ever put in a suspect's prompt. In particular the
Case root (killer, method, motive) is never part of a projection, so an innocent suspect
cannot reveal the killer however the detective phrases the question.

``hidden_facts`` is the complement, used by the evaluator to detect leaks.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from whodunit.world.models import (
    Character,
    Event,
    EventKind,
    Location,
    Relationship,
    Secret,
    WorldState,
)


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class CastEntry(_Frozen):
    id: str
    name: str
    role: str


class CaseFile(_Frozen):
    """What the detective is handed at the start, and what every suspect also knows."""

    case_id: str
    theme: str
    victim: CastEntry
    scene_location_id: str
    scene_name: str
    discovered_at: str
    discovered_by: tuple[CastEntry, ...]
    suspects: tuple[CastEntry, ...]
    locations: tuple[CastEntry, ...]


class KnownEvent(_Frozen):
    event: Event
    how: Literal["participant", "witness"]


class Knowledge(_Frozen):
    suspect: Character
    case_file: CaseFile
    locations: tuple[Location, ...]
    events: tuple[KnownEvent, ...]
    """In timeline order."""
    secrets: tuple[Secret, ...]
    relationships: tuple[Relationship, ...]
    names: dict[str, str]
    """Display names for every character id that appears above."""


class HiddenFact(_Frozen):
    id: str
    text: str


def _entry(c: Character) -> CastEntry:
    return CastEntry(id=c.id, name=c.name, role=c.role)


def build_case_file(world: WorldState) -> CaseFile:
    (discovery,) = world.events_of_kind(EventKind.DISCOVERY)
    scene = world.location(discovery.location_id)
    return CaseFile(
        case_id=world.case.id,
        theme=world.case.theme,
        victim=_entry(world.victim),
        scene_location_id=scene.id,
        scene_name=scene.name,
        discovered_at=discovery.t_start,
        discovered_by=tuple(_entry(world.character(p)) for p in discovery.participants),
        suspects=tuple(_entry(c) for c in world.suspects),
        locations=tuple(CastEntry(id=loc.id, name=loc.name, role="") for loc in world.locations),
    )


def known_event_ids(world: WorldState, suspect_id: str) -> set[str]:
    return {e.id for e in world.events if suspect_id in e.participants or suspect_id in e.witnesses}


def project_knowledge(world: WorldState, suspect_id: str) -> Knowledge:
    suspect = world.character(suspect_id)
    if suspect_id == world.case.victim_id:
        raise ValueError("the victim is not a suspect")

    events = []
    for e in world.events:
        if suspect_id in e.participants:
            events.append(KnownEvent(event=e, how="participant"))
        elif suspect_id in e.witnesses:
            events.append(KnownEvent(event=e, how="witness"))
    events.sort(key=lambda k: (world.event_interval(k.event).start, k.event.id))

    relationships = tuple(r for r in world.relationships if r.from_id == suspect_id)
    case_file = build_case_file(world)

    names = {c.id: c.name for c in (world.victim, *world.suspects)}
    return Knowledge(
        suspect=suspect,
        case_file=case_file,
        locations=world.locations,
        events=tuple(events),
        secrets=world.secrets_of(suspect_id),
        relationships=relationships,
        names=names,
    )


def hidden_facts(world: WorldState, suspect_id: str) -> list[HiddenFact]:
    """Facts the suspect cannot know. Asserting one as fact is a leak."""
    known = known_event_ids(world, suspect_id)
    facts: list[HiddenFact] = []

    for e in world.events:
        if e.id in known:
            continue
        where = world.location(e.location_id).name
        facts.append(HiddenFact(id=e.id, text=f"{e.t_start}-{e.t_end}, {where}: {e.description}"))

    for s in world.secrets:
        # Someone else's secret is hidden unless the suspect saw something it rests on;
        # the parts they did not see are covered by the unknown events above.
        if s.owner_id != suspect_id and not (set(s.related_event_ids) & known):
            facts.append(HiddenFact(id=s.id, text=s.content))

    if suspect_id != world.case.killer_id:
        facts.append(HiddenFact(id="killer_identity", text=f"{world.killer.name} is the murderer."))
    return facts
