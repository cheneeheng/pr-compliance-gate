"""A user's own rules, from a folder outside the package, through the whole graph."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from gate.config import get_settings


@pytest.fixture
def own_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    (tmp_path / "privacy.md").write_text("## PRIV-01 — No tracking pixels\n\nNone.\n", "utf-8")
    (tmp_path / "licences.md").write_text("## LIC-90 — No AGPL\n\nNone.\n", "utf-8")
    monkeypatch.setenv("GATE_EXTRA_POLICY_DIR", str(tmp_path))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.mark.parametrize(
    ("change_type", "predefined"), [("code", True), ("config", True), ("docs", False)]
)
async def test_own_rules_reach_a_specialist_on_every_kind_of_change(
    own_rules: None, pipeline: Any, change_type: str, predefined: bool
) -> None:
    pipeline.change_type = change_type
    await pipeline.run()

    (security,), (license_,) = pipeline.prompts["security"], pipeline.prompts["license"]
    assert "[PRIV-01] (privacy.md)" in security and "[LIC-90]" not in security
    assert "[LIC-90] (licences.md)" in license_ and "[PRIV-01]" not in license_
    # Next to the predefined rules, not in their place.
    assert ("[SEC-01]" in security) is predefined
    assert "[PRIV-01]" in pipeline.prompts["risk"][0]
