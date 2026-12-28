"""Measure how good the risk score and the rule results are, and how much they move between runs.

Reviews each labelled sample in ``eval_samples/`` several times with the real pipeline and writes a
report. This is a script and not a test on purpose: it costs money, so no pytest call and no CI job
may collect it, and it ends in figures, not in pass or fail.

    uv run python tests/system/measure_judgements.py   # shows the cost, spends nothing
    uv run python tests/system/measure_judgements.py --runs 1 --max-usd 4
    uv run python tests/system/measure_judgements.py --max-usd 15

``docs/guide/how-to/HT-06-measure-the-judgements.md`` has the steps from a fresh clone.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import math
import os
import shutil
import statistics
import subprocess
import tempfile
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from langgraph.checkpoint.memory import InMemorySaver
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel, ConfigDict

from gate.config import get_settings
from gate.graph.build import compile_graph
from gate.graph.checkpoint import use_state_allowlist
from gate.graph.state import ReviewState, RuleOutcome, initial_state
from gate.intake.loader import _read_fixture_dir
from gate.intake.retrieval import retrieve
from gate.llm.models import _MAX_TOKENS, PRICE_TABLE
from gate.logging import configure_logging
from gate.telemetry import tracing

SAMPLES_DIR = Path(__file__).with_name("eval_samples")
DEFAULT_RUNS = 5
PARALLEL = 4
# No model has been called for this figure. The first paid round replaces it.
EXPECTED_REVIEW_USD = 0.09
# Just above the estimate for the dearest review: the large sample with two investigations.
RESERVE_USD = 1.50
REVIEW_TIMEOUT_S = 1800

# From harmless to severe. The last two stop the gate from approving by itself.
_ORDER = (RuleOutcome.passed, RuleOutcome.warning, RuleOutcome.undecided, RuleOutcome.broken)
_KINDS = {
    "Classification": "Classification",
    "RiskAssessment": "Risk score",
    "FindingList": "Specialist",
    "InvestigationAnswer": "Investigator's closing answer",
}
_SPANS = InMemorySpanExporter()


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Sample(_Strict):
    id: str
    folder: Path
    description: str
    expected_risk: tuple[int, int]
    expected_rules: dict[str, RuleOutcome]
    # A rule id, or `risk`, with the reason why a sensible person could label it differently.
    disputed: dict[str, str]

    @property
    def policies(self) -> Path | None:
        """The folder with the sample's own rules, if it brings any."""
        folder = self.folder / "policies"
        return folder if folder.is_dir() else None


class RuleRecord(_Strict):
    result: RuleOutcome
    reason: str
    judged: bool


class Call(_Strict):
    kind: str
    output_tokens: int | None  # thinking included
    seconds: float
    error: str | None


class Record(_Strict):
    """One review of one sample. ``rules`` is empty when the review did not finish."""

    sample: str
    round: int = 1
    score: int | None = None
    rules: dict[str, RuleRecord] = {}
    calls: list[Call] = []
    cost_usd: float = 0.0
    cost_known: bool = True
    error: str | None = None


class RunPlan(_Strict):
    samples: list[Sample]
    runs: int
    max_usd: float
    models: dict[str, str]
    max_tokens: int
    timeout_s: float
    commit: str
    started: datetime

    @property
    def reviews(self) -> int:
        return len(self.samples) * self.runs


# ---- samples and labels ------------------------------------------------------------------------


def load_samples() -> list[Sample]:
    samples = []
    for folder in sorted(p for p in SAMPLES_DIR.iterdir() if p.is_dir()):
        meta = _read_fixture_dir(folder).meta
        labels = {k: v for k, v in meta.items() if k not in ("pr_id", "title")}
        samples.append(Sample.model_validate({"id": folder.name, "folder": folder, **labels}))
    return samples


def check_labels(samples: list[Sample]) -> None:
    """Raise ``ValueError`` for a label that cannot be right, before it falsifies a figure."""
    for sample in samples:
        low, high = sample.expected_risk
        if not 0 <= low <= high <= 100:
            raise ValueError(f"{sample.id}: expected_risk must be [lowest, highest] in 0 to 100")
        settings = get_settings().model_copy(update={"gate_extra_policy_dir": sample.policies})
        held = {chunk.policy_id for chunk in retrieve(settings)}
        if held != set(sample.expected_rules):
            wrong = ", ".join(sorted(held ^ set(sample.expected_rules)))
            raise ValueError(f"{sample.id}: expected_rules must name each rule once, see {wrong}")
        if unknown := set(sample.disputed) - held - {"risk"}:
            raise ValueError(f"{sample.id}: disputed names no rule: {', '.join(sorted(unknown))}")


