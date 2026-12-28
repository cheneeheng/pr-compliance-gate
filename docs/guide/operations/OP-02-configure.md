# OP-02 — Configuration

[← Guide index](../index.md)

All configuration is environment-driven, read from `.env` in the working directory or from the
process environment. Settings are loaded **once per process** and cached — every change requires a
restart.

A value of the wrong type or outside the range given below stops the start with the name of the setting.
Unknown keys in `.env` are ignored, so a typo in a name fails silently by falling back to the default.
Check a setting actually took effect by observing behaviour, not by trusting the file.

## Secrets

| Var | Default | Purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` | *(empty)* | Required for any real run. Unset, the server starts with the warning `api_key_missing` and refuses to start a review. Stored reviews can still be read, approved and rejected. Never commit it. |

## Storage

| Var | Default | Purpose |
|---|---|---|
| `GATE_DB_PATH` | `checkpoints.db` | SQLite checkpoint file. Deleting it loses every review's history and any review paused at the human gate. |
| `GATE_STATE_VERSION` | `2` | Schema generation of the checkpointed state, stamped into the database on first use. If it does not match, the app **refuses to start** rather than crashing on resume. There is no migration for local demo data: delete `checkpoints.db` and re-run. |
| `GATE_POLICY_INDEX` | *(unset)* | Overrides the policy index location. The file lists the predefined rule files under `files`. Unset, it resolves to the bundled/repo copy of `data/policies/index.yaml` — never a working-directory-relative path. |
| `GATE_EXTRA_POLICY_DIR` | *(unset)* | A folder with your own rule files, checked next to the predefined rules whatever the kind of change. See [HT-05](../how-to/HT-05-add-your-own-rules.md). |
| `GATE_WORKSPACE_DIR` | `data/workspaces` | Clone cache for live pull requests, keyed by `head_sha`. Safe to delete; it is re-cloned on demand. |
| `GATE_WORKSPACE_MAX_GB` | `5` | Cache budget, 0 or more. Least-recently-used workspaces are evicted at startup and after each clone. |

Writable paths are resolved relative to the process working directory, so start the server from
the same directory every time or set absolute paths. Shipped assets (the policy corpus, the
semgrep rules, the UI) are resolved from the package instead and never depend on the working
directory.

## Tracing

| Var | Default | Purpose |
|---|---|---|
| `OTEL_EXPORTER_OTLP_ENDPOINT` | *(empty)* | OTLP/HTTP target. Empty means that nothing is traced and the page shows no **Open Langfuse** link. The gate posts to this address as it stands, so give the full path: `http://localhost:3000/api/public/otel/v1/traces` for the Langfuse stack of this repository. Traces hold the diff. **No `GATE_` prefix** — this is the OpenTelemetry SDK's own variable name, kept so anyone who has configured OTel before sets it without reading these docs. |
| `OTEL_EXPORTER_OTLP_HEADERS` | *(empty)* | `key=value,key2=value2` — carries the Langfuse basic-auth header. Also unprefixed. |
| `GATE_OTEL_ENABLED` | `true` | `false` turns tracing off although an address is set. |
| `GATE_OTEL_SERVICE_NAME` | `pr-compliance-gate` | `service.name` on every span. |
| `GATE_LANGFUSE_UI_BASE` | `http://localhost:3000` | Used *only* for the page's **Open Langfuse** link. |

> Getting the first name wrong is silent: tracing stays off, and nothing says so.

## Live GitHub intake

| Var | Default | Purpose |
|---|---|---|
| `GATE_GITHUB_TOKEN` | *(empty)* | Read-only PAT: `contents:read` + `pull_requests:read`. No write scopes — the gate never comments, labels, or merges. Optional for public pull requests, where it only raises GitHub's rate limit (60 requests an hour without it). Used for the REST requests and the clone; never written to a URL, a command line, `.git/config`, a log, or a trace. |
| `GATE_GH_MAX_FILES` | `300` | 1 or more. Above this, the review escalates with `pr_too_large` instead of reviewing part of the change. A compliance gate that silently misses files is worse than one that refuses. Raising it past 300 does not help: GitHub serves no diff over 300 files or 20,000 lines, and that escalates with `pr_too_large` too. |

## Static analysis

| Var | Default | Purpose |
|---|---|---|
| `GATE_SEMGREP_TIMEOUT_S` | `60` | 1 or more. Per-scan wall clock. On expiry the tool reports `semgrep unavailable: timed out …`; the investigation continues. |
| `GATE_SEMGREP_MAX_RESULTS` | `50` | 1 or more. Hits beyond this are dropped with an explicit "N further results omitted" line. Up to 20 more hits at level `block` are kept in the review, and one entry counts the rest. |
| `GATE_SEMGREP_MAX_RUNS` | `2` | Scans per investigation, 0 or more. Semgrep is deterministic, so re-running an unchanged tree is pure waste. Each run also costs one investigator tool call. |
| `GATE_SEMGREP_RULES_DIR` | *(unset)* | Overrides the bundled `rules/` directory. `--config auto` is never used: it fetches rules over the network at run time, which breaks the sandbox and makes results non-reproducible. |

## Models

Each tier is a pair: a model id, and the reasoning effort sent with it.

