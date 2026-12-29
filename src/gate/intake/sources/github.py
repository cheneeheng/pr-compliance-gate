"""Live pull-request intake over GitHub's REST interface.

Failure containment follows the same principle as the investigator harness: **failure lands on a
human, never in a stack trace** — but *where* it lands depends on which side of the
request/background seam it happens on.

- ``resolve`` runs in the handler. A rejected token, a missing repo, a private repo the token
  cannot read, or a rate limit is an HTTP error *before* a thread is created. No half-started
  reviews.
- ``load`` runs in the background task. Rate limiting, a clone failure, or an oversized PR
  becomes an ``EscalationRecord``; the intake short-circuit routes it to the human gate, and the
  review sits there showing why — rather than a 500 nobody is waiting for.

Every request is a GET: the gate never changes anything on GitHub. The token is optional for a
public pull request, and it travels only in the ``Authorization`` header, never in a message.
"""

from __future__ import annotations

import asyncio
import random
import re
from typing import Any, Literal

import httpx

from gate.config import Settings, get_settings
from gate.errors import (
    GateError,
    InvalidPRRefError,
    SourceForbiddenError,
    SourceNotFoundError,
    SourceUnavailableError,
)
from gate.graph.state import EscalationRecord, PRRef
from gate.intake.sources.base import PRPayload
from gate.intake.workspace import WorkspaceError, materialize
from gate.logging import get_logger
from gate.telemetry.tracing import tracer

log = get_logger(__name__)

_API = "https://api.github.com"
_TIMEOUT_S = 30.0

# Strict, and deliberately so: no guessing at shorthand like `owner/repo#12`. The lookaheads refuse
# `.` and `..`, because both names become path segments of a request that carries the token.
_NAME = r"(?!\.{1,2}/)([A-Za-z0-9_.-]+)"
_PR_URL = re.compile(rf"https://github\.com/{_NAME}/{_NAME}/pull/([0-9]+)/?")
_URL_FORM = "expected https://github.com/{owner}/{repo}/pull/{number}"

# The GitHub files endpoint pages at 30 by default. A single unpaginated call silently reviews a
# subset of a large PR, and a compliance gate that misses files is worse than one that refuses.
_PAGE_SIZE = 100
_MAX_PAGES = 50  # hard stop; GATE_GH_MAX_FILES escalates long before this

_RETRY_ATTEMPTS = 3
_RETRY_BASE_S = 1.0


class RateLimitedError(SourceUnavailableError):
    """GitHub is rate limiting. Retried with backoff by ``load``, then escalated."""


class PRTooLargeError(GateError):
    """More than the gate, or GitHub itself, will serve whole. Always an escalation."""


def parse_pr_url(url: str) -> tuple[str, str, int]:
    match = _PR_URL.fullmatch(url.strip())
    if match is None:
        raise InvalidPRRefError(f"unrecognized pull-request URL {url!r}; {_URL_FORM}")
    return match.group(1), match.group(2), int(match.group(3))


def display_id(ref: PRRef) -> str:
    """`pr_id` for a live PR. A display and lookup key only — never a path component, so the
    `/` and `#` are safe here in a way they would not be for a fixture id."""
    return f"{ref.owner}/{ref.repo}#{ref.number}"


def _client(settings: Settings) -> httpx.AsyncClient:
    """One short-lived client per method, so nothing outlives the request that opened it."""
    # As bytes: a mistyped non-ASCII token is then GitHub's 401, not a UnicodeEncodeError.
    headers = {b"X-GitHub-Api-Version": b"2022-11-28", b"User-Agent": b"pr-compliance-gate"}
    if settings.gate_github_token:
        headers[b"Authorization"] = f"Bearer {settings.gate_github_token}".encode()
    # A renamed repository answers with a redirect. httpx drops the token when the host changes.
    return httpx.AsyncClient(
        base_url=_API, headers=headers, follow_redirects=True, timeout=_TIMEOUT_S
    )


