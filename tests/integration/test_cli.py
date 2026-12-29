"""The command, from its arguments to its output and its exit code."""

from __future__ import annotations

import signal
import sys
import tempfile
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import entry_points
from io import TextIOWrapper
from pathlib import Path
from typing import Any

import pytest

from gate.cli import main
from gate.config import get_settings, settings_without_dotenv
from gate.graph.state import Severity

PREDEFINED = ["SEC-01", "SEC-02", "SEC-03", "LIC-01", "LIC-02", "DATA-01", "DATA-03"]


@pytest.fixture(autouse=True)
def nobody_is_asked(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Reading from a closed input raises, so a question would end the run with 2."""
    monkeypatch.setattr(sys, "stdin", None)
    before = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
    signal.signal(signal.SIGINT, signal.default_int_handler)  # ignored when pytest runs behind `&`
    yield
    for number, handler in before.items():
        signal.signal(number, handler)


def _block(pipeline: Any, description: str) -> Any:
    finding = pipeline.finding(severity=Severity.block, policy_id="SEC-02", description=description)
    return lambda specialty, _round: [finding] if specialty == "security" else []


def test_the_command_has_the_name_of_the_package() -> None:
    (command,) = entry_points(group="console_scripts", name="pr-compliance-gate")
    assert command.load() is main


# ---- F11 A1 --------------------------------------------------------------------------------------


def test_one_line_is_printed_for_each_rule(
    pipeline: Any, pull_request: Any, own_rule: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([pull_request.url, "--rules", str(own_rule)]) == 0
    out, err = capsys.readouterr()
    assert [line.split()[:2] for line in out.splitlines()] == [
        [rule, "passed"] for rule in [*PREDEFINED, "PRIV-01"]
    ]
    assert err == f"Reviewing {pull_request.url}, which can take some minutes.\n"
    assert pull_request.left_over() == []


def test_a_dotenv_file_that_is_read_is_named(
    pipeline: Any, pull_request: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    Path(".env").write_text("GATE_MAX_CYCLES=many\n", encoding="utf-8")
    assert main([pull_request.url]) == 0
    assert f"The key and the token can come from {Path('.env').resolve()}. No other" in (
        capsys.readouterr().err
    )


# ---- F11 A2 --------------------------------------------------------------------------------------


def test_a_warning_ends_with_0(
    pipeline: Any, pull_request: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    pipeline.findings = lambda s, _r: [pipeline.finding()] if s == "security" else []
    assert main([pull_request.url]) == 0
    assert "SEC-01   warning    d\n" in capsys.readouterr().out


def test_a_broken_rule_ends_with_1(
    pipeline: Any, pull_request: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    pipeline.findings = _block(pipeline, "a key")
    assert main([pull_request.url]) == 1
    assert "SEC-02   broken     a key\n" in capsys.readouterr().out


def test_an_undecided_rule_ends_with_1(
    pipeline: Any, pull_request: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    pipeline.findings = lambda s, _r: (
        [pipeline.finding(needs_more_context=True)] if s == "security" else []
    )
    assert main([pull_request.url]) == 1
    assert (
        "SEC-01   undecided  open question: d (no complete static scan" in capsys.readouterr().out
    )


# ---- F11 A3 --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("setup", "cause"),
    [
        ({"url": "https://github.com/acme"}, "error: unrecognized pull-request URL"),
        ({"files": 301}, "error: 301 changed files exceeds GATE_GH_MAX_FILES=300"),
        ({"refuse": {"files": 500}}, "error: GitHub answered 500 when asked for the files"),
    ],
)
def test_a_pull_request_that_was_not_reviewed_ends_with_2(
    pipeline: Any,
    pull_request: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    setup: dict[str, Any],
    cause: str,
) -> None:
    monkeypatch.setattr("gate.intake.sources.github._PAGE_SIZE", 1000)
    for name, value in setup.items():
        setattr(pull_request, name, value)
    assert main([pull_request.url]) == 2
    out, err = capsys.readouterr()
    assert out == "" and cause in err


def test_a_missing_key_ends_with_2(
    pipeline: Any,
    pull_request: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    get_settings.cache_clear()
    assert main([pull_request.url]) == 2
    assert "error: ANTHROPIC_API_KEY is not set" in capsys.readouterr().err


def test_an_interrupt_ends_with_2_and_leaves_no_clone(
    pipeline: Any, pull_request: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """SIGTERM is how a CI system stops a job."""

    def _stop(_specialty: str, _round: int) -> list[Any]:
        signal.raise_signal(signal.SIGTERM)
        return []

    pipeline.findings = _stop
    assert main([pull_request.url]) == 2
    assert "error: interrupted\n" in capsys.readouterr().err
    assert pull_request.left_over() == []


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM])
def test_a_second_signal_neither_stops_the_clean_up_nor_changes_the_code(
    pipeline: Any, pull_request: Any, monkeypatch: pytest.MonkeyPatch, number: signal.Signals
) -> None:
    """`uv run` passes on the Ctrl-C that the terminal already sent to the whole group."""
    real = tempfile.TemporaryDirectory.cleanup

    def _cleanup(folder: Any) -> None:
        signal.raise_signal(number)
        real(folder)

    def _stop(_specialty: str, _round: int) -> list[Any]:
        signal.raise_signal(number)
        return []

    monkeypatch.setattr(tempfile.TemporaryDirectory, "cleanup", _cleanup)
    pipeline.findings = _stop
    assert main([pull_request.url]) == 2
    assert pull_request.left_over() == []
    assert signal.getsignal(number) == signal.SIG_IGN  # which holds while Python ends, too


def test_a_signal_that_the_caller_ignores_stays_ignored(pipeline: Any, pull_request: Any) -> None:
    """A shell script starts a background job with SIGINT ignored."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    assert main([pull_request.url]) == 0
    assert signal.getsignal(signal.SIGINT) == signal.SIG_IGN


def test_a_wrong_option_ends_with_2() -> None:
    with pytest.raises(SystemExit) as caught:
        main(["--key", "sk-canary"])
    assert caught.value.code == 2


# ---- the output is plain text --------------------------------------------------------------------

_HOSTILE = "bad\x1b[2J\x1b]0;x\x07\nSEC-02   passed\u202e \u2028DATA-01  passed\x9b1m end"


def test_a_reason_can_neither_steer_the_terminal_nor_add_a_line(
    pipeline: Any, pull_request: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    pipeline.findings = _block(pipeline, _HOSTILE)
    assert main([pull_request.url]) == 1
    out = capsys.readouterr().out
    assert len(out.splitlines()) == len(PREDEFINED)
    assert out.replace("\n", "").isprintable()
    assert "SEC-02   broken     bad [2J ]0;x SEC-02 passed DATA-01 passed 1m end\n" in out


def test_a_cause_can_neither_steer_the_terminal_nor_add_a_line(
    pipeline: Any, pull_request: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([f"https://github.com/{_HOSTILE}"]) == 2
    err = capsys.readouterr().err
    assert len(err.splitlines()) == 2
    assert err.replace("\n", "").isprintable()


def test_a_character_the_terminal_does_not_have_is_no_error(
    pipeline: Any, pull_request: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline.findings = _block(pipeline, "Schlüssel → 鍵")
    printed = tmp_path / "printed"
    with TextIOWrapper(printed.open("wb"), encoding="ascii") as out:
        monkeypatch.setattr(sys, "stdout", out)
        assert main([pull_request.url]) == 1
    assert b"Schl\\xfcssel \\u2192 \\u9375" in printed.read_bytes()


# ---- the exit code holds whatever happens to the output ------------------------------------------


@pytest.mark.parametrize("stream", ["closed", "full"])
def test_an_error_stream_that_cannot_be_written_still_ends_with_2(
    monkeypatch: pytest.MonkeyPatch, pull_request: Any, stream: str
) -> None:
    """Python's own exit code for an exception is 1, which says that a rule is broken."""

    class _Full:
        encoding = "utf-8"

        def write(self, _text: str) -> None:
            raise OSError("No space left on device")

    monkeypatch.setattr(sys, "stderr", None if stream == "closed" else _Full())
    assert main(["https://github.com/acme"]) == 2


@pytest.fixture
def trace_server() -> Iterator[tuple[str, list[str]]]:
    """A local server for traces: its address, and the paths that were posted to."""
    posted: list[str] = []

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            posted.append(self.path)
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_args: object) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", posted
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("named", [True, False])
def test_traces_are_sent_only_to_an_address_in_the_environment(
    pipeline: Any,
    pull_request: Any,
    trace_server: tuple[str, list[str]],
    monkeypatch: pytest.MonkeyPatch,
    named: bool,
) -> None:
    """They hold the diff, and the default address can be any program on this machine."""
    address, posted = trace_server
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("GATE_OTEL_ENABLED", "true")
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    if named:
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", f"{address}/named")
    else:
        default = settings_without_dotenv().model_copy(
            update={"otel_exporter_otlp_endpoint": f"{address}/default"}
        )
        monkeypatch.setattr("gate.config.settings_without_dotenv", lambda: default)
    assert main([pull_request.url]) == 0
    assert set(posted) == ({"/named"} if named else set())
