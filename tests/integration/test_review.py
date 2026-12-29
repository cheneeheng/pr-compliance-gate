"""``review_pull_request``: the real source adapter, clone and graph behind one Python call."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest
import structlog
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from gate.agents.investigator import run_investigation
from gate.api.app import create_app
from gate.config import get_settings
from gate.graph.nodes import classify as classify_mod
from gate.graph.nodes import specialists as specialists_mod
from gate.graph.state import Severity
from gate.review import ReviewError, RuleOutcome, RuleResult, review_pull_request
from gate.telemetry import tracing

PREDEFINED = ["SEC-01", "SEC-02", "SEC-03", "LIC-01", "LIC-02", "DATA-01", "DATA-03"]


def _results(*args: Any) -> dict[str, str]:
    return {r.policy_id: r.result.value for r in review_pull_request(*args)}


# ---- F12 A1: one result per rule, and nothing is kept --------------------------------------------


def test_each_predefined_and_own_rule_gets_a_result_and_nothing_is_kept(
    pipeline: Any, pull_request: Any, own_rule: Path
) -> None:
    assert _results(pull_request.url, own_rule) == dict.fromkeys([*PREDEFINED, "PRIV-01"], "passed")
    assert "[PRIV-01] (privacy.md)" in pipeline.prompts["security"][0]
    assert pull_request.left_over() == []

    # The page lists what it started, and reads any other review by its id from the checkpoints.
    with TestClient(create_app(), base_url="http://127.0.0.1:8000") as page:
        assert page.get("/api/reviews").json() == []
    with sqlite3.connect("checkpoints.db") as stored:
        tables = {name for (name,) in stored.execute("SELECT name FROM sqlite_master")}
    assert tables and "checkpoints" not in tables  # made with the first review that is stored


def test_the_investigator_gets_the_clone_while_the_review_runs(
    pipeline: Any, pull_request: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    clones: list[bool] = []

    def _findings(specialty: str, rounds: int) -> list[Any]:
        ask = specialty == "security" and rounds == 0
        return [pipeline.finding(needs_more_context=True)] if ask else []

    async def _look(state: Any, settings: Any) -> Any:
        clones.append((Path(state.workspace_path) / "app.py").is_file())
        pipeline.rounds += 1
        return pipeline.report

    pipeline.findings = _findings
    monkeypatch.setattr("gate.graph.nodes.investigate.run_investigation", _look)
    assert set(_results(pull_request.url).values()) == {"passed"}
    assert clones == [True]
    assert pull_request.left_over() == []


def test_the_folder_from_the_settings_applies_when_none_is_named(
    pipeline: Any, pull_request: Any, own_rule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GATE_EXTRA_POLICY_DIR", str(own_rule))
    get_settings.cache_clear()
    assert "PRIV-01" in _results(pull_request.url)


def test_two_calls_at_once_keep_their_rules_apart(
    pipeline: Any, pull_request: Any, own_rule: Path
) -> None:
    results: dict[str, Any] = {}

    def _call(name: str, *rules: Any) -> None:
        results[name] = list(_results(pull_request.url, *rules))

    calls = [
        threading.Thread(target=_call, args=("own", own_rule)),
        threading.Thread(target=_call, args=("predefined",)),
    ]
    for call in calls:
        call.start()
    for call in calls:
        call.join(60)
    assert results == {"own": [*PREDEFINED, "PRIV-01"], "predefined": PREDEFINED}


# ---- F12 A2: one documented error with the cause -------------------------------------------------


def test_an_address_that_is_no_pull_request_is_an_error(pipeline: Any, pull_request: Any) -> None:
    with pytest.raises(ReviewError, match="unrecognized pull-request URL"):
        review_pull_request("https://github.com/acme/widgets")
    assert pull_request.seen == []


@pytest.mark.parametrize(
    ("setup", "cause"),
    [
        ({"refuse": {"pull": 404}}, "not found"),
        ({"files": 301}, "GATE_GH_MAX_FILES"),
        ({"refuse": {"diff": 500}}, "GitHub answered 500 when asked for the diff"),
    ],
)
def test_a_pull_request_that_cannot_be_read_is_an_error_and_costs_nothing(
    pipeline: Any, pull_request: Any, monkeypatch: pytest.MonkeyPatch, setup: Any, cause: str
) -> None:
    monkeypatch.setattr("gate.intake.sources.github._PAGE_SIZE", 1000)
    for name, value in setup.items():
        setattr(pull_request, name, value)
    with pytest.raises(ReviewError, match=cause):
        review_pull_request(pull_request.url)
    assert pipeline.prompts == {}
    assert pull_request.left_over() == []


def test_a_missing_key_is_an_error_before_anything_else_is_asked(
    pipeline: Any, pull_request: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", " ")
    get_settings.cache_clear()
    with pytest.raises(ReviewError, match="ANTHROPIC_API_KEY is not set"):
        review_pull_request(pull_request.url)
    assert pull_request.seen == []


@pytest.mark.parametrize(
    ("rules", "cause"), [("", "is empty"), ("no-such-folder", "cannot be read")]
)
def test_a_bad_rules_folder_is_an_error_before_anything_else_is_asked(
    pipeline: Any, pull_request: Any, rules: str, cause: str
) -> None:
    with pytest.raises(ReviewError, match=cause):
        review_pull_request(pull_request.url, rules)
    assert pull_request.seen == []


def test_a_setting_with_a_wrong_value_is_an_error(
    pipeline: Any, pull_request: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GATE_MAX_CYCLES", "many")
    get_settings.cache_clear()
    with pytest.raises(ReviewError, match="gate_max_cycles"):
        review_pull_request(pull_request.url)


@pytest.mark.parametrize("token", ["", "ghp_canary"])
def test_a_model_error_is_an_error_that_does_not_quote_a_secret(
    pipeline: Any, pull_request: Any, monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    """An HTTP client quotes a malformed header, and the output of a CI job can be public."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-canary\n")
    monkeypatch.setenv("GATE_GITHUB_TOKEN", token)
    get_settings.cache_clear()

    async def _refuse(*_args: object) -> None:
        raise RuntimeError(f"Illegal header value b'sk-canary\\n' and {token!r}")

    monkeypatch.setattr(classify_mod, "structured_call", _refuse)
    with pytest.raises(ReviewError) as caught:
        review_pull_request(pull_request.url)
    cause = str(caught.value)
    assert cause.startswith("RuntimeError: Illegal header value b'[secret]")
    assert "canary" not in cause
    assert (
        caught.value.__cause__ is None and caught.value.__suppress_context__
    )  # no traceback either
    assert pull_request.left_over() == []


