"""Map queries over the adjacency and visibility graphs.

Pure functions, reused later by the consistency engine's physical-invariant layer.
"""

from __future__ import annotations

from collections import deque

from whodunit.world.models import WorldState


def hops(world: WorldState, from_id: str, to_id: str) -> int | None:
    """Fewest moves from one location to another, or None if unreachable."""
    if from_id == to_id:
        return 0
    seen = {from_id}
    queue: deque[tuple[str, int]] = deque([(from_id, 0)])
    while queue:
        current, dist = queue.popleft()
        if not world.has_location(current):
            continue
        for nxt in world.location(current).adjacency:
            if nxt == to_id:
                return dist + 1
            if nxt not in seen:
                seen.add(nxt)
                queue.append((nxt, dist + 1))
    return None


def min_travel_minutes(world: WorldState, from_id: str, to_id: str) -> int | None:
    """Least time needed to get between two locations.

    Moving to an adjacent location is free; each extra hop costs one clock step.
    None if the destination is unreachable.
    """
    distance = hops(world, from_id, to_id)
    if distance is None:
        return None
    return max(0, distance - 1) * world.clock.step_minutes


def can_hear(
    world: WorldState, listener_location_id: str, source_location_id: str, loud: bool = False
) -> bool:
    """A sound carries to the same or an adjacent room; a loud one, anywhere reachable."""
    distance = hops(world, listener_location_id, source_location_id)
    if distance is None:
        return False
    return loud or distance <= 1


def can_see(world: WorldState, viewer_location_id: str, target_location_id: str) -> bool:
    """Whether someone standing in one location can see into another."""
    if viewer_location_id == target_location_id:
        return True
    return target_location_id in world.location(viewer_location_id).visibility
