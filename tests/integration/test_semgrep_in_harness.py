"""The semgrep tool as the investigator's fourth tool.

The sandbox cases of the other tools are re-run against the new tool: it is the same
``Path.resolve()`` + ``is_relative_to()`` check, and the only model-controlled argument is
``path``. What is new here is the run budget and the rule that a *failed* run still costs.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from gate.agents import investigator as investigator_mod
from gate.agents.investigator import _build_tools, _Tracker
from gate.config import Settings, get_settings
from gate.graph.state import Severity, StaticFinding


def _tracker(**kw: Any) -> _Tracker:
    defaults: dict[str, Any] = {
        "max_tool_calls": 15,
        "max_file_chars": 15_000,
        "max_semgrep_runs": 2,
        "max_semgrep_results": 50,
    }
    return _Tracker(**{**defaults, **kw})


def _tool(root: Path, tracker: _Tracker, settings: Settings | None = None) -> Any:
    tools = _build_tools(root, tracker, settings or get_settings())
    return next(t for t in tools if t.name == "run_semgrep").handler


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "src" / "audit.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "outside.py").write_text("secret = 1\n", encoding="utf-8")
    return root


def _stub_scan(
    monkeypatch: pytest.MonkeyPatch, findings: list[StaticFinding], reason: str | None = None
) -> list[Path]:
    scanned: list[Path] = []

    async def _run(target: Path, _root: Path, _settings: Settings, _changed: Any) -> Any:
        scanned.append(target)
        return findings, reason

    monkeypatch.setattr(investigator_mod, "run_semgrep", _run)
    return scanned


def _hit(rule: str = "rules.gate-sec-01-new-network-egress") -> StaticFinding:
    return StaticFinding(
        rule_id=rule, severity=Severity.warn, path="src/audit.py", line=3, message="SEC-01"
    )


async def test_a_successful_run_records_findings_on_the_harness_not_the_model(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker = _tracker()
    _stub_scan(monkeypatch, [_hit()])

    result = await _tool(workspace, tracker)({"path": "src"})

    assert result["is_error"] is False
    assert tracker.semgrep_runs == 1 and tracker.tool_calls == 1
    assert [f.rule_id for f in tracker.static_findings] == ["rules.gate-sec-01-new-network-egress"]


async def test_a_path_outside_the_workspace_is_a_tool_error_not_an_exception(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker = _tracker()
    scanned = _stub_scan(monkeypatch, [])

    result = await _tool(workspace, tracker)({"path": "../outside.py"})

    assert result["is_error"] is True
    assert scanned == []  # never reached the scanner
    assert tracker.semgrep_runs == 0


async def test_semgrep_is_not_exempt_from_the_tool_call_budget(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deterministic does not mean free."""
    tracker = _tracker(max_tool_calls=1)
    tracker.tool_calls = 1
    _stub_scan(monkeypatch, [_hit()])

    result = await _tool(workspace, tracker)({"path": "."})

    assert result["is_error"] is True
    assert "budget exhausted" in result["content"][0]["text"]
    assert tracker.tool_calls == 1  # a refused call is not billed


