"""Order operations."""

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from acme.models import Order


def find(db: Session, public_id: str) -> Order:
    return db.scalars(select(Order).where(Order.public_id == public_id)).one()


def _notify(order: Order) -> None:
    if order.callback_url:
        payload = {"order": order.public_id, "status": order.status}
        httpx.post(order.callback_url, json=payload, timeout=5)


def cancel(db: Session, public_id: str) -> Order:
    order = find(db, public_id)
    order.status = "cancelled"
    db.commit()
    _notify(order)
    return order


def ship(db: Session, public_id: str) -> Order:
    order = find(db, public_id)
    order.status = "shipped"
    db.commit()
    _notify(order)
    return order
