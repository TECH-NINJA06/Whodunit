"""Truth labelling: compare a claim with the world state.

Returns True (the world confirms it), False (the world contradicts it) or None (the world
does not say). The timeline is not continuous: between events a character's location is
unknown, so many claims are honestly None.

Truth values are stored on claims for the evaluator, the verifier and the replay. They
are never put in a suspect's prompt.
"""

from __future__ import annotations

from whodunit.claims.model import ClaimSpec, Modality, Predicate
from whodunit.claims.timing import Span, clash, evening, overlap, span, tolerance
from whodunit.world import graph
from whodunit.world.models import Event, EventKind, WorldState


def _spans_of(world: WorldState, character_id: str) -> list[tuple[Event, Span]]:
    out = []
    for e in world.events_with(character_id):
        iv = world.event_interval(e)
        out.append((e, (iv.start, iv.end)))
    return out


def _located(world: WorldState, claim: ClaimSpec) -> bool | None:
    window = span(world, claim) or evening(world)
    timed = claim.timed
    tol = tolerance(claim)
    places = claim.objects
    presence = _spans_of(world, claim.subject_id)
    there = [s for e, s in presence if e.location_id in places and overlap(s, window) > 0]
    elsewhere = [s for e, s in presence if e.location_id not in places and clash(s, window, tol)]
    if claim.modality is Modality.ASSERTED:
        if timed and elsewhere:
            return False
        if there:
            return True
        return None
    # Denied: "I was not in the study (then)".
    if any(clash(s, window, tol) if timed else True for s in there):
        return False
    covered = sum(overlap(s, window) for _, s in presence if overlap(s, window) > 0)
    return True if timed and covered >= window[1] - window[0] else None


def _with(world: WorldState, claim: ClaimSpec) -> bool | None:
    window = span(world, claim) or evening(world)
    together = [
        e
        for e in world.events_with(claim.subject_id)
        if claim.object in e.participants
        and overlap((world.event_interval(e).start, world.event_interval(e).end), window) > 0
    ]
    if claim.modality is Modality.ASSERTED:
        return True if together else None
    return False if together else None


def _perceived(world: WorldState, claim: ClaimSpec, sound: bool) -> bool | None:
    window = span(world, claim) or evening(world)
    for e in world.events:
        iv = (world.event_interval(e).start, world.event_interval(e).end)
        if overlap(iv, window) == 0:
            continue
        if claim.subject_id not in e.participants and claim.subject_id not in e.witnesses:
            continue
        if (e.kind == EventKind.SOUND) != sound:
            continue
        if sound or claim.object in e.participants:
            if claim.location_id and claim.location_id != e.location_id:
                continue
            return claim.modality is Modality.ASSERTED
    if claim.modality is Modality.ASSERTED and claim.location_id and claim.timed and not sound:
        # Placed somewhere from which the claimed location cannot be seen: false.
        for e, s in _spans_of(world, claim.subject_id):
            if overlap(s, window) and not graph.can_see(world, e.location_id, claim.location_id):
                return False
    return None


def label_truth(world: WorldState, claim: ClaimSpec) -> bool | None:
    if not world.has_character(claim.subject_id):
        return None
    if claim.predicate is Predicate.LOCATED_AT:
        return _located(world, claim)
    if claim.predicate is Predicate.WITH:
        return _with(world, claim)
    if claim.predicate is Predicate.SAW:
        return _perceived(world, claim, sound=False)
    if claim.predicate is Predicate.HEARD:
        return _perceived(world, claim, sound=True)
    if claim.predicate is Predicate.RELATIONSHIP:
        held = [
            r
            for r in world.relationships
            if r.from_id == claim.subject_id and r.to_id == claim.object
        ]
        if claim.detail is None or not held:
            return None
        matches = any(claim.detail.lower() in r.kind.lower() for r in held)
        return matches if claim.modality is Modality.ASSERTED else not matches
    return None  # did / knows_of: free text, only the judge can weigh them
