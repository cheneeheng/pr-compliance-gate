"""investigate node — runs the autonomous investigator sub-agent behind the cost gate.

Delegates the tool loop to the Agent SDK harness in ``agents.investigator``. This is the sole
place ``loop_count`` is incremented, so a resumed checkpoint cannot count twice.
"""

from __future__ import annotations

from gate.agents.investigator import run_investigation
from gate.config import get_settings
from gate.graph.results import rule_results
from gate.graph.state import ReviewState
from gate.logging import get_logger

log = get_logger(__name__)


async def investigate(state: ReviewState) -> dict[str, object]:
    report = await run_investigation(state, get_settings())
    log.info(
        "investigation_done",
        pr_id=state.pr_id,
        tool_calls=report.tool_calls_count,
        cost_usd=report.cost_estimate_usd,
    )
    if state.investigation is not None:
        # The tree is the same, so what an earlier scan matched is still there although this round
        # may not have scanned. And this round answered its own questions, not a failed one's.
        earlier = state.investigation
        new = [hit for hit in report.static_analysis if hit not in earlier.static_analysis]
        report = report.model_copy(
            update={
                "static_analysis": earlier.static_analysis + new,
                "semgrep_runs": earlier.semgrep_runs + report.semgrep_runs,
                "scan_problem": earlier.missing_scan
                and report.missing_scan
                and (report.scan_problem or earlier.missing_scan),
                "failed": earlier.failed or report.failed,
            }
        )
    # Both specialists check again now. Until they have, the results of the last pass do not count.
    unchecked = state.model_copy(update={"specialist_checks": {}})
    return {
        "investigation": report,
        "loop_count": state.loop_count + 1,
        "rule_results": rule_results(unchecked),
    }
