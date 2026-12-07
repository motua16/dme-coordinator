"""Business-hours arithmetic for the simulated clock.

Offices and suppliers answer the phone Mon-Fri 9:00-17:00. Times are naive
datetimes in the patient's local time (Chicago). Holidays are ignored.
"""

from datetime import datetime, time, timedelta

OPEN, CLOSE = time(9), time(17)


def is_business_hours(t: datetime) -> bool:
    return t.weekday() < 5 and OPEN <= t.time() < CLOSE


def next_business_time(t: datetime) -> datetime:
    """`t` if offices are open, otherwise the next opening time."""
    if is_business_hours(t):
        return t
    if t.weekday() < 5 and t.time() < OPEN:
        return t.replace(hour=OPEN.hour, minute=0, second=0, microsecond=0)
    day = t.date() + timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return datetime.combine(day, OPEN)


def add_business_days(t: datetime, n: int) -> datetime:
    """Same time of day, `n` weekdays later."""
    while n > 0:
        t += timedelta(days=1)
        if t.weekday() < 5:
            n -= 1
    return t