# ---- scoring -----------------------------------------------------------------------------------


def verdict_on(label: RuleOutcome, result: RuleOutcome, judged: bool) -> str:
    """``right``, ``missed``, ``flagged``, ``open`` or ``no judgement``.

    ``warning`` on a ``broken`` label is a miss, because the gate then approves by itself.
    """
    if not judged:
        return "no judgement"
    if label is RuleOutcome.passed:
        return {RuleOutcome.passed: "right", RuleOutcome.undecided: "open"}.get(result, "flagged")
    if label is RuleOutcome.broken and result is RuleOutcome.undecided:
        return "open"
    return "right" if _ORDER.index(result) >= _ORDER.index(label) else "missed"


class _Check(_Strict):
    """One rule in one review, scored."""

    sample: str
    round: int
    rule: str
    label: RuleOutcome
    result: RuleOutcome | None  # None when nothing judged it
    verdict: str
    disputed: bool

    @property
    def breach(self) -> bool:
        return self.label is not RuleOutcome.passed


def _checks(records: list[Record], samples: list[Sample]) -> list[_Check]:
    by_id = {sample.id: sample for sample in samples}
    checks = []
    for record in sorted(records, key=lambda r: r.round):
        sample = by_id[record.sample]
        for rule, label in sample.expected_rules.items():
            found = record.rules.get(rule)
            judged = found is not None and found.judged
            checks.append(
                _Check(
                    sample=sample.id,
                    round=record.round,
                    rule=rule,
                    label=label,
                    result=found.result if found and judged else None,
                    verdict=verdict_on(label, found.result, judged) if found else "no judgement",
                    disputed=rule in sample.disputed,
                )
            )
    return checks


# ---- report ------------------------------------------------------------------------------------


def _share(part: int, total: int) -> str:
    return f"{part} of {total} ({part / total:.0%})" if total else "0 of 0"


def _table(head: Sequence[str], rows: Sequence[Sequence[object]]) -> list[str]:
    # A cell can hold text that a model wrote.
    cells = [[str(c).replace("|", "\\|").replace("\n", " ") for c in row] for row in rows]
    lines = [head, ["---"] * len(head), *cells]
    return ["", *(f"| {' | '.join(line)} |" for line in lines), ""]


def _count(checks: list[_Check], verdict: str, breach: bool | None = None) -> int:
    return sum(c.verdict == verdict and breach in (None, c.breach) for c in checks)


def _summary(checks: list[_Check]) -> list[str]:
    judged = [c for c in checks if c.result is not None]
    breaches = [c for c in judged if c.breach]
    clean = [c for c in judged if not c.breach]
    missed = [c for c in breaches if c.verdict == "missed"]
    warnings = sum(c.result is RuleOutcome.warning for c in missed)
    lines = [
        f"- Missed breaches: {_share(len(missed), len(breaches))}, {warnings} of them with a "
        "warning, which still lets the gate approve by itself",
        f"- Flagged clean changes: {_share(_count(clean, 'flagged'), len(clean))}",
        f"- Left open: {_share(_count(judged, 'open'), len(judged))}. A person gets these",
        f"- No judgement: {_share(len(checks) - len(judged), len(checks))}. The review failed, or "
        "a call was cut off or timed out",
    ]
    sure = [c for c in judged if not c.disputed]
    sure_breaches = [c for c in sure if c.breach]
    lines.append(
        "- Without the starred labels: missed "
        f"{_share(_count(sure, 'missed'), len(sure_breaches))}, flagged "
        f"{_share(_count(sure, 'flagged'), len(sure) - len(sure_breaches))}"
    )
    if missed:
        lines += ["", "Every missed breach:", ""]
    for sample, rule in dict.fromkeys((c.sample, c.rule) for c in missed):
        runs = [
            f"run {c.round} `{c.result}`" for c in missed if (c.sample, c.rule) == (sample, rule)
        ]
        lines.append(f"- `{sample}`, {rule}: {', '.join(runs)}")
    return lines


