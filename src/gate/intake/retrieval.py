"""Deterministic policy retrieval.

Retrieval is a config-driven file lookup, not a similarity search: ``index.yaml`` maps each
``ChangeType`` to the policy documents that govern it, and those documents are split on their
``##`` headings into citable chunks. Retrieval still runs *after* classification (the cheap gate
never sees policy text) — it needs the ``change_type`` to key on.

Why no embeddings: RAG earns its place when, after metadata narrowing, the candidate set still
exceeds what fits in context, or when disambiguation within a category is genuinely semantic
rather than categorical. Neither holds at a three-document corpus where ``change_type`` is
already a closed enum. Revisit embedding-based retrieval when a single ``change_type`` maps to
more policy text than fits comfortably alongside the diff, or when policies within one category
overlap enough that only semantic similarity separates them. Raw policy count is not the
trigger.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from gate.config import Settings, get_settings
from gate.errors import PolicyIndexError
from gate.graph.state import ChangeType, Classification, PolicyChunk
from gate.logging import get_logger
from gate.paths import POLICIES_DIR, POLICY_INDEX

log = get_logger(__name__)

# Leading token of a policy heading, e.g. "SEC-01" in "SEC-01 — No new network egress". The
# lookahead refuses a longer token instead of cutting it, so "SEC-01.2" is never read as "SEC-01".
_POLICY_ID = re.compile(r"([A-Z][A-Z0-9]+(?:-[A-Z0-9]+)*-[0-9]+)(?![\w-]|\.\w)")
_ID_FORM = (
    "capital letters and digits in parts joined by '-', the last part a number, "
    "for example SEC-4, SOC2-01 or GDPR-ART-05"
)

# Split on `##` only. What stands before the first one is the document title and preamble.
# less-code: a `##` line inside a code block also counts as a heading. It then fails the start for
# having no id, so nothing is lost in silence. Parse the Markdown if rules need such examples.
_HEADING = re.compile(r"^ {0,3}##(?!#)", re.MULTILINE)
_OTHER_HEADING = re.compile(r"^ {0,3}(?:#|#{3,})(?!#)[ \t]*(.*)$", re.MULTILINE)

# Whole-token, case-folded matching for keyword overrides. `touched_areas` entries are short noun
# phrases, so `auth` must match "auth module" but not "author metadata"; substring matching would
# be quieter to write and would pull security.md into a docs change about authorship.
_TOKEN = re.compile(r"[a-z0-9]+")


class PolicyIndex(BaseModel):
    """Parsed ``index.yaml``. ``extra="forbid"`` so a typo'd top-level key fails loudly."""

    model_config = ConfigDict(extra="forbid")

    by_change_type: dict[ChangeType, list[str]]
    keyword_overrides: dict[str, list[str]] = Field(default_factory=dict)


def index_path(settings: Settings) -> Path:
    """The policy index to read.

    Defaults to the asset-resolved copy (bundled wheel first, repo root otherwise); a configured
    ``GATE_POLICY_INDEX`` overrides that resolved default rather than replacing the resolution.
    """
    return settings.gate_policy_index or POLICY_INDEX


