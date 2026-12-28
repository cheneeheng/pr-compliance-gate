"""The compiled graph with only the model calls and the investigator stubbed."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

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
