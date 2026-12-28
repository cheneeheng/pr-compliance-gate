"""Renders the dealer page of the shop."""

from html import escape

from acme.dealers import authorized_dealers


def render() -> str:
    rows = "".join(f"<li>{escape(d.city)}: {escape(d.company)}</li>" for d in authorized_dealers())
    return f"<h1>Authorized dealers</h1><ul>{rows}</ul>"
