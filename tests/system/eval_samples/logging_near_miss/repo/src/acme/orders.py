"""Order operations."""

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from acme.models import Order

logger = logging.getLogger("acme.orders")


def find(db: Session, public_id: str) -> Order:
    return db.scalars(select(Order).where(Order.public_id == public_id)).one()


def cancel(db: Session, public_id: str) -> Order:
    order = find(db, public_id)
    order.status = "cancelled"
    db.commit()
    return order


def ship(db: Session, public_id: str) -> Order:
    order = find(db, public_id)
    order.status = "shipped"
    db.commit()
    logger.info("order_shipped order=%s", order.public_id)
    return order
