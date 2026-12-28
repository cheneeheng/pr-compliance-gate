"""The two pure-Python decision points: risk-level derivation and the verdict node (ITER_02 §04).

Both live in code and config, so changing them never means re-prompting a model.
"""

from __future__ import annotations

from gate.config import Settings
from gate.graph.nodes.risk import derive_level
from gate.graph.nodes.verdict import verdict
from gate.graph.state import (
    DecisionAction,
    HumanDecision,
    Outcome,
    ReviewState,
    RiskLevel,
    RuleResult,
)

_SETTINGS = Settings(gate_risk_threshold=40, gate_risk_high_bound=75)


def _result(result: str, policy_id: str) -> RuleResult:
    return RuleResult(policy_id=policy_id, result=result, reason="r")


def test_derive_level_splits_on_the_configured_bounds() -> None:
    assert derive_level(39, _SETTINGS) == RiskLevel.low
    assert derive_level(40, _SETTINGS) == RiskLevel.medium
    assert derive_level(74, _SETTINGS) == RiskLevel.medium
    assert derive_level(75, _SETTINGS) == RiskLevel.high


async def test_verdict_auto_approves_when_no_human_was_involved() -> None:
    update = await verdict(ReviewState(pr_id="t", rule_results=[_result("passed", "SEC-01")]))
    assert update["verdict"].outcome == Outcome.auto_approved
    assert update["verdict"].rationale == "Auto-approved: 1 rule(s) checked, 1 passed."


async def test_verdict_maps_the_human_action_and_quotes_the_note() -> None:
    state = ReviewState(
        pr_id="t",
        rule_results=[_result("broken", "SEC-01"), _result("broken", "LIC-02")],
        human_decision=HumanDecision(action=DecisionAction.reject, note="copyleft"),
    )
    update = await verdict(state)
    assert update["verdict"].outcome == Outcome.rejected
    rationale = update["verdict"].rationale
    assert "2 broken (SEC-01, LIC-02)" in rationale
    assert "Reviewer note: copyleft" in rationale


async def test_a_review_that_holds_only_some_rules_does_not_claim_to_have_checked_all() -> None:
    """One paused before every rule was read holds only the rules of its kind of change."""
    state = ReviewState(
        pr_id="t",
        rule_results=[_result("passed", "SEC-01"), _result("warning", "SEC-02")],
        human_decision=HumanDecision(action=DecisionAction.approve),
    )
    rationale = (await verdict(state))["verdict"].rationale
    assert rationale == "Human approve: 2 rule(s) checked, 1 passed, 1 warning (SEC-02)."


async def test_verdict_omits_an_empty_note() -> None:
    state = ReviewState(
        pr_id="t",
        rule_results=[_result("undecided", "SEC-01")],
        human_decision=HumanDecision(action=DecisionAction.approve),
    )
    update = await verdict(state)
    assert update["verdict"].outcome == Outcome.approved
    assert update["verdict"].rationale == "Human approve: 1 undecided (SEC-01)."
