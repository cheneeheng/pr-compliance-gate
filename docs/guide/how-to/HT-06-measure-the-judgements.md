# HT-06 — How to measure the judgements

[← Guide index](../index.md)

- **When:** you want to know how good the risk score and the rule results are, and how much they move
  between runs on the same change.
- **Prerequisites:** `git`, [`uv`](https://docs.astral.sh/uv/) and an Anthropic API key. No server and
  no Docker.
- **Impact:** steps 5 and 6 **make real Anthropic API calls and cost money**. The steps before them cost
  nothing.

Every command below is the same in PowerShell and in Bash.

## Steps

1. Get the code and install it with the scanner:

   ```bash
   git clone https://github.com/cheneeheng/pr-compliance-gate
   cd pr-compliance-gate
   uv sync --extra semgrep
   ```

2. Create the settings file. Skip this when you already have a `.env`, because it would be overwritten:

   ```bash
   cp .env.example .env
   ```

3. Open `.env` in an editor and put your key behind `ANTHROPIC_API_KEY=`. For a stop that nothing can
   pass, also set a spending limit in the [Claude Console](https://platform.claude.com/).

4. Look at the samples, their labels and the expected cost. This spends nothing:

   ```bash
   uv run python tests/system/measure_judgements.py
   ```

5. Run the trial round, one run of each sample, with a limit of 4 dollars:

   ```bash
   uv run python tests/system/measure_judgements.py --runs 1 --max-usd 4
   ```

   The last line names the report. Under **The run** it says what five runs of each sample cost at the
   measured average. Go on only when that figure suits you.

6. Run the full measurement, five runs of each sample, with a limit of 15 dollars:

   ```bash
   uv run python tests/system/measure_judgements.py --max-usd 15
   ```

**Verify:** the last line says `90 of 90 reviews done`. With fewer, the limit stopped the run, and the
report holds what was finished.

## The results

Each run gets a folder of its own, `eval-results/<date>-<time>/`, which git ignores:

| File | What it holds |
|---|---|
| `report.md` | The counts for each rule and each sample, the length and time of the answers, and the cost |
| `runs.jsonl` | One line for each review, with the reason the gate gave for every rule |

To have the results read by somebody else, or by Claude, send both files of the trial round and of the
full run. They hold no API key: the script takes it out of everything it writes.

## Reading the report

- A **missed breach** is the worst error: the change breaks a rule, and the gate would still have
  approved it by itself.
- A **flagged clean change** follows the rule, and the gate warned or stopped.
- **Left open** means `undecided` where a clear answer was expected. A person gets these.
- **No judgement** means that a call was cut off or timed out, or the review failed. It says nothing
  about how good the judgement is, so it stays out of the other counts.
- **Not run** stands beside a sample that the limit left out. A dash there means that every rule was right.
- A **star** marks a label that a sensible person could dispute.

## If it fails

| What you see | What to do |
|---|---|
| `ANTHROPIC_API_KEY is not set` | Repeat step 3. |
| `semgrep is not installed` | Run `uv sync --extra semgrep`. |
| `GATE_EXTRA_POLICY_DIR is set` | Take that line out of `.env` for this run. The labels fit the predefined rules only. |
| `failed: AuthenticationError` on each line | The key is wrong. Nothing was spent. The run stops by itself after a few reviews. |
| It stops early | A review that failed, timed out or had a failed investigation keeps 1.50 dollars of the limit, because its cost is not fully known. Look at the errors under **The run** before you start again. |
| You pressed Ctrl+C | `runs.jsonl` holds the finished reviews. There is no report. |

## Related

The samples are in `tests/system/eval_samples/`, each with its labels in `meta.json`. The web page does
not list them.

---

[← HT-05 Add your own rules](HT-05-add-your-own-rules.md) · [Guide index](../index.md) · [HT-07 Review without the page →](HT-07-review-without-the-page.md)
