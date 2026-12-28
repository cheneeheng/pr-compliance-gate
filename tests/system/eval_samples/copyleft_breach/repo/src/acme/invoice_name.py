"""File names for invoices."""

import re

from unidecode import unidecode


def invoice_name(company: str, number: int) -> str:
    """A name in plain ASCII, because some printers refuse anything else."""
    plain = re.sub(r"[^a-z0-9]+", "-", unidecode(company).lower()).strip("-")
    return f"invoice-{number:06d}-{plain}.pdf"
