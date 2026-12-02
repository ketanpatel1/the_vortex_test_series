from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import mongomock
import pytest

os.environ["VORTEX_SKIP_DB_INIT"] = "1"

import app as vortex_app  # noqa: E402
import db  # noqa: E402
import email_service  # noqa: E402

CSRF_RE = re.compile(r'name="csrf_token"\s+value="([^"]+)"')


def _extract_csrf(html: str) -> str:
    match = CSRF_RE.search(html)
    assert match is not None, "CSRF token missing from form"
    return match.group(1)


@pytest.fixture(autouse=True)
def mock_mongodb():
    """Provide an isolated in-memory MongoDB client for every test."""
    vortex_app._LOGIN_FAILURES.clear()
    client = mongomock.MongoClient()
    db.set_client(client, db_name="vortex_test_suite")
    db.init_db()
    yield client
    db.reset_client()
    vortex_app._LOGIN_FAILURES.clear()


def test_get_user_by_identifier_email_and_mobile():
    user = db.create_user(
        full_name="Jay Patel",
        email="Jay@Example.com",
        password="Password123",
        phone="9876543210",
    )
    by_email = db.get_user_by_identifier("jay@example.com")
    by_phone = db.get_user_by_identifier("+91 9876543210")
    assert by_email is not None and by_email["id"] == user["id"]
    assert by_phone is not None and by_phone["id"] == user["id"]
    assert db.get_user_by_identifier("missing@example.com") is None


def test_password_reset_token_lifecycle():
    user = db.create_user(
        full_name="Reset User",
        email="reset@example.com",
        password="OldPassword1",
        phone="9876543211",
    )

    raw_token = db.create_password_reset_token(user["id"], ttl_minutes=30)
    assert raw_token

    found = db.get_valid_password_reset_user(raw_token)
    assert found is not None and found["id"] == user["id"]

    # Consume token and update password
    updated = db.consume_password_reset_token(raw_token, "NewPassword1")
    assert updated is not None and updated["id"] == user["id"]

    # Token cannot be reused
    assert db.get_valid_password_reset_user(raw_token) is None
    assert db.consume_password_reset_token(raw_token, "AnotherPass1") is None

    # Authentication works with new password only
    assert db.authenticate_user("reset@example.com", "OldPassword1") is None
    assert db.authenticate_user("reset@example.com", "NewPassword1") is not None


def test_expired_password_reset_token_is_rejected():
    user = db.create_user(
        full_name="Expired User",
        email="expired@example.com",
        password="Password123",
        phone="9876543212",
    )
    raw_token = db.create_password_reset_token(user["id"], ttl_minutes=30)
    expired_time = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    db.get_db()["password_resets"].update_one(
        {"user_id": user["id"]},
        {"$set": {"expires_at": expired_time}},
    )
    assert db.get_valid_password_reset_user(raw_token) is None
    assert db.consume_password_reset_token(raw_token, "NewPassword1") is None


def test_register_sends_welcome_email():
    client = vortex_app.app.test_client()
    get_res = client.get("/register")
    csrf = _extract_csrf(get_res.get_data(as_text=True))

    captured_tokens: list[str] = []

    def _capture_welcome(*, to_email: str, subject: str, html_body: str, text_body: str | None = None) -> bool:
        assert to_email == "welcome@example.com"
        assert "Welcome" in subject
        assert "Welcome Tester" in html_body
        match = re.search(r"http://localhost/verify-email/([A-Za-z0-9_\-]+)", html_body)
        if match:
            captured_tokens.append(match.group(1))
        return True

    with patch.object(email_service, "send_html_email", side_effect=_capture_welcome) as mock_send:
        post_res = client.post(
            "/register",
            data={
                "csrf_token": csrf,
                "full_name": "Welcome Tester",
                "email": "welcome@example.com",
                "phone": "9876543213",
                "password": "Password123",
                "confirm_password": "Password123",
            },
            follow_redirects=False,
        )
        assert post_res.status_code == 302
        assert "/verify-pending" in post_res.headers["Location"]
        mock_send.assert_called_once()

    pending_page = client.get(post_res.headers["Location"])
    assert pending_page.status_code == 200
    pending_html = pending_page.get_data(as_text=True)
    assert "Please check your email" in pending_html
    assert "welcome@example.com" in pending_html

    assert len(captured_tokens) == 1
    token = captured_tokens[0]

    created = db.get_user_by_email("welcome@example.com")
    assert created is not None
    assert created["is_verified"] is False

    # Login before verification must be blocked with 403
    login_get = client.get("/login")
    csrf_login = _extract_csrf(login_get.get_data(as_text=True))
    blocked = client.post(
        "/login",
        data={
            "csrf_token": csrf_login,
            "identifier": "welcome@example.com",
            "password": "Password123",
        },
    )
    assert blocked.status_code == 403
    blocked_html = blocked.get_data(as_text=True)
    assert "not verified yet" in blocked_html.lower()
    assert "Resend verification email" in blocked_html

    # Clicking the verification link marks user verified and shows thank-you page
    verify_res = client.get(f"/verify-email/{token}")
    assert verify_res.status_code == 200
    verify_html = verify_res.get_data(as_text=True)
    assert "Thanks for verifying!" in verify_html
    assert "Welcome Tester" in verify_html
    assert "welcome@example.com" in verify_html
    assert f"#{created['id']}" in verify_html
    assert "/login" in verify_html
    assert "/register" in verify_html

    verified_user = db.get_user_by_email("welcome@example.com")
    assert verified_user is not None
    assert verified_user["is_verified"] is True

    # Reusing the verification link fails
    reuse_res = client.get(f"/verify-email/{token}")
    assert reuse_res.status_code == 400
    assert "Link Invalid or Expired" in reuse_res.get_data(as_text=True)

    # Login after verification succeeds
    csrf_login2 = _extract_csrf(client.get("/login").get_data(as_text=True))
    ok_login = client.post(
        "/login",
        data={
            "csrf_token": csrf_login2,
            "identifier": "welcome@example.com",
            "password": "Password123",
        },
        follow_redirects=False,
    )
    assert ok_login.status_code == 302


