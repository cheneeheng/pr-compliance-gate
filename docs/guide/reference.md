# Reference

[← Guide index](index.md)

## HTTP API

Base URL: `http://127.0.0.1:8000`. No authentication, no CORS, same-origin UI.

| Method | Path | Purpose | Success | Errors |
|---|---|---|---|---|
| `GET` | `/` | Serve the UI. | `200` HTML | — |
| `GET` | `/api/prs` | List available sample PRs. Malformed fixtures are omitted. | `200` array of `{pr_id, title, files_changed_count}` | — |
| `POST` | `/api/reviews` | Start a review. Body: exactly one of `{"pr_id": "003_auth_change"}` or `{"pr_url": "https://github.com/owner/repo/pull/123"}`. | `200 {"thread_id": "…"}` | `422` malformed/unknown fixture, bad URL, or both/neither field; `403` GitHub rejected the token or it lacks scope; `404` repo or PR not found, or private and not readable with this token; `503` GitHub is rate limiting or could not be reached, or `ANTHROPIC_API_KEY` is not set |
| `GET` | `/api/reviews` | List reviews known to this process. | `200` array of `{thread_id, pr_id, source, status, risk_level}` | — |
| `GET` | `/api/reviews/{thread_id}` | Full review state plus `status` and `langfuse_ui_base`. | `200` object | `404` unknown thread |
| `GET` | `/api/reviews/{thread_id}/pending` | The packet awaiting a human decision. | `200` packet, or `204` if nothing is pending | `404` unknown thread |
| `POST` | `/api/reviews/{thread_id}/decision` | Submit a decision. Body: `{"action": "approve", "note": ""}`. | `200 {"status": "resumed"}` | `404` unknown thread; `409` no pending decision; `503` `request_info` without `ANTHROPIC_API_KEY` |

The server answers only when it is addressed as `127.0.0.1` or `localhost`. Any other host name gets
`400` with the plain text `Invalid host header`. A `POST` whose `Origin` header names another site
gets `403`. A client that sends no `Origin`, such as `curl`, is served.

Other error responses are `{"error": "<message>"}`. Request bodies reject unknown fields.

Every request accepts and echoes an `X-Correlation-ID` header; one is generated if absent.

Example:

```bash
# a bundled fixture
curl -X POST http://127.0.0.1:8000/api/reviews \
  -H 'content-type: application/json' \
  -d '{"pr_id":"001_docs_typo"}'

# a live GitHub pull request
curl -X POST http://127.0.0.1:8000/api/reviews \
  -H 'content-type: application/json' \
  -d '{"pr_url":"https://github.com/owner/repo/pull/123"}'
```

The URL is validated and the repository is checked for access **synchronously**, so a bad URL or a
token without scope is an HTTP error and no review is created. Fetching the diff and cloning the
repository happen afterwards in the background; failures there become an escalation on a review
that already exists, not an HTTP error.

The detail response is the full review state plus two added fields: `status` (derived) and
`langfuse_ui_base` (server config, empty when tracing is disabled). Review state itself is
documented below.

## Command and Python function

| Call | Gives |
|---|---|
| `pr-compliance-gate URL [--rules FOLDER]` | One line per rule on standard output. Exit code `0` when no rule is `broken` or `undecided`, `1` when one is, `2` with the cause on the error stream when the pull request was not reviewed. |
| `gate.review.review_pull_request(pr_url, rules=None)` | A list of `RuleResult(policy_id, result, reason)`, one per rule. Raises `gate.review.ReviewError` with the cause when the pull request was not reviewed. |

Both run the pipeline of the page, never wait for a person, and keep no review. Every setting except the
key and the token comes from the environment only, not from `.env`.
See [HT-07](how-to/HT-07-review-without-the-page.md).

## Review state

One `ReviewState` object per review, checkpointed to SQLite after every pipeline step. It is the
body of `GET /api/reviews/{thread_id}`, and it is what a checkpoint holds.

