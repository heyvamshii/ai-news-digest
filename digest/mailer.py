"""Send the newsletter from your own Gmail account over SMTP (with an app password).

Gmail sends it as you, so it passes Gmail's sender checks and lands in the inbox
(and shows in your Sent folder). Switching provider later means changing only this file.
"""

import re
import smtplib
import ssl
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formatdate, formataddr, make_msgid

from config import REQUEST_TIMEOUT

GMAIL_HOST = "smtp.gmail.com"
GMAIL_PORT = 465                      # SMTP over SSL

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_ANY_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*")


class EmailError(Exception):
    """Raised when the newsletter could not be sent."""


@dataclass(frozen=True)
class EmailSettings:
    sender: str                       # your Gmail address
    app_password: str                 # 16-character Google app password (not your normal password)
    sender_name: str
    recipients: tuple[str, ...]


def check_settings(settings: EmailSettings) -> None:
    """Fail early with a message that says exactly what is missing."""
    missing = [name for name, value in (("GMAIL_ADDRESS", settings.sender),
                                        ("GMAIL_APP_PASSWORD", settings.app_password),
                                        ("EMAIL_TO", settings.recipients)) if not value]
    if missing:
        raise EmailError(f"{', '.join(missing)} not set. Add them to .env (or to GitHub secrets).")
    bad = [a for a in (settings.sender, *settings.recipients) if not _EMAIL.match(a)]
    if bad:
        raise EmailError(f"Not a valid email address: {mask(bad)}")


def build_message(settings: EmailSettings, recipient: str, subject: str, html: str, text: str) -> EmailMessage:
    """One message per recipient, so nobody sees the other addresses."""
    message = EmailMessage()
    message["From"] = formataddr((settings.sender_name, settings.sender))
    message["To"] = recipient
    message["Subject"] = subject
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = make_msgid(domain=settings.sender.split("@")[-1])
    message.set_content(text)                         # plain-text part for old mail apps
    message.add_alternative(html, subtype="html")     # the newsletter itself
    return message


def _explain(exc: smtplib.SMTPException) -> str:
    code = getattr(exc, "smtp_code", None)
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return ("Gmail rejected the login: check GMAIL_ADDRESS and GMAIL_APP_PASSWORD "
                "(an app password, not your normal password; 2-Step Verification must be on)")
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return f"Gmail refused the recipient(s): {mask(list(exc.recipients))}"
    if code in (421, 450, 451, 452, 550) and b"limit" in (getattr(exc, "smtp_error", b"") or b"").lower():
        return "Gmail's daily sending limit was reached; it resets within 24 hours"
    detail = (getattr(exc, "smtp_error", b"") or b"").decode("utf-8", "replace")
    return redact(f"Gmail error {code or ''}: {detail or exc.__class__.__name__}".strip())


def _connect() -> smtplib.SMTP:
    return smtplib.SMTP_SSL(GMAIL_HOST, GMAIL_PORT, timeout=REQUEST_TIMEOUT,
                            context=ssl.create_default_context())


def send(settings: EmailSettings, subject: str, html: str, text: str,
         connect: Callable[[], smtplib.SMTP] = _connect) -> None:
    """Log in once, send each recipient their own copy."""
    check_settings(settings)
    try:
        with connect() as smtp:
            smtp.login(settings.sender, settings.app_password)
            for recipient in settings.recipients:
                smtp.send_message(build_message(settings, recipient, subject, html, text))
    except smtplib.SMTPException as exc:
        raise EmailError(_explain(exc)) from exc
    except OSError as exc:                            # DNS, timeout, connection refused
        raise EmailError(f"Could not reach Gmail: {exc.__class__.__name__}") from exc


def _mask_one(address: str) -> str:
    local, _, domain = address.partition("@")
    return f"{local[:2]}***@{domain}" if domain else f"{address[:2]}***"


def mask(addresses: Sequence[str]) -> str:
    """'jane.doe@gmail.com' -> 'ja***@gmail.com' so logs don't expose full addresses."""
    return ", ".join(_mask_one(a) for a in addresses)


def redact(text: str) -> str:
    """Mask every email address that appears inside free text."""
    return _ANY_EMAIL.sub(lambda m: _mask_one(m.group(0)), text)
