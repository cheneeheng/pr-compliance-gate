"""The public list of authorized dealers."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Dealer:
    company: str
    city: str
    website: str


AUTHORIZED_DEALERS = [
    Dealer("Nordlicht Handel GmbH", "Hamburg", "https://nordlicht.example"),
    Dealer("Isar Outfitters", "Munich", "https://isar.example"),
    Dealer("Rheinladen AG", "Cologne", "https://rheinladen.example"),
]


def authorized_dealers() -> list[Dealer]:
    """All dealers, by city and then by company."""
    return sorted(AUTHORIZED_DEALERS, key=lambda dealer: (dealer.city, dealer.company))
