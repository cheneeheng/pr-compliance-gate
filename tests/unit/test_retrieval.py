"""Deterministic policy lookup (ITER_01_v2 §04). No LLM, no network, no vector store.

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
from gate.graph.state import ChangeType, Classification
from gate.intake import retrieval as retrieval_mod
from gate.intake.retrieval import (
    PolicyIndex,
    index_path,
    load_index,
    resolve_files,
    retrieve,
    validate_policy_index,
)

_INDEX_YAML = """
by_change_type:
  code: [security.md, licensing.md]
  dependency: [licensing.md, security.md]
  config: [security.md, data-handling.md]
  data_handling: [data-handling.md, security.md]
  docs: []
keyword_overrides:
  auth: [security.md]
  logging: [data-handling.md]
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


def _classification(change_type: str, *areas: str) -> Classification:
    return Classification(change_type=change_type, summary="s", touched_areas=list(areas))


# ---- index resolution -----------------------------------------------------------------------


def test_the_shipped_index_maps_every_change_type_and_parses_every_heading() -> None:
    """The real corpus, not a fixture: the assets that ship must pass their own startup gate."""
    validate_policy_index(Settings())


@pytest.mark.parametrize(
    ("change_type", "expected"),
    [
        ("code", ["security.md", "licensing.md"]),
        ("dependency", ["licensing.md", "security.md"]),
        ("config", ["security.md", "data-handling.md"]),
        ("data_handling", ["data-handling.md", "security.md"]),
    ],
)
def test_each_change_type_resolves_to_its_declared_files(
    corpus: Path, change_type: str, expected: list[str]
) -> None:
    index = load_index(_settings(corpus))
    assert resolve_files(index, _classification(change_type)) == expected


def test_docs_resolves_to_an_empty_set_without_error(corpus: Path) -> None:
    """A deliberately empty entry, not an absent one — and it must not be a failure."""
    assert retrieve(_classification("docs"), _settings(corpus)) == []


def test_a_keyword_override_unions_into_the_change_type_set(corpus: Path) -> None:
    index = load_index(_settings(corpus))
    files = resolve_files(index, _classification("docs", "logging config"))
    assert files == ["data-handling.md"]


def test_matching_is_whole_token_not_substring(corpus: Path) -> None:
    """`auth` matches "auth module"; it must not match "author metadata"."""
    index = load_index(_settings(corpus))
    assert resolve_files(index, _classification("docs", "auth module")) == ["security.md"]
    assert resolve_files(index, _classification("docs", "author metadata")) == []


def test_matching_is_case_folded(corpus: Path) -> None:
    index = load_index(_settings(corpus))
    assert resolve_files(index, _classification("docs", "Auth Middleware")) == ["security.md"]


def test_overrides_dedupe_and_preserve_declaration_order(corpus: Path) -> None:
    index = load_index(_settings(corpus))
    # `code` already declares security.md first; the auth override must not duplicate or reorder.
    files = resolve_files(index, _classification("code", "auth module", "logging config"))
    assert files == ["security.md", "licensing.md", "data-handling.md"]


# ---- chunking -------------------------------------------------------------------------------


def test_retrieval_returns_chunks_in_file_then_document_order(corpus: Path) -> None:
    chunks = retrieve(_classification("code"), _settings(corpus))
    assert [c.policy_id for c in chunks] == ["SEC-01", "SEC-02", "LIC-01"]
    assert chunks[0].source_file == "security.md"
    assert chunks[0].text.startswith("SEC-01 — No new network egress without review")
    assert "Preamble" not in "".join(c.text for c in chunks)


@pytest.mark.parametrize(
    "policy_id", ["SOC2-01", "ISO27001-01", "GDPR-ART-05", "SEC-4", "SEC-01", "DATA-100"]
)
def test_common_rule_ids_are_accepted(corpus: Path, policy_id: str) -> None:
    (corpus / "data-handling.md").write_text(f"## {policy_id} — A rule\n\nText.\n", "utf-8")
    chunks = retrieve(_classification("docs", "logging"), _settings(corpus))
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
    chunks = retrieve(_classification("docs", "logging"), _settings(corpus))
    assert [c.text for c in chunks] == ["DATA-01 — No PII in logs", "DATA-02 — No PII in URLs"]


def test_retrieval_resolves_settings_itself_when_not_given_any() -> None:
    assert retrieve(_classification("code"))  # real corpus via get_settings()


