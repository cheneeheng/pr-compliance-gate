"""The investigator's semgrep tool: real static analysis inside the existing agent loop.

The other three tools are read-only exploration — ``read_file``, ``grep_repo``, ``list_dir`` — and
their findings are only as good as what grep surfaced, which for a *security and licensing* gate is
thin. Semgrep is added as a **tool inside the loop** rather than a new graph node, which
reinforces rather than dilutes the architectural claim that LangGraph sees one node and the Agent
SDK owns the inner loop.

Every failure mode returns ``semgrep unavailable: <reason>`` as a tool *result*. Nothing here
raises into the graph, consistent with the rest of the harness.
"""

from __future__ import annotations

import asyncio
import json
import secrets
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from gate.config import Settings
from gate.graph.state import Severity, StaticFinding
from gate.logging import get_logger
from gate.paths import RULES_DIR
from gate.runtime import UNSUPPORTED_LOOP_REASON, loop_supports_subprocess, stop

log = get_logger(__name__)

# semgrep's two severity scales mapped onto the gate's. CRITICAL, HIGH and anything not listed here
# count as `block`: a person who looks once too often costs less than a match nobody looks at.
_SEVERITY: dict[str, Severity] = {
    "WARNING": Severity.warn,
    "MEDIUM": Severity.warn,
    "INFO": Severity.info,
    "LOW": Severity.info,
}

# semgrep exits 1 when it finds something and 0 when it does not. Both are successful runs.
_OK_RETURN_CODES = (0, 1)

# semgrep's own limit for one file. A larger file that the pull request changes raises it, up to a
# ceiling, because one huge file would use up the time of the whole scan.
_MAX_FILE_BYTES = 1_000_000
_MAX_CHANGED_FILE_BYTES = 5_000_000


def rules_dir(settings: Settings) -> Path:
    return settings.gate_semgrep_rules_dir or RULES_DIR


def _display(path: str, root: Path) -> str:
    """``path`` relative to the workspace, or as it is when it lies outside."""
    try:
        return Path(path).resolve().relative_to(root).as_posix()
    except ValueError:
        return Path(path).as_posix()


def _shape(results: list[dict[str, Any]], root: Path) -> list[StaticFinding]:
    """Keep rule id, path, line, message and severity; drop the rest.

    semgrep JSON is large and mostly metadata — feeding it raw into the agent's context would
    spend the turn budget on noise.
    """
    findings: list[StaticFinding] = []
    for item in results:
        extra = item.get("extra") or {}
        start = item.get("start") or {}
        findings.append(
            StaticFinding(
                rule_id=str(item.get("check_id", "")),
                severity=_SEVERITY.get(str(extra.get("severity", "")).upper(), Severity.block),
                path=_display(str(item.get("path", "")), root),
                line=int(start.get("line", 0)),
                message=str(extra.get("message", "")).strip(),
            )
        )
    return findings


def _gaps(
    errors: list[dict[str, Any]], root: Path, changed: Sequence[Path], huge: Sequence[Path]
) -> str | None:
    """Name the changed files that are too large, not readable as code, or not read in time."""
    failed = {Path(str(error["path"])).resolve() for error in errors if error.get("path")}
    names = [_display(str(path), root) for path in changed if path in failed]
    limit = f"over {_MAX_CHANGED_FILE_BYTES // 1_000_000} MB"
    names += [f"{_display(str(path), root)} ({limit})" for path in huge]
    return f"changed files not scanned in full: {', '.join(names)}" if names else None


async def run_semgrep(
    target: Path, root: Path, settings: Settings, changed: Sequence[Path] = ()
) -> tuple[list[StaticFinding], str | None]:
    """Scan ``target`` and every ``changed`` file with the pinned local ruleset.

    Returns the findings and why the scan failed or left a gap in a changed file. The changed files
    are resolved paths. They are named one by one, because semgrep passes over folders such as
    ``tests/`` and ``vendor/``, and over large files, without a word.
    """
    config = rules_dir(settings).resolve()
    if not loop_supports_subprocess():
        # Third `create_subprocess_exec` call site after the Agent SDK and the workspace clone,
        # and it fails identically: bare NotImplementedError, empty message.
        return [], f"unsupported event loop — {UNSUPPORTED_LOOP_REASON}"
    if not config.is_dir():
        return [], f"no ruleset at {config}"

    try:
        sizes = {path: path.stat().st_size for path in changed}
    except OSError as exc:
        return [], f"cannot read a changed file: {exc}"
    named = [path for path, size in sizes.items() if size <= _MAX_CHANGED_FILE_BYTES]
    huge = [path for path in sizes if path not in named]

    # Fixed argv, never `shell=True`: every element comes from config or a sandbox-checked path,
    # never from model output. The config path is the absolute resolved directory, never the
    # literal `rules/` — a relative config path re-introduces the CWD assumption the asset
    # resolver exists to kill.
    argv = [
        "semgrep",
        "--config",
        str(config),
        "--json",
        "--quiet",
        "--metrics=off",
        "--disable-version-check",
        # The scanned tree is the pull request author's, and semgrep obeys two things in it: a
        # `nosemgrep` comment and a `.semgrepignore` file. The second has no off switch, only a
        # name, so it gets one that the author cannot know and commit.
        "--disable-nosem",
        f"--x-semgrepignore-filename=.gate-{secrets.token_hex(16)}",
        "--timeout",
        str(int(settings.gate_semgrep_timeout_s)),
        f"--max-target-bytes={max([_MAX_FILE_BYTES, *(sizes[path] for path in named)])}",
        *dict.fromkeys(str(path) for path in (target, *named)),
    ]
    try:
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            # From any folder that does not hold the workspace, semgrep takes 0.1 s per named file.
            # Not the workspace itself: Windows looks for programs in the working folder first.
            cwd=root.parent,
            start_new_session=True,
        )
    except FileNotFoundError:
        return [], "semgrep is not installed"
    except NotImplementedError:
        return [], "semgrep cannot be started here"
    except OSError as exc:  # such as a command line that is too long
        return [], f"cannot run: {exc}"

    try:
        stdout, stderr = await asyncio.wait_for(
            process.communicate(), timeout=settings.gate_semgrep_timeout_s + 5
        )
    except TimeoutError:
        return [], f"timed out after {settings.gate_semgrep_timeout_s:.0f}s"
    finally:
        await stop(process)  # still runs after a timeout, or when the review was cancelled

    if process.returncode not in _OK_RETURN_CODES:
        detail = stderr.decode(errors="replace").strip().splitlines()
        return [], f"exit {process.returncode}: {detail[-1] if detail else 'no output'}"

    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError:
        return [], "unparseable JSON output"
    gaps = _gaps(list(payload.get("errors", [])), root, named, huge)
    return _shape(list(payload.get("results", [])), root), gaps


def render(findings: list[StaticFinding], max_results: int) -> str:
    """The text the agent sees. Bounded — the caps are the context strategy, not a summarizer."""
    if not findings:
        return "semgrep found no matches."
    shown = findings[:max_results]
    lines = [f"{f.severity.value} {f.rule_id} {f.path}:{f.line} — {f.message}" for f in shown]
    if len(findings) > len(shown):
        lines.append(f"[... {len(findings) - len(shown)} further results omitted ...]")
    return "\n".join(lines)