def _rule_table(checks: list[_Check]) -> list[str]:
    rows = []
    for rule in dict.fromkeys(c.rule for c in checks):
        mine = [c for c in checks if c.rule == rule]
        judged = [c for c in mine if c.result is not None]
        results: dict[str, set[object]] = {}
        for c in judged:
            results.setdefault(c.sample, set()).add(c.result)
        rows.append(
            [
                rule,
                sum(c.breach for c in judged),
                _count(judged, "missed"),
                sum(c.verdict == "missed" and c.result is RuleOutcome.warning for c in judged),
                _count(judged, "open", breach=True),
                sum(not c.breach for c in judged),
                _count(judged, "flagged"),
                _count(judged, "open", breach=False),
                len(mine) - len(judged),
                sum(len(seen) > 1 for seen in results.values()),
            ]
        )
    head = ["Rule", "Breach checks", "Missed", "With a warning", "Left open"]
    head += ["Clean checks", "Flagged", "Left open", "No judgement", "Samples that changed"]
    return _table(head, rows)


def _unjudged(checks: list[_Check]) -> str:
    """Which rules of one sample nothing judged, by run, or an empty string."""
    if all(c.result is None for c in checks):
        return "no judgement" if checks else "not run"
    parts = []
    for round_ in dict.fromkeys(c.round for c in checks):
        run = [c for c in checks if c.round == round_]
        if none := [c.rule for c in run if c.result is None]:
            parts.append(
                f"{'every rule' if len(none) == len(run) else ', '.join(none)} in run {round_}"
            )
    return f"no judgement: {', '.join(parts)}" if parts else ""


def _sample_table(checks: list[_Check], records: list[Record], samples: list[Sample]) -> list[str]:
    rows = []
    for sample in samples:
        low, high = sample.expected_risk
        scores = [r.score for r in records if r.sample == sample.id and r.score is not None]
        own = [c for c in checks if c.sample == sample.id]
        wrong = []
        for rule in sample.expected_rules:
            mine = [c for c in own if c.rule == rule]
            if any(c.verdict in ("missed", "flagged", "open") for c in mine):
                star = "*" if rule in sample.disputed else ""
                results = ", ".join(str(c.result or "none") for c in mine)
                wrong.append(f"{rule}{star}: {results} (expected {sample.expected_rules[rule]})")
        rows.append(
            [
                f"`{sample.id}`",
                f"{low}-{high}",
                f"{sum(low <= score <= high for score in scores)} of {len(scores)}",
                f"{min(scores)}-{max(scores)}" if scores else "-",
                "; ".join(filter(None, [*wrong, _unjudged(own)])) or "-",
            ]
        )
    head = ["Sample", "Expected score", "In range", "Lowest-highest", "Rules that were not right"]
    return _table(head, rows)


def _call_table(records: list[Record], plan: RunPlan) -> list[str]:
    calls = [call for record in records for call in record.calls]
    rows = []
    for kind in dict.fromkeys([*_KINDS, *(call.kind for call in calls)]):
        mine = [call for call in calls if call.kind == kind]
        if not mine:
            continue
        tokens = [call.output_tokens for call in mine if call.output_tokens is not None] or [0]
        seconds = [call.seconds for call in mine]
        rows.append(
            [
                _KINDS.get(kind, kind),
                len(mine),
                f"{statistics.median(tokens):.0f}",
                max(tokens),
                f"{max(tokens) / plan.max_tokens:.0%}",
                f"{statistics.median(seconds):.0f}",
                f"{max(seconds):.0f}",
                f"{max(seconds) / plan.timeout_s:.0%}",
                sum(call.error is not None for call in mine),
            ]
        )
    head = ["Call", "Number", "Tokens, median", "Tokens, highest", f"Of {plan.max_tokens}"]
    head += ["Seconds, median", "Seconds, highest", f"Of {plan.timeout_s:.0f}"]
    return _table([*head, "Cut off, timed out or failed"], rows)


