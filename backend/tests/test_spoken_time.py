import pytest

from whodunit.claims.spoken_time import parse_spoken_time


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        ("nine o'clock", "21:00"),
        ("nine", "21:00"),
        ("at 9", "21:00"),
        ("seven o'clock", "19:00"),
        ("half past nine", "21:30"),
        ("a quarter past eight", "20:15"),
        ("quarter to ten", "21:45"),
        ("ten to ten", "21:50"),
        ("five minutes to ten", "21:55"),
        ("just before five minutes to ten", "21:55"),
        ("twenty-five to ten", "21:35"),
        ("twenty five to ten", "21:35"),
        ("twenty to eleven", "22:40"),
        ("ten minutes past nine", "21:10"),
        ("eight minutes past nine", "21:08"),
        ("nine minutes past eight", "20:09"),
        ("seven-thirty", "19:30"),
        ("twenty-two forty", "22:40"),  # regression: was read as 20:42
        ("twenty two forty", "22:40"),
        ("twenty-one thirty", "21:30"),
        ("nine forty-five", "21:45"),
        ("nine thirty", "21:30"),
        ("eleven", "23:00"),
        ("midnight", "00:00"),
        ("one in the morning", None),  # "morning" is not handled: better None than wrong
        ("21:30", "21:30"),
        ("9:30", "21:30"),
        ("about ten", "22:00"),
        ("around half past ten", "22:30"),
        ("shortly after eleven", "23:00"),
        ("the hour", None),
        ("later", None),
        ("", None),
    ],
)
def test_spoken_times(phrase, expected):
    assert parse_spoken_time(phrase) == expected


@pytest.mark.parametrize(
    ("phrase", "after", "expected"),
    [
        ("half past", "21:50", "22:30"),  # "ten to ten ... until half past"
        ("half past", "21:10", "21:30"),
        ("ten past", "21:55", "22:10"),
        ("quarter to", "21:50", "22:45"),
        ("half past", None, None),
    ],
)
def test_missing_hour_resolves_after_the_anchor(phrase, after, expected):
    assert parse_spoken_time(phrase, after=after) == expected