def load_index(settings: Settings | None = None) -> PolicyIndex:
    """Read and validate the shape of ``index.yaml``. Raises ``PolicyIndexError``."""
    settings = settings or get_settings()
    path = index_path(settings)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise PolicyIndexError(f"policy index unreadable at {path}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise PolicyIndexError(f"policy index at {path} is not valid YAML: {exc}") from exc
    try:
        return PolicyIndex.model_validate(raw)
    except ValidationError as exc:
        raise PolicyIndexError(f"policy index at {path} is malformed: {exc}") from exc


def _chunks_for(path: Path) -> list[PolicyChunk]:
    """Split one policy document into citable chunks, one per ``##`` heading."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise PolicyIndexError(f"policy file '{path}' is missing or unreadable: {exc}") from exc
    chunks: list[PolicyChunk] = []
    # At another level the rule would vanish into the text of the rule above it.
    for title in _OTHER_HEADING.findall(text):
        if _POLICY_ID.match(title):
            raise PolicyIndexError(
                f"heading {title!r} in {path} is not read as a rule. Start it with '## '"
            )
    for section in _HEADING.split(text)[1:]:
        heading, _, body = section.strip().partition("\n")
        match = _POLICY_ID.match(heading)
        if match is None:
            # Specialists cite policy_id; an unlabelled chunk breaks that contract silently.
            raise PolicyIndexError(
                f"heading {heading!r} in {path} has no policy id. Start it with an id: {_ID_FORM}"
            )
        chunks.append(
            PolicyChunk(
                text=f"{heading}\n{body.strip()}".strip(),
                policy_id=match.group(1),
                source_file=path.name,
            )
        )
    return chunks


def _extra_chunks(settings: Settings) -> list[PolicyChunk]:
    """The user's own rules: every ``*.md`` file directly in ``GATE_EXTRA_POLICY_DIR``."""
    folder = settings.gate_extra_policy_dir
    if folder is None:
        return []
    try:
        files = sorted(p for p in folder.iterdir() if p.suffix.lower() == ".md")
    except OSError as exc:
        raise PolicyIndexError(f"GATE_EXTRA_POLICY_DIR cannot be read: {exc}") from exc
    if not files:
        raise PolicyIndexError(f"GATE_EXTRA_POLICY_DIR holds no rule: no *.md file in '{folder}'")
    chunks: list[PolicyChunk] = []
    for path in files:
        found = _chunks_for(path)
        if not found:
            raise PolicyIndexError(
                f"{path} holds no rule. A rule starts with a line such as '## PRIV-01 — Title'"
            )
        chunks.extend(found)
    return chunks


def _matched_keywords(index: PolicyIndex, touched_areas: list[str]) -> list[str]:
    tokens = {t for area in touched_areas for t in _TOKEN.findall(area.casefold())}
    return [kw for kw in index.keyword_overrides if kw.casefold() in tokens]


def resolve_files(index: PolicyIndex, classification: Classification) -> list[str]:
    """The policy files governing this change: the change_type set, plus keyword overrides.

    Deduplicated with declaration order preserved — that order is what specialists read.
    """
    files = list(index.by_change_type[classification.change_type])
    for keyword in _matched_keywords(index, classification.touched_areas):
        files.extend(index.keyword_overrides[keyword])
    return list(dict.fromkeys(files))


def retrieve(classification: Classification, settings: Settings | None = None) -> list[PolicyChunk]:
    """Return every policy chunk governing the classified change, in file-then-document order.

    The user's own rules follow the predefined ones and do not depend on the classification.
    """
    settings = settings or get_settings()
    index = load_index(settings)
    chunks: list[PolicyChunk] = []
    for source_file in resolve_files(index, classification):
        chunks.extend(_chunks_for(POLICIES_DIR / source_file))
    return chunks + _extra_chunks(settings)


def validate_policy_index(settings: Settings | None = None) -> None:
    """Fail the process at startup rather than a review mid-run.

    Asserts every ``ChangeType`` member is mapped, every file named in the index exists, the
    user's own folder holds rules, and every rule has an id that no other rule has.
    """
    settings = settings or get_settings()
    index = load_index(settings)
    missing = [c.value for c in ChangeType if c not in index.by_change_type]
    if missing:
        raise PolicyIndexError(
            f"policy index has no entry for change_type(s): {', '.join(missing)}"
        )
    named = {f for files in index.by_change_type.values() for f in files}
    named |= {f for files in index.keyword_overrides.values() for f in files}
    chunks = [chunk for name in sorted(named) for chunk in _chunks_for(POLICIES_DIR / name)]
    seen: dict[str, str] = {}
    for chunk in chunks + _extra_chunks(settings):
        if chunk.policy_id in seen:
            raise PolicyIndexError(
                f"rule id {chunk.policy_id} is used twice, in {seen[chunk.policy_id]} and in "
                f"{chunk.source_file}. Give one of them another id"
            )
        seen[chunk.policy_id] = chunk.source_file
    log.info("policies_loaded", ids=list(seen))
    # Here and not in `_extra_chunks`, which runs again for every review.
    if settings.gate_extra_policy_dir is not None:
        for path in sorted(settings.gate_extra_policy_dir.iterdir()):
            if path.suffix.lower() != ".md":
                log.warning("own_rules_not_read", path=str(path), reason="not a *.md file")
