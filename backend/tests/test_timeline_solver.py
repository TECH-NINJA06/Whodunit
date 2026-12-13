"""The Director's CP-SAT timeline solver."""

from whodunit.director.drafts import BeatDraft
from whodunit.director.timeline import hops_table, present_at, schedule, travel, witnesses_for
from whodunit.world.clock import CaseClock

CLOCK = CaseClock(start="18:00", step_minutes=5)
# hall - study, hall - kitchen - pantry, hall - garden; study window sees the garden.
ADJ = {
    "hall": {"study", "kitchen", "garden"},
    "study": {"hall"},
    "kitchen": {"hall", "pantry"},
    "pantry": {"kitchen"},
    "garden": {"hall"},
}
VIS = {"garden": {"study"}, "study": {"garden"}}


def beat(id, kind, room, who, around, minutes=20, **kw):
    return BeatDraft(
        id=id,
        kind=kind,
        room=room,
        participants=who,
        description=id,
        around=around,
        minutes=minutes,
        **kw,
    )


def overlap(a, b):
    return a[0] < b[1] and b[0] < a[1]


def test_travel_costs_a_step_per_extra_room():
    hops = hops_table(ADJ)
    assert travel(hops, "pantry", "study", 5) == 10  # pantry-kitchen-hall-study
    assert travel(hops, "kitchen", "hall", 5) == 0


def test_schedule_respects_people_travel_and_order():
    beats = [
        beat("dinner", "conversation", "hall", ["butler", "maid", "victim"], "19:00", 60),
        beat("polish", "activity", "pantry", ["butler"], "20:00", 20),
        beat(
            "poison", "crime", "study", ["butler"], "20:00", 5
        ),  # clashes with polish: solver moves it
        beat("found", "discovery", "study", ["maid"], "20:10", 5),
    ]
    s = schedule(beats, ADJ, VIS, CLOCK, victim_id="victim", killer_id="butler")
    assert s.problems == []
    t = s.times
    assert not overlap(t["polish"], t["poison"])
    # pantry <-> study needs 10 minutes between the butler's beats, in either order.
    gap = max(t["poison"][0] - t["polish"][1], t["polish"][0] - t["poison"][1])
    assert gap >= 10
    assert t["found"][0] >= t["poison"][1] + 20
    assert t["dinner"][1] <= t["found"][0]  # the victim was alive at dinner


def test_times_fall_on_a_five_minute_grid():
    beats = [
        beat("a", "activity", "hall", ["maid"], "19:07", 7),
        beat("poison", "crime", "study", ["butler"], "21:33", 3),
        beat("found", "discovery", "study", ["maid"], "22:11", 4),
    ]
    s = schedule(beats, ADJ, VIS, CLOCK, victim_id="victim", killer_id="butler")
    for start, end in s.times.values():
        assert start % 5 == 0 and end % 5 == 0 and end > start


def test_nobody_can_see_the_crime():
    beats = [
        beat("smoke", "activity", "garden", ["doctor"], "21:30", 30),  # garden sees the study
        beat("poison", "crime", "study", ["butler"], "21:35", 5),
        beat("found", "discovery", "study", ["maid"], "22:30", 5),
    ]
    s = schedule(beats, ADJ, VIS, CLOCK, victim_id="victim", killer_id="butler")
    assert not overlap(s.times["smoke"], s.times["poison"])
    w = witnesses_for(beats, s.times, VIS)
    assert w["poison"] == []


def test_witnesses_are_computed_from_sightlines():
    beats = [
        beat("tryst", "conversation", "garden", ["nephew", "maid"], "20:40", 30),
        beat("reading", "activity", "study", ["doctor"], "20:30", 60),
        beat(
            "cooking", "activity", "kitchen", ["cook"], "20:30", 60
        ),  # kitchen cannot see garden here
        beat("poison", "crime", "study", ["butler"], "21:45", 5),
        beat("found", "discovery", "study", ["cook"], "22:30", 5),
    ]
    s = schedule(beats, ADJ, VIS, CLOCK, victim_id="victim", killer_id="butler")
    w = witnesses_for(beats, s.times, VIS)
    assert w["tryst"] == ["doctor"]
    assert "maid" in present_at(beats, s.times, s.times["tryst"][0])


def test_unconnected_rooms_are_reported():
    adj = {**ADJ, "attic": set()}
    beats = [
        beat("a", "activity", "attic", ["maid"], "19:00"),
        beat("b", "activity", "hall", ["maid"], "20:00"),
    ]
    s = schedule(beats, adj, VIS, CLOCK, victim_id="victim", killer_id="butler")
    assert s.problems and "not connected" in s.problems[0]


def test_impossible_schedules_are_reported_not_forced():
    # Five hour-long beats for one person between 19:00 and 23:30 cannot fit with travel.
    beats = [beat(f"b{i}", "activity", room, ["maid"], "21:00", 60)
             for i, room in enumerate(["hall", "study", "garden", "pantry", "kitchen"])]  # fmt: skip
    s = schedule(beats, ADJ, VIS, CLOCK, victim_id="victim", killer_id="butler")
    assert s.times == {} and "cannot be scheduled" in s.problems[0]
