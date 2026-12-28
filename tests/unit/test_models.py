"""Model-tier factory, message assembly, cost estimation, diff truncation (SKELETON §06)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.outputs import ChatGeneration, LLMResult

from gate.config import Settings
from gate.errors import IncompleteAnswerError
from gate.graph.state import Classification
from gate.llm.models import (
    _FALLBACK_PRICE,
    PRICE_TABLE,
    classifier_model,
    cut_files,
    effort_for,
    estimate_cost,
    investigator_model,
    specialist_model,
    structured_call,
    truncate_diff,
    truncate_diff_by_file,
    unseen_part,
)

_SETTINGS = Settings(
    anthropic_api_key="test-key",
    gate_model_classifier="claude-haiku-4-5",
    gate_model_specialist="claude-sonnet-5",
    gate_model_investigator="claude-sonnet-5",
    gate_model_classifier_effort="low",
    gate_model_specialist_effort="high",
    gate_model_investigator_effort="max",
)


def test_each_tier_uses_its_configured_model() -> None:
    assert classifier_model(_SETTINGS).model == _SETTINGS.gate_model_classifier
    assert specialist_model(_SETTINGS).model == _SETTINGS.gate_model_specialist
    assert investigator_model(_SETTINGS).model == _SETTINGS.gate_model_investigator


def test_each_tier_carries_its_own_effort() -> None:
    assert specialist_model(_SETTINGS).reasoning_effort == "high"
    assert investigator_model(_SETTINGS).reasoning_effort == "max"


def test_effort_never_reaches_haiku() -> None:
    # Haiku has no effort control; sending one is an API error, so it must stay unset there --
    # and temperature stays pinned, since only an effort setting forces the API default.
    cheap = classifier_model(_SETTINGS)  # configured "low", but the tier is Haiku
    assert cheap.reasoning_effort is None
    assert cheap.temperature == 0.0

    for tier in (specialist_model(_SETTINGS), investigator_model(_SETTINGS)):
        assert tier.temperature is None


def test_effort_follows_the_configured_id_not_the_tier() -> None:
    # Point the specialist tier at Haiku: the withholding is keyed on the id, not on which
    # factory was called.
    settings = _SETTINGS.model_copy(update={"gate_model_specialist": "claude-haiku-4-5"})
    assert specialist_model(settings).reasoning_effort is None
    assert effort_for("claude-opus-5", "xhigh") == "xhigh"


_TWO_FILE_DIFF = (
    "diff --git a/small.py b/small.py\n@@\n+x = 1\n"
    "diff --git a/big.py b/big.py\n@@\n" + "+padding\n" * 200
)


def test_a_large_diff_is_cut_at_file_boundaries_and_names_what_it_dropped() -> None:
    """Real PRs are larger and noisier than fixtures. Whole hunks reach the model, and a
    specialist can flag "I could not see X" instead of judging in ignorance."""
    result = truncate_diff_by_file(_TWO_FILE_DIFF, 200)

    assert "small.py" in result
    assert "1 file(s) omitted for size: big.py" in result
    assert "+padding" not in result  # dropped whole, not sliced mid-hunk


def test_a_diff_inside_the_budget_is_untouched() -> None:
    assert truncate_diff_by_file(_TWO_FILE_DIFF, 100_000) == _TWO_FILE_DIFF


def test_a_single_oversized_file_falls_back_to_the_blunt_cut() -> None:
    """Dropping the only file would leave nothing to review; a head+tail cut beats an empty diff."""
    single = "diff --git a/only.py b/only.py\n@@\n" + "+line\n" * 500

    result = truncate_diff_by_file(single, 200)

    assert "truncated" in result and len(result) < len(single)


_SMALL = "diff --git a/small.py b/small.py\n+x\n"
_BIG = "diff --git a/big.py b/big.py\n" + "+line\n" * 100
_HUGE = "diff --git a/big.py b/big.py\n" + "+line\n" * 400


@pytest.mark.parametrize(
    ("diff", "files", "expected"),
    [
        (_SMALL + _BIG, ["small.py", "big.py"], []),
        (_SMALL + _HUGE, ["small.py", "big.py"], ["big.py"]),  # dropped whole
        (_HUGE + _SMALL, ["big.py", "small.py"], ["big.py"]),
        (_HUGE, ["big.py"], ["big.py"]),  # its middle is gone
        ("no header\n" * 200, [], ["(text before the first file)"]),
        # Cut before the graph saw it: the list of files still knows.
        (truncate_diff_by_file(_SMALL + _BIG, 100), ["small.py", "big.py"], ["big.py"]),
        (truncate_diff_by_file(_BIG, 100), ["big.py"], ["big.py"]),
        # As many files in the diff as in the list, but not the same ones.
        (_SMALL + _BIG, ["small.py", "auth.py"], ["auth.py"]),
        # Git quotes these names, the list does not. Nothing is missing.
        ('diff --git "a/\\303\\251.py" "b/\\303\\251.py"\n+x\n', ["é.py"], []),
        ('diff --git "a/q\\"\\\\\\t.py" "b/q\\"\\\\\\t.py"\n+x\n', ['q"\\\t.py'], []),
        # A name that holds the text between the two names of a header.
        ("diff --git a/x b/y.txt b/x b/y.txt\n+x\n", ["x b/y.txt"], []),
        # Two names and no rename: nobody can say which file it is, so it does not count as shown.
        ("diff --git a/x b/y\n+x\n", ["y"], ["y"]),
        # The list has only the new name of a renamed file.
        (
            "diff --git a/old.txt b/new b/n.txt\nsimilarity index 100%\n"
            "rename from old.txt\nrename to new b/n.txt\n",
            ["new b/n.txt"],
            [],
        ),
        (
            'diff --git a/old.txt "b/\\303\\251.txt"\nsimilarity index 100%\n'
            'rename from old.txt\nrename to "\\303\\251.txt"\n',
            ["é.txt"],
            [],
        ),
    ],
)
def test_cut_files_names_every_file_that_is_not_shown_whole(
    diff: str, files: list[str], expected: list[str]
) -> None:
    assert cut_files(diff, files, 1000) == expected


# Real output of `git diff -M` for one kind of change each, with `--binary` for the patches.
_NOT_SHOWN = {
    "a changed binary file": (
        "diff --git a/f b/f\nindex bdc955b..8835708 100644\nBinary files a/f and b/f differ\n"
    ),
    "a new binary file": (
        "diff --git a/f b/f\nnew file mode 100644\nindex 0000000..4bf8bba\n"
        "Binary files /dev/null and b/f differ\n"
    ),
    # What the file held, such as a check in a script marked `-diff`, stays unknown.
    "a deleted binary file": (
        "diff --git a/f b/f\ndeleted file mode 100644\nindex bdc955b..0000000\n"
        "Binary files a/f and /dev/null differ\n"
    ),
    "a renamed and changed binary file": (
        "diff --git a/old b/f\nsimilarity index 90%\nrename from old\nrename to f\n"
        "index bdc955b..8835708 100644\nBinary files a/old and b/f differ\n"
    ),
    # The diff has only the id of a commit in another repository.
    "an added submodule": (
        "diff --git a/f b/f\nnew file mode 160000\nindex 0000000..f019661\n--- /dev/null\n+++ b/f\n"
        "@@ -0,0 +1 @@\n+Subproject commit f01966166f8e820794755ac5b7c60fe8ebe479b0\n"
    ),
    "a moved submodule": (
        "diff --git a/f b/f\nindex f019661..ebedcf2 160000\n--- a/f\n+++ b/f\n@@ -1 +1 @@\n"
        "-Subproject commit f01966166f8e820794755ac5b7c60fe8ebe479b0\n"
        "+Subproject commit ebedcf2ab57a197cd1bb17e092a6b28c384ee6d8\n"
    ),
    "a removed submodule": (
        "diff --git a/f b/f\ndeleted file mode 160000\nindex f019661..0000000\n--- a/f\n"
        "+++ /dev/null\n@@ -1 +0,0 @@\n"
        "-Subproject commit f01966166f8e820794755ac5b7c60fe8ebe479b0\n"
    ),
    # Git LFS keeps the file elsewhere and commits a pointer to it.
    "a changed LFS file": (
        "diff --git a/f b/f\nindex 1a2b3c4..5d6e7f8 100644\n--- a/f\n+++ b/f\n@@ -1,3 +1,3 @@\n"
        " version https://git-lfs.github.com/spec/v1\n"
        f"-oid sha256:{'1' * 64}\n-size 12\n+oid sha256:{'2' * 64}\n+size 34\n"
    ),
    "a new LFS file": (
        "diff --git a/f b/f\nnew file mode 100644\nindex 0000000..5d6e7f8\n--- /dev/null\n+++ b/f\n"
        "@@ -0,0 +1,3 @@\n+version https://git-lfs.github.com/spec/v1\n"
        f"+oid sha256:{'2' * 64}\n+size 34\n"
    ),
    "a binary patch": (
        "diff --git a/f b/f\nindex bdc955b..8835708 100644\nGIT binary patch\n"
        "literal 2\nJcmZQz0ssI600RI3\n\nliteral 2\nJcmZQz1ONa700IC2\n\n"
    ),
}
_SHOWN = {
    "a pure rename": (
        "diff --git a/old b/f\nsimilarity index 100%\nrename from old\nrename to f\n"
    ),
    "a mode change": "diff --git a/f b/f\nold mode 100644\nnew mode 100755\n",
    "an empty new file": "diff --git a/f b/f\nnew file mode 100644\nindex 0000000..e69de29\n",
    "a deleted file": (
        "diff --git a/f b/f\ndeleted file mode 100644\nindex abaddc0..0000000\n"
        "--- a/f\n+++ /dev/null\n@@ -1 +0,0 @@\n-del\n"
    ),
    "a renamed submodule": (
        "diff --git a/old b/f\nsimilarity index 100%\nrename from old\nrename to f\n"
    ),
    "text about LFS": (
        "diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1 +1,2 @@\n see https://git-lfs.github.com\n"
        "+A pointer has a line such as `oid sha256:4d7a`.\n"
    ),
    "text that quotes git": (
        "diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1,2 +1,3 @@\n"
        " Binary files a/x and b/x differ\n+Binary files a/y and b/y differ\n+GIT binary patch\n"
        "+index f019661..ebedcf2 160000\n+new file mode 160000\n"
    ),
}


@pytest.mark.parametrize("section", _NOT_SHOWN.values(), ids=_NOT_SHOWN)
def test_a_file_whose_content_the_diff_does_not_show_is_unseen(section: str) -> None:
    assert unseen_part(_SMALL + section, ["small.py", "f"], 1000) == (
        "the diff does not show the content of: f"
    )


@pytest.mark.parametrize("section", _SHOWN.values(), ids=_SHOWN)
def test_a_change_that_the_diff_shows_whole_is_seen(section: str) -> None:
    assert unseen_part(_SMALL + section, ["small.py", "f"], 1000) == ""


def test_a_cut_file_and_a_file_without_content_are_told_apart() -> None:
    """A higher limit helps with the first and never with the second."""
    diff = _HUGE + _NOT_SHOWN["a changed binary file"]
    assert unseen_part(diff, ["big.py", "f"], 1000) == (
        "the models did not see the whole diff (GATE_MAX_DIFF_CHARS=1000), cut or missing: big.py; "
        "the diff does not show the content of: f"
    )


@pytest.mark.parametrize("factory", [classifier_model, specialist_model, investigator_model])
def test_every_tier_leaves_room_for_thinking_beside_its_answer(factory: Any) -> None:
    """Thinking counts against `max_tokens`, and an effort setting turns it on for any tier."""
    model = factory(Settings(anthropic_api_key="k", gate_model_classifier="claude-sonnet-5"))
    assert model.reasoning_effort == "high"
    assert model.max_tokens == 16_000


def test_the_time_limit_leaves_room_for_the_longest_answer() -> None:
    """Or a long answer is always thrown away. 128,000 tokens an hour is the Anthropic SDK's
    estimate."""
    expected_s = 3600 * specialist_model(_SETTINGS).max_tokens / 128_000
    assert expected_s <= Settings().gate_specialist_timeout_s


def test_factories_fall_back_to_the_settings_singleton() -> None:
    # No argument: the factory resolves get_settings() itself (conftest points it at test env).
    assert classifier_model().model
    assert specialist_model().model
    assert investigator_model().model


class _Structured:
    def __init__(self) -> None:
        self.messages: list[Any] = []

    async def ainvoke(self, messages: list[Any], config: Any = None) -> Classification:
        self.messages = messages
        self.config = config
        return Classification(change_type="docs", summary="s")


class _Model:
    def __init__(self, reasoning_effort: str | None = None) -> None:
        self.structured = _Structured()
        self.schema: Any = None
        self.method: Any = None
        self.reasoning_effort = reasoning_effort
        self.model = "claude-haiku-4-5"  # read for the LLM span's gen_ai.request.model

    def with_structured_output(self, schema: Any, method: str) -> _Structured:
        self.schema = schema
        self.method = method
        return self.structured


async def test_structured_call_owns_message_assembly() -> None:
    """No node builds raw messages: the system prompt goes in a SystemMessage, which
    langchain-anthropic maps onto the API's top-level system parameter."""
    model = _Model()
    result = await structured_call(model, Classification, "SYSTEM", "USER")  # type: ignore[arg-type]

    assert model.schema is Classification
    system, user = model.structured.messages
    assert isinstance(system, SystemMessage) and system.content == "SYSTEM"
    assert isinstance(user, HumanMessage) and user.content == "USER"
    assert result.change_type == "docs"