def _is_rate_limited(response: httpx.Response) -> bool:
    """GitHub reports both of its rate limits as either a 429 or a 403."""
    return response.status_code == 429 or (
        response.status_code == 403
        and (
            response.headers.get("x-ratelimit-remaining") == "0"
            or "retry-after" in response.headers
            or "rate limit" in response.text.lower()
        )
    )


def _raise_for_status(what: str, response: httpx.Response, has_token: bool) -> None:
    """Map a GitHub refusal onto the gate's exception vocabulary, naming what to fix."""
    if response.is_success:
        return
    status = response.status_code
    if _is_rate_limited(response):
        hint = "" if has_token else ", or set GATE_GITHUB_TOKEN for a higher limit"
        raise RateLimitedError(f"GitHub rate limit reached: try again later{hint}")
    if status == 401:
        raise SourceForbiddenError(
            "GitHub rejected GATE_GITHUB_TOKEN: it is mistyped, expired or revoked"
        )
    if status == 403:
        raise SourceForbiddenError(
            "GitHub refused access to this pull request: GATE_GITHUB_TOKEN needs contents:read and "
            f"pull_requests:read on the repository. GitHub said: {response.text[:300]}"
        )
    if status == 404:
        # GitHub answers 404, not 403, for a private repository the caller cannot read.
        hint = (
            "GATE_GITHUB_TOKEN cannot read it"
            if has_token
            else "it is private and GATE_GITHUB_TOKEN is not set"
        )
        raise SourceNotFoundError(f"pull request or repository not found, or {hint}")
    if status == 406:
        raise PRTooLargeError(f"GitHub will not serve a diff this large: {response.text[:300]}")
    raise SourceUnavailableError(f"GitHub answered {status} when asked for the {what}")


async def _get(
    client: httpx.AsyncClient,
    what: str,
    path: str,
    *,
    accept: str = "application/vnd.github+json",
    params: dict[str, int] | None = None,
) -> httpx.Response:
    """One GET, traced, with every failure raised as a ``GateError``."""
    with tracer().start_as_current_span(
        f"gate.github.{what}", attributes={"gate.pr.source": "github"}
    ):
        try:
            response = await client.get(path, params=params, headers={"Accept": accept})
        except httpx.HTTPError as exc:
            # The type only, and `from None`: httpx quotes a malformed header value, which is the
            # token, and the span records the text of a chained exception.
            raise SourceUnavailableError(
                f"could not reach GitHub for the {what}: {type(exc).__name__}"
            ) from None
        _raise_for_status(what, response, "authorization" in client.headers)
        return response


async def _get_with_retry(
    client: httpx.AsyncClient, what: str, path: str, **kwargs: Any
) -> httpx.Response:
    """Bounded exponential backoff with jitter on a rate limit, then give up.

    A thread already exists by the time this runs, so the final failure is an escalation the
    reviewer sees — not a 500 nobody is waiting on.
    """
    for attempt in range(_RETRY_ATTEMPTS - 1):
        try:
            return await _get(client, what, path, **kwargs)
        except RateLimitedError:
            delay = _RETRY_BASE_S * (2**attempt) * (1 + random.random())  # noqa: S311 — jitter
            log.info("github_rate_limited", request=what, attempt=attempt + 1, sleep_s=delay)
            await asyncio.sleep(delay)
    # The last attempt is outside the loop so its RateLimitedError simply propagates — no
    # unreachable `raise` at the end of the function to satisfy a type checker.
    return await _get(client, what, path, **kwargs)


def _pull_path(owner: str, repo: str, number: int) -> str:
    return f"/repos/{owner}/{repo}/pulls/{number}"


async def _all_changed_files(client: httpx.AsyncClient, ref: PRRef) -> list[str]:
    """Every changed path, following pagination until a short page comes back."""
    paths: list[str] = []
    for page in range(1, _MAX_PAGES + 1):
        response = await _get_with_retry(
            client,
            "files",
            f"{_pull_path(ref.owner, ref.repo, ref.number)}/files",
            params={"page": page, "per_page": _PAGE_SIZE},
        )
        batch = response.json()
        paths.extend(str(item["filename"]) for item in batch)
        if len(batch) < _PAGE_SIZE:
            break
    return paths