def test_index_path_prefers_the_configured_override_over_the_resolved_default(
    corpus: Path,
) -> None:
    assert index_path(_settings(corpus)) == corpus / "index.yaml"
    assert index_path(Settings()) == retrieval_mod.POLICY_INDEX


# ---- fail-loud startup validation -------------------------------------------------------------


def test_an_unmapped_change_type_fails_at_startup(corpus: Path) -> None:
    (corpus / "index.yaml").write_text(_INDEX_YAML.replace("  docs: []\n", ""), encoding="utf-8")
    with pytest.raises(PolicyIndexError, match="no entry for change_type"):
        validate_policy_index(_settings(corpus))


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


def test_a_file_named_only_by_a_keyword_override_is_still_validated(corpus: Path) -> None:
    """The override target is reachable policy text, so a broken one must fail the same way."""
    (corpus / "index.yaml").write_text(
        "by_change_type:\n"
        "  code: []\n  dependency: []\n  config: []\n  data_handling: []\n  docs: []\n"
        "keyword_overrides:\n  auth: [nowhere.md]\n",
        encoding="utf-8",
    )
    with pytest.raises(PolicyIndexError, match="missing or unreadable"):
        validate_policy_index(_settings(corpus))


def test_an_unreadable_index_fails_loudly(tmp_path: Path) -> None:
    with pytest.raises(PolicyIndexError, match="unreadable"):
        load_index(Settings(gate_policy_index=tmp_path / "absent.yaml"))


def test_invalid_yaml_fails_loudly(corpus: Path) -> None:
    (corpus / "index.yaml").write_text("by_change_type: [unclosed\n", encoding="utf-8")
    with pytest.raises(PolicyIndexError, match="not valid YAML"):
        load_index(_settings(corpus))


def test_a_malformed_index_shape_fails_loudly(corpus: Path) -> None:
    (corpus / "index.yaml").write_text("by_change_type:\n  code: not-a-list\n", encoding="utf-8")
    with pytest.raises(PolicyIndexError, match="malformed"):
        load_index(_settings(corpus))


def test_the_index_model_rejects_unknown_top_level_keys(corpus: Path) -> None:
    """`extra="forbid"` so a typo'd key is a startup failure, not a silently ignored section."""
    (corpus / "index.yaml").write_text(_INDEX_YAML + "keyword_override: {}\n", encoding="utf-8")
    with pytest.raises(PolicyIndexError, match="malformed"):
        load_index(_settings(corpus))


def test_the_index_model_covers_every_change_type_member() -> None:
    """Guards the parametrized table above from drifting as the enum grows."""
    index = PolicyIndex(by_change_type=dict.fromkeys(ChangeType, []))
    assert set(index.by_change_type) == set(ChangeType)


# ---- the user's own rules -------------------------------------------------------------------


def _own(corpus: Path, **files: str) -> Settings:
    folder = corpus / "own"
    folder.mkdir()
    for name, text in files.items():
        (folder / f"{name}.md").write_text(text, encoding="utf-8")
    return Settings(gate_policy_index=corpus / "index.yaml", gate_extra_policy_dir=folder)


def test_own_rules_follow_the_predefined_ones_whatever_the_change(corpus: Path) -> None:
    # A byte-order mark, as Windows editors write it, must not hide the first rule.
    settings = _own(corpus, a="\ufeff## PRIV-01 — A\n", b="# Title\n\n## ACC-1 — B\n## ACC-2 — C\n")
    validate_policy_index(settings)
    own = ["PRIV-01", "ACC-1", "ACC-2"]
    assert [c.policy_id for c in retrieve(_classification("docs"), settings)] == own
    code = [c.policy_id for c in retrieve(_classification("code"), settings)]
    assert code == ["SEC-01", "SEC-02", "LIC-01", *own]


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


def test_a_sub_heading_without_an_id_stays_part_of_its_rule(corpus: Path) -> None:
    settings = _own(corpus, a="## PRIV-01 — A\n\n### Examples\n\n# Notes\n\nText.\n")
    validate_policy_index(settings)
    (rule,) = retrieve(_classification("docs"), settings)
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
        with pytest.raises(PolicyIndexError, match="GATE_EXTRA_POLICY_DIR cannot be read"):
            validate_policy_index(settings)


def test_an_own_file_that_is_not_text_stops_the_start(corpus: Path) -> None:
    settings = _own(corpus)
    (corpus / "own" / "a.md").write_bytes(b"\xff\xfe\x00")
    with pytest.raises(PolicyIndexError, match="missing or unreadable"):
        validate_policy_index(settings)
