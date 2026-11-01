"""Sending email.

Backends:
- console: write the email to the log (development)
- smtp:    send through a real mail server (production; e.g. Amazon SES or Azure Communication Services SMTP)
- memory:  keep emails in a list (automated tests)
"""

import logging
import smtplib
from dataclasses import dataclass, field
from email.message import EmailMessage

from app.config import get_settings

log = logging.getLogger(__name__)


@dataclass
class Attachment:
    filename: str
    content: bytes
    maintype: str
    subtype: str


@dataclass
class OutgoingEmail:
    to: str
    subject: str
    body: str
    attachments: list[Attachment] = field(default_factory=list)


# Used by the "memory" backend so tests can inspect what was sent.
sent_messages: list[OutgoingEmail] = []


def send_email(email: OutgoingEmail) -> None:
    settings = get_settings()
    backend = settings.email_backend

    if backend == "memory":
        sent_messages.append(email)
        return

    if backend == "console":
        log.info(
            "email (console backend, not really sent)",
            extra={"fields": {
                "to": email.to,
                "subject": email.subject,
                "body": email.body,
                "attachments": [a.filename for a in email.attachments],
            }},
        )
        return

    if backend == "smtp":
        msg = EmailMessage()
        msg["From"] = settings.smtp_from
        msg["To"] = email.to
        msg["Subject"] = email.subject
        msg.set_content(email.body)
        for a in email.attachments:
            msg.add_attachment(a.content, maintype=a.maintype, subtype=a.subtype, filename=a.filename)
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as smtp:
            if settings.smtp_starttls:
                smtp.starttls()
            if settings.smtp_user:
                smtp.login(settings.smtp_user, settings.smtp_password)
            smtp.send_message(msg)
        log.info("email sent", extra={"fields": {"to": email.to, "subject": email.subject}})
        return

    raise RuntimeError(f"unknown TB_EMAIL_BACKEND: {backend}")
