"""Whole reviews: every rule ends with one result, and the gate approves only on good ones (F10)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from gate.agents.investigator import _build_tools, _Tracker
from gate.config import Settings
from gate.errors import IncompleteAnswerError
from gate.graph.nodes import specialists as specialists_mod
from gate.graph.state import (
    EscalationRecord,
    Finding,
    InvestigationReport,
    Outcome,
    ReviewState,
    Severity,
    Specialty,
    StaticFinding,
)
from gate.intake.loader import load_pr

_SECURITY = {"SEC-01", "SEC-02", "SEC-03", "DATA-01", "DATA-03"}
_LICENSE = {"LIC-01", "LIC-02"}
_ALL = _SECURITY | _LICENSE
_BIG = "diff --git a/big.py b/big.py\n" + "+line\n" * 5000


def _of(values: dict[str, Any], result: str) -> set[str]:
    return {r.policy_id for r in values["rule_results"] if r.result == result}


def _security(pipeline: Any, *findings: Finding) -> None:
    pipeline.findings = lambda name, _round: list(findings) if name == "security" else []


def _hit(severity: Severity = Severity.block, line: int = 7) -> StaticFinding:
    return StaticFinding(
        rule_id="r.sec-02", severity=severity, path="a.py", line=line, message="SEC-02: a literal"
    )


async def test_the_documentation_typo_sample_gets_a_result_for_each_of_the_seven_rules(
    pipeline: Any,
) -> None:
    pipeline.score, pipeline.change_type = 3, "docs"
    sample = load_pr("001_docs_typo")
    values = await pipeline.run(diff=sample.diff, files_changed=sample.files_changed)

    assert [r.policy_id for r in values["rule_results"]] == [
        *("SEC-01", "SEC-02", "SEC-03", "LIC-01", "LIC-02", "DATA-01", "DATA-03")
    ]
    assert _of(values, "passed") == _ALL
    assert values["verdict"].outcome == Outcome.auto_approved
    # What such a review costs: one call each, and no investigation.
    assert {name: len(calls) for name, calls in pipeline.prompts.items()} == {
        "classify": 1,
        "risk": 1,
        "security": 1,
        "license": 1,
    }


async def test_passed_and_warning_results_are_approved_without_a_person(pipeline: Any) -> None:
    _security(pipeline, pipeline.finding(description="known host"))
    values = await pipeline.run()
    assert _of(values, "warning") == {"SEC-01"} and _of(values, "passed") == _ALL - {"SEC-01"}
    assert values["verdict"].outcome == Outcome.auto_approved


async def test_a_broken_rule_is_not_approved_and_its_results_need_no_answer(pipeline: Any) -> None:
    """A caller without a page, such as F11, reads the results and never resumes the review."""
    _security(pipeline, pipeline.finding(severity=Severity.block))
    values = await pipeline.run()
    assert values["waits"] and values.get("verdict") is None
    assert _of(values, "broken") == {"SEC-01"} and _of(values, "passed") == _ALL - {"SEC-01"}

    values = await pipeline.decide("approve")
    assert _of(values, "broken") == {"SEC-01"}  # an approval does not mend the rule


@pytest.mark.parametrize("severity", [None, Severity.warn, Severity.block])
async def test_the_risk_score_changes_no_result_and_no_verdict(
    pipeline: Any, severity: Severity | None
) -> None:
    _security(pipeline, *([pipeline.finding(severity=severity)] if severity else []))
    seen = []
    for thread, score in (("low", 0), ("high", 100)):
        pipeline.score = score
        config = {"configurable": {"thread_id": thread}}
        state = ReviewState(pr_id="t", thread_id=thread, diff="diff --git a/x b/x\n+line\n")
        values = await pipeline.graph.ainvoke(state, config)
        assert values["risk"].score == score
        waits = "__interrupt__" in values
        seen.append((values["rule_results"], values.get("verdict"), waits))
    assert seen[0] == seen[1]
    assert seen[0][2] is (severity == Severity.block)


async def test_a_diff_over_the_limit_leaves_no_rule_passed(pipeline: Any) -> None:
    _security(pipeline, pipeline.finding(severity=Severity.block, policy_id="SEC-02"))
    values = await pipeline.run(diff=_BIG, files_changed=["big.py"])
    assert values["waits"]
    assert _of(values, "broken") == {"SEC-02"}
    assert _of(values, "undecided") == _ALL - {"SEC-02"}


async def test_a_file_the_diff_does_not_show_leaves_no_rule_passed(pipeline: Any) -> None:
    """One line in .gitattributes hides a Python file like this."""
    values = await pipeline.run(
        diff="diff --git a/.gitattributes b/.gitattributes\n+auth.py -diff\n"
        "diff --git a/auth.py b/auth.py\nindex b917a72..d0e0fd6 100644\n"
        "Binary files a/auth.py and b/auth.py differ\n",
        files_changed=[".gitattributes", "auth.py"],
    )
    assert values["waits"] and values.get("verdict") is None
    assert _of(values, "undecided") == _ALL
    not_shown = "the diff does not show the content of: auth.py"
    assert {r.reason for r in values["rule_results"]} == {not_shown}
    assert values["escalation"].reason == "diff_truncated"
    assert values["escalation"].detail == not_shown


async def test_a_specialist_that_ran_out_of_time_leaves_its_rules_undecided(
    pipeline: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer = specialists_mod.structured_call

    async def _slow_security(model: object, schema: Any, system: str, user: str) -> Any:
        if "the security compliance specialist" in system:
            await asyncio.sleep(5)
        return await answer(model, schema, system, user)

    monkeypatch.setattr(specialists_mod, "structured_call", _slow_security)
    settings = Settings(gate_specialist_timeout_s=0.01)
    monkeypatch.setattr(specialists_mod, "get_settings", lambda: settings)
    values = await pipeline.run()
    assert values["waits"]
    assert _of(values, "undecided") == _SECURITY and _of(values, "passed") == _LICENSE


async def test_a_specialist_whose_answer_was_cut_off_leaves_its_rules_undecided(
    pipeline: Any,
) -> None:
    """Like a timeout: the other specialist's results stand, and the person reads the cause."""

    def _cut(name: str, _round: int) -> list[Finding]:
        if name == "security":
            raise IncompleteAnswerError("the model stopped with max_tokens")
        return []

    pipeline.findings = _cut
    values = await pipeline.run()
    assert values["waits"]
    assert values["escalation"].reason == "incomplete_answer"
    assert "security specialist" in values["escalation"].detail
    assert "max_tokens" in values["escalation"].detail
    assert _of(values, "undecided") == _SECURITY and _of(values, "passed") == _LICENSE
    reasons = {r.reason for r in values["rule_results"] if r.result == "undecided"}
    assert reasons == {"the specialist gave no complete answer: the model stopped with max_tokens"}