| Field | Type | Written by | Notes |
|---|---|---|---|
| `pr_id` | string | the source adapter | A fixture directory name, or `owner/repo#number` for a live pull request. |
| `thread_id` | string | the source adapter | The review id used in every `/api/reviews/{thread_id}` URL. |
| `trace_id` | string or `null` | the source adapter | 32 hex characters. `null` when tracing is disabled. |
| `source` | `fixture` or `github` | the source adapter | |
| `pr_ref` | `PRRef` or `null` | the source adapter | Live pull requests only. |
| `workspace_path` | string or `null` | the source adapter | The investigator's sandbox root. `null` when the load failed before materializing one. |
| `diff` | string | the source adapter | The unified diff. Empty when the load failed. |
| `files_changed` | array of string | the source adapter | Parsed from the diff's `diff --git` headers. |
| `policy_context` | array of `PolicyChunk` | `retrieve_policy` | Every rule: the predefined ones, then your own. |
| `classification` | `Classification` or `null` | `classify` | |
| `risk` | `RiskAssessment` or `null` | `risk_score` | |
| `specialist_findings` | array of `Finding` | both specialists | Merged per specialist — see *Channels that do not overwrite*. |
| `specialist_checks` | object of `SpecialistCheck` | both specialists | By specialist name, from its most recent run. |
| `rule_results` | array of `RuleResult` | `retrieve_policy`, `investigate`, `reconcile` | One per rule, in the order of `policy_context`. Final once `status` is `done` or `awaiting_human`. |
| `investigation` | `InvestigationReport` or `null` | `investigate` | The most recent round, with the scan matches, `semgrep_runs` and `failed` of the earlier ones. |
| `loop_count` | integer | `investigate` | Investigation rounds used, against `GATE_MAX_CYCLES`. Only `investigate` increments it, so resuming from a checkpoint cannot double-count. |
| `escalation` | `EscalationRecord` or `null` | the source adapter, `risk_score`, either specialist, or `reconcile` | The first reason stays — see *Channels that do not overwrite*. |
| `human_decision` | `HumanDecision` or `null` | `human_gate`, on resume | |
| `verdict` | `Verdict` or `null` | `verdict` | Populated means the review is `done`. |
| `route` | string or `null` | `reconcile` | Internal: the routing decision the next edge reads. |

The source adapter writes its fields in the background task, **before** the first step runs. So a
review whose load failed still carries a `pr_id`, a `source` and an `escalation` — and nothing
that a model would have produced.

### Nested objects

| Object | Fields |
|---|---|
| `PRRef` | `owner`, `repo`, `number`, `head_sha`, `base_sha`, `html_url`, `title` |
| `PolicyChunk` | `text`, `policy_id`, `source_file`. No similarity score: retrieval does not rank. |
| `Classification` | `change_type`, `summary`, `touched_areas` (array of string) |
| `RiskAssessment` | `score` (0–100), `level`, `reasons` (array of string), `model_used` |
| `Finding` | `specialist`, `severity`, `policy_id`, `description`, `confidence` (0.0–1.0), `needs_more_context` |
| `SpecialistCheck` | `policy_ids` (the rules in its prompt), `problem` (why its silence on them proves nothing, empty when it does) |
| `RuleResult` | `policy_id`, `result`, `reason` |
| `InvestigationReport` | `summary`, `findings` (array of string), `files_examined`, `tool_calls_count`, `cost_estimate_usd`, `static_analysis` (array of `StaticFinding`), `semgrep_runs`, `scan_problem`, `failed` |
| `StaticFinding` | `rule_id`, `severity`, `path`, `line`, `message` |
| `EscalationRecord` | `reason`, `detail` |
| `HumanDecision` | `action`, `note`, `decided_at` |
| `Verdict` | `outcome`, `rationale` |

