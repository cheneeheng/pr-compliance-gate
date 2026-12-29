"""Live GitHub intake against a stubbed HTTP transport.

Explicitly a **stub suite, not record/replay**: `tests/fixtures/github/` holds payloads captured
once by hand. Only httpx's network transport is replaced, so the real client, its headers and its
redirects are what run. No network in the default run — `tests/system/eval_github_intake.py` is
the check that GitHub still answers the way these payloads say.
"""

from __future__ import annotations

import json
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from gate.config import Settings
from gate.errors import (
    InvalidPRRefError,
    SourceForbiddenError,
    SourceNotFoundError,
    SourceUnavailableError,
)
from gate.graph.state import PRRef
from gate.intake.sources import github
from gate.intake.sources.github import GitHubSource, display_id, parse_pr_url
from gate.intake.workspace import WorkspaceError

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "github"
_PR = json.loads((_FIXTURES / "pull_request.json").read_text(encoding="utf-8"))
_FILE_PAGES = json.loads((_FIXTURES / "pull_request_files_pages.json").read_text(encoding="utf-8"))
_DIFF = (_FIXTURES / "pull_request_diff.patch").read_text(encoding="utf-8")
_URL = "https://github.com/acme/widgets/pull/42"
_PULL = "/repos/acme/widgets/pulls/42"
_HEAD_SHA = _PR["head"]["sha"]
_TOKEN = "ghp_canary"

Handler = Callable[[httpx.Request], httpx.Response]


def _github(request: httpx.Request) -> httpx.Response:
    """GitHub as it answers when everything is fine."""
    if request.url.path == f"{_PULL}/files":
        page = int(request.url.params["page"])
        return httpx.Response(200, json=_FILE_PAGES[page - 1] if page <= len(_FILE_PAGES) else [])
    if request.url.path != _PULL:
        return httpx.Response(404, json={"message": "Not Found"})
    if request.headers["accept"] == "application/vnd.github.diff":
        return httpx.Response(200, text=_DIFF)
    return httpx.Response(200, json=_PR)


def _install(monkeypatch: pytest.MonkeyPatch, handler: Handler) -> list[httpx.Request]:
    """Answer every request with ``handler`` and return the list it records them in."""
    seen: list[httpx.Request] = []

    async def _handle(_self: object, request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _handle)
    return seen


def _use(monkeypatch: pytest.MonkeyPatch, **settings: object) -> None:
    monkeypatch.setattr(github, "get_settings", lambda: Settings(**settings))


@pytest.fixture(autouse=True)
def token(monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, gate_github_token=_TOKEN)


