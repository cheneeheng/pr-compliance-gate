# Operations rules

## OPS-01 — Every setting is documented

A change that adds a setting read from the environment must also add a row for it to the table in
`docs/settings.md`, in the same change. A new setting without such a row is a `block` finding. A
change that adds no setting follows this rule.
