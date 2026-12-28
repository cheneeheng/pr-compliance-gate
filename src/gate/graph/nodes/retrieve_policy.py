"""retrieve_policy node — thin wrapper over intake.retrieval.

A review that brought its rules with it, as one from ``review_pull_request`` does, keeps those.

Runs first, also for a pull request that failed to load, so that such a review lists its rules too.
"""

from __future__ import annotations

from gate.graph.results import rule_results
from gate.graph.state import ReviewState
from gate.intake.retrieval import retrieve
from gate.logging import get_logger

log = get_logger(__name__)


async def retrieve_policy(state: ReviewState) -> dict[str, object]:
    chunks = state.policy_context or retrieve()
    log.debug("retrieved_policy", pr_id=state.pr_id, chunks=len(chunks))
    # Every rule starts as `undecided`, so a review that stops here or breaks later shows no pass.
    results = rule_results(state.model_copy(update={"policy_context": chunks}))
    return {"policy_context": chunks, "rule_results": results}
