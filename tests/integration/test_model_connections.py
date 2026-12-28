"""The model client against a local server that keeps its connections open, as the real API does."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from gate.graph.state import Classification
from gate.llm.models import classifier_model, structured_call

_ANSWER = {
    "id": "msg_1",
    "type": "message",
    "role": "assistant",
    "model": "claude-haiku-4-5",
    "content": [
        {
            "type": "tool_use",
            "id": "t1",
            "name": "Classification",
            "input": {"change_type": "docs", "summary": "s"},
        }
    ],
    "stop_reason": "tool_use",
    "stop_sequence": None,
    "usage": {"input_tokens": 1, "output_tokens": 1},
}


@pytest.fixture
def requests(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """The requests that reached the model API, by their ``x-stainless-retry-count``."""
    retries: list[str] = []

    class _Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            retries.append(self.headers["x-stainless-retry-count"])
            body = json.dumps(_ANSWER).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    yield retries
    server.shutdown()


def _review(_number: int) -> str:
    """Several calls on an event loop of their own, as one review makes them."""

    async def _calls() -> str:
        for _ in range(5):
            answer = await structured_call(classifier_model(), Classification, "s", "u")
        return answer.summary

    return asyncio.run(_calls())


@pytest.mark.parametrize("threads", [1, 4])
def test_reviews_on_loops_of_their_own_share_no_connection(
    requests: list[str], threads: int
) -> None:
    with ThreadPoolExecutor(threads) as pool:
        assert list(pool.map(_review, range(4))) == ["s"] * 4
    assert requests == ["0"] * 20  # a connection of another loop fails, and the client retries
