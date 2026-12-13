"""Generation-time invariants for a world state.

Every check is a pure function ``WorldState -> list[Violation]``. Each violation names
the generation stage that produced the bad data, so the Director (Phase 4) can
regenerate only that stage.

Order matters: reference integrity runs first, and if any reference is broken the
semantic checks are skipped, because they assume every id resolves.

Invariants from the spec:
  * No character occupies two locations in overlapping time intervals.
  * Movement between non-adjacent locations takes at least one time step (per extra hop).
  * Every evidence item derives from exactly one event and is consistent with its
    participants.
  * The killer is present at the crime event; the crime leaves at least one trace.
  * Each innocent suspect has at least one secret that gives them a reason to lie.
  * Witness lists only contain characters who could see the location at that time.
Plus structural rules the above depend on (ids unique, references resolve, adjacency
symmetric, exactly one crime and one discovery, cast size within 4-8 suspects).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable
from enum import StrEnum
from itertools import combinations

from pydantic import BaseModel, ConfigDict

from whodunit.world import graph
from whodunit.world.models import EventKind, WorldState

MIN_SUSPECTS = 4
MAX_SUSPECTS = 8


class Stage(StrEnum):
    """Director generation stages, in order."""

    PREMISE = "premise"
    CAST = "cast"
    MAP = "map"
    TIMELINE = "timeline"
    CRIME = "crime"
    EVIDENCE = "evidence"


_STAGE_ORDER = {stage: i for i, stage in enumerate(Stage)}


class Violation(BaseModel):
    model_config = ConfigDict(frozen=True)

    code: str
    stage: Stage
    message: str
    entity_ids: tuple[str, ...] = ()

    def __str__(self) -> str:
        return f"[{self.stage}/{self.code}] {self.message}"


Check = Callable[[WorldState], list[Violation]]


# --- reference integrity ------------------------------------------------------------


def check_references(world: WorldState) -> list[Violation]:
    out: list[Violation] = []

    def dupes(code: str, stage: Stage, ids: Iterable[str], kind: str) -> None:
        for entity_id, count in Counter(ids).items():
            if count > 1:
                out.append(
                    Violation(
                        code=code,
                        stage=stage,
                        message=f"{kind} id {entity_id!r} is used {count} times",
                        entity_ids=(entity_id,),
                    )
                )

    def missing(stage: Stage, owner: str, ref: str, kind: str, exists: bool) -> None:
        if not exists:
            out.append(
                Violation(
                    code="unknown_reference",
                    stage=stage,
                    message=f"{owner} refers to unknown {kind} {ref!r}",
                    entity_ids=(owner, ref),
                )
            )

    dupes("duplicate_id", Stage.CAST, (c.id for c in world.characters), "character")
    dupes("duplicate_id", Stage.MAP, (loc.id for loc in world.locations), "location")
    dupes("duplicate_id", Stage.TIMELINE, (e.id for e in world.events), "event")
    dupes("duplicate_id", Stage.EVIDENCE, (ev.id for ev in world.evidence), "evidence")
    dupes("duplicate_id", Stage.CAST, (s.id for s in world.secrets), "secret")

    case = world.case
    missing(Stage.CAST, "case", case.victim_id, "victim", world.has_character(case.victim_id))
    missing(Stage.CAST, "case", case.killer_id, "killer", world.has_character(case.killer_id))
    if case.victim_id == case.killer_id:
        out.append(
            Violation(
                code="killer_is_victim",
                stage=Stage.CAST,
                message="the killer and the victim are the same character",
                entity_ids=(case.killer_id,),
            )
        )

    for loc in world.locations:
        for ref in loc.adjacency:
            missing(Stage.MAP, loc.id, ref, "location (adjacency)", world.has_location(ref))
        for ref in loc.visibility:
            missing(Stage.MAP, loc.id, ref, "location (visibility)", world.has_location(ref))
        if loc.id in loc.adjacency:
            out.append(
                Violation(
                    code="self_adjacent",
                    stage=Stage.MAP,
                    message=f"location {loc.id!r} lists itself as adjacent",
                    entity_ids=(loc.id,),
                )
            )

    for event in world.events:
        missing(
            Stage.TIMELINE,
            event.id,
            event.location_id,
            "location",
            world.has_location(event.location_id),
        )
        for who in (*event.participants, *event.witnesses):
            missing(Stage.TIMELINE, event.id, who, "character", world.has_character(who))
        if len(set(event.participants)) != len(event.participants):
            out.append(
                Violation(
                    code="duplicate_participant",
                    stage=Stage.TIMELINE,
                    message=f"event {event.id!r} lists a participant twice",
                    entity_ids=(event.id,),
                )
            )
        both = set(event.participants) & set(event.witnesses)
        if both:
            out.append(
                Violation(
                    code="witness_is_participant",
                    stage=Stage.TIMELINE,
                    message=f"event {event.id!r}: {sorted(both)} are both participant and witness",
                    entity_ids=(event.id, *sorted(both)),
                )
            )
        start = world.clock.to_minutes(event.t_start)
        end = world.clock.to_minutes(event.t_end)
        if end < start:
            out.append(
                Violation(
                    code="event_ends_before_start",
                    stage=Stage.TIMELINE,
                    message=(
                        f"event {event.id!r} runs {event.t_start}-{event.t_end}, which ends "
                        f"before it starts on a clock beginning at {world.clock.start}"
                    ),
                    entity_ids=(event.id,),
                )
            )

    for ev in world.evidence:
        missing(
            Stage.EVIDENCE, ev.id, ev.location_id, "location", world.has_location(ev.location_id)
        )
        missing(
            Stage.EVIDENCE,
            ev.id,
            ev.derived_from_event_id,
            "event",
            world.has_event(ev.derived_from_event_id),
        )
        for who in ev.implicates:
            missing(Stage.EVIDENCE, ev.id, who, "character", world.has_character(who))

    secret_ids = {s.id for s in world.secrets}
    for secret in world.secrets:
        missing(
            Stage.CAST,
            secret.id,
            secret.owner_id,
            "character (owner)",
            world.has_character(secret.owner_id),
        )
        for ref in secret.related_event_ids:
            missing(Stage.CAST, secret.id, ref, "event", world.has_event(ref))
    for character in world.characters:
        for ref in character.secrets:
            missing(Stage.CAST, character.id, ref, "secret", ref in secret_ids)

    # Character.secrets and Secret.owner_id must tell the same story.
    for secret in world.secrets:
        if not world.has_character(secret.owner_id):
            continue
        if secret.id not in world.character(secret.owner_id).secrets:
            out.append(
                Violation(
                    code="secret_owner_mismatch",
                    stage=Stage.CAST,
                    message=(
                        f"secret {secret.id!r} is owned by {secret.owner_id!r} "
                        "but not listed in that character's secrets"
                    ),
                    entity_ids=(secret.id, secret.owner_id),
                )
            )
    for character in world.characters:
        for ref in character.secrets:
            if ref in secret_ids and world.secret(ref).owner_id != character.id:
                out.append(
                    Violation(
                        code="secret_owner_mismatch",
                        stage=Stage.CAST,
                        message=(
                            f"{character.id!r} lists secret {ref!r}, "
                            f"which is owned by {world.secret(ref).owner_id!r}"
                        ),
                        entity_ids=(ref, character.id),
                    )
                )

    for rel in world.relationships:
        missing(
            Stage.CAST, "relationship", rel.from_id, "character", world.has_character(rel.from_id)
        )
        missing(Stage.CAST, "relationship", rel.to_id, "character", world.has_character(rel.to_id))
        if rel.from_id == rel.to_id:
            out.append(
                Violation(
                    code="self_relationship",
                    stage=Stage.CAST,
                    message=f"{rel.from_id!r} has a relationship with themselves",
                    entity_ids=(rel.from_id,),
                )
            )

    return out


# --- cast -------------------------------------------------------------------------------


def check_cast_size(world: WorldState) -> list[Violation]:
    n = len(world.suspects)
    if MIN_SUSPECTS <= n <= MAX_SUSPECTS:
        return []
    return [
        Violation(
            code="cast_size",
            stage=Stage.CAST,
            message=f"{n} suspects; a case needs {MIN_SUSPECTS}-{MAX_SUSPECTS}",
        )
    ]


def check_innocents_have_secrets(world: WorldState) -> list[Violation]:
    return [
        Violation(
            code="innocent_without_secret",
            stage=Stage.CAST,
            message=f"innocent suspect {c.id!r} has no secret, so no reason to lie",
            entity_ids=(c.id,),
        )
        for c in world.innocent_suspects
        if not world.secrets_of(c.id)
    ]


# --- map --------------------------------------------------------------------------------


def check_adjacency_symmetric(world: WorldState) -> list[Violation]:
    out = []
    for loc in world.locations:
        for other_id in loc.adjacency:
            if loc.id not in world.location(other_id).adjacency:
                out.append(
                    Violation(
                        code="adjacency_not_symmetric",
                        stage=Stage.MAP,
                        message=f"{loc.id!r} is adjacent to {other_id!r} but not the reverse",
                        entity_ids=(loc.id, other_id),
                    )
                )
    return out


# --- timeline ---------------------------------------------------------------------------


def check_no_double_presence(world: WorldState) -> list[Violation]:
    out = []
    for character in world.characters:
        for a, b in combinations(world.events_with(character.id), 2):
            if a.location_id == b.location_id:
                continue
            if world.event_interval(a).overlaps(world.event_interval(b)):
                out.append(
                    Violation(
                        code="double_presence",
                        stage=Stage.TIMELINE,
                        message=(
                            f"{character.id!r} is in {a.location_id!r} ({a.id}, "
                            f"{a.t_start}-{a.t_end}) and {b.location_id!r} ({b.id}, "
                            f"{b.t_start}-{b.t_end}) at the same time"
                        ),
                        entity_ids=(character.id, a.id, b.id),
                    )
                )
    return out


def check_travel_time(world: WorldState) -> list[Violation]:
    out = []
    for character in world.characters:
        events = world.events_with(character.id)
        for prev, nxt in zip(events, events[1:], strict=False):
            if prev.location_id == nxt.location_id:
                continue
            prev_iv, next_iv = world.event_interval(prev), world.event_interval(nxt)
            if prev_iv.overlaps(next_iv):
                continue  # reported by check_no_double_presence
            needed = graph.min_travel_minutes(world, prev.location_id, nxt.location_id)
            if needed is None:
                out.append(
                    Violation(
                        code="unreachable_location",
                        stage=Stage.TIMELINE,
                        message=(
                            f"{character.id!r} moves from {prev.location_id!r} to "
                            f"{nxt.location_id!r}, which is unreachable on the map"
                        ),
                        entity_ids=(character.id, prev.id, nxt.id),
                    )
                )
                continue
            gap = prev_iv.gap_until(next_iv)
            if gap < needed:
                out.append(
                    Violation(
                        code="travel_too_fast",
                        stage=Stage.TIMELINE,
                        message=(
                            f"{character.id!r} gets from {prev.location_id!r} ({prev.id}) to "
                            f"{nxt.location_id!r} ({nxt.id}) in {gap} min; needs {needed}"
                        ),
                        entity_ids=(character.id, prev.id, nxt.id),
                    )
                )
    return out


def _perceives(world: WorldState, vantage_location_id: str, event) -> bool:
    if event.kind == EventKind.SOUND:
        return graph.can_hear(world, vantage_location_id, event.location_id, event.loud)
    return graph.can_see(world, vantage_location_id, event.location_id)


def check_loud_only_on_sounds(world: WorldState) -> list[Violation]:
    return [
        Violation(
            code="loud_non_sound",
            stage=Stage.TIMELINE,
            message=f"event {e.id!r} is marked loud but is a {e.kind} event, not a sound",
            entity_ids=(e.id,),
        )
        for e in world.events
        if e.loud and e.kind != EventKind.SOUND
    ]


def check_witnesses_can_see(world: WorldState) -> list[Violation]:
    """Witnesses of a sight must see it; witnesses of a sound must hear it."""
    out = []
    for event in world.events:
        event_iv = world.event_interval(event)
        for witness in event.witnesses:
            vantage = [
                e for e in world.events_with(witness) if world.event_interval(e).overlaps(event_iv)
            ]
            if not vantage:
                out.append(
                    Violation(
                        code="witness_whereabouts_unknown",
                        stage=Stage.TIMELINE,
                        message=(
                            f"{witness!r} witnesses {event.id!r} but no event places them "
                            f"anywhere during {event.t_start}-{event.t_end}"
                        ),
                        entity_ids=(witness, event.id),
                    )
                )
            elif not any(_perceives(world, e.location_id, event) for e in vantage):
                places = sorted({e.location_id for e in vantage})
                out.append(
                    Violation(
                        code="witness_cannot_hear"
                        if event.kind == EventKind.SOUND
                        else "witness_cannot_see",
                        stage=Stage.TIMELINE,
                        message=(
                            f"{witness!r} witnesses {event.id!r} in {event.location_id!r} "
                            f"but is in {places}, which cannot see it"
                        ),
                        entity_ids=(witness, event.id),
                    )
                )
    return out


# --- crime ------------------------------------------------------------------------------


def check_crime(world: WorldState) -> list[Violation]:
    out = []
    crimes = world.events_of_kind(EventKind.CRIME)
    discoveries = world.events_of_kind(EventKind.DISCOVERY)

    if len(crimes) != 1:
        out.append(
            Violation(
                code="crime_event_count",
                stage=Stage.CRIME,
                message=f"expected exactly one crime event, found {len(crimes)}",
                entity_ids=tuple(e.id for e in crimes),
            )
        )
    if len(discoveries) != 1:
        out.append(
            Violation(
                code="discovery_event_count",
                stage=Stage.CRIME,
                message=f"expected exactly one discovery event, found {len(discoveries)}",
                entity_ids=tuple(e.id for e in discoveries),
            )
        )
    if len(crimes) != 1:
        return out

    crime = crimes[0]
    if world.case.killer_id not in crime.participants:
        out.append(
            Violation(
                code="killer_absent_from_crime",
                stage=Stage.CRIME,
                message=f"killer {world.case.killer_id!r} is not a participant in {crime.id!r}",
                entity_ids=(world.case.killer_id, crime.id),
            )
        )
    if not world.evidence_from(crime.id):
        out.append(
            Violation(
                code="crime_leaves_no_trace",
                stage=Stage.EVIDENCE,
                message=f"no evidence derives from the crime event {crime.id!r}",
                entity_ids=(crime.id,),
            )
        )
    if len(discoveries) == 1:
        discovery = discoveries[0]
        if world.event_interval(discovery).start < world.event_interval(crime).end:
            out.append(
                Violation(
                    code="discovery_before_crime",
                    stage=Stage.CRIME,
                    message=(
                        f"discovery {discovery.id!r} at {discovery.t_start} starts before the "
                        f"crime {crime.id!r} ends at {crime.t_end}"
                    ),
                    entity_ids=(discovery.id, crime.id),
                )
            )
    return out


# --- evidence ---------------------------------------------------------------------------


def check_evidence_matches_event(world: WorldState) -> list[Violation]:
    out = []
    for ev in world.evidence:
        source = world.event(ev.derived_from_event_id)
        stray = [who for who in ev.implicates if who not in source.participants]
        if stray:
            out.append(
                Violation(
                    code="evidence_implicates_non_participant",
                    stage=Stage.EVIDENCE,
                    message=(
                        f"evidence {ev.id!r} implicates {stray}, who took no part in "
                        f"its source event {source.id!r}"
                    ),
                    entity_ids=(ev.id, source.id, *stray),
                )
            )
    return out


# --- runner -----------------------------------------------------------------------------

SEMANTIC_CHECKS: tuple[Check, ...] = (
    check_cast_size,
    check_innocents_have_secrets,
    check_adjacency_symmetric,
    check_no_double_presence,
    check_travel_time,
    check_witnesses_can_see,
    check_loud_only_on_sounds,
    check_crime,
    check_evidence_matches_event,
)


def check_world(world: WorldState) -> list[Violation]:
    """Run every invariant. An empty list means the world is valid."""
    violations = check_references(world)
    if not violations:
        for check in SEMANTIC_CHECKS:
            violations.extend(check(world))
    return sorted(violations, key=lambda v: _STAGE_ORDER[v.stage])
