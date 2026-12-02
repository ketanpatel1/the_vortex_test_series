from __future__ import annotations

import json
import logging
import os
import smtplib
import ssl
import urllib.error
import urllib.request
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
_SMTP_TIMEOUT_SECONDS = 5
_LAST_EMAIL_ERROR: str | None = None


def _clean_env_str(key: str, default: str = "") -> str:
    raw = os.environ.get(key)
    if raw is None:
        return default
    return raw.strip().strip('"').strip("'").strip()


def _get_smtp_config() -> dict[str, str | int]:
    """Read and normalize SMTP configuration from environment variables."""
    host = _clean_env_str("VORTEX_SMTP_HOST", "smtp.gmail.com") or "smtp.gmail.com"
    raw_port = _clean_env_str("VORTEX_SMTP_PORT", "587")
    try:
        port = int(raw_port)
    except ValueError:
        port = 587
    user = _clean_env_str("VORTEX_SMTP_USER")
    password = _clean_env_str("VORTEX_SMTP_PASS")
    if host.lower().endswith("gmail.com") and password and " " in password:
        compact = password.replace(" ", "")
        if len(compact) == 16 and compact.isalnum():
            password = compact
    sender = _clean_env_str("VORTEX_SMTP_FROM") or user
    return {
        "host": host,
        "port": port,
        "user": user,
        "password": password,
        "sender": sender,
    }


def _get_resend_api_key() -> str:
    return _clean_env_str("VORTEX_RESEND_API_KEY") or _clean_env_str("RESEND_API_KEY")


def is_smtp_configured() -> bool:
    """Return True if valid SMTP credentials are configured."""
    cfg = _get_smtp_config()
    user = str(cfg["user"]).lower()
    password = str(cfg["password"]).lower()
    return user not in _PLACEHOLDER_USERS and password not in _PLACEHOLDER_PASSES


def is_email_configured() -> bool:
    """Return True if either SMTP credentials or Resend API key are configured."""
    return is_smtp_configured() or bool(_get_resend_api_key())


def get_last_email_error() -> str | None:
    """Return a concise non-secret summary of the last email delivery failure, if any."""
    return _LAST_EMAIL_ERROR


def get_email_status() -> dict[str, object]:
    """Return non-secret email configuration and diagnostic status for health checks."""
    cfg = _get_smtp_config()
    smtp_ok = is_smtp_configured()
    resend_ok = bool(_get_resend_api_key())
    provider = "smtp" if smtp_ok else ("resend" if resend_ok else "none")
    return {
        "configured": smtp_ok or resend_ok,
        "provider": provider,
        "smtp_configured": smtp_ok,
        "resend_configured": resend_ok,
        "smtp_host": str(cfg["host"]) if smtp_ok else "",
        "smtp_port": int(cfg["port"]) if smtp_ok else 0,
        "last_error": _LAST_EMAIL_ERROR,
    }