async def test_an_effort_model_takes_the_structured_output_path_thinking_allows() -> None:
    # Forcing a tool call is rejected while thinking is on, and an effort turns thinking on, so
    # those tiers must not rely on function_calling -- the model would answer in prose instead.
    effortful = _Model(reasoning_effort="high")
    await structured_call(effortful, Classification, "SYSTEM", "USER")  # type: ignore[arg-type]
    assert effortful.method == "json_schema"

    plain = _Model()
    await structured_call(plain, Classification, "SYSTEM", "USER")  # type: ignore[arg-type]
    assert plain.method == "function_calling"


@pytest.mark.parametrize(
    ("stop_reason", "complete"),
    [("end_turn", True), ("tool_use", True), ("max_tokens", False), ("refusal", False)],
)
@pytest.mark.parametrize("parses", [True, False])
async def test_an_answer_that_was_cut_off_is_an_error_not_a_shorter_answer(
    monkeypatch: pytest.MonkeyPatch, stop_reason: str, complete: bool, parses: bool
) -> None:
    """The parser repairs cut JSON, so a lost finding would look like a rule with no concern. And
    where it cannot repair, its own error must not hide the cause."""
    message = AIMessage(content="", response_metadata={"stop_reason": stop_reason})
    answer = LLMResult(generations=[[ChatGeneration(message=message)]])

    async def _ainvoke(_messages: object, config: Any) -> Classification:
        for handler in config["callbacks"]:
            handler.on_llm_end(answer)
        if not parses:
            raise ValueError("Invalid json output")
        return Classification(change_type="docs", summary="s")

    model = _Model()
    monkeypatch.setattr(model.structured, "ainvoke", _ainvoke)
    call = structured_call(model, Classification, "S", "U")  # type: ignore[arg-type]
    if not complete:
        with pytest.raises(IncompleteAnswerError, match=f"Classification.*{stop_reason}"):
            await call
    elif not parses:
        with pytest.raises(ValueError, match="Invalid json output"):
            await call
    else:
        assert (await call).summary == "s"


