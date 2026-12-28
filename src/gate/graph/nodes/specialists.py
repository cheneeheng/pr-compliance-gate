"""Specialist nodes — security and license review, run as a parallel fan-out.

Each specialist sees only its own policy slice (keeps prompts small, citations checkable). Each
call is timeout-wrapped: on timeout the node writes a timeout escalation and returns no
findings, so the graph proceeds instead of hanging. A cut or refused answer goes the same way. Each
run also records which rules it checked and whether its silence on them counts
(``SpecialistCheck``). After an investigation, the report summary is appended to the specialists'
context.
"""

from __future__ import annotations

import asyncio

from pydantic import BaseModel, Field

from gate.config import Settings, get_settings
from gate.errors import IncompleteAnswerError
from gate.graph.state import (
    NEVER_LOADED,
    EscalationRecord,
    Finding,
    FindingBatch,
    PolicyChunk,
    ReviewState,
    SpecialistCheck,
    Specialty,
)
from gate.llm.models import cut_files, specialist_model, structured_call, truncate_diff_by_file
from gate.llm.prompts import specialist_system, untrusted
from gate.logging import get_logger

log = get_logger(__name__)

# Rule ids with this prefix go to the license specialist. Every other id goes to the security
# specialist, so a rule with an id nobody foresaw still has a reviewer.
_LICENSE_PREFIX = "LIC-"


class _FindingList(BaseModel):
    """Structured-output wrapper — with_structured_output needs a single schema."""

    findings: list[Finding] = Field(default_factory=list)


def _policy_slice(state: ReviewState, specialty: Specialty) -> list[PolicyChunk]:
    wants_license = specialty == Specialty.license
    return [
        c for c in state.policy_context if c.policy_id.startswith(_LICENSE_PREFIX) == wants_license
    ]


def _render(chunks: list[PolicyChunk]) -> str:
    return "\n\n".join(f"[{c.policy_id}] ({c.source_file})\n{c.text}" for c in chunks)


def _unseen(state: ReviewState, settings: Settings) -> str:
    """Why the prompt does not hold the whole change, or an empty string."""
    if state.escalation is not None and state.escalation.reason in NEVER_LOADED:
        return "the pull request never loaded"
    cut = cut_files(state.diff, state.files_changed, settings.gate_max_diff_chars)
    return f"the specialist did not see {len(cut)} changed file(s) whole" if cut else ""


async def _run_specialist(state: ReviewState, specialty: Specialty) -> dict[str, object]:
    chunks = _policy_slice(state, specialty)
    if not chunks:
        return {}  # no rule to check, so nothing to pay for and nothing that can go wrong
    settings: Settings = get_settings()
    # Per-file-aware, so a specialist always sees whole hunks and the trailing marker names the
    # files the budget dropped — it can flag "I could not see X" instead of judging in ignorance.
    diff = truncate_diff_by_file(state.diff, settings.gate_max_diff_chars)
    policy_ids = [c.policy_id for c in chunks]

    def _check(problem: str) -> dict[str, SpecialistCheck]:
        return {specialty.value: SpecialistCheck(policy_ids=policy_ids, problem=problem)}

    user = f"Diff:\n{untrusted(diff)}\n\nPolicy chunks:\n{_render(chunks)}"
    if state.investigation is not None:
        user += f"\n\nInvestigation notes:\n{untrusted(state.investigation.summary)}"
        # Concrete evidence, so a specialist can cite rule/path/line in a Finding.description and
        # raise severity to `block` with something behind it. `merge_findings` is what makes the
        # raise visible: the re-run's batch *replaces* this specialist's prior findings, so the
        # pre-semgrep `needs_more_context` note does not linger beside the evidence-backed block.
        evidence = "\n".join(
            f"- {f.rule_id} {f.path}:{f.line} ({f.severity.value})"
            for f in state.investigation.static_analysis
        )
        if evidence:
            user += f"\n\nStatic analysis hits:\n{untrusted(evidence)}"

    try:
        result = await asyncio.wait_for(
            structured_call(
                specialist_model(settings),
                _FindingList,
                specialist_system(specialty.value),
                user,
            ),
            timeout=settings.gate_specialist_timeout_s,
        )
    except TimeoutError:
        log.info("specialist_timeout", pr_id=state.pr_id, specialist=specialty.value)
        return {
            "specialist_checks": _check("the specialist ran out of time"),
            "escalation": EscalationRecord(
                reason="timeout",
                detail=f"{specialty.value} specialist exceeded "
                f"{settings.gate_specialist_timeout_s:.0f}s and was skipped",
            ),
        }

    except IncompleteAnswerError as exc:
        log.info("specialist_incomplete", pr_id=state.pr_id, specialist=specialty.value)
        return {
            "specialist_checks": _check(f"the specialist gave no complete answer: {exc}"),
            "escalation": EscalationRecord(
                reason="incomplete_answer",
                detail=f"{specialty.value} specialist gave no complete answer: {exc}",
            ),
        }

    # Trust the routing key, not the model: force the specialist field to match this node.
    findings = [f.model_copy(update={"specialist": specialty}) for f in result.findings]
    log.debug("specialist_done", pr_id=state.pr_id, specialist=specialty.value, n=len(findings))
    update: dict[str, object] = {
        "specialist_checks": _check(_unseen(state, settings)),
        "specialist_findings": FindingBatch(specialist=specialty, findings=findings),
    }
    unknown = sorted({f.policy_id for f in findings} - set(policy_ids))
    if unknown:
        update["specialist_checks"] = _check(
            f"the specialist cited a rule it was not given: {', '.join(unknown)}"
        )
        update["escalation"] = EscalationRecord(
            reason="unknown_policy",
            detail=f"{specialty.value} specialist cited a rule it was not given: "
            f"{', '.join(unknown)}",
        )
    return update


async def security_specialist(state: ReviewState) -> dict[str, object]:
    return await _run_specialist(state, Specialty.security)


async def license_specialist(state: ReviewState) -> dict[str, object]:
    return await _run_specialist(state, Specialty.license)