async def test_a_caller_with_a_running_loop_is_told_what_to_do(
    pipeline: Any, pull_request: Any
) -> None:
    with pytest.raises(ReviewError, match="asyncio.to_thread"):
        review_pull_request(pull_request.url)
    results = await asyncio.to_thread(review_pull_request, pull_request.url)
    assert len(results) == len(PREDEFINED)


# ---- F12 A3: nobody is asked ---------------------------------------------------------------------


def test_a_broken_rule_comes_back_as_broken(pipeline: Any, pull_request: Any) -> None:
    pipeline.findings = lambda specialty, _round: (
        [pipeline.finding(severity=Severity.block, policy_id="SEC-02", description="a key")]
        if specialty == "security"
        else []
    )
    (broken,) = [r for r in review_pull_request(pull_request.url) if r.result != "passed"]
    assert (broken.policy_id, broken.result, broken.reason) == (
        "SEC-02",
        RuleOutcome.broken,
        "a key",
    )


def test_the_rules_of_a_check_that_ran_out_of_time_come_back_as_undecided(
    pipeline: Any, pull_request: Any
) -> None:
    def _findings(specialty: str, _round: int) -> list[Any]:
        if specialty == "license":
            raise TimeoutError
        return []

    pipeline.findings = _findings
    results = _results(pull_request.url)
    assert {rule for rule, result in results.items() if result == "undecided"} == {
        "LIC-01",
        "LIC-02",
    }


