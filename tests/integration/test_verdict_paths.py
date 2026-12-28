"""Whole reviews: which ones end on their own, which ones wait for a person, and why."""

from __future__ import annotations

from typing import Any

import pytest

from gate.graph.state import Finding, Specialty


@pytest.mark.parametrize("node", ["classify", "risk", "security", "license"])
async def test_every_model_that_judges_the_change_sees_the_diff(pipeline: Any, node: str) -> None:
    """Without this, a prompt could lose the diff and every other test would still pass."""
    await pipeline.run(diff="diff --git a/x.py b/x.py\n+requests.post(url)\n")
    (prompt,) = pipeline.prompts[node]
    assert "+requests.post(url)" in prompt


async def test_a_specialist_that_finds_nothing_any_more_clears_its_open_question(
    pipeline: Any,
) -> None:
    def _settled_after_one_round(specialty: str, rounds: int) -> list[Finding]:
        if specialty == "license":
            return [pipeline.finding(specialist=Specialty.license, policy_id="LIC-01")]
        return [pipeline.finding(needs_more_context=True)] if rounds == 0 else []

    pipeline.findings = _settled_after_one_round
    values = await pipeline.run()

    assert [f.policy_id for f in values["specialist_findings"]] == ["LIC-01"]
    assert pipeline.rounds == 1  # the settled question does not use up the budget
    assert values.get("escalation") is None
