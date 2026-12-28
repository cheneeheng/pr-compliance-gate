"""Model-tier factory and cost estimation.

One place owns model construction and message assembly. The Anthropic API takes the system
prompt as a top-level parameter, not a ``system``-role message; ``langchain-anthropic`` maps a
``SystemMessage`` to that parameter, so :func:`structured_call` builds the message array here
and no node ever constructs raw messages itself.
"""

from __future__ import annotations

import asyncio
import re
from functools import cached_property
from typing import Any, Literal

import anthropic
from langchain_anthropic import ChatAnthropic
from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.outputs import LLMResult
from opentelemetry.trace import Span
from pydantic import BaseModel

from gate.config import ModelEffort, Settings, get_settings
from gate.errors import IncompleteAnswerError
from gate.telemetry.tracing import tracer

# Static per-model price table, USD per 1M tokens (input, output). An ESTIMATE for the demo's
# cost display — not billing truth. Keyed by the env-configured model id; unknown ids fall back
# to the specialist tier so a cost is always shown.
# https://platform.claude.com/docs/en/about-claude/pricing, read on 2026-12-28.
PRICE_TABLE: dict[str, tuple[float, float]] = {
    "claude-haiku-4-5": (1.00, 5.00),
    "claude-sonnet-5": (2.00, 10.00),
}
_FALLBACK_PRICE = PRICE_TABLE["claude-sonnet-5"]


def effort_for(model_id: str, effort: ModelEffort) -> ModelEffort | None:
    """The effort to send alongside ``model_id``, or ``None`` where the tier takes none.

    Sonnet/Opus/Fable accept a reasoning-effort setting; Haiku has no effort control and the API
    rejects the parameter, so the configured id is matched rather than the tier assumed — a tier
    pointed at Haiku is covered wherever it appears. Shared with the Agent SDK loop, which passes
    the same value as ``ClaudeAgentOptions.effort``.
    """
    return None if "haiku" in model_id.lower() else effort


# Thinking counts against this limit, so it is far above what an answer needs. Only what a model
# writes is paid for. At the Anthropic SDK's estimate of 128,000 tokens an hour it takes 450 s.
# That must fit in GATE_SPECIALIST_TIMEOUT_S, the limit `structured_call` sets on every call.
_MAX_TOKENS = 16_000


class _OwnConnections(ChatAnthropic):
    """``ChatAnthropic`` with an HTTP client of its own.

    The package keeps one client for the whole process. An open connection belongs to the event loop
    that opened it, so reviews in two threads, or one after the other, would fail on each other's.
    """

    @cached_property
    def _async_client(self) -> anthropic.AsyncClient:
        http_client = anthropic.DefaultAsyncHttpxClient(proxy=self.anthropic_proxy)
        return anthropic.AsyncClient(**self._client_params, http_client=http_client)


def _chat(model_id: str, settings: Settings, *, effort: ModelEffort) -> ChatAnthropic:
    resolved = effort_for(model_id, effort)
    return _OwnConnections(
        model=model_id,  # langchain-anthropic aliases model->model_name
        api_key=settings.anthropic_api_key or None,
        # An effort setting turns on adaptive thinking, which the API pairs with its own default
        # temperature; pinning temperature=0 is only safe on the tiers that take no effort.
        temperature=None if resolved else 0.0,
        max_tokens=_MAX_TOKENS,
        reasoning_effort=resolved,
        # The client's own limit starts again with each retry. `structured_call` has one for all.
        timeout=None,
        stop=None,
    )


def classifier_model(settings: Settings | None = None) -> ChatAnthropic:
    settings = settings or get_settings()
    return _chat(
        settings.gate_model_classifier,
        settings,
        effort=settings.gate_model_classifier_effort,
    )


def specialist_model(settings: Settings | None = None) -> ChatAnthropic:
    settings = settings or get_settings()
    return _chat(
        settings.gate_model_specialist,
        settings,
        effort=settings.gate_model_specialist_effort,
    )


def investigator_model(settings: Settings | None = None) -> ChatAnthropic:
    settings = settings or get_settings()
    return _chat(
        settings.gate_model_investigator,
        settings,
        effort=settings.gate_model_investigator_effort,
    )


class _AnswerHandler(UsageMetadataCallbackHandler):
    """Collects the token usage, and why the model stopped."""

    stop_reason: str | None = None

    def on_llm_end(self, response: LLMResult, **kwargs: Any) -> None:
        super().on_llm_end(response, **kwargs)
        for generation in response.generations[0]:
            self.stop_reason = generation.message.response_metadata.get("stop_reason")  # type: ignore[union-attr]