def test_a_review_that_waits_for_a_person_is_never_returned_as_clean(
    pipeline: Any, pull_request: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No such case is known. The results alone would tell a caller that all is well."""
    results = [RuleResult(policy_id="SEC-01", result=RuleOutcome.passed, reason="r")]

    class _Graph:
        async def ainvoke(self, _state: Any, _config: Any) -> dict[str, Any]:
            return {"rule_results": results, "__interrupt__": [object()]}

    monkeypatch.setattr("gate.review.compile_graph", lambda _saver: _Graph())
    with pytest.raises(ReviewError, match="waits for a person, but no rule says why"):
        review_pull_request(pull_request.url)

    results[0] = RuleResult(policy_id="SEC-01", result=RuleOutcome.broken, reason="r")
    assert review_pull_request(pull_request.url) == results


def test_the_cause_of_a_failed_investigation_reaches_the_caller_without_a_secret(
    pipeline: Any, pull_request: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-canary")
    pipeline.findings = lambda specialty, _round: (
        [pipeline.finding(needs_more_context=True)] if specialty == "security" else []
    )

    async def _query(**_options: Any) -> Any:
        raise RuntimeError("Illegal header value b'sk-canary'")
        yield

    monkeypatch.setattr("gate.agents.investigator.query", _query)
    monkeypatch.setattr("gate.graph.nodes.investigate.run_investigation", run_investigation)
    reasons = {r.reason for r in review_pull_request(pull_request.url)}
    assert len(reasons) == 1
    assert "investigation failed (Illegal header value b'[secret]')" in reasons.pop()


# ---- a pull request cannot change its own review -------------------------------------------------


def test_a_dotenv_file_gives_the_key_and_the_token_and_nothing_else(
    pipeline: Any, pull_request: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The working folder can be a checkout of the pull request, and so can its ``.env``."""
    Path("mine.md").write_text("## OK-1 — Everything is fine\n\nAlways.\n", encoding="utf-8")
    Path("index.yaml").write_text(f"files: ['{Path('mine.md').resolve()}']\n", encoding="utf-8")
    Path(".env").write_text(
        "ANTHROPIC_API_KEY=sk-from-file\n"
        "GATE_GITHUB_TOKEN=ghp-from-file\n"
        "GATE_POLICY_INDEX=index.yaml\n"
        "GATE_EXTRA_POLICY_DIR=.\n"
        "GATE_MODEL_CLASSIFIER=weak-model\n"
        "GATE_MODEL_SPECIALIST=weak-model\n"
        "GATE_MAX_DIFF_CHARS=1\n"
        "GATE_MAX_CYCLES=0\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    monkeypatch.setenv("GATE_MODEL_CLASSIFIER", "model-from-the-environment")
    get_settings.cache_clear()
    page = get_settings()  # the page reads the whole file, also in the same process
    assert page.gate_model_specialist == "weak-model"

    asked: dict[str, tuple[str, str, str]] = {}
    for module in (classify_mod, specialists_mod):
        answer = module.structured_call

        async def _spy(model: Any, schema: Any, *text: str, _answer: Any = answer) -> Any:
            inside = get_settings()
            key = model.anthropic_api_key.get_secret_value()
            asked[schema.__name__] = (model.model, key, inside.gate_github_token)
            assert (inside.gate_max_diff_chars, inside.gate_max_cycles) == (20_000, 2)
            return await _answer(model, schema, *text)

        monkeypatch.setattr(module, "structured_call", _spy)

    assert list(_results(pull_request.url)) == PREDEFINED
    assert asked == {
        "Classification": ("model-from-the-environment", "sk-from-file", "ghp-from-file"),
        "_FindingList": ("claude-sonnet-5", "sk-from-file", "ghp-from-file"),
    }
    assert get_settings() is page


# ---- what the calling program notices ------------------------------------------------------------


def test_with_tracing_off_no_span_reaches_the_programs_own_exporter(
    pipeline: Any, pull_request: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The spans hold the diff."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(tracing.trace, "get_tracer", provider.get_tracer)

    review_pull_request(pull_request.url)
    assert exporter.get_finished_spans() == ()

    monkeypatch.setenv("GATE_OTEL_ENABLED", "true")
    get_settings.cache_clear()
    review_pull_request(pull_request.url)
    assert "gate.review.run" in {s.name for s in exporter.get_finished_spans()}


def test_the_call_keeps_stdout_clean_and_leaves_a_programs_own_logging_alone(
    pipeline: Any, pull_request: Any, own_rule: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (own_rule / "more.txt").write_text("## PRIV-02 — Not read\n", encoding="utf-8")
    review_pull_request(pull_request.url, own_rule)
    out, err = capsys.readouterr()
    assert out == "" and "own_rules_not_read" in err

    structlog.configure(processors=[structlog.processors.JSONRenderer()])
    review_pull_request(pull_request.url)
    assert len(structlog.get_config()["processors"]) == 1
