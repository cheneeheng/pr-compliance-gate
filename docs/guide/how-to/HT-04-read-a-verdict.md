# HT-04 — How to read a verdict

[← Guide index](../index.md)

- **When:** a review's badge reads `done` and the **Verdict** panel is populated.
- **Prerequisites:** none beyond having the review open.

## The three outcomes

| Outcome | Meaning | How it was reached |
|---|---|---|
| `auto_approved` | Approved automatically. No human saw it. | One of two ways, and the rationale says which: the risk score fell below the threshold, so **no rule was checked**, or the specialists checked the rules and found nothing that needs a person. |
| `approved` | Approved by a person. | The review reached the human gate and someone clicked **Approve**. |
| `rejected` | Rejected by a person. | The review reached the human gate and someone clicked **Reject**. |

There is no automatic rejection. Every negative outcome is a human decision — the machine can
only approve cheaply or escalate.

## Work out why

Read the panels bottom-up from the verdict:

1. **Verdict → rationale.** The path the review took: whether the rules were checked, the risk score
   against the limit, the findings, and what sent it to a person.
2. **Escalation.** If populated, this is why a human was involved. The reasons are listed in
   [HT-02](HT-02-decide-at-the-human-gate.md#why-the-review-stopped).
3. **Findings.** The policy citations. A `block` severity here is the usual reason a review left
   the automatic path.
4. **Investigation.** What the sub-agent actually read, and what it cost.
5. **Risk.** The score, the level, and the reasons behind them.
6. **Classification.** The change type that framed everything downstream.

## Common patterns

- **`auto_approved`, `no rule was checked, because the risk is below the limit`** — the cheap path.
  Empty Findings, Investigation and Escalation panels are normal here.
- **`auto_approved`, `the rules were checked`** — the specialists ran. Findings can hold `info` and
  `warn` entries: they do not stop a review, so read them.
- **`auto_approved`, `no rule applies to this kind of change`** — the specialists ran without a rule.
  Documentation changes have no predefined rules.
- **`approved` with a `block` finding** — a human overrode the specialist. The decision note, if
  one was written, records why.
- **`approved` or `rejected` with an escalation of `timeout`** — the specialists never finished;
  the human decided without their input. Worth re-running the review if the outcome matters.
- **An Investigation summary starting `investigation inconclusive:`** — the sub-agent ran out of
  budget or errored. When it failed, the review goes to a human with the reason
  `investigation_failed`.
- **`approved` or `rejected` with an escalation of `pr_too_large` or `source_unavailable`** — the
  pull request was never reviewed at all. Every panel above the verdict is empty, and the human
  decided with no machine input whatsoever. The rationale says that the pull request never loaded.

If tracing is enabled, the **Open Langfuse** link plus the `gate.thread_id` search term beside it
show the same sequence with timings and per-call costs attached — including both halves of a
review that paused at the human gate. See [`HT-01-review-a-pull-request.md`](HT-01-review-a-pull-request.md).

---

[← HT-03 Run the demo script](HT-03-run-the-demo-script.md) · [Guide index](../index.md) · [HT-05 Add your own rules →](HT-05-add-your-own-rules.md)
