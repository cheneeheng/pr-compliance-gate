"""The columns of the export, in the order the portal expects."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from acme.models import Customer


class Kind(StrEnum):
    number = "number"
    text = "text"
    choice = "choice"


@dataclass(frozen=True)
class Column:
    name: str
    kind: Kind
    width: int
    read: Callable[[Customer], object]
    required: bool = True

    def header(self) -> dict[str, object]:
        return {
            "name": self.name,
            "kind": self.kind.value,
            "width": self.width,
            "required": self.required,
        }


COLUMNS = (
    Column("customer", Kind.number, 10, lambda c: c.id),
    Column("name", Kind.text, 80, lambda c: c.name),
    Column("email", Kind.text, 120, lambda c: c.email),
    Column("address", Kind.text, 200, lambda c: c.address),
)


def headers() -> list[dict[str, object]]:
    return [column.header() for column in COLUMNS]


def column(name: str) -> Column:
    for candidate in COLUMNS:
        if candidate.name == name:
            return candidate
    raise KeyError(f"the export has no column {name!r}")
