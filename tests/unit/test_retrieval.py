"""Deterministic policy lookup. No LLM, no network, no vector store.

The startup-validation failures are branches under ``fail_under = 100``, so every one of them is
exercised here rather than left to a runtime that is supposed to be unreachable.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import structlog
from structlog.testing import capture_logs

from gate.config import Settings
from gate.errors import PolicyIndexError
from gate.intake import retrieval as retrieval_mod
from gate.intake.retrieval import (
    index_path,
    load_index,
    retrieve,
    validate_policy_index,
)

_INDEX_YAML = """
files:
  - security.md
  - licensing.md
  - data-handling.md
"""

_SECURITY_MD = """# Security Policy

Preamble that belongs to no policy and must not become a chunk.

## SEC-01 — No new network egress without review

Egress rules.

## SEC-02 — No hardcoded secrets

Secret rules.
"""

_LICENSING_MD = "# Licensing\n\n## LIC-01 — Approved licenses only\n\nLicense rules.\n"
_DATA_MD = "# Data\n\n## DATA-01 — No PII in logs\n\nLogging rules.\n"


@pytest.fixture
def corpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A throwaway policy corpus + index, wired in place of the shipped assets."""
    (tmp_path / "security.md").write_text(_SECURITY_MD, encoding="utf-8")
    (tmp_path / "licensing.md").write_text(_LICENSING_MD, encoding="utf-8")
    (tmp_path / "data-handling.md").write_text(_DATA_MD, encoding="utf-8")
    (tmp_path / "index.yaml").write_text(_INDEX_YAML, encoding="utf-8")
    monkeypatch.setattr(retrieval_mod, "POLICIES_DIR", tmp_path)
    return tmp_path


def _settings(corpus: Path) -> Settings:
    return Settings(gate_policy_index=corpus / "index.yaml")


# ---- index resolution -----------------------------------------------------------------------


def test_the_shipped_index_names_every_rule_file_and_parses_every_heading() -> None:
    """The real corpus, not a fixture: the assets that ship must pass their own startup gate."""
    validate_policy_index(Settings())
    named = load_index(Settings()).files
    assert sorted(named) == sorted(p.name for p in retrieval_mod.POLICIES_DIR.glob("*.md"))


def test_the_seven_predefined_rules_are_held_whatever_the_change() -> None:
    chunks = retrieve(Settings())
    ids = [c.policy_id for c in chunks]
    assert sorted(ids) == ["DATA-01", "DATA-03", "LIC-01", "LIC-02", "SEC-01", "SEC-02", "SEC-03"]


# ---- chunking -------------------------------------------------------------------------------


def test_retrieval_returns_chunks_in_file_then_document_order(corpus: Path) -> None:
    chunks = retrieve(_settings(corpus))
    assert [c.policy_id for c in chunks] == ["SEC-01", "SEC-02", "LIC-01", "DATA-01"]
    assert chunks[0].source_file == "security.md"
    assert chunks[0].text.startswith("SEC-01 — No new network egress without review")
    assert "Preamble" not in "".join(c.text for c in chunks)


@pytest.mark.parametrize(
    "policy_id", ["SOC2-01", "ISO27001-01", "GDPR-ART-05", "SEC-4", "SEC-01", "DATA-100"]
)
def test_common_rule_ids_are_accepted(corpus: Path, policy_id: str) -> None:
    (corpus / "data-handling.md").write_text(f"## {policy_id} — A rule\n\nText.\n", "utf-8")
    (corpus / "index.yaml").write_text("files: [data-handling.md]\n", encoding="utf-8")
    chunks = retrieve(_settings(corpus))
    assert [c.policy_id for c in chunks] == [policy_id]


@pytest.mark.parametrize(
    "heading", ["Appendix", "sec-01 — x", "SEC — x", "SEC01 — x", "SEC-01.2 — x", "SEC-01-A — x"]
)
def test_a_bad_id_is_refused_and_the_error_shows_the_allowed_form(
    corpus: Path, heading: str
) -> None:
    (corpus / "licensing.md").write_text(f"## {heading}\n\nText.\n", encoding="utf-8")
    with pytest.raises(PolicyIndexError) as caught:
        validate_policy_index(_settings(corpus))
    message = str(caught.value)
    assert repr(heading) in message and "licensing.md" in message
    assert "for example SEC-4, SOC2-01 or GDPR-ART-05" in message


def test_a_rule_that_is_only_a_heading_is_kept(corpus: Path) -> None:
    (corpus / "data-handling.md").write_text(
        "## DATA-01 — No PII in logs\n## DATA-02 — No PII in URLs\n", encoding="utf-8"
    )
    texts = [c.text for c in retrieve(_settings(corpus))]
    assert texts[-2:] == ["DATA-01 — No PII in logs", "DATA-02 — No PII in URLs"]


def test_retrieval_resolves_settings_itself_when_not_given_any() -> None:
    assert len(retrieve()) == 7  # real corpus via get_settings()


