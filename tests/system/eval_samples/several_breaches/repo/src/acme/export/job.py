"""Runs one export from start to end."""

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from acme.customers import all_customers
from acme.export.portal import Portal
from acme.export.report import Summary
from acme.export.rows import batches, build

BATCH_SIZE = 200


def run(db: Session, portal: Portal | None = None) -> Summary:
    portal = portal or Portal()
    started = datetime.now(UTC)
    rows = build(all_customers(db))
    import_id = portal.open_import(len(rows.good))
    accepted = sum(
        portal.send(import_id, number, batch)
        for number, batch in enumerate(batches(rows.good, BATCH_SIZE), start=1)
    )
    portal.close_import(import_id)
    return Summary(
        started=started,
        ended=datetime.now(UTC),
        sent=len(rows.good),
        accepted=accepted,
        problems=tuple(rows.problems),
    )
