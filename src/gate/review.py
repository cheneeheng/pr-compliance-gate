"""Review one pull request from Python, without the web page.

The review runs the graph and the adapter that the page uses, so all ways to ask judge alike. The
graph stops where the page would ask a person, and the results are in its state by then: such a rule
comes back as ``broken`` or ``undecided``, and nobody is asked.
"""

from __future__ import annotations

import asyncio
import logging
import tempfile
from pathlib import Path
from uuid import uuid4

import structlog
from langgraph.checkpoint.memory import InMemorySaver

from gate.config import Settings, settings_without_dotenv, use_settings
from gate.errors import GateError, ReviewError
from gate.graph.build import compile_graph
from gate.graph.checkpoint import use_state_allowlist
from gate.graph.results import unsettled
from gate.graph.state import RuleOutcome, RuleResult
from gate.intake.retrieval import validate_policy_index
from gate.intake.sources import GitHubSource, seeded_state
from gate.intake.sources.github import display_id
from gate.logging import configure_logging
from gate.telemetry.tracing import review_run_span, set_run_outcome_attributes, trace_id_of

__all__ = ["ReviewError", "RuleOutcome", "RuleResult", "review_pull_request"]


def review_pull_request(pr_url: str, rules: str | Path | None = None) -> list[RuleResult]:
    """Check the pull request at ``pr_url`` against every rule and return one result for each.

    ``rules`` is a folder with rule files of your own, checked next to the predefined ones. Without
    it, ``GATE_EXTRA_POLICY_DIR`` applies. All settings come from the environment and are read for
    each call. Only ``ANTHROPIC_API_KEY`` and ``GATE_GITHUB_TOKEN`` may also stand in a ``.env``
    file in the working folder, because a pull request could bring one that changes its own review.

    The pull request follows the rules when no result is ``broken`` or ``undecided``. A ``reason``
    can come from a model that read the pull request, so treat it as untrusted text.

    Raises ``ReviewError`` with the cause when the pull request could not be reviewed.

    The call takes minutes and blocks. Code that runs an event loop calls it with
    ``await asyncio.to_thread(review_pull_request, url)``. It keeps nothing: the clone goes to a
    temporary folder that is removed at the end. If the program has set up OpenTelemetry, its
    exporter gets the spans of the review, which hold the diff, unless ``GATE_OTEL_ENABLED=false``.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass  # no loop runs here, as it should be
    else:
        raise ReviewError(
            "this thread already runs an event loop. Call "
            "`await asyncio.to_thread(review_pull_request, url)` instead"
        )
    if not structlog.is_configured():
        configure_logging(logging.WARNING, stderr=True)

    secrets: list[str] = []
    try:
        settings = settings_without_dotenv()
        secrets = [settings.anthropic_api_key, settings.gate_github_token]
        if rules == "":  # `Path("")` is the working folder
            raise ReviewError("the name of the folder with your own rules is empty")
        if rules is not None:
            settings = settings.model_copy(update={"gate_extra_policy_dir": Path(rules)})
        validate_policy_index(settings)  # before anything is asked or paid
        if not settings.anthropic_api_key:
            raise ReviewError(
                "ANTHROPIC_API_KEY is not set. Set it in the environment or in a .env file in the "
                "working folder"
            )
        with tempfile.TemporaryDirectory(prefix="gate-", ignore_cleanup_errors=True) as folder:
            settings = settings.model_copy(update={"gate_workspace_dir": Path(folder)})
            return asyncio.run(
                _review(pr_url, settings),
                # On Windows only this loop can start a subprocess, whatever policy the program set.
                loop_factory=getattr(asyncio, "ProactorEventLoop", None),
            )
    except Exception as exc:  # noqa: BLE001 — the one documented error, whatever went wrong
        cause = str(exc) if isinstance(exc, GateError) else f"{type(exc).__name__}: {exc}"
        for secret in filter(None, secrets):
            cause = cause.replace(secret, "[secret]")
        # `from None`, because the text of the first error can hold what was just taken out.
        raise ReviewError(cause) from None


async def _review(pr_url: str, settings: Settings) -> list[RuleResult]:
    use_settings(settings)  # `asyncio.run` gave this task a context of its own, so it ends with it
    source = GitHubSource()
    ref = await source.resolve(pr_url)
    thread_id = uuid4().hex
    with review_run_span(display_id(ref), thread_id, source=source.source_name) as span:
        payload = await source.load(pr_url, ref)
        if payload.escalation is not None:
            raise ReviewError(payload.escalation.detail)
        state = seeded_state(payload, source.source_name, thread_id, trace_id_of(span))
        graph = compile_graph(use_state_allowlist(InMemorySaver()))
        values = await graph.ainvoke(state, {"configurable": {"thread_id": thread_id}})
        set_run_outcome_attributes(span, values)
    results: list[RuleResult] = values["rule_results"]
    if "__interrupt__" in values and not unsettled(results):
        # No known case. The caller sees only the results, and these would say that all is well.
        raise ReviewError("the review waits for a person, but no rule says why")
    return results
