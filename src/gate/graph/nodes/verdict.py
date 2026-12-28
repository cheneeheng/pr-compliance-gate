"""verdict node — terminal. Pure Python.

Arrives from the low-risk edge or from reconcile (no human decision -> auto_approved), or from the
human gate (human_decision set -> approved/rejected). ``request_info`` never reaches here: it routes
through investigate, and reconcile then returns the review to the person.

The rationale says which of these paths the review took, because "approved" alone does not show
whether any rule was checked.
"""

from __future__ import annotations

from gate.config import get_settings
from gate.graph.state import (
    DecisionAction,
    EscalationReason,
    Outcome,
    ReviewState,
    Severity,
    Verdict,
)
from gate.logging import get_logger

log = get_logger(__name__)

_NEVER_LOADED = (EscalationReason.pr_too_large, EscalationReason.source_unavailable)


def _findings_summary(state: ReviewState) -> str:
    if not state.specialist_findings:
        return "no specialist findings"
    blocks = [f for f in state.specialist_findings if f.severity == Severity.block]
    if blocks:
        ids = ", ".join(sorted({f.policy_id for f in blocks}))
        return f"blocking findings on {ids}"
    return f"{len(state.specialist_findings)} non-blocking finding(s)"


def _what_was_checked(state: ReviewState) -> str:
    escalation = state.escalation
    if escalation is not None and escalation.reason in _NEVER_LOADED:
        return f"the pull request never loaded, so no rule was checked ({escalation.detail})"

    limit = get_settings().gate_risk_threshold
    score = f"risk score {state.risk.score}, limit {limit}" if state.risk else "no risk score"
    if state.route is None:  # only reconcile writes it, and it runs after the specialists
        checked = f"no rule was checked, because the risk is below the limit ({score})"
    elif escalation is not None:  # such as a timeout: do not claim that every rule was checked
        checked = f"the specialists ran ({score}); {_findings_summary(state)}"
    elif not state.policy_context:
        checked = f"no rule applies to this kind of change ({score}); {_findings_summary(state)}"
    else:
        checked = f"the rules were checked ({score}); {_findings_summary(state)}"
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
