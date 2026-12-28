"""verdict node — terminal. Pure Python.

Arrives from reconcile (no human decision -> auto_approved, every rule passed or warning), or from
the human gate (human_decision set -> approved/rejected). ``request_info`` never reaches here: it
routes through investigate, and reconcile then returns the review to the person.

The rationale counts the results of the rules, because "approved" alone does not show them.
"""

from __future__ import annotations

from gate.graph.state import (
    NEVER_LOADED,
    DecisionAction,
    Outcome,
    ReviewState,
    RuleOutcome,
    Verdict,
)
from gate.logging import get_logger

log = get_logger(__name__)


def _what_was_checked(state: ReviewState) -> str:
    escalation = state.escalation
    if escalation is not None and escalation.reason in NEVER_LOADED:
        return f"the pull request never loaded, so no rule was checked ({escalation.detail})"

    counts = []
    for outcome in RuleOutcome:
        ids = [r.policy_id for r in state.rule_results if r.result == outcome]
        if ids:
            named = "" if outcome == RuleOutcome.passed else f" ({', '.join(ids)})"
            counts.append(f"{len(ids)} {outcome.value}{named}")
    checked = ", ".join(counts) or "no rule has a result"
    if counts and all(r.result != RuleOutcome.undecided for r in state.rule_results):
        # The number, not "every rule": a review paused by an older version holds only some of them.
        checked = f"{len(state.rule_results)} rule(s) checked, {checked}"
    if escalation is not None:
        checked += f"; sent to a person because {escalation.detail}"
    return checked


async def verdict(state: ReviewState) -> dict[str, object]:
    decision = state.human_decision
    if decision is None:
        outcome = Outcome.auto_approved
        rationale = f"Auto-approved: {_what_was_checked(state)}."
    else:
        outcome = (
            Outcome.approved if decision.action == DecisionAction.approve else Outcome.rejected
        )
        note = f" Reviewer note: {decision.note}" if decision.note else ""
        rationale = f"Human {decision.action.value}: {_what_was_checked(state)}.{note}"

    log.info("verdict", pr_id=state.pr_id, outcome=outcome)
    return {"verdict": Verdict(outcome=outcome, rationale=rationale)}
