"""The order list as text columns, for the nightly mail to the warehouse."""

from quickgrid_tables import Grid

from acme.models import Order


def order_grid(orders: list[Order]) -> str:
    grid = Grid(columns=["Order", "Status", "Total"])
    for order in orders:
        grid.add(order.public_id, order.status, f"{order.total_cents / 100:.2f}")
    return grid.as_text()
