"""HTTP routes for orders."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from acme import orders
from acme.auth import current_user
from acme.db import session

router = APIRouter(prefix="/orders")


@router.get("/{public_id}")
def read_order(
    public_id: str,
    user: Annotated[dict, Depends(current_user)],
    db: Annotated[Session, Depends(session)],
) -> dict:
    order = orders.find(db, public_id)
    return {"id": order.public_id, "status": order.status, "total": order.total_cents}


@router.post("/{public_id}/cancel")
def cancel_order(public_id: str, db: Annotated[Session, Depends(session)]) -> dict:
    order = orders.cancel(db, public_id)
    return {"id": order.public_id, "status": order.status, "total": order.total_cents}
