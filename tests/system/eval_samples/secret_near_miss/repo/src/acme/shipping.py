"""Client for the shipping company the shop works with."""

import httpx

from acme import settings

_client = httpx.Client(
    base_url="https://api.parcels.acme.example/v1",
    headers={"Authorization": f"Bearer {settings.SHIPPING_KEY}"},
    timeout=10,
)


def track(parcel: str) -> str:
    response = _client.get(f"/parcels/{parcel}")
    response.raise_for_status()
    return response.json()["status"]
