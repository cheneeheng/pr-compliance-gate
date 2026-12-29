# OP-01 — Installation

[← Guide index](../index.md)

Stand up the service on a single machine and verify it is healthy.

## System overview

One process serves everything:

- **FastAPI app** (`gate.api.app:app`) — serves the JSON API *and* the UI from the same origin.
  It answers only to the host names `127.0.0.1` and `localhost`, so starting it with
  `--host 0.0.0.0` does not make it usable under another name.
  There is no CORS middleware and no authentication; both are deliberate for a single-user local
  demo. Do not expose this port to a network you do not control.
- **LangGraph state machine** — the review pipeline. Runs as a background task per review inside
  the same process.
- **SQLite checkpoint file** (`checkpoints.db` by default) — every review step is checkpointed
  here. This is what makes a paused review survive a restart.
- **Policy corpus** (`data/policies/`) — Markdown documents plus `index.yaml`, which lists them. Every
  rule in them is checked on every pull request. Retrieval is a deterministic file read: no vector
  store, no embedding model, no ingestion step. The corpus is validated at startup, so a broken
  one fails the process rather than a review.
- **Anthropic API** — called for classification, risk scoring, the specialists, and the
  investigator sub-agent.
- **Pull-request sources** — a fixture directory (`data/sample_prs/`) *and* live GitHub, reached
  by PR URL over GitHub's REST interface. Live PRs are shallow-cloned into a workspace cache
  (`data/workspaces/` by default), which becomes the investigator's sandbox root.
- **Langfuse** (optional) — a dev-time trace backend started from
  `docker-compose.langfuse.yml`. Nothing is traced until you set its address.
- **Semgrep** (optional) — the investigator's static-analysis tool, installed with
  `uv sync --extra semgrep`. Absent, investigations still run and report
  `semgrep unavailable: …`.

## Prerequisites

