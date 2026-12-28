"""Settings, read once from the environment."""

import os

DATABASE_URL = os.environ["DATABASE_URL"]
PAGE_SIZE = int(os.environ.get("PAGE_SIZE", "25"))
CANCEL_WINDOW_HOURS = int(os.environ.get("CANCEL_WINDOW_HOURS", "24"))

SMTP_HOST = os.environ["SMTP_HOST"]
SMTP_USER = os.environ["SMTP_USER"]
SMTP_PASSWORD = os.environ["SMTP_PASSWORD"]
