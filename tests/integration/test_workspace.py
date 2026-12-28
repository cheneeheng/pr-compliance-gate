"""Workspace materialization (ITER_03_v2 §04).

The clone is exercised against a **local bare repo created in a fixture**, so the default suite
still makes no network call while the real ``git`` argv is what runs. CI needs ``git`` on the
runner for this file.
"""

from __future__ import annotations

import asyncio
import base64
import os
import subprocess
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from gate.config import Settings
from gate.intake import workspace as workspace_mod
from gate.intake.workspace import WorkspaceError, evict_lru, materialize


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def _head(work: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=work, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def origin(tmp_path: Path) -> tuple[str, str]:
    """A real local repository with one commit. Returns (clone_url, head_sha)."""
    work = tmp_path / "origin"
    work.mkdir()
    _git("init", "--initial-branch=main", cwd=work)
    _git("config", "user.email", "t@example.com", cwd=work)
    _git("config", "user.name", "Test", cwd=work)
    (work / "app.py").write_text("print('hi')\n", encoding="utf-8")
    _git("add", "app.py", cwd=work)
    _git("commit", "-m", "initial", cwd=work)
    return work.as_uri(), _head(work)


def _settings(tmp_path: Path, **kw: object) -> Settings:
    return Settings(gate_workspace_dir=tmp_path / "workspaces", **kw)


async def test_a_workspace_is_checked_out_at_the_head_sha(
    origin: tuple[str, str], tmp_path: Path
) -> None:
    url, head = origin
    settings = _settings(tmp_path)

    path = await materialize(url, head, settings)

    assert path.name == head  # the directory name is the SHA, never a branch or repo name
    assert (path / "app.py").read_text(encoding="utf-8") == "print('hi')\n"


async def test_the_second_materialization_of_the_same_head_is_a_cache_hit(
    origin: tuple[str, str], tmp_path: Path
) -> None:
    url, head = origin
    settings = _settings(tmp_path)

    first = await materialize(url, head, settings)
    (first / "marker").write_text("kept", encoding="utf-8")
    second = await materialize(url, head, settings)

    assert second == first and (second / "marker").is_file()  # not re-cloned


async def test_a_clone_killed_before_its_checkout_is_not_a_cache_hit(
    origin: tuple[str, str], tmp_path: Path
) -> None:
    """Its `.git` exists and its tree is empty, so every later review would scan nothing."""
    url, head = origin
    settings = _settings(tmp_path)
    settings.gate_workspace_dir.mkdir()
    _git("clone", "--no-checkout", url, head, cwd=settings.gate_workspace_dir)

    path = await materialize(url, head, settings)

    assert (path / "app.py").is_file()


async def test_two_reviews_of_the_same_head_share_one_clone(
    origin: tuple[str, str], tmp_path: Path
) -> None:
    url, head = origin
    settings = _settings(tmp_path)

    first, second = await asyncio.gather(
        materialize(url, head, settings), materialize(url, head, settings)
    )

    assert first == second and (first / "app.py").is_file()


async def test_the_operators_git_lfs_never_runs_on_the_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A committed `.lfsconfig` picks the host git-lfs contacts, so running the filter at all is
    a request to an address the pull request's author chose."""
    ran = tmp_path / "lfs-ran"
    work = tmp_path / "lfs-origin"
    work.mkdir()
    _git("init", cwd=work)
    (work / "model.bin").write_text("pointer\n", encoding="utf-8")
    _git("add", ".", cwd=work)  # before the attribute exists, so no filter runs here
    (work / ".gitattributes").write_text("*.bin filter=lfs\n", encoding="utf-8")
    _git("add", ".gitattributes", cwd=work)
    identity = ("-c", "user.email=t@example.com", "-c", "user.name=T")
    _git(*identity, "commit", "-m", "lfs", cwd=work)
    head = _head(work)
    operator_config = tmp_path / "gitconfig"
    operator_config.write_text(
        f'[filter "lfs"]\n\tsmudge = "touch {ran.as_posix()}; cat"\n\trequired = true\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(operator_config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")

    path = await materialize(work.as_uri(), head, _settings(tmp_path))

    assert (path / "model.bin").read_text(encoding="utf-8") == "pointer\n"
    assert not ran.exists()


# ---- a private repository -----------------------------------------------------------------------

_TOKEN = "ghp_canary"
_BASIC = base64.b64encode(f"x-access-token:{_TOKEN}".encode()).decode()


@pytest.fixture
def private_origin(origin: tuple[str, str], tmp_path: Path) -> Iterator[tuple[str, str]]:
    """The same repository behind git's own HTTP backend, which answers 401 without the token."""
    _url, head = origin

    class _Handler(BaseHTTPRequestHandler):
        def _serve(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if self.headers.get("Authorization") != f"Basic {_BASIC}":
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="private"')
                self.end_headers()
                return
            path, _, query = self.path.partition("?")
            env = {
                **os.environ,
                "GIT_PROJECT_ROOT": str(tmp_path),
                "GIT_HTTP_EXPORT_ALL": "1",
                "GIT_PROTOCOL": self.headers.get("Git-Protocol", ""),
                "REQUEST_METHOD": self.command,
                "PATH_INFO": path,
                "QUERY_STRING": query,
                "CONTENT_TYPE": self.headers.get("Content-Type", ""),
                "HTTP_CONTENT_ENCODING": self.headers.get("Content-Encoding", ""),
                "CONTENT_LENGTH": str(len(body)),
                "GIT_CONFIG_COUNT": "2",
                "GIT_CONFIG_KEY_0": "uploadpack.allowAnySHA1InWant",
                "GIT_CONFIG_VALUE_0": "true",
                "GIT_CONFIG_KEY_1": "uploadpack.allowFilter",
                "GIT_CONFIG_VALUE_1": "true",
            }
            out = subprocess.run(
                ["git", "http-backend"], input=body, env=env, capture_output=True, check=True
            ).stdout
            headers, _, payload = out.partition(b"\r\n\r\n")
            self.send_response(200)
            for line in headers.decode().splitlines():
                self.send_header(*line.split(": ", 1))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_POST = _serve

        def log_message(self, *_args: object) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/origin/.git", head
    server.shutdown()
    server.server_close()


async def test_a_private_repository_is_cloned_with_the_token_left_nowhere(
    private_origin: tuple[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url, head = private_origin
    argvs: list[str] = []
    real_exec = asyncio.create_subprocess_exec

    async def _spy(*args: str, **kwargs: object) -> object:
        argvs.append(" ".join(args))
        return await real_exec(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _spy)

    path = await materialize(url, head, _settings(tmp_path, gate_github_token=_TOKEN))

    assert (path / "app.py").is_file()
    written = b"".join(f.read_bytes() for f in path.rglob("*") if f.is_file()).decode("latin-1")
    for secret in (_TOKEN, _BASIC):
        assert secret not in " ".join(argvs)
        assert secret not in written


async def test_a_private_repository_without_a_token_fails_without_asking_anyone(
    private_origin: tuple[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A prompt would hang a background run on a terminal, or a window, nobody watches."""
    url, head = private_origin
    asked = tmp_path / "asked"
    askpass = tmp_path / "askpass.sh"
    askpass.write_text(f"#!/bin/sh\ntouch '{asked}'\n", encoding="utf-8")
    askpass.chmod(0o755)
    monkeypatch.setenv("GIT_ASKPASS", str(askpass))

    with pytest.raises(WorkspaceError, match="terminal prompts disabled"):
        await materialize(url, head, _settings(tmp_path, gate_github_token=""))

    assert not asked.exists()


@pytest.mark.skipif(os.name != "posix", reason="only POSIX has process groups")
async def test_a_cancelled_clone_leaves_no_git_process_and_no_folder(tmp_path: Path) -> None:
    """git downloads in helper processes, which go on writing when only git itself is killed."""
    asked, release = threading.Event(), threading.Event()

    class _Hang(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked.set()
            release.wait(30)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Hang)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/acme.git"
    settings = _settings(tmp_path)
    try:
        clone = asyncio.create_task(materialize(url, "c" * 40, settings))
        assert await asyncio.to_thread(asked.wait, 30)
        clone.cancel()
        with pytest.raises(asyncio.CancelledError):
            await clone
        processes = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True).stdout
        assert url not in processes
        assert list(settings.gate_workspace_dir.iterdir()) == []
    finally:
        release.set()
        server.shutdown()
        server.server_close()


async def test_a_non_sha_ref_is_refused(tmp_path: Path) -> None:
    """Branch names legitimately contain `/` and can contain `..` — using one as a path component
    is a traversal bug waiting to happen."""
    with pytest.raises(WorkspaceError, match="non-SHA ref"):
        await materialize("https://example.invalid/r.git", "../../etc", _settings(tmp_path))


async def test_a_failed_clone_leaves_no_half_materialized_directory(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    head = "a" * 40

    with pytest.raises(WorkspaceError, match="git clone failed"):
        await materialize(str(tmp_path / "nonexistent"), head, settings)

    assert not (settings.gate_workspace_dir / head).exists()


async def test_an_unsupported_event_loop_is_named_not_guessed_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same trap as the Agent SDK: a bare NotImplementedError with an empty message."""
    monkeypatch.setattr(workspace_mod, "loop_supports_subprocess", lambda: False)

    with pytest.raises(WorkspaceError, match="--reload"):
        await materialize("https://example.invalid/r.git", "b" * 40, _settings(tmp_path))


def test_lru_eviction_drops_the_oldest_workspaces_until_the_cache_fits(tmp_path: Path) -> None:
    """Unbounded clone caches are how a demo repo grows to 40 GB."""
    root = tmp_path / "workspaces"
    root.mkdir()
    for index, name in enumerate(("old", "middle", "new")):
        directory = root / name
        directory.mkdir()
        (directory / "blob").write_bytes(b"x" * 4096)
        # Deterministic recency order regardless of filesystem timestamp granularity.
        import os

        os.utime(directory, (1_700_000_000 + index, 1_700_000_000 + index))

    settings = Settings(gate_workspace_dir=root, gate_workspace_max_gb=8192 / 1024**3)

    evicted = evict_lru(settings)

    assert evicted == ["old"]
    assert not (root / "old").exists() and (root / "new").exists()


def test_eviction_is_a_no_op_when_the_cache_does_not_exist(tmp_path: Path) -> None:
    assert evict_lru(_settings(tmp_path)) == []


def test_a_zero_budget_evicts_the_whole_cache(tmp_path: Path) -> None:
    """The loop must terminate having evicted everything, not stop one short of the budget."""
    root = tmp_path / "workspaces"
    for name in ("a", "b"):
        (root / name).mkdir(parents=True)
        (root / name / "blob").write_bytes(b"x" * 32)

    assert sorted(evict_lru(Settings(gate_workspace_dir=root, gate_workspace_max_gb=0))) == [
        "a",
        "b",
    ]


def test_eviction_keeps_everything_inside_budget(tmp_path: Path) -> None:
    root = tmp_path / "workspaces"
    (root / "only").mkdir(parents=True)
    (root / "only" / "blob").write_bytes(b"x" * 16)

    assert evict_lru(Settings(gate_workspace_dir=root)) == []
    assert (root / "only").is_dir()


async def test_git_failures_surface_the_stderr_not_an_exit_code(tmp_path: Path) -> None:
    with pytest.raises(WorkspaceError) as excinfo:
        await workspace_mod._git("rev-parse", "--verify", "definitely-not-a-ref", cwd=tmp_path)
    assert "git rev-parse failed" in str(excinfo.value)


async def test_the_clone_runs_without_a_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    """The "no shell" invariant: the argv is built from config and a regex-validated SHA."""
    captured: dict[str, object] = {}

    async def _fake_exec(*args: str, **kwargs: object) -> object:
        captured["argv"] = args
        captured["kwargs"] = kwargs

        class _Proc:
            returncode = 0

            async def communicate(self) -> tuple[bytes, bytes]:
                return b"", b""

        return _Proc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)
    await workspace_mod._git("status")

    assert captured["argv"][0] == "git"
    assert "shell" not in captured["kwargs"]
