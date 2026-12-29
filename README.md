# PR Compliance Gate

Checks whether a GitHub pull request follows your compliance rules. It comes with seven rules, and you
add your own by writing them down in plain words. Run it as a command, call it from Python, or use its
web page on your own machine.

Claude models read the change and judge it against **every** rule, on every pull request. Each rule gets
one result with a reason:

| Result | Meaning |
|---|---|
| `passed` | The rule was checked against the whole change, and nothing speaks against it. |
| `warning` | There is a concern that does not block. Read it. |
| `broken` | The change breaks the rule. |
| `undecided` | The gate could not tell, so a person must look. The reason says why. |

## The predefined rules

| Rule | What it asks |
|---|---|
| `SEC-01` | No new network connections without review |
| `SEC-02` | No hardcoded secrets or credentials |
| `SEC-03` | Changes to authentication and authorization are reviewed |
| `LIC-01` | New runtime dependencies have a permissive open-source license |
| `LIC-02` | No copyleft licenses in runtime dependencies |
| `DATA-01` | Personal data is encrypted, stored and in transit |
| `DATA-03` | No personal data in logs |

Their full text is in [`data/policies/`](data/policies/).

## Check a pull request

You need [`uv`](https://docs.astral.sh/uv/), `git` 2.31 or newer, and an
[Anthropic API key](https://console.anthropic.com/). Python 3.12 or newer is used, and `uv` fetches it
when it is missing. Every review calls paid models, at least four times. So does a review of a sample.

### With the command

```bash
export ANTHROPIC_API_KEY=sk-ant-...      # PowerShell: $env:ANTHROPIC_API_KEY = "sk-ant-..."
uvx --from "pr-compliance-gate[semgrep] @ git+https://github.com/cheneeheng/pr-compliance-gate" pr-compliance-gate https://github.com/OWNER/REPO/pull/7
```

Put the address of your pull request at the end. A private repository also needs a read-only GitHub token in
`GATE_GITHUB_TOKEN`. After some minutes you get one line per rule:

```text
SEC-01   passed     the specialist that checked it raised no concern
SEC-02   broken     A live API key stands in src/mail.py.
```

The exit code is `0` when every rule is `passed` or `warning`, `1` when one is `broken` or `undecided`, and
`2` when the pull request was not reviewed, with the cause.
[More on the command, also for CI](docs/guide/how-to/HT-07-review-without-the-page.md).

### From Python

In a folder with a `pyproject.toml`, which `uv init` makes:

```bash
uv add "pr-compliance-gate[semgrep] @ git+https://github.com/cheneeheng/pr-compliance-gate"
```

```python
from gate.review import review_pull_request

for r in review_pull_request("https://github.com/OWNER/REPO/pull/7"):
    print(r.policy_id, r.result.value, r.reason)
```

It reads the same key and token, and raises `ReviewError` with the cause when the pull request was not
reviewed. The package is not on PyPI.

### On the web page

The page also asks you to approve, reject or request more information when a rule is `broken` or
`undecided`, and it brings three sample pull requests to try.

```bash
git clone https://github.com/cheneeheng/pr-compliance-gate
cd pr-compliance-gate
uv sync --extra semgrep
cp .env.example .env                     # then set ANTHROPIC_API_KEY in .env
uv run uvicorn gate.api.app:app          # http://127.0.0.1:8000
```

It has no login and answers only on your own machine. Add `--port 8001` when the port is in use. Do not add `--reload`: on Windows the gate then cannot
start the programs it needs. [Getting started](docs/guide/getting-started.md) walks through a first review.

## Add your own rules

Write a Markdown file in a folder of your own, for example `my-rules/privacy.md`. Each `##` heading is one
rule and starts with an id:

```markdown
## PRIV-01 — No tracking pixels

A change must not load an image or a script from an advertising or analytics host.
Severity is `block` when the host receives a user id, `warn` in other cases.
```

Then name the folder:

- command: add `--rules my-rules`
- Python: `review_pull_request(url, rules="my-rules")`
- page: set `GATE_EXTRA_POLICY_DIR` to the folder in `.env` and restart the server

Your rules are checked next to the predefined ones on every pull request, and each gets a line of its own in the
results. A broken rule file stops the command or the server with the cause, before anything is paid.
[How to add your own rules](docs/guide/how-to/HT-05-add-your-own-rules.md) has the form of the ids and each
error message.

## Good to know

- A model judges the rules, so it can be wrong. How often is not measured yet:
  [how to measure it](docs/guide/how-to/HT-06-measure-the-judgements.md).
- No rule is `passed` on part of a change. A diff that is too long, or a file that GitHub shows without its
  content, such as an image, makes rules `undecided`, and the pull request goes to a person.
- The page also shows a risk score. It is information only and changes no result.
- The gate only reads from GitHub. It never comments, labels or merges, and it runs none of the pull
  request's code.
- The change, and any file an investigation reads, is sent to the Anthropic API. Nothing else gets it
  unless you set an address for traces.

## Documentation

The [guide](docs/guide/index.md) has how-to pages, the reference, and
[every setting](docs/guide/operations/OP-02-configure.md). To work on the gate itself, read
[Development](docs/guide/development.md).

## License

Apache-2.0 — see [LICENSE](LICENSE).
