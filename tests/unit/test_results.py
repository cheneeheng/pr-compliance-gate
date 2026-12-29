"""The result of one rule: what makes it ``passed``, ``warning``, ``broken`` or ``undecided``."""

from __future__ import annotations

from typing import Any

import pytest

from gate.graph.results import rule_results
from gate.graph.state import (
    EscalationRecord,
    Finding,
    InvestigationReport,
    PolicyChunk,
    ReviewState,
    SpecialistCheck,
    Specialty,
    StaticFinding,
)

_SECURITY = ["SEC-01", "SEC-02"]
_RULES = [*_SECURITY, "LIC-01"]


def _finding(severity: str, policy_id: str = "SEC-01", **kw: Any) -> Finding:
    base = {"specialist": Specialty.security, "description": f"a {severity}", "confidence": 0.9}
    return Finding(severity=severity, policy_id=policy_id, **{**base, **kw})


def _checked(security: str = "", license_: str = "") -> dict[str, SpecialistCheck]:
    return {
        "security": SpecialistCheck(policy_ids=_SECURITY, problem=security),
        "license": SpecialistCheck(policy_ids=["LIC-01"], problem=license_),
    }


def _results(*findings: Finding, **state: Any) -> dict[str, str]:
    return {r.policy_id: r.result.value for r in _full(*findings, **state)}


def _full(*findings: Finding, **state: Any) -> list[Any]:
    chunks = [PolicyChunk(text=i, policy_id=i, source_file="p.md") for i in _RULES]
    seed = {"policy_context": chunks, "specialist_checks": _checked()}
    return rule_results(
        ReviewState(pr_id="t", specialist_findings=list(findings), **{**seed, **state})
    )


@pytest.mark.parametrize(
    ("severities", "expected"),
    [
        ([], "passed"),
        (["info"], "passed"),
        (["warn"], "warning"),
        (["info", "warn"], "warning"),
        (["warn", "block"], "broken"),
    ],
)
def test_the_worst_finding_on_a_rule_gives_its_result(severities: list[str], expected: str) -> None:
    results = _results(*[_finding(s) for s in severities])
    assert results == {"SEC-01": expected, "SEC-02": "passed", "LIC-01": "passed"}


def test_the_reason_quotes_the_findings_that_made_the_result() -> None:
    first, second, third = _full(_finding("warn"), _finding("block"), _finding("info", "SEC-02"))
    assert first.reason == "a block"
    assert second.reason == "a info"
    assert third.reason == "the specialist that checked it raised no concern"


@pytest.mark.parametrize(
    "checks",
    [
        {},  # no specialist ran
        {"license": SpecialistCheck(policy_ids=["LIC-01"])},  # the other one did
        {"security": SpecialistCheck(policy_ids=["SEC-02"])},  # it ran without this rule
    ],
)
def test_a_rule_that_no_specialist_had_in_its_prompt_never_passes(checks: Any) -> None:
    assert _results(specialist_checks=checks)["SEC-01"] == "undecided"


def test_a_review_that_never_loaded_says_why_its_rules_are_undecided() -> None:
    escalation = EscalationRecord(reason="source_unavailable", detail="clone failed")
    results = _full(specialist_checks={}, escalation=escalation)
    assert {(r.result.value, r.reason) for r in results} == {
        ("undecided", "no specialist has checked it yet (clone failed)")
    }


def test_a_problem_of_one_specialist_leaves_the_rules_of_the_other_alone() -> None:
    results = _results(specialist_checks=_checked(security="it ran out of time"))
    assert results == {"SEC-01": "undecided", "SEC-02": "undecided", "LIC-01": "passed"}


def test_an_open_question_makes_its_rule_undecided() -> None:
    results = _full(_finding("info", needs_more_context=True, description="who calls it?"))
    assert (results[0].result.value, results[1].result.value) == ("undecided", "passed")
    assert "who calls it?" in results[0].reason


def test_two_specialists_with_different_severities_make_a_rule_undecided() -> None:
    other = _finding("warn", specialist=Specialty.license)
    assert _results(_finding("info"), other)["SEC-01"] == "undecided"
    assert _results(_finding("warn"), other)["SEC-01"] == "warning"  # they agree


@pytest.mark.parametrize(
    ("report", "note"),
    [
        ({}, " (no complete static scan: the investigation ran none)"),
        (
            {"semgrep_runs": 1, "scan_problem": "semgrep is not installed"},
            " (no complete static scan: semgrep is not installed)",
        ),
        ({"semgrep_runs": 1}, ""),
    ],
)
def test_the_reason_says_when_an_investigation_ran_no_scan(report: Any, note: str) -> None:
    """The result stays: the scanner is optional. But nobody may take the scan for granted."""
    results = _full(_finding("warn"), investigation=InvestigationReport(summary="s", **report))
    assert [(r.result.value, r.reason) for r in results] == [
        ("warning", f"a warn{note}"),
        ("passed", f"the specialist that checked it raised no concern{note}"),
        ("passed", f"the specialist that checked it raised no concern{note}"),
    ]


def test_a_review_without_an_investigation_says_nothing_about_a_scan() -> None:
    assert not any("scan" in r.reason for r in _full())


@pytest.mark.parametrize(
    ("summary", "cause"),
    [
        ("investigation inconclusive: the CLI\n \x1b did not start", " (the CLI did not start)"),
        ("investigation inconclusive: " + "x" * 500, f" ({'x' * 150}…)"),
        ("a later round that answered", ""),
    ],
)
def test_the_reason_says_why_an_investigation_failed(summary: str, cause: str) -> None:
    report = InvestigationReport(summary=summary, failed=True, semgrep_runs=1)
    assert {r.reason for r in _full(investigation=report)} == {
        f"an earlier investigation failed{cause}, and what it left open may be about this rule"
    }


def test_a_failed_investigation_makes_every_rule_undecided() -> None:
    results = _full(investigation=InvestigationReport(summary="boom", failed=True, semgrep_runs=1))
    assert {(r.result.value, r.reason) for r in results} == {
        # Not that the rule's own question is open: most of these rules never had one.
        (
            "undecided",
            "an earlier investigation failed, and what it left open may be about this rule",
        )
    }


@pytest.mark.parametrize(
    ("severity", "message", "undecided"),
    [
        ("block", "SEC-02: a literal", ["SEC-02"]),
        ("block", "a rule of nobody", _RULES),
        ("block", "SEC-99: not held", _RULES),
        ("warn", "SEC-02: a literal", []),
    ],
)
def test_a_block_level_scan_match_makes_its_rule_undecided(
    severity: str, message: str, undecided: list[str]
) -> None:
    hit = StaticFinding(rule_id="r", severity=severity, path="a.py", line=7, message=message)
    results = _full(investigation=InvestigationReport(summary="s", static_analysis=[hit]))
    assert [r.policy_id for r in results if r.result == "undecided"] == undecided
    assert all("a.py:7" in r.reason for r in results if r.result == "undecided")


@pytest.mark.parametrize(
    "doubt",
    [
        {"specialist_checks": _checked(security="cut")},
        {"specialist_checks": {}},
        {"investigation": InvestigationReport(summary="boom", failed=True)},
    ],
)
def test_a_blocking_finding_wins_over_every_doubt(doubt: Any) -> None:
    block = _finding("block", needs_more_context=True)
    other = _finding("info", specialist=Specialty.license)
    results = _results(block, other, _finding("block", "FAKE-99"), **doubt)
    assert results["SEC-01"] == "broken" and results["SEC-02"] == "undecided"
    assert "FAKE-99" not in results