async def structured_call[T: BaseModel](
    model: ChatAnthropic, schema: type[T], system: str, user: str
) -> T:
    """Invoke ``model`` for a single structured-output turn. Owns message construction.

    The structured-output method follows the effort setting. An effort turns on adaptive
    thinking, and the API refuses to force a tool call while thinking is on — so the default
    ``function_calling`` method silently loses its guarantee there and the model is free to
    answer in prose, which surfaces as a validation error on the schema. Claude's dedicated
    structured output carries no such restriction. Tiers without an effort keep
    ``function_calling``, which needs no support beyond tool use.

    Raises ``IncompleteAnswerError`` when the model stopped early, such as at ``max_tokens``. The
    parser repairs cut JSON, so a list of findings could lose its end and still be valid.

    Raises ``TimeoutError`` after ``GATE_SPECIALIST_TIMEOUT_S``, the client's retries included.
    """
    limit_s = get_settings().gate_specialist_timeout_s
    method: Literal["function_calling", "json_schema"] = (
        "json_schema" if model.reasoning_effort else "function_calling"
    )
    structured = model.with_structured_output(schema, method=method)
    usage = _AnswerHandler()
    with tracer().start_as_current_span(
        f"gate.llm.{schema.__name__}",
        attributes={
            "gen_ai.system": "anthropic",
            "gen_ai.request.model": model.model,
            "gen_ai.operation.name": "chat",
            # Langfuse renders these as the prompt/completion pair rather than a bare timing bar.
            "input.value": f"{system}\n\n{user}",
            # This pairing is not optional bookkeeping: an effort setting turns on adaptive
            # thinking, the API then refuses to force a tool call, and `function_calling` loses
            # its guarantee. That is the exact combination that silently broke the specialists in
            # v1 — recorded here, the next occurrence is a filter query, not a debugging session.
            "gate.llm.effort": model.reasoning_effort or "",
            "gate.llm.structured_output_method": method,
        },
    ) as span:
        try:
            async with asyncio.timeout(limit_s):
                result = await structured.ainvoke(
                    [SystemMessage(content=system), HumanMessage(content=user)],
                    config={"callbacks": [usage]},
                )
        except TimeoutError as exc:
            raise TimeoutError(
                f"{model.model} gave no {schema.__name__.strip('_')} answer within {limit_s:.0f}s "
                "(GATE_SPECIALIST_TIMEOUT_S)"
            ) from exc
        finally:
            # Also when the parser failed: a cut answer is its usual cause, and the one to report.
            _record_usage(span, model.model, usage)
            if usage.stop_reason not in (None, "end_turn", "tool_use", "stop_sequence"):
                raise IncompleteAnswerError(
                    f"{model.model} stopped before its {schema.__name__.strip('_')} answer was "
                    f"complete ({usage.stop_reason})"
                )
        span.set_attribute("output.value", str(result))
    return result  # type: ignore[return-value]  # with_structured_output returns schema instance


def _record_usage(span: Span, model_id: str, handler: UsageMetadataCallbackHandler) -> None:
    """Copy token counts off the callback handler onto the LLM span.

    ``with_structured_output`` returns the parsed schema instance, not the raw ``AIMessage``, so
    usage is collected through a callback rather than read off the result — the alternative
    (``include_raw=True``) would change the return shape and move schema-validation failures from
    an exception into a field nobody checks.

    Thinking tokens get their own attribute rather than being folded into
    ``gen_ai.usage.output_tokens``, which stays exactly as the API reports it: an effort setting
    makes thinking a real cost line, and burying it inside a conventional attribute would make
    the two unreconcilable against a bill.
    """
    # Filed under the name in the answer, which can be the dated id behind an alias.
    metadata = next(iter(handler.usage_metadata.values()), None)
    if metadata is None:
        return
    output_details = metadata.get("output_token_details") or {}
    span.set_attributes(
        {
            "gen_ai.usage.input_tokens": metadata.get("input_tokens", 0),
            "gen_ai.usage.output_tokens": metadata.get("output_tokens", 0),
            "gate.llm.thinking_tokens": output_details.get("reasoning", 0),
            "gate.llm.cost_estimate_usd": estimate_cost(
                model_id, metadata.get("input_tokens", 0), metadata.get("output_tokens", 0)
            ),
        }
    )


def estimate_cost(model_id: str, input_tokens: int, output_tokens: int) -> float:
    """Rough USD estimate from token counts and the static price table."""
    in_price, out_price = PRICE_TABLE.get(model_id, _FALLBACK_PRICE)
    return round(input_tokens / 1_000_000 * in_price + output_tokens / 1_000_000 * out_price, 6)


