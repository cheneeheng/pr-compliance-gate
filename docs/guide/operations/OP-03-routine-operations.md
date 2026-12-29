# OP-03 — Routine operations

[← Guide index](../index.md)

Everything here assumes a shell in the repository root and a completed
[installation](OP-01-install.md).

## Start and stop the service

Start:

```bash
uv run uvicorn gate.api.app:app
```

Stop: `Ctrl+C`. Log line `app_stopped` confirms clean shutdown.

**Impact of a restart:** reviews mid-flight are lost — a background graph run is not resumed
automatically after a crash or restart, and its page then shows `failed`. Start such a review again. Reviews **paused at the human gate** are safe: their state
is checkpointed. However, the in-memory list of reviews is session-scoped, so after a restart the
**Reviews** page starts empty even though the checkpoints remain on disk; a review can still be
reached by its thread id at `/api/reviews/{thread_id}`.

**Verify:** `curl http://127.0.0.1:8000/api/prs` returns a non-empty array.

## Edit the policy corpus

- **When:** after editing, adding, or deleting any file in `data/policies/`. For rules of your own,
  leave these files alone and use
  [HT-05 Add your own rules](../how-to/HT-05-add-your-own-rules.md).
- **Impact:** the next review reads the edited files at once, but only a restart checks them. A
  broken heading makes reviews fail until it is fixed, so restart after each edit.

1. Edit the policy Markdown. Each policy must be an `##` heading whose first token is the policy
   id, exactly in the form `## SEC-01 — No new network egress without review`. A heading without an id
   in the [allowed form](../how-to/HT-05-add-your-own-rules.md#rule-ids), or an id used twice, is a
   **startup error**, not a silently skipped chunk — specialists cite `policy_id`, so an unlabelled
   chunk would break that contract invisibly.
2. If you added or removed a *file*, update the list in `data/policies/index.yaml`. A file that is not
   listed is not checked.
3. Restart the server.

**Verify:** the server logs `app_started`. Startup validation has already checked that every
listed file exists and holds a rule, and that every heading yields a policy id of its own. The line
`policies_loaded` lists the ids.

**If it fails:** the error names the cause — `policy index at … is malformed: …`,
`policy file '…/x.md' is missing or unreadable`, `heading '…' in … has no policy id`, or
`rule id … is used twice`. Fix and restart;
the process refuses to run on a broken corpus rather than producing reviews that cite nothing.

## Manage the clone cache

- **When:** disk pressure, or after reviewing a very large repository.
- **Impact:** none. `data/workspaces/` holds only derived data, re-cloned on demand.

Workspaces are named by `head_sha` and evicted least-recently-used against
`GATE_WORKSPACE_MAX_GB` at startup and after each clone. To reclaim space immediately, stop the
server and delete the directory:

```bash
rm -rf data/workspaces
```

**Verify:** a fresh review of a live pull request succeeds — it re-clones.

## Add a sample pull request

- **When:** you want a new scenario to review.

1. Create the directory:

   ```bash
   mkdir -p data/sample_prs/004_my_change/repo
   ```

2. Write `data/sample_prs/004_my_change/meta.json`:

   ```json
   {
     "pr_id": "004_my_change",
     "title": "Add rate limiting to the public API"
   }
   ```

   Only `pr_id` and `title` are read by the application; the demo fixtures carry extra
   `expected_*` keys used by the evaluation tests, which are ignored at runtime.

3. Write `data/sample_prs/004_my_change/diff.patch` as a real unified diff. **At least one
   `diff --git a/… b/…` header is required** — the changed-file list is parsed from those headers,
   and a patch with none is rejected.

4. Populate `data/sample_prs/004_my_change/repo/` with the file snapshot the investigator is
   allowed to read. This is optional: without it, any investigation returns
   `investigation inconclusive: no repo snapshot for 004_my_change`.

5. Reload the browser page. No restart is needed — fixtures are read from disk per request.

**Verify:** the new title appears in the dropdown, and

```bash
curl http://127.0.0.1:8000/api/prs
```

lists `004_my_change`.

**If it fails:** a fixture that cannot be parsed is **silently skipped** in the list view, but
returns HTTP 422 with a specific message if you start it by id. Get the message with:

```bash
curl -i -X POST http://127.0.0.1:8000/api/reviews \
  -H 'content-type: application/json' \
  -d '{"pr_id":"004_my_change"}'
```

## Run the test suite

```bash
uv run pytest          # unit + integration; no API calls, no key needed
uv run pytest --cov    # same, with coverage; fails below 100% of src/gate
uv run pytest -m llm   # behavioural evals against the real API — costs money, needs a key
uv run pytest -m "network and not llm"  # live GitHub intake — free, no token needed
```

How good the judgements are is a measurement and not a test:
[`HT-06`](../how-to/HT-06-measure-the-judgements.md).

The default run is safe to execute at any time: it injects a dummy key, redirects storage to
temporary paths, and disables tracing, so it touches neither your `checkpoints.db` nor any
external service.

## Reset state

> **Warning:** destructive. Deleting the checkpoint database permanently discards every review,
> including any paused at the human gate. There is no export and no undo — take a file copy first
> if the history matters.

```bash
cp checkpoints.db checkpoints.db.bak   # take a backup first
rm checkpoints.db                      # blast radius: all review history
```

Restore by moving the backup back into place while the server is stopped.

Deleting the clone cache is safe by comparison — `data/workspaces/` holds only derived data:

```bash
rm -rf data/workspaces
```

If the app refuses to start with a `GATE_STATE_VERSION` mismatch, that is the checkpoint schema
having changed under an existing database. There is no migration for local demo data: back up
`checkpoints.db` if the history matters, then delete it.

**Verify:** the server starts, `app_started` is logged, and a fresh review of `001_docs_typo`
reaches `auto_approved`.

---

[← OP-02 Configuration](OP-02-configure.md) · [Guide index](../index.md) · [OP-04 Monitoring →](OP-04-monitoring.md)