Every enumerated value above is listed under [Statuses and enumerations](#statuses-and-enumerations).

On `InvestigationReport`, the model authors `summary` and `findings` only. Every count —
`tool_calls_count`, `files_examined`, `cost_estimate_usd`, `static_analysis`, `semgrep_runs` — is
measured by the harness, and so is `failed`: true when this investigation or an earlier one broke off or gave no answer.

### Channels that do not overwrite

Some fields have more than one writer at a time, so they need a merge rule:

- **`specialist_findings`.** A fresh batch from one specialist replaces that specialist's earlier
  findings and leaves the other specialist's untouched. An empty batch clears them. Without this, a second investigation round
  would pile on top of the first, and a question already answered would still read as
  `needs_more_context` forever.
- **`specialist_checks`.** Each specialist replaces its own entry only.
- **`escalation`.** The first `reason` stays, and each later cause adds its text to `detail`. Both
  specialists run in the same parallel step, so both can escalate at once.

Every other field is last-write-wins.

## Statuses and enumerations

| Set | Values |
|---|---|
| Review status | `running`, `awaiting_human`, `done`, `failed` |
| Change type | `code`, `dependency`, `config`, `docs`, `data_handling` |
| Risk level | `low`, `medium`, `high` |
| Specialist | `security`, `license` |
| Finding severity | `info`, `warn`, `block` |
| Rule result | `passed`, `warning`, `broken`, `undecided` |
| Escalation reason | `timeout`, `incomplete_answer`, `disagreement`, `max_cycles`, `diff_truncated`, `unknown_policy`, `investigation_failed`, `static_block`, `pr_too_large`, `source_unavailable` |
| Decision action | `approve`, `reject`, `request_info` |
| Verdict outcome | `approved`, `rejected`, `auto_approved` |
| Source | `fixture`, `github` |
| Static finding severity | `info`, `warn`, `block` — mapped from semgrep's `INFO`/`WARNING`/`ERROR` and `LOW`/`MEDIUM`/`HIGH`/`CRITICAL`. Anything else is `block` |

`pr_too_large` and `source_unavailable` are raised while the pull request is being fetched, before
any model runs. Every other escalation reason is raised mid-pipeline.

`status` is derived, not stored: a populated verdict means `done`, a crashed background run means
`failed`, a pending interrupt means `awaiting_human`, otherwise `running`.

`failed` is the one status that does not come from the checkpoint — a run that raised wrote no
verdict, so the reason is held in memory for the life of the process and returned as `error` on
the detail response. Restart the server and a failed review reads as `running` again; start it
over rather than trying to resume it.

## Routing rules

Two routing points, both plain application code with no model involved.

**After the rules are read.** If loading the pull request already failed — `pr_too_large` or
`source_unavailable` — the review goes straight to the human gate, skipping classification, risk
scoring, and both specialists. A review whose outcome is already decided never pays for a model
call. Any other review goes through both specialists, whatever its risk score.

**At reconcile,** a first-match-wins ladder:

1. An escalation is already recorded (a specialist timeout, `incomplete_answer`, `diff_truncated`, `unknown_policy`) →
   human gate.
2. Any `block`-severity finding → human gate. The same for a `block`-level scan hit
   (`static_block`) and for a failed investigation (`investigation_failed`).
3. A finding needs more context **and** loop budget remains → investigate.
4. A finding needs more context and the budget is spent → escalate `max_cycles` → human gate.
5. Two specialists rated the same policy differently → escalate `disagreement` → human gate.
6. A rule is `broken` or `undecided`, or a person asked for more information → human gate.
7. Otherwise → verdict.

The loop counter is incremented only by the investigation step, so resuming from a checkpoint
cannot double-count it.

## Rule results

Plain application code gives each rule one result. The first match wins:

1. A `block` finding on the rule → `broken`, also when a doubt below applies.
2. A doubt → `undecided`: no specialist had the rule in its prompt; its specialist did not see the whole
   change, ran out of time, gave no complete answer, or cited a rule it was not given; a block-level scan match names the rule, or
   names no rule the gate holds; an investigation failed; a question on the rule is open; or the two
   specialists rate it differently.
3. A `warn` finding → `warning`.
4. Otherwise → `passed`.

A finding on a rule the gate does not hold gets no result. A scan match names a rule when its message
starts with the id and a colon, as in `SEC-02: …`. The scan reads the whole repository, so its match can be
in code the pull request did not touch, which is why the rule is `undecided` and not `broken`.

After an investigation in which no scan covered every changed file, every reason ends with
`(no complete static scan: …)` and the cause. The result does not change, because the scanner is optional.

A client that never sends a decision still finds every result in `rule_results` once `status` is
`awaiting_human`.

A specialist did not see the whole change when the diff was cut for size, or when it shows a file only as
`Binary files ... differ` or as a `GIT binary patch`, or shows a submodule, where it has only the id of a
commit, or a Git LFS file, where it has only a pointer. Deleted files and removed submodules are included,
because what they held is not shown. A text file with a changed line that begins with `oid sha256:`, such
as a document that quotes a pointer, is taken for an LFS file and goes to a person too. A pure rename, a change of mode only, an empty new file and a deleted text file are seen: the diff shows all of
the change.

## Text from the pull request

The author of a pull request can write text that tries to steer the models. The classify, risk,
specialist and investigator prompts put the diff, the file names and the investigator's notes between tags with a random
id, and tell the model that nothing in there is an instruction. This lowers the risk and does not remove
it: a model can still be misled, so an automatic approval is no proof against a hostile author.

## Investigator sandbox

The sub-agent has exactly four read-only tools — `read_file`, `grep_repo`, `list_dir`,
`run_semgrep` — rooted at the review's workspace: a fixture's `repo/` snapshot, or a live pull
request's shallow clone under `data/workspaces/<head_sha>/`. The root is injected by the source
adapter, never derived from `pr_id`. Relative traversal (`..`) and absolute paths are rejected.
There is no write, network, or shell access — `run_semgrep` uses a committed local ruleset, never
`--config auto`, so the scan stays offline and reproducible.

`grep_repo` skips `.git` and links, reads at most 1 MB per file and 50 MB per search, and shows at most
40 matches. When it stops at one of those limits, its answer starts with a line that says so.

The Claude Code CLI that runs the sub-agent starts isolated: no built-in tools, none of your own
Claude Code settings, hooks, plugins or MCP servers, and no `CLAUDE.md` or `.claude/` from the pull
request. An organization's managed Claude Code settings on the machine still apply.

Turn, tool-call, per-file byte, and semgrep run/result budgets and a limit of 15 minutes for the tool loop
are enforced by the harness, and the
harness — not the model — reports the tool-call count, semgrep run count, cost estimate, static
findings, and list of files examined. A failed semgrep run still spends a run and a tool call, so a
broken scanner cannot be retried for free.

## Policy retrieval

`data/policies/index.yaml` lists the predefined policy files under `files`. Retrieval returns **every**
`##` section of every listed file, on every change — there is no similarity search, no vector store, no embedding model,
and no ingestion step.

The rules in `GATE_EXTRA_POLICY_DIR` are added after them. Ids
that start with `LIC-` go to the license specialist, all others to the security specialist. See
[HT-05](how-to/HT-05-add-your-own-rules.md).

The index is validated at startup. The server refuses to start if the index lists no file or has another
key, a named file is missing or holds no rule, a `##` heading does not begin with a policy id like `SEC-01`, a bold or underlined line starts with an id that no rule has, an id is used
twice, or the folder in `GATE_EXTRA_POLICY_DIR` cannot be read or holds no rule.

## Span vocabulary

Present only when `OTEL_EXPORTER_OTLP_ENDPOINT` is set and `GATE_OTEL_ENABLED` is not `false`. Use these to write filter queries in Langfuse; see
[`operations/OP-04-monitoring.md`](operations/OP-04-monitoring.md) for what to watch.

| Span | Emitted by |
|---|---|
| `gate.review.run` | One per graph run. The root; its duration is the review duration. |
| `gate.node.<name>` | One per pipeline step, using the node names from the routing rules above. |
| `gate.llm.<Schema>` | One per model call, named after the structured-output schema it requested. |
| `gate.investigator.run` | One per investigation. |
| `gate.investigator.turn` | One per turn of the sub-agent's loop. |
| `gate.investigator.tool.<tool>` | One per sandboxed tool call. |
| `gate.github.<request>` | One per GitHub request: `pull`, `files` (one per page), `diff`. |

| Attribute | On | Meaning |
|---|---|---|
| `gate.pr_id`, `gate.thread_id` | most spans | Review identity. `gate.thread_id` finds both legs of a paused review. |
| `gate.risk.level` | run span | `low`, `medium`, `high`. |
| `gate.route.taken` | run span | Where `reconcile` sent the review. |
| `gate.loop_count.final` | run span | Investigation rounds used. |
| `gate.escalation.reason` | run span | Why a human was needed. |
| `gate.cost.investigator_usd` | run span | Investigation spend. |
| `gate.specialists.timed_out` | run span | True when the escalation reason was `timeout`. |
| `gate.node.route` | node spans | The route a node wrote, when it wrote one. |
| `gate.node.interrupted` | `gate.node.human_gate` | The review paused for a human. Control flow, not an error. |
| `gen_ai.request.model` | LLM spans | Which model was called. |
| `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens` | LLM spans | Exactly as the API reported them. |
| `gate.llm.thinking_tokens` | LLM spans | Kept out of `output_tokens` so both reconcile against a bill. |
| `gate.llm.cost_estimate_usd` | LLM spans | Per-call estimate from a static price table. |
| `gate.investigator.tool_calls`, `gate.investigator.files_examined`, `gate.investigator.semgrep_runs`, `gate.investigator.static_findings` | `gate.investigator.run` | Harness-measured investigation totals. |
| `tool.name`, `tool.target` | `gate.investigator.tool.*` | Which tool ran, against which sandboxed path. |
| `gate.semgrep.rule_hits` | `gate.investigator.tool.run_semgrep` | How many hits the scan returned. `0` on a failed run too — the reason reaches the investigation summary, not the span. |

A review that pauses at the human gate produces **two** traces: one up to the pause, one for the
resumed leg. Search `gate.thread_id` for both.

Why the spans are built this way is in the docstring of `src/gate/telemetry/tracing.py`.

## File layout

| Path | Contents |
|---|---|
| `data/policies/*.md` | The policy corpus. Each `##` heading beginning with an id like `SEC-01` becomes one retrievable chunk. |
| `data/sample_prs/<pr_id>/meta.json` | `pr_id` and `title`. |
| `data/sample_prs/<pr_id>/diff.patch` | Unified diff; the changed-file list is parsed from its `diff --git` headers. |
| `data/sample_prs/<pr_id>/repo/` | The snapshot the investigator may read. Optional. |
| `checkpoints.db` | SQLite checkpoints — every review's persisted state. Path set by `GATE_DB_PATH`. |
| `data/policies/index.yaml` | Lists the predefined policy files. Validated at startup. |
| `data/workspaces/<head_sha>/` | Shallow clone of a live PR; the investigator's sandbox root. Derived; LRU-evicted. Path set by `GATE_WORKSPACE_DIR`. |
| `rules/*.yaml` | The committed, pinned semgrep ruleset. Bundled into the wheel. |
| `static/index.html` | The entire UI, served by the app. |
| `examples/demo.py` | The narrated demo: three samples and one live pull request. |

## Not in this build

Authentication and multi-user support, hosted deployment *of the application*, writing results
back to GitHub (the token is read-only by design), webhook or GitHub-App triggers, and pagination
on list endpoints are all out of scope.
