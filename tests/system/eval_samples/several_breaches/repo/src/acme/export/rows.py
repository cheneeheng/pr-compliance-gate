"""Turns customers into rows and rows into batches."""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from acme.export.columns import COLUMNS, Column, Kind
from acme.export.text import initials, portal_text
from acme.models import Customer


@dataclass
class Problem:
    customer_id: int
    column: str
    message: str


@dataclass
class Rows:
    good: list[dict[str, object]] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.good) + len({problem.customer_id for problem in self.problems})


def _cell(column: Column, customer: Customer) -> object:
    value = column.read(customer)
    if value is None or value == "":
        if column.required:
            raise ValueError("is empty")
        return None
    if column.kind is Kind.number:
        if not isinstance(value, int):
            raise ValueError("is not a whole number")
        return value
    return portal_text(str(value), column.width)


def build(customers: Iterable[Customer]) -> Rows:
    """One row for each customer. A customer with a problem is left out and listed."""
    rows = Rows()
    for customer in customers:
        cells: dict[str, object] = {}
        problems: list[Problem] = []
        for column in COLUMNS:
            try:
                cells[column.name] = _cell(column, customer)
            except ValueError as exc:
                problems.append(Problem(customer.id, column.name, str(exc)))
        if problems:
            rows.problems += problems
            continue
        cells["initials"] = initials(customer.name)
        rows.good.append(cells)
    return rows


def batches(rows: list[dict[str, object]], size: int) -> Iterator[list[dict[str, object]]]:
    if size < 1:
        raise ValueError("a batch holds at least one row")
    for start in range(0, len(rows), size):
        yield rows[start : start + size]