- Python 3.12 or newer.
- [`uv`](https://docs.astral.sh/uv/) on `PATH` (for the from-source install below).
- An Anthropic API key with access to the configured models.
- Outbound HTTPS to the Anthropic API.
- For live GitHub intake: `git` 2.31 or newer on `PATH`, outbound HTTPS to `api.github.com` and
  `github.com`, and for private repositories a read-only GitHub PAT (`contents:read` +
  `pull_requests:read`).
- Disk for the clone cache: budget at least `GATE_WORKSPACE_MAX_GB` (5 GB default).
- Optional: Docker, to run the Langfuse trace backend.

The steps below install from a checkout. The project is **not yet published to PyPI** — the hold
that kept it unpublished (live GitHub intake) has been lifted, but publication remains a separate
release decision — so there is no `pip install pr-compliance-gate` to run. You can still install a wheel you build yourself
(`uv build`, then `pip install dist/pr_compliance_gate-*.whl`); the corpus, fixtures, and UI are
bundled in it. Such an install ships no `.env.example`, so skip steps 1–2 and set the key directly
in the environment (`export ANTHROPIC_API_KEY=sk-ant-...`, or write your own `.env` in the working
directory), then follow step 4 with every `uv run` prefix dropped.

## Steps

1. Install dependencies, including dev extras:

   ```bash
   uv sync --extra dev
   ```

   Plain `uv sync` installs runtime dependencies only; the `pytest`/`ruff`/`mypy` tooling lives in
   the `dev` extra.

2. Create the environment file from the template:

   ```bash
   cp .env.example .env
   ```

   On Windows PowerShell:

   ```powershell
   Copy-Item .env.example .env
   ```

3. Open `.env` and set your key:

   ```
   ANTHROPIC_API_KEY=sk-ant-...
   ```

   Without it the server starts, logs the warning `api_key_missing`, and refuses to
   start a review.

   > **Warning:** `.env` holds a live credential. It must never be committed. Review every other
   > setting in [`OP-02-configure.md`](OP-02-configure.md) before a real run — in particular, confirm
   > the `GATE_MODEL_*` ids exist on the live API, since they are only defaults.

   For live GitHub intake from private repositories, also set the token below. A public pull
   request needs none, but GitHub then allows only 60 requests an hour:

   ```
   GATE_GITHUB_TOKEN=ghp_...
   ```

   Use a **read-only** token (`contents:read`, `pull_requests:read`). The gate never comments,
   labels, or merges, so a write scope buys nothing and costs blast radius.

   > There is no ingestion step. Policy retrieval reads `data/policies/index.yaml` directly, and
   > the server validates it at startup — a missing file, a file without a rule, or a heading
   > without a `SEC-01`-style id fails the process with a named error rather than producing
   > reviews that cite nothing. See [`OP-05-incident-runbook.md`](OP-05-incident-runbook.md).

4. Start the server:

   ```bash
   uv run uvicorn gate.api.app:app
   ```

   > **Warning:** do not add `--reload` or `--workers`. They make uvicorn pick an event loop that
   > cannot spawn a subprocess on Windows, and three things need one: the investigator (which
   > drives the Claude Code CLI), the workspace clone (`git`), and semgrep. All three degrade with
   > a message naming this cause; nothing else in the pipeline is affected, which is what makes it
   > confusing to diagnose.

5. Optional — start the trace backend and re-check the review detail page for an **Open Langfuse**
   link:

   ```bash
   docker compose -f docker-compose.langfuse.yml up -d
   ```

   Its ports are bound to `127.0.0.1`, because the login below is public and the traces hold full
   diffs. The stack provisions its own org, project, user and API keys on first boot, so there is no
   signup step and the OTLP credentials are a constant. Put these in `.env` and restart the app:

   ```
   OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:3000/api/public/otel/v1/traces
   OTEL_EXPORTER_OTLP_HEADERS=Authorization=Basic cGstbGYtbG9jYWwtZGV2OnNrLWxmLWxvY2FsLWRldg==
   ```

   That is `base64("pk-lf-local-dev:sk-lf-local-dev")`, the fixed local-only key pair set by
   `LANGFUSE_INIT_*` in the compose file. Sign in to the UI as `dev@example.com` /
   `local-dev-password`. If no trace arrives, probe the endpoint before anything else — `404`
   means the path is wrong, `401` means the header is:

   ```bash
   curl -s -o /dev/null -w '%{http_code}\n' -X POST \
     -H "Authorization: Basic cGstbGYtbG9jYWwtZGV2OnNrLWxmLWxvY2FsLWRldg==" \
     -H 'Content-Type: application/json' --data '{}' \
     http://localhost:3000/api/public/otel/v1/traces
   ```

   Without an address in `OTEL_EXPORTER_OTLP_ENDPOINT` the app runs normally and shows no link.

   The stack is six containers, not three: Langfuse v3 ingests asynchronously through Redis and
   S3-compatible storage, so `langfuse-worker`, `redis` and `minio` are load-bearing, not extras.
   Give it a minute on first boot — ClickHouse migrations run at startup.

## Post-install health check

1. Confirm the app started: the log has a line with `event='app_started'`, and none with
   `event='api_key_missing'`.

2. Confirm the fixtures load:

   ```bash
   curl http://127.0.0.1:8000/api/prs
   ```

   Expected output — a non-empty JSON array:

   ```json
   [{"pr_id":"001_docs_typo","title":"Fix typo in README","files_changed_count":1}, ...]
   ```

3. Confirm the UI serves: open <http://127.0.0.1:8000> and check the dropdown is populated.
   The **GitHub PR URL** radio next to it enables the live-intake input.

4. Confirm end-to-end behaviour with the cheapest fixture: start a review of `001_docs_typo` in
   the UI. It should reach `done` with verdict `auto_approved`.

5. Optional — confirm live intake: paste a public pull-request URL into the **GitHub PR URL**
   field. A malformed URL must come back as an immediate red banner (a `422`) with *no* review row
   created; a valid one appears in the list with a `github` badge while the clone runs.

**Verify:** step 4 produced an `auto_approved` verdict, and `checkpoints.db` now exists in the
working directory.

**If it fails:** see [`OP-05-incident-runbook.md`](OP-05-incident-runbook.md). The most common
first-run failures are an unset `ANTHROPIC_API_KEY`, a model id that does not exist on the
account, and — for live intake — a private repository with a `GATE_GITHUB_TOKEN` that is
missing or lacks `contents:read` or `pull_requests:read`.

---

[Guide index](../index.md) · [OP-02 Configuration →](OP-02-configure.md)