def truncate_diff(diff: str, max_chars: int) -> str:
    """Head+tail truncation with a marker so oversized diffs can't blow the context window."""
    if len(diff) <= max_chars:
        return diff
    half = max_chars // 2
    dropped = len(diff) - 2 * half
    return f"{diff[:half]}\n[... truncated {dropped} chars ...]\n{diff[-half:]}"


_NO_HEADER = "(text before the first file)"


def _section_name(section: str) -> str | None:
    """The file a diff section is about, by its new name, or None for text before the first header.

    Both names in a header are the same unless a line below it gives the new one, and that is what
    tells them apart in a name with spaces.
    """
    if not section.startswith("diff --git "):
        return None
    header = section.partition("\n")[0]
    name = re.search(r'^(?:rename|copy) to ("?)(.+)\1$', section, re.MULTILINE) or re.match(
        r'diff --git ("?)a/(.+)\1 \1b/\2\1$', header
    )
    if name is None:
        return header
    if not name[1]:
        return name[2]
    # Git quotes an unusual name like a C string, with one octal escape per byte.
    return name[2].encode().decode("unicode_escape").encode("latin-1").decode(errors="replace")


def _sections(diff: str) -> list[str]:
    return [s for s in re.split(r"(?m)^(?=diff --git )", diff) if s]


def changed_files(diff: str) -> list[str]:
    """The files a diff is about, by their new names."""
    return [name for s in _sections(diff) if (name := _section_name(s)) is not None]


def truncate_diff_by_file(diff: str, max_chars: int) -> str:
    """Assemble a diff file-by-file until the budget is reached, rather than slicing mid-hunk.

    Real pull requests are larger and noisier than fixtures, so the budget bites more often. The
    strategy is unchanged in spirit — the same ``GATE_MAX_DIFF_CHARS`` cap — but the classifier
    and specialists now always see *whole* hunks, and the files the budget dropped are named in
    the trailing marker so a specialist can flag "I could not see X" instead of judging in
    ignorance.
    """
    if len(diff) <= max_chars:
        return diff
    kept: list[str] = []
    dropped: list[str] = []
    used = 0
    for section in _sections(diff):
        name = _section_name(section)
        if name is not None and used + len(section) > max_chars:
            dropped.append(name)
            continue
        kept.append(section)
        used += len(section)
    body = "".join(kept)
    if not body.strip() or not dropped:
        # Either nothing survived (one file bigger than the whole budget) or nothing could be
        # dropped (no `diff --git` headers at all). An empty diff — or a still-oversized one —
        # is useless to a specialist, so fall back to the blunt head+tail cut.
        return truncate_diff(diff, max_chars)
    return f"{body}\n[... {len(dropped)} file(s) omitted for size: {', '.join(dropped)} ...]"


# `truncate_diff` leaves this on a line of its own. Lines of a real hunk start with ' ', '+' or '-'.
_CUT_MARKER = re.compile(r"^\[\.\.\. truncated \d+ chars \.\.\.\]$", re.MULTILINE)


def cut_files(diff: str, files_changed: list[str], max_chars: int) -> list[str]:
    """The changed files that :func:`truncate_diff_by_file` does not show whole.

    ``files_changed`` finds a file that the source lists and the diff does not hold at all, whatever
    left it out.
    """
    shown = truncate_diff_by_file(diff, max_chars)
    sections = _sections(diff)
    names = [_section_name(s) or _NO_HEADER for s in sections]
    cut = [
        name
        for name, section in zip(names, sections, strict=True)
        if section not in shown or _CUT_MARKER.search(section)
    ]
    return cut + [f for f in files_changed if f not in names]


# What stands in a diff in place of a file's content. Lines of a real hunk start with ' ', '+' or
# '-', so a file can fake only the last of these, and that sends the review to a person.
_NOT_SHOWN = re.compile(
    # A binary file. One line in .gitattributes makes git take any file for one.
    r"^(?:Binary files |GIT binary patch"
    # A submodule: only the id of a commit in another repository.
    r"|(?:index|new file mode|deleted file mode) (?:\S+ )?160000$"
    # A Git LFS pointer. The id changes with the content, whatever else is in the pointer.
    r"|[+-]oid sha256:)",
    re.MULTILINE,
)


def unseen_part(diff: str, files_changed: list[str], max_chars: int) -> str:
    """What the models do not see of the change, with the names of the files, or an empty string."""
    parts = []
    if cut := cut_files(diff, files_changed, max_chars):
        parts.append(
            f"the models did not see the whole diff (GATE_MAX_DIFF_CHARS={max_chars}), "
            f"cut or missing: {', '.join(cut)}"
        )
    hidden = [_section_name(s) or _NO_HEADER for s in _sections(diff) if _NOT_SHOWN.search(s)]
    if hidden:
        parts.append(f"the diff does not show the content of: {', '.join(hidden)}")
    return "; ".join(parts)
