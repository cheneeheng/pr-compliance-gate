"""reconcile node — the routing brain. Pure Python, no LLM.

Gives every rule its result (``graph.results``) and computes the next route from the accumulated
specialist findings and loop budget, writing it to ``state.route`` (the conditional edge just reads
it). First match wins:

1. escalation already present (e.g. a specialist timeout) -> human_gate
2. any block-severity finding                             -> human_gate
   or a block-severity scan hit                           -> escalate -> human_gate
   or the last investigation failed                       -> escalate -> human_gate
3. needs_more_context and loop budget remains             -> investigate
4. needs_more_context and loop budget exhausted           -> escalate(max_cycles) -> human_gate
5. cross-specialist disagreement on the same policy        -> escalate(disagreement) -> human_gate
6. a rule is broken or undecided, or a person asked for
   more information                                        -> human_gate
7. otherwise                                               -> verdict

``loop_count`` is never touched here — it is incremented only by the investigate node, so a
re-entrant checkpoint resume can't double-count.
"""

from __future__ import annotations

from gate.config import get_settings
from gate.graph.results import contested, rule_results
from gate.graph.state import (
    EscalationRecord,
    Finding,
    ReviewState,
    RuleOutcome,
    Severity,
)
from gate.logging import get_logger

log = get_logger(__name__)

ROUTE_INVESTIGATE = "investigate"
ROUTE_HUMAN_GATE = "human_gate"
ROUTE_VERDICT = "verdict"


def _has_disagreement(findings: list[Finding]) -> tuple[bool, str]:
    """True if two specialists rate the same policy at different severities.

    The plan words this as severities spanning ``info/warn`` vs ``block``, but rule 2 already
    escalated every set containing a block, so that reading is unreachable — the rule would be
    dead code and ``EscalationReason.disagreement`` unusable. Ordering it after rule 2 "by
    design" only makes sense if it catches what survives rule 2, so the divide checked here is
    any severity split between specialists on one policy (see DECISION_LOG entry 8).
    """
    for policy_id in dict.fromkeys(f.policy_id for f in findings):
        if contested([f for f in findings if f.policy_id == policy_id]):
            return True, policy_id
    return False, ""


async def reconcile(state: ReviewState) -> dict[str, object]:
    settings = get_settings()
    findings = state.specialist_findings

    # Rule 1: an escalation was already recorded upstream (e.g. specialist timeout).
    if state.escalation is not None:
        return _route(state, ROUTE_HUMAN_GATE)

    # Rule 2: any hard block routes straight to the human.
    if any(f.severity == Severity.block for f in findings):
        return _route(state, ROUTE_HUMAN_GATE)

    # Rule 2, continued: the scan is a fixed pattern, so no model may talk a block-level hit away.
    hits = state.investigation.static_analysis if state.investigation is not None else []
    blocking = [f"{h.rule_id} at {h.path}:{h.line}" for h in hits if h.severity == Severity.block]
    if blocking:
        detail = f"the static scan found a blocking match: {', '.join(blocking)}"
        return _route(
            state, ROUTE_HUMAN_GATE, EscalationRecord(reason="static_block", detail=detail)
        )

    # Rule 2, continued: a failed investigation answered nothing. A retry would fail too.
    if state.investigation is not None and state.investigation.failed:
        return _route(
            state,
            ROUTE_HUMAN_GATE,
            EscalationRecord(
                reason="investigation_failed",
                # The summary can be the whole transcript, and the panel beside it shows it in full.
                detail=f"the investigation failed: {state.investigation.summary[:300]}",
            ),
        )

    needs_context = any(f.needs_more_context for f in findings)

    # Rule 3: unanswered questions and loop budget remaining -> investigate.
    if needs_context and state.loop_count < settings.gate_max_cycles:
        return _route(state, ROUTE_INVESTIGATE)

    # Rule 4: unanswered questions but budget exhausted -> escalate.
    if needs_context:
        detail = (
            f"loop budget of {settings.gate_max_cycles} investigation cycle(s) exhausted "
            "with open questions remaining"
        )
        return _route(state, ROUTE_HUMAN_GATE, EscalationRecord(reason="max_cycles", detail=detail))

    # Rule 5: contested call across specialists on the same policy.
    disagree, policy_id = _has_disagreement(findings)
    if disagree:
        return _route(
            state,
            ROUTE_HUMAN_GATE,
            EscalationRecord(
                reason="disagreement",
                detail=f"specialists disagree on policy {policy_id}",
            ),
        )

    # Rule 6: the gate approves by itself only when no rule is broken or undecided, whatever the
    # steps above missed. And a person who asked for more information decides: approve and reject go
    # straight to the verdict, so any decision seen here is a request_info.
    unsettled = any(
        r.result in (RuleOutcome.broken, RuleOutcome.undecided) for r in rule_results(state)
    )
    if unsettled or state.human_decision is not None:
        return _route(state, ROUTE_HUMAN_GATE)

    # Rule 7: clean.
    return _route(state, ROUTE_VERDICT)


def _route(
    state: ReviewState, route: str, escalation: EscalationRecord | None = None
) -> dict[str, object]:
    log.debug("reconcile_route", pr_id=state.pr_id, route=route, loop_count=state.loop_count)
    update: dict[str, object] = {"route": route, "rule_results": rule_results(state)}
    if escalation is not None:
        update["escalation"] = escalation
    return update
