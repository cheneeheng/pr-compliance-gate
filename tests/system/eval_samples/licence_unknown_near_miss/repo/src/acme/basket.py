"""Basket lines, checked when they are created."""

from attrs import field, frozen, validators


@frozen
class Line:
    article: str
    cents: int = field(validator=validators.ge(0))
    count: int = field(validator=validators.ge(1))


def total(lines: list[Line]) -> int:
    return sum(line.cents * line.count for line in lines)
