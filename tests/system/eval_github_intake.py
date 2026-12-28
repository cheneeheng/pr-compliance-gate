"""Live intake against the real GitHub, with no model call.

Marked ``network`` only, so it costs nothing: ``uv run pytest -m "network and not llm"``. This is
the check a stubbed transport cannot make. The stubs in ``tests/integration/test_github_source.py``
agree with the adapter by construction, which is how an adapter that GitHub refused stayed green.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from gate.config import get_settings
from gate.errors import SourceNotFoundError
from gate.intake.sources.github import GitHubSource

# Merged, so its head and its diff no longer change. Public, so no token is needed.
_MERGED_PR = "https://github.com/cheneeheng/pr-compliance-gate/pull/7"

pytestmark = pytest.mark.network


async def test_a_real_pull_request_loads_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GATE_WORKSPACE_DIR", str(tmp_path))
    get_settings.cache_clear()
    try:
        source = GitHubSource()
        ref = await source.resolve(_MERGED_PR)
        payload = await source.load(_MERGED_PR, ref)
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()

    assert payload.escalation is None
    assert ref.head_sha == "be59399c08f189768f5864495876d5f7339be6d0"
    assert payload.files_changed == [".github/workflows/ci.yml"]
    assert payload.diff.startswith("diff --git a/.github/workflows/ci.yml")
    assert (tmp_path / ref.head_sha / "src" / "gate" / "config.py").is_file()


async def test_a_pull_request_that_does_not_exist_is_not_found() -> None:
    with pytest.raises(SourceNotFoundError):
        await GitHubSource().resolve(
            "https://github.com/cheneeheng/pr-compliance-gate/pull/99999999"
        )
