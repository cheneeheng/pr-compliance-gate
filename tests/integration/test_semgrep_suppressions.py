"""What a pull request brings to silence the scanner, against the real semgrep.

A stub cannot prove this: whether a suppression applies is semgrep's behaviour, not the gate's.
Skipped where the optional extra is not installed. CI installs it.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from gate.agents.tools.semgrep import run_semgrep
from gate.config import Settings
from gate.paths import repo_snapshot_dir

pytestmark = pytest.mark.skipif(
    shutil.which("semgrep") is None, reason="needs `uv sync --extra semgrep`"
)

_AUDIT = "src/acme/audit.py"  # ships two violations, lines 22 and 23


@pytest.mark.parametrize("trick", ["nosemgrep comments", ".semgrepignore"])
async def test_a_pull_request_cannot_silence_the_scan(tmp_path: Path, trick: str) -> None:
    root = tmp_path / "repo"
    shutil.copytree(repo_snapshot_dir("003_auth_change"), root)
    if trick == "nosemgrep comments":
        lines = (root / _AUDIT).read_text(encoding="utf-8").splitlines()
        (root / _AUDIT).write_text(
            "\n".join(f"{line}  # nosemgrep" if line else "" for line in lines), encoding="utf-8"
        )
    else:
        (root / trick).write_text("*.py\n", encoding="utf-8")

    findings, reason = await run_semgrep(root, root, Settings())

    assert reason is None
    assert [(f.path, f.line) for f in findings] == [(_AUDIT, 22), (_AUDIT, 23)]