@pytest.fixture
def requests(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    return _install(monkeypatch, _github)


@pytest.fixture(autouse=True)
def slept(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """No test waits out a real backoff."""
    delays: list[float] = []

    async def _sleep(seconds: float) -> None:
        delays.append(seconds)

    monkeypatch.setattr(github.asyncio, "sleep", _sleep)
    return delays


@pytest.fixture(autouse=True)
def no_clone(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The clone itself is exercised against a local bare repo in test_workspace.py."""

    async def _materialize(_url: str, head_sha: str, _settings: Settings) -> Path:
        return tmp_path / head_sha

    monkeypatch.setattr(github, "materialize", _materialize)


# ---- URL parsing ------------------------------------------------------------------------------


def test_a_well_formed_pull_request_url_parses() -> None:
    assert parse_pr_url(_URL) == ("acme", "widgets", 42)
    assert parse_pr_url(_URL + "/") == ("acme", "widgets", 42)


@pytest.mark.parametrize(
    "bad",
    [
        "acme/widgets#42",  # no guessing at shorthand
        "https://github.com/acme/widgets/pulls/42",
        "https://github.com/acme/widgets/pull/",
        "https://gitlab.com/acme/widgets/pull/42",
        "http://github.com/acme/widgets/pull/42",  # scheme must be https
        "https://github.com/acme/widgets/pull/42/files",
        "https://github.com/../widgets/pull/42",  # would become a segment of an API path
        "https://github.com/acme/../pull/42",
    ],
)
def test_malformed_references_are_a_422_with_the_expected_form(bad: str) -> None:
    with pytest.raises(InvalidPRRefError, match="expected https://github.com"):
        parse_pr_url(bad)


def test_the_live_pr_id_is_a_display_key_not_a_path() -> None:
    ref = PRRef(owner="acme", repo="widgets", number=42, head_sha=_HEAD_SHA)
    assert display_id(ref) == "acme/widgets#42"


# ---- resolve: the synchronous preflight ---------------------------------------------------------


async def test_resolve_makes_one_round_trip_and_returns_the_ref(
    requests: list[httpx.Request],
) -> None:
    ref = await GitHubSource().resolve(_URL)

    assert [str(r.url) for r in requests] == [f"https://api.github.com{_PULL}"]
    assert requests[0].headers["authorization"] == f"Bearer {_TOKEN}"
    assert (ref.owner, ref.repo, ref.number) == ("acme", "widgets", 42)
    assert ref.head_sha == _HEAD_SHA
    assert ref.title == _PR["title"]


async def test_a_public_pull_request_needs_no_token(
    requests: list[httpx.Request], monkeypatch: pytest.MonkeyPatch
) -> None:
    _use(monkeypatch, gate_github_token="  ")  # blank in `.env` is unset, not an empty bearer

    await GitHubSource().resolve(_URL)

    assert "authorization" not in requests[0].headers


async def test_a_renamed_repository_is_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    def _renamed(request: httpx.Request) -> httpx.Response:
        if request.url.path == _PULL:
            return httpx.Response(301, headers={"location": "/repositories/7/pulls/42"})
        return httpx.Response(200, json=_PR)

    _install(monkeypatch, _renamed)
    assert (await GitHubSource().resolve(_URL)).head_sha == _HEAD_SHA


@pytest.mark.parametrize(
    ("response", "token", "error", "message"),
    [
        (httpx.Response(404), "", SourceNotFoundError, "GATE_GITHUB_TOKEN is not set"),
        (httpx.Response(404), _TOKEN, SourceNotFoundError, "GATE_GITHUB_TOKEN cannot read it"),
        (httpx.Response(401), _TOKEN, SourceForbiddenError, "mistyped, expired or revoked"),
        (
            httpx.Response(403, json={"message": "Resource not accessible by access token"}),
            _TOKEN,
            SourceForbiddenError,
            "Resource not accessible",
        ),
        (httpx.Response(502), _TOKEN, SourceUnavailableError, "GitHub answered 502"),
        (httpx.Response(429), _TOKEN, SourceUnavailableError, "rate limit reached: try again"),
        (
            httpx.Response(403, headers={"x-ratelimit-remaining": "0"}),
            "",
            SourceUnavailableError,
            "set GATE_GITHUB_TOKEN for a higher limit",
        ),
        (
            httpx.Response(403, headers={"retry-after": "60"}),
            _TOKEN,
            SourceUnavailableError,
            "rate limit",
        ),
        (
            httpx.Response(403, text="You have exceeded a secondary rate limit"),
            _TOKEN,
            SourceUnavailableError,
            "rate limit",
        ),
    ],
)
async def test_a_refusal_names_its_cause_before_a_thread_exists(
    monkeypatch: pytest.MonkeyPatch,
    response: httpx.Response,
    token: str,
    error: type[Exception],
    message: str,
) -> None:
    _use(monkeypatch, gate_github_token=token)
    _install(monkeypatch, lambda _request: response)

    with pytest.raises(error, match=message):
        await GitHubSource().resolve(_URL)


async def test_an_unreachable_github_never_quotes_the_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """httpx quotes a malformed header value in its message, and a span records the whole
    traceback, so neither the error nor its chain may carry it."""

    def _fail(_request: httpx.Request) -> httpx.Response:
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {_TOKEN}'")

    _install(monkeypatch, _fail)

    with pytest.raises(SourceUnavailableError, match="LocalProtocolError") as excinfo:
        await GitHubSource().resolve(_URL)
    assert _TOKEN not in "".join(traceback.format_exception(excinfo.value))


# ---- load: the background half ------------------------------------------------------------------


def _ref() -> PRRef:
    return PRRef(owner="acme", repo="widgets", number=42, head_sha=_HEAD_SHA, title="t")


def _pages(requests: list[httpx.Request]) -> list[str]:
    return [r.url.params["page"] for r in requests if r.url.path.endswith("/files")]


async def test_load_follows_pagination_to_the_end_of_the_file_list(
    requests: list[httpx.Request],
) -> None:
    """A single unpaginated call silently reviews a subset of a large PR, and a compliance gate
    that misses files is worse than one that refuses."""
    payload = await GitHubSource().load(_URL, _ref())

    assert _pages(requests) == ["1", "2", "3"]  # stopped on the short third page
    assert len(payload.files_changed) == 212
    assert payload.escalation is None
    assert payload.workspace_path is not None
    assert payload.pr_id == "acme/widgets#42"
    assert {r.method for r in requests} == {"GET"}  # the gate never writes to GitHub


async def test_pagination_stops_at_the_hard_page_cap(
    requests: list[httpx.Request], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A backstop below GATE_GH_MAX_FILES: a server that never returns a short page must not
    loop forever."""
    monkeypatch.setattr(github, "_MAX_PAGES", 2)

    payload = await GitHubSource().load(_URL, _ref())

    assert _pages(requests) == ["1", "2"]
    assert len(payload.files_changed) == 200


async def test_load_resolves_the_ref_itself_when_it_was_not_given_one(
    requests: list[httpx.Request],
) -> None:
    payload = await GitHubSource().load(_URL, None)
    assert payload.ref is not None and payload.ref.head_sha == _HEAD_SHA


async def test_too_many_changed_files_escalates_rather_than_reviewing_a_subset(
    requests: list[httpx.Request], monkeypatch: pytest.MonkeyPatch
) -> None:
    _use(monkeypatch, gate_gh_max_files=211)  # one fewer than the pull request changes

    payload = await GitHubSource().load(_URL, _ref())

    assert payload.escalation is not None
    assert payload.escalation.reason == "pr_too_large"
    assert payload.diff == ""  # no diff fetched: the outcome is already decided


async def test_a_diff_github_will_not_serve_whole_is_too_large(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _too_large(request: httpx.Request) -> httpx.Response:
        if request.headers["accept"] == "application/vnd.github.diff":
            return httpx.Response(406, json={"message": "exceeded the maximum number of lines"})
        return _github(request)

    _install(monkeypatch, _too_large)

    payload = await GitHubSource().load(_URL, _ref())

    assert payload.escalation is not None
    assert payload.escalation.reason == "pr_too_large"
    assert "maximum number of lines" in payload.escalation.detail


async def test_rate_limiting_backs_off_then_escalates(
    monkeypatch: pytest.MonkeyPatch, slept: list[float]
) -> None:
    """The thread already exists by now, so the final failure is an escalation the reviewer sees
    — not a 500 nobody is waiting on."""
    _install(monkeypatch, lambda _request: httpx.Response(429))

    payload = await GitHubSource().load(_URL, _ref())

    assert len(slept) == github._RETRY_ATTEMPTS - 1  # tried, then gave up
    assert slept[1] > slept[0]  # exponential, jittered
    assert payload.escalation is not None
    assert payload.escalation.reason == "source_unavailable"
    assert "rate limit" in payload.escalation.detail


async def test_a_transient_rate_limit_is_retried_and_then_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refusals = [httpx.Response(429)]
    _install(monkeypatch, lambda request: refusals.pop() if refusals else _github(request))

    payload = await GitHubSource().load(_URL, _ref())

    assert payload.escalation is None and len(payload.files_changed) == 212


async def test_a_clone_failure_escalates_rather_than_raising(
    requests: list[httpx.Request], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _boom(_url: str, _sha: str, _settings: Settings) -> Path:
        raise WorkspaceError("git clone failed: repository not found")

    monkeypatch.setattr(github, "materialize", _boom)

    payload = await GitHubSource().load(_URL, _ref())

    assert payload.escalation is not None
    assert payload.escalation.reason == "source_unavailable"
    assert "git clone failed" in payload.escalation.detail


@pytest.mark.parametrize("pushes", [0, 1, 2])
async def test_a_push_while_it_loads_never_mixes_two_commits(
    monkeypatch: pytest.MonkeyPatch, pushes: int
) -> None:
    """The diff is of the newest commit, the files on disk are of the commit that was looked up."""
    diffs = 0

    def _pushed(request: httpx.Request) -> httpx.Response:
        nonlocal diffs
        if request.url.path == f"{_PULL}/files":
            return httpx.Response(200, json=[{"filename": f"{diffs}.py"}])
        if request.headers["accept"] == "application/vnd.github.diff":
            diffs += 1
            return httpx.Response(200, text=f"diff {diffs}")
        sha = _HEAD_SHA if (heads := min(diffs, pushes)) == 0 else str(heads) * 40
        return httpx.Response(200, json={**_PR, "head": {"sha": sha}})

    _install(monkeypatch, _pushed)

    payload = await GitHubSource().load(_URL, _ref())

    if pushes == 2:
        assert payload.escalation is not None and payload.diff == ""
        assert payload.escalation.reason == "source_unavailable"
        assert "new commits twice" in payload.escalation.detail
        return
    head = "1" * 40 if pushes else _HEAD_SHA
    assert payload.escalation is None and payload.ref is not None
    assert payload.ref.head_sha == head
    assert payload.workspace_path is not None and payload.workspace_path.endswith(head)
    assert (payload.diff, payload.files_changed) == (f"diff {pushes + 1}", [f"{pushes}.py"])


async def test_the_diff_leaves_intake_whole(
    requests: list[httpx.Request], monkeypatch: pytest.MonkeyPatch
) -> None:
    """GATE_MAX_DIFF_CHARS bounds a prompt, not the intake: a cut made here is one the graph
    cannot notice."""
    _use(monkeypatch, gate_max_diff_chars=60)

    payload = await GitHubSource().load(_URL, _ref())

    assert payload.diff == _DIFF


@pytest.mark.parametrize("score", [10, 80])
@pytest.mark.parametrize("oversized", [True, False])
async def test_a_pull_request_with_a_diff_over_the_limit_waits_for_a_person(
    monkeypatch: pytest.MonkeyPatch, pipeline: Any, score: int, oversized: bool
) -> None:
    """From GitHub's answer to the verdict, also at a score that approves on its own."""
    lines = 5000 if oversized else 5
    diff = (
        "diff --git a/small.py b/small.py\n+x\ndiff --git a/big.py b/big.py\n" + "+line\n" * lines
    )

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == f"{_PULL}/files":
            names = ["small.py", "big.py"] if request.url.params["page"] == "1" else []
            return httpx.Response(200, json=[{"filename": name} for name in names])
        if request.headers["accept"] == "application/vnd.github.diff":
            return httpx.Response(200, text=diff)
        return httpx.Response(200, json=_PR)

    _install(monkeypatch, _handler)
    pipeline.score = score
    payload = await GitHubSource().load(_URL, _ref())
    values = await pipeline.run(
        source="github",
        pr_ref=payload.ref,
        diff=payload.diff,
        files_changed=payload.files_changed,
        workspace_path=payload.workspace_path,
        escalation=payload.escalation,
    )

    assert values["waits"] is oversized
    assert (values.get("verdict") is None) is oversized
    if oversized:
        assert values["escalation"].reason == "diff_truncated"
        assert "cut or missing: big.py" in values["escalation"].detail
