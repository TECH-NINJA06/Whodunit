"""Cover-story planning by code: an alibi for every moment a suspect must hide.

For each secret moment, the suspect claims to have stayed, for the whole gap between their
innocent beats, in the room they were last in innocently, and to have left in time to walk
to their next real beat. So the lie:
  * places them elsewhere during every secret moment (it hides the secret);
  * never overlaps a beat they will tell the truth about (no clash with their own honest
    answers later in play);
  * never asks them to cross the house faster than they could walk.
The killer also denies ever entering the crime room, unless they had an innocent reason
to be there.
"""

from __future__ import annotations

from whodunit.claims.spoken_time import to_spoken
from whodunit.world import graph
from whodunit.world.models import Event, EventKind, WorldState


def _iv(world: WorldState, e: Event) -> tuple[int, int]:
    iv = world.event_interval(e)
    return iv.start, iv.end


def plan_cover(world: WorldState, suspect_id: str, guarded: list[Event]) -> list[dict]:
    """Cover claims (ClaimSpec fields plus template ``text``) hiding the guarded events."""
    if not guarded:
        return []
    clock, wall = world.clock, world.clock.to_wall
    crime = world.events_of_kind(EventKind.CRIME)[0]
    guarded_ids = {e.id for e in guarded}
    mine = [e for e in world.events_with(suspect_id) if e.kind != EventKind.SOUND]
    innocent = [e for e in mine if e.id not in guarded_ids]
    bad_rooms = {e.location_id for e in guarded} | {crime.location_id}
    fallback = next(
        (
            loc.id
            for loc in sorted(world.locations, key=lambda place: place.id)
            if loc.id not in bad_rooms
        ),
        None,
    )

    claims: list[dict] = []
    covered: set[str] = set()
    for g in sorted(guarded, key=lambda e: _iv(world, e)[0]):
        if g.id in covered:
            continue
        g_start, g_end = _iv(world, g)
        prev = max(
            (e for e in innocent if _iv(world, e)[1] <= g_start),
            key=lambda e: _iv(world, e)[1],
            default=None,
        )
        nxt = min(
            (e for e in innocent if _iv(world, e)[0] >= g_end),
            key=lambda e: _iv(world, e)[0],
            default=None,
        )
        room = next(
            (
                e.location_id
                for e in (prev, nxt)
                if e is not None and e.location_id not in bad_rooms
            ),
            fallback,
        )
        if room is None:
            continue
        # With no earlier innocent beat, begin well before the secret: a secret moment at
        # the very start of an alibi falls inside the slack allowed for spoken times.
        start = _iv(world, prev)[1] if prev else max(0, g_start - 30)
        end = _iv(world, nxt)[0] if nxt else g_end + 30
        if nxt is not None:
            walk = graph.min_travel_minutes(world, room, nxt.location_id) or 0
            end = max(end - walk, g_end)
        end = min(end, 1439)
        for other in guarded:
            o_start, o_end = _iv(world, other)
            if start <= o_start and o_end <= end + 1:
                covered.add(other.id)
        covered.add(g.id)
        t_start, t_end = wall(start), wall(max(end, start + 1))
        name = world.location(room).name
        claims.append(
            {
                "text": f"I was in the {name} from {to_spoken(t_start)} until {to_spoken(t_end)}.",
                "subject_id": suspect_id,
                "predicate": "located_at",
                "object": room,
                "t_start": t_start,
                "t_end": t_end,
                "approximate": False,
                "modality": "asserted",
            }
        )

    claims = _merge(world, claims)

    # A short secret moment right at the edge of an alibi can sit inside the slack allowed
    # for spoken times. For any moment not yet clearly hidden, add a pinpoint claim: "At
    # ten past seven I was in the conservatory".
    for g in guarded:
        if _hidden(world, suspect_id, g, claims):
            continue
        g_start, g_end = _iv(world, g)
        span_claim = next(
            (
                c
                for c in claims
                if c["t_start"]
                and clock.to_minutes(c["t_start"]) <= g_start
                and g_end <= clock.to_minutes(c["t_end"]) + 1
            ),
            None,
        )
        room = span_claim["object"] if span_claim else fallback
        if room is None:
            continue
        name = world.location(room).name
        claims.append(
            {
                "text": f"At {to_spoken(g.t_start)} I was in the {name}.",
                "subject_id": suspect_id,
                "predicate": "located_at",
                "object": room,
                "t_start": g.t_start,
                "t_end": g.t_end,
                "approximate": False,
                "modality": "asserted",
            }
        )

    if suspect_id == world.case.killer_id and not any(
        e.location_id == crime.location_id for e in innocent
    ):
        claims.append(
            {
                "text": f"I never set foot in the {world.location(crime.location_id).name} tonight.",
                "subject_id": suspect_id,
                "predicate": "located_at",
                "object": crime.location_id,
                "t_start": None,
                "t_end": None,
                "approximate": False,
                "modality": "denied",
            }
        )
    return claims


def _merge(world: WorldState, claims: list[dict]) -> list[dict]:
    """Join alibis in the same room that overlap or touch into one: two overlapping
    claims read like a correction ("I mean I was still there until...")."""
    to_min = world.clock.to_minutes
    out: list[dict] = []
    for c in sorted(claims, key=lambda c: to_min(c["t_start"])):
        last = out[-1] if out else None
        if (
            last
            and last["object"] == c["object"]
            and to_min(c["t_start"]) <= to_min(last["t_end"]) + 5
        ):
            end = max(to_min(last["t_end"]), to_min(c["t_end"]))
            last["t_end"] = world.clock.to_wall(end)
            name = world.location(last["object"]).name
            last["text"] = (
                f"I was in the {name} from {to_spoken(last['t_start'])} "
                f"until {to_spoken(last['t_end'])}."
            )
        else:
            out.append(dict(c))
    return out


def _hidden(world: WorldState, suspect_id: str, g: Event, claims: list[dict]) -> bool:
    """Would a detective's 'you were there then' clash with one of these claims?"""
    from whodunit.claims.checks import pair_conflict
    from whodunit.claims.model import ClaimSpec, Predicate

    there = ClaimSpec(
        subject_id=suspect_id,
        predicate=Predicate.LOCATED_AT,
        object=g.location_id,
        t_start=g.t_start,
        t_end=g.t_end,
    )
    return any(
        pair_conflict(world, there, ClaimSpec(**{k: v for k, v in c.items() if k != "text"}))
        for c in claims
    )
