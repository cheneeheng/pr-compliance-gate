"""Client for the payment provider."""

import os

import httpx

BASE_URL = "https://api.payments.acme.example/v2"

_client = httpx.Client(
    base_url=BASE_URL,
    headers={"Authorization": f"Bearer {os.environ['PAYMENTS_KEY']}"},
    timeout=10,
)


def capture(payment_id: str, cents: int) -> str:
    """Take the money for an order. Returns the provider's receipt number."""
    response = _client.post(f"/payments/{payment_id}/capture", json={"amount": cents})
    response.raise_for_status()
    return response.json()["receipt"]


def refund(payment_id: str, cents: int) -> str:
    """Give money back for an order. Returns the provider's receipt number."""
    response = _client.post(f"/payments/{payment_id}/refund", json={"amount": cents})
    response.raise_for_status()
    return response.json()["receipt"]


def refund_lines(payment_id: str, line_cents: list[int]) -> str | None:
    """Refund some lines of an order in one call, or nothing when they cost nothing."""
    cents = sum(line_cents)
    return refund(payment_id, cents) if cents > 0 else None
