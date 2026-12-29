"""Deterministic policy retrieval.

Every review is checked against every rule, so retrieval reads all of them: the predefined files
that ``index.yaml`` lists, then the user's own folder. Each file is split on its ``##`` headings
into one citable chunk per rule.

Why no selection by the kind of change, and no embeddings: a rule that is left out looks the same as
a rule that passed. Revisit this only when all rules together no longer fit alongside the diff.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from gate.config import Settings, get_settings
from gate.errors import PolicyIndexError
from gate.graph.state import PolicyChunk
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
# A line that stands where a heading would: bold as a whole, bold up to a dash or a colon, an id in
# bold before any text, or underlined. Plain text and list items are left out, because they often
# only name a rule.
_LIKE_A_HEADING = re.compile(
    r"^ {0,3}(?:(\*\*|__)(?P<bold>.+?)(?::\1|\1[ \t]*(?:$|[-–—:]))"
    r"|(?:\*\*|__)(?P<id>[A-Z][A-Z0-9-]*[0-9])(?:\*\*|__)[ \t]+\S"
    r"|(?P<underlined>\S.*)\n {0,3}(?:=+|-+)[ \t]*$)",
    re.MULTILINE,
)

_OWN_FOLDER = "the folder with your own rules (--rules or GATE_EXTRA_POLICY_DIR)"


class PolicyIndex(BaseModel):
    """Parsed ``index.yaml``. ``extra="forbid"`` so a typo'd top-level key fails loudly."""

    model_config = ConfigDict(extra="forbid")

    files: list[str] = Field(min_length=1)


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


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise PolicyIndexError(f"policy file '{path}' is missing or unreadable: {exc}") from exc


def _policy_id(title: str) -> str | None:
    """The id that ``title`` starts with, also when the title or the id is in bold."""
    match = _POLICY_ID.match(title.replace("*", "").replace("__", ""))
    return match.group(1) if match else None


def _chunks_for(path: Path, text: str) -> list[PolicyChunk]:
    """Split one policy document into citable chunks, one per ``##`` heading, at least one."""
    chunks: list[PolicyChunk] = []
    # At another level the rule would vanish into the text of the rule above it.
    for title in _OTHER_HEADING.findall(text):
        if _policy_id(title):
            raise PolicyIndexError(
                f"heading {title!r} in {path} is not read as a rule. Start it with '## '"
            )
    for section in _HEADING.split(text)[1:]:
        heading, _, body = section.strip().partition("\n")
        policy_id = _policy_id(heading)
        if policy_id is None:
            # Specialists cite policy_id; an unlabelled chunk breaks that contract silently.
            raise PolicyIndexError(
                f"heading {heading!r} in {path} has no policy id. Start it with an id: {_ID_FORM}"
            )
        chunks.append(
            PolicyChunk(
                text=f"{heading}\n{body.strip()}".strip(),
                policy_id=policy_id,
                source_file=path.name,
            )
        )
    if not chunks:
        raise PolicyIndexError(
            f"{path} holds no rule. A rule starts with a line such as '## PRIV-01 — Title'"
        )
    return chunks


def _refuse_lost_rules(path: Path, text: str, held: Collection[str]) -> None:
    """Refuse a rule that is not written as a heading, because it vanishes into the text around it.

    An id that the gate holds is no lost rule: the text then only names that rule.
    """
    for match in _LIKE_A_HEADING.finditer(text):
        title = match["bold"] or match["id"] or match["underlined"]
        policy_id = _policy_id(title)
        if policy_id and policy_id not in held:
            raise PolicyIndexError(
                f"{title!r} in {path} looks like a rule but is no heading, so it would not be "
                "checked. Start the line with '## ', or write it as plain text if it is no rule"
            )


def _extra_files(settings: Settings) -> list[Path]:
    """The user's own rules: every ``*.md`` file directly in ``GATE_EXTRA_POLICY_DIR``."""
    folder = settings.gate_extra_policy_dir
    if folder is None:
        return []
    try:
        files = sorted(p for p in folder.iterdir() if p.suffix.lower() == ".md")
    except OSError as exc:
        raise PolicyIndexError(f"{_OWN_FOLDER} cannot be read: {exc}") from exc
    if not files:
        raise PolicyIndexError(f"{_OWN_FOLDER} holds no rule: no *.md file in '{folder}'")
    return files


def retrieve(settings: Settings | None = None) -> list[PolicyChunk]:
    """Return every rule the gate holds, the predefined ones first, each with an id of its own."""
    settings = settings or get_settings()
    paths = [POLICIES_DIR / name for name in load_index(settings).files] + _extra_files(settings)
    texts = [(path, _read(path)) for path in paths]
    chunks = [chunk for path, text in texts for chunk in _chunks_for(path, text)]
    seen: dict[str, str] = {}
    for chunk in chunks:
        if chunk.policy_id in seen:
            raise PolicyIndexError(
                f"rule id {chunk.policy_id} is used twice, in {seen[chunk.policy_id]} and in "
                f"{chunk.source_file}. Give one of them another id"
            )
        seen[chunk.policy_id] = chunk.source_file
    for path, text in texts:
        _refuse_lost_rules(path, text, seen)
    return chunks


def validate_policy_index(settings: Settings | None = None) -> None:
    """Fail the process at startup, not a review mid-run, for anything ``retrieve`` refuses."""
    settings = settings or get_settings()
    log.info("policies_loaded", ids=[chunk.policy_id for chunk in retrieve(settings)])
    # Here and not in `_extra_files`, which runs again for every review.
    if settings.gate_extra_policy_dir is not None:
        for path in sorted(settings.gate_extra_policy_dir.iterdir()):
            if path.suffix.lower() != ".md":
                log.warning("own_rules_not_read", path=str(path), reason="not a *.md file")