def _ref_from(data: dict[str, Any], owner: str, repo: str, number: int) -> PRRef:
    return PRRef(
        owner=owner,
        repo=repo,
        number=number,
        head_sha=data["head"]["sha"],
        base_sha=data["base"]["sha"],
        html_url=data["html_url"],
        title=data["title"],
    )


async def _files_and_diff(
    client: httpx.AsyncClient, ref: PRRef, max_files: int
) -> tuple[list[str], str]:
    files = await _all_changed_files(client, ref)
    if len(files) > max_files:
        raise PRTooLargeError(f"{len(files)} changed files exceeds GATE_GH_MAX_FILES={max_files}")
    diff = await _get_with_retry(
        client,
        "diff",
        _pull_path(ref.owner, ref.repo, ref.number),
        accept="application/vnd.github.diff",
    )
    return files, diff.text


async def _load_one_commit(
    client: httpx.AsyncClient, ref: PRRef, max_files: int
) -> tuple[PRRef, list[str], str]:
    """The files and the diff, with the commit they belong to.

    GitHub serves both for the newest commit only, so a push in between would mix two commits. The
    commit is looked up again afterwards, and one push is forgiven.
    """
    for _ in range(2):
        files, diff = await _files_and_diff(client, ref, max_files)
        path = _pull_path(ref.owner, ref.repo, ref.number)
        data = (await _get_with_retry(client, "pull", path)).json()
        now = _ref_from(data, ref.owner, ref.repo, ref.number)
        if now.head_sha == ref.head_sha:
            return ref, files, diff
        log.info("github_head_moved", pr_id=display_id(ref), head_sha=now.head_sha)
        ref = now
    raise SourceUnavailableError(
        "the pull request got new commits twice while it was loading. Start the review again"
    )


class GitHubSource:
    source_name: Literal["fixture", "github"] = "github"

    async def resolve(self, ref_input: str) -> PRRef:
        """Parse the URL, then make the single metadata round trip that proves the repo exists
        and the token can see it. Bounded — one call, no retry, no clone — which is what makes a
        bad URL a 422 and an unreadable repo a 404 *before* a review row exists."""
        owner, repo, number = parse_pr_url(ref_input)
        async with _client(get_settings()) as client:
            data = (await _get(client, "pull", _pull_path(owner, repo, number))).json()
        return _ref_from(data, owner, repo, number)

    async def load(self, ref_input: str, ref: PRRef | None) -> PRPayload:
        settings = get_settings()
        resolved = ref if ref is not None else await self.resolve(ref_input)
        pr_id = display_id(resolved)
        try:
            async with _client(settings) as client:
                resolved, files, diff = await _load_one_commit(
                    client, resolved, settings.gate_gh_max_files
                )
            workspace = await materialize(
                f"https://github.com/{resolved.owner}/{resolved.repo}.git",
                resolved.head_sha,
                settings,
            )
        except PRTooLargeError as exc:
            return _escalate(resolved, pr_id, "pr_too_large", str(exc))
        except (WorkspaceError, GateError, OSError) as exc:
            return _escalate(resolved, pr_id, "source_unavailable", str(exc))

        return PRPayload(
            ref=resolved,
            pr_id=pr_id,
            title=resolved.title,
            # Whole, never cut here: a cut the graph cannot see is a change nobody reviewed.
            diff=diff,
            files_changed=files,
            workspace_path=str(workspace),
        )


def _escalate(ref: PRRef, pr_id: str, reason: str, detail: str) -> PRPayload:
    log.info("github_load_failed", pr_id=pr_id, reason=reason, error=detail)
    return PRPayload(
        ref=ref,
        pr_id=pr_id,
        title=ref.title,
        escalation=EscalationRecord(reason=reason, detail=detail),
    )
