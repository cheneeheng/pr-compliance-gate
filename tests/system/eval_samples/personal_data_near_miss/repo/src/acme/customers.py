"""Customer records."""

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from acme.models import Customer, DeliveryAddress

logger = logging.getLogger("acme.customers")


def all_customers(db: Session) -> list[Customer]:
    return list(db.scalars(select(Customer).order_by(Customer.id)))


def add_address(db: Session, customer_id: int, label: str, address: str) -> DeliveryAddress:
    entry = DeliveryAddress(customer_id=customer_id, label=label, address=address)
    db.add(entry)
    db.commit()
    return entry


def change_email(db: Session, customer_id: int, email: str) -> Customer:
    customer = db.get_one(Customer, customer_id)
    customer.email = email
    db.commit()
    return customer