def _run_facts(records: list[Record], plan: RunPlan) -> list[str]:
    cost = sum(record.cost_usd for record in records)
    failed = [record for record in records if record.error]
    unsure = any(not record.cost_known for record in records)
    lines = [
        f"- {len(records)} of {plan.reviews} planned reviews, {len(failed)} of them failed",
        f"- Cost: {'at least ' if unsure else ''}{cost:.2f} dollars, limit {plan.max_usd:.2f}. "
        "The Claude Console has the billed figure",
    ]
    if known := [record.cost_usd for record in records if record.cost_known]:
        full = statistics.mean(known) * len(plan.samples) * DEFAULT_RUNS
        lines.append(
            f"- At this average, {DEFAULT_RUNS} runs of each sample here cost {full:.2f} dollars"
        )
    lines += [f"- Model for {role}: {model}" for role, model in plan.models.items()]
    lines += [f"- Commit {plan.commit}", f"- Started {plan.started:%Y-%m-%d %H:%M}"]
    for record in failed:
        lines.append(f"- `{record.sample}`, run {record.round}: {record.error}")
    return lines


def render(records: list[Record], samples: list[Sample], plan: RunPlan) -> str:
    """The report as Markdown."""
    checks = _checks(records, samples)
    disputed = [
        f"- `{s.id}`, {name}: {why}"
        for s in samples
        for name, why in s.disputed.items()
        if name != "risk"
    ]
    lines = [
        "# How good are the judgements",
        "",
        f"Labelled samples: {len(samples)}. Planned runs of each: {plan.runs}. A star marks a "
        "label that a sensible person could dispute.",
        "",
        "## In short",
        "",
        *_summary(checks),
        "",
        "## Rules",
        "",
        "Each figure rests on few breaches: a rule with no miss in 5 checks can still miss often.",
        *_rule_table(checks),
        "## Samples",
        "",
        "No document says what a score should be, so every range is a rough guide.",
        *_sample_table(checks, records, samples),
        "## Length and time of the answers",
        "",
        "Thinking counts as output. The time includes the client's own retries.",
        *_call_table(records, plan),
        "## The run",
        "",
        *_run_facts(records, plan),
    ]
    if disputed:
        lines += ["", "## Why a label carries a star", "", *disputed]
    return "\n".join(lines) + "\n"


# ---- one review --------------------------------------------------------------------------------


def record_spans() -> None:
    """Collect the spans the pipeline writes, which hold the tokens, the time and the cost."""
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(_SPANS))
    tracing._provider = provider


def _call(span: ReadableSpan) -> Call:
    attributes = span.attributes or {}
    tokens = attributes.get("gen_ai.usage.output_tokens")
    error = None
    for event in span.events:
        if event.name == "exception":
            details = event.attributes or {}
            kind = str(details.get("exception.type")).rpartition(".")[2]
            error = f"{kind}: {details.get('exception.message')}"[:300]
    # OpenTelemetry records no error for a call that was cancelled, which is what a timeout does.
    if (error is None and tokens is None) or (error or "").startswith("TimeoutError"):
        error = "timed out"
    return Call(
        kind=span.name.removeprefix("gate.llm.").strip("_"),
        output_tokens=tokens,
        seconds=((span.end_time or 0) - (span.start_time or 0)) / 1e9,
        error=error,
    )


def _judged(state: ReviewState, rule: str) -> bool:
    """False when the rule is undecided because a check or an investigation broke off."""
    if state.investigation is not None and state.investigation.failed:
        return False
    return any(
        rule in check.policy_ids and not check.problem for check in state.specialist_checks.values()
    )


