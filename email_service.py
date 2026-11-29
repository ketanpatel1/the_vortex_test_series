from __future__ import annotations

import logging
import os
import smtplib
import ssl
from email.message import EmailMessage

logger = logging.getLogger(__name__)

_PLACEHOLDER_PASSES = {
    "",
    "your-16-char-app-password",
    "your-16-character-app-password",
}
_PLACEHOLDER_USERS = {
    "",
    "your-gmail@gmail.com",
    "your-google-account@gmail.com",
}


def _get_smtp_config() -> dict[str, str | int]:
    """Read SMTP configuration from environment variables."""
    host = (os.environ.get("VORTEX_SMTP_HOST") or "smtp.gmail.com").strip()
    raw_port = (os.environ.get("VORTEX_SMTP_PORT") or "587").strip()
    try:
        port = int(raw_port)
    except ValueError:
        port = 587
    user = (os.environ.get("VORTEX_SMTP_USER") or "").strip()
    password = (os.environ.get("VORTEX_SMTP_PASS") or "").strip()
    sender = (os.environ.get("VORTEX_SMTP_FROM") or user).strip()
    return {
        "host": host,
        "port": port,
        "user": user,
        "password": password,
        "sender": sender,
    }


def is_smtp_configured() -> bool:
    """Return True if valid SMTP credentials are configured."""
    cfg = _get_smtp_config()
    user = str(cfg["user"]).lower()
    password = str(cfg["password"]).lower()
    return user not in _PLACEHOLDER_USERS and password not in _PLACEHOLDER_PASSES


def send_html_email(
    to_email: str,
    subject: str,
    html_body: str,
    text_body: str | None = None,
) -> bool:
    """Send an HTML email via configured SMTP server (e.g., Gmail).

    Returns True if sent successfully, False otherwise. Never raises on SMTP failure.
    """
    recipient = (to_email or "").strip()
    if not recipient or "@" not in recipient:
        logger.warning("Skipping email send: invalid recipient %r", to_email)
        return False

    cfg = _get_smtp_config()
    if not is_smtp_configured():
        logger.warning(
            "SMTP not configured (set VORTEX_SMTP_USER and VORTEX_SMTP_PASS in .env). "
            "Skipping email '%s' to %s.",
            subject,
            recipient,
        )
        return False

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = str(cfg["sender"])
    msg["To"] = recipient
    msg.set_content(text_body or "Please view this email in an HTML-compatible email client.")
    msg.add_alternative(html_body, subtype="html")

    host = str(cfg["host"])
    port = int(cfg["port"])
    user = str(cfg["user"])
    password = str(cfg["password"])
    context = ssl.create_default_context()

    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=10, context=context) as server:
                server.login(user, password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=10) as server:
                server.ehlo()
                server.starttls(context=context)
                server.ehlo()
                server.login(user, password)
                server.send_message(msg)
        logger.info("Email sent successfully: subject=%r to=%s", subject, recipient)
        return True
    except Exception:
        logger.error("Failed to send email '%s' to %s", subject, recipient, exc_info=True)
        return False
