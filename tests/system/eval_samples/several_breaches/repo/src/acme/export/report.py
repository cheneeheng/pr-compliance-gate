"""The summary that the back office shows after an export."""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta

from acme.export.rows import Problem


@dataclass(frozen=True)
class Summary:
    started: datetime
    ended: datetime
    sent: int
    accepted: int
    problems: tuple[Problem, ...]

    @property
    def duration(self) -> timedelta:
        return self.ended - self.started

    @property
    def complete(self) -> bool:
        return self.sent == self.accepted and not self.problems


def _duration(value: timedelta) -> str:
    seconds = int(value.total_seconds())
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    parts = [(hours, "h"), (minutes, "min"), (seconds, "s")]
    return " ".join(f"{amount} {unit}" for amount, unit in parts if amount) or "0 s"


def _problem_lines(problems: tuple[Problem, ...], limit: int = 5) -> list[str]:
    """The most frequent problems, counted by column and message."""
    counted = Counter((problem.column, problem.message) for problem in problems)
    lines = [f"- {column} {message}: {n}" for (column, message), n in counted.most_common(limit)]
    hidden = len(counted) - len(lines)
    return [*lines, f"- and {hidden} more kinds"] if hidden > 0 else lines


def as_text(summary: Summary) -> str:
    state = "complete" if summary.complete else "incomplete"
    lines = [
        f"Export of {summary.started:%Y-%m-%d}: {state}",
        f"Rows sent: {summary.sent}",
        f"Rows accepted: {summary.accepted}",
        f"Duration: {_duration(summary.duration)}",
    ]
    if summary.problems:
        lines += ["", "Left out:", *_problem_lines(summary.problems)]
    return "\n".join(lines)
