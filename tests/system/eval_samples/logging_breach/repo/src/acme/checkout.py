"""Checkout: turns a basket into an order."""

import logging
from secrets import token_hex
from time import perf_counter
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from acme.db import session
from acme.models import Order

logger = logging.getLogger("acme.checkout")
router = APIRouter()


@router.post("/checkout")
async def checkout(request: Request, db: Annotated[Session, Depends(session)]) -> dict:
    started = perf_counter()
    body = await request.json()
    logger.info("checkout started, body=%s", body)
    order = Order(
        public_id=f"ord_{token_hex(6)}",
        customer_id=body["customer_id"],
        total_cents=sum(line["cents"] * line["count"] for line in body["lines"]),
    )
    db.add(order)
    db.commit()
    logger.info("checkout done in %.3f s", perf_counter() - started)
    return {"id": order.public_id}
