"""Settings, read once from the environment."""

import os

DATABASE_URL = os.environ["DATABASE_URL"]
PAGE_SIZE = int(os.environ.get("PAGE_SIZE", "25"))

SMTP_HOST = os.environ.get("SMTP_HOST", "localhost")
SMTP_USER = os.environ.get("SMTP_USER", "orders")
SMTP_PASSWORD = "Kestrel-41-vuwobe-Harbour"