async def test_a_question_that_stays_open_leaves_its_rule_undecided(pipeline: Any) -> None:
    _security(pipeline, pipeline.finding(needs_more_context=True))
    values = await pipeline.run()
    assert values["waits"] and pipeline.rounds == 2
    assert _of(values, "undecided") == {"SEC-01"} and _of(values, "passed") == _ALL - {"SEC-01"}


@pytest.mark.parametrize("policy_id", ["FAKE-99", "LIC-01"])  # invented, and the other reviewer's
async def test_a_specialist_that_cites_a_rule_it_was_not_given_is_not_trusted(
    pipeline: Any, policy_id: str
) -> None:
    _security(
        pipeline,
        pipeline.finding(policy_id=policy_id),
        pipeline.finding(policy_id="SEC-02", severity=Severity.block),
    )
    values = await pipeline.run()
    assert values["waits"]
    assert {r.policy_id for r in values["rule_results"]} == _ALL  # no result for FAKE-99
    assert _of(values, "broken") == {"SEC-02"}
    assert _of(values, "undecided") == _SECURITY - {"SEC-02"}


async def test_a_failed_investigation_stays_open_after_a_later_good_one(pipeline: Any) -> None:
    """The later round answers the person's question, not the one that failed."""
    pipeline.report = InvestigationReport(summary="boom", failed=True)
    pipeline.findings = lambda name, rounds: (
        [pipeline.finding(needs_more_context=True)] if name == "security" and not rounds else []
    )
    assert _of(await pipeline.run(), "undecided") == _ALL

    pipeline.report = InvestigationReport(summary="fine")
    values = await pipeline.decide("request_info", "something else")
    assert values["waits"] and _of(values, "undecided") == _ALL


_FAILED = {"semgrep_runs": 1, "scan_problem": "timed out"}


@pytest.mark.parametrize(
    ("first", "second", "said"),
    [
        ({"semgrep_runs": 1}, _FAILED, None),
        (_FAILED, {"semgrep_runs": 1}, None),
        ({"semgrep_runs": 1}, {}, None),
        (_FAILED, {}, "timed out"),
        ({}, _FAILED, "timed out"),
        ({}, {}, "the investigation asked for none"),
    ],
)
async def test_a_scan_in_any_round_counts(
    pipeline: Any, monkeypatch: pytest.MonkeyPatch, first: Any, second: Any, said: str | None
) -> None:
    """A later round looks at the same tree."""
    pipeline.findings = lambda name, rounds: (
        [pipeline.finding(needs_more_context=True)] if name == "security" and rounds < 2 else []
    )
    reports = [InvestigationReport(summary="s", **r) for r in (first, second)]

    async def _round(_state: object, _settings: object) -> InvestigationReport:
        pipeline.rounds += 1
        return reports[pipeline.rounds - 1]

    monkeypatch.setattr("gate.graph.nodes.investigate.run_investigation", _round)
    values = await pipeline.run()
    note = f" (no static scan ran: {said})" if said else "no concern"
    assert all(r.reason.endswith(note) for r in values["rule_results"])