def test_index_path_prefers_the_configured_override_over_the_resolved_default(
    corpus: Path,
) -> None:
    assert index_path(_settings(corpus)) == corpus / "index.yaml"
    assert index_path(Settings()) == retrieval_mod.POLICY_INDEX


# ---- fail-loud startup validation -------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "files: []\n",  # no rule would be checked, and every review approved
        "by_change_type:\n  code: [security.md]\n  docs: []\n",  # the form before every rule ran
    ],
)
def test_an_index_that_would_drop_rules_fails_at_startup(corpus: Path, text: str) -> None:
    (corpus / "index.yaml").write_text(text, encoding="utf-8")
    with pytest.raises(PolicyIndexError, match=r"malformed[\s\S]*files"):
        validate_policy_index(_settings(corpus))


def test_a_predefined_file_without_a_rule_fails_at_startup(corpus: Path) -> None:
    (corpus / "licensing.md").write_text("# Licensing\n\nNothing here.\n", encoding="utf-8")
    with pytest.raises(PolicyIndexError, match="licensing.md holds no rule"):
        validate_policy_index(_settings(corpus))


def test_a_rule_doubled_after_the_start_fails_the_review(corpus: Path) -> None:
    """Two rules under one id would share one result."""
    validate_policy_index(_settings(corpus))
    (corpus / "licensing.md").write_text("## SEC-01 — Other\n", encoding="utf-8")
    with pytest.raises(PolicyIndexError, match="used twice"):
        retrieve(_settings(corpus))


def test_a_missing_policy_file_fails_at_startup(corpus: Path) -> None:
    (corpus / "licensing.md").unlink()
    with pytest.raises(PolicyIndexError, match="missing or unreadable"):
        validate_policy_index(_settings(corpus))


def test_an_unlabelled_heading_fails_loudly(corpus: Path) -> None:
    """Specialists cite policy_id — an unlabelled chunk breaks that contract silently."""
    (corpus / "licensing.md").write_text(
        _LICENSING_MD + "\n## Appendix\n\nNo policy id here.\n", encoding="utf-8"
    )
    with pytest.raises(PolicyIndexError, match="has no policy id"):
        validate_policy_index(_settings(corpus))


def test_an_unreadable_index_fails_loudly(tmp_path: Path) -> None:
    with pytest.raises(PolicyIndexError, match="unreadable"):
        load_index(Settings(gate_policy_index=tmp_path / "absent.yaml"))


def test_invalid_yaml_fails_loudly(corpus: Path) -> None:
    (corpus / "index.yaml").write_text("files: [unclosed\n", encoding="utf-8")
    with pytest.raises(PolicyIndexError, match="not valid YAML"):
        load_index(_settings(corpus))


def test_a_malformed_index_shape_fails_loudly(corpus: Path) -> None:
    (corpus / "index.yaml").write_text("files: not-a-list\n", encoding="utf-8")
    with pytest.raises(PolicyIndexError, match="malformed"):
        load_index(_settings(corpus))


def test_the_index_model_rejects_unknown_top_level_keys(corpus: Path) -> None:
    """`extra="forbid"` so a typo'd key is a startup failure, not a silently ignored section."""
    (corpus / "index.yaml").write_text(_INDEX_YAML + "file: []\n", encoding="utf-8")
    with pytest.raises(PolicyIndexError, match="malformed"):
        load_index(_settings(corpus))


# ---- the user's own rules -------------------------------------------------------------------


def _own(corpus: Path, **files: str) -> Settings:
    folder = corpus / "own"
    folder.mkdir()
    for name, text in files.items():
        (folder / f"{name}.md").write_text(text, encoding="utf-8")
    return Settings(gate_policy_index=corpus / "index.yaml", gate_extra_policy_dir=folder)


def test_own_rules_follow_the_predefined_ones(corpus: Path) -> None:
    # A byte-order mark, as Windows editors write it, must not hide the first rule.
    settings = _own(corpus, a="\ufeff## PRIV-01 — A\n", b="# Title\n\n## ACC-1 — B\n## ACC-2 — C\n")
    validate_policy_index(settings)
    ids = [c.policy_id for c in retrieve(settings)]
    assert ids == ["SEC-01", "SEC-02", "LIC-01", "DATA-01", "PRIV-01", "ACC-1", "ACC-2"]


