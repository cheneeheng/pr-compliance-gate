"""Autonomous investigator sub-agent (Claude Agent SDK).

LangGraph sees one node (``investigate``) with one entry and one exit; the Agent SDK owns the
inner tool loop. The agent gets four read-only, sandboxed tools over the change's workspace — a
fixture snapshot or a live PR's clone — and hard budgets on turns, tool calls, per-file bytes, and
semgrep runs. Budget exhaustion or SDK error never
raises into the graph — it returns an inconclusive report, so failure lands on a human at the
gate, never in a stack trace.

SDK-surface note: this targets the ``claude-agent-sdk`` in-process MCP tool API
(``tool`` / ``create_sdk_mcp_server`` / ``ClaudeAgentOptions`` / ``query``). The SDK is young
and its option surface moves — verify names against the installed version. Message/usage
extraction below is duck-typed on purpose to tolerate minor surface drift.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from claude_agent_sdk import (
    ClaudeAgentOptions,
    McpSdkServerConfig,
    SdkMcpTool,
    create_sdk_mcp_server,
    query,
    tool,
)
from opentelemetry import trace
from opentelemetry.context import Context
from pydantic import BaseModel, ConfigDict, Field

from gate.agents.tools.semgrep import render as render_semgrep
from gate.agents.tools.semgrep import run_semgrep
from gate.config import Settings, without_secrets
from gate.graph.state import (
    DecisionAction,
    InvestigationReport,
    ReviewState,
    Severity,
    StaticFinding,
    in_a_few_words,
)
from gate.llm.models import effort_for, estimate_cost, investigator_model, structured_call
from gate.llm.prompts import investigator_system, untrusted
from gate.logging import get_logger
from gate.paths import repo_snapshot_dir
from gate.runtime import UNSUPPORTED_LOOP_REASON, loop_supports_subprocess
from gate.telemetry.tracing import run_context, tracer

log = get_logger(__name__)

_SERVER_NAME = "gate"
_ALLOWED_TOOLS = [
    f"mcp__{_SERVER_NAME}__read_file",
    f"mcp__{_SERVER_NAME}__grep_repo",
    f"mcp__{_SERVER_NAME}__list_dir",
    f"mcp__{_SERVER_NAME}__run_semgrep",
]
# Blocking scan matches kept past GATE_SEMGREP_MAX_RESULTS.
_MAX_EXTRA_BLOCKS = 20
# The turn and tool budgets do not grow while the CLI hangs, so the clock ends the loop too.
# less-code: an estimate with room for the default 8 turns and 2 scans. Make it a setting if
# somebody raises GATE_INVESTIGATOR_MAX_TURNS and runs into it.
_MAX_LOOP_S = 900.0
_GREP_MAX_HITS = 40
_GREP_MAX_LINE_CHARS = 300
# What one search reads. The tree is the pull request author's, so neither has a natural bound.
_GREP_MAX_FILE_BYTES = 1_000_000
_GREP_MAX_TOTAL_BYTES = 50_000_000


@dataclass
class _Tracker:
    """Per-run mutable state shared with the tool closures."""

    max_tool_calls: int
    max_file_chars: int
    max_semgrep_runs: int
    max_semgrep_results: int
    files_changed: list[str] = field(default_factory=list)  # each scan covers them
    tool_calls: int = 0
    files_examined: list[str] = field(default_factory=list)
    semgrep_runs: int = 0
    scan_problem: str = ""  # as in the report
    static_findings: list[StaticFinding] = field(default_factory=list)
    # The investigation span's context, captured before the loop starts. Tool closures run inside
    # the SDK's own tasks, which ambient OTel context does not follow, so it is passed explicitly.
    span_context: Context | None = None

    def budget_exhausted(self) -> bool:
        """True once the cap is spent. Checked *before* incrementing, so a refused call is not
        counted and ``tool_calls`` can never exceed ``max_tool_calls``."""
        return self.tool_calls >= self.max_tool_calls


def _tool_text(text: str, *, is_error: bool = False) -> dict[str, object]:
    """Shape a tool result for the SDK. Errors are returned, never raised."""
    return {"content": [{"type": "text", "text": text}], "is_error": is_error}


def _truncate(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    half = max_chars // 2
    return f"{text[:half]}\n[... truncated {len(text) - 2 * half} chars ...]\n{text[-half:]}"


def resolve_in_sandbox(root: Path, path_str: str) -> Path | None:
    """Resolve ``path_str`` under ``root``, or None if it escapes the sandbox.

    Blocks ``..`` traversal and absolute paths pointing outside the snapshot. Pure and
    module-level so the sandbox can be unit-tested without the SDK.
    """
    candidate = (root / path_str).resolve()
    return candidate if candidate.is_relative_to(root) else None


def _own_files(root: Path) -> Iterator[Path]:
    """Every regular file of the snapshot, without ``.git`` and without following any link.

    A link inside the snapshot loses nothing by being skipped: its target is visited as itself.
    """
    for folder, subfolders, names in os.walk(root):
        subfolders[:] = sorted(name for name in subfolders if name != ".git")
        for name in sorted(names):
            file = Path(folder, name)
            if file.is_file() and not file.is_symlink():
                yield file


def _grep(root: Path, pattern: str, max_chars: int) -> str:
    """Substring search over the snapshot, bounded in what it reads and in what it returns.

    Blocking; the tool runs it in a thread. A search that hit a limit says so first, because an
    author could hide code behind padding or behind many harmless matches.
    """
    hits: list[str] = []
    notes: list[str] = []
    remaining = _GREP_MAX_TOTAL_BYTES
    for file in _own_files(root):
        limit = min(_GREP_MAX_FILE_BYTES, remaining)
        try:
            with file.open("rb") as handle:
                data = handle.read(limit + 1)
        except OSError:
            continue
        if len(data) > limit:
            notes = ["[incomplete: content past the search's size limit was not searched]"]
            data = data[:limit]
        remaining -= len(data)
        for i, line in enumerate(data.decode(errors="replace").splitlines(), start=1):
            at = line.find(pattern)
            if at >= 0 and len(hits) <= _GREP_MAX_HITS:  # one more than shown, to know of it
                start = max(0, at - _GREP_MAX_LINE_CHARS // 2)
                shown = line[start : start + _GREP_MAX_LINE_CHARS].strip()
                hits.append(f"{file.relative_to(root).as_posix()}:{i}: {shown}")
        if len(hits) > _GREP_MAX_HITS:
            break
    answer = "\n".join([*notes, *(hits[:_GREP_MAX_HITS] or ["no matches"])])
    if len(hits) > _GREP_MAX_HITS or len(answer) > max_chars:
        answer = f"[incomplete: there are more matches. Search for something longer]\n{answer}"
    return answer[:max_chars]


@contextmanager
def tool_span(tracker: _Tracker, name: str, target: str) -> Iterator[trace.Span]:
    """One child span per tool call, carrying the tool name and its sandboxed argument.

    Parented explicitly to the investigation span: the SDK runs tool handlers on its own tasks,
    which ambient OTel context does not follow. This is what makes the cost gate *demonstrable*
    rather than asserted — the trace shows the harness stopping at its budget.

    Yields the span so a tool can add its own result attributes; duration comes free from the
    span itself.
    """
    with tracer().start_as_current_span(
        f"gate.investigator.tool.{name}",
        context=tracker.span_context,
        attributes={"tool.name": name, "tool.target": target},
    ) as span:
        yield span


def _blocking_past_limit(findings: list[StaticFinding]) -> list[StaticFinding]:
    """The blocking matches among those past the limit: many harmless ones must not hide them.

    Bounded too, because every match goes into the next prompt. The last entry then counts the rest.
    It names no rule, so every rule becomes undecided.
    """
    blocking = [f for f in findings if f.severity == Severity.block]
    more = len(blocking) - _MAX_EXTRA_BLOCKS
    if more <= 0:
        return blocking
    rest = StaticFinding(
        rule_id="more-blocking-matches",
        severity=Severity.block,
        path=f"{more} more places",
        line=0,
        message=f"{more} more blocking matches are not listed",
    )
    return [*blocking[:_MAX_EXTRA_BLOCKS], rest]


def _build_tools(root: Path, tracker: _Tracker, settings: Settings) -> list[SdkMcpTool[object]]:
    """Build the four sandboxed tool closures over ``root``. Separate from server construction
    so the sandbox and budget behavior can be unit-tested without running the SDK loop."""

    def _resolve(path_str: str) -> Path | None:
        return resolve_in_sandbox(root, path_str)

    @tool("read_file", "Read a UTF-8 text file inside the change's repo snapshot.", {"path": str})
    async def read_file(args: dict[str, object]) -> dict[str, object]:
        with tool_span(tracker, "read_file", str(args.get("path", ""))):
            if tracker.budget_exhausted():
                return _tool_text("tool-call budget exhausted; stop and report.", is_error=True)
            tracker.tool_calls += 1
            path = _resolve(str(args.get("path", "")))
            if path is None or not path.is_file():
                return _tool_text(f"no such file in snapshot: {args.get('path')!r}", is_error=True)
            rel = path.relative_to(root).as_posix()
            if rel not in tracker.files_examined:
                tracker.files_examined.append(rel)
            return _tool_text(
                _truncate(
                    path.read_text(encoding="utf-8", errors="replace"), tracker.max_file_chars
                )
            )

    @tool(
        "grep_repo",
        "Search the repo snapshot for a substring/regex-free pattern.",
        {"pattern": str},
    )
    async def grep_repo(args: dict[str, object]) -> dict[str, object]:
        with tool_span(tracker, "grep_repo", str(args.get("pattern", ""))):
            if tracker.budget_exhausted():
                return _tool_text("tool-call budget exhausted; stop and report.", is_error=True)
            tracker.tool_calls += 1
            pattern = str(args.get("pattern", ""))
            if not pattern:
                return _tool_text("empty pattern", is_error=True)
            return _tool_text(await asyncio.to_thread(_grep, root, pattern, tracker.max_file_chars))

    @tool("list_dir", "List entries of a directory inside the repo snapshot.", {"path": str})
    async def list_dir(args: dict[str, object]) -> dict[str, object]:
        with tool_span(tracker, "list_dir", str(args.get("path", "."))):
            if tracker.budget_exhausted():
                return _tool_text("tool-call budget exhausted; stop and report.", is_error=True)
            tracker.tool_calls += 1
            path = _resolve(str(args.get("path", ".")))
            if path is None or not path.is_dir():
                return _tool_text(
                    f"no such directory in snapshot: {args.get('path')!r}", is_error=True
                )
            entries = sorted(f"{p.name}/" if p.is_dir() else p.name for p in path.iterdir())
            return _tool_text(_truncate("\n".join(entries) or "(empty)", tracker.max_file_chars))

    @tool(
        "run_semgrep",
        "Run the pinned local semgrep ruleset over a path inside the workspace, and always over "
        "every file changed in this PR. Returns rule id, path, line and message for each hit.",
        {"path": str},
    )
    async def run_semgrep_tool(args: dict[str, object]) -> dict[str, object]:
        with tool_span(tracker, "run_semgrep", str(args.get("path", "."))) as span:
            if tracker.budget_exhausted():
                return _tool_text("tool-call budget exhausted; stop and report.", is_error=True)
            # Semgrep is not exempt from the tool-call budget just because it is deterministic.
            tracker.tool_calls += 1
            if tracker.semgrep_runs >= tracker.max_semgrep_runs:
                return _tool_text(
                    "semgrep run budget exhausted; do not re-run it on an unchanged tree.",
                    is_error=True,
                )
            path = _resolve(str(args.get("path", ".")))
            if path is None or not path.exists():
                return _tool_text(f"no such path in workspace: {args.get('path')!r}", is_error=True)
            # A failed run still counts. Otherwise a broken scanner is free to retry, and the
            # agent — told the tool is available — burns its turn budget on it instead of
            # falling back to read_file.
            scanned = tracker.semgrep_runs > 0 and not tracker.scan_problem
            tracker.semgrep_runs += 1
            if not scanned:  # stands if an error breaks the scan off below
                tracker.scan_problem = "the scan broke off"
            changed = [file for name in tracker.files_changed if (file := _resolve(name))]
            findings, reason = await run_semgrep(
                path, root, settings, [file for file in changed if file.is_file()]
            )
            tracker.scan_problem = "" if scanned else in_a_few_words(reason or "")
            # Rule-hit count on the span; the span's own timing supplies the duration.
            span.set_attribute("gate.semgrep.rule_hits", len(findings))
            if reason is not None and not findings:
                return _tool_text(f"semgrep unavailable: {reason}", is_error=True)
            limit = tracker.max_semgrep_results
            tracker.static_findings += findings[:limit]
            tracker.static_findings += _blocking_past_limit(findings[limit:])
            answer = render_semgrep(findings, tracker.max_semgrep_results)
            if reason is not None:
                answer = f"[incomplete: {reason}]\n{answer}"
            return _tool_text(_truncate(answer, tracker.max_file_chars))

    return [read_file, grep_repo, list_dir, run_semgrep_tool]


def _make_server(root: Path, tracker: _Tracker, settings: Settings) -> McpSdkServerConfig:
    """Build the in-process MCP server exposing the four sandboxed tools."""
    return create_sdk_mcp_server(
        name=_SERVER_NAME, version="1.0.0", tools=_build_tools(root, tracker, settings)
    )


def _system_prompt(settings: Settings) -> str:
    return investigator_system(
        settings.gate_investigator_max_turns, settings.gate_investigator_max_tool_calls
    )


def _open_questions(state: ReviewState) -> list[str]:
    questions = [
        # Written by a model that read the diff. The person's note below is not fenced: it is the
        # one question that comes from the gate's own side.
        untrusted(f.description)
        for f in state.specialist_findings
        if f.needs_more_context and f.description
    ]
    # A human 'request_info' note is a first-class investigation lead.
    decision = state.human_decision
    if decision and decision.action == DecisionAction.request_info and decision.note:
        questions.append(decision.note)
    return questions


def _build_prompt(state: ReviewState, questions: list[str]) -> str:
    q_block = "\n".join(f"- {q}" for q in questions) or "- (no explicit questions; summarize risk)"
    leads = ", ".join(state.files_changed) or "(none)"
    return (
        "Open questions to settle:\n"
        f"{q_block}\n\n"
        f"Files changed in this PR (starting leads):\n{untrusted(leads)}\n\n"
        "Investigate using the sandboxed tools, then give your final report."
    )


def _extract_cost(message: object, settings: Settings) -> float:
    """Read cost from a ResultMessage, tolerating SDK surface drift."""
    direct = getattr(message, "total_cost_usd", None)
    if isinstance(direct, (int, float)):
        return float(direct)
    usage = getattr(message, "usage", None)
    if isinstance(usage, dict):
        return estimate_cost(
            settings.gate_model_investigator,
            int(usage.get("input_tokens", 0)),
            int(usage.get("output_tokens", 0)),
        )
    return 0.0


def _message_text(message: object) -> str:
    """Best-effort extraction of assistant/result text from an SDK message."""
    result = getattr(message, "result", None)
    if isinstance(result, str):
        return result
    content = getattr(message, "content", None)
    if isinstance(content, list):
        parts = [getattr(b, "text", "") for b in content if getattr(b, "text", "")]
        return "\n".join(p for p in parts if p)
    return ""


class _InvestigationAnswer(BaseModel):
    """Model-authored narrative for the final structured-output turn. The harness owns the
    metrics (``tool_calls_count``, ``cost_estimate_usd``, ``files_examined``); the model writes
    only the answer, so those are never trusted from the model."""

    model_config = ConfigDict(extra="forbid")

    summary: str
    findings: list[str] = Field(default_factory=list)


async def _summarize(
    questions: list[str], transcript: str, files: list[str], settings: Settings
) -> _InvestigationAnswer:
    """Final structured-output turn: distil the loop transcript into an InvestigationReport."""
    q_block = "\n".join(f"- {q}" for q in questions) or "- (no explicit questions)"
    user = (
        f"Open questions:\n{q_block}\n\n"
        f"Files you examined:\n{untrusted(', '.join(files) or '(none)')}\n\n"
        f"Your investigation notes:\n{untrusted(transcript or '(no notes produced)')}\n\n"
        "Produce your final report: a concise summary answering the questions, and the concrete "
        "findings that settle them (one string each)."
    )
    return await structured_call(
        investigator_model(settings), _InvestigationAnswer, _system_prompt(settings), user
    )


async def run_investigation(state: ReviewState, settings: Settings) -> InvestigationReport:
    """Run the bounded agent loop and return a report. Never raises into the graph.

    ``context=`` here does something different from everywhere else it appears. Elsewhere it
    repairs a lost parent across a task boundary; here the ambient parent is intact — the
    ``gate.node.investigate`` span is current, since ``traced_node`` wraps the caller on this same
    task — and passing the *run* context deliberately overrides it. So the investigation lands as
    a **peer** of the node spans, not a child of ``gate.node.investigate``.

    The trade: ``investigate`` is a six-line pass-through whose whole duration is this call, so
    nesting would draw two spans of the same length one inside the other. Flat, the investigation
    reads as one pipeline step alongside the others. Dropping the argument to "use ambient" is
    therefore not a cleanup — it re-shapes the trace, and
    ``test_tracing.py::test_the_investigator_span_is_a_peer_of_its_node_not_a_child`` fails.
    """
    with tracer().start_as_current_span(
        "gate.investigator.run",
        context=run_context(state.thread_id),
        attributes={"gate.pr_id": state.pr_id, "gate.loop_count": state.loop_count},
    ) as span:
        report = await _run_investigation(state, settings, span)
        span.set_attributes(
            {
                "gate.investigator.tool_calls": report.tool_calls_count,
                "gate.cost.investigator_usd": report.cost_estimate_usd,
                "gate.investigator.files_examined": len(report.files_examined),
                "gate.investigator.semgrep_runs": report.semgrep_runs,
                "gate.investigator.static_findings": len(report.static_analysis),
            }
        )
        return report


async def _run_investigation(
    state: ReviewState, settings: Settings, span: trace.Span
) -> InvestigationReport:
    # The sandbox root is injected by the adapter (a fixture's `repo/` snapshot or a live PR's
    # clone), never derived from `pr_id`. The `resolve()` + `is_relative_to()` check below is
    # unchanged in mechanism — only where the root comes from moved.
    root = Path(state.workspace_path or repo_snapshot_dir(state.pr_id)).resolve()
    tracker = _Tracker(
        max_tool_calls=settings.gate_investigator_max_tool_calls,
        max_file_chars=settings.gate_investigator_max_file_chars,
        max_semgrep_runs=settings.gate_semgrep_max_runs,
        max_semgrep_results=settings.gate_semgrep_max_results,
        files_changed=state.files_changed,
        span_context=trace.set_span_in_context(span),
    )
    if not root.is_dir():
        return InvestigationReport(
            summary=f"investigation inconclusive: no repo snapshot for {state.pr_id}",
            failed=True,
        )
    if not loop_supports_subprocess():
        return InvestigationReport(
            summary=(
                "investigation inconclusive: the Claude Code CLI the Agent SDK drives cannot "
                f"start — {UNSUPPORTED_LOOP_REASON}"
            ),
            failed=True,
        )

    questions = _open_questions(state)
    prompt = _build_prompt(state, questions)
    transcript_parts: list[str] = []
    cost = 0.0
    limit = asyncio.timeout(_MAX_LOOP_S)
    try:
        options = ClaudeAgentOptions(
            model=settings.gate_model_investigator,
            effort=effort_for(
                settings.gate_model_investigator, settings.gate_model_investigator_effort
            ),
            system_prompt=_system_prompt(settings),
            mcp_servers={_SERVER_NAME: _make_server(root, tracker, settings)},
            allowed_tools=_ALLOWED_TOOLS,
            # `allowed_tools` only pre-approves; these four are what take things away. Without them
            # the CLI offers every built-in tool (Read, Bash, WebFetch, ...) and loads the
            # operator's settings, hooks, plugins and MCP servers. `cwd` must never be set without
            # `setting_sources=[]`: the CLI would then run the hooks in the pull request's own
            # `.claude/` and read its CLAUDE.md as instructions.
            tools=[],
            # The CLI's start message lists these two all the same.
            disallowed_tools=["Monitor", "PushNotification"],
            setting_sources=[],
            strict_mcp_config=True,
            cwd=root,
            max_turns=settings.gate_investigator_max_turns,
            # The SDK spawns the Claude Code CLI, which inherits os.environ -- and the key is
            # read from .env by pydantic-settings, which never touches os.environ. Without this
            # the sub-agent is the one component running unauthenticated.
            # Attachments are off because the CLI itself expands `@/any/path` in a prompt into that
            # file's content, with no tool involved, and the prompt lists the pull request's file
            # names.
            # And the CLI would keep a transcript, the prompt included, below ~/.claude/projects.
            env={"CLAUDE_CODE_DISABLE_ATTACHMENTS": "1", "CLAUDE_CODE_SKIP_PROMPT_HISTORY": "1"}
            | (
                {"ANTHROPIC_API_KEY": settings.anthropic_api_key}
                if settings.anthropic_api_key
                else {}
            ),
        )
        turn = 0
        async with limit:
            async for message in query(prompt=prompt, options=options):
                turn += 1
                # One span per agent turn. Opened and closed around the message rather than held
                # open across the await: the SDK yields turn-by-turn, so a span per yielded message
                # is the honest granularity available without reaching into its internals.
                with tracer().start_as_current_span(
                    "gate.investigator.turn",
                    context=tracker.span_context,
                    attributes={"gate.turn": turn, "gate.message_type": type(message).__name__},
                ):
                    text = _message_text(message)
                    if text:
                        transcript_parts.append(text)
                    if type(message).__name__ == "ResultMessage":
                        cost = _extract_cost(message, settings)
    except Exception as exc:  # noqa: BLE001 — failure must land on a human, not the graph
        late = f"it took longer than {_MAX_LOOP_S:g} seconds"
        cause = late if limit.expired() else without_secrets(str(exc), settings)
        log.info("investigation_error", pr_id=state.pr_id, error=cause)
        return InvestigationReport(
            failed=True,
            summary=f"investigation inconclusive: {cause}",
            files_examined=tracker.files_examined,
            tool_calls_count=tracker.tool_calls,
            cost_estimate_usd=cost,
            static_analysis=tracker.static_findings,
            semgrep_runs=tracker.semgrep_runs,
            scan_problem=tracker.scan_problem,
        )

    # Final structured-output turn: the loop gathered evidence; this distils it into the report.
    transcript = "\n".join(transcript_parts)
    try:
        answer = await _summarize(questions, transcript, tracker.files_examined, settings)
    except Exception as exc:  # noqa: BLE001 — the synthesis turn must not raise into the graph
        cause = without_secrets(str(exc), settings)
        log.info("investigation_summarize_error", pr_id=state.pr_id, error=cause)
        return InvestigationReport(
            failed=True,
            summary=transcript or f"investigation inconclusive: {cause}",
            findings=[transcript] if transcript else [],
            files_examined=tracker.files_examined,
            tool_calls_count=tracker.tool_calls,
            cost_estimate_usd=cost,
            static_analysis=tracker.static_findings,
            semgrep_runs=tracker.semgrep_runs,
            scan_problem=tracker.scan_problem,
        )

    summary = answer.summary or "investigation inconclusive: no answer produced"
    out_of_budget = tracker.budget_exhausted()
    if out_of_budget:
        spent = f"all {tracker.max_tool_calls} tool calls were used"
        summary = f"investigation inconclusive: {spent}. {summary}"
    return InvestigationReport(
        failed=out_of_budget or not answer.summary,
        summary=summary,
        findings=answer.findings,
        files_examined=tracker.files_examined,
        tool_calls_count=tracker.tool_calls,
        cost_estimate_usd=cost,
        static_analysis=tracker.static_findings,
        semgrep_runs=tracker.semgrep_runs,
        scan_problem=tracker.scan_problem,
    )