| Var | Default | Purpose |
|---|---|---|
| `GATE_MODEL_CLASSIFIER` | `claude-haiku-4-5` | The cheap tier: classification and risk scoring. Every review pays for this. |
| `GATE_MODEL_CLASSIFIER_EFFORT` | `high` | Effort for that tier. Inert while the tier is Haiku (see below). |
| `GATE_MODEL_SPECIALIST` | `claude-sonnet-5` | The security and license specialists. Every review pays for this, once per specialist and again after each investigation. |
| `GATE_MODEL_SPECIALIST_EFFORT` | `high` | Effort for that tier. |
| `GATE_MODEL_INVESTIGATOR` | `claude-sonnet-5` | The autonomous sub-agent. Only investigations pay for this. |
| `GATE_MODEL_INVESTIGATOR_EFFORT` | `high` | Effort for that tier, applied to both the sub-agent's tool loop and its final summarizing turn. |

> **Warning:** the model ids are defaults, not guarantees. Verify each exists on your account
> before a real run; an invalid id fails at call time, mid-review.

An effort is one of `low`, `medium`, `high`, `xhigh`, or `max` — how much reasoning the model
spends per call. Anything outside that set fails at startup rather than mid-review. Lowering the
specialist and investigator efforts is the cheapest way to cut spend; raising them costs more
on every review.

Effort reaches only the tiers that accept it — Sonnet, Opus, and Fable. A model id containing
`haiku` is never sent one, because Haiku has no effort control and the API rejects the call. That
test is on the configured id, not on the tier, so a tier pointed at Haiku is covered wherever it
appears, and pointing one at Sonnet opts it in automatically. This is why the classifier's effort
is inert at its default: lower the model to Haiku and the setting simply does not apply.

One side effect worth knowing: an effort setting turns on adaptive thinking, and the API pairs
that with its own default temperature. The effort-carrying tiers therefore no longer run at
temperature 0, so repeated reviews of one fixture can word their findings differently. Haiku
tiers keep temperature 0. This affects wording, not the routing rules — `reconcile` is plain
code.

## The risk level

| Var | Default | Valid range | Effect |
|---|---|---|---|
| `GATE_RISK_THRESHOLD` | `40` | 0–100, below the high bound | Scores **below** this are labelled `low`, others `medium` or `high`. It is a label only: every rule is checked at any score, and no score approves a review. |
| `GATE_RISK_HIGH_BOUND` | `75` | above the threshold, ≤ 100 | The `medium`/`high` boundary. Scores at or above it are labelled `high`. |

The level is derived in application code from the score, so moving these limits never means
re-prompting a model.

## Orchestration budgets

| Var | Default | Effect |
|---|---|---|
| `GATE_MAX_CYCLES` | `2` | Total investigations per review, 0 or more. Automatic investigations and reviewer **Request more info** actions share this budget. When it is exhausted with open questions remaining, the review escalates with reason `max_cycles`. |
| `GATE_SPECIALIST_TIMEOUT_S` | `450` | Above 0. Wall-clock budget of each specialist and of each other model call the gate makes itself, retries included. The investigator's tool loop has its own budgets below. The default leaves time for the longest answer a model may write, thinking included. Most answers are far shorter. A specialist that reaches it escalates the review with reason `timeout`. In classification or risk score the review fails with the cause, and in the investigator's closing answer the investigation counts as failed. |
| `GATE_MAX_DIFF_CHARS` | `20000` | 1 or more. Diff text is truncated to this length before being sent to a model. A review whose diff was cut always goes to a person, with reason `diff_truncated` and the names of the files. Raising it costs more tokens per call; lowering it sends more reviews to a person. |

## Investigator sub-agent budgets

These are hard ceilings enforced by the harness, not requests to the model. Each is 1 or more. Exhausting any of them
returns an inconclusive report rather than raising an error.

| Var | Default | Effect |
|---|---|---|
| `GATE_INVESTIGATOR_MAX_TURNS` | `8` | Maximum model turns in the tool loop. |
| `GATE_INVESTIGATOR_MAX_TOOL_CALLS` | `15` | Maximum read-only tool calls across the whole investigation, counting all four tools (`read_file`, `grep_repo`, `list_dir`, `run_semgrep`). An investigation that uses all of them goes to a person with reason `investigation_failed`. |
| `GATE_INVESTIGATOR_MAX_FILE_CHARS` | `15000` | Maximum characters one tool call returns, for all four tools. Beyond it the middle is cut and marked. A `grep_repo` answer is cut at the end instead. |

`GATE_SEMGREP_MAX_RUNS` (see [Static analysis](#static-analysis)) is a *second, narrower* ceiling
on top of this one: a scan must satisfy both. A semgrep run is never exempt from the tool-call
budget just because it is deterministic, and a run that *fails* still spends from both budgets —
otherwise a broken scanner could be retried for free until the turn budget died.

The investigator can only read inside the review's workspace — a fixture's
`data/sample_prs/<pr_id>/repo/` snapshot, or a live pull request's clone under
`GATE_WORKSPACE_DIR`. The root is injected by the source adapter, never derived from the PR id.
Path traversal (`..`) and absolute paths are rejected by the sandbox; it has no write, network, or
shell access.

## Applying a change

1. Edit `.env`.
2. Stop the server (`Ctrl+C`).
3. Start it again:

   ```bash
   uv run uvicorn gate.api.app:app
   ```

4. Start a review and confirm the new behaviour — for example, after raising
   `GATE_RISK_THRESHOLD`, a score just below it should now show the level `low`.

**Verify:** the behaviour changed as intended. There is no endpoint that echoes effective
configuration; behaviour is the check.

**If it fails:** confirm you edited the `.env` in the directory the server was started from, and
that the variable name matches the table exactly.

---

[← OP-01 Installation](OP-01-install.md) · [Guide index](../index.md) · [OP-03 Routine operations →](OP-03-routine-operations.md)
