"""Local materialization of a live PR's repository tree.

GitHub's REST interface supplies the structured surface — PR metadata, the changed-file list, the
diff. The repo *tree* is materialized with a shallow clone, because pulling hundreds of files one
request at a time to satisfy the investigator's ``read_file``/``grep_repo`` would be absurd, and
semgrep needs files on disk regardless.

The directory name is the ``head_sha`` and nothing else. Branch names legitimately contain ``/``
and can contain ``..``; using one as a path component is a traversal bug waiting to happen. A
40-char hex SHA validated by regex cannot escape.
"""

from __future__ import annotations

import asyncio
import base64
import os
import re
import shutil
from functools import partial
from pathlib import Path
from weakref import WeakValueDictionary

from gate.config import Settings
from gate.logging import get_logger
from gate.runtime import UNSUPPORTED_LOOP_REASON, loop_supports_subprocess, stop

log = get_logger(__name__)

_SHA = re.compile(r"[0-9a-f]{40}")
_BYTES_PER_GB = 1024**3

# Written inside `.git` once the checkout is finished. Git never checks a file out there, so a
# pull request cannot forge it, and a run killed half way leaves a directory without it.
_COMPLETE = "gate-complete"

# The tree is untrusted, so the operator's git-lfs filter must not run on it: a committed
# `.lfsconfig` names the host that filter would contact. The empty helper turns off the operator's
# credential helpers, some of which open a window and wait.
_GIT_OPTIONS = (
    *("-c", "credential.helper="),
    *("-c", "filter.lfs.smudge="),
    *("-c", "filter.lfs.process="),
    *("-c", "filter.lfs.required=false"),
)
_AUTH_ENV = "GATE_GIT_AUTH_HEADER"

# One lock per directory being written, so a second review of the same head waits instead of
# deleting the first one's unfinished directory. Not per SHA: two threads that review one head, each
# into a directory of its own, would then share a lock across two event loops, which can hang. Weak,
# so a lock lives only as long as someone holds it.
_locks: WeakValueDictionary[Path, asyncio.Lock] = WeakValueDictionary()


class WorkspaceError(Exception):
    """Materialization failed. Caught by the adapter and turned into an escalation, never HTTP."""


async def _git(*args: str, cwd: Path | None = None, clone_url: str = "", token: str = "") -> None:
    """Run git with a fixed argv. Never ``shell=True`` — the argv is built from config and a
    regex-validated SHA, never from model output.

    ``--config-env`` puts only the *name* of a variable on the command line, and git does not
    write it to ``.git/config``, so the token exists nowhere but in this child's environment.
    Scoping the header to ``clone_url`` keeps it from any other host.
    """
    options = list(_GIT_OPTIONS)
    # Git fails instead of asking: nobody watches the terminal of a background run.
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": ""}
    if token:
        options.append(f"--config-env=http.{clone_url}.extraHeader={_AUTH_ENV}")
        credentials = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        env[_AUTH_ENV] = f"Authorization: Basic {credentials}"
    process = await asyncio.create_subprocess_exec(
        "git",
        *options,
        *args,
        cwd=str(cwd) if cwd else None,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        _, stderr = await process.communicate()
    finally:
        await stop(process)  # still runs only when this call was cancelled
    if process.returncode != 0:
        raise WorkspaceError(f"git {args[0]} failed: {stderr.decode(errors='replace').strip()}")


async def materialize(clone_url: str, head_sha: str, settings: Settings) -> Path:
    """Clone ``clone_url`` at ``head_sha`` into the cache and return the checkout path.

    Cached by SHA, so re-reviewing the same head is free.
    """
    if not _SHA.fullmatch(head_sha):
        raise WorkspaceError(f"refusing to materialize a non-SHA ref: {head_sha!r}")
    if not loop_supports_subprocess():
        # Same trap as the Agent SDK: a bare NotImplementedError with an empty message.
        raise WorkspaceError(f"cannot clone: {UNSUPPORTED_LOOP_REASON}")

    async with _locks.setdefault(settings.gate_workspace_dir / head_sha, asyncio.Lock()):
        return await _materialize_locked(clone_url, head_sha, settings)


async def _materialize_locked(clone_url: str, head_sha: str, settings: Settings) -> Path:
    root = settings.gate_workspace_dir
    target = root / head_sha
    complete = target / ".git" / _COMPLETE
    if complete.is_file():
        log.debug("workspace_cache_hit", head_sha=head_sha)
        return target

    root.mkdir(parents=True, exist_ok=True)
    # Whatever an interrupted run left here is not a checkout.
    shutil.rmtree(target, ignore_errors=True)
    git = partial(_git, clone_url=clone_url, token=settings.gate_github_token)
    try:
        await git(
            "clone", "--depth", "1", "--filter=blob:none", "--no-checkout", clone_url, str(target)
        )
        await git("fetch", "--depth", "1", "origin", head_sha, cwd=target)
        await git("checkout", "--force", head_sha, cwd=target)
    except BaseException:  # a cancelled run must not leave its half either
        shutil.rmtree(target, ignore_errors=True)
        raise
    complete.touch()
    evict_lru(settings)
    return target


def _dir_size(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def evict_lru(settings: Settings) -> list[str]:
    """Drop least-recently-used workspaces until the cache fits its budget.

    Unbounded clone caches are how a demo repo grows to 40 GB. Runs at startup and after each
    materialization; returns the SHAs evicted so the caller can log them.
    """
    root = settings.gate_workspace_dir
    if not root.is_dir():
        return []
    budget = int(settings.gate_workspace_max_gb * _BYTES_PER_GB)
    entries = sorted(
        ((p, _dir_size(p)) for p in root.iterdir() if p.is_dir()),
        key=lambda item: item[0].stat().st_mtime,
    )
    total = sum(size for _, size in entries)
    evicted: list[str] = []
    for path, size in entries:
        if total <= budget:
            break
        shutil.rmtree(path, ignore_errors=True)
        total -= size
        evicted.append(path.name)
    if evicted:
        log.info("workspace_evicted", count=len(evicted), shas=evicted)
    return evicted
