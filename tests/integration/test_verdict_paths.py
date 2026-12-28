"""Whole reviews: which ones end on their own, which ones wait for a person, and why."""

from __future__ import annotations

from typing import Any

import pytest


@pytest.mark.parametrize("node", ["classify", "risk", "security", "license"])
async def test_every_model_that_judges_the_change_sees_the_diff(pipeline: Any, node: str) -> None:
    """Without this, a prompt could lose the diff and every other test would still pass."""
    await pipeline.run(diff="diff --git a/x.py b/x.py\n+requests.post(url)\n")
    (prompt,) = pipeline.prompts[node]
    assert "+requests.post(url)" in prompt