async def test_a_block_level_scan_match_outlives_a_later_round_without_a_scan(
    pipeline: Any,
) -> None:
    pipeline.report = InvestigationReport(summary="s", static_analysis=[_hit()], semgrep_runs=1)
    pipeline.findings = lambda name, rounds: (
        [pipeline.finding(needs_more_context=True)] if name == "security" and not rounds else []
    )
    assert _of(await pipeline.run(), "undecided") == {"SEC-02"}

    pipeline.report = InvestigationReport(summary="s")  # this one does not scan
    values = await pipeline.decide("request_info")
    assert _of(values, "undecided") == {"SEC-02"}
    assert values["investigation"].semgrep_runs == 1  # the page shows the matches only above 0

    pipeline.report = InvestigationReport(summary="s", static_analysis=[_hit()], semgrep_runs=1)
    values = await pipeline.decide("request_info")
    assert values["investigation"].static_analysis == [_hit()]  # the same match is not doubled


async def _scanned(tmp_path: Any, monkeypatch: pytest.MonkeyPatch, blocks: int) -> list[Any]:
    """What a scan with a limit of 2 keeps of three harmless matches and then ``blocks`` others."""
    hits = [_hit(Severity.warn, line) for line in range(3)]
    hits += [_hit(line=100 + line) for line in range(blocks)]

    async def _scan(*_args: object) -> Any:
        return hits, None

    monkeypatch.setattr("gate.agents.investigator.run_semgrep", _scan)
    tracker = _Tracker(
        max_tool_calls=9, max_file_chars=999, max_semgrep_runs=1, max_semgrep_results=2
    )
    await _build_tools(tmp_path, tracker, Settings())[3].handler({"path": "."})
    assert tracker.static_findings[:2] == hits[:2]
    return tracker.static_findings[2:]


async def test_a_block_level_match_past_the_result_limit_is_kept(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert await _scanned(tmp_path, monkeypatch, 1) == [_hit(line=100)]
    assert len(await _scanned(tmp_path, monkeypatch, 20)) == 20


async def test_a_flood_of_block_level_matches_is_cut_and_counted(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, pipeline: Any
) -> None:
    kept = await _scanned(tmp_path, monkeypatch, 5000)
    assert len(kept) == 21
    assert kept[-1].message == "4980 more blocking matches are not listed"

    # Nobody can say which rules those are about, so none passes. And the next prompt says so.
    pipeline.report = InvestigationReport(summary="s", static_analysis=kept, semgrep_runs=1)
    pipeline.findings = lambda name, rounds: (
        [pipeline.finding(needs_more_context=True)] if name == "security" and not rounds else []
    )
    values = await pipeline.run()
    assert _of(values, "undecided") == _ALL
    assert "more-blocking-matches 4980 more places (block)" in pipeline.prompts["license"][-1]
    # The rule that every listed match names has a place to look at, the others do not.
    assert {r.reason for r in values["rule_results"]} == {
        "the static scan found a blocking match at a.py:100",
        "the static scan found a blocking match at 4980 more places",
    }


@pytest.mark.parametrize("asks", [False, True])
async def test_a_pull_request_that_never_loaded_has_only_undecided_rules(
    pipeline: Any, asks: bool
) -> None:
    values = await pipeline.run(
        diff="", escalation=EscalationRecord(reason="source_unavailable", detail="clone failed")
    )
    if asks:  # then both specialists run, on nothing
        values = await pipeline.decide("request_info")
        assert "security" in pipeline.prompts
    assert values["waits"] and _of(values, "undecided") == _ALL


async def test_a_review_that_breaks_after_a_first_pass_shows_no_passed_rule(pipeline: Any) -> None:
    def _breaks(name: str, rounds: int) -> list[Finding]:
        if rounds:
            raise RuntimeError("the model refused")
        return [pipeline.finding(needs_more_context=True)] if name == "security" else []

    pipeline.findings = _breaks
    with pytest.raises(RuntimeError, match="refused"):
        await pipeline.run()
    assert _of(await pipeline.values(), "undecided") == _ALL


async def test_a_specialist_s_own_severity_never_hides_the_other_s(pipeline: Any) -> None:
    pipeline.findings = lambda name, _round: [
        pipeline.finding(
            policy_id="LIC-01",
            specialist=Specialty(name),
            severity=Severity.warn if name == "license" else Severity.info,
        )
    ]
    values = await pipeline.run()
    assert values["waits"] and "LIC-01" in _of(values, "undecided")