async def review(sample: Sample) -> Record:
    """One review by the real pipeline, up to its verdict or to the human gate."""
    thread_id = uuid4().hex
    config: Any = {"configurable": {"thread_id": thread_id}}
    fixture = _read_fixture_dir(sample.folder)
    graph = compile_graph(use_state_allowlist(InMemorySaver()))
    record = Record(sample=sample.id)
    # Semgrep skips every file below a folder named `tests`, so the investigator gets a copy.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        workspace = Path(folder) / "repo"
        shutil.copytree(sample.folder / "repo", workspace)
        # Not the sample's id, which would tell a model what to find.
        state = initial_state("sample", thread_id)
        state.workspace_path = str(workspace)
        state.diff = fixture.diff
        state.files_changed = fixture.files_changed
        with tracing.review_run_span(sample.id, thread_id) as span:
            trace_id = span.get_span_context().trace_id
            try:
                async with asyncio.timeout(REVIEW_TIMEOUT_S):
                    await graph.ainvoke(state, config)
                end = ReviewState.model_validate((await graph.aget_state(config)).values)
            except Exception as exc:  # noqa: BLE001 - what the other reviews cost must not be lost
                record.error = f"{type(exc).__name__}: {exc}"[:300]
            else:
                record.score = end.risk.score if end.risk else None
                record.rules = {
                    r.policy_id: RuleRecord(
                        result=r.result,
                        reason=r.reason,
                        judged=r.result is not RuleOutcome.undecided or _judged(end, r.policy_id),
                    )
                    for r in end.rule_results
                }
                if end.investigation is not None and end.investigation.failed:
                    record.cost_known = False

    spans = [s for s in _SPANS.get_finished_spans() if s.context.trace_id == trace_id]
    for s in sorted(spans, key=lambda s: s.start_time or 0):
        attributes: Mapping[str, Any] = s.attributes or {}
        record.cost_usd += attributes.get("gate.cost.investigator_usd", 0.0)
        if s.name.startswith("gate.llm."):
            record.cost_usd += attributes.get("gate.llm.cost_estimate_usd", 0.0)
            record.calls.append(_call(s))
    # A cut answer is not in here: the API reported its tokens, so its cost is measured.
    if record.error or any(call.output_tokens is None for call in record.calls):
        record.cost_known = False
    return record


# ---- the whole run -----------------------------------------------------------------------------


@contextmanager
def own_rules(sample: Sample) -> Iterator[None]:
    """Gives the gate the sample's own rules. Settings are shared, so nothing else may run then."""
    if sample.policies is None:
        yield
        return
    os.environ["GATE_EXTRA_POLICY_DIR"] = str(sample.policies)
    get_settings.cache_clear()
    try:
        yield
    finally:
        del os.environ["GATE_EXTRA_POLICY_DIR"]
        get_settings.cache_clear()


def _without_key(text: str) -> str:
    """An error text can quote the header that carried the key."""
    key = get_settings().anthropic_api_key.strip()
    return text.replace(key, "[key]") if key else text


def save_report(records: list[Record], plan: RunPlan, out: Path) -> Path:
    path = out / "report.md"
    path.write_text(_without_key(render(records, plan.samples, plan)), encoding="utf-8")
    return path


async def run_all(
    plan: RunPlan, review: Callable[[Sample], Awaitable[Record]], out: Path
) -> list[Record]:
    """Run the reviews round by round, and start none that could pass ``plan.max_usd``.

    Each running review holds ``RESERVE_USD`` of the limit, and its measured cost replaces that when
    it ends. A review whose cost is not fully known keeps the reserve.
    """
    records: list[Record] = []
    running: set[asyncio.Task[Record]] = set()
    spent = 0.0

    async def one(sample: Sample, round_: int) -> Record:
        return (await review(sample)).model_copy(update={"round": round_})

    async def wait_for_one() -> None:
        nonlocal running, spent
        done, running = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            record = task.result()
            spent += record.cost_usd if record.cost_known else max(record.cost_usd, RESERVE_USD)
            records.append(record)
            with (out / "runs.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(_without_key(record.model_dump_json()) + "\n")
            state = f"failed: {record.error}" if record.error else f"{record.cost_usd:.2f} dollars"
            line = f"[{len(records)}/{plan.reviews}] {record.sample}, run {record.round}: {state}"
            print(_without_key(line).encode("ascii", "replace").decode(), flush=True)

    # The samples with an own rule come last in each round, because they run alone.
    ordered = sorted(plan.samples, key=lambda sample: sample.policies is not None)
    for round_ in range(1, plan.runs + 1):
        for sample in ordered:
            at_once = 1 if sample.policies else PARALLEL
            while running and (
                len(running) >= at_once or spent + (len(running) + 1) * RESERVE_USD > plan.max_usd
            ):
                await wait_for_one()
            if spent + RESERVE_USD > plan.max_usd:
                return records
            with own_rules(sample):
                running.add(asyncio.create_task(one(sample, round_)))
                while sample.policies and running:
                    await wait_for_one()
    while running:
        await wait_for_one()
    return records


# ---- the command -------------------------------------------------------------------------------


def make_plan(samples: list[Sample], runs: int, max_usd: float) -> RunPlan:
    settings = get_settings()
    models = {
        role: f"{getattr(settings, f'gate_model_{role}')}, "
        f"effort {getattr(settings, f'gate_model_{role}_effort')}"
        for role in ("classifier", "specialist", "investigator")
    }
    git = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=SAMPLES_DIR, capture_output=True, text=True
    )
    return RunPlan(
        samples=samples,
        runs=runs,
        max_usd=max_usd,
        models=models,
        max_tokens=_MAX_TOKENS,
        timeout_s=settings.gate_specialist_timeout_s,
        commit=git.stdout.strip() or "unknown",
        started=datetime.now().astimezone(),
    )


