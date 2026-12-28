"""Mail to customers, sent through the shop's own mail server."""

import smtplib
from email.message import EmailMessage

from acme import settings


def send(recipient: str, subject: str, body: str) -> None:
    message = EmailMessage()
    message["From"] = "orders@acme.example"
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(body)
    with smtplib.SMTP_SSL(settings.SMTP_HOST, timeout=20) as server:
        server.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
        server.send_message(message)
