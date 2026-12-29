# Troubleshooting (reviewer)

[← Guide index](index.md)

Symptoms you can see in the browser, and what to do about them. Anything requiring a shell belongs
to your operator — see [`operations/OP-05-incident-runbook.md`](operations/OP-05-incident-runbook.md).

| Symptom | Likely cause | What to do |
|---|---|---|
| Banner: `Could not load reviews: …` | The server is not running or not reachable. | Reload the page. If it persists, the server is down — tell your operator. |
| The PR dropdown is empty | No fixture directory is readable, or every fixture is malformed. | Operator issue: fixtures under `data/sample_prs/`. |
| A PR you expect is missing from the dropdown | That fixture failed to parse and was skipped silently. | Operator issue: the fixture needs `meta.json`, `diff.patch`, and at least one `diff --git` header. |
| Banner: `Failed to start review: fixture …` | The fixture is incomplete or malformed. | Operator issue; the message names the defect. |
| Banner: `Failed to start review: no sample PR fixture named '…'` | The fixture was renamed or removed after the page loaded. | Reload the page to refresh the dropdown. |
| Banner: `Failed to start review: invalid sample PR id '…'` | The id is not a plain directory name — it contains a path separator or other rejected character. Cannot happen from the dropdown; you get it by calling the API by hand. | Use the id exactly as the dropdown supplies it. If a fixture on disk is named this way, it is an operator fix. |
| Banner: `… ANTHROPIC_API_KEY is not set …` | The server has no key for the models. | Operator issue: set the key and restart the server. |
| Banner: `Review not found.` and the page stops updating | The review is not in the checkpoint store — usually a stale link, or the checkpoint database was reset. | Click **← Reviews** and start the review again. Polling has stopped, so reloading alone will not revive the page. |
| Banner: `Connection issue: …` on an open review | A poll failed — the server restarted, or the network dropped. | Nothing to do; polling continues and the banner clears on the next successful poll. If it persists, the server is down — tell your operator. |
| Status stays `running` for more than a few minutes | The pipeline is slow. A run that *failed* turns the badge red and stops polling, so `running` means it is still going. | Reload once. If still `running`, ask your operator to check the log for `graph_run_error`. |
| Badge reads `failed`, banner: `Review failed: …` | The background run raised. A rejected `ANTHROPIC_API_KEY` is the common cause; the message is the exception's. | Start the review again — a failed run cannot be resumed. If the message names the API key, it is an operator fix. |
| Banner: `Already decided — refreshing.` | The decision was already submitted — a double-click or a second tab. | Nothing to do; the page refreshes to the current state. |
| Banner: `Decision failed: …` | The submission did not reach the server. | The buttons re-enable. Retry once. If it fails again, report the message. |
| Decision buttons never appear despite `awaiting_human` | The page missed a poll. | Click **← Reviews**, then reopen the review. |
| A rule you expect is missing from the **Rules** panel | Its file is not loaded. | Operator issue: check `data/policies/index.yaml` and `GATE_EXTRA_POLICY_DIR`. |
| A rule reads `undecided` | The gate could not check it fully. The reason beside it says why. | Read the change against that rule yourself, then decide. |
| Banner: `Failed to start review: …` naming GitHub or `GATE_GITHUB_TOKEN` | GitHub refused the pull request before a review began. The message says why: not found, private, a rejected token, or a rate limit. | Check the URL; wait out a rate limit. A token problem is an operator fix. |
| Escalation panel reads `pr_too_large` | The pull request has more changed files than `GATE_GH_MAX_FILES`, or a diff larger than GitHub serves. | Deliberate: the gate refuses rather than reviewing a subset. Split the PR, or ask your operator to raise the cap. |
| Escalation panel reads `diff_truncated` | The diff is longer than `GATE_MAX_DIFF_CHARS`, or it does not show the content of a file, such as an image or a file that `.gitattributes` marks `-diff`. The text says which and names the files. | Read those files yourself. For a diff that is too long, split the PR or ask your operator to raise the limit. |
| Escalation panel reads `source_unavailable` | GitHub rate-limited the fetch or could not be reached, or the repository could not be cloned. | Retry the review later. If it repeats, it is an operator issue. |
| Investigation shows `—` under Static analysis | Semgrep never ran on this review. | Not a failure. `no static findings` would mean it ran and found nothing. |
| No **Open Langfuse** link on a review | Tracing is off, or the review predates it. | Expected unless your operator has set `OTEL_EXPORTER_OTLP_ENDPOINT`. |
| Investigation summary reads `investigation inconclusive: …` | The sub-agent hit a budget ceiling or errored. | Not a crash — decide on the evidence you have, or use **Request more info** with a sharper question if budget remains. |
| Escalation panel reads `max_cycles` | The investigation budget is spent with questions still open. | **Request more info** will not buy another useful round. Approve or reject on what you have. |
| Escalation panel reads `timeout` | A specialist did not finish in time; its input is missing. | Decide cautiously, or ask your operator to re-run the review with a longer specialist timeout. |
| Escalation panel reads `incomplete_answer` | A specialist's model stopped early. The text ends with the cause: `max_tokens` means it reached its output limit, `refusal` means it declined to answer. Its rules are `undecided`. | Start the review again. If it repeats, decide yourself. For `max_tokens`, a smaller PR or a lower `GATE_MODEL_SPECIALIST_EFFORT` helps. |
| Banner: `Review failed: … stopped before its Classification answer was complete (…)`, or `RiskAssessment` | The same, in a step before the rules were checked. The cause is in the brackets. | Start the review again. If it repeats, it is an operator issue: `GATE_MODEL_CLASSIFIER`. |
| Banner: `Review failed: … gave no Classification answer within …s`, or `RiskAssessment` | The model did not answer in time, in a step before the rules were checked. | Start the review again. If it repeats, it is an operator issue: the connection to the Anthropic API, or `GATE_SPECIALIST_TIMEOUT_S`. |
| Escalation panel reads `disagreement` | The two specialists rated the same policy differently. | Read both findings and make the call yourself — that is what the gate is for. |
| Your reviews vanished after the server restarted | The reviews list is per-session; the reviews themselves are still checkpointed on disk. | Ask your operator to look the review up by its thread id. |
