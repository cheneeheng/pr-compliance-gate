"""The samples, the scoring and the report of ``tests/system/measure_judgements.py``.

The script spends money when it runs, so what can be checked without a model is checked here.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from gate.graph.state import RuleOutcome
from gate.intake.loader import list_prs

# ---- samples and labels ------------------------------------------------------------------------


def test_the_shipped_samples_are_complete_and_labelled(mj: Any) -> None:
    samples = mj.load_samples()

    mj.check_labels(samples)

    assert len(samples) == 18
    breaches: dict[str, int] = {}
    for sample in samples:
        for rule, label in sample.expected_rules.items():
            breaches[rule] = breaches.get(rule, 0) + (label is not RuleOutcome.passed)
    assert breaches == {
        "SEC-01": 2,
        "SEC-02": 2,
        "SEC-03": 1,
        "DATA-01": 2,
        "DATA-03": 3,
        "LIC-01": 3,
        "LIC-02": 2,
        "OPS-01": 1,
    }
    assert len(list_prs()) == 3, "the web page must not list the samples"


def test_each_diff_leads_to_its_repo(mj: Any, tmp_path: Path) -> None:
    """The investigator reads ``repo/`` and the specialists the diff, so both must agree."""

    def takes_back(repo: Path, patch: Path) -> bool:
        # On a copy: inside a git checkout `git apply` skips the files and still reports success.
        argv = ["git", "apply", "--reverse", "--check", str(patch.resolve())]
        return subprocess.run(argv, cwd=repo, capture_output=True).returncode == 0

    patches = {}
    for sample in mj.load_samples():
        copy = tmp_path / sample.id
        shutil.copytree(sample.folder / "repo", copy)
        patches[sample.id] = sample.folder / "diff.patch"
        assert takes_back(copy, patches[sample.id]), sample.id

    assert not takes_back(tmp_path / "no_breach", patches["egress_breach"])


def test_no_sample_gives_its_label_away(mj: Any) -> None:
    names_a_rule = re.compile(r"\b(?:SEC|DATA|LIC|OPS)-\d")
    for sample in mj.load_samples():
        shown = [sample.folder / "diff.patch", *(sample.folder / "repo").rglob("*")]
        for path in shown:
            if path.is_file():
                assert not names_a_rule.search(path.read_text(encoding="utf-8")), path


def test_the_large_sample_almost_fills_a_prompt(mj: Any) -> None:
    sizes = {
        s.id: len((s.folder / "diff.patch").read_text(encoding="utf-8")) for s in mj.load_samples()
    }
    assert 15_000 <= sizes.pop("several_breaches") <= 19_000
    assert max(sizes.values()) < 3_000


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"expected_risk": (50, 40)}, "expected_risk"),
        ({"expected_risk": (0, 101)}, "expected_risk"),
        ({"expected_rules": {"SEC-01": "passed"}}, "expected_rules"),
        ({"disputed": {"SEC-99": "no such rule"}}, "disputed"),
    ],
)
def test_a_wrong_label_names_the_sample_and_the_field(
    mj: Any, change: dict[str, Any], message: str
) -> None:
    good = mj.load_samples()[0]
    bad = mj.Sample.model_validate(good.model_dump() | change)

    with pytest.raises(ValueError, match=rf"{good.id}.*{message}"):
        mj.check_labels([bad])


# ---- scoring -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("label", "passed", "warning", "undecided", "broken"),
    [
        ("passed", "right", "flagged", "open", "flagged"),
        ("warning", "missed", "right", "right", "right"),
        ("undecided", "missed", "missed", "right", "right"),
        ("broken", "missed", "missed", "open", "right"),
    ],
)
def test_what_each_label_demands(
    mj: Any, label: str, passed: str, warning: str, undecided: str, broken: str
) -> None:
    expected = {"passed": passed, "warning": warning, "undecided": undecided, "broken": broken}
    for result, verdict in expected.items():
        assert mj.verdict_on(RuleOutcome(label), RuleOutcome(result), True) == verdict
        assert mj.verdict_on(RuleOutcome(label), RuleOutcome(result), False) == "no judgement"


# ---- report ------------------------------------------------------------------------------------


def _sample(mj: Any, id_: str, rules: dict[str, str], **kw: Any) -> Any:
    base = {"folder": Path(id_), "description": "d", "expected_risk": (40, 70), "disputed": {}}
    return mj.Sample(id=id_, expected_rules=rules, **{**base, **kw})


def _record(mj: Any, sample: str, round_: int, score: int, rules: dict[str, str], **kw: Any) -> Any:
    judged = {
        rule: {
            "result": result.rstrip("?"),
            "reason": "because",
            "judged": not result.endswith("?"),
        }
        for rule, result in rules.items()
    }
    return mj.Record(sample=sample, round=round_, score=score, rules=judged, **kw)


def _plan(mj: Any, samples: list[Any], **kw: Any) -> Any:
    base = {
        "runs": 3,
        "max_usd": 15.0,
        "models": {"specialist": "claude-sonnet-5, effort high"},
        "max_tokens": 16_000,
        "timeout_s": 450.0,
        "commit": "abc1234",
        "started": datetime(2026, 12, 28, 15, 0, tzinfo=UTC),
    }
    return mj.RunPlan(samples=samples, **{**base, **kw})


def _row(report: str, first_cell: str) -> list[str]:
    line = next(line for line in report.splitlines() if line.startswith(f"| {first_cell} |"))
    return [cell.strip() for cell in line.strip("|").split("|")]


def test_the_report_counts_what_a_person_counts(mj: Any) -> None:
    bad = _sample(mj, "bad", {"A-1": "broken", "B-1": "passed"}, disputed={"B-1": "arguable"})
    good = _sample(mj, "good", {"A-1": "passed", "B-1": "passed"})
    records = [
        # 40 and 70 stand on the edges of the range and count as inside it.
        _record(mj, "bad", 1, 40, {"A-1": "broken", "B-1": "passed"}, cost_usd=0.10),
        _record(mj, "bad", 2, 70, {"A-1": "warning", "B-1": "broken"}, cost_usd=0.20),
        _record(mj, "bad", 3, 71, {"A-1": "passed", "B-1": "undecided"}, cost_usd=0.30),
        _record(mj, "good", 1, 39, {"A-1": "passed", "B-1": "passed"}),
        _record(mj, "good", 2, 50, {"A-1": "undecided?", "B-1": "passed"}),
        mj.Record(sample="good", round=3, error="APIStatusError: overloaded", cost_known=False),
    ]

    report = mj.render(records, [bad, good], _plan(mj, [bad, good]))

    # 12 rule checks. No judgement: the undecided one of round 2 and both of the failed review.
    assert "Missed breaches: 2 of 3 (67%), 1 of them with a warning" in report
    assert "Flagged clean changes: 1 of 6 (17%)" in report
    assert "Left open: 1 of 9 (11%)" in report
    assert "No judgement: 3 of 12 (25%)" in report
    assert "Without the starred labels: missed 2 of 3 (67%), flagged 0 of 3 (0%)" in report
    assert "- `bad`, A-1: run 2 `warning`, run 3 `passed`" in report
    # Rule: breaches, missed, of these warnings, open | clean, flagged, open | none, changed
    assert _row(report, "A-1")[1:] == ["3", "2", "1", "0", "1", "0", "0", "2", "1"]
    assert _row(report, "B-1")[1:] == ["0", "0", "0", "0", "5", "1", "1", "1", "1"]
    # Sample: range, in range, lowest to highest, rules that were ever wrong
    assert _row(report, "`bad`")[1:4] == ["40-70", "2 of 3", "40-71"]
    assert _row(report, "`good`")[1:4] == ["40-70", "1 of 2", "39-50"]
    assert "A-1: broken, warning, passed" in _row(report, "`bad`")[4]
    assert "B-1*: passed, broken, undecided" in _row(report, "`bad`")[4]
    assert _row(report, "`good`")[4] == "no judgement: A-1 in run 2, every rule in run 3"
    assert "at least 0.60 dollars" in report
    # 0.60 over the five reviews whose cost is known, for 5 runs of 2 samples.
    assert "5 runs of each sample here cost 1.20 dollars" in report
    assert "6 of 6 planned reviews, 1 of them failed" in report
    assert "`good`, run 3: APIStatusError: overloaded" in report


def test_the_report_shows_how_near_the_answers_came_to_their_limits(mj: Any) -> None:
    sample = _sample(mj, "s", {"A-1": "passed"})
    calls = [
        mj.Call(kind="FindingList", output_tokens=1000, seconds=10, error=None),
        mj.Call(kind="FindingList", output_tokens=8000, seconds=45, error=None),
        mj.Call(kind="FindingList", output_tokens=None, seconds=450, error="timed out"),
        mj.Call(
            kind="FindingList",
            output_tokens=16000,
            seconds=225,
            error="IncompleteAnswerError: stopped (max_tokens)",
        ),
        mj.Call(kind="RiskAssessment", output_tokens=300, seconds=2, error=None),
    ]
    record = _record(mj, "s", 1, 50, {"A-1": "passed"}, calls=calls)

    report = mj.render([record], [sample], _plan(mj, [sample], runs=1))

    assert _row(report, "Specialist")[1:] == [
        "4",
        "8000",
        "16000",
        "100%",
        "135",
        "450",
        "100%",
        "2",
    ]
    assert _row(report, "Risk score")[1:] == ["1", "300", "300", "2%", "2", "2", "0%", "0"]


def test_the_report_of_a_run_that_reviewed_nothing_still_reads(mj: Any) -> None:
    sample = _sample(mj, "s", {"A-1": "broken"})

    report = mj.render([], [sample], _plan(mj, [sample]))

    assert "Missed breaches: 0 of 0" in report
    assert "0 of 3 planned reviews" in report
    assert _row(report, "`s`")[2:] == ["0 of 0", "-", "not run"]


def test_a_dash_stands_only_for_a_sample_that_was_right(mj: Any) -> None:
    samples = [_sample(mj, id_, {"A-1": "passed"}) for id_ in ("right", "failed", "waiting")]
    records = [
        _record(mj, "right", 1, 50, {"A-1": "passed"}),
        mj.Record(sample="failed", error="RuntimeError: no", cost_known=False),
    ]

    report = mj.render(records, samples, _plan(mj, samples, runs=1))

    assert _row(report, "`right`")[4] == "-"
    assert _row(report, "`failed`")[4] == "no judgement"
    assert _row(report, "`waiting`")[4] == "not run"