def test_forgot_and_reset_password_full_flow():
    user = db.create_user(
        full_name="Flow User",
        email="flow@example.com",
        password="OldPassword1",
        phone="9876543214",
    )
    client = vortex_app.app.test_client()

    # 1. Visit forgot password page
    fg_get = client.get("/forgot-password")
    assert fg_get.status_code == 200
    csrf_fg = _extract_csrf(fg_get.get_data(as_text=True))

    # 2. Submit email to request reset link
    captured_reset_urls: list[str] = []

    def _capture_email(*, to_email: str, subject: str, html_body: str, text_body: str | None = None) -> bool:
        match = re.search(r"http://localhost/reset-password/([A-Za-z0-9_\-]+)", html_body)
        if match:
            captured_reset_urls.append(match.group(1))
        return True

    with patch.object(email_service, "send_html_email", side_effect=_capture_email) as mock_send:
        fg_post = client.post(
            "/forgot-password",
            data={"csrf_token": csrf_fg, "identifier": "flow@example.com"},
        )
        assert fg_post.status_code == 200
        assert "sent a secure password reset link" in fg_post.get_data(as_text=True)
        mock_send.assert_called_once()

    assert len(captured_reset_urls) == 1
    token = captured_reset_urls[0]

    # 3. Visit reset password page with token
    rp_get = client.get(f"/reset-password/{token}")
    assert rp_get.status_code == 200
    rp_html = rp_get.get_data(as_text=True)
    assert "Flow User" in rp_html
    assert "flow@example.com" in rp_html
    assert f"#{user['id']}" in rp_html
    csrf_rp = _extract_csrf(rp_html)

    # 4. Mismatched passwords should fail
    mismatch_res = client.post(
        f"/reset-password/{token}",
        data={
            "csrf_token": csrf_rp,
            "password": "NewPassword1",
            "confirm_password": "DifferentPassword1",
        },
    )
    assert mismatch_res.status_code == 400
    assert "Passwords do not match" in mismatch_res.get_data(as_text=True)

    # 5. Matching passwords succeed and send confirmation email
    with patch.object(email_service, "send_html_email", return_value=True) as mock_confirm:
        ok_res = client.post(
            f"/reset-password/{token}",
            data={
                "csrf_token": csrf_rp,
                "password": "NewPassword1",
                "confirm_password": "NewPassword1",
            },
            follow_redirects=False,
        )
        assert ok_res.status_code == 302
        assert "/login?reset=1" in ok_res.headers["Location"]
        mock_confirm.assert_called_once()
        _, kwargs = mock_confirm.call_args
        assert kwargs["to_email"] == "flow@example.com"
        assert "Password Changed Successfully" in kwargs["subject"]

    # 6. Login page shows confirmation info message
    login_res = client.get("/login?reset=1")
    assert login_res.status_code == 200
    assert "Your password has been successfully reset" in login_res.get_data(as_text=True)

    # 7. Token cannot be reused
    reuse_res = client.get(f"/reset-password/{token}")
    assert reuse_res.status_code == 400
    assert "Reset Link Unavailable" in reuse_res.get_data(as_text=True)

    # 8. User can authenticate with new password
    assert db.authenticate_user("flow@example.com", "NewPassword1") is not None
    assert db.authenticate_user("flow@example.com", "OldPassword1") is None


