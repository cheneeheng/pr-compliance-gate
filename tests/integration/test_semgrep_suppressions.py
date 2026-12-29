"""What a pull request brings to silence the scanner or to hide from it, against the real semgrep.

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


_SECRET = 'api_key = "abcdef"\n'


@pytest.mark.parametrize("folder", ["tests", "vendor", "node_modules", "src"])
async def test_a_changed_file_is_scanned_whatever_its_folder_and_size(
    tmp_path: Path, folder: str
) -> None:
    """Semgrep passes over some folders and over files above 1 MB, and says nothing about it."""
    (tmp_path / folder).mkdir()
    changed = tmp_path / folder / "a.py"
    changed.write_text(_SECRET + "x = 1\n" * (200_000 if folder == "src" else 1), "utf-8")
    (tmp_path / "vendor" / "lib").mkdir(parents=True, exist_ok=True)
    (tmp_path / "vendor" / "lib" / "untouched.py").write_text(_SECRET, encoding="utf-8")

    findings, reason = await run_semgrep(tmp_path, tmp_path, Settings(), [changed])

    assert reason is None
    assert [(f.path, f.line) for f in findings] == [(f"{folder}/a.py", 1)]


async def test_a_changed_file_that_cannot_be_read_as_code_is_named(tmp_path: Path) -> None:
    broken, fine = tmp_path / "broken.py", tmp_path / "fine.py"
    broken.write_text(f"def (((\n{_SECRET}", encoding="utf-8")
    fine.write_text(_SECRET, encoding="utf-8")

    findings, reason = await run_semgrep(tmp_path, tmp_path, Settings(), [broken, fine])

    assert reason == "changed files not scanned in full: broken.py"
    assert [f.path for f in findings] == ["fine.py"]  # what it did find is kept
    # An untouched file is no part of the review.
    assert (await run_semgrep(tmp_path, tmp_path, Settings(), [fine]))[1] is None


async def test_a_huge_changed_file_does_not_cost_the_matches_in_the_others(tmp_path: Path) -> None:
    huge, small = tmp_path / "huge.py", tmp_path / "small.py"
    huge.write_text(_SECRET + "#" * 5_000_000, encoding="utf-8")
    small.write_text(_SECRET, encoding="utf-8")

    findings, reason = await run_semgrep(tmp_path, tmp_path, Settings(), [huge, small])

    assert [f.path for f in findings] == ["small.py"]
    assert reason == "changed files not scanned in full: huge.py (over 5 MB)"
