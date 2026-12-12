import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from whodunit.world.clock import MINUTES_PER_DAY, CaseClock, Interval

clock = CaseClock(start="18:00")


def test_evening_runs_past_midnight():
    assert clock.to_minutes("18:00") == 0
    assert clock.to_minutes("23:05") == 305
    assert clock.to_minutes("00:30") == 390
    assert clock.to_minutes("00:30") > clock.to_minutes("23:59")


@pytest.mark.parametrize("bad", ["24:00", "9:00", "12:60", "noon", "", "12:00:00"])
def test_rejects_malformed_wall_times(bad):
    with pytest.raises(ValueError):
        clock.to_minutes(bad)
    with pytest.raises(ValidationError):
        CaseClock(start=bad)


@given(
    start=st.integers(0, MINUTES_PER_DAY - 1),
    minutes=st.integers(0, MINUTES_PER_DAY - 1),
)
def test_wall_and_minutes_round_trip(start, minutes):
    c = CaseClock(start=f"{start // 60:02d}:{start % 60:02d}")
    assert c.to_minutes(c.to_wall(minutes)) == minutes


def test_point_event_occupies_its_minute():
    point = Interval.from_minutes(10, 10)
    assert point.overlaps(Interval.from_minutes(10, 20))
    assert not point.overlaps(Interval.from_minutes(11, 20))


def test_touching_intervals_do_not_overlap():
    assert not Interval.from_minutes(0, 10).overlaps(Interval.from_minutes(10, 20))
    assert Interval.from_minutes(0, 10).gap_until(Interval.from_minutes(10, 20)) == 0


def test_interval_rejects_reversed_bounds():
    with pytest.raises(ValueError):
        Interval.from_minutes(20, 10)


intervals = st.tuples(st.integers(0, 600), st.integers(0, 120)).map(
    lambda t: Interval.from_minutes(t[0], t[0] + t[1])
)


@given(intervals, intervals)
def test_overlap_is_symmetric_and_matches_minute_sets(a, b):
    assert a.overlaps(b) == b.overlaps(a)
    minutes_a = set(range(a.start, a.end))
    minutes_b = set(range(b.start, b.end))
    assert a.overlaps(b) == bool(minutes_a & minutes_b)
