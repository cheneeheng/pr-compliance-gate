"""Customer records."""

import csv
import logging
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from acme.models import Customer

logger = logging.getLogger("acme.customers")
CACHE = Path("/var/cache/acme/customers.csv")


def all_customers(db: Session) -> list[Customer]:
    return list(db.scalars(select(Customer).order_by(Customer.id)))


def refresh_cache(db: Session) -> int:
    """Write all customers to a file, so that the back office loads them without the database."""
    customers = all_customers(db)
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    with CACHE.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["id", "name", "email", "address"])
        writer.writerows([c.id, c.name, c.email, c.address] for c in customers)
    return len(customers)


def change_email(db: Session, customer_id: int, email: str) -> Customer:
    customer = db.get_one(Customer, customer_id)
    customer.email = email
    db.commit()
    return customer
