# Development

[← Guide index](index.md)

For somebody who changes the gate itself. `CLAUDE.md` in the repository root holds the rules of the code base
and the reasons behind them.

## Set up

```bash
uv sync --extra dev --extra semgrep
uv run pre-commit install                 # ruff check + format on commit, once per clone
```

## How a review runs

```mermaid
flowchart TD
    source{"PRSource adapter<br/>fixture ∥ GitHub REST"} --> intake
    intake(["intake<br/>the PR is already loaded"]) --> retrieve["retrieve_policy<br/>every rule, each still undecided"]
    retrieve -->|"load failed:<br/>pr_too_large,<br/>source_unavailable"| human
    retrieve --> classify["classify<br/>Haiku"]
    classify --> risk["risk_score<br/>Haiku, for information"]
    risk -->|"at any score"| specialists

    subgraph specialists ["specialists — Sonnet, parallel, timeout-wrapped"]
        direction LR
        security["security"]
        licensing["license"]
    end

    specialists --> reconcile{"reconcile<br/>a result for every rule,<br/>pure-Python ladder"}

    reconcile -->|"COST GATE<br/>needs more context<br/>and loop budget remains"| investigate
    reconcile -->|"blocking finding or scan hit, timeout,<br/>cut diff, unknown rule, failed investigation,<br/>budget exhausted, disagreement,<br/>or a person asked for more"| human
    reconcile -->|"every rule passed or warning"| verdict

    investigate["investigate<br/>Agent SDK sub-agent<br/>4 read-only sandboxed tools<br/>read_file · grep_repo · list_dir · run_semgrep<br/>hard turn / tool / byte budgets"] --> specialists

    human["human_gate<br/>LangGraph interrupt"] -->|"approve, reject"| verdict
    human -->|"request_info"| investigate

    verdict(["verdict<br/>auto_approved, approved, rejected"])

    classDef cheap fill:#d7ead0,stroke:#4b8b3b,color:#152e10
    classDef paid fill:#fbe3c6,stroke:#c07a25,color:#3d2607
    classDef person fill:#d5e3f7,stroke:#3a6ea5,color:#0f2337

    class source,intake,classify,retrieve,risk,reconcile,verdict cheap
    class security,licensing,investigate paid
    class human person
```

Green is cheap: Haiku, retrieval, and routing in plain Python. Orange is where most of the money goes: the
Sonnet specialists, which run on every pull request, and the Agent SDK investigator, which runs only
behind the cost gate. A review with no open question makes four model calls: two Haiku and two Sonnet.

- The page, the command and the Python function run this same graph. Without the page nobody is asked: the
  review ends at the human gate, and its results are the answer.
- `reconcile` picks the route and gives each rule its result in plain Python, never with a model. The rules
  for both are in the [reference](reference.md#routing-rules).
- On the page a pull request that could not be loaded goes straight to a person, because there is nothing to
  pay a model for. It still runs through the graph, so it is stored and traced like any other. The command and
  the function report the cause instead.
- On the page every step is checkpointed to SQLite, so a review can wait for a person across a restart.
- Spans are exported over OTLP when an address is set: [monitoring](operations/OP-04-monitoring.md#traces).

`examples/demo.py` narrates the three samples and one live pull request:
[HT-03](how-to/HT-03-run-the-demo-script.md).

## Check a change

```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy src
uv run pytest --cov                       # no API calls, no network; fails below 100% of src/gate
```

`tests/unit` is pure logic. `tests/integration` wires real components with the model, SDK and HTTP
boundaries stubbed: GitHub answers are hand-captured JSON, and the clone runs against a local bare repository.
`tests/system` holds the checks that need the network or spend money, which neither the default run nor the
coverage counts:

```bash
uv run pytest -m "network and not llm"    # live GitHub intake: free, no token needed
uv run pytest -m llm                      # the real pipeline on the samples: PAID, needs a key
uv run python tests/system/measure_judgements.py   # shows its cost, and spends only with --max-usd
```

The last one is explained in [HT-06](how-to/HT-06-measure-the-judgements.md).

## Build and publish

`uv build` makes a wheel that holds the rules, the samples and the page, so an installed copy runs without
a checkout. The package is not on PyPI. To publish it, rename `.github/workflows/publish.yml.disabled` to `.yml`
and do the one-time Trusted Publishing setup that its header describes.

## Left out on purpose

- Writing to GitHub, such as comments or labels. The token only reads.
- Starting by itself when a pull request opens. The gate is asked, and a script can run the command.
- Login, several users and hosting.
- Syncing rules across an organization. Rules are files, which can be shared already.
- Finding rules by text similarity. A rule that is left out looks the same as one that passed. Look at it
  again only when all rules together no longer fit beside the diff.
