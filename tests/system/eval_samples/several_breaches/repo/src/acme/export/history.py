"""Keeps the numbers of past exports, for the chart in the back office."""

from dataclasses import dataclass
from datetime import date, timedelta

from acme.export.report import Summary
from acme.export.schedule import is_open


@dataclass(frozen=True)
class Night:
    day: date
    sent: int
    accepted: int
    seconds: int

    @property
    def refused(self) -> int:
        return self.sent - self.accepted


def night_of(summary: Summary) -> Night:
    return Night(
        day=summary.started.date(),
        sent=summary.sent,
        accepted=summary.accepted,
        seconds=int(summary.duration.total_seconds()),
    )


def add(nights: list[Night], new: Night, keep: int = 90) -> list[Night]:
    """The list with ``new`` in it, one entry for each day, the oldest dropped."""
    others = [night for night in nights if night.day != new.day]
    return sorted([*others, new], key=lambda night: night.day)[-keep:]


def moving_average(nights: list[Night], width: int = 7) -> list[tuple[date, float]]:
    """Accepted rows for each day, averaged over the days up to it."""
    points = []
    for index, night in enumerate(nights):
        window = nights[max(0, index - width + 1) : index + 1]
        points.append((night.day, sum(n.accepted for n in window) / len(window)))
    return points


def refusal_rate(nights: list[Night]) -> float:
    """The share of sent rows that the portal did not take, between 0 and 1."""
    sent = sum(night.sent for night in nights)
    return sum(night.refused for night in nights) / sent if sent else 0.0


def missing_days(nights: list[Night]) -> list[date]:
    """Days between the first and the last export on which the portal was open and nothing ran."""
    if not nights:
        return []
    seen = {night.day for night in nights}
    first, last = min(seen), max(seen)
    days = (first + timedelta(days=offset) for offset in range((last - first).days))
    return [day for day in days if day not in seen and is_open(day)]


def slowest(nights: list[Night], count: int = 3) -> list[Night]:
    return sorted(nights, key=lambda night: night.seconds, reverse=True)[:count]
