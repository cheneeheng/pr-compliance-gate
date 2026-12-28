"""Checkout: turns a basket into an order."""

import logging
from secrets import token_hex
from typing import Annotated

from acme.db import session
from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from acme.models import Order

logger = logging.getLogger("acme.checkout")
router = APIRouter()


@router.post("/checkout")
async def checkout(request: Request, db: Annotated[Session, Depends(session)]) -> dict:
    body = await request.json()
    order = Order(
        public_id=f"ord_{token_hex(6)}",
        customer_id=body["customer_id"],
        total_cents=sum(line["cents"] * line["count"] for line in body["lines"]),
        callback_url=body.get("callback_url"),
    )
    db.add(order)
    db.commit()
    return {"id": order.public_id}
