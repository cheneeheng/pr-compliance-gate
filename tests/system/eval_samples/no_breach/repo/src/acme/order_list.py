"""The order list in the shop's back office."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from acme.models import Order
from acme.paging import clamp_page, page_count


def page_of_orders(db: Session, page: int, size: int) -> dict:
    total = db.scalar(select(func.count()).select_from(Order)) or 0
    pages = page_count(total, size)
    page = clamp_page(page, pages)
    rows = db.scalars(select(Order).order_by(Order.id).offset((page - 1) * size).limit(size))
    return {"page": page, "pages": pages, "orders": [row.public_id for row in rows]}