def test_resend_verification_from_login_https_proxy_and_failure_feedback(monkeypatch):
    client = vortex_app.app.test_client()

    # Registration when SMTP fails shows clear send_failed warning on /verify-pending instead of false success
    csrf_reg = _extract_csrf(client.get("/register").get_data(as_text=True))
    monkeypatch.setenv("VORTEX_SMTP_USER", "")
    monkeypatch.setenv("VORTEX_SMTP_PASS", "")
    monkeypatch.delenv("VORTEX_RESEND_API_KEY", raising=False)
    monkeypatch.delenv("RESEND_API_KEY", raising=False)

    fail_reg = client.post(
        "/register",
        data={
            "csrf_token": csrf_reg,
            "full_name": "Pending Student",
            "email": "pendingfail@example.com",
            "phone": "9876543299",
            "password": "Password123",
            "confirm_password": "Password123",
        },
        follow_redirects=True,
    )
    assert fail_reg.status_code == 200
    fail_html = fail_reg.get_data(as_text=True)
    assert "could not be sent" in fail_html.lower()
    assert "not configured" in fail_html.lower()

    # Unverified login attempt shows prominent resend button; failing resend warns user instead of claiming sent
    csrf_login = _extract_csrf(client.get("/login").get_data(as_text=True))
    blocked = client.post(
        "/login",
        data={
            "csrf_token": csrf_login,
            "identifier": "pendingfail@example.com",
            "password": "Password123",
            "next": "/test/1",
        },
    )
    assert blocked.status_code == 403
    blocked_html = blocked.get_data(as_text=True)
    assert "Resend verification email to pendingfail@example.com" in blocked_html

    csrf_resend = _extract_csrf(blocked_html)
    resend_fail = client.post(
        "/resend-verification",
        data={
            "csrf_token": csrf_resend,
            "email": "pendingfail@example.com",
            "next": "/test/1",
        },
        follow_redirects=True,
    )
    resend_fail_html = resend_fail.get_data(as_text=True)
    assert "could not be sent" in resend_fail_html.lower()
    assert "Resend verification email to pendingfail@example.com" in resend_fail_html

    # Behind HTTPS reverse proxy (Vercel), verification link uses https:// and resend succeeds cleanly
    captured_urls: list[str] = []

    def _capture_https(*, to_email: str, subject: str, html_body: str, text_body: str | None = None) -> bool:
        match = re.search(r"https://vortex\.example\.com/verify-email/([A-Za-z0-9_\-]+)", html_body)
        assert match is not None
        captured_urls.append(match.group(1))
        return True

    with patch.object(email_service, "send_html_email", side_effect=_capture_https):
        resend_ok = client.post(
            "/resend-verification",
            data={
                "csrf_token": _extract_csrf(resend_fail_html),
                "email": "pendingfail@example.com",
                "next": "/test/1",
            },
            headers={
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "vortex.example.com",
            },
            follow_redirects=True,
        )
    assert resend_ok.status_code == 200
    ok_html = resend_ok.get_data(as_text=True)
    assert "A new verification link has been sent to pendingfail@example.com" in ok_html
    assert len(captured_urls) == 1

    # Clicking the resent link verifies the account cleanly
    assert client.get(f"/verify-email/{captured_urls[0]}").status_code == 200
    assert db.get_user_by_email("pendingfail@example.com")["is_verified"] is True


def test_email_service_gmail_password_cleanup_465_fallback_and_health(monkeypatch):
    monkeypatch.setenv("VORTEX_SMTP_HOST", "smtp.gmail.com")
    monkeypatch.setenv("VORTEX_SMTP_PORT", "587")
    monkeypatch.setenv("VORTEX_SMTP_USER", '"sender@gmail.com"')
    monkeypatch.setenv("VORTEX_SMTP_PASS", '"abcd efgh ijkl mnop"')
    monkeypatch.setenv("VORTEX_SMTP_FROM", '"The Vortex <sender@gmail.com>"')
    monkeypatch.delenv("VORTEX_RESEND_API_KEY", raising=False)
    monkeypatch.delenv("RESEND_API_KEY", raising=False)

    cfg = email_service._get_smtp_config()
    assert cfg["user"] == "sender@gmail.com"
    assert cfg["password"] == "abcdefghijklmnop"
    assert cfg["sender"] == "The Vortex <sender@gmail.com>"
    assert email_service.is_smtp_configured() is True

    tried_ports: list[int] = []

    class _FakeSMTP587:
        def __init__(self, host, port, timeout=None):
            tried_ports.append(port)
            raise TimeoutError("Port 587 timed out")

    class _FakeSMTPSSL465:
        def __init__(self, host, port, timeout=None, context=None):
            tried_ports.append(port)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def login(self, user, password):
            assert user == "sender@gmail.com"
            assert password == "abcdefghijklmnop"

        def send_message(self, msg):
            assert msg["To"] == "student@example.com"

    with patch.object(email_service.smtplib, "SMTP", _FakeSMTP587):
        with patch.object(email_service.smtplib, "SMTP_SSL", _FakeSMTPSSL465):
            assert email_service.send_html_email(
                to_email="student@example.com",
                subject="Test",
                html_body="<p>Hi</p>",
            ) is True

    assert tried_ports == [587, 465]
    assert email_service.get_last_email_error() is None

    health = vortex_app.app.test_client().get("/health").get_json()
    assert health["email_configured"] is True
    assert health["email_provider"] == "smtp"
    assert health["email_last_error"] is None

