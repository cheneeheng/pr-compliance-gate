# HT-07 — How to review a pull request without the web page

[← Guide index](../index.md)

- **When:** you, a script or a program of yours needs the result of each rule, and nobody is there to
  decide on a page.
- **Prerequisites:** the gate is installed, `git` 2.31 or newer is on the path, and `ANTHROPIC_API_KEY`
  is set in the environment or in a `.env` file in the working folder. A private repository also needs
  `GATE_GITHUB_TOKEN`. No server has to run.

Each review calls the paid models, like a review from the page.

The settings of the page's `.env` do not apply here. Only `ANTHROPIC_API_KEY` and `GATE_GITHUB_TOKEN` are
read from a `.env` file, because the working folder can be a checkout of the pull request, which could
bring a `.env` that changes its own review. Set every other setting, such as `GATE_EXTRA_POLICY_DIR` or
`GATE_MODEL_SPECIALIST`, in the environment.

## With the command

```bash
pr-compliance-gate https://github.com/OWNER/REPO/pull/7
pr-compliance-gate https://github.com/OWNER/REPO/pull/7 --rules /etc/gate-rules
```

In a checkout of the gate itself, write `uv run pr-compliance-gate`. `--rules` names a folder with
[your own rules](HT-05-add-your-own-rules.md) and takes the place of `GATE_EXTRA_POLICY_DIR` for this
run. There is no option for the key or the token, because options show in the process list and the
shell history.

The results go to standard output, one line per rule with its id, its result and the reason:

```text
SEC-01   passed     the specialist that checked it raised no concern
SEC-02   broken     A live API key stands in src/mail.py.
SEC-03   passed     the specialist that checked it raised no concern
```

What each result means is in the [reference](../reference.md#rule-results). Everything else, such as the
cause of an error, goes to the error stream.

| Exit code | Meaning |
|---|---|
| `0` | Every rule is `passed` or `warning`. |
| `1` | At least one rule is `broken` or `undecided`. Where the page would ask a person, the command asks nobody and ends with this. |
| `2` | The pull request was not reviewed, and the cause is printed: a wrong address, no access, too many files, a failure on the way, a missing key, a broken rule file, a wrong option, or an interrupt. |

A signal in the first moments, while the gate still loads, can end the command with the code of that
signal, such as `143`. Nothing has been read or paid for by then.

**Verify:** `echo $?` right after the command prints one of the three.

## From Python

```python
from gate.review import ReviewError, RuleOutcome, review_pull_request

try:
    results = review_pull_request("https://github.com/OWNER/REPO/pull/7", rules="/etc/gate-rules")
except ReviewError as error:
    print(f"not reviewed: {error}")
else:
    for r in results:
        if r.result in (RuleOutcome.broken, RuleOutcome.undecided):
            print(r.policy_id, r.result.value, r.reason)
```

- `rules` can be left out. `GATE_EXTRA_POLICY_DIR` applies then.
- `ReviewError` is the only error, and its text is the cause. It stands for exit code 2.
- The call takes minutes and blocks. In a program with an event loop, or in a notebook, write
  `await asyncio.to_thread(review_pull_request, url)`. Several calls may run at once in threads.
- The settings and the rule files are read for each call.
- `reason` can come from a model that read the pull request. Treat it as untrusted text before you put it
  in a page or a terminal. The command already prints it as plain text.
- The function sets up no tracing. If your program has set up OpenTelemetry, its exporter gets the spans of
  the review, and they hold the diff. `GATE_OTEL_ENABLED=false` stops that.

## What stays behind

Nothing of the review: it is not on the page and not in `checkpoints.db`, and the clone goes to a temporary
folder that is removed at the end, also after Ctrl-C or SIGTERM. A process that is killed outright can
leave that folder. When an investigation ran, Claude Code leaves its own settings file `~/.claude.json`
with a backup, a log below its cache folder with the names of the tools it called, and an empty folder
`claude-…` in the temporary folder. None of them holds text of the pull request.

## In a CI job

Use the installed command, or `uvx`. The line is the same in PowerShell:

```bash
uvx --from "pr-compliance-gate[semgrep] @ git+https://github.com/cheneeheng/pr-compliance-gate" pr-compliance-gate URL
```

`[semgrep]` adds the scanner of the investigation. Without it a review still ends and no scan runs, which
the reason of each rule says after an investigation. To
install the command for good, use `uv tool install --with-executables-from semgrep` with the same quoted
text, because the gate looks for `semgrep` on the path.

Never write `uv run pr-compliance-gate` in a checkout of the pull request. `uv run` first installs the
project of that folder and then runs the command from it, so it runs code that the pull request brought,
with your key in the environment. Do not leave out `--from`: the gate is not on PyPI, so the short form
would run whatever somebody publishes under that name.

The command sends traces only when `OTEL_EXPORTER_OTLP_ENDPOINT` is set in the environment. They hold the
diff.

Set the key and the token in the environment of the job. A value there wins over a `.env` file that the
pull request brings, and the command names such a file when there is one.

---

[← HT-06 Measure the judgements](HT-06-measure-the-judgements.md) · [Guide index](../index.md)