@pytest.mark.parametrize(
    ("files", "cause"),
    [
        ({}, "holds no rule: no \\*.md file"),
        ({"a": "# Only a title\n\nText.\n"}, "a.md holds no rule"),
        ({"a": "## PRIV-01 — A\n", "b": "Notes.\n"}, "b.md holds no rule"),
        ({"a": "## No tracking\n"}, "'No tracking' in .*a.md has no policy id"),
        ({"a": "# PRIV-01 — A\n\n## PRIV-02 — B\n"}, "PRIV-01 — A' in .*a.md is not read"),
        ({"a": "## PRIV-01 — A\n\n# PRIV-02 — B\n"}, "PRIV-02 — B' in .*a.md is not read"),
        ({"a": "## PRIV-01 — A\n\nText.\n\n### PRIV-03 — C\n"}, "PRIV-03 — C' in .* is not read"),
        ({"a": "## PRIV-01 — A\n## PRIV-01 — A\n"}, "PRIV-01 is used twice, in a.md and in a.md"),
        ({"a": "## PRIV-01 — A\n", "b": "## PRIV-01 — B\n"}, "used twice, in a.md and in b.md"),
        ({"a": "## SEC-01 — A\n"}, "SEC-01 is used twice, in security.md and in a.md"),
    ],
)
def test_broken_own_rules_stop_the_start_with_the_cause(
    corpus: Path, files: dict[str, str], cause: str
) -> None:
    with pytest.raises(PolicyIndexError, match=cause):
        validate_policy_index(_own(corpus, **files))


@pytest.mark.parametrize("title", ["**PRIV-02** — B", "**PRIV-02 — B**", "__PRIV-02__ — B"])
def test_a_heading_in_bold_is_read_like_a_plain_one(corpus: Path, title: str) -> None:
    settings = _own(corpus, a=f"## PRIV-01 — A\n\nText.\n\n## {title}\n\nMore.\n")
    assert [c.policy_id for c in retrieve(settings)][-2:] == ["PRIV-01", "PRIV-02"]
    (corpus / "own" / "a.md").write_text(f"## PRIV-01 — A\n\n### {title}\n", encoding="utf-8")
    with pytest.raises(PolicyIndexError, match="is not read as a rule"):
        retrieve(settings)


@pytest.mark.parametrize(
    "line",
    [
        "**PRIV-02 — B**",
        "**PRIV-02**",
        "__PRIV-02 — B__",
        "**PRIV-02** - b",
        "**PRIV-02**: b",
        "**PRIV-02:** b",
        "**PRIV-02** No cookies",
        "__PRIV-02__ No cookies",
        "PRIV-02 — B\n-----------",
        "PRIV-02 — B\n===========",
    ],
)
@pytest.mark.parametrize("text", ["## PRIV-01 — A\n\n{}\n\nText.\n", "{}\n\n## PRIV-01 — A\n"])
def test_a_rule_that_is_no_heading_stops_the_start(corpus: Path, text: str, line: str) -> None:
    """Below a rule it would vanish into that rule's text, above the first one it would be gone."""
    with pytest.raises(PolicyIndexError, match=r"PRIV-02.* in .*a.md looks like a rule"):
        validate_policy_index(_own(corpus, a=text.format(line)))


@pytest.mark.parametrize(
    "line",
    [
        "**SEC-01** - a predefined rule that says more.",
        "**PRIV-01**: see above.",
        "**SEC-01** asks for the same.",
        "ISO-27001 - the standard behind it.",
        "- **ISO-27001**: the standard behind it.",
        "This follows **ISO-27001**.",
        "**Note**: no exceptions.",
        "Some text\n---",
    ],
)
def test_text_that_names_a_rule_stays_text(corpus: Path, line: str) -> None:
    settings = _own(corpus, a=f"## PRIV-01 — A\n\n{line}\n")
    validate_policy_index(settings)
    assert line in retrieve(settings)[-1].text


def test_a_sub_heading_without_an_id_stays_part_of_its_rule(corpus: Path) -> None:
    settings = _own(corpus, a="## PRIV-01 — A\n\n### Examples\n\n# Notes\n\nText.\n")
    validate_policy_index(settings)
    rule = retrieve(settings)[-1]
    assert "### Examples" in rule.text and "# Notes" in rule.text


def test_what_is_not_read_in_the_own_folder_is_named_in_a_warning(
    corpus: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A fresh logger: the module's own one is cached once an app test has configured logging.
    monkeypatch.setattr(retrieval_mod, "log", structlog.get_logger())
    settings = _own(corpus, a="## PRIV-01 — A\n")
    (corpus / "own" / "more").mkdir()
    (corpus / "own" / "rules.txt").write_text("## PRIV-02 — B\n", encoding="utf-8")
    with capture_logs() as logs:
        validate_policy_index(settings)
    warned = [Path(entry["path"]).name for entry in logs if entry["log_level"] == "warning"]
    assert warned == ["more", "rules.txt"]


def test_an_own_folder_that_cannot_be_read_stops_the_start(corpus: Path) -> None:
    for folder in (corpus / "absent", corpus / "index.yaml"):  # missing, and not a folder
        settings = Settings(gate_policy_index=corpus / "index.yaml", gate_extra_policy_dir=folder)
        with pytest.raises(PolicyIndexError, match=r"GATE_EXTRA_POLICY_DIR\) cannot be read"):
            validate_policy_index(settings)


def test_an_own_file_that_is_not_text_stops_the_start(corpus: Path) -> None:
    settings = _own(corpus)
    (corpus / "own" / "a.md").write_bytes(b"\xff\xfe\x00")
    with pytest.raises(PolicyIndexError, match="missing or unreadable"):
        validate_policy_index(settings)
