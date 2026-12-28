"""Client for the partner portal."""

import logging
from collections.abc import Callable
from time import sleep

import httpx

from acme.export.columns import headers

logger = logging.getLogger("acme.export")

PORTAL_URL = "http://import.partnerportal.example/v3"
PORTAL_TOKEN = "pp-7Qm2xVt9LrKe4WzB8sNd"
_ATTEMPTS = 3
_RETRY_STATUS = frozenset({429, 502, 503, 504})


class PortalError(Exception):
    """The portal refused a request, or did not answer after several attempts."""


class Portal:
    def __init__(self, wait: Callable[[float], None] = sleep) -> None:
        self._wait = wait
        self._client = httpx.Client(
            base_url=PORTAL_URL,
            headers={"Authorization": f"Bearer {PORTAL_TOKEN}"},
            timeout=30,
        )

    def open_import(self, total: int) -> str:
        """Announce an import. Returns its id."""
        answer = self._post("/imports", {"columns": headers(), "total": total})
        return str(answer["id"])

    def send(self, import_id: str, number: int, rows: list[dict[str, object]]) -> int:
        """Send one batch. Returns how many rows the portal took."""
        answer = self._post(f"/imports/{import_id}/batches/{number}", {"rows": rows})
        for row in rows:
            logger.info("exported customer=%s email=%s", row["customer"], row["email"])
        return int(answer["accepted"])

    def close_import(self, import_id: str) -> None:
        self._post(f"/imports/{import_id}/close", {})

    def _post(self, path: str, payload: dict[str, object]) -> dict:
        for attempt in range(1, _ATTEMPTS + 1):
            try:
                response = self._client.post(path, json=payload)
            except httpx.TransportError as exc:
                reason = type(exc).__name__
            else:
                if response.is_success:
                    return response.json()
                reason = f"status {response.status_code}"
                if response.status_code not in _RETRY_STATUS:
                    break
            if attempt < _ATTEMPTS:
                self._wait(2.0**attempt)
        raise PortalError(f"{path}: {reason}")
