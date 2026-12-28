"""What somebody who starts the page's server for the first time is told, and is spared."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import ValidationError

from gate.api.app import create_app
from gate.api.routes import _ui_config
from gate.config import get_settings
from gate.telemetry import tracing


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    monkeypatch.chdir(tmp_path)  # no `.env` of the developer
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


class _WaitingGraph:
    """A stored review that waits for a person."""

    async def aget_state(self, _config: Any) -> Any:
        task = SimpleNamespace(interrupts=("ask",))
        return SimpleNamespace(values={"pr_id": "p"}, tasks=(task,))

    async def ainvoke(self, _arg: Any, _config: Any) -> dict[str, Any]:
        return {}


def _page() -> TestClient:
    return TestClient(create_app(), base_url="http://127.0.0.1:8000")


@pytest.mark.parametrize("key", ["", " "])
def test_a_missing_key_is_named_at_the_start_with_what_to_do(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], key: str
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", key)
    with _page() as page:
        assert page.get("/").status_code == 200  # a stored review can still be read and decided
    out = capsys.readouterr().out
    assert "api_key_missing" in out
    assert "ANTHROPIC_API_KEY is not set. Set it in" in out and "restart the server" in out


def test_without_a_key_the_page_refuses_what_needs_one_and_says_what_to_do(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    with _page() as page:
        refused = [page.post("/api/reviews", json={"pr_id": "001_docs_typo"})]
        assert page.get("/api/reviews").json() == []

        # A second look by the models would fail, and a failed review cannot be decided any more.
        page.app.state.graph = _WaitingGraph()  # type: ignore[attr-defined]
        url = "/api/reviews/t/decision"
        refused.append(page.post(url, json={"action": "request_info"}))
        assert page.post(url, json={"action": "approve"}).status_code == 200
    for response in refused:
        assert response.status_code == 503
        error = response.json()["error"]
        assert "ANTHROPIC_API_KEY is not set" in error and "restart the server" in error


def test_a_key_that_is_set_is_not_mentioned(capsys: pytest.CaptureFixture[str]) -> None:
    with _page():
        pass
    assert "api_key_missing" not in capsys.readouterr().out


def test_a_setting_out_of_its_range_stops_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GATE_MAX_CYCLES", "-1")
    with pytest.raises(ValidationError, match="gate_max_cycles"), _page():
        pass


@pytest.mark.parametrize("address", [None, "http://127.0.0.1:9/v1/traces"])
def test_the_page_traces_only_to_an_address_that_was_set(
    monkeypatch: pytest.MonkeyPatch, address: str | None
) -> None:
    exporters: list[str] = []

    def _exporter(*, endpoint: str, headers: dict[str, str]) -> InMemorySpanExporter:
        exporters.append(endpoint)
        return InMemorySpanExporter()

    monkeypatch.setattr(tracing, "OTLPSpanExporter", _exporter)
    monkeypatch.setattr(tracing.trace, "set_tracer_provider", lambda _provider: None)
    monkeypatch.delenv("GATE_OTEL_ENABLED", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    if address:
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", address)
    with _page():
        pass
    assert exporters == ([address] if address else [])


def test_the_link_to_the_traces_needs_an_address(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GATE_OTEL_ENABLED", "true")
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    assert _ui_config() == {"langfuse_ui_base": ""}
    get_settings.cache_clear()
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:3000/v1/traces")
    assert _ui_config() == {"langfuse_ui_base": "http://localhost:3000"}
