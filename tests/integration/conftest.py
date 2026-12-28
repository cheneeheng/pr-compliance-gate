"""The compiled graph with only the model calls and the investigator stubbed."""

from __future__ import annotations

import subprocess
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
import structlog
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from gate.config import get_settings
from gate.graph.build import compile_graph
from gate.graph.checkpoint import use_state_allowlist
from gate.graph.nodes import classify as classify_mod
from gate.graph.nodes import investigate as investigate_mod
from gate.graph.nodes import risk as risk_mod
from gate.graph.nodes import specialists as specialists_mod
from gate.graph.state import (
    Classification,
    Finding,
    InvestigationReport,
    ReviewState,
    RiskAssessment,
    Severity,
    Specialty,
)
from gate.intake.sources import github

_CONFIG: Any = {"configurable": {"thread_id": "t"}}


def _finding(**kw: Any) -> Finding:
    base: dict[str, Any] = {
        "specialist": Specialty.security,
        "severity": Severity.warn,
        "policy_id": "SEC-01",
        "description": "d",
        "confidence": 0.9,
    }
    return Finding(**{**base, **kw})


@dataclass
class Pipeline:
    """Set what the models answer, run a review, then read what the person would see."""

    change_type: str = "code"
    summary: str = "s"
    score: int = 80
    # Gets the specialty and the number of investigations so far.
    findings: Callable[[str, int], list[Finding]] = lambda _specialty, _round: []
    report: InvestigationReport = field(
        default_factory=lambda: InvestigationReport(summary="looked around")
    )
    prompts: dict[str, list[str]] = field(default_factory=dict)
    systems: dict[str, str] = field(default_factory=dict)
    rounds: int = 0
    finding: Callable[..., Finding] = _finding
    graph: Any = field(default_factory=lambda: compile_graph(use_state_allowlist(InMemorySaver())))

    async def run(self, **state: Any) -> dict[str, Any]:
        seed = {"pr_id": "t", "thread_id": "t", "diff": "diff --git a/x b/x\n+added line\n"}
        await self.graph.ainvoke(ReviewState(**{**seed, **state}), _CONFIG)
        return await self.values()

    async def decide(self, action: str, note: str = "") -> dict[str, Any]:
        await self.graph.ainvoke(Command(resume={"action": action, "note": note}), _CONFIG)
        return await self.values()

    async def values(self) -> dict[str, Any]:
        snapshot = await self.graph.aget_state(_CONFIG)
        return {**snapshot.values, "waits": snapshot.next == ("human_gate",)}


@pytest.fixture
def pipeline(monkeypatch: pytest.MonkeyPatch) -> Pipeline:
    pipe = Pipeline()

    async def _call(_model: object, schema: Any, system: str, user: str) -> Any:
        if schema is Classification:
            name, answer = (
                "classify",
                Classification(change_type=pipe.change_type, summary=pipe.summary),
            )
        elif schema is RiskAssessment:
            name, answer = "risk", RiskAssessment(score=pipe.score)
        else:
            name = "security" if "the security compliance specialist" in system else "license"
            answer = specialists_mod._FindingList(findings=pipe.findings(name, pipe.rounds))
        pipe.prompts.setdefault(name, []).append(user)
        pipe.systems[name] = system
        return answer

    async def _investigate(_state: object, _settings: object) -> InvestigationReport:
        pipe.rounds += 1
        return pipe.report

    for module in (classify_mod, risk_mod, specialists_mod):
        monkeypatch.setattr(module, "structured_call", _call)
    monkeypatch.setattr(investigate_mod, "run_investigation", _investigate)
    return pipe


@dataclass
class PullRequest:
    """A pull request as GitHub would serve it. ``refuse`` maps a request to the status it gets."""

    left_over: Callable[[], list[str]]
    url: str = "https://github.com/acme/widgets/pull/42"
    files: int = 1
    refuse: dict[str, int] = field(default_factory=dict)
    seen: list[str] = field(default_factory=list)


@pytest.fixture
def pull_request(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[PullRequest]:
    """GitHub's answers are stand-ins. The clone is the real ``git`` on a local repository, which
    ``insteadOf`` puts in the place of github.com. The working and the temporary folder are empty,
    and logging is not set up, as in a new process."""
    origin, work, temporary = tmp_path / "origin", tmp_path / "work", tmp_path / "tmp"
    for folder in (origin, work, temporary):
        folder.mkdir()
    git_config = tmp_path / "gitconfig"
    git_config.write_text(
        f'[url "{origin.as_uri()}"]\n\tinsteadOf = https://github.com/acme/widgets.git\n'
        "[user]\n\temail = t@example.com\n\tname = T\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(git_config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    (origin / "app.py").write_text("print('hi')\n", encoding="utf-8")

    def _git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=origin, check=True, capture_output=True, text=True
        ).stdout.strip()

    _git("init")
    _git("add", ".")
    _git("commit", "-m", "initial")
    head = _git("rev-parse", "HEAD")

    monkeypatch.chdir(work)
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    monkeypatch.setenv("GATE_DB_PATH", "checkpoints.db")
    monkeypatch.setattr(github, "_RETRY_BASE_S", 0.0)
    pr = PullRequest(lambda: [p.name for f in (work, temporary) for p in f.iterdir()])

    async def _answer(_self: object, request: httpx.Request) -> httpx.Response:
        diff = request.headers["accept"] == "application/vnd.github.diff"
        kind = "files" if request.url.path.endswith("/files") else "diff" if diff else "pull"
        pr.seen.append(kind)
        if kind in pr.refuse:
            return httpx.Response(pr.refuse[kind])
        if kind == "files":
            return httpx.Response(200, json=[{"filename": "app.py"}] * pr.files)
        if kind == "diff":
            text = (
                "diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -0,0 +1 @@\n+x = 1\n"
            )
            return httpx.Response(200, text=text)
        shas = {"head": {"sha": head}, "base": {"sha": head}}
        return httpx.Response(200, json={**shas, "html_url": pr.url, "title": "A change"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _answer)
    get_settings.cache_clear()
    structlog.reset_defaults()
    yield pr
    get_settings.cache_clear()
    structlog.reset_defaults()


@pytest.fixture
def own_rule(tmp_path: Path) -> Path:
    folder = tmp_path / "rules"
    folder.mkdir()
    (folder / "privacy.md").write_text("## PRIV-01 — No tracking pixels\n\nNone.\n", "utf-8")
    return folder
