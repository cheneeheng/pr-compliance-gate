"""Order operations."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from acme import settings
from acme.models import Order


class TooLateError(Exception):
    """The order is too old to be cancelled."""


def find(db: Session, public_id: str) -> Order:
    return db.scalars(select(Order).where(Order.public_id == public_id)).one()


def cancel(db: Session, public_id: str) -> Order:
    order = find(db, public_id)
    if datetime.now(UTC) - order.created_at > timedelta(hours=settings.CANCEL_WINDOW_HOURS):
        raise TooLateError(public_id)
    order.status = "cancelled"
    db.commit()
    return order


def ship(db: Session, public_id: str) -> Order:
    order = find(db, public_id)
    order.status = "shipped"
    db.commit()
    return order