async def test_a_stalled_call_ends_with_a_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    """The reason is what a failed review shows, and a bare TimeoutError has none."""

    async def _stall(_messages: object, config: Any) -> None:
        await asyncio.sleep(60)

    settings = Settings(gate_specialist_timeout_s=0.01)
    monkeypatch.setattr("gate.llm.models.get_settings", lambda: settings)
    model = _Model()
    monkeypatch.setattr(model.structured, "ainvoke", _stall)
    call = structured_call(model, Classification, "S", "U")  # type: ignore[arg-type]
    with pytest.raises(TimeoutError, match="claude-haiku-4-5 gave no Classification answer"):
        await asyncio.wait_for(call, 5)


def test_estimate_cost_uses_the_price_table_then_the_fallback() -> None:
    in_price, out_price = PRICE_TABLE["claude-haiku-4-5"]
    assert estimate_cost("claude-haiku-4-5", 1_000_000, 1_000_000) == in_price + out_price
    # https://platform.claude.com/docs/en/about-claude/pricing, read on 2026-12-28
    assert PRICE_TABLE["claude-sonnet-5"] == (2.00, 10.00)
    assert estimate_cost("some-unlisted-model", 1_000_000, 0) == _FALLBACK_PRICE[0]


def test_truncate_diff_keeps_head_and_tail_and_marks_the_gap() -> None:
    diff = "H" * 100 + "M" * 100 + "T" * 100
    out = truncate_diff(diff, 100)
    assert out.startswith("H" * 50) and out.endswith("T" * 50)
    assert "[... truncated 200 chars ...]" in out


def test_truncate_diff_leaves_a_short_diff_alone() -> None:
    assert truncate_diff("short", 100) == "short"
