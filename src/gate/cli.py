"""The command ``pr-compliance-gate``: one line per rule on stdout, and an exit code for scripts."""

from __future__ import annotations

import argparse
import os
import signal
import sys
import time
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path
from types import FrameType

_EXIT_CODES = """\
exit codes:
  0  every rule is passed or warning
  1  a rule is broken or undecided
  2  the pull request was not reviewed, and the cause is printed

ANTHROPIC_API_KEY must be set in the environment or in a .env file in the working folder.
GATE_GITHUB_TOKEN is needed for a private repository only, and can stand in the same places.
All other settings are read from the environment only.
"""


def _plain(text: str, encoding: str | None) -> str:
    """One line that ``encoding`` can show.

    A pull request can influence the text, so nothing in it may steer the terminal (escape
    sequences, reversed text) or look like the line of another rule.
    """
    line = " ".join("".join(c if c.isprintable() else " " for c in text).split())
    encoding = encoding or "utf-8"
    return line.encode(encoding, "backslashreplace").decode(encoding)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pr-compliance-gate",
        description="Check a GitHub pull request against the compliance rules. "
        "Prints the result of each rule and asks nobody.",
        epilog=_EXIT_CODES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("url", help="https://github.com/OWNER/REPO/pull/NUMBER")
    parser.add_argument(
        "--rules",
        metavar="FOLDER",
        help="a folder with your own rule files (*.md), checked next to the predefined rules "
        "(default: GATE_EXTRA_POLICY_DIR)",
    )
    args = parser.parse_args(argv)

    def _say(text: str) -> None:
        if sys.stderr is not None:  # closed by the caller
            with suppress(OSError):  # an error here would end with 1, which is a result
                print(_plain(text, sys.stderr.encoding), file=sys.stderr, flush=True)

    try:
        _say(f"Reviewing {args.url}, which can take some minutes.")
        if Path(".env").is_file():
            _say(
                f"The key and the token can come from {Path('.env').resolve()}. "
                "No other setting in it is used."
            )
        return _review(args.url, args.rules)
    except KeyboardInterrupt:
        for number in (signal.SIGINT, signal.SIGTERM):
            # Python drops a handler while it ends, and a late second signal would set the code.
            signal.signal(number, signal.SIG_IGN)
        _say("error: interrupted")
    except Exception as exc:  # noqa: BLE001 — Python's own exit code 1 would say "a rule is broken"
        _say(f"error: {exc}")
    return 2


def _interrupt_once() -> None:
    """Let Ctrl-C, and SIGTERM as a CI system sends it, end the review and still remove the clone.

    One stop often sends two signals: `uv run` passes on the Ctrl-C that the terminal has sent to
    the command as well. The second would stop the clean-up, so for ten seconds no other one counts.
    After that it does again, in case Python lost the first.
    """
    last = float("-inf")

    def _interrupt(_number: int, _frame: FrameType | None) -> None:
        nonlocal last
        if time.monotonic() - last > 10:
            last = time.monotonic()
            raise KeyboardInterrupt

    for number in (signal.SIGINT, signal.SIGTERM):
        if signal.getsignal(number) != signal.SIG_IGN:  # a script starts its background jobs so
            signal.signal(number, _interrupt)


def _review(url: str, rules: str | None) -> int:
    # Imported here, so that a broken installation ends with 2 as well.
    from gate.config import settings_without_dotenv
    from gate.graph.results import unsettled
    from gate.review import review_pull_request
    from gate.telemetry.tracing import init_tracing, shutdown_tracing

    # Not before the imports: Python can lose the exception there, and nothing is on disk yet.
    _interrupt_once()
    # The spans hold the diff, so they go only to an address that was asked for. The page's default
    # is a port on this machine, where any program can listen.
    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        init_tracing(None, settings_without_dotenv())
    try:
        results = review_pull_request(url, rules)
    finally:
        shutdown_tracing()
    width = max(len(r.policy_id) for r in results)
    for r in results:
        reason = _plain(r.reason, sys.stdout.encoding)
        print(f"{r.policy_id:<{width}}  {r.result.value:<9}  {reason}", flush=True)
    return int(unsettled(results))
