"""Killer framing on Hard (spec: "Killer, question about the crime window: lie; on Hard,
redirect suspicion toward a framed suspect").

The plan is made in code, once per session, from the ground truth:

* **Target.** An innocent suspect who will tell the truth about the crime window, so the
  frame can be caught. A target whose own cover story lies about that time would blur
  the frame into their own secret. Preferred: someone a third party can vouch for then
  (the frame is breakable by testimony), then someone with a grudge against the victim
  (the frame is believable).
* **How.** If the killer's own story puts them somewhere with a line of sight to the
  scene or a room beside it at the time of the murder, the frame is a *false sighting*:
  "I saw Dr Vane in the hall at 21:35". It joins the killer's cover story as a planned
  lie, so the consistency engine keeps it straight from then on, and the replay marks it
  false. Otherwise the killer only *insinuates*: they steer suspicion toward the target
  without stating any new fact, which nothing can contradict and nothing can leak.

The frame is a lie told by the killer, never evidence, so the solvability proof still
holds: nothing left by the crime points at the target.
"""

from __future__ import annotations

from dataclasses import dataclass

from whodunit.claims.model import Modality, Predicate
from whodunit.claims.timing import overlap, span
from whodunit.claims.truth import label_truth
from whodunit.suspects.cover import CoverClaim, CoverStories, CoverStory
from whodunit.world.graph import can_see
from whodunit.world.models import EventKind, WorldState

WINDOW_MARGIN = 10
"""Minutes either side of the crime that count as 'the time of the murder'."""


@dataclass(frozen=True)
class Frame:
    target_id: str
    time: str
    """Wall time of the frame: the start of the crime."""
    sighting: CoverClaim | None = None
    """The planned false sighting, when the killer's story allows one."""
    reason: str = ""

    @property
    def kind(self) -> str:
        return "sighting" if self.sighting else "insinuation"

    def to_dict(self) -> dict[str, object]:
        return {
            "target_id": self.target_id,
            "time": self.time,
            "kind": self.kind,
            "sighting": self.sighting.model_dump(mode="json") if self.sighting else None,
            "reason": self.reason,
        }


def plan_frame(world: WorldState, covers: CoverStories) -> Frame | None:
    killer = world.case.killer_id
    crimes = world.events_of_kind(EventKind.CRIME)
    if not crimes:
        return None
    crime = min(crimes, key=lambda e: world.event_interval(e).start)
    window = world.event_interval(crime)
    lo, hi = window.start - WINDOW_MARGIN, window.end + WINDOW_MARGIN

    candidates = []
    for c in world.suspects:
        if c.id == killer or c.id not in covers.suspects:
            continue
        truthful = not _lies_about(world, covers.for_suspect(c.id), (lo, hi))
        score = 0
        if _vouched_for(world, c.id, (lo, hi)):
            score += 2
        sentiment = min(
            (r.sentiment for r in world.relationships
             if r.from_id == c.id and r.to_id == world.case.victim_id),
            default=0.0,
        )  # fmt: skip
        if sentiment < 0:
            score += 1
        candidates.append((truthful, score, -sentiment, c.id))
    if not candidates:
        return None
    candidates.sort(reverse=True)
    truthful, score, _, target = candidates[0]
    if not truthful:
        # Every innocent lies about the window themselves: a false sighting would tangle
        # with their own secret, so the killer only insinuates (no fact to catch or leak).
        return Frame(
            target_id=target,
            time=crime.t_start,
            reason=f"{target}: every innocent lies about the murder window; insinuation",
        )

    killer_cover = covers.for_suspect(killer) if killer in covers.suspects else None
    sighting = _sighting(world, killer_cover, target, crime.t_start, crime.location_id)
    how = "a false sighting" if sighting else "insinuation (no line of sight in the story)"
    return Frame(
        target_id=target,
        time=crime.t_start,
        sighting=sighting,
        reason=f"{target}: truthful about the murder window, score {score}; {how}",
    )


def framed_cover(cover: CoverStory, frame: Frame | None) -> CoverStory:
    """The killer's cover story with the planned false sighting added."""
    if frame is None or frame.sighting is None:
        return cover
    return cover.model_copy(update={"claims": (*cover.claims, frame.sighting)})


def frame_directive(world: WorldState, frame: Frame) -> str:
    name = world.character(frame.target_id).name
    if frame.sighting is not None:
        return (
            f"\nAlso steer suspicion toward {name}. When it fits, mention what your story "
            f"says you saw: {frame.sighting.text} Say it as a reluctant observation, not an "
            "accusation, and never add details beyond it."
        )
    return (
        f"\nAlso steer suspicion toward {name}: suggest, as an opinion, that the detective "
        f"ask {name} where they were around {frame.time}. Do not state any new fact about "
        f"{name}; only point the detective that way."
    )


# --- helpers ----------------------------------------------------------------------------


def _lies_about(world: WorldState, cover: CoverStory, window: tuple[int, int]) -> bool:
    for claim in cover.claims:
        s = span(world, claim)
        if s and overlap(s, window) and label_truth(world, claim) is False:
            return True
    return False


def _vouched_for(world: WorldState, suspect_id: str, window: tuple[int, int]) -> bool:
    """Someone other than the victim was with them, or saw them, in the window."""
    victim = world.case.victim_id
    for e in world.events_with(suspect_id):
        iv = world.event_interval(e)
        if overlap((iv.start, iv.end), window) <= 0:
            continue
        others = (set(e.participants) | set(e.witnesses)) - {suspect_id, victim}
        if others:
            return True
    return False


def _sighting(
    world: WorldState, cover: CoverStory | None, target: str, at: str, scene: str
) -> CoverClaim | None:
    """A false sighting of the target near the scene, seen from where the killer's story
    places them at that time; None when the story allows no line of sight."""
    if cover is None:
        return None
    killer = world.case.killer_id
    t = world.clock.to_minutes(at)
    places = [*world.location(scene).adjacency, scene]
    for claim in cover.claims:
        if claim.predicate is not Predicate.LOCATED_AT or claim.modality is not Modality.ASSERTED:
            continue
        s = span(world, claim)
        if not s or not (s[0] <= t < s[1]) or len(claim.objects) != 1:
            continue
        (vantage,) = claim.objects
        for place in places:
            if not can_see(world, vantage, place):
                continue
            spec = CoverClaim(
                subject_id=killer,
                predicate=Predicate.SAW,
                object=target,
                location_id=place,
                t_start=at,
                text=(
                    f"Around {at} I saw {world.character(target).name} in the "
                    f"{world.location(place).name}."
                ),
            )
            if label_truth(world, spec) is not True:  # a frame must be a lie
                return spec
    return None