async def test_the_run_budget_stops_a_rescan_of_an_unchanged_tree(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker = _tracker(max_semgrep_runs=1)
    _stub_scan(monkeypatch, [_hit()])
    tool = _tool(workspace, tracker)

    first = await tool({"path": "."})
    second = await tool({"path": "."})

    assert first["is_error"] is False
    assert second["is_error"] is True
    assert "do not re-run" in second["content"][0]["text"]
    assert tracker.semgrep_runs == 1


async def test_a_failed_run_still_spends_a_run_and_a_tool_call(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Otherwise a broken scanner is free to retry, and the agent — told the tool is available —
    burns its turn budget on it instead of falling back to read_file."""
    tracker = _tracker()
    _stub_scan(monkeypatch, [], reason="semgrep is not installed")

    result = await _tool(workspace, tracker)({"path": "."})

    assert result["is_error"] is True
    assert "semgrep unavailable" in result["content"][0]["text"]
    assert tracker.semgrep_runs == 1 and tracker.tool_calls == 1


async def test_a_scan_with_a_gap_keeps_its_matches_and_says_so(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker = _tracker()
    _stub_scan(monkeypatch, [_hit()], reason="changed files not scanned in full: a.py")

    result = await _tool(workspace, tracker)({"path": "."})

    text = result["content"][0]["text"]
    assert "not scanned in full: a.py" in text and "gate-sec-01-new-network-egress" in text
    assert len(tracker.static_findings) == 1
    assert tracker.scan_problem == "changed files not scanned in full: a.py"


async def test_a_scan_that_breaks_off_never_counts_as_a_complete_one(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _boom(*_args: Any) -> Any:
        raise ValueError("unforeseen")

    tracker = _tracker()
    monkeypatch.setattr(investigator_mod, "run_semgrep", _boom)
    with pytest.raises(ValueError):
        await _tool(workspace, tracker)({"path": "."})

    assert (tracker.semgrep_runs, tracker.scan_problem) == (1, "the scan broke off")


async def test_every_changed_file_that_is_there_goes_to_the_scanner(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (workspace / "out.py").symlink_to("../outside.py")
    tracker = _tracker(files_changed=["src/audit.py", "deleted.py", "../outside.py", "out.py"])
    seen: list[Any] = []

    async def _run(*args: Any) -> Any:
        seen.append(args[3])
        return [], None

    monkeypatch.setattr(investigator_mod, "run_semgrep", _run)
    await _tool(workspace.resolve(), tracker)({"path": "."})

    assert seen == [[workspace.resolve() / "src" / "audit.py"]]


@pytest.mark.parametrize(
    ("answers", "problem"),
    [
        (["timed out after 60s"], "timed out after 60s"),
        (["timed out after 60s", "exit 2: boom"], "exit 2: boom"),
        ([None, "exit 2: boom"], ""),  # one scan ran
        (["exit 2: boom", None], ""),
        (["exit 2: \x1b[31mbad\nfile\u202e " + "x" * 500], f"exit 2: [31mbad file {'x' * 129}…"),
    ],
)
async def test_the_harness_keeps_why_no_scan_ran(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, answers: list[str | None], problem: str
) -> None:
    tracker = _tracker()
    for answer in answers:
        _stub_scan(monkeypatch, [], reason=answer)
        await _tool(workspace, tracker)({"path": "."})
    assert tracker.scan_problem == problem


async def test_findings_beyond_the_result_cap_are_dropped_with_a_count(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker = _tracker(max_semgrep_results=2)
    _stub_scan(monkeypatch, [_hit(f"rule-{i}") for i in range(5)])

    result = await _tool(workspace, tracker)({"path": "."})

    assert "3 further results omitted" in result["content"][0]["text"]
    assert len(tracker.static_findings) == 2


async def test_a_scan_answer_stays_within_the_size_limit(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The author picks the paths, and a path can be thousands of characters long."""
    tracker = _tracker(max_file_chars=100)
    long_path = _hit().model_copy(update={"path": "d/" * 2_000 + "a.py"})
    _stub_scan(monkeypatch, [long_path])

    result = await _tool(workspace, tracker)({"path": "."})

    assert "[... truncated" in result["content"][0]["text"]
    assert len(result["content"][0]["text"]) < 200


async def test_a_missing_path_is_reported_rather_than_scanned(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker = _tracker()
    _stub_scan(monkeypatch, [])

    result = await _tool(workspace, tracker)({"path": "no/such/dir"})

    assert result["is_error"] is True and "no such path" in result["content"][0]["text"]


async def test_the_tool_defaults_to_the_workspace_root(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker = _tracker()
    scanned = _stub_scan(monkeypatch, [])

    await _tool(workspace, tracker)({})

    assert scanned == [workspace.resolve()]
