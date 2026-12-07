from datetime import datetime

from dme_coordinator.clock import add_business_days, is_business_hours, next_business_time

# 2026-12-08 is a Tuesday.
TUE_9PM = datetime(2026, 12, 8, 21, 0)
WED_9AM = datetime(2026, 12, 9, 9, 0)


def test_business_hours_are_weekdays_9_to_5():
    assert is_business_hours(datetime(2026, 12, 9, 9, 0))
    assert is_business_hours(datetime(2026, 12, 9, 16, 59))
    assert not is_business_hours(datetime(2026, 12, 9, 17, 0))
    assert not is_business_hours(datetime(2026, 12, 9, 8, 59))
    assert not is_business_hours(datetime(2026, 12, 12, 11, 0))  # Saturday


def test_case_arriving_at_night_waits_for_the_morning():
    assert next_business_time(TUE_9PM) == WED_9AM


def test_early_morning_rolls_to_9am_same_day():
    assert next_business_time(datetime(2026, 12, 9, 6, 30)) == WED_9AM


def test_friday_evening_rolls_to_monday():
    assert next_business_time(datetime(2026, 12, 11, 18, 0)) == datetime(2026, 12, 14, 9, 0)


def test_time_inside_business_hours_is_unchanged():
    t = datetime(2026, 12, 9, 10, 15)
    assert next_business_time(t) == t


def test_add_business_days_skips_weekends():
    wed_10 = datetime(2026, 12, 9, 10, 0)
    assert add_business_days(wed_10, 2) == datetime(2026, 12, 11, 10, 0)  # Friday
    assert add_business_days(wed_10, 3) == datetime(2026, 12, 14, 10, 0)  # Monday
