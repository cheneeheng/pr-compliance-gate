"""The result of every rule for one pull request. Pure Python, no LLM.

A rule is ``passed`` only on evidence: a specialist had it in its prompt, saw the whole change and
raised nothing. Every other silence is ``undecided``, because a user acts on the answer and a rule
that nobody checked looks the same as one that passed.
"""

from __future__ import annotations

from gate.graph.state import Finding, ReviewState, RuleOutcome, RuleResult, Severity


def rule_results(state: ReviewState) -> list[RuleResult]:
    """One result per rule the gate holds. A finding on any other name gets none."""
    return [_judge(state, chunk.policy_id) for chunk in state.policy_context]


def unsettled(results: list[RuleResult]) -> bool:
    """True if a rule is broken or undecided, so the gate may not approve by itself."""
    return any(r.result in (RuleOutcome.broken, RuleOutcome.undecided) for r in results)


def contested(findings: list[Finding]) -> bool:
    """True if the specialists rate one rule, the one all ``findings`` are on, differently."""
    return len({f.specialist for f in findings}) > 1 and len({f.severity for f in findings}) > 1


def _judge(state: ReviewState, policy_id: str) -> RuleResult:
    findings = [f for f in state.specialist_findings if f.policy_id == policy_id]
    said = {
        severity: "; ".join(f.description for f in findings if f.severity == severity)
        for severity in {f.severity for f in findings}
    }
    if Severity.block in said:  # first, because one clear breach is enough
        result, reason = RuleOutcome.broken, said[Severity.block]
    elif doubt := _doubt(state, policy_id, findings):
        result, reason = RuleOutcome.undecided, doubt
    elif Severity.warn in said:
        result, reason = RuleOutcome.warning, said[Severity.warn]
    else:
        silence = "the specialist that checked it raised no concern"
        result, reason = RuleOutcome.passed, said.get(Severity.info, silence)
    if state.investigation is not None and state.investigation.missing_scan:
        # On every rule, because both specialists check all of them again after an investigation. It
        # changes no result: the scanner is optional.
        reason += f" (no complete static scan: {state.investigation.missing_scan})"
    return RuleResult(policy_id=policy_id, result=result, reason=reason)


def _doubt(state: ReviewState, policy_id: str, findings: list[Finding]) -> str:
    """Why nobody can say yet whether the change follows this rule, or an empty string."""
    check = next((c for c in state.specialist_checks.values() if policy_id in c.policy_ids), None)
    if check is None:
        why = f" ({state.escalation.detail})" if state.escalation else ""
        return f"no specialist has checked it yet{why}"
    if check.problem:
        return check.problem
    if state.investigation is not None:
        held = {chunk.policy_id for chunk in state.policy_context}
        for hit in state.investigation.static_analysis:
            # The shipped scan rules start their message with the id of the rule they stand for. A
            # match that names no rule could be about any of them.
            named = hit.message.partition(":")[0]
            if hit.severity == Severity.block and (named == policy_id or named not in held):
                return f"the static scan found a blocking match at {hit.place}"
        if state.investigation.failed:
            cause = state.investigation.cause_of_failure
            why = f" ({cause})" if cause else ""
            left = "what it left open may be about this rule"
            return f"an earlier investigation failed{why}, and {left}"
    questions = [f.description for f in findings if f.needs_more_context]
    if questions:
        return f"open question: {'; '.join(questions)}"
    if contested(findings):
        return "the specialists rate it differently"
    return ""
