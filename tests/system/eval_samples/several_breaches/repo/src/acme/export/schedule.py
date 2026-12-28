"""When the export runs: once a night, and not on days the portal is closed."""

from datetime import date, datetime, time, timedelta

START = time(hour=2, minute=30)
CLOSED_WEEKDAYS = frozenset({6})
CLOSED_DAYS = frozenset({(1, 1), (12, 25), (12, 26)})


def is_open(day: date) -> bool:
    return day.weekday() not in CLOSED_WEEKDAYS and (day.month, day.day) not in CLOSED_DAYS


def next_run(now: datetime) -> datetime:
    """The next start after ``now``, in the time zone of ``now``."""
    candidate = datetime.combine(now.date(), START, tzinfo=now.tzinfo)
    if candidate <= now:
        candidate += timedelta(days=1)
    while not is_open(candidate.date()):
        candidate += timedelta(days=1)
    return candidate


def runs_between(first: date, last: date) -> int:
    """How many nights the export runs, both days included."""
    days = (last - first).days + 1
    return sum(is_open(first + timedelta(days=offset)) for offset in range(max(days, 0)))