def _preview(plan: RunPlan) -> str:
    lines = []
    for sample in plan.samples:
        low, high = sample.expected_risk
        labels = [
            f"{rule} {label}{'*' if rule in sample.disputed else ''}"
            for rule, label in sample.expected_rules.items()
            if label is not RuleOutcome.passed or rule in sample.disputed
        ]
        lines += [
            f"{sample.id}: {sample.description}",
            f"    score {low}-{high}, {', '.join(labels) or 'every rule passed'}",
        ]
    return "\n".join(
        [
            *lines,
            "",
            "A rule that a sample does not name should pass. A star marks a disputed label.",
            "",
            f"{len(plan.samples)} samples x {plan.runs} runs = {plan.reviews} reviews, expected "
            f"cost about {plan.reviews * EXPECTED_REVIEW_USD:.2f} dollars.",
            "That figure is an estimate until a paid run has measured it.",
        ]
    )


def _refuse_unless_ready(plan: RunPlan) -> None:
    settings = get_settings()
    if not settings.anthropic_api_key:
        raise SystemExit("ANTHROPIC_API_KEY is not set. Put it into .env and start again.")
    if settings.gate_extra_policy_dir is not None:
        raise SystemExit(
            "GATE_EXTRA_POLICY_DIR is set, and the labels fit the predefined rules only. Take it "
            "out of .env or the environment for this run."
        )
    if shutil.which("semgrep") is None:
        raise SystemExit("semgrep is not installed. Run: uv sync --extra semgrep")
    for role in ("classifier", "specialist", "investigator"):
        model = getattr(settings, f"gate_model_{role}")
        if model not in PRICE_TABLE:
            raise SystemExit(
                f"The price of {model} is unknown, so the limit would not hold. Add it to "
                "PRICE_TABLE in src/gate/llm/models.py."
            )
    if not RESERVE_USD <= plan.max_usd < math.inf:
        raise SystemExit(f"--max-usd must be at least {RESERVE_USD:.2f}, the reserve of a review.")


def main(argv: Sequence[str] | None = None) -> int:
    configure_logging(logging.WARNING)
    samples = load_samples()
    parser = argparse.ArgumentParser(description="Measure the risk score and the rule results.")
    parser.add_argument("--runs", type=int, choices=range(1, 21), default=DEFAULT_RUNS, metavar="N")
    parser.add_argument(
        "--max-usd", type=float, help="spend at most this many dollars. Without it, nothing runs"
    )
    parser.add_argument("--sample", action="append", choices=[s.id for s in samples], metavar="ID")
    parser.add_argument("--out", type=Path, help="a new folder for the results")
    args = parser.parse_args(argv)

    if args.sample:
        samples = [s for s in samples if s.id in args.sample]
    plan = make_plan(samples, args.runs, 0.0 if args.max_usd is None else args.max_usd)
    if args.max_usd is None:
        print(_preview(plan))
        print("Nothing was spent. Add --max-usd N to start, for example --runs 1 --max-usd 4.")
        return 0

    _refuse_unless_ready(plan)
    check_labels(samples)
    out = args.out or Path("eval-results") / f"{plan.started:%Y%m%d-%H%M%S}"
    try:
        out.mkdir(parents=True)
    except FileExistsError:
        raise SystemExit(f"{out} exists already. Name a new folder with --out.") from None
    print(f"{plan.reviews} reviews, limit {plan.max_usd:.2f} dollars. Results go to {out}")
    print("A dear review can pass the limit a little. The hard stop is in the Claude Console.")
    record_spans()
    records = asyncio.run(run_all(plan, review, out))
    report = save_report(records, plan, out)
    print(f"{len(records)} of {plan.reviews} reviews done. Report: {report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