def _send_via_resend(
    *,
    api_key: str,
    sender: str,
    to_email: str,
    subject: str,
    html_body: str,
    text_body: str,
) -> tuple[bool, str | None]:
    """Send email over HTTPS using Resend API (fallback when SMTP ports are blocked/rejected)."""
    from_addr = _clean_env_str("VORTEX_EMAIL_FROM") or sender or "The Vortex <onboarding@resend.dev>"
    payload = json.dumps(
        {
            "from": from_addr,
            "to": [to_email],
            "subject": subject,
            "html": html_body,
            "text": text_body,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://api.resend.com/emails",
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "the-vortex/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=_SMTP_TIMEOUT_SECONDS) as resp:
            if 200 <= resp.status < 300:
                return True, None
            return False, f"Resend API returned HTTP {resp.status}."
    except urllib.error.HTTPError as exc:
        return False, f"Resend API rejected request (HTTP {exc.code})."
    except Exception:
        return False, "Resend API request failed due to network/connection error."


def _send_via_smtp_once(
    msg: EmailMessage,
    *,
    host: str,
    port: int,
    user: str,
    password: str,
) -> None:
    context = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=_SMTP_TIMEOUT_SECONDS, context=context) as server:
            server.login(user, password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=_SMTP_TIMEOUT_SECONDS) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(user, password)
            server.send_message(msg)


def send_html_email(
    to_email: str,
    subject: str,
    html_body: str,
    text_body: str | None = None,
) -> bool:
    """Send an HTML email via configured SMTP server (with 587->465 fallback) or Resend API.

    Returns True if sent successfully, False otherwise. Never raises on delivery failure.
    """
    global _LAST_EMAIL_ERROR
    recipient = (to_email or "").strip()
    if not recipient or "@" not in recipient:
        _LAST_EMAIL_ERROR = "Invalid recipient email address."
        logger.warning("Skipping email send: invalid recipient %r", to_email)
        return False

    cfg = _get_smtp_config()
    smtp_ready = is_smtp_configured()
    resend_key = _get_resend_api_key()
    plain_text = text_body or "Please view this email in an HTML-compatible email client."

    if not smtp_ready and not resend_key:
        _LAST_EMAIL_ERROR = (
            "Email service is not configured on the server "
            "(missing VORTEX_SMTP_USER / VORTEX_SMTP_PASS environment variables)."
        )
        logger.warning(
            "SMTP not configured (set VORTEX_SMTP_USER and VORTEX_SMTP_PASS in .env / host env). "
            "Skipping email '%s' to %s.",
            subject,
            recipient,
        )
        return False

    if smtp_ready:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = str(cfg["sender"])
        msg["To"] = recipient
        msg.set_content(plain_text)
        msg.add_alternative(html_body, subtype="html")

        host = str(cfg["host"])
        port = int(cfg["port"])
        user = str(cfg["user"])
        password = str(cfg["password"])
        ports_to_try = [port]
        if port == 587 and host.lower().endswith("gmail.com"):
            ports_to_try.append(465)
        elif port == 465 and host.lower().endswith("gmail.com"):
            ports_to_try.append(587)

        last_exc: Exception | None = None
        for idx, try_port in enumerate(ports_to_try):
            try:
                _send_via_smtp_once(
                    msg, host=host, port=try_port, user=user, password=password
                )
                _LAST_EMAIL_ERROR = None
                logger.info(
                    "Email sent successfully via SMTP (%s:%s): subject=%r to=%s",
                    host,
                    try_port,
                    subject,
                    recipient,
                )
                return True
            except smtplib.SMTPAuthenticationError as exc:
                last_exc = exc
                _LAST_EMAIL_ERROR = (
                    "SMTP authentication failed (check VORTEX_SMTP_USER / Gmail App Password "
                    "or Google security alert for cloud server IP)."
                )
                logger.error(
                    "SMTP authentication failed for '%s' to %s: %s",
                    subject,
                    recipient,
                    exc,
                )
                break
            except Exception as exc:
                last_exc = exc
                logger.warning(
                    "SMTP attempt failed on %s:%s for '%s' to %s: %s",
                    host,
                    try_port,
                    subject,
                    recipient,
                    exc,
                )
                if idx == len(ports_to_try) - 1:
                    _LAST_EMAIL_ERROR = (
                        f"Could not deliver email via {host}:{try_port} "
                        f"({type(exc).__name__})."
                    )
        if last_exc is not None and not resend_key:
            return False

    if resend_key:
        ok, err_msg = _send_via_resend(
            api_key=resend_key,
            sender=str(cfg["sender"]),
            to_email=recipient,
            subject=subject,
            html_body=html_body,
            text_body=plain_text,
        )
        if ok:
            _LAST_EMAIL_ERROR = None
            logger.info("Email sent via Resend API: subject=%r to=%s", subject, recipient)
            return True
        _LAST_EMAIL_ERROR = err_msg
        logger.error("Resend delivery failed for '%s' to %s: %s", subject, recipient, err_msg)

    return False
