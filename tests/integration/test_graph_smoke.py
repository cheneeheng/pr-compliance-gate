"""Graph topology and its edge conditions (SKELETON §04, ITER_02 §04).

The routing functions are asserted directly rather than inferred from an end-to-end run. The last
tests are the exception: that every rule reaches a specialist, and the tracing kill switch
(ITER_02_v2 §04), are claims about a *run*, not about a route, so they drive the compiled graph.
"""

from __future__ import annotations

from typing import Any

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from gate.config import Settings
from gate.graph.build import (
    _route_after_gate,
    _route_after_reconcile,
    build_graph_builder,
)
from gate.graph.nodes.reconcile import ROUTE_HUMAN_GATE, ROUTE_VERDICT
from gate.graph.state import (
    DecisionAction,
    HumanDecision,
    Outcome,
    ReviewState,
)
from gate.telemetry import tracing as tracing_mod
from gate.telemetry.tracing import init_tracing, shutdown_tracing

_EXPECTED = {
    "intake",
    "classify",
    "retrieve_policy",
    "risk_score",
    "security_specialist",
    "license_specialist",
    "reconcile",
    "investigate",
    "human_gate",
    "verdict",
}


def test_graph_has_expected_nodes() -> None:
    builder = build_graph_builder()
    assert set(builder.nodes) >= _EXPECTED


def test_the_reconcile_edge_just_reads_the_route_reconcile_wrote() -> None:
    assert _route_after_reconcile(ReviewState(pr_id="t", route=ROUTE_HUMAN_GATE)) == (
        ROUTE_HUMAN_GATE
    )
    assert _route_after_reconcile(ReviewState(pr_id="t")) == ROUTE_VERDICT


def test_only_request_info_sends_the_human_back_into_investigation() -> None:
    for action, expected in [
        (DecisionAction.request_info, "investigate"),
        (DecisionAction.approve, "verdict"),
        (DecisionAction.reject, "verdict"),
    ]:
        state = ReviewState(pr_id="t", human_decision=HumanDecision(action=action))
        assert _route_after_gate(state) == expected
    assert _route_after_gate(ReviewState(pr_id="t")) == "verdict"


@pytest.mark.parametrize("score", [0, 5, 39, 40, 100])
async def test_every_rule_reaches_a_specialist_whatever_the_score_or_the_kind_of_change(
    pipeline: Any, score: int
) -> None:
    pipeline.score, pipeline.change_type = score, "docs"
    await pipeline.run()
    (security,), (license_,) = pipeline.prompts["security"], pipeline.prompts["license"]
    for rule in ("SEC-01", "SEC-02", "SEC-03", "DATA-01", "DATA-03"):
        assert f"[{rule}]" in security
    for rule in ("LIC-01", "LIC-02"):
        assert f"[{rule}]" in license_


async def test_a_disabled_tracing_run_emits_no_spans_and_still_reaches_a_verdict(
    pipeline: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app must run with the Langfuse container down — a portfolio reviewer cloning the repo
    should not need Docker to see the gate work.

    An exporting provider is installed *first*, then the kill switch overwrites it. So a run that
    produces zero spans here proves the switch won, not that nothing was listening.
    """
    memory = InMemorySpanExporter()
    exporting = TracerProvider()
    exporting.add_span_processor(SimpleSpanProcessor(memory))
    monkeypatch.setattr(tracing_mod, "_provider", exporting)

    init_tracing(object(), Settings(gate_otel_enabled=False))
    try:
        values = await pipeline.run()
    finally:
        shutdown_tracing()

    assert values["verdict"].outcome == Outcome.auto_approved
    assert memory.get_finished_spans() == ()
