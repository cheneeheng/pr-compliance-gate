# HT-05 — How to add your own rules

[← Guide index](../index.md)

- **When:** your organization has rules that the predefined ones in `data/policies/` do not cover.
- **Prerequisites:** for the page, you can edit `.env` and restart the server. The command and the Python call
  need neither: see [HT-07](HT-07-review-without-the-page.md).

## Steps

1. Create a folder anywhere, for example `/etc/gate-rules`, and put a Markdown file in it:

   ```markdown
   # Privacy rules

   ## PRIV-01 — No tracking pixels

   A change must not load an image or a script from an advertising or analytics host.
   Severity is `block` when the host receives a user id, `warn` in other cases.
   ```

   Every `##` heading is one rule. The text below it is what the reviewer reads, so say what is
   forbidden and when it is `block`, `warn` or `info`. One file can hold many rules.

2. Name the folder in `.env`:

   ```bash
   GATE_EXTRA_POLICY_DIR=/etc/gate-rules
   ```

3. Restart the server.

Without the server, `pr-compliance-gate URL --rules /etc/gate-rules` does the same for one review: see
[HT-07](HT-07-review-without-the-page.md).

**Verify:** the log line `policies_loaded` lists your ids next to the predefined ones. A warning
`own_rules_not_read` names each subfolder and each file that is not `*.md`: rules in them are not used.

## Rule ids

An id is capital letters and digits in parts joined by `-`, and the last part is a number: `SEC-4`,
`PRIV-01`, `SOC2-01`, `ISO27001-01`, `GDPR-ART-05`. Each id is used once, also across the predefined
rules.

The id decides who checks the rule. Ids that start with `LIC-` go to the license specialist, all
others to the security specialist.

## When your rules are checked

On every pull request, next to the predefined ones, whatever the kind of change and the risk score. Each
of your rules gets a result of its own in the **Rules** panel: see
[HT-01](HT-01-review-a-pull-request.md#rules).

## If the server does not start

The error names the cause:

| Message | Fix |
|---|---|
| `the folder with your own rules … cannot be read` | The folder is missing or not readable. Correct the path. |
| `the folder with your own rules … holds no rule` | Put a `*.md` file directly in the folder. Subfolders and other file types are not read. |
| `… holds no rule` | The file has no `##` heading. Add a rule, or move the file out of the folder. |
| `heading '…' … has no policy id` | Start the heading with an id in the form above. |
| `… is not read as a rule` | A heading with an id has one `#` or more than two. Use two. |
| `… looks like a rule but is no heading` | A line in bold or underlined starts with an id that no rule has. Start it with `## `. If it only names something, such as a standard, write it as plain text. |
| `rule id … is used twice` | Give one of the two rules another id. |
| `policy file '…' is missing or unreadable` | The file cannot be opened, or is not UTF-8 text. |

---

[← HT-04 Read a verdict](HT-04-read-a-verdict.md) · [Guide index](../index.md) · [HT-06 Measure the judgements →](HT-06-measure-the-judgements.md)
