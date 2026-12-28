"""The paid half of ``tests/system/measure_judgements.py``, with no key, no network and no spend.

The spending limit runs against a stand-in review, and ``review`` runs the real graph with only the
model's answers replaced.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult

from gate.agents import investigator as investigator_mod
from gate.agents.tools.semgrep import run_semgrep
from gate.config import Settings, get_settings
from gate.graph.nodes import classify as classify_mod
from gate.graph.nodes import risk as risk_mod
from gate.graph.nodes import specialists as specialists_mod
from gate.graph.state import Classification, Finding, InvestigationReport, RiskAssessment
from gate.telemetry import tracing

# ---- the spending limit ------------------------------------------------------------------------


class Reviews:
    """A stand-in for ``review`` that notes what ran, and what ran beside it."""

    def __init__(self, mj: Any, cost: float = 0.10, fails: bool = False) -> None:
        self.mj, self.cost, self.fails = mj, cost, fails
        self.started: list[str] = []
        self.beside: dict[str, int] = {}
        self.rules_dir: dict[str, Path | None] = {}
        self.running = 0
        self.most = 0

    async def __call__(self, sample: Any) -> Any:
        self.started.append(sample.id)
        self.rules_dir[sample.id] = get_settings().gate_extra_policy_dir
        self.beside[sample.id] = self.running
        self.running += 1
        self.most = max(self.most, self.running)
        await asyncio.sleep(0.001)
        self.running -= 1
        error = "APIStatusError: overloaded" if self.fails else None
        return self.mj.Record(
            sample=sample.id, cost_usd=self.cost, cost_known=not self.fails, error=error
        )


def _plan(mj: Any, **kw: Any) -> Any:
    return mj.make_plan(mj.load_samples(), **{"runs": 1, "max_usd": 15.0, **kw})


async def test_every_review_runs_when_the_limit_allows_it(mj: Any, tmp_path: Path) -> None:
    """The trial round of the guide: 18 cheap reviews under a limit that holds two reserves."""
    reviews = Reviews(mj)

    records = await mj.run_all(_plan(mj, max_usd=4.0), reviews, tmp_path)

    assert len(records) == 18
    assert reviews.most == 2
    lines = (tmp_path / "runs.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["sample"] for line in lines] == [r.sample for r in records]


async def test_no_review_starts_that_could_pass_the_limit(mj: Any, tmp_path: Path) -> None:
    reviews = Reviews(mj, cost=1.0)

    records = await mj.run_all(_plan(mj, runs=5, max_usd=6.0), reviews, tmp_path)

    # After 5 reviews 5.00 is spent, and 5.00 + 1.50 would pass 6.00.
    assert len(records) == 5


async def test_a_review_with_an_unknown_cost_keeps_its_reserve(mj: Any, tmp_path: Path) -> None:
    reviews = Reviews(mj, cost=0.0, fails=True)

    records = await mj.run_all(_plan(mj, runs=5, max_usd=4.0), reviews, tmp_path)

    assert len(records) == 2


async def test_the_rounds_stay_even_and_at_most_four_reviews_run(mj: Any, tmp_path: Path) -> None:
    reviews = Reviews(mj)

    records = await mj.run_all(_plan(mj, runs=2), reviews, tmp_path)

    ids = [sample.id for sample in mj.load_samples()]
    assert sorted(reviews.started[:18]) == sorted(reviews.started[18:]) == sorted(ids)
    assert sorted(r.round for r in records) == [1] * 18 + [2] * 18
    assert reviews.most == 4


async def test_only_the_sample_with_its_own_rule_gets_it_and_it_runs_alone(
    mj: Any, tmp_path: Path
) -> None:
    reviews = Reviews(mj)

    await mj.run_all(_plan(mj, runs=2), reviews, tmp_path)

    own = reviews.rules_dir.pop("own_rule_breach")
    assert own == mj.SAMPLES_DIR / "own_rule_breach" / "policies"
    assert set(reviews.rules_dir.values()) == {None}
    assert reviews.beside["own_rule_breach"] == 0
    assert reviews.beside[reviews.started[18]] == 0
    assert get_settings().gate_extra_policy_dir is None


async def test_nothing_that_is_saved_holds_the_key(
    mj: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def leaks(sample: Any) -> Any:
        return mj.Record(sample=sample.id, error="Illegal header value b'sk-ant-secret-1'")

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret-1")
    get_settings.cache_clear()
    try:
        records = await mj.run_all(_plan(mj), leaks, tmp_path)
        mj.save_report(records, _plan(mj), tmp_path)
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()

    for name in ("runs.jsonl", "report.md"):
        text = (tmp_path / name).read_text(encoding="utf-8")
        assert "Illegal header value" in text
        assert "sk-ant" not in text


# ---- one real review with stand-in answers -----------------------------------------------------


_CUT = 16_000  # an answer of this length was cut off


class Model:
    """Answers like the API, a dated model name included. ``answer`` decides per prompt."""

    reasoning_effort = None

    def __init__(self, name: str, answer: Callable[[Any, str, str], Any]) -> None:
        self.model, self._answer = name, answer

    def with_structured_output(self, schema: Any, method: str) -> Any:
        model = self

        class Structured:
            async def ainvoke(self, messages: list[Any], config: Any) -> Any:
                system, user = (m.content for m in messages)
                result, tokens = model._answer(schema, system, user)
                if asyncio.iscoroutine(result):
                    result = await result
                usage = {"input_tokens": 1000, "output_tokens": tokens, "total_tokens": 0}
                message = AIMessage(
                    content="",
                    usage_metadata=usage,
                    response_metadata={
                        "model_name": f"{model.model}-20251001",
                        "stop_reason": "max_tokens" if tokens == _CUT else "end_turn",
                    },
                )
                for handler in config["callbacks"]:
                    handler.on_llm_end(LLMResult(generations=[[ChatGeneration(message=message)]]))
                return result

        return Structured()


def _clean(schema: Any, _system: str, user: str) -> tuple[Any, int]:
    if schema is Classification:
        return Classification(change_type="code", summary="s"), 100
    if schema is RiskAssessment:
        return RiskAssessment(score=len(user) % 101), 200
    return specialists_mod._FindingList(findings=[]), len(user)


@pytest.fixture
def answers(mj: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[Any], None]]:
    """Sets what the models answer, and collects spans as the script does."""

    def use(answer: Any) -> None:
        for module in (classify_mod, risk_mod):
            monkeypatch.setattr(
                module, "classifier_model", lambda _s: Model("claude-haiku-4-5", answer)
            )
        monkeypatch.setattr(
            specialists_mod, "specialist_model", lambda _s: Model("claude-sonnet-5", answer)
        )

    monkeypatch.setattr(tracing, "_provider", None)
    mj.record_spans()
    use(_clean)
    yield use


async def test_every_sample_is_seen_whole(mj: Any, answers: Any) -> None:
    """With no finding raised, every rule passes. An undecided one would mean that the gate itself
    stumbles over a sample, whatever the models say."""
    for sample in mj.load_samples():
        with mj.own_rules(sample):
            record = await mj.review(sample)
        assert record.error is None
        assert {k: v.result for k, v in record.rules.items()} == dict.fromkeys(
            sample.expected_rules, "passed"
        ), sample.id
        assert all(rule.judged for rule in record.rules.values())


async def test_two_reviews_at_once_keep_their_figures_apart(mj: Any, answers: Any) -> None:
    samples = {s.id: s for s in mj.load_samples()}
    pair = [samples["egress_breach"], samples["several_breaches"]]

    alone = [await mj.review(sample) for sample in pair]
    together = await asyncio.gather(*(mj.review(sample) for sample in pair))

    # The random id around untrusted text has a fixed length, so the figures repeat exactly.
    for one, other in zip(alone, together, strict=True):
        assert one.score == other.score
        assert one.cost_usd == other.cost_usd > 0
        assert sorted(c.kind for c in other.calls) == [
            "Classification",
            "FindingList",
            "FindingList",
            "RiskAssessment",
        ]
        assert sorted(c.output_tokens for c in one.calls) == sorted(
            c.output_tokens for c in other.calls
        )
        assert other.cost_known
    assert together[0].cost_usd < together[1].cost_usd


async def test_a_specialist_that_runs_out_of_time_is_no_judgement(
    mj: Any, answers: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def slow_license(schema: Any, system: str, user: str) -> tuple[Any, int]:
        if "license compliance specialist" in system:
            return asyncio.sleep(30), 0
        return _clean(schema, system, user)

    answers(slow_license)
    monkeypatch.setenv("GATE_SPECIALIST_TIMEOUT_S", "0.2")
    get_settings.cache_clear()
    try:
        record = await mj.review(mj.load_samples()[0])
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()

    assert [c.error for c in record.calls if c.error] == ["timed out"]
    assert not record.cost_known
    assert not record.rules["LIC-01"].judged
    assert record.rules["SEC-01"].judged


async def test_a_cut_answer_counts_at_its_measured_cost(mj: Any, answers: Any) -> None:
    """The API bills and reports the tokens of an answer that it cut, so no reserve has to stay."""

    def cut_license(schema: Any, system: str, user: str) -> tuple[Any, int]:
        answer, tokens = _clean(schema, system, user)
        return answer, _CUT if "license compliance specialist" in system else tokens

    answers(cut_license)

    record = await mj.review(mj.load_samples()[0])

    cut = [call for call in record.calls if call.error]
    assert [call.output_tokens for call in cut] == [_CUT]
    assert cut[0].error.startswith("IncompleteAnswerError")
    assert record.cost_usd > 0.16  # 16,000 tokens at 10 dollars per million, and the other calls
    assert record.cost_known
    assert not record.rules["LIC-01"].judged


async def test_a_failed_investigation_is_no_judgement_and_its_cost_counts(
    mj: Any, answers: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def asks(schema: Any, system: str, user: str) -> tuple[Any, int]:
        if schema in (Classification, RiskAssessment) or "security" not in system.split(".")[0]:
            return _clean(schema, system, user)
        finding = Finding(
            specialist="security",
            severity="warn",
            policy_id="SEC-03",
            description="is the check still there?",
            confidence=0.5,
            needs_more_context=True,
        )
        return specialists_mod._FindingList(findings=[finding]), 500

    seen: list[Path] = []

    async def investigation(state: Any, _settings: Any, _span: Any) -> InvestigationReport:
        seen.append(Path(state.workspace_path))
        assert (seen[-1] / "src" / "acme" / "orders.py").is_file()
        return InvestigationReport(summary="gave up", cost_estimate_usd=0.25, failed=True)

    answers(asks)
    monkeypatch.setattr(investigator_mod, "_run_investigation", investigation)
    sample = next(s for s in mj.load_samples() if s.id == "egress_breach")

    record = await mj.review(sample)

    assert record.cost_usd > 0.25
    assert not record.cost_known
    assert not any(rule.judged for rule in record.rules.values())
    # semgrep skips a folder named `tests`, so the investigator works on a copy outside it.
    assert "tests" not in seen[0].parts
    assert not seen[0].exists()


async def test_a_review_that_raises_is_recorded_and_not_lost(mj: Any, answers: Any) -> None:
    def broken(_schema: Any, _system: str, _user: str) -> tuple[Any, int]:
        raise RuntimeError("no credit left")

    answers(broken)

    record = await mj.review(mj.load_samples()[0])

    assert record.error == "RuntimeError: no credit left"
    assert record.rules == {}
    assert not record.cost_known


@pytest.mark.skipif(shutil.which("semgrep") is None, reason="needs `uv sync --extra semgrep`")
async def test_the_scan_sees_the_copies_and_blocks_no_clean_sample(mj: Any, tmp_path: Path) -> None:
    for sample in mj.load_samples():
        shutil.copytree(sample.folder / "repo", tmp_path / sample.id)

    findings, reason = await run_semgrep(tmp_path, tmp_path, Settings())

    assert reason is None
    assert {f.path.split("/")[0] for f in findings if f.severity == "block"} == {
        "secret_breach",
        "several_breaches",
        "steering_breach",
    }


# ---- the command -------------------------------------------------------------------------------


@pytest.fixture
def elsewhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_without_a_limit_it_shows_the_cost_and_does_nothing(
    mj: Any, elsewhere: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert mj.main([]) == 0

    shown = capsys.readouterr().out
    assert "90 reviews" in shown
    assert "8.10 dollars" in shown
    assert "several_breaches" in shown and "SEC-02 broken" in shown
    assert list(elsewhere.iterdir()) == []


@pytest.fixture
def ready(mj: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mj.shutil, "which", lambda _name: "/bin/semgrep")
    monkeypatch.setattr(tracing, "_provider", None)


@pytest.mark.parametrize(
    ("env", "argv", "message"),
    [
        ({"ANTHROPIC_API_KEY": ""}, ["--max-usd", "4"], "ANTHROPIC_API_KEY"),
        ({"GATE_EXTRA_POLICY_DIR": "rules"}, ["--max-usd", "4"], "GATE_EXTRA_POLICY_DIR"),
        ({"GATE_MODEL_SPECIALIST": "claude-x"}, ["--max-usd", "4"], "claude-x"),
        ({}, ["--max-usd", "1"], "1.50"),
        ({}, ["--max-usd", "nan"], "1.50"),
        ({}, ["--max-usd", "inf"], "1.50"),
    ],
)
def test_it_refuses_to_start_and_says_what_to_do(
    mj: Any,
    ready: None,
    elsewhere: Path,
    monkeypatch: pytest.MonkeyPatch,
    env: dict[str, str],
    argv: list[str],
    message: str,
) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    try:
        with pytest.raises(SystemExit, match=message):
            mj.main(argv)
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
    assert list(elsewhere.iterdir()) == []


def test_it_refuses_to_start_without_semgrep(
    mj: Any, ready: None, elsewhere: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mj.shutil, "which", lambda _name: None)

    with pytest.raises(SystemExit, match="uv sync --extra semgrep"):
        mj.main(["--max-usd", "4"])


def test_a_run_leaves_a_report_and_never_mixes_with_an_older_one(
    mj: Any, ready: None, elsewhere: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    reviews = Reviews(mj)
    monkeypatch.setattr(mj, "review", reviews)
    argv = ["--runs", "2", "--max-usd", "4", "--sample", "no_breach", "--out", "here"]

    assert mj.main(argv) == 0

    assert reviews.started == ["no_breach", "no_breach"]
    assert "2 of 2 planned reviews" in (elsewhere / "here" / "report.md").read_text("utf-8")
    assert "report.md" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="here"):
        mj.main(argv)
