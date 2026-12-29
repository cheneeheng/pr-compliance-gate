"""What a review says after the server was stopped and started again, with the real graph.

Leaving a ``TestClient`` runs the shutdown, which cancels the review as stopping the server does.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from gate.api.app import create_app
from gate.config import get_settings
from gate.graph.nodes import risk as risk_mod
from gate.intake.sources import FixturePRSource


@pytest.fixture(autouse=True)
def _own_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("GATE_DB_PATH", str(tmp_path / "checkpoints.db"))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _page() -> TestClient:
    return TestClient(create_app(), base_url="http://127.0.0.1:8000")


def _start(page: TestClient) -> str:
    return str(page.post("/api/reviews", json={"pr_id": "001_docs_typo"}).json()["thread_id"])


def _wait_for(page: TestClient, thread_id: str, key: str, value: Any) -> None:
    for _ in range(200):
        if (body := page.get(f"/api/reviews/{thread_id}").json()).get(key) == value:
            return
        time.sleep(0.02)
    raise AssertionError(body)


@pytest.mark.parametrize("stopped_in", ["the loading", "a node"])
def test_a_review_that_ran_when_the_server_stopped_reads_as_failed(
    monkeypatch: pytest.MonkeyPatch, pipeline: Any, stopped_in: str
) -> None:
    async def _hang(*_args: Any) -> Any:
        started.append(True)
        await asyncio.Event().wait()

    started: list[bool] = []
    target = (
        (FixturePRSource, "load") if stopped_in == "the loading" else (risk_mod, "structured_call")
    )
    monkeypatch.setattr(*target, _hang)
    with _page() as page:
        thread_id = _start(page)
        while not started:
            time.sleep(0.01)
        assert page.get(f"/api/reviews/{thread_id}").json()["status"] == "running"
        assert page.get("/api/reviews").json()[0]["status"] == "running"

    with _page() as page:
        body = page.get(f"/api/reviews/{thread_id}").json()
        assert (body["status"], body["pr_id"]) == ("failed", "001_docs_typo")
        assert "the server stopped while this review was running" in body["error"]
        decision = page.post(f"/api/reviews/{thread_id}/decision", json={"action": "approve"})
        assert decision.status_code == 409


def test_a_review_that_waited_for_a_person_or_was_done_is_as_it_was(pipeline: Any) -> None:
    pipeline.findings = lambda specialty, _round: (
        [pipeline.finding(severity="block")] if specialty == "security" else []
    )
    with _page() as page:
        waiting = _start(page)
        _wait_for(page, waiting, "status", "awaiting_human")
        pipeline.findings = lambda _specialty, _round: []
        done = _start(page)
        _wait_for(page, done, "status", "done")

    with _page() as page:
        assert page.get(f"/api/reviews/{done}").json()["status"] == "done"
        body = page.get(f"/api/reviews/{waiting}").json()
        assert (body["status"], body["error"]) == ("awaiting_human", None)
        page.post(f"/api/reviews/{waiting}/decision", json={"action": "approve"})
        _wait_for(page, waiting, "status", "done")
