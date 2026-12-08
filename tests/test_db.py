from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path

import mongomock
import pytest

os.environ["VORTEX_SKIP_DB_INIT"] = "1"

import app as vortex_app  # noqa: E402
import db  # noqa: E402
import migrate_sqlite_to_mongo  # noqa: E402

CSRF_RE = re.compile(r'name="csrf_token"\s+value="([^"]+)"')


def _extract_csrf(html: str) -> str:
    match = CSRF_RE.search(html)
    assert match is not None, "CSRF token missing from form"
    return match.group(1)


@pytest.fixture(autouse=True)
def mock_mongodb():
    """Provide an isolated in-memory MongoDB client for every test."""
    vortex_app._LOGIN_FAILURES.clear()
    vortex_app._clear_all_paper_caches()
    client = mongomock.MongoClient()
    db.set_client(client, db_name="vortex_test_suite")
    db.init_db()
    yield client
    db.reset_client()
    vortex_app._clear_all_paper_caches()
    vortex_app._LOGIN_FAILURES.clear()


def test_init_db_does_not_seed_hardcoded_admin():
    assert db.list_users() == []
    assert db.get_user_by_email("admin@vortex.local") is None
    assert db.authenticate_user("admin@vortex.local", "admin123") is None


def test_create_and_authenticate_by_email_or_mobile():
    user = db.create_user(
        full_name="Ketan Patel",
        email="Ketan@Example.com",
        password="Password123",
        phone="+91 9876543210",
    )
    assert user["id"] >= 1
    assert user["email"] == "ketan@example.com"
    assert user["role"] == "user"
    assert "username" not in user

    by_email = db.authenticate_user("KETAN@example.com", "Password123")
    by_phone_raw = db.authenticate_user("+91 9876543210", "Password123")
    by_phone_short = db.authenticate_user("9876543210", "Password123")
    assert by_email is not None and by_email["id"] == user["id"]
    assert by_phone_raw is not None and by_phone_raw["id"] == user["id"]
    assert by_phone_short is not None and by_phone_short["id"] == user["id"]
    assert db.authenticate_user("ketan@example.com", "WrongPass1") is None


def test_duplicate_email_or_mobile_raises_specific_error():
    db.create_user("User One", "one@example.com", "Password123", phone="9876543210")

    with pytest.raises(db.DuplicateUserError) as email_exc:
        db.create_user("User Two", "ONE@example.com", "Password123", phone="9123456789")
    assert email_exc.value.email_exists is True
    assert email_exc.value.phone_exists is False

    with pytest.raises(db.DuplicateUserError) as phone_exc:
        db.create_user("User Three", "three@example.com", "Password123", phone="+91 9876543210")
    assert phone_exc.value.email_exists is False
    assert phone_exc.value.phone_exists is True


def test_update_and_delete_user_cascades_attempts_and_anonymizes_reports():
    user = db.create_user("Temp User", "temp@example.com", "Password123", phone="9876500001")
    uid = user["id"]

    updated = db.update_user(
        uid,
        full_name="Updated User",
        email="updated@example.com",
        role="admin",
        new_password="NewPassword1",
        phone="9998887776",
    )
    assert updated is not None
    assert updated["full_name"] == "Updated User"
    assert updated["role"] == "admin"
    assert db.authenticate_user("updated@example.com", "NewPassword1") is not None
    assert db.authenticate_user("9998887776", "NewPassword1") is not None

    db.mark_attempt_started(uid, 101)
    report_id = db.create_report(
        user_id=uid,
        reporter_name="Updated User",
        paper_id=101,
        display_num=1,
        paper_title="Paper 1",
        question_number=5,
        issue_type="Wrong Answer",
        note="Check option B",
    )

    assert db.delete_user(uid) is True
    assert db.get_user_by_id(uid) is None
    assert db.get_attempt(uid, 101) is None

    reports = db.list_reports()
    assert len(reports) == 1
    assert reports[0]["id"] == report_id
    assert reports[0]["user_id"] is None


def test_attempts_submission_and_vortex_stats():
    user = db.create_user("Student A", "studenta@example.com", "Password123", phone="9876500002")
    uid = user["id"]

    db.mark_attempt_started(uid, 1)
    assert db.get_user_attempted_paper_ids(uid) == [1]

    result_payload = {
        "score": 77.5,
        "max_score": 100.0,
        "correct": 80,
        "wrong": 10,
        "unanswered": 10,
        "details": [{"q": 1, "ok": True}],
    }
    db.save_attempt_submission(
        user_id=uid,
        paper_id=1,
        answers={"1": "A"},
        marked=[2, 3],
        result_data=result_payload,
    )

    attempt = db.get_attempt(uid, 1)
    assert attempt is not None
    assert attempt["submitted"] is True
    assert attempt["answers"] == {"1": "A"}
    assert attempt["marked"] == [2, 3]
    assert attempt["score"] == 77.5

    stats = db.get_user_vortex_stats(uid)
    assert stats["tests_attended"] == 1
    assert stats["tests_submitted"] == 1
    assert stats["total_correct"] == 80
    assert stats["total_wrong"] == 10
    assert stats["overall_accuracy"] == 88.9
    assert stats["overall_avg_percentage"] == 77.5

    all_attempts = db.list_attempts()
    assert len(all_attempts) == 1
    assert all_attempts[0]["email"] == "studenta@example.com"
    assert db.delete_attempt(attempt["id"]) is True
    assert db.list_attempts() == []


def test_reports_crud():
    rid = db.create_report(
        user_id=None,
        reporter_name="guest",
        paper_id=2,
        display_num=2,
        paper_title="Paper 2",
        question_number=12,
        issue_type="Typo",
        note="Missing word",
    )
    assert db.update_report_status(rid, "resolved") is True
    reports = db.list_reports()
    assert reports[0]["status"] == "resolved"
    assert db.delete_report(rid) is True
    assert db.list_reports() == []


def test_register_defaults_to_user_ignores_role_and_warns_on_duplicates():
    client = vortex_app.app.test_client()

    # Rejects missing CSRF token
    no_csrf = client.post(
        "/register",
        data={
            "full_name": "Bad Actor",
            "email": "bad@example.com",
            "phone": "9876543200",
            "password": "Password123",
            "confirm_password": "Password123",
        },
    )
    assert no_csrf.status_code == 400

    # Valid registration ignores any forged role=admin and forces role=user
    reg_page = client.get("/register")
    assert reg_page.status_code == 200
    reg_html = reg_page.get_data(as_text=True)
    assert 'name="username"' not in reg_html
    assert 'name="role"' not in reg_html
    csrf = _extract_csrf(reg_html)

    reg = client.post(
        "/register",
        data={
            "csrf_token": csrf,
            "full_name": "Student One",
            "email": "student1@example.com",
            "phone": "9876543210",
            "role": "admin",
            "password": "Password123",
            "confirm_password": "Password123",
        },
    )
    assert reg.status_code == 302
    created = db.get_user_by_email("student1@example.com")
    assert created is not None
    assert created["role"] == "user"

    # Log out and attempt duplicate mobile number & duplicate email from a fresh client
    client.get("/logout")
    csrf2 = _extract_csrf(client.get("/register").get_data(as_text=True))
    dup_phone = client.post(
        "/register",
        data={
            "csrf_token": csrf2,
            "full_name": "Duplicate Phone",
            "email": "other@example.com",
            "phone": "+91 9876543210",
            "password": "Password123",
            "confirm_password": "Password123",
        },
    )
    assert dup_phone.status_code == 409
    assert "mobile number is already registered" in dup_phone.get_data(as_text=True).lower()

    csrf3 = _extract_csrf(client.get("/register").get_data(as_text=True))
    dup_email = client.post(
        "/register",
        data={
            "csrf_token": csrf3,
            "full_name": "Duplicate Email",
            "email": "STUDENT1@example.com",
            "phone": "9876543299",
            "password": "Password123",
            "confirm_password": "Password123",
        },
    )
    assert dup_email.status_code == 409
    assert "email address is already registered" in dup_email.get_data(as_text=True).lower()


def test_login_by_phone_or_email_and_throttle():
    db.create_user("Student Login", "login@example.com", "Password123", phone="9123456789")
    client = vortex_app.app.test_client()
    csrf = _extract_csrf(client.get("/login").get_data(as_text=True))

    # Wrong password 5 times triggers throttle
    for _ in range(5):
        bad = client.post(
            "/login",
            data={"csrf_token": csrf, "identifier": "9123456789", "password": "Wrong123"},
        )
        assert bad.status_code == 401
        csrf = _extract_csrf(bad.get_data(as_text=True))

    throttled = client.post(
        "/login",
        data={"csrf_token": csrf, "identifier": "9123456789", "password": "Password123"},
    )
    assert throttled.status_code == 429

    # Clear throttle and sign in via mobile number
    vortex_app._LOGIN_FAILURES.clear()
    csrf_ok = _extract_csrf(client.get("/login").get_data(as_text=True))
    ok = client.post(
        "/login",
        data={"csrf_token": csrf_ok, "identifier": "+91 9123456789", "password": "Password123"},
    )
    assert ok.status_code == 302
    assert "Student Login" in client.get("/").get_data(as_text=True)


def test_header_displays_app_version():
    client = vortex_app.app.test_client()
    expected = f"v {vortex_app.APP_VERSION}"
    for path in ("/", "/cce-test-series", "/login", "/register"):
        resp = client.get(path)
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert expected in html
        assert "vortex-logo.jpg" in html
        assert "brand-vortex" in html
        assert '<span class="brand-mark">TV</span>' not in html
        assert "vortex-spiral-svg" not in html
    home_html = client.get("/").get_data(as_text=True)
    assert "vortex-fab-logo" in home_html
    assert "y = mx + c" in home_html
    assert '"Every mistake you make in a test series is one less mistake you will make on exam day."' in home_html
    logo_resp = client.get("/static/vortex-logo.jpg")
    assert logo_resp.status_code == 200
    assert len(logo_resp.data) > 0

    c1, _ = vortex_app._shift_colors(81.17)
    c2, _ = vortex_app._shift_colors(77.63)
    c3, _ = vortex_app._shift_colors(74.66)
    c40, _ = vortex_app._shift_colors(64.13)
    assert c1 == "#ebfcdc"
    assert c2 == "#e2fbcc"
    assert c3 == "#d0f8ac"
    assert c40 == "#fb923c"
    assert (
        sum(int(c1[i:i + 2], 16) for i in (1, 3, 5))
        > sum(int(c2[i:i + 2], 16) for i in (1, 3, 5))
        > sum(int(c3[i:i + 2], 16) for i in (1, 3, 5))
    )

    health_data = client.get("/health").get_json()
    assert health_data["version"] == vortex_app.APP_VERSION
    assert health_data["database"] == "mongodb"
    assert health_data["db_connected"] is True


def test_admin_can_create_and_promote_roles():
    admin = db.create_user(
        "Portal Admin", "boss@example.com", "AdminPass123", phone="9000000001", role="admin"
    )
    client = vortex_app.app.test_client()
    csrf = _extract_csrf(client.get("/login").get_data(as_text=True))
    res = client.post(
        "/login",
        data={"csrf_token": csrf, "identifier": admin["email"], "password": "AdminPass123"},
    )
    assert res.status_code == 302

    # Admin creates a user and promotes/updates them
    created = client.post(
        "/api/admin/users",
        json={
            "full_name": "Sub Admin",
            "email": "subadmin@example.com",
            "phone": "9000000002",
            "role": "admin",
            "password": "UserPass123",
        },
    )
    assert created.status_code == 201
    assert created.get_json()["user"]["role"] == "admin"


def test_sqlite_to_mongo_migration(tmp_path: Path):
    sqlite_file = tmp_path / "test_vortex.db"
    conn = sqlite3.connect(sqlite_file)
    conn.executescript(
        """
        CREATE TABLE users (
            id INTEGER PRIMARY KEY,
            full_name TEXT NOT NULL,
            username TEXT NOT NULL,
            email TEXT NOT NULL,
            phone TEXT NOT NULL DEFAULT '',
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE attempts (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            paper_id INTEGER NOT NULL,
            started INTEGER NOT NULL,
            submitted INTEGER NOT NULL,
            score REAL,
            max_score REAL,
            correct_count INTEGER,
            wrong_count INTEGER,
            unanswered_count INTEGER,
            answers_json TEXT NOT NULL,
            marked_json TEXT NOT NULL,
            result_json TEXT,
            started_at TEXT NOT NULL,
            submitted_at TEXT
        );
        CREATE TABLE reports (
            id INTEGER PRIMARY KEY,
            user_id INTEGER,
            username TEXT NOT NULL,
            paper_id INTEGER NOT NULL,
            display_num INTEGER NOT NULL,
            paper_title TEXT NOT NULL,
            question_number INTEGER NOT NULL,
            issue_type TEXT NOT NULL,
            note TEXT NOT NULL,
            status TEXT NOT NULL,
            reported_at TEXT NOT NULL
        );
        INSERT INTO users VALUES (10, 'Legacy User', 'legacy', 'legacy@test.com', '9999999999', 'hash', 'user', '2026-01-01T00:00:00+00:00');
        INSERT INTO attempts VALUES (20, 10, 5, 1, 1, 50.0, 100.0, 55, 20, 25, '{"1":"B"}', '[4]', '{"score":50.0}', '2026-01-02T00:00:00+00:00', '2026-01-02T01:00:00+00:00');
        """
    )
    conn.commit()
    conn.close()

    db.set_client(mongomock.MongoClient(), db_name="vortex_migration_test")
    counts = migrate_sqlite_to_mongo.migrate(sqlite_file)
    assert counts == {"users": 1, "attempts": 1, "reports": 0}

    migrated_user = db.get_user_by_id(10)
    assert migrated_user is not None
    assert migrated_user["full_name"] == "Legacy User"
    assert "username" not in migrated_user

    migrated_attempt = db.get_attempt(10, 5)
    assert migrated_attempt is not None
    assert migrated_attempt["answers"] == {"1": "B"}
    assert migrated_attempt["marked"] == [4]

    new_user = db.create_user("New User", "new@test.com", "Password123", phone="9876500099")
    assert new_user["id"] > 10


def test_payment_100_rupees_header_and_checkout(monkeypatch):
    import hashlib
    import hmac
    from unittest.mock import MagicMock

    monkeypatch.setenv("RAZORPAY_KEY_ID", "rzp_test_123456")
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", "secret_test_123456")

    mock_order_client = MagicMock()
    mock_order_client.order.create.return_value = {
        "id": "order_test_001",
        "amount": 10000,
        "currency": "INR",
    }
    monkeypatch.setattr(vortex_app.razorpay, "Client", lambda auth: mock_order_client)

    client = vortex_app.app.test_client()

    home_html = client.get("/").get_data(as_text=True)
    assert "Pro ₹99" in home_html
    assert "/pro" in home_html

    pro_html = client.get("/pro").get_data(as_text=True)
    assert "₹99" in pro_html
    assert "20 Easy &amp; Medium Papers" in pro_html

    # Opening /payment without logging in must redirect to /login?next=/payment first,
    # and Razorpay API calls must reject unauthenticated requests with 401.
    anon_pay = client.get("/payment", follow_redirects=False)
    assert anon_pay.status_code == 302
    assert "/login" in anon_pay.headers["Location"]
    assert "next=/payment" in anon_pay.headers["Location"]

    login_redirect_html = client.get(anon_pay.headers["Location"]).get_data(as_text=True)
    assert "sign in" in login_redirect_html.lower()
    assert "Pro Mode payment" in login_redirect_html

    assert client.post("/api/razorpay/create-order", json={"payer_name": "Anon"}).status_code == 401
    assert client.post("/api/razorpay/verify", json={"razorpay_order_id": "x"}).status_code == 401

    # Sign in and return directly to /payment
    user = db.create_user("Ketan Patel", "ketanpay@example.com", "Password123", phone="9876500111")
    login_csrf = _extract_csrf(login_redirect_html)
    login_res = client.post(
        "/login",
        data={
            "csrf_token": login_csrf,
            "identifier": "ketanpay@example.com",
            "password": "Password123",
            "next": "/payment",
        },
        follow_redirects=False,
    )
    assert login_res.status_code == 302
    assert login_res.headers["Location"].endswith("/payment")

    pay_page = client.get("/payment")
    assert pay_page.status_code == 200
    pay_html = pay_page.get_data(as_text=True)
    assert "Pay ₹99 with Razorpay" in pay_html
    assert "checkout.razorpay.com/v1/checkout.js" in pay_html
    assert "ketanpay@example.com" in pay_html
    csrf = _extract_csrf(pay_html)

    mock_order_client.order.create.return_value = {
        "id": "order_test_001",
        "amount": 9900,
        "currency": "INR",
    }

    order_resp = client.post(
        "/api/razorpay/create-order",
        headers={"X-CSRF-Token": csrf},
        json={"payer_name": "Ketan Patel"},
    )
    assert order_resp.status_code == 201
    order_data = order_resp.get_json()
    assert order_data["order_id"] == "order_test_001"
    assert order_data["amount"] == 9900
    assert order_data["key_id"] == "rzp_test_123456"

    # Invalid signature must be rejected
    bad_verify = client.post(
        "/api/razorpay/verify",
        headers={"X-CSRF-Token": csrf},
        json={
            "razorpay_order_id": "order_test_001",
            "razorpay_payment_id": "pay_test_001",
            "razorpay_signature": "invalid_sig",
            "payer_name": "Ketan Patel",
        },
    )
    assert bad_verify.status_code == 400

    # Valid HMAC-SHA256 signature succeeds, saves to MongoDB, and unlocks Pro on user
    valid_sig = hmac.new(
        b"secret_test_123456",
        b"order_test_001|pay_test_001",
        hashlib.sha256,
    ).hexdigest()
    good_verify = client.post(
        "/api/razorpay/verify",
        headers={"X-CSRF-Token": csrf},
        json={
            "razorpay_order_id": "order_test_001",
            "razorpay_payment_id": "pay_test_001",
            "razorpay_signature": valid_sig,
            "payer_name": "Ketan Patel",
        },
    )
    assert good_verify.status_code == 200
    verify_data = good_verify.get_json()
    assert verify_data["status"] == "success"
    assert verify_data["message"] == "Successful Payment!"
    assert verify_data["pro_unlocked"] is True
    assert verify_data["payment"]["amount"] == "99.00"
    assert verify_data["payment"]["razorpay_payment_id"] == "pay_test_001"
    assert verify_data["payment"]["razorpay_order_id"] == "order_test_001"
    assert db.get_user_by_id(user["id"])["is_pro"] is True

    # While Pro plan is active, /payment hides checkout and Razorpay APIs reject repeat payment (409)
    active_pay_html = client.get("/payment").get_data(as_text=True)
    assert "Your Pro Plan is Active" in active_pay_html
    assert "Pay ₹99 with Razorpay" not in active_pay_html
    assert 'id="razorpayForm"' not in active_pay_html

    dup_order = client.post(
        "/api/razorpay/create-order",
        headers={"X-CSRF-Token": csrf},
        json={"payer_name": "Ketan Patel"},
    )
    assert dup_order.status_code == 409
    assert "already active" in dup_order.get_json()["error"].lower()

    dup_verify = client.post(
        "/api/razorpay/verify",
        headers={"X-CSRF-Token": csrf},
        json={
            "razorpay_order_id": "order_test_002",
            "razorpay_payment_id": "pay_test_002",
            "razorpay_signature": "any_sig",
            "payer_name": "Ketan Patel",
        },
    )
    assert dup_verify.status_code == 409
    assert "/payment" not in client.get("/profile").get_data(as_text=True)
    assert "/payment" not in client.get("/pro").get_data(as_text=True)


def test_papers_dataset_and_binary_images_in_mongodb():
    sample_dataset = {
        "source_pdf": "sample.pdf",
        "image_count": 1,
        "papers": [
            {
                "id": 1,
                "title": "Sample Paper 1",
                "date": "16/09/2026",
                "time": "9:00 AM - 11:00 AM",
                "duration_minutes": 120,
                "sections": ["English"],
                "questions": [
                    {
                        "number": 1,
                        "section": "English",
                        "text": "Q1?",
                        "options": [{"id": 1, "text": "A", "images": []}],
                        "correct_option": 1,
                        "stem_images": ["images/test_fig.png"],
                    }
                ],
            }
        ],
    }
    db.save_series_dataset("cce", sample_dataset)
    loaded = db.get_series_dataset("cce")
    assert loaded["paper_count"] == 1
    assert loaded["question_count"] == 1
    assert loaded["papers"][0]["questions"][0]["stem_images"] == ["images/test_fig.png"]

    png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
    db.save_image_binary("test_fig.png", png_bytes, "image/png")

    client = vortex_app.app.test_client()
    img_resp = client.get("/static/images/test_fig.png")
    assert img_resp.status_code == 200
    assert img_resp.data == png_bytes
    assert img_resp.mimetype == "image/png"

    missing_resp = client.get("/static/images/does_not_exist.png")
    assert missing_resp.status_code == 404

    vortex_app._DATA_CACHE = None
    # /papers is admin-only
    assert client.get("/papers").status_code == 302
    assert client.get("/api/papers/1/questions").status_code == 401

    db.create_user("Papers Admin", "padmin@example.com", "Password123", role="admin", phone="9876500888")
    login_csrf = _extract_csrf(client.get("/login").get_data(as_text=True))
    client.post(
        "/login",
        data={"csrf_token": login_csrf, "identifier": "padmin@example.com", "password": "Password123"},
    )

    papers_page = client.get("/papers")
    assert papers_page.status_code == 200
    assert 'data-paper-id="1"' in papers_page.get_data(as_text=True)

    admin_page_resp = client.get("/admin")
    assert admin_page_resp.status_code == 200
    assert 'id="adminPapersGrid"' in admin_page_resp.get_data(as_text=True)

    admin_paper_resp = client.get("/admin/paper/1")
    assert admin_paper_resp.status_code == 200
    assert "VORTEX_SELECTED_PAPER_ID = 1" in admin_paper_resp.get_data(as_text=True)

    q_resp = client.get("/api/papers/1/questions")
    assert q_resp.status_code == 200
    q_data = q_resp.get_json()
    assert q_data["paper"]["id"] == 1
    assert len(q_data["questions"]) == 1
    assert q_data["questions"][0]["text"] == "Q1?"


def test_profile_page_and_update():
    db.create_user("Profile User", "profile@example.com", "Password123", phone="9876543211")
    client = vortex_app.app.test_client()

    # Redirects to login when not authenticated
    anon = client.get("/profile")
    assert anon.status_code == 302

    login_html = client.get("/login").get_data(as_text=True)
    csrf_login = _extract_csrf(login_html)
    login_resp = client.post(
        "/login",
        data={
            "csrf_token": csrf_login,
            "identifier": "profile@example.com",
            "password": "Password123",
        },
    )
    assert login_resp.status_code == 302

    prof = client.get("/profile")
    assert prof.status_code == 200
    prof_html = prof.get_data(as_text=True)
    assert "Profile User" in prof_html
    assert "My Profile" in prof_html
    csrf_prof = _extract_csrf(prof_html)

    upd = client.post(
        "/profile",
        data={
            "csrf_token": csrf_prof,
            "full_name": "Updated Profile",
            "email": "profile@example.com",
            "phone": "9876543211",
            "new_password": "",
        },
    )
    assert upd.status_code == 200
    assert "Profile updated successfully." in upd.get_data(as_text=True)
    assert "Get Pro Mode" in upd.get_data(as_text=True)
    assert db.get_user_by_email("profile@example.com")["full_name"] == "Updated Profile"


def test_free_vs_pro_hard_paper_lock_and_two_attempts():
    # Paper 1 (Easy: 28/09/2026 5:00 PM - 7:00 PM -> display_num=1)
    # Paper 25 (Hard: 22/09/2026 5:00 PM - 7:00 PM -> display_num=40 > 20)
    db.save_series_dataset(
        "cce",
        {
            "papers": [
                {
                    "id": 1,
                    "title": "Easy Paper",
                    "date": "28/09/2026",
                    "time": "5:00 PM - 7:00 PM",
                    "duration_minutes": 120,
                    "question_count": 1,
                    "sections": ["English"],
                    "questions": [
                        {
                            "number": 1,
                            "section": "English",
                            "text": "Q1",
                            "options": [{"id": 1, "text": "A", "images": []}],
                            "correct_option": 1,
                        }
                    ],
                },
                {
                    "id": 40,
                    "title": "Hard Paper",
                    "date": "22/09/2026",
                    "time": "5:00 PM - 7:00 PM",
                    "duration_minutes": 120,
                    "question_count": 1,
                    "sections": ["English"],
                    "questions": [
                        {
                            "number": 1,
                            "section": "English",
                            "text": "Q1",
                            "options": [{"id": 1, "text": "A", "images": []}],
                            "correct_option": 1,
                        }
                    ],
                },
            ]
        },
    )
    vortex_app._DATA_CACHE = None

    user = db.create_user("Free User", "free@example.com", "Password123", phone="9876500111")
    client = vortex_app.app.test_client()
    csrf = _extract_csrf(client.get("/login").get_data(as_text=True))
    client.post(
        "/login",
        data={"csrf_token": csrf, "identifier": "free@example.com", "password": "Password123"},
    )

    # Free user can access Easy paper (display_num 1)
    assert client.get("/api/paper/1").status_code == 200
    test_html = client.get("/test/1").get_data(as_text=True)
    assert "printResponseBtn" not in test_html
    assert "Print / Save PDF" not in test_html
    # Free user blocked from Hard paper (display_num 40 > 20)
    assert client.get("/api/paper/40").status_code == 403
    hard_redirect = client.get("/test/40")
    assert hard_redirect.status_code == 302
    assert "/pro" in hard_redirect.headers["Location"]

    # Free user submits Paper 1 -> 1st attempt used, reattempt blocked
    assert client.post("/api/submit/1", json={"answers": {"1": 1}, "marked": []}).status_code == 200
    assert client.post("/api/paper/1/reattempt").status_code == 403

    # Upgrade to Pro Mode
    db.upgrade_user_to_pro(user["id"])
    # Pro user can access Hard paper and can reattempt Paper 1 once (2 total attempts)
    assert client.get("/api/paper/40").status_code == 200
    assert client.post("/api/paper/1/reattempt").status_code == 200
    assert client.post("/api/submit/1", json={"answers": {"1": 1}, "marked": []}).status_code == 200
    # 3rd attempt blocked (max 2)
    assert client.post("/api/paper/1/reattempt").status_code == 403

    # Admin can toggle any paper between Free and Pro dynamically
    db.create_user("Toggle Admin", "tadmin@example.com", "Password123", role="admin", phone="9876500999")
    admin_client = vortex_app.app.test_client()
    acsf = _extract_csrf(admin_client.get("/login").get_data(as_text=True))
    admin_client.post(
        "/login",
        data={"csrf_token": acsf, "identifier": "tadmin@example.com", "password": "Password123"},
    )
    # Make Hard Paper (id 40) Free and Easy Paper (id 1) Pro
    assert admin_client.post("/api/admin/papers/40/pro", json={"is_pro": False}).get_json()["is_pro"] is False
    assert admin_client.post("/api/admin/papers/1/pro", json={"is_pro": True}).get_json()["is_pro"] is True

    # Verify a fresh Free user now gets Paper 40 (Free) and is blocked from Paper 1 (Pro)
    db.create_user("Free User 2", "free2@example.com", "Password123", phone="9876500222")
    free2_client = vortex_app.app.test_client()
    f2csrf = _extract_csrf(free2_client.get("/login").get_data(as_text=True))
    free2_client.post(
        "/login",
        data={"csrf_token": f2csrf, "identifier": "free2@example.com", "password": "Password123"},
    )
    assert free2_client.get("/api/paper/40").status_code == 200
    assert free2_client.get("/api/paper/1").status_code == 403

    # /api/admin/users exposes is_pro, created_at, and pro_upgraded_at
    users_list = admin_client.get("/api/admin/users").get_json()["users"]
    pro_entry = next(u for u in users_list if u["id"] == user["id"])
    free_entry = next(u for u in users_list if u["email"] == "free2@example.com")
    assert pro_entry["is_pro"] is True
    assert pro_entry["pro_upgraded_at"] is not None
    assert pro_entry["created_at"]
    assert free_entry["is_pro"] is False
    assert free_entry["pro_upgraded_at"] is None


def test_vortex_stats_overall_vs_series_scoped():
    def _paper(pid: int, series: str) -> dict:
        return {
            "id": pid,
            "series": series,
            "display_num": 1,
            "title": f"{series} {pid}",
            "date": "28/09/2026",
            "time": "5:00 PM - 7:00 PM",
            "duration_minutes": 120,
            "question_count": 100,
            "sections": ["General"],
            "questions": [
                {
                    "number": 1,
                    "section": "General",
                    "text": "Q1",
                    "options": [{"id": 1, "text": "A", "images": []}],
                    "correct_option": 1,
                }
            ],
        }

    db.save_series_dataset("cce", {"papers": [_paper(1, "cce"), _paper(2, "cce")]})
    db.save_series_dataset("gpsc", {"papers": [_paper(101, "gpsc")]})
    db.save_series_dataset("civil", {"papers": [_paper(201, "civil")]})
    db.save_series_dataset("gpsc_civil", {"papers": []})
    vortex_app._DATA_CACHE = None
    vortex_app._GPSC_DATA_CACHE = None
    vortex_app._CIVIL_DATA_CACHE = None
    vortex_app._GPSC_CIVIL_DATA_CACHE = None

    user = db.create_user("Scoped User", "scoped@example.com", "Password123", phone="9876500333")
    uid = user["id"]
    db.save_attempt_submission(
        uid,
        1,
        {"1": 1},
        [],
        {"score": 87.5, "max_score": 100.0, "correct": 90, "wrong": 10, "unanswered": 0},
    )
    db.save_attempt_submission(
        uid,
        101,
        {"1": 1},
        [],
        {"score": 37.5, "max_score": 100.0, "correct": 50, "wrong": 50, "unanswered": 0},
    )

    client = vortex_app.app.test_client()
    csrf = _extract_csrf(client.get("/login").get_data(as_text=True))
    client.post(
        "/login",
        data={"csrf_token": csrf, "identifier": "scoped@example.com", "password": "Password123"},
    )

    # Homepage renders overall widget scope; series page renders series-specific scope
    home_html = client.get("/").get_data(as_text=True)
    assert 'data-series=""' in home_html
    cce_html = client.get("/cce-test-series").get_data(as_text=True)
    assert 'data-series="cce"' in cce_html
    assert "GSSSB CCE Test Series Summary" in cce_html

    # Overall endpoint aggregates across all series
    overall = client.get("/api/vortex-stats").get_json()
    assert overall["series"] == "all"
    assert overall["tests_attended"] == 2
    assert overall["total_available_tests"] == 4
    assert overall["total_correct"] == 140
    assert overall["total_wrong"] == 60
    assert overall["overall_accuracy"] == 70.0

    # Series endpoint returns only that series' attempts and total
    cce_stats = client.get("/api/vortex-stats?series=cce").get_json()
    assert cce_stats["series"] == "cce"
    assert cce_stats["series_label"] == "GSSSB CCE Test Series"
    assert cce_stats["tests_attended"] == 1
    assert cce_stats["total_available_tests"] == 2
    assert cce_stats["total_correct"] == 90
    assert cce_stats["total_wrong"] == 10
    assert cce_stats["overall_accuracy"] == 90.0

    gpsc_stats = client.get("/api/vortex-stats?series=gpsc").get_json()
    assert gpsc_stats["series"] == "gpsc"
    assert gpsc_stats["tests_attended"] == 1
    assert gpsc_stats["total_available_tests"] == 1
    assert gpsc_stats["overall_accuracy"] == 50.0

    civil_stats = client.get("/api/vortex-stats?series=civil").get_json()
    assert civil_stats["series"] == "civil"
    assert civil_stats["tests_attended"] == 0
    assert civil_stats["total_available_tests"] == 1
    assert civil_stats["total_correct"] == 0


def test_pro_plan_99_days_expiry_and_renewal(monkeypatch):
    import hashlib
    import hmac
    from datetime import datetime, timedelta, timezone

    db.save_series_dataset(
        "cce",
        {
            "papers": [
                {
                    "id": 40,
                    "title": "Hard Paper",
                    "date": "22/09/2026",
                    "time": "5:00 PM - 7:00 PM",
                    "duration_minutes": 120,
                    "question_count": 1,
                    "sections": ["English"],
                    "questions": [
                        {
                            "number": 1,
                            "section": "English",
                            "text": "Q1",
                            "options": [{"id": 1, "text": "A", "images": []}],
                            "correct_option": 1,
                        }
                    ],
                },
            ]
        },
    )
    vortex_app._DATA_CACHE = None

    monkeypatch.setenv("RAZORPAY_KEY_ID", "rzp_test_99days")
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", "sec_test_99days")

    user = db.create_user("Paid Student", "paid99@example.com", "Password123", phone="9876500444")
    client = vortex_app.app.test_client()
    csrf = _extract_csrf(client.get("/login").get_data(as_text=True))
    client.post(
        "/login",
        data={"csrf_token": csrf, "identifier": "paid99@example.com", "password": "Password123"},
    )

    # Active Pro granted -> valid for 99 days
    pro_user = db.upgrade_user_to_pro(user["id"])
    assert pro_user is not None
    assert pro_user["is_pro"] is True
    assert pro_user["pro_expired"] is False
    assert pro_user["pro_days_remaining"] == 99
    assert pro_user["pro_expires_at"] is not None
    assert client.get("/api/paper/40").status_code == 200
    profile_html = client.get("/profile").get_data(as_text=True)
    assert "99 days left" in profile_html
    assert "Pay ₹99 with Razorpay" not in client.get("/payment").get_data(as_text=True)
    active_csrf = _extract_csrf(profile_html)
    assert client.post(
        "/api/razorpay/create-order",
        headers={"X-CSRF-Token": active_csrf},
        json={"payer_name": "Paid Student"},
    ).status_code == 409

    active_vortex = client.get("/api/vortex-stats").get_json()
    assert active_vortex["plan_label"] == "Pro Plan Validity"
    assert active_vortex["free_mock_days"] == "99 Days Left"
    assert active_vortex["pro_days_remaining"] == 99

    # Simulate partial days remaining (e.g., 15 days left)
    db.get_db()["users"].update_one(
        {"id": user["id"]},
        {"$set": {"pro_expires_at": (datetime.now(timezone.utc) + timedelta(days=14, hours=12)).isoformat()}},
    )
    mid_vortex = client.get("/api/vortex-stats").get_json()
    assert mid_vortex["free_mock_days"] == "15 Days Left"
    assert mid_vortex["pro_days_remaining"] == 15

    # Simulate 100 days elapsed (beyond 99-day validity)
    past_start = datetime.now(timezone.utc) - timedelta(days=100)
    past_exp = past_start + timedelta(days=99)
    db.get_db()["users"].update_one(
        {"id": user["id"]},
        {
            "$set": {
                "is_pro": True,
                "pro_upgraded_at": past_start.isoformat(),
                "pro_expires_at": past_exp.isoformat(),
            }
        },
    )

    # Access must now be blocked and is_pro synced to False
    expired_user = db.get_user_by_id(user["id"])
    assert expired_user is not None
    assert expired_user["is_pro"] is False
    assert expired_user["pro_expired"] is True
    assert expired_user["pro_days_remaining"] == 0
    assert db.get_db()["users"].find_one({"id": user["id"]})["is_pro"] is False

    expired_vortex = client.get("/api/vortex-stats").get_json()
    assert expired_vortex["plan_label"] == "Pro Plan Status"
    assert expired_vortex["free_mock_days"] == "Expired (0 Days)"
    assert expired_vortex["pro_expired"] is True
    assert expired_vortex["pro_days_remaining"] == 0

    blocked_api = client.get("/api/paper/40")
    assert blocked_api.status_code == 403
    assert "expired" in blocked_api.get_json()["error"].lower()

    blocked_page = client.get("/test/40")
    assert blocked_page.status_code == 302
    assert "expired=1" in blocked_page.headers["Location"]
    assert "Renew Pro Mode" in client.get("/pro").get_data(as_text=True)
    assert "Pro Mode Expired" in client.get("/profile").get_data(as_text=True)

    # Also test legacy user doc missing pro_expires_at but upgraded 100 days ago
    db.get_db()["users"].update_one(
        {"id": user["id"]},
        {"$set": {"is_pro": True, "pro_upgraded_at": past_start.isoformat()}, "$unset": {"pro_expires_at": ""}},
    )
    legacy_expired = db.get_user_by_id(user["id"])
    assert legacy_expired is not None and legacy_expired["is_pro"] is False and legacy_expired["pro_expired"] is True

    # Renew via Razorpay payment verify -> unlocked again for another 99 days
    pay_csrf = _extract_csrf(client.get("/payment").get_data(as_text=True))
    sig = hmac.new(b"sec_test_99days", b"order_renew_1|pay_renew_1", hashlib.sha256).hexdigest()
    renew_resp = client.post(
        "/api/razorpay/verify",
        headers={"X-CSRF-Token": pay_csrf},
        json={
            "razorpay_order_id": "order_renew_1",
            "razorpay_payment_id": "pay_renew_1",
            "razorpay_signature": sig,
            "payer_name": "Paid Student",
        },
    )
    assert renew_resp.status_code == 200
    renew_json = renew_resp.get_json()
    assert renew_json["pro_unlocked"] is True
    assert renew_json["pro_valid_days"] == 99
    assert renew_json["pro_expires_at"] is not None

    renewed_user = db.get_user_by_id(user["id"])
    assert renewed_user is not None
    assert renewed_user["is_pro"] is True
    assert renewed_user["pro_expired"] is False
    assert renewed_user["pro_days_remaining"] == 99
    assert client.get("/api/paper/40").status_code == 200


def test_homepage_updates_box_and_admin_crud():
    anon = vortex_app.app.test_client()
    home_empty = anon.get("/").get_data(as_text=True)
    assert 'id="portalUpdatesBox"' in home_empty
    assert "Latest Updates" in home_empty
    assert "New Papers" not in home_empty
    assert "updates-empty" in home_empty
    assert anon.get("/api/updates").get_json()["updates"] == []

    # Anonymous access to admin updates API is rejected (401)
    assert anon.get("/api/admin/updates").status_code == 401
    assert anon.post("/api/admin/updates", json={"title": "Test", "series": "cce"}).status_code == 401
    assert anon.delete("/api/admin/updates/1").status_code == 401

    # Non-admin user is rejected (403)
    db.create_user("Normal Student", "upduser@example.com", "Password123", phone="9876500555")
    user_client = vortex_app.app.test_client()
    ucsf = _extract_csrf(user_client.get("/login").get_data(as_text=True))
    user_client.post(
        "/login",
        data={"csrf_token": ucsf, "identifier": "upduser@example.com", "password": "Password123"},
    )
    assert user_client.get("/api/admin/updates").status_code == 403
    assert user_client.post("/api/admin/updates", json={"title": "Blocked", "series": "cce"}).status_code == 403
    assert user_client.delete("/api/admin/updates/1").status_code == 403

    # Admin login
    db.create_user("Updates Admin", "updadmin@example.com", "Password123", phone="9876500666", role="admin")
    admin_client = vortex_app.app.test_client()
    acsf = _extract_csrf(admin_client.get("/login").get_data(as_text=True))
    admin_client.post(
        "/login",
        data={"csrf_token": acsf, "identifier": "updadmin@example.com", "password": "Password123"},
    )

    admin_html = admin_client.get("/admin").get_data(as_text=True)
    assert 'id="updatesTab"' in admin_html
    assert 'id="adminUpdateForm"' in admin_html
    assert 'id="quickPostUpdateBtn"' in admin_html

    # Validation checks
    bad_title = admin_client.post("/api/admin/updates", json={"title": "A", "series": "cce"})
    assert bad_title.status_code == 400
    bad_series = admin_client.post("/api/admin/updates", json={"title": "Valid Title", "series": "unknown"})
    assert bad_series.status_code == 400

    # Create series-specific update and general update
    r1 = admin_client.post(
        "/api/admin/updates",
        json={"title": "CCE Paper 41 Added", "message": "Fresh full-length mock live now.", "series": "cce"},
    )
    assert r1.status_code == 201
    u1 = r1.get_json()["update"]
    assert u1["series"] == "cce"
    assert u1["series_label"] == "GSSSB CCE"
    assert u1["series_url"] == "/cce-test-series"
    assert u1["expires_at"] is not None
    assert u1["expires_in_hours"] == 24

    r2 = admin_client.post(
        "/api/admin/updates",
        json={"title": "Weekly Schedule Notice", "message": "All series active.", "series": ""},
    )
    assert r2.status_code == 201
    u2 = r2.get_json()["update"]
    assert u2["series_label"] == "General Update"
    assert u2["series_url"] == ""

    # Public API & homepage render newest-first inside #portalUpdatesBox with ticker markup
    pub_updates = anon.get("/api/updates").get_json()["updates"]
    assert [u["id"] for u in pub_updates[:2]] == [u2["id"], u1["id"]]

    home_html = anon.get("/").get_data(as_text=True)
    assert 'id="updatesTickerList"' in home_html
    assert 'id="updatesStepPill"' in home_html
    assert "1 / 2" in home_html
    assert "data-expires-at=" in home_html
    assert "CCE Paper 41 Added" in home_html
    assert "Weekly Schedule Notice" in home_html
    assert "/cce-test-series" in home_html
    assert "Open Series" in home_html

    admin_list = admin_client.get("/api/admin/updates").get_json()["updates"]
    assert len(admin_list) >= 2

    # Missing delete returns 404; valid deletes remove updates from homepage
    assert admin_client.delete("/api/admin/updates/999999").status_code == 404
    assert admin_client.delete(f"/api/admin/updates/{u1['id']}").status_code == 200
    assert admin_client.delete(f"/api/admin/updates/{u2['id']}").status_code == 200
    assert anon.get("/api/updates").get_json()["updates"] == []
    home_cleared = anon.get("/").get_data(as_text=True)
    assert "CCE Paper 41 Added" not in home_cleared
    assert "updates-empty" in home_cleared


def test_updates_auto_expire_after_24_hours():
    from datetime import datetime, timedelta, timezone

    fresh = db.create_update("Fresh Update", "Valid for 24h", "cce")
    old = db.create_update("Expired Update", "Older than 24h", "gpsc")
    legacy = db.create_update("Legacy Old Update", "Missing expires_at", "civil")

    now = datetime.now(timezone.utc)
    # Expire `old` via expires_at, and `legacy` via created_at > 24h ago with missing expires_at
    db.get_db()["updates"].update_one(
        {"id": old["id"]},
        {"$set": {"expires_at": (now - timedelta(minutes=2)).isoformat()}},
    )
    db.get_db()["updates"].update_one(
        {"id": legacy["id"]},
        {"$set": {"created_at": (now - timedelta(hours=25)).isoformat()}, "$unset": {"expires_at": ""}},
    )

    client = vortex_app.app.test_client()
    pub_updates = client.get("/api/updates").get_json()["updates"]
    assert [u["id"] for u in pub_updates] == [fresh["id"]]

    # Expired updates are permanently purged from MongoDB collection
    assert db.get_db()["updates"].find_one({"id": old["id"]}) is None
    assert db.get_db()["updates"].find_one({"id": legacy["id"]}) is None
    assert db.get_db()["updates"].find_one({"id": fresh["id"]}) is not None

    # Homepage only shows active update (no multi-item counter pill when 1 item remains)
    home_html = client.get("/").get_data(as_text=True)
    assert "Fresh Update" in home_html
    assert "Expired Update" not in home_html
    assert "Legacy Old Update" not in home_html
    assert 'id="updatesStepPill"' not in home_html

    # Clean up remaining active update -> homepage returns empty state
    db.delete_update(fresh["id"])
    assert client.get("/api/updates").get_json()["updates"] == []


def test_homepage_quotes_crud_and_admin_permissions():
    anon = vortex_app.app.test_client()
    pub_quotes = anon.get("/api/quotes").get_json()["quotes"]
    assert len(pub_quotes) == len(db.DEFAULT_HERO_QUOTES)
    assert "storm is" in pub_quotes[-1]["text"]

    # Unauthorized requests blocked (401 anonymous, 403 non-admin)
    assert anon.get("/api/admin/quotes").status_code == 401
    assert anon.post("/api/admin/quotes", json={"text": "Nope"}).status_code == 401
    assert anon.put("/api/admin/quotes/1", json={"text": "Nope"}).status_code == 401
    assert anon.delete("/api/admin/quotes/1").status_code == 401

    db.create_user("Quote User", "quser@example.com", "Password123", phone="9876500701")
    user_client = vortex_app.app.test_client()
    ucsf = _extract_csrf(user_client.get("/login").get_data(as_text=True))
    user_client.post(
        "/login",
        data={"csrf_token": ucsf, "identifier": "quser@example.com", "password": "Password123"},
    )
    assert user_client.get("/api/admin/quotes").status_code == 403
    assert user_client.post("/api/admin/quotes", json={"text": "Blocked quote"}).status_code == 403
    assert user_client.put("/api/admin/quotes/1", json={"text": "Blocked edit"}).status_code == 403
    assert user_client.delete("/api/admin/quotes/1").status_code == 403

    # Admin manages quotes from Admin panel
    db.create_user("Quote Admin", "qadmin@example.com", "Password123", phone="9876500702", role="admin")
    admin_client = vortex_app.app.test_client()
    acsf = _extract_csrf(admin_client.get("/login").get_data(as_text=True))
    admin_client.post(
        "/login",
        data={"csrf_token": acsf, "identifier": "qadmin@example.com", "password": "Password123"},
    )

    admin_html = admin_client.get("/admin").get_data(as_text=True)
    assert 'id="adminQuotesList"' in admin_html
    assert 'id="addQuoteBtn"' in admin_html
    assert 'id="quoteModal"' in admin_html

    # Validation & missing resource handling
    assert admin_client.post("/api/admin/quotes", json={"text": "Hi"}).status_code == 400
    assert admin_client.put("/api/admin/quotes/999999", json={"text": "Missing quote"}).status_code == 404
    assert admin_client.delete("/api/admin/quotes/999999").status_code == 404

    # Add new quote (outer quotes stripped cleanly) & reject duplicate
    add_res = admin_client.post("/api/admin/quotes", json={"text": ' "Consistency beats intensity every time." '})
    assert add_res.status_code == 201
    added = add_res.get_json()["quote"]
    assert added["text"] == "Consistency beats intensity every time."
    dup_res = admin_client.post("/api/admin/quotes", json={"text": "  consistency   beats intensity every time. "})
    assert dup_res.status_code == 400

    # Edit first quote & reject editing to an existing duplicate
    first_id = pub_quotes[0]["id"]
    dup_edit = admin_client.put(f"/api/admin/quotes/{first_id}", json={"text": "Consistency beats intensity every time."})
    assert dup_edit.status_code == 400
    edit_res = admin_client.put(f"/api/admin/quotes/{first_id}", json={"text": "Updated Champion Quote."})
    assert edit_res.status_code == 200
    assert edit_res.get_json()["quote"]["text"] == "Updated Champion Quote."

    # Even if a duplicate row exists directly in DB, list_quotes deduplicates it
    db.get_db()["quotes"].insert_one(
        {
            "id": 999,
            "text": "updated   champion quote.",
            "created_by": "Legacy",
            "created_at": added["created_at"],
            "updated_at": added["created_at"],
        }
    )
    deduped_texts = [q["text"] for q in anon.get("/api/quotes").get_json()["quotes"]]
    assert deduped_texts.count("Updated Champion Quote.") == 1
    assert "updated   champion quote." not in deduped_texts
    db.get_db()["quotes"].delete_one({"id": 999})

    # Remove second quote
    second_id = pub_quotes[1]["id"]
    second_text = pub_quotes[1]["text"]
    assert admin_client.delete(f"/api/admin/quotes/{second_id}").status_code == 200

    # Homepage reflects edited, added, and removed quotes dynamically
    import json as _json
    import re as _re

    home_html = anon.get("/").get_data(as_text=True)
    match = _re.search(r"const heroQuotes = (\[.*?\]);", home_html)
    assert match is not None
    rendered_quotes = _json.loads(match.group(1))
    assert "Updated Champion Quote." in rendered_quotes
    assert "Consistency beats intensity every time." in rendered_quotes
    assert second_text not in rendered_quotes

    # Deleting all quotes keeps list empty instead of re-seeding defaults
    for q in admin_client.get("/api/admin/quotes").get_json()["quotes"]:
        assert admin_client.delete(f"/api/admin/quotes/{q['id']}").status_code == 200
    assert anon.get("/api/quotes").get_json()["quotes"] == []


def test_homepage_english_gujarati_language_toggle():
    anon = vortex_app.app.test_client()
    home_html = anon.get("/").get_data(as_text=True)

    # Language switcher sits directly to the left of the Pro ₹99 button
    assert 'id="homeLangToggle"' in home_html
    assert 'id="homeProBtn"' in home_html
    assert home_html.index('id="homeLangToggle"') < home_html.index('id="homeProBtn"')
    assert 'data-lang="en"' in home_html
    assert 'data-lang="gu"' in home_html
    assert "English" in home_html
    assert "ગુજરાતી" in home_html

    # Gujarati dictionary and hero quote translations are embedded for instant switching
    assert "ઉપલબ્ધ ટેસ્ટ સિરીઝ" in home_html
    assert "તાજા અપડેટ્સ" in home_html
    assert "પ્રો ₹99" in home_html
    assert "આગળ વધો" in home_html
    assert "HERO_QUOTES_GU" in home_html


def test_completed_paper_skips_instructions_page_on_reopen():
    def _q_payload(num: int):
        return {
            "number": num,
            "section": "English",
            "text": f"Question {num}",
            "options": [
                {"id": 1, "text": "Opt A", "images": []},
                {"id": 2, "text": "Opt B", "images": []},
            ],
            "correct_option": 1,
        }

    db.save_series_dataset(
        "cce",
        {
            "papers": [
                {
                    "id": 1,
                    "title": "Paper 1",
                    "date": "28/09/2026",
                    "time": "5:00 PM - 7:00 PM",
                    "duration_minutes": 120,
                    "question_count": 1,
                    "is_pro": False,
                    "sections": ["English"],
                    "questions": [_q_payload(1)],
                },
                {
                    "id": 2,
                    "title": "Paper 2",
                    "date": "28/09/2026",
                    "time": "11:00 AM - 1:00 PM",
                    "duration_minutes": 120,
                    "question_count": 1,
                    "is_pro": False,
                    "sections": ["English"],
                    "questions": [_q_payload(1)],
                },
            ]
        },
    )
    vortex_app._DATA_CACHE = None

    db.create_user("Sheet Viewer", "sheet@example.com", "Password123", phone="9876500801")
    client = vortex_app.app.test_client()
    csrf = _extract_csrf(client.get("/login").get_data(as_text=True))
    client.post(
        "/login",
        data={"csrf_token": csrf, "identifier": "sheet@example.com", "password": "Password123"},
    )

    # Fresh paper opens Instructions visible, embeds paper without answer key, and hides Result
    import json as _json
    import re as _re

    fresh_html = client.get("/test/1").get_data(as_text=True)
    assert '<body class="test-page">' in fresh_html
    assert '<main class="instructions-layout" id="instructionsLayout">' in fresh_html
    assert '<main class="result-layout" id="resultLayout" hidden>' in fresh_html
    assert 'test.js?v=8' in fresh_html
    fresh_match = _re.search(r"window\.VORTEX_INITIAL_PAPER = (\{.*?\});", fresh_html)
    assert fresh_match is not None
    fresh_payload = _json.loads(fresh_match.group(1))
    assert fresh_payload["id"] == 1
    assert len(fresh_payload["questions"]) == 1
    assert "correct_option" not in fresh_payload["questions"][0]

    # Submit Paper 1 -> reopening /test/1 opens directly in Result/Answer Sheet mode with embedded result
    sub_res = client.post("/api/submit/1", json={"answers": {"1": 1}, "marked": []})
    assert sub_res.status_code == 200

    completed_html = client.get("/test/1").get_data(as_text=True)
    assert '<body class="test-page result-mode">' in completed_html
    assert '<main class="instructions-layout" id="instructionsLayout" hidden>' in completed_html
    assert '<main class="result-layout" id="resultLayout">' in completed_html
    comp_match = _re.search(r"window\.VORTEX_INITIAL_PAPER = (\{.*?\});", completed_html)
    assert comp_match is not None
    comp_payload = _json.loads(comp_match.group(1))
    assert comp_payload["attempt"]["submitted"] is True
    assert comp_payload["attempt"]["result"]["correct"] == 1

    # Paper 2 started-only -> hides Instructions and shows boot loader for auto-submit
    assert client.post("/api/attempt/start/2").status_code == 200
    started_html = client.get("/test/2").get_data(as_text=True)
    assert '<main class="instructions-layout" id="instructionsLayout" hidden>' in started_html
    assert '<main class="instructions-layout" id="testBootCard">' in started_html


def test_admin_can_hide_and_unhide_homepage_boxes():
    anon = vortex_app.app.test_client()
    vis_resp = anon.get("/api/homepage-visibility")
    assert vis_resp.status_code == 200
    vis = vis_resp.get_json()["visibility"]
    assert all(vis[k] is True for k in db.HOMEPAGE_BOX_KEYS)

    default_home = anon.get("/").get_data(as_text=True)
    assert "folders-grid--cols-4" in default_home
    assert 'href="/cce-test-series"' in default_home
    assert 'id="portalUpdatesBox"' in default_home

    # Unauthorized blocked (401 anonymous, 403 non-admin)
    assert anon.get("/api/admin/homepage-boxes").status_code == 401
    assert anon.put("/api/admin/homepage-boxes", json={"key": "cce", "visible": False}).status_code == 401

    db.create_user("Box Student", "boxuser@example.com", "Password123", phone="9876500901")
    user_client = vortex_app.app.test_client()
    ucsf = _extract_csrf(user_client.get("/login").get_data(as_text=True))
    user_client.post(
        "/login",
        data={"csrf_token": ucsf, "identifier": "boxuser@example.com", "password": "Password123"},
    )
    assert user_client.get("/api/admin/homepage-boxes").status_code == 403
    assert user_client.put("/api/admin/homepage-boxes", json={"key": "cce", "visible": False}).status_code == 403

    # Admin login
    db.create_user("Box Admin", "boxadmin@example.com", "Password123", phone="9876500902", role="admin")
    admin_client = vortex_app.app.test_client()
    acsf = _extract_csrf(admin_client.get("/login").get_data(as_text=True))
    admin_client.post(
        "/login",
        data={"csrf_token": acsf, "identifier": "boxadmin@example.com", "password": "Password123"},
    )

    admin_html = admin_client.get("/admin").get_data(as_text=True)
    assert 'id="homepageBoxesCard"' in admin_html
    assert 'id="adminBoxesList"' in admin_html
    assert 'id="showAllBoxesBtn"' in admin_html

    boxes_cfg = admin_client.get("/api/admin/homepage-boxes").get_json()["boxes"]
    box_urls = {b["key"]: b.get("url", "") for b in boxes_cfg}
    assert box_urls == {
        "cce": "/cce-test-series",
        "gpsc": "/gpsc-test-series",
        "civil": "/civil-engineering-test",
        "gpsc_civil": "/gpsc-civil-engineering-test",
        "hero_box": "",
        "updates_box": "",
        "footer_box": "",
    }

    # Validation checks
    assert admin_client.put("/api/admin/homepage-boxes", json={}).status_code == 400
    assert admin_client.put("/api/admin/homepage-boxes", json={"key": "invalid", "visible": False}).status_code == 400
    assert admin_client.put("/api/admin/homepage-boxes", json={"key": "cce", "visible": "maybe"}).status_code == 400

    # Hide CCE only -> 3 series remain visible
    res1 = admin_client.put("/api/admin/homepage-boxes", json={"key": "cce", "visible": False})
    assert res1.status_code == 200
    assert res1.get_json()["visibility"]["cce"] is False

    home_no_cce = anon.get("/").get_data(as_text=True)
    assert 'href="/cce-test-series"' not in home_no_cce
    assert "folders-grid--cols-3" in home_no_cce
    assert 'href="/gpsc-test-series"' in home_no_cce

    # Even while CCE box is hidden on homepage, Admin can open it directly via its box URL
    hidden_cce_res = admin_client.get(box_urls["cce"])
    assert hidden_cce_res.status_code == 200
    hidden_cce_html = hidden_cce_res.get_data(as_text=True)
    assert "CCE FULL LENGTH TEST" in hidden_cce_html
    assert "CCE CHAPTER TEST" in hidden_cce_html
    assert admin_client.get("/cce-test-series/full-length").status_code == 200
    assert admin_client.get("/cce-test-series/chapter-test").status_code == 200

    # Hide gpsc, civil, updates_box -> only gpsc_civil card + hero remain
    res2 = admin_client.put(
        "/api/admin/homepage-boxes",
        json={"visibility": {"gpsc": False, "civil": False, "updates_box": False}},
    )
    assert res2.status_code == 200
    home_one = anon.get("/").get_data(as_text=True)
    assert "folders-grid--cols-1" in home_one
    assert 'href="/gpsc-civil-engineering-test"' in home_one
    assert 'href="/gpsc-test-series"' not in home_one
    assert 'href="/civil-engineering-test"' not in home_one
    assert 'id="portalUpdatesBox"' not in home_one
    assert 'id="heroQuote"' in home_one

    # Hide remaining series + hero -> sections removed cleanly
    res3 = admin_client.put(
        "/api/admin/homepage-boxes",
        json={"visibility": {"gpsc_civil": False, "hero_box": False}},
    )
    assert res3.status_code == 200
    home_hidden = anon.get("/").get_data(as_text=True)
    assert 'class="papers-section"' not in home_hidden
    assert 'id="heroQuote"' not in home_hidden

    # Unhide all -> everything restored on homepage
    res4 = admin_client.put(
        "/api/admin/homepage-boxes",
        json={"visibility": {k: True for k in db.HOMEPAGE_BOX_KEYS}},
    )
    assert res4.status_code == 200
    home_restored = anon.get("/").get_data(as_text=True)
    assert "folders-grid--cols-4" in home_restored
    assert 'href="/cce-test-series"' in home_restored
    assert 'id="portalUpdatesBox"' in home_restored
    assert 'id="heroQuote"' in home_restored


def test_footer_panel_policy_pages_and_admin_crud():
    anon = vortex_app.app.test_client()

    # Homepage displays the bottom panel without the Vortex copyright line
    home_html = anon.get("/").get_data(as_text=True)
    assert 'id="portalFooterPanel"' in home_html
    assert 'class="footer-brand-copy"' not in home_html
    assert "Practice & Preparation Portal" not in home_html
    assert 'href="/contact"' in home_html
    assert 'href="/privacy-policy"' in home_html
    assert 'href="/terms"' in home_html

    # Dedicated public pages render seeded points cleanly
    for path in ("/contact", "/privacy-policy", "/terms"):
        resp = anon.get(path)
        assert resp.status_code == 200
        body = resp.get_data(as_text=True)
        assert 'id="portalFooterPanel"' in body
        assert 'class="info-point-item"' in body

    pub_all = anon.get("/api/footer-points")
    assert pub_all.status_code == 200
    assert len(pub_all.get_json()["points"]) >= 3

    pub_contact = anon.get("/api/footer-points?section=contact")
    assert pub_contact.status_code == 200
    assert all(p["section"] == "contact" for p in pub_contact.get_json()["points"])

    # Auth enforcement
    assert anon.get("/api/admin/footer-points").status_code == 401
    assert anon.post("/api/admin/footer-points", json={"section": "contact", "text": "Anon test"}).status_code == 401

    db.create_user("Info Student", "infouser@example.com", "Password123", phone="9876500911")
    user_client = vortex_app.app.test_client()
    ucsf = _extract_csrf(user_client.get("/login").get_data(as_text=True))
    user_client.post(
        "/login",
        data={"csrf_token": ucsf, "identifier": "infouser@example.com", "password": "Password123"},
    )
    assert user_client.get("/api/admin/footer-points").status_code == 403
    assert user_client.post("/api/admin/footer-points", json={"section": "contact", "text": "No perm"}).status_code == 403
    assert user_client.put("/api/admin/footer-points/1", json={"section": "contact", "text": "No perm"}).status_code == 403
    assert user_client.delete("/api/admin/footer-points/1").status_code == 403

    # Admin login & admin DOM controls
    db.create_user("Info Admin", "infoadmin@example.com", "Password123", phone="9876500912", role="admin")
    admin_client = vortex_app.app.test_client()
    acsf = _extract_csrf(admin_client.get("/login").get_data(as_text=True))
    admin_client.post(
        "/login",
        data={"csrf_token": acsf, "identifier": "infoadmin@example.com", "password": "Password123"},
    )

    admin_html = admin_client.get("/admin").get_data(as_text=True)
    assert 'id="footerPointsCard"' in admin_html
    assert 'id="adminInfoPointsList"' in admin_html
    assert 'id="addInfoPointBtn"' in admin_html
    assert 'id="infoPointModal"' in admin_html

    # Validation checks
    assert admin_client.post("/api/admin/footer-points", json={"section": "unknown", "text": "Valid text"}).status_code == 400
    assert admin_client.post("/api/admin/footer-points", json={"section": "contact", "text": "hi"}).status_code == 400
    assert admin_client.put("/api/admin/footer-points/999999", json={"section": "privacy", "text": "Missing"}).status_code == 404
    assert admin_client.delete("/api/admin/footer-points/999999").status_code == 404

    # Create point in Contact Details
    c_res = admin_client.post(
        "/api/admin/footer-points",
        json={
            "section": "contact",
            "label": "Office Helpline",
            "text": "Call helpline Mon-Sat between 10 AM and 6 PM.",
        },
    )
    assert c_res.status_code == 201
    created = c_res.get_json()["point"]
    assert created["section"] == "contact"

    contact_html = anon.get("/contact").get_data(as_text=True)
    assert "Office Helpline" in contact_html
    assert "Call helpline Mon-Sat between 10 AM and 6 PM." in contact_html

    # Update point text + move to Privacy Policy
    u_res = admin_client.put(
        f"/api/admin/footer-points/{created['id']}",
        json={
            "section": "privacy",
            "label": "Session Data",
            "text": "Test attempt records are stored strictly for student performance review.",
        },
    )
    assert u_res.status_code == 200
    assert u_res.get_json()["point"]["section"] == "privacy"
    assert "Office Helpline" not in anon.get("/contact").get_data(as_text=True)
    privacy_html = anon.get("/privacy-policy").get_data(as_text=True)
    assert "Session Data" in privacy_html
    assert "Test attempt records are stored strictly for student performance review." in privacy_html

    # XSS payload is safely HTML-escaped on rendered pages
    xss_res = admin_client.post(
        "/api/admin/footer-points",
        json={
            "section": "terms",
            "label": "<script>alert(1)</script>",
            "text": "Read <script>alert(2)</script> carefully before exams.",
        },
    )
    assert xss_res.status_code == 201
    xss_id = xss_res.get_json()["point"]["id"]
    terms_html = anon.get("/terms").get_data(as_text=True)
    assert "<script>alert(1)</script>" not in terms_html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in terms_html

    # Remove created points
    assert admin_client.delete(f"/api/admin/footer-points/{created['id']}").status_code == 200
    assert admin_client.delete(f"/api/admin/footer-points/{xss_id}").status_code == 200
    assert "Session Data" not in anon.get("/privacy-policy").get_data(as_text=True)

    # Admin can toggle visibility of bottom footer panel via homepage-boxes
    hide_res = admin_client.put(
        "/api/admin/homepage-boxes",
        json={"key": "footer_box", "visible": False},
    )
    assert hide_res.status_code == 200
    assert 'id="portalFooterPanel"' not in anon.get("/").get_data(as_text=True)

    show_res = admin_client.put(
        "/api/admin/homepage-boxes",
        json={"key": "footer_box", "visible": True},
    )
    assert show_res.status_code == 200
    assert 'id="portalFooterPanel"' in anon.get("/").get_data(as_text=True)

    # Non-admins cannot update page metadata or contact fields
    assert anon.get("/api/admin/info-pages").status_code == 401
    assert user_client.get("/api/admin/info-pages").status_code == 403
    assert user_client.put("/api/admin/info-pages/contact", json={"title": "Hacked"}).status_code == 403

    # Admin can inspect and edit Contact Details header + email/phone/whatsapp/hours/address
    assert admin_client.put("/api/admin/info-pages/invalid", json={"title": "Test"}).status_code == 400
    assert admin_client.put("/api/admin/info-pages/contact", json={"title": "A"}).status_code == 400

    assert 'id="infoMetaForm"' in admin_html
    assert 'id="infoMetaEmailInput"' in admin_html
    assert 'id="infoMetaPhoneInput"' in admin_html

    meta_res = admin_client.put(
        "/api/admin/info-pages/contact",
        json={
            "eyebrow": "STUDENT DESK",
            "title": "Vortex Helpdesk",
            "subtitle": "Direct helpline and email support for students.",
            "email": "helpdesk@example.com",
            "phone": "+91 9876500001",
            "whatsapp": "@vortexsupport",
            "hours": "Daily 9 AM - 8 PM",
            "address": "Ahmedabad, Gujarat",
        },
    )
    assert meta_res.status_code == 200
    updated_contact = anon.get("/contact").get_data(as_text=True)
    assert "STUDENT DESK" in updated_contact
    assert "Vortex Helpdesk" in updated_contact
    assert "Direct helpline and email support for students." in updated_contact
    assert 'href="mailto:helpdesk@example.com"' in updated_contact
    assert 'href="tel:+91 9876500001"' in updated_contact
    assert "@vortexsupport" in updated_contact
    assert "Daily 9 AM - 8 PM" in updated_contact
    assert "Ahmedabad, Gujarat" in updated_contact

    priv_meta_res = admin_client.put(
        "/api/admin/info-pages/privacy",
        json={"title": "Data & Privacy Policy", "subtitle": "Updated policy subtitle."},
    )
    assert priv_meta_res.status_code == 200
    assert "Data &amp; Privacy Policy" in anon.get("/privacy-policy").get_data(as_text=True)


def test_feedback_page_submission_and_admin_management():
    anon = vortex_app.app.test_client()

    # Homepage bottom panel links to /feedback
    home_html = anon.get("/").get_data(as_text=True)
    assert 'href="/feedback"' in home_html

    # /feedback renders options for rating, categories, and message
    fb_html = anon.get("/feedback").get_data(as_text=True)
    assert 'id="feedbackForm"' in fb_html
    assert 'id="fbRatingGroup"' in fb_html
    assert 'id="fbCategoryGroup"' in fb_html
    assert 'id="portalFooterPanel"' in fb_html
    csrf = _extract_csrf(fb_html)

    # CSRF is required for feedback submissions
    no_csrf = anon.post(
        "/api/feedback",
        json={"rating": 5, "category": "general", "message": "Missing CSRF should fail."},
    )
    assert no_csrf.status_code == 400

    # Validation checks
    bad_cat = anon.post(
        "/api/feedback",
        headers={"X-CSRF-Token": csrf},
        json={"rating": 5, "category": "invalid_cat", "message": "Great platform!"},
    )
    assert bad_cat.status_code == 400

    bad_rating = anon.post(
        "/api/feedback",
        headers={"X-CSRF-Token": csrf},
        json={"rating": 9, "category": "general", "message": "Great platform!"},
    )
    assert bad_rating.status_code == 400

    short_msg = anon.post(
        "/api/feedback",
        headers={"X-CSRF-Token": csrf},
        json={"rating": 4, "category": "feature", "message": "ok"},
    )
    assert short_msg.status_code == 400

    # Guest visitor submits valid feedback
    guest_res = anon.post(
        "/api/feedback",
        headers={"X-CSRF-Token": csrf},
        json={
            "rating": 5,
            "category": "feature",
            "name": "Aspirant Guest",
            "contact": "guest@example.com",
            "message": "Please add sectional timer practice mode for CCE tests.",
        },
    )
    assert guest_res.status_code == 201
    guest_fb = guest_res.get_json()["feedback"]
    assert guest_fb["status"] == "new"
    assert guest_fb["rating"] == 5
    assert guest_fb["category"] == "feature"

    # Logged-in student auto-fills user identity when name/contact omitted
    db.create_user("Feedback Student", "fbuser@example.com", "Password123", phone="9876500921")
    user_client = vortex_app.app.test_client()
    ucsf = _extract_csrf(user_client.get("/login").get_data(as_text=True))
    user_client.post(
        "/login",
        data={"csrf_token": ucsf, "identifier": "fbuser@example.com", "password": "Password123"},
    )
    user_fb_csrf = _extract_csrf(user_client.get("/feedback").get_data(as_text=True))
    user_res = user_client.post(
        "/api/feedback",
        headers={"X-CSRF-Token": user_fb_csrf},
        json={
            "rating": 4,
            "category": "papers",
            "message": "Hard shift geometry questions were very helpful!",
        },
    )
    assert user_res.status_code == 201
    user_fb = user_res.get_json()["feedback"]
    assert user_fb["name"] == "Feedback Student"
    assert user_fb["contact"] == "fbuser@example.com"

    # Non-admins cannot access admin feedback management endpoints
    assert anon.get("/api/admin/feedback").status_code == 401
    assert user_client.get("/api/admin/feedback").status_code == 403
    assert user_client.patch(f"/api/admin/feedback/{guest_fb['id']}", json={"status": "reviewed"}).status_code == 403
    assert user_client.delete(f"/api/admin/feedback/{guest_fb['id']}").status_code == 403

    # Admin lists, marks reviewed, and deletes feedback
    db.create_user("Feedback Admin", "fbadmin@example.com", "Password123", phone="9876500922", role="admin")
    admin_client = vortex_app.app.test_client()
    acsf = _extract_csrf(admin_client.get("/login").get_data(as_text=True))
    admin_client.post(
        "/login",
        data={"csrf_token": acsf, "identifier": "fbadmin@example.com", "password": "Password123"},
    )
    admin_html = admin_client.get("/admin").get_data(as_text=True)
    assert 'id="adminFeedbackCard"' in admin_html
    assert 'id="adminFeedbackList"' in admin_html

    listed = admin_client.get("/api/admin/feedback").get_json()["feedbacks"]
    assert len(listed) >= 2
    assert any("sectional timer practice mode" in f["message"] for f in listed)

    assert admin_client.patch(f"/api/admin/feedback/{guest_fb['id']}", json={"status": "bad"}).status_code == 400
    assert admin_client.patch("/api/admin/feedback/999999", json={"status": "reviewed"}).status_code == 404
    assert admin_client.patch(f"/api/admin/feedback/{guest_fb['id']}", json={"status": "reviewed"}).status_code == 200

    assert admin_client.delete(f"/api/admin/feedback/{guest_fb['id']}").status_code == 200
    assert admin_client.delete("/api/admin/feedback/999999").status_code == 404
    remaining = admin_client.get("/api/admin/feedback").get_json()["feedbacks"]
    assert all(f["id"] != guest_fb["id"] for f in remaining)


def test_cce_two_subfolders_full_length_and_chapter_test():
    db.save_series_dataset(
        "cce",
        {
            "papers": [
                {
                    "id": 1,
                    "title": "Paper 1",
                    "date": "27/09/2026",
                    "time": "9:00 AM - 11:00 AM",
                    "duration_minutes": 120,
                    "question_count": 1,
                    "is_pro": False,
                    "sections": ["English"],
                    "questions": [
                        {
                            "number": 1,
                            "section": "English",
                            "text": "Q1",
                            "options": [{"id": i, "text": f"Opt {i}", "images": []} for i in range(1, 5)],
                            "correct_option": 1,
                            "correct_options": [1],
                            "stem_images": [],
                        }
                    ],
                }
            ]
        },
    )
    anon = vortex_app.app.test_client()

    # Homepage still points CCE card to /cce-test-series
    home_html = anon.get("/").get_data(as_text=True)
    assert 'href="/cce-test-series"' in home_html

    # /cce-test-series renders the 2 folder cards matching homepage style
    hub_resp = anon.get("/cce-test-series")
    assert hub_resp.status_code == 200
    hub_html = hub_resp.get_data(as_text=True)
    assert "CCE FULL LENGTH TEST" in hub_html
    assert "CCE CHAPTER TEST" in hub_html
    assert "(CCE 2026 PYQs)" in hub_html
    assert 'href="/cce-test-series/full-length"' in hub_html
    assert 'href="/cce-test-series/chapter-test"' in hub_html
    assert "folders-grid--cols-2" in hub_html
    assert 'href="/test/1"' not in hub_html

    # CCE Full Length Test holds all existing CCE papers + difficulty legend
    full_resp = anon.get("/cce-test-series/full-length")
    assert full_resp.status_code == 200
    full_html = full_resp.get_data(as_text=True)
    assert "(CCE 2026 PYQS" in full_html
    assert 'href="/cce-test-series"' in full_html
    assert 'href="/test/1"' in full_html
    assert "Paper 1" in full_html
    assert "Scoring scheme:" in full_html

    # Opening a CCE full-length paper points back links to /cce-test-series/full-length
    paper_html = anon.get("/test/1").get_data(as_text=True)
    assert 'href="/cce-test-series/full-length"' in paper_html

    # CCE Chapter Test folder contains 5 subject folders
    chap_resp = anon.get("/cce-test-series/chapter-test")
    assert chap_resp.status_code == 200
    chap_html = chap_resp.get_data(as_text=True)
    assert 'href="/cce-test-series"' in chap_html
    assert "folders-grid--cols-3" in chap_html
    for slug, heading in (
        ("reasoning", "REASONING"),
        ("maths", "MATHS"),
        ("gujarati", "GUJARATI"),
        ("english", "ENGLISH"),
        ("general-knowledge", "GENERAL KNOWLEDGE"),
    ):
        assert heading in chap_html
        assert f'href="/cce-test-series/chapter-test/{slug}"' in chap_html
        sub_resp = anon.get(f"/cce-test-series/chapter-test/{slug}")
        assert sub_resp.status_code == 200
        sub_html = sub_resp.get_data(as_text=True)
        assert 'href="/cce-test-series/chapter-test"' in sub_html
        assert 'class="paper-box"' not in sub_html

    assert anon.get("/cce-test-series/chapter-test/unknown-subject").status_code == 404


def test_cce_chapter_tests_import_chapter_names_and_pro_lock(tmp_path: Path):
    import json as _json
    import zipfile as _zipfile
    import import_cce_chapters

    zip_path = tmp_path / "sample_chapters.zip"
    manifest = {
        "source_pdf": "sample.pdf",
        "total_subjects": 2,
        "total_chapters": 2,
        "total_questions": 3,
        "total_with_answer": 2,
        "subjects": {
            "Reasoning": [
                {
                    "chapter_number": 1,
                    "chapter_name": "01. Series",
                    "json_file": "01_Series.json",
                    "total_questions": 2,
                    "with_answer": 1,
                }
            ],
            "Maths": [
                {
                    "chapter_number": 6,
                    "chapter_name": "06. Simple Interest",
                    "json_file": "06_Simple_Interest.json",
                    "total_questions": 2,
                    "with_answer": 2,
                }
            ],
        },
    }
    reasoning_ch = {
        "subject": "Reasoning",
        "chapter_number": 1,
        "chapter": "01. Series",
        "total_questions": 2,
        "questions": [
            {
                "qno": 1,
                "question": "5, 10, 15, ?",
                "options": {"A": "20", "B": "25", "C": "30", "D": "35"},
                "answer": "A",
                "exam": "CCE 2026",
            },
            {
                "qno": 2,
                "question": "No key sample",
                "options": {"A": "1", "B": "2", "C": "3", "D": "4"},
                "answer": "",
                "exam": "CCE 2026",
            },
        ],
    }
    maths_ch = {
        "subject": "Maths",
        "chapter_number": 6,
        "chapter": "06. Simple Interest",
        "total_questions": 2,
        "questions": [
            {
                "qno": 1,
                "question": "Multi key sample",
                "options": {"A": "10", "B": "20", "C": "30", "D": "40"},
                "answer": "A&C",
                "exam": "CCE 2026",
            },
            {
                "qno": 2,
                "question": "Inline opts question?\n(A) ₹52 (B) ₹65 (C) ₹18 D) ₹75",
                "options": {"A": "", "B": "", "C": "", "D": ""},
                "answer": "D",
                "exam": "CCE 2026",
            },
        ],
    }
    with _zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("manifest.json", _json.dumps(manifest))
        zf.writestr("Reasoning/01_Series.json", _json.dumps(reasoning_ch))
        zf.writestr("Maths/06_Simple_Interest.json", _json.dumps(maths_ch))

    summary = import_cce_chapters.import_chapters_from_zip(zip_path)
    assert summary["chapters"] == 2
    assert summary["questions"] == 4
    assert summary["by_subject"] == {"reasoning": 1, "maths": 1}
    vortex_app._CCE_CHAPTER_DATA_CACHE = None

    anon = vortex_app.app.test_client()

    # CCE hub shows Pro lock pill and chapter count on CCE CHAPTER TEST card
    hub_html = anon.get("/cce-test-series").get_data(as_text=True)
    assert "🔒 PRO ₹99" in hub_html
    assert "/2 tests" in hub_html

    # Subject hub shows Pro lock banner + real per-subject test counts
    chap_hub_html = anon.get("/cce-test-series/chapter-test").get_data(as_text=True)
    assert "Pro Mode Folder" in chap_hub_html
    assert "/1 tests" in chap_hub_html
    assert "0 / 2 completed" in chap_hub_html

    # Reasoning folder renders chapter name instead of "Paper 1" and shows Pro lock badge
    r_html = anon.get("/cce-test-series/chapter-test/reasoning").get_data(as_text=True)
    assert "01. Series" in r_html
    assert "Paper 1" not in r_html
    assert "2 Questions" in r_html
    assert "🔒 PRO ₹99" in r_html

    # Maths folder renders inline-extracted options test card
    m_html = anon.get("/cce-test-series/chapter-test/maths").get_data(as_text=True)
    assert "06. Simple Interest" in m_html
    assert "Paper 6" not in m_html

    # Free user / guest is locked out of chapter test routes & APIs
    assert anon.get("/test/2001").status_code == 302
    assert "locked_type=chapter" in anon.get("/test/2001").headers["Location"]
    assert anon.get("/api/paper/2001").status_code == 403
    assert anon.post("/api/attempt/start/2001").status_code == 403

    free_user = db.create_user("Free Chap", "freechap@example.com", "Password123", phone="9876501111")
    free_client = vortex_app.app.test_client()
    f_csrf = _extract_csrf(free_client.get("/login").get_data(as_text=True))
    free_client.post(
        "/login",
        data={"csrf_token": f_csrf, "identifier": "freechap@example.com", "password": "Password123"},
    )
    assert free_client.get("/test/2001").status_code == 302
    assert free_client.get("/api/paper/2001").status_code == 403
    assert free_client.post("/api/submit/2001", json={"answers": {"1": 1}, "marked": []}).status_code == 403

    # Pro user unlocks chapter tests, sees Start ->, and multi-key + missing-key + inline opts grade cleanly
    db.upgrade_user_to_pro(free_user["id"])
    r_pro_html = free_client.get("/cce-test-series/chapter-test/reasoning").get_data(as_text=True)
    assert "Start →" in r_pro_html
    assert "🔒 PRO ₹99" not in r_pro_html

    t_resp = free_client.get("/test/2001")
    assert t_resp.status_code == 200
    assert "01. Series" in t_resp.get_data(as_text=True)
    assert '/cce-test-series/chapter-test/reasoning' in t_resp.get_data(as_text=True)

    # Submit Reasoning: Q1 correct (1), Q2 has no official key (selected 2 -> no -0.25 penalty)
    sub_r = free_client.post("/api/submit/2001", json={"answers": {"1": 1, "2": 2}, "marked": []})
    assert sub_r.status_code == 200
    sub_r_data = sub_r.get_json()
    assert sub_r_data["correct"] == 1
    assert sub_r_data["wrong"] == 0
    assert sub_r_data["score"] == 1

    # Submit Maths: Q1 multi-key A&C (selecting C=3 is correct), Q2 inline opts (D=4 is correct)
    m_payload = free_client.get("/api/paper/2002").get_json()
    assert [opt["text"] for opt in m_payload["questions"][1]["options"]] == ["₹52", "₹65", "₹18", "₹75"]
    sub_m = free_client.post("/api/submit/2002", json={"answers": {"1": 3, "2": 4}, "marked": []})
    assert sub_m.status_code == 200
    sub_m_data = sub_m.get_json()
    assert sub_m_data["correct"] == 2
    assert sub_m_data["wrong"] == 0
    assert sub_m_data["score"] == 2


def test_reasoning_data_sufficiency_splits_into_three_parts(tmp_path: Path):
    import json as _json
    import zipfile as _zipfile
    import import_cce_chapters

    zip_path = tmp_path / "ds_split.zip"
    manifest = {
        "source_pdf": "sample.pdf",
        "total_subjects": 1,
        "total_chapters": 1,
        "total_questions": 7,
        "total_with_answer": 7,
        "subjects": {
            "Reasoning": [
                {
                    "chapter_number": 23,
                    "chapter_name": "23. Data Sufficiency",
                    "json_file": "23_Data_Sufficiency.json",
                    "total_questions": 7,
                    "with_answer": 7,
                }
            ]
        },
    }
    ds_ch = {
        "subject": "Reasoning",
        "chapter_number": 23,
        "chapter": "23. Data Sufficiency",
        "total_questions": 7,
        "questions": [
            {
                "qno": idx,
                "question": f"Data sufficiency Q{idx}",
                "options": {"A": "1", "B": "2", "C": "3", "D": "4"},
                "answer": "A",
                "exam": "CCE 2026",
            }
            for idx in range(1, 8)
        ],
    }
    with _zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("manifest.json", _json.dumps(manifest))
        zf.writestr("Reasoning/23_Data_Sufficiency.json", _json.dumps(ds_ch))

    summary = import_cce_chapters.import_chapters_from_zip(zip_path)
    assert summary["chapters"] == 3
    assert summary["questions"] == 7
    assert summary["by_subject"] == {"reasoning": 3}
    vortex_app._CCE_CHAPTER_DATA_CACHE = None

    ds_papers = vortex_app.load_cce_chapter_data()["papers"]
    assert [(p["chapter_number"], p["title"], p["question_count"]) for p in ds_papers] == [
        (23, "23. Data Sufficiency-1", 3),
        (24, "24. Data Sufficiency-2", 2),
        (25, "25. Data Sufficiency-3", 2),
    ]
    assert [q["number"] for q in ds_papers[1]["questions"]] == [1, 2]
    assert ds_papers[1]["questions"][0]["text"] == "Data sufficiency Q4"
    assert ds_papers[2]["questions"][0]["text"] == "Data sufficiency Q6"

    r_html = vortex_app.app.test_client().get("/cce-test-series/chapter-test/reasoning").get_data(as_text=True)
    assert "23. Data Sufficiency-1" in r_html
    assert "24. Data Sufficiency-2" in r_html
    assert "25. Data Sufficiency-3" in r_html


def test_cce_chapter_subject_timers_40s_and_20s(tmp_path: Path):
    import json as _json
    import zipfile as _zipfile
    import import_cce_chapters

    def _make_ch(subj: str, num: int, title: str, count: int) -> dict:
        return {
            "subject": subj,
            "chapter_number": num,
            "chapter": title,
            "total_questions": count,
            "questions": [
                {
                    "qno": i,
                    "question": f"{subj} Q{i}",
                    "options": {"A": "1", "B": "2", "C": "3", "D": "4"},
                    "answer": "A",
                    "exam": "CCE 2026",
                }
                for i in range(1, count + 1)
            ],
        }

    zip_path = tmp_path / "timers.zip"
    manifest = {
        "source_pdf": "sample.pdf",
        "total_subjects": 5,
        "total_chapters": 5,
        "total_questions": 20,
        "total_with_answer": 20,
        "subjects": {
            "Reasoning": [{"chapter_number": 1, "chapter_name": "01. Series", "json_file": "01_Series.json"}],
            "Maths": [{"chapter_number": 1, "chapter_name": "01. Simplification", "json_file": "01_Simplification.json"}],
            "English": [{"chapter_number": 1, "chapter_name": "01. Tense", "json_file": "01_Tense.json"}],
            "Gujarati": [{"chapter_number": 1, "chapter_name": "01. Kahevat", "json_file": "01_Kahevat.json"}],
            "General Knowledge": [{"chapter_number": 2, "chapter_name": "02. Culture", "json_file": "02_Culture.json"}],
        },
    }
    with _zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("manifest.json", _json.dumps(manifest))
        zf.writestr("Reasoning/01_Series.json", _json.dumps(_make_ch("Reasoning", 1, "01. Series", 4)))
        zf.writestr("Maths/01_Simplification.json", _json.dumps(_make_ch("Maths", 1, "01. Simplification", 5)))
        zf.writestr("English/01_Tense.json", _json.dumps(_make_ch("English", 1, "01. Tense", 3)))
        zf.writestr("Gujarati/01_Kahevat.json", _json.dumps(_make_ch("Gujarati", 1, "01. Kahevat", 4)))
        zf.writestr("General Knowledge/02_Culture.json", _json.dumps(_make_ch("General Knowledge", 2, "02. Culture", 6)))

    import_cce_chapters.import_chapters_from_zip(zip_path)
    vortex_app._CCE_CHAPTER_DATA_CACHE = None

    by_subj = {p["subject_slug"]: p for p in vortex_app.load_cce_chapter_data()["papers"]}
    # Reasoning, Maths, English = 40 seconds * question_count
    assert by_subj["reasoning"]["duration_seconds"] == 4 * 40
    assert by_subj["maths"]["duration_seconds"] == 5 * 40
    assert by_subj["english"]["duration_seconds"] == 3 * 40
    # Gujarati, General Knowledge = 20 seconds * question_count
    assert by_subj["gujarati"]["duration_seconds"] == 4 * 20
    assert by_subj["general-knowledge"]["duration_seconds"] == 6 * 20

    # Verify UI displays exact MM:SS (2m 40s for 160s; 1m 20s for 80s; 2m 0s for 120s)
    pro_user = db.create_user("Timer Pro", "timerpro@example.com", "Password123", phone="9876502222", is_pro=True)
    client = vortex_app.app.test_client()
    csrf = _extract_csrf(client.get("/login").get_data(as_text=True))
    client.post("/login", data={"csrf_token": csrf, "identifier": pro_user["email"], "password": "Password123"})

    r_list_html = client.get("/cce-test-series/chapter-test/reasoning").get_data(as_text=True)
    assert "4 Questions · 2m 40s" in r_list_html

    r_test_html = client.get(f"/test/{by_subj['reasoning']['id']}").get_data(as_text=True)
    assert "00:02:40" in r_test_html
    assert "2 Min 40 Sec" in r_test_html

    r_api = client.get(f"/api/paper/{by_subj['reasoning']['id']}").get_json()
    assert r_api["duration_seconds"] == 160

    g_test_html = client.get(f"/test/{by_subj['gujarati']['id']}").get_data(as_text=True)
    assert "00:01:20" in g_test_html
    assert "1 Min 20 Sec" in g_test_html

    gk_test_html = client.get(f"/test/{by_subj['general-knowledge']['id']}").get_data(as_text=True)
    assert "00:02:00" in gk_test_html
    assert "2 Minutes" in gk_test_html


def test_cce_chapter_splits_for_reasoning_maths_and_gk(mock_mongodb, tmp_path):
    """Splitting Analogy/Alpha/Alphabet/Profit Loss/History/Geography/Polity/Economy/Current updates sequential numbering, parts, and timers."""
    import json as _json
    import zipfile as _zipfile
    import import_cce_chapters
    import app as vortex_app

    def _make_qs(prefix, count):
        return [
            {
                "qno": i,
                "question": f"{prefix} Question {i}",
                "options": {"A": "Opt A", "B": "Opt B", "C": "Opt C", "D": "Opt D"},
                "answer": "A",
                "exam": "CCE 2026",
            }
            for i in range(1, count + 1)
        ]

    reasoning_specs = [
        (i, f"{i:02d}. ReasonCh{i}", 2) for i in range(1, 24)
    ]
    reasoning_specs[12] = (13, "13. Analogy", 6)
    reasoning_specs[13] = (14, "14. Jumbling", 2)
    reasoning_specs[14] = (15, "15. Alpha Number Symbol", 4)
    reasoning_specs[17] = (18, "18. Alphabet", 4)
    reasoning_specs[22] = (23, "23. Data Sufficiency", 7)

    maths_specs = [(i, f"{i:02d}. MathsCh{i}", 2) for i in range(1, 23)]
    maths_specs[4] = (5, "05. Profit Loss", 4)
    maths_specs[5] = (6, "06. Simple Interest", 2)
    maths_specs[7] = (8, "08. Kachchrpatti", 2)

    gk_specs = [
        (1, "01. History", 4),
        (2, "02. Culture", 2),
        (3, "03. Geography", 4),
        (4, "04. Polity", 5),
        (5, "05. Economy", 4),
        (6, "06. Science", 2),
        (7, "07. Current", 9),
    ]

    manifest = {
        "source_pdf": "sample.pdf",
        "subjects": {"Reasoning": [], "Maths": [], "General Knowledge": []},
    }
    zip_path = tmp_path / "cce_splits.zip"
    with _zipfile.ZipFile(zip_path, "w") as zf:
        for folder, specs in (
            ("Reasoning", reasoning_specs),
            ("Maths", maths_specs),
            ("General Knowledge", gk_specs),
        ):
            for ch_num, ch_name, q_cnt in specs:
                json_name = f"{ch_num:02d}_ch.json"
                manifest["subjects"][folder].append(
                    {
                        "chapter_number": ch_num,
                        "chapter_name": ch_name,
                        "json_file": json_name,
                        "total_questions": q_cnt,
                        "with_answer": q_cnt,
                    }
                )
                payload = {
                    "subject": folder,
                    "chapter_number": ch_num,
                    "chapter": ch_name,
                    "total_questions": q_cnt,
                    "questions": _make_qs(ch_name, q_cnt),
                }
                zf.writestr(f"{folder}/{json_name}", _json.dumps(payload))
        zf.writestr("manifest.json", _json.dumps(manifest))

    summary = import_cce_chapters.import_chapters_from_zip(zip_path)
    # Reasoning: 23 -> 28, Maths: 22 -> 23, GK: 7 -> 14 (total 65)
    assert summary["chapters"] == 65

    vortex_app._CCE_CHAPTER_DATA_CACHE = None
    data = vortex_app.load_cce_chapter_data()
    by_subj = {}
    for p in data["papers"]:
        by_subj.setdefault(p["subject_slug"], []).append(p)

    r_titles = [p["title"] for p in by_subj["reasoning"]]
    assert len(r_titles) == 28
    # Coding-Decoding first (orig 3, 4), Blood (2), Comparison (8), Direction (5), Clock (7), Calendar (6), Syllogs (12), Order (9), Series (1)
    assert r_titles[:10] == [
        "01. ReasonCh3",
        "02. ReasonCh4",
        "03. ReasonCh2",
        "04. ReasonCh8",
        "05. ReasonCh5",
        "06. ReasonCh7",
        "07. ReasonCh6",
        "08. ReasonCh12",
        "09. ReasonCh9",
        "10. ReasonCh1",
    ]
    assert r_titles[13:23] == [
        "14. Alpha Number Symbol-1",
        "15. Alpha Number Symbol-2",
        "16. Alphabet-1",
        "17. Alphabet-2",
        "18. Jumbling",
        "19. Analogy-1",
        "20. Analogy-2",
        "21. Data Sufficiency-1",
        "22. Data Sufficiency-2",
        "23. Data Sufficiency-3",
    ]
    assert r_titles[23:] == [
        "24. ReasonCh17",
        "25. ReasonCh16",
        "26. ReasonCh10",
        "27. ReasonCh11",
        "28. ReasonCh22",
    ]

    m_titles = [p["title"] for p in by_subj["maths"]]
    assert len(m_titles) == 23
    # PDF order: Simplification (1), LcmHcf (2), Percentage (4), Partnership (10), Profit Loss-1/2 (5), SI (6), CI (7), Ratio (3), Mishran (8), Age (9), ..., Mean (18), BijGanit (19), Area (16), Vol (17), YamBhumiti (22), Trig (20), Height (21)
    assert m_titles[:11] == [
        "01. MathsCh1",
        "02. MathsCh2",
        "03. MathsCh4",
        "04. MathsCh10",
        "05. Profit Loss-1",
        "06. Profit Loss-2",
        "07. Simple Interest",
        "08. MathsCh7",
        "09. MathsCh3",
        "10. Mishran",
        "11. MathsCh9",
    ]
    assert m_titles[16:] == [
        "17. MathsCh18",
        "18. MathsCh19",
        "19. MathsCh16",
        "20. MathsCh17",
        "21. MathsCh22",
        "22. MathsCh20",
        "23. MathsCh21",
    ]

    gk_titles = [p["title"] for p in by_subj["general-knowledge"]]
    assert gk_titles == [
        "01. History-1",
        "02. History-2",
        "03. Culture",
        "04. Geography-1",
        "05. Geography-2",
        "06. Polity-1",
        "07. Polity-2",
        "08. Economy-1",
        "09. Economy-2",
        "10. Science",
        "11. Current-1",
        "12. Current-2",
        "13. Current-3",
        "14. Current-4",
    ]

    # Verify question counts and timers (40s for Reasoning/Maths, 20s for GK) and sequential Q numbering 1..N
    gk_by_title = {p["title"]: p for p in by_subj["general-knowledge"]}
    assert [len(gk_by_title[f"1{i}. Current-{i}"]["questions"]) for i in range(1, 5)] == [3, 2, 2, 2]
    assert [q["number"] for q in gk_by_title["11. Current-1"]["questions"]] == [1, 2, 3]
    assert [q["number"] for q in gk_by_title["12. Current-2"]["questions"]] == [1, 2]
    assert gk_by_title["11. Current-1"]["duration_seconds"] == 60
    assert gk_by_title["06. Polity-1"]["duration_seconds"] == 60
    assert gk_by_title["07. Polity-2"]["duration_seconds"] == 40
    assert all(p["is_pro"] is True for p in data["papers"])

    r_analogy_1 = next(p for p in by_subj["reasoning"] if p["title"] == "19. Analogy-1")
    assert len(r_analogy_1["questions"]) == 3
    assert r_analogy_1["duration_seconds"] == 120


def test_vortex_stats_hierarchical_folder_scoping():
    """Spin Performance widget & /api/vortex-stats scope dynamically to every folder level."""
    import json as _json
    import re as _re

    def _paper(pid: int, series: str, subject_slug: str = "", subject_label: str = "") -> dict:
        doc = {
            "id": pid,
            "series": series,
            "display_num": 1,
            "title": f"{series} {pid}",
            "date": "28/09/2026",
            "time": "5:00 PM - 7:00 PM",
            "duration_minutes": 30,
            "question_count": 20,
            "sections": [subject_label or "General"],
            "questions": [
                {
                    "number": 1,
                    "section": subject_label or "General",
                    "text": "Q1",
                    "options": [{"id": 1, "text": "A", "images": []}],
                    "correct_option": 1,
                }
            ],
        }
        if series == "cce_chapter":
            doc["subject_slug"] = subject_slug
            doc["subject_label"] = subject_label
            doc["chapter_number"] = 1
            doc["is_pro"] = True
        return doc

    db.save_series_dataset("cce", {"papers": [_paper(1, "cce"), _paper(2, "cce")]})
    db.save_series_dataset(
        "cce_chapter",
        {
            "papers": [
                _paper(2001, "cce_chapter", "reasoning", "Reasoning"),
                _paper(2002, "cce_chapter", "reasoning", "Reasoning"),
                _paper(2003, "cce_chapter", "reasoning", "Reasoning"),
                _paper(2029, "cce_chapter", "maths", "Maths"),
                _paper(2030, "cce_chapter", "maths", "Maths"),
                _paper(2080, "cce_chapter", "general-knowledge", "General Knowledge"),
            ]
        },
    )
    db.save_series_dataset("gpsc", {"papers": [_paper(101, "gpsc")]})
    db.save_series_dataset("civil", {"papers": []})
    db.save_series_dataset("gpsc_civil", {"papers": []})
    vortex_app._DATA_CACHE = None
    vortex_app._CCE_CHAPTER_DATA_CACHE = None
    vortex_app._GPSC_DATA_CACHE = None
    vortex_app._CIVIL_DATA_CACHE = None
    vortex_app._GPSC_CIVIL_DATA_CACHE = None

    user = db.create_user("Folder Scope User", "folders@example.com", "Password123", phone="9876500444")
    uid = user["id"]
    db.save_attempt_submission(
        uid,
        1,
        {"1": 1},
        [],
        {"score": 80.0, "max_score": 100.0, "correct": 80, "wrong": 0, "unanswered": 20},
    )
    db.save_attempt_submission(
        uid,
        2001,
        {"1": 1},
        [],
        {"score": 15.0, "max_score": 20.0, "correct": 16, "wrong": 4, "unanswered": 0},
    )
    db.save_attempt_submission(
        uid,
        2029,
        {"1": 1},
        [],
        {"score": 5.0, "max_score": 10.0, "correct": 6, "wrong": 4, "unanswered": 10},
    )
    db.save_attempt_submission(
        uid,
        101,
        {"1": 1},
        [],
        {"score": 20.0, "max_score": 100.0, "correct": 20, "wrong": 0, "unanswered": 80},
    )

    anon = vortex_app.app.test_client()
    assert anon.get("/api/vortex-stats?series=cce").get_json()["total_available_tests"] == 8
    assert anon.get("/api/vortex-stats?series=cce_full").get_json()["total_available_tests"] == 2
    assert anon.get("/api/vortex-stats?series=cce_chapter").get_json()["total_available_tests"] == 6
    assert (
        anon.get("/api/vortex-stats?series=cce_chapter&subject=reasoning").get_json()[
            "total_available_tests"
        ]
        == 3
    )

    client = vortex_app.app.test_client()
    csrf = _extract_csrf(client.get("/login").get_data(as_text=True))
    client.post(
        "/login",
        data={"csrf_token": csrf, "identifier": "folders@example.com", "password": "Password123"},
    )

    def _extract_ids(html: str) -> list[int]:
        match = _re.search(r"data-paper-ids='([^']*)'", html)
        assert match is not None
        return _json.loads(match.group(1)) if match.group(1) else []

    # 1. Homepage -> Overall across all folders (2 + 6 + 1 = 9) & CCE card shows 8 total tests
    home_html = client.get("/").get_data(as_text=True)
    assert 'data-series=""' in home_html
    assert '<strong id="folderCompletedCount">0</strong>/8' in home_html
    assert 'aria-valuemax="8"' in home_html
    assert "[1, 2, 2001, 2002, 2003, 2029, 2030, 2080]" in home_html
    overall = client.get("/api/vortex-stats").get_json()
    assert overall["total_available_tests"] == 9
    assert overall["tests_attended"] == 4

    # 2. CCE Test Series Hub -> BOTH folders combined (2 Full Length + 6 Chapter Tests = 8)
    cce_hub_html = client.get("/cce-test-series").get_data(as_text=True)
    assert 'data-series="cce"' in cce_hub_html
    assert "0 / 8 completed" in cce_hub_html
    assert set(_extract_ids(cce_hub_html)) == {1, 2, 2001, 2002, 2003, 2029, 2030, 2080}
    cce_stats = client.get("/api/vortex-stats?series=cce").get_json()
    assert cce_stats["total_available_tests"] == 8
    assert cce_stats["tests_attended"] == 3
    assert cce_stats["total_correct"] == 102
    assert cce_stats["total_wrong"] == 8

    # 3. CCE Full Length Test -> ONLY Full Length papers (2)
    full_html = client.get("/cce-test-series/full-length").get_data(as_text=True)
    assert 'data-series="cce_full"' in full_html
    assert "CCE Full Length Test Summary" in full_html
    assert _extract_ids(full_html) == [1, 2]
    full_stats = client.get("/api/vortex-stats?series=cce_full").get_json()
    assert full_stats["series_label"] == "CCE Full Length Test"
    assert full_stats["total_available_tests"] == 2
    assert full_stats["tests_attended"] == 1
    assert full_stats["overall_accuracy"] == 100.0

    # 4. CCE Chapter Test Hub -> ALL 5 subject folders combined (6 chapters)
    chap_hub_html = client.get("/cce-test-series/chapter-test").get_data(as_text=True)
    assert 'data-series="cce_chapter"' in chap_hub_html
    assert 'data-subject=""' in chap_hub_html
    assert set(_extract_ids(chap_hub_html)) == {2001, 2002, 2003, 2029, 2030, 2080}
    chap_stats = client.get("/api/vortex-stats?series=cce_chapter").get_json()
    assert chap_stats["series_label"] == "CCE Chapter Test"
    assert chap_stats["total_available_tests"] == 6
    assert chap_stats["tests_attended"] == 2
    assert chap_stats["total_correct"] == 22
    assert chap_stats["total_wrong"] == 8

    # 5. Individual Subject Folders -> ONLY that subject's chapters
    reason_html = client.get("/cce-test-series/chapter-test/reasoning").get_data(as_text=True)
    assert 'data-series="cce_chapter"' in reason_html
    assert 'data-subject="reasoning"' in reason_html
    assert "Reasoning Chapter Tests Summary" in reason_html
    assert _extract_ids(reason_html) == [2001, 2002, 2003]
    reason_stats = client.get("/api/vortex-stats?series=cce_chapter&subject=reasoning").get_json()
    assert reason_stats["series_label"] == "Reasoning Chapter Tests"
    assert reason_stats["subject"] == "reasoning"
    assert reason_stats["total_available_tests"] == 3
    assert reason_stats["tests_attended"] == 1
    assert reason_stats["total_correct"] == 16
    assert reason_stats["total_wrong"] == 4
    assert reason_stats["overall_accuracy"] == 80.0

    maths_html = client.get("/cce-test-series/chapter-test/maths").get_data(as_text=True)
    assert 'data-subject="maths"' in maths_html
    assert "Maths Chapter Tests Summary" in maths_html
    assert _extract_ids(maths_html) == [2029, 2030]
    maths_stats = client.get("/api/vortex-stats?series=cce_chapter&subject=maths").get_json()
    assert maths_stats["total_available_tests"] == 2
    assert maths_stats["tests_attended"] == 1
    assert maths_stats["overall_accuracy"] == 60.0

    gk_stats = client.get("/api/vortex-stats?series=cce_chapter&subject=general-knowledge").get_json()
    assert gk_stats["series_label"] == "General Knowledge Chapter Tests"
    assert gk_stats["total_available_tests"] == 1
    assert gk_stats["tests_attended"] == 0


def test_admin_json_export_and_idempotent_sync(monkeypatch, tmp_path: Path):
    """Admin export creates data/ JSON files and sync imports without recreating matching entries or causing mismatches."""
    import json as _json

    sync_dir = tmp_path / "data"
    vortex_app.app.config["VORTEX_SYNC_DATA_DIR"] = str(sync_dir)
    try:
        def _sample_paper(pid: int, series: str, title: str, *, is_pro: bool = False, extra_fields: bool = True) -> dict:
            doc = {
                "id": pid,
                "series": series,
                "display_num": pid if pid < 100 else pid - 2000,
                "title": title,
                "date": "28/09/2026",
                "time": "5:00 PM - 7:00 PM",
                "duration_minutes": 30,
                "question_count": 1,
                "sections": ["Reasoning"],
                "questions": [
                    {
                        "number": 1,
                        "section": "Reasoning",
                        "text": f"Question in {title}",
                        "options": [{"id": 1, "text": "Opt 1", "images": []}],
                        "correct_option": 1,
                        "stem_images": ["fig_b.png"],
                    }
                ],
            }
            if extra_fields and series == "cce_chapter":
                doc["subject_slug"] = "reasoning"
                doc["subject_label"] = "Reasoning"
                doc["chapter_number"] = pid - 2000
                doc["is_pro"] = is_pro
            return doc

        # Source ("local") dataset: 1 CCE Full + 2 Chapters + 1 Civil + 2 Binary Images
        db.save_series_dataset("cce", {"papers": [_sample_paper(1, "cce", "Paper 1")]})
        db.save_series_dataset(
            "cce_chapter",
            {
                "papers": [
                    _sample_paper(2001, "cce_chapter", "01. Series Updated", is_pro=True),
                    _sample_paper(2002, "cce_chapter", "02. Analogy", is_pro=True),
                ]
            },
        )
        db.save_series_dataset("civil", {"papers": [_sample_paper(1001, "civil", "Civil 1", extra_fields=False)]})
        img_a = b"\x89PNG\r\n\x1a\nfigA-bytes"
        img_b = b"\x89PNG\r\n\x1a\nfigB-bytes"
        db.save_image_binary("fig_a.png", img_a, "image/png")
        db.save_image_binary("fig_b.png", img_b, "image/png")

        anon = vortex_app.app.test_client()
        assert anon.get("/api/admin/sync/status").status_code == 401
        assert anon.post("/api/admin/sync/export-json").status_code == 401
        assert anon.post("/api/admin/sync/import-json").status_code == 401

        db.create_user("Normal Student", "stdsync@example.com", "Password123", phone="9876500551")
        student_client = vortex_app.app.test_client()
        s_csrf = _extract_csrf(student_client.get("/login").get_data(as_text=True))
        student_client.post(
            "/login",
            data={"csrf_token": s_csrf, "identifier": "stdsync@example.com", "password": "Password123"},
        )
        assert student_client.post("/api/admin/sync/export-json").status_code == 403
        assert student_client.post("/api/admin/sync/import-json").status_code == 403

        admin = db.create_user("Sync Admin", "syncadmin@example.com", "Password123", role="admin", phone="9876500552")
        admin_client = vortex_app.app.test_client()
        a_csrf = _extract_csrf(admin_client.get("/login").get_data(as_text=True))
        admin_client.post(
            "/login",
            data={"csrf_token": a_csrf, "identifier": "syncadmin@example.com", "password": "Password123"},
        )

        # Admin UI renders both JSON Export & DB Sync buttons
        admin_html = admin_client.get("/admin").get_data(as_text=True)
        assert 'id="exportDataJsonBtn"' in admin_html
        assert 'id="syncFromJsonBtn"' in admin_html
        assert "Export DB to JSON" in admin_html
        assert "Sync DB from JSON" in admin_html

        # Clicking Sync before Export cleanly returns 404
        assert admin_client.post("/api/admin/sync/import-json").status_code == 404

        # Export from "local" DB into sync_dir
        exp_resp = admin_client.post("/api/admin/sync/export-json")
        assert exp_resp.status_code == 200
        exp_data = exp_resp.get_json()
        assert exp_data["papers_exported"] == 4
        assert exp_data["questions_exported"] == 4
        assert exp_data["images_exported"] == 2
        assert exp_data["last_export"]["actor"] == "Sync Admin"
        assert exp_data["sync_status"]["snapshot_questions"] == 4
        assert exp_data["sync_status"]["recent_logs"][0]["kind"] == "export"
        assert (sync_dir / "papers.json").exists()
        assert (sync_dir / "images.json").exists()

        # Simulate "production" DB state before sync:
        # - Paper 1 matches already (must NOT be recreated)
        # - Paper 2001 has outdated title (must update cleanly)
        # - Paper 2002 & Civil 1001 missing (must be created)
        # - Stale Paper 2099 in cce_chapter (must be pruned to prevent mismatch)
        # - Unrelated GPSC paper 5001 (not in JSON -> must stay untouched)
        # - Student attempt on Paper 1 (must stay untouched)
        # - fig_a.png matches already; fig_b.png missing
        db.save_series_dataset(
            "cce_chapter",
            {"papers": [_sample_paper(2001, "cce_chapter", "01. Series Old Title", is_pro=True)]},
        )
        db.save_series_dataset(
            "cce_chapter",
            {
                "papers": [
                    _sample_paper(2001, "cce_chapter", "01. Series Old Title", is_pro=True),
                    _sample_paper(2099, "cce_chapter", "99. Obsolete Split"),
                ]
            },
        )
        db.save_series_dataset("civil", {"papers": []})
        db.save_series_dataset("gpsc", {"papers": [_sample_paper(5001, "gpsc", "GPSC Prod Only", extra_fields=False)]})
        db.get_db()["images"].delete_one({"filename": "fig_b.png"})
        db.save_attempt_submission(
            admin["id"],
            1,
            {"1": 1},
            [],
            {"score": 1.0, "max_score": 1.0, "correct": 1, "wrong": 0, "unanswered": 0},
        )
        vortex_app._CCE_CHAPTER_DATA_CACHE = {"stale": True}

        # Run Sync DB from JSON on "production"
        sync_resp = admin_client.post("/api/admin/sync/import-json")
        assert sync_resp.status_code == 200
        s = sync_resp.get_json()
        assert s["papers_created"] == 2
        assert s["papers_updated"] == 1
        assert s["papers_unchanged"] == 1
        assert s["papers_removed"] == 1
        assert s["questions_in_snapshot"] == 4
        assert s["images_created"] == 1
        assert s["images_updated"] == 0
        assert s["images_unchanged"] == 1
        assert s["last_sync"]["actor"] == "Sync Admin"
        assert s["sync_status"]["last_sync"]["papers_created"] == 2
        assert s["sync_status"]["last_sync"]["papers_unchanged"] == 1
        assert s["sync_status"]["recent_logs"][0]["kind"] == "sync"
        assert vortex_app._CCE_CHAPTER_DATA_CACHE is None

        # Verify /admin HTML renders updated DB counts, export snapshot summary, sync summary, and logs
        after_sync_html = admin_client.get("/admin").get_data(as_text=True)
        assert 'id="adminSyncSummaryGrid"' in after_sync_html
        assert 'id="adminSyncLogsDetails"' in after_sync_html
        assert "Papers: 2 new, 1 updated, 1 skipped" in after_sync_html
        assert "Images: 1 new, 0 updated, 1 skipped" in after_sync_html

        # Verify DB & live binary images + student attempt + unrelated GPSC preserved
        assert db.get_image_binary("fig_a.png")["data"] == img_a
        assert db.get_image_binary("fig_b.png")["data"] == img_b
        assert admin_client.get("/static/images/fig_b.png").data == img_b
        chap_papers = db.get_series_dataset("cce_chapter")["papers"]
        assert [p["title"] for p in chap_papers] == ["01. Series Updated", "02. Analogy"]
        assert len(db.get_series_dataset("gpsc")["papers"]) == 1
        assert db.get_attempt(admin["id"], 1)["score"] == 1.0

        # Re-running Sync must NOT recreate or update any already-matching paper or image
        second_sync = admin_client.post("/api/admin/sync/import-json").get_json()
        assert second_sync["papers_created"] == 0
        assert second_sync["papers_updated"] == 0
        assert second_sync["papers_unchanged"] == 4
        assert second_sync["papers_removed"] == 0
        assert second_sync["images_created"] == 0
        assert second_sync["images_updated"] == 0
        assert second_sync["images_unchanged"] == 2

        # Checksum tampering in images.json aborts cleanly with 400 before DB write
        imgs_payload = _json.loads((sync_dir / "images.json").read_text(encoding="utf-8"))
        imgs_payload["images"][0]["sha256"] = "0" * 64
        (sync_dir / "images.json").write_text(_json.dumps(imgs_payload), encoding="utf-8")
        assert admin_client.post("/api/admin/sync/import-json").status_code == 400

        # Read-only filesystem during Export returns graceful 503 error
        def _readonly_err(*args, **kwargs):
            raise OSError("Read-only file system")

        monkeypatch.setattr(db, "_atomic_write_json", _readonly_err)
        assert admin_client.post("/api/admin/sync/export-json").status_code == 503
    finally:
        vortex_app.app.config.pop("VORTEX_SYNC_DATA_DIR", None)


def test_folder_pages_include_language_toggle():
    """All folder pages render the synced English/Gujarati toggle and folder translations."""
    db.save_series_dataset(
        "cce",
        {
            "papers": [
                {
                    "id": 1,
                    "series": "cce",
                    "display_num": 1,
                    "title": "Paper 1",
                    "date": "28/09/2026",
                    "time": "5:00 PM - 7:00 PM",
                    "duration_minutes": 120,
                    "duration_seconds": 7200,
                    "question_count": 1,
                    "sections": ["Reasoning"],
                    "questions": [
                        {
                            "number": 1,
                            "section": "Reasoning",
                            "text": "Sample Q1",
                            "options": [{"id": 1, "text": "A", "images": []}],
                            "correct_option": 1,
                        }
                    ],
                }
            ]
        },
    )
    db.save_series_dataset(
        "cce_chapter",
        {
            "papers": [
                {
                    "id": 9101,
                    "series": "cce_chapter",
                    "display_num": 1,
                    "title": "01. Coding Decoding",
                    "date": "28/09/2026",
                    "time": "5:00 PM - 7:00 PM",
                    "duration_minutes": 1,
                    "duration_seconds": 60,
                    "question_count": 1,
                    "sections": ["Reasoning"],
                    "subject_slug": "reasoning",
                    "subject_label": "Reasoning",
                    "chapter_number": 1,
                    "is_pro": True,
                    "questions": [
                        {
                            "number": 1,
                            "section": "Reasoning",
                            "text": "Sample question",
                            "options": [{"id": 1, "text": "A", "images": []}],
                            "correct_option": 1,
                        }
                    ],
                }
            ]
        },
    )
    vortex_app._DATA_CACHE = None
    vortex_app._CCE_CHAPTER_DATA_CACHE = None

    client = vortex_app.app.test_client()
    folder_routes = [
        "/cce-test-series",
        "/cce-test-series/full-length",
        "/cce-test-series/chapter-test",
        "/cce-test-series/chapter-test/reasoning",
        "/gpsc-test-series",
        "/civil-engineering-test",
        "/gpsc-civil-engineering-test",
    ]
    for path in folder_routes:
        resp = client.get(path)
        assert resp.status_code == 200, path
        html = resp.get_data(as_text=True)
        assert 'id="homeLangToggle"' in html, path
        assert 'data-lang="en"' in html and ">English</button>" in html, path
        assert 'data-lang="gu"' in html and ">ગુજરાતી</button>" in html, path
        assert "the-vortex-home-lang" in html, path
        assert "vortex:langchange" in html, path
        assert "પ્રગતિ" in html and "આગળ વધો" in html, path

        # Toggle appears inside .header-user-bar before Pro button and user menu
        toggle_pos = html.index('id="homeLangToggle"')
        pricing_pos = html.index('href="/pro"')
        user_menu_pos = html.index('class="user-badge user-login-badge"')
        assert toggle_pos < pricing_pos < user_menu_pos, path

    hub_html = client.get("/cce-test-series").get_data(as_text=True)
    assert "CCE Test Series Folders" in hub_html
    assert "CCE FULL LENGTH TEST" in hub_html
    assert "CCE CHAPTER TEST" in hub_html
    assert "CCE ફુલ લેન્થ ટેસ્ટ" in hub_html

    chap_hub_html = client.get("/cce-test-series/chapter-test").get_data(as_text=True)
    assert "Subject-Wise Chapter Folders" in chap_hub_html
    assert "Pro Mode Folder" in chap_hub_html
    assert "વિષય મુજબ ચેપ્ટર ફોલ્ડર્સ" in chap_hub_html

    full_html = client.get("/cce-test-series/full-length").get_data(as_text=True)
    assert "← Back to CCE Test Series" in full_html
    assert "Scoring scheme:" in full_html

    reason_html = client.get("/cce-test-series/chapter-test/reasoning").get_data(as_text=True)
    assert "← Back to CCE Chapter Test" in reason_html
    assert "01. Coding Decoding" in reason_html
    assert 'data-dur-gu="' in reason_html
    assert 'data-q-count="1"' in reason_html
    assert 'data-locked="1"' in reason_html
    assert "🔒 PRO ₹99" in reason_html
    assert "🔒 પ્રો ₹99" in reason_html


def test_gujarati_chapter_folder_english_default_and_gujarati_toggle(tmp_path: Path):
    """Gujarati chapters show English titles by default and expose Gujarati names for toggle."""
    import json as _json
    import zipfile as _zipfile
    import import_cce_chapters

    # 1. Helper splits bilingual titles, fills known Gujarati names, and keeps English parens intact
    assert db.split_cce_chapter_title(
        "01. Rudhiprayog (રૂઢિપ્રયોગ)", subject_slug="gujarati"
    ) == ("01. Rudhiprayog", "01. રૂઢિપ્રયોગ")
    assert db.split_cce_chapter_title(
        "08. Sandhi (સંધિ જોડો કે છોડો)", subject_slug="gujarati"
    ) == ("08. Sandhi", "08. સંધિ જોડો કે છોડો")
    assert db.split_cce_chapter_title("01. Kahevat", subject_slug="gujarati") == (
        "01. Kahevat",
        "01. કહેવત",
    )
    assert db.split_cce_chapter_title(
        "02. Active-Passive (Voice)", subject_slug="english"
    ) == ("02. Active-Passive (Voice)", "")

    # 2. Zip importer stores clean English `title` + separate `title_gu`
    zip_path = tmp_path / "gu_chapters.zip"
    manifest = {
        "subjects": {
            "Gujarati": [
                {
                    "chapter_number": 2,
                    "chapter_name": "02. Rudhiprayog (રૂઢિપ્રયોગ)",
                    "json_file": "02_Rudhiprayog.json",
                },
                {
                    "chapter_number": 1,
                    "chapter_name": "01. Kahevat (કહેવત)",
                    "json_file": "01_Kahevat.json",
                },
            ]
        }
    }
    def _gu_ch(num: int, name: str):
        return {
            "subject": "Gujarati",
            "chapter_number": num,
            "chapter": name,
            "questions": [
                {
                    "qno": 1,
                    "question": f"Sample Q {num}",
                    "options": {"A": "A", "B": "B", "C": "C", "D": "D"},
                    "answer": "A",
                }
            ],
        }

    with _zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("manifest.json", _json.dumps(manifest))
        zf.writestr(
            "Gujarati/02_Rudhiprayog.json",
            _json.dumps(_gu_ch(2, "02. Rudhiprayog (રૂઢિપ્રયોગ)")),
        )
        zf.writestr(
            "Gujarati/01_Kahevat.json",
            _json.dumps(_gu_ch(1, "01. Kahevat (કહેવત)")),
        )

    import_cce_chapters.import_chapters_from_zip(zip_path)
    dataset = db.get_series_dataset("cce_chapter")
    titles = {p["title"]: p.get("title_gu") for p in dataset["papers"]}
    assert titles == {
        "01. Rudhiprayog": "01. રૂઢિપ્રયોગ",
        "02. Kahevat": "02. કહેવત",
    }

    # 3. Also append a legacy un-migrated bilingual record without title_gu to prove runtime fallback
    dataset["papers"].append(
        {
            "id": 2999,
            "series": "cce_chapter",
            "subject_slug": "gujarati",
            "subject_label": "Gujarati",
            "chapter_number": 3,
            "display_num": 3,
            "title": "03. Samas (સમાસ)",
            "date": "CCE 2026 PYQs",
            "time": "Gujarati · Chapter 3",
            "duration_seconds": 20,
            "duration_minutes": 1,
            "question_count": 1,
            "is_pro": True,
            "sections": ["Gujarati"],
            "questions": [
                {
                    "number": 1,
                    "section": "Gujarati",
                    "text": "Sample Q 3",
                    "options": [{"id": 1, "text": "A", "images": []}],
                    "correct_option": 1,
                }
            ],
        }
    )
    db.save_series_dataset("cce_chapter", dataset)
    vortex_app._CCE_CHAPTER_DATA_CACHE = None

    client = vortex_app.app.test_client()
    gu_html = client.get("/cce-test-series/chapter-test/gujarati").get_data(as_text=True)
    for en_name, gu_name in (
        ("01. Rudhiprayog", "01. રૂઢિપ્રયોગ"),
        ("02. Kahevat", "02. કહેવત"),
        ("03. Samas", "03. સમાસ"),
    ):
        assert f">{en_name}<" in gu_html, en_name
        assert f'data-title-gu="{gu_name}"' in gu_html, gu_name
    assert "(રૂઢિપ્રયોગ)" not in gu_html
    assert "(કહેવત)" not in gu_html
    assert "(સમાસ)" not in gu_html
    assert "titleEl.dataset.titleGu" in gu_html


def test_reasoning_maths_gk_gujarati_toggle_keeps_english_untouched():
    """Reasoning, Maths, GK chapters translate to Gujarati while English folder stays unchanged."""
    def _chap_doc(pid: int, slug: str, label: str, num: int, title: str, extra_gu: str = "") -> dict:
        doc = {
            "id": pid,
            "series": "cce_chapter",
            "subject_slug": slug,
            "subject_label": label,
            "chapter_number": num,
            "display_num": num,
            "title": title,
            "date": "CCE 2026 PYQs",
            "time": f"{label} · Chapter {num}",
            "duration_seconds": 40,
            "duration_minutes": 1,
            "question_count": 1,
            "is_pro": True,
            "sections": [label],
            "questions": [
                {
                    "number": 1,
                    "section": label,
                    "text": f"Q {num}",
                    "options": [{"id": 1, "text": "A", "images": []}],
                    "correct_option": 1,
                }
            ],
        }
        if extra_gu:
            doc["title_gu"] = extra_gu
        return doc

    db.save_series_dataset(
        "cce_chapter",
        {
            "papers": [
                _chap_doc(3001, "reasoning", "Reasoning", 1, "01. Coding Decoding"),
                _chap_doc(3002, "reasoning", "Reasoning", 21, "21. Data Sufficiency-1"),
                _chap_doc(3003, "reasoning", "Reasoning", 28, "28. Address"),
                _chap_doc(3011, "maths", "Maths", 1, "01. Simplification"),
                _chap_doc(3012, "maths", "Maths", 5, "05. Profit Loss-1"),
                _chap_doc(3013, "maths", "Maths", 10, "10. Mishran"),
                _chap_doc(3014, "maths", "Maths", 23, "23. Antar N Unchai"),
                _chap_doc(3021, "general-knowledge", "General Knowledge", 1, "01. History-1"),
                _chap_doc(3022, "general-knowledge", "General Knowledge", 3, "03. Culture"),
                _chap_doc(3023, "general-knowledge", "General Knowledge", 11, "11. Current-1"),
                _chap_doc(3031, "english", "English", 2, "02. Active-Passive (Voice)", extra_gu="ShouldIgnore"),
                _chap_doc(3032, "english", "English", 4, "04. Article"),
            ]
        },
    )
    vortex_app._CCE_CHAPTER_DATA_CACHE = None

    client = vortex_app.app.test_client()

    r_html = client.get("/cce-test-series/chapter-test/reasoning").get_data(as_text=True)
    assert 'data-title-gu="01. કોડિંગ-ડિકોડિંગ"' in r_html
    assert 'data-title-gu="21. માહિતીની પર્યાપ્તતા-1"' in r_html
    assert 'data-title-gu="28. સરનામા ચકાસણી"' in r_html
    assert ">01. Coding Decoding<" in r_html

    m_html = client.get("/cce-test-series/chapter-test/maths").get_data(as_text=True)
    assert 'data-title-gu="01. સાદું રૂપ"' in m_html
    assert 'data-title-gu="05. નફો-ખોટ-1"' in m_html
    assert 'data-title-gu="10. મિશ્રણ"' in m_html
    assert 'data-title-gu="23. અંતર અને ઊંચાઈ"' in m_html
    assert ">01. Simplification<" in m_html

    gk_html = client.get("/cce-test-series/chapter-test/general-knowledge").get_data(as_text=True)
    assert 'data-title-gu="01. ઇતિહાસ-1"' in gk_html
    assert 'data-title-gu="03. સાંસ્કૃતિક વારસો"' in gk_html
    assert 'data-title-gu="11. વર્તમાન પ્રવાહો-1"' in gk_html
    assert ">01. History-1<" in gk_html

    en_html = client.get("/cce-test-series/chapter-test/english").get_data(as_text=True)
    assert ">02. Active-Passive (Voice)<" in en_html
    assert ">04. Article<" in en_html
    assert 'data-title-gu="' not in en_html
    assert "ShouldIgnore" not in en_html


def test_chapter_questions_strip_cce_date_shift_tags(tmp_path: Path):
    """Strip (CCE ... date ... SHIFT ...) tags from chapter stems/options without breaking notes."""
    import json as _json
    import zipfile as _zipfile
    import import_cce_chapters

    # 1. Direct stripper checks across single-line, multi-line, OCR-split, inline-note, and safe text
    assert (
        db.strip_cce_exam_shift_tags("What is code for 'V'? (CCE 21-09-2026 SHIFT 2)")
        == "What is code for 'V'?"
    )
    assert (
        db.strip_cce_exam_shift_tags("Question line?\n(CCE\n23-09-2026 SHIFT 1)")
        == "Question line?"
    )
    assert (
        db.strip_cce_exam_shift_tags("A person who collects stamps (CC E 26 -09-2026\nSHIFT 2)")
        == "A person who collects stamps"
    )
    assert (
        db.strip_cce_exam_shift_tags("Which direction? (CCE 2026 16-09-SHIFT 3)\n9 1 5 % 2")
        == "Which direction?\n9 1 5 % 2"
    )
    assert (
        db.strip_cce_exam_shift_tags("Turn left? (CCE 19-09-2026 SHIFT 1) (All turns are 90 deg)")
        == "Turn left? (All turns are 90 deg)"
    )
    assert (
        db.strip_cce_exam_shift_tags("Praveg (Acceleration) definition (CCE 20-09-2026 SHIFT 2)")
        == "Praveg (Acceleration) definition"
    )

    # 2. Importer strips tags from question & inline options and omits `exam`
    zip_path = tmp_path / "tag_strip.zip"
    manifest = {
        "subjects": {
            "Reasoning": [
                {
                    "chapter_number": 1,
                    "chapter_name": "01. Coding Decoding",
                    "json_file": "01_Coding.json",
                }
            ]
        }
    }
    ch_json = {
        "subject": "Reasoning",
        "chapter_number": 1,
        "chapter": "01. Coding Decoding",
        "questions": [
            {
                "qno": 1,
                "question": "Find the code for A? (CCE 21-09-2026 SHIFT 2)",
                "options": {
                    "A": "10",
                    "B": "20",
                    "C": "30",
                    "D": "40 (CCE 21-09-2026 SHIFT 2)",
                },
                "answer": "A",
                "exam": "CCE 21-09-2026 SHIFT 2",
            }
        ],
    }
    with _zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("manifest.json", _json.dumps(manifest))
        zf.writestr("Reasoning/01_Coding.json", _json.dumps(ch_json))

    import_cce_chapters.import_chapters_from_zip(zip_path)
    saved_ds = db.get_series_dataset("cce_chapter")
    q_saved = saved_ds["papers"][0]["questions"][0]
    assert q_saved["text"] == "Find the code for A?"
    assert q_saved["options"][3]["text"] == "40"
    assert "exam" not in q_saved

    # 3. Runtime loader also strips legacy un-cleaned DB rows when serving /api/paper/<id>
    saved_ds["papers"][0]["questions"].append(
        {
            "number": 2,
            "section": "Reasoning",
            "text": "Legacy row? (CCE 22-09-2026 SHIFT 1)\n(Note: keep)",
            "options": [{"id": 1, "text": "Yes", "images": []}],
            "correct_option": 1,
            "exam": "CCE 22-09-2026 SHIFT 1",
        }
    )
    db.save_series_dataset("cce_chapter", saved_ds)
    vortex_app._CCE_CHAPTER_DATA_CACHE = None

    admin_user = db.create_user(
        "Tag Admin", "tagadmin@example.com", "Password123", phone="9876509988", role="admin"
    )
    client = vortex_app.app.test_client()
    with client.session_transaction() as sess:
        sess["user_id"] = admin_user["id"]
        sess["role"] = "admin"

    payload = client.get(f"/api/paper/{saved_ds['papers'][0]['id']}").get_json()
    q2 = payload["questions"][1]
    assert q2["text"] == "Legacy row?\n(Note: keep)"
    assert "exam" not in q2


def test_chapter_questions_repair_gujarati_formatting_and_option_leaks(tmp_path: Path):
    """Verify Gujarati matra/OCR repair, PDF line unwrapping, and leaked Option-4 stripping end-to-end."""
    import json
    import zipfile
    import import_cce_chapters

    broken = "એ ક\nચોક્કસ કૂટ ભ ષ મ ાં 'A'\nલખવ મ ાં આાવે છ .\nપ્રશ્ન : જવાબ\nશું છે ?"
    repaired = db.repair_gujarati_pdf_text(broken, format_blocks=True, unwrap_lines=True)
    assert "એક ચોક્કસ" in repaired
    assert "માં 'A' લખવ માં આવે છે." in repaired
    assert "\nપ્રશ્ન : જવાબ શું છે ?" in repaired

    unwrapped = db.unwrap_pdf_linebreaks(
        "આ વાક્ય અધૂરું\nઅહીં પૂરું થાય છે.\nશરતો –\n(i) પ્રથમ શરત\n(ii) બીજી શરત"
    )
    assert unwrapped == "આ વાક્ય અધૂરું અહીં પૂરું થાય છે.\nશરતો –\n(i) પ્રથમ શરત\n(ii) બીજી શરત"

    stripped = db.strip_leaked_option_trailer(
        "15\n51. બીજો પ્રશ્ન અહીં જોડાઈ ગયો\n(A) 10\n(B) 12\n(C) 14\n(D) 16"
    )
    assert stripped == "15"

    zip_path = tmp_path / "cce_chapters_clean_test.zip"
    manifest = {
        "subjects": {
            "Reasoning": [
                {
                    "chapter_number": 1,
                    "chapter_name": "Coding Decoding",
                    "json_file": "01_coding_decoding.json",
                    "question_count": 1,
                }
            ]
        }
    }
    chapter_payload = {
        "questions": [
            {
                "question_number": 1,
                "question": "એ ક કૂટ મ ાં 'JIBE'\nએ ને 'VIBE' લખવ મ ાં આાવે છ . (CCE 21-09-2026 SHIFT 2)",
                "options": {
                    "A": "9",
                    "B": "8",
                    "C": "2",
                    "D": "5\n2. લીક થયેલો પ્રશ્ન (A) 1 (B) 2 (C) 3 (D) 4",
                },
                "answer": "D",
                "exam": "CCE 21-09-2026 SHIFT 2",
            }
        ]
    }
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        zf.writestr("Reasoning/01_coding_decoding.json", json.dumps(chapter_payload))

    import_res = import_cce_chapters.import_chapters_from_zip(zip_path)
    assert import_res["chapters"] == 1
    saved_ds = db.get_series_dataset("cce_chapter")
    assert len(saved_ds["papers"]) == 1
    paper_id = saved_ds["papers"][0]["id"]
    assert saved_ds["papers"][0]["questions"][0]["correct_option"] == 4
    db.set_paper_pro_status(paper_id, False)
    vortex_app._clear_all_paper_caches()

    client = vortex_app.app.test_client()
    resp = client.get(f"/api/paper/{paper_id}")
    assert resp.status_code == 200
    payload = resp.get_json()
    q1 = payload["questions"][0]
    assert "એક કૂટ માં 'JIBE' અને 'VIBE'" in q1["text"]
    assert "આવે છે." in q1["text"]
    assert "SHIFT" not in q1["text"]
    assert "exam" not in q1
    assert q1["options"][3]["text"] == "5"


def test_question_table_formatting_and_renderer(tmp_path: Path):
    """Verify Coding and Maths Statistics tables format into pipe tables and wire shared DOM renderer."""
    coding_labeled = (
        "નીચે આપેલા પ્રશ્નમાં, સંખ્યા/પ્રતીકોને નીચે આપેલા કોડ અને શરતોના આધારે અક્ષરોમાં કોડબદ્ધ કરવામાં આવ્યું છે.\n"
        "સંખ્ય /પ્રતીક & % # 7 9 2 * 8 @ 3 4 $ + 1 કેડ R N J K G U M Z L Q X A Y D\n"
        "શરતે – (i) જો પહેલો ઘટક પ્રતીક હોય. (ii) જો પહેલો ઘટક એકી હોય. (iii) જો બીજો વર્ગ હોય. @ 1 4 + 6 માટે સાચો કોડ કયો હશે?"
    )
    fmt_coding = db.format_question_tables(coding_labeled)
    assert "| સંખ્યા/પ્રતીક | & | % | # | 7 | 9 | 2 | * | 8 | @ | 3 | 4 | $ | + | 1 |" in fmt_coding
    assert "| કોડ | R | N | J | K | G | U | M | Z | L | Q | X | A | Y | D |" in fmt_coding
    assert "\nશરતો –\n(i) જો પહેલો ઘટક પ્રતીક હોય." in fmt_coding
    assert "\n@ 1 4 + 6 માટે સાચો કોડ કયો હશે?" in fmt_coding
    assert db.format_question_tables(fmt_coding) == fmt_coding

    # Cleaning an already pipe-formatted chapter question must keep every | table row intact
    recleaned = db.clean_cce_chapter_questions([{"number": 1, "text": fmt_coding, "options": []}])
    assert "| સંખ્યા/પ્રતીક | & | %" in recleaned[0]["text"]
    assert "\n| કોડ | R | N |" in recleaned[0]["text"]
    assert "|\nસંખ્યા/પ્રતીક" not in recleaned[0]["text"]

    coding_unlabeled = (
        "નોંધ: જો કોઈપણ શરત અનુસરવામાં આવતી ન હોય, તો સંબંધિત સંખ્યાઓ/પ્રતીકો માટેના કોડને કોષ્ટકમાં દર્શાવ્યા પ્રમાણે સીધા જ અનુસરવામાં આવવા જોઈએ. "
        "@ 8 ! 2 # 5 9 & % * 6 $ 7 3 J D H X S Z W A K P U G B Y શરતો:\n(i) શરત"
    )
    fmt_unlabeled = db.format_question_tables(coding_unlabeled)
    assert "| સંખ્યા/પ્રતીક | @ | 8 | ! | 2 | # | 5 | 9 | & | % | * | 6 | $ | 7 | 3 |" in fmt_unlabeled
    assert "| કોડ | J | D | H | X | S | Z | W | A | K | P | U | G | B | Y |" in fmt_unlabeled

    stats_vert = (
        "નીચે આપેલા ફેક્ટરીના કામદારોના દૈનિક વેતનોના કોષ્ટક પરથી બહુલક શોધો. "
        "દૈનિક વેતન કામદારોની સંખ્યા 40-50 6 50-60 10 60-70 18 70-80 12 80-90 4"
    )
    fmt_sv = db.format_question_tables(stats_vert)
    assert "| દૈનિક વેતન | કામદારોની સંખ્યા |\n| --- | --- |\n| 40-50 | 6 |\n" in fmt_sv

    stats_horiz = (
        "વર્ગ અંતરાલ 0-10 10-20 20-30 30-40 આવૃત્તિ 6 8 10 6 ઉપર આપેલા વિતરણનો સમાંતર મધ્યક કેટલો થશે?"
    )
    fmt_sh = db.format_question_tables(stats_horiz)
    assert "| વર્ગ અંતરાલ | આવૃત્તિ |\n| --- | --- |\n| 0-10 | 6 |\n| 10-20 | 8 |" in fmt_sh
    assert "ઉપર આપેલા વિતરણનો સમાંતર મધ્યક" in fmt_sh

    series_1d = (
        "નીચે આપેલી સંખ્યા, પ્રતીક શ્રેણીનો સંદર્ભ લો. "
        "(ડાબી બાજુ) Z P S Z K @ Y U C & % P B U (જમણી બાજુ) એવા કેટલા અક્ષરો છે?"
    )
    assert db.format_question_tables(series_1d) == series_1d

    db.save_series_dataset(
        "cce",
        {
            "papers": [
                {
                    "id": 9101,
                    "series": "cce",
                    "title": "CCE Table Test",
                    "date": "01/01/2026",
                    "time": "9:00 AM - 11:00 AM",
                    "duration_minutes": 30,
                    "question_count": 1,
                    "is_pro": False,
                    "sections": ["Reasoning"],
                    "questions": [
                        {
                            "number": 1,
                            "section": "Reasoning",
                            "text": coding_unlabeled,
                            "options": [
                                {"id": 1, "text": "A"},
                                {"id": 2, "text": "B"},
                                {"id": 3, "text": "C"},
                                {"id": 4, "text": "D"},
                            ],
                            "correct_option": 1,
                            "stem_images": [],
                        }
                    ],
                }
            ]
        },
    )
    vortex_app._clear_all_paper_caches()
    client = vortex_app.app.test_client()
    test_html = client.get("/test/9101").get_data(as_text=True)
    assert "question_table.js?v=1" in test_html

    db.create_user("Table Admin", "tableadmin@example.com", "Password123", role="admin", phone="9876500991")
    admin_client = vortex_app.app.test_client()
    a_csrf = _extract_csrf(admin_client.get("/login").get_data(as_text=True))
    admin_client.post(
        "/login",
        data={"csrf_token": a_csrf, "identifier": "tableadmin@example.com", "password": "Password123"},
    )
    papers_resp = admin_client.get("/papers")
    assert papers_resp.status_code == 200
    assert "question_table.js?v=1" in papers_resp.get_data(as_text=True)
    admin_resp = admin_client.get("/admin")
    assert admin_resp.status_code == 200
    assert "question_table.js?v=1" in admin_resp.get_data(as_text=True)

    api_payload = client.get("/api/paper/9101").get_json()
    q_api = api_payload["questions"][0]["text"]
    assert "| સંખ્યા/પ્રતીક | @ | 8 |" in q_api
    assert "| કોડ | J | D |" in q_api


def test_result_percentage_and_accuracy_boxes_and_formulas():
    """Verify result evaluation and UI compute Score Percentage and Attempt Accuracy separately."""
    db.save_series_dataset(
        "cce",
        {
            "papers": [
                {
                    "id": 9201,
                    "series": "cce",
                    "title": "CCE Result Formula Paper",
                    "date": "01/01/2026",
                    "time": "9:00 AM - 11:00 AM",
                    "duration_minutes": 10,
                    "question_count": 5,
                    "is_pro": False,
                    "sections": ["Maths"],
                    "questions": [
                        {
                            "number": idx,
                            "section": "Maths",
                            "text": f"Q{idx}",
                            "options": [
                                {"id": 1, "text": "A"},
                                {"id": 2, "text": "B"},
                                {"id": 3, "text": "C"},
                                {"id": 4, "text": "D"},
                            ],
                            "correct_option": 1,
                            "stem_images": [],
                        }
                        for idx in range(1, 6)
                    ],
                }
            ]
        },
    )
    vortex_app._clear_all_paper_caches()

    # Student 1: 3 correct, 1 wrong (-0.25), 1 unanswered => score = 2.75 / 5
    # Percentage = (2.75 * 100) / 5 = 55; Accuracy = (3 * 100) / 4 = 75
    db.create_user("Result Student 1", "res1@example.com", "Password123", phone="9876500981")
    c1 = vortex_app.app.test_client()
    csrf1 = _extract_csrf(c1.get("/login").get_data(as_text=True))
    c1.post("/login", data={"csrf_token": csrf1, "identifier": "res1@example.com", "password": "Password123"})

    sub1 = c1.post(
        "/api/submit/9201",
        json={"answers": {"1": 1, "2": 1, "3": 1, "4": 2}},
    )
    assert sub1.status_code == 200
    res1 = sub1.get_json()
    assert res1["score"] == 2.75
    assert res1["correct"] == 3
    assert res1["wrong"] == 1
    assert res1["attempted"] == 4
    assert res1["total"] == 5
    assert res1["percentage"] == 55
    assert res1["accuracy"] == 75

    # Student 2: 0 attempted => score = 0, percentage = 0, accuracy = 0 (no zero-division)
    db.create_user("Result Student 2", "res2@example.com", "Password123", phone="9876500982")
    c2 = vortex_app.app.test_client()
    csrf2 = _extract_csrf(c2.get("/login").get_data(as_text=True))
    c2.post("/login", data={"csrf_token": csrf2, "identifier": "res2@example.com", "password": "Password123"})
    res2 = c2.post("/api/submit/9201", json={"answers": {}}).get_json()
    assert res2["score"] == 0
    assert res2["percentage"] == 0
    assert res2["accuracy"] == 0

    # Student 3: stale saved attempt in MongoDB without 'accuracy' is normalized cleanly on reopen
    u3 = db.create_user("Result Student 3", "res3@example.com", "Password123", phone="9876500983")
    stale_result = {
        "correct": 2,
        "wrong": 1,
        "unanswered": 2,
        "attempted": 3,
        "total": 5,
        "score": 1.75,
        "max_score": 5,
        "percentage": 40.0,  # legacy wrong formula (2 / 5 * 100)
        "review": [],
    }
    db.save_attempt_submission(u3["id"], 9201, {"1": 1, "2": 1, "3": 2}, [], stale_result)
    c3 = vortex_app.app.test_client()
    csrf3 = _extract_csrf(c3.get("/login").get_data(as_text=True))
    c3.post("/login", data={"csrf_token": csrf3, "identifier": "res3@example.com", "password": "Password123"})
    reopen_api = c3.get("/api/paper/9201").get_json()["attempt"]["result"]
    assert reopen_api["percentage"] == 35  # 1.75 * 100 / 5
    assert reopen_api["accuracy"] == 66.67  # 2 * 100 / 3

    test_js_text = (Path(vortex_app.app.static_folder) / "js" / "test.js").read_text(encoding="utf-8")
    assert "buildStat('Percentage', `${percentageVal}%`)" in test_js_text
    assert "buildStat('Accuracy', `${accuracyVal}%`)" in test_js_text


def test_mobile_header_language_toggle_responsive_layout():
    """Verify homescreen and folder pages ship responsive header rules preventing Gujarati toggle cutoff."""
    css_text = (Path(vortex_app.app.static_folder) / "style.css").read_text(encoding="utf-8")
    assert css_text.count("{") == css_text.count("}")
    assert "overflow-x: clip;\n  max-width: 100%" in css_text
    assert "@media(max-width:680px)" in css_text
    assert ".site-header:not(.site-footer-bar) > .header-inner" in css_text
    assert "margin-right: auto;" in css_text

    client = vortex_app.app.test_client()
    for route in ("/", "/cce-test-series", "/cce-test-series/chapter-test"):
        html = client.get(route).get_data(as_text=True)
        assert 'name="viewport" content="width=device-width, initial-scale=1"' in html
        assert "style.css?v=15" in html
        assert 'data-lang="gu">ગુજરાતી<' in html


def test_cce_chapter_folder_card_artwork_subjects_and_watch():
    """Verify CCE Chapter Test card renders clipboard pad + watch SVG with all 5 numbered subjects."""
    client = vortex_app.app.test_client()
    hub_html = client.get("/cce-test-series").get_data(as_text=True)
    for expected in (
        'id="cceChapBoardGreen"',
        'id="cceChapWatchGreen"',
        "1. GK",
        "2. Maths",
        "3. Reasoning",
        "4. Gujarati",
        "5. English",
    ):
        assert expected in hub_html


def test_admin_edit_questions_and_upload_images_from_papers_and_admin():
    """Verify /papers and /admin share question/option editing and MongoDB binary image upload."""
    import io

    db.save_series_dataset(
        "cce",
        {
            "papers": [
                {
                    "id": 9301,
                    "series": "cce",
                    "title": "CCE Image Edit Paper",
                    "date": "01/01/2026",
                    "time": "9:00 AM - 11:00 AM",
                    "duration_minutes": 15,
                    "question_count": 1,
                    "is_pro": False,
                    "sections": ["Maths"],
                    "questions": [
                        {
                            "number": 1,
                            "section": "Maths",
                            "text": "Original Q1",
                            "options": [
                                {"id": 1, "text": "Opt A", "images": []},
                                {"id": 2, "text": "Opt B", "images": []},
                                {"id": 3, "text": "Opt C", "images": []},
                                {"id": 4, "text": "Opt D", "images": []},
                            ],
                            "correct_option": 1,
                            "correct_options": [1],
                            "stem_images": [],
                        }
                    ],
                }
            ]
        },
    )
    vortex_app._clear_all_paper_caches()

    # Non-admin cannot upload images or edit questions
    db.create_user("Plain Student", "plain@example.com", "Password123", phone="9876500971")
    stu_client = vortex_app.app.test_client()
    s_csrf = _extract_csrf(stu_client.get("/login").get_data(as_text=True))
    stu_client.post("/login", data={"csrf_token": s_csrf, "identifier": "plain@example.com", "password": "Password123"})
    png_bytes = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc`\x00\x00\x00"
        b"\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    assert (
        stu_client.post(
            "/api/admin/images/upload",
            data={"image": (io.BytesIO(png_bytes), "fig.png"), "paper_id": "9301"},
            content_type="multipart/form-data",
        ).status_code
        == 403
    )

    db.create_user("Editor Admin", "edadmin@example.com", "Password123", role="admin", phone="9876500972")
    adm = vortex_app.app.test_client()
    a_csrf = _extract_csrf(adm.get("/login").get_data(as_text=True))
    adm.post("/login", data={"csrf_token": a_csrf, "identifier": "edadmin@example.com", "password": "Password123"})

    for route in ("/papers", "/admin"):
        page_html = adm.get(route).get_data(as_text=True)
        assert 'id="questionModal"' in page_html
        assert 'id="qStemAddImgBtn"' in page_html
        assert 'data-opt-img-add="1"' in page_html
        assert 'data-opt-img-add="4"' in page_html
        assert "question_editor.js?v=2" in page_html
    assert 'id="addPaperQuestionBtn"' in adm.get("/papers").get_data(as_text=True)

    # Reject non-raster files safely
    bad_up = adm.post(
        "/api/admin/images/upload",
        data={"image": (io.BytesIO(b"<svg></svg>"), "bad.svg"), "paper_id": "9301"},
        content_type="multipart/form-data",
    )
    assert bad_up.status_code == 400

    # Upload question stem image and option image into MongoDB binary store
    up1 = adm.post(
        "/api/admin/images/upload",
        data={"image": (io.BytesIO(png_bytes), "stem.png"), "paper_id": "9301"},
        content_type="multipart/form-data",
    )
    assert up1.status_code == 201
    stem_path = up1.get_json()["path"]
    assert stem_path.startswith("images/")
    assert adm.get(f"/static/{stem_path}").data == png_bytes

    up2 = adm.post(
        "/api/admin/images/upload",
        data={"image": (io.BytesIO(png_bytes), "opt2.png"), "paper_id": "9301"},
        content_type="multipart/form-data",
    )
    opt_path = up2.get_json()["path"]

    # Edit Question 1 text, stem image, all 4 options (+ option image), and correct_option
    upd = adm.put(
        "/api/admin/papers/9301/questions/1",
        json={
            "section": "Reasoning",
            "text": "Updated Q1 Prompt",
            "stem_images": [stem_path],
            "options": [
                {"text": "New 1", "images": []},
                {"text": "New 2", "images": [opt_path]},
                {"text": "New 3", "images": []},
                {"text": "New 4", "images": []},
            ],
            "correct_option": 2,
        },
    )
    assert upd.status_code == 200
    q_saved = upd.get_json()["question"]
    assert q_saved["text"] == "Updated Q1 Prompt"
    assert q_saved["stem_images"] == [stem_path]
    assert q_saved["options"][1]["text"] == "New 2"
    assert q_saved["options"][1]["images"] == [opt_path]
    assert q_saved["correct_option"] == 2
    assert q_saved["correct_options"] == [2]

    # Add an image-only question (empty text allowed when stem_images provided)
    add_q = adm.post(
        "/api/admin/papers/9301/questions",
        json={
            "section": "Reasoning",
            "text": "",
            "stem_images": [stem_path],
            "options": [{"text": "1"}, {"text": "2"}, {"text": "3"}, {"text": "4"}],
            "correct_option": 3,
        },
    )
    assert add_q.status_code == 201
    paper_api = adm.get("/api/paper/9301").get_json()
    assert paper_api["question_count"] == 2
    assert paper_api["questions"][0]["stem_images"] == [stem_path]
    assert paper_api["questions"][1]["stem_images"] == [stem_path]


def test_performance_projection_single_paper_init_and_static_gzip(monkeypatch):
    import gzip as _gzip

    # 1. init_db skips redundant _ensure_indexes passes once stamped in settings
    marker = db.get_db()["settings"].find_one({"_id": "vortex_schema_init"})
    assert marker is not None and marker["version"] >= db.SCHEMA_INDEX_VERSION

    ensure_calls = 0
    orig_ensure = db._ensure_indexes

    def _counting_ensure(database):
        nonlocal ensure_calls
        ensure_calls += 1
        orig_ensure(database)

    monkeypatch.setattr(db, "_ensure_indexes", _counting_ensure)
    db.init_db()
    assert ensure_calls == 0
    db.init_db(force=True)
    assert ensure_calls == 1

    # Seed sample CCE and CCE Chapter papers directly in DB and clear all RAM caches
    db.save_series_dataset(
        "cce",
        {
            "papers": [
                {
                    "id": 1,
                    "series": "cce",
                    "title": "Paper 1",
                    "date": "27/09/2026",
                    "time": "9:00 AM - 11:00 AM",
                    "duration_minutes": 120,
                    "is_pro": False,
                    "sections": ["Reasoning"],
                    "questions": [
                        {
                            "number": 1,
                            "section": "Reasoning",
                            "text": "Q1",
                            "options": [{"id": i, "text": f"Opt {i}", "images": []} for i in range(1, 5)],
                            "correct_option": 1,
                            "correct_options": [1],
                            "stem_images": [],
                        }
                    ],
                }
            ]
        },
    )
    db.save_series_dataset(
        "cce_chapter",
        {
            "papers": [
                {
                    "id": 9401,
                    "series": "cce_chapter",
                    "subject_slug": "reasoning",
                    "subject_label": "Reasoning",
                    "chapter_number": 1,
                    "display_num": 1,
                    "title": "01. Series",
                    "date": "CCE 2026 PYQs",
                    "time": "40s/Q",
                    "duration_minutes": 1,
                    "duration_seconds": 40,
                    "is_pro": True,
                    "sections": ["Reasoning"],
                    "questions": [
                        {
                            "number": 1,
                            "section": "Reasoning",
                            "text": "1, 2, 3, ? (CCE 25-09-2026 SHIFT 1)",
                            "options": [{"id": i, "text": str(i), "images": []} for i in range(1, 5)],
                            "correct_option": 4,
                            "correct_options": [4],
                            "stem_images": [],
                        }
                    ],
                }
            ]
        },
    )
    vortex_app._clear_all_paper_caches()

    # 2. Homepage, folder routes, stats API, and single-paper view never download full series datasets
    def _fail_full_load(series):
        raise AssertionError(f"Full series load unexpectedly called for {series}")

    monkeypatch.setattr(db, "get_series_dataset", _fail_full_load)

    anon = vortex_app.app.test_client()
    assert anon.get("/").status_code == 200
    assert anon.get("/cce-test-series").status_code == 200
    assert anon.get("/cce-test-series/full-length").status_code == 200
    assert anon.get("/cce-test-series/chapter-test").status_code == 200
    assert anon.get("/cce-test-series/chapter-test/reasoning").status_code == 200
    stats_resp = anon.get("/api/vortex-stats")
    assert stats_resp.status_code == 200
    assert stats_resp.get_json()["total_available_tests"] == 2

    # 3. Single paper lookup fetches and normalizes one paper without downloading full dataset
    assert anon.get("/test/1").status_code == 200
    chap_paper = vortex_app.get_paper(9401)
    assert chap_paper is not None
    assert "(CCE" not in chap_paper["questions"][0]["text"]

    # Toggling Pro via Admin invalidates summary & per-paper caches immediately
    db.create_user("Perf Admin", "perfadmin@example.com", "Password123", role="admin", phone="9876500999")
    adm = vortex_app.app.test_client()
    csrf = _extract_csrf(adm.get("/login").get_data(as_text=True))
    adm.post("/login", data={"csrf_token": csrf, "identifier": "perfadmin@example.com", "password": "Password123"})
    toggle_res = adm.post("/api/admin/papers/9401/pro", json={"is_pro": False})
    assert toggle_res.status_code == 200
    assert anon.get("/test/9401").status_code == 200
    assert adm.get("/papers").status_code == 200

    # 4. Static Cache-Control headers & stdlib gzip compression when not on Vercel
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.delenv("VERCEL_ENV", raising=False)

    css_plain = anon.get("/static/style.css?v=15")
    assert css_plain.status_code == 200
    assert css_plain.headers["Cache-Control"] == "public, max-age=31536000, immutable"
    assert "Content-Encoding" not in css_plain.headers
    css_plain_bytes = css_plain.data
    css_plain.close()

    css_unver = anon.get("/static/style.css")
    assert css_unver.status_code == 200
    assert "max-age=3600" in css_unver.headers["Cache-Control"]
    css_unver.close()

    css_gz = anon.get("/static/style.css?v=15", headers={"Accept-Encoding": "gzip"})
    assert css_gz.status_code == 200
    assert css_gz.headers.get("Content-Encoding") == "gzip"
    assert "accept-encoding" in (css_gz.headers.get("Vary") or "").lower()
    assert len(css_gz.data) < len(css_plain_bytes)
    assert _gzip.decompress(css_gz.data) == css_plain_bytes
    css_gz.close()

    home_plain = anon.get("/")
    home_gz = anon.get("/", headers={"Accept-Encoding": "gzip"})
    assert home_gz.headers.get("Content-Encoding") == "gzip"
    assert len(home_gz.data) < len(home_plain.data)
    assert _gzip.decompress(home_gz.data) == home_plain.data


def test_test_pause_play_button_placement_and_resume_lifecycle():
    css_text = (Path(vortex_app.app.static_folder) / "style.css").read_text(encoding="utf-8")
    assert css_text.count("{") == css_text.count("}")
    assert ".palette-pause-btn" in css_text
    assert ".pause-overlay-card" in css_text

    test_js_text = (Path(vortex_app.app.static_folder) / "js" / "test.js").read_text(encoding="utf-8")
    assert "pauseTest" in test_js_text and "resumeTest" in test_js_text
    assert "/api/attempt/pause/" in test_js_text
    assert "/api/attempt/resume/" in test_js_text

    db.save_series_dataset(
        "cce",
        {
            "papers": [
                {
                    "id": 1,
                    "title": "Free Long Test",
                    "date": "27/09/2026",
                    "time": "9:00 AM - 11:00 AM",
                    "duration_minutes": 10,
                    "duration_seconds": 600,
                    "is_pro": False,
                    "sections": ["Reasoning"],
                    "questions": [
                        {
                            "number": 1,
                            "section": "Reasoning",
                            "text": "Q1",
                            "options": [{"id": i, "text": f"O{i}", "images": []} for i in range(1, 5)],
                            "correct_option": 2,
                        },
                        {
                            "number": 2,
                            "section": "Reasoning",
                            "text": "Q2",
                            "options": [{"id": i, "text": f"O{i}", "images": []} for i in range(1, 5)],
                            "correct_option": 3,
                        },
                    ],
                },
                {
                    "id": 9501,
                    "series": "cce_chapter",
                    "subject_slug": "reasoning",
                    "subject_label": "Reasoning",
                    "chapter_number": 1,
                    "display_num": 1,
                    "title": "01. Series",
                    "date": "CCE 2026 PYQs",
                    "time": "40s/Q",
                    "duration_minutes": 1,
                    "duration_seconds": 80,
                    "is_pro": True,
                    "sections": ["Reasoning"],
                    "questions": [
                        {
                            "number": 1,
                            "section": "Reasoning",
                            "text": "Locked Q1",
                            "options": [{"id": i, "text": f"O{i}", "images": []} for i in range(1, 5)],
                            "correct_option": 1,
                        }
                    ],
                },
            ]
        },
    )
    vortex_app._clear_all_paper_caches()

    user = db.create_user("Pause Tester", "pause@example.com", "Password123", phone="9876500912")
    client = vortex_app.app.test_client()
    csrf = _extract_csrf(client.get("/login").get_data(as_text=True))
    client.post(
        "/login",
        data={"csrf_token": csrf, "identifier": "pause@example.com", "password": "Password123"},
    )

    html = client.get("/test/1").get_data(as_text=True)
    # Pause/Play button sits directly to the left of YOUR PROGRESS / Question palette in test sidebar
    sidebar_chunk = html.split('id="testSidebar"', 1)[1].split("</aside>", 1)[0]
    p_btn_pos = sidebar_chunk.find('id="pauseTestBtn"')
    progress_pos = sidebar_chunk.find("YOUR PROGRESS")
    heading_pos = sidebar_chunk.find("Question palette")
    hide_pos = sidebar_chunk.find('id="paletteHideBtn"')
    assert 0 <= p_btn_pos < progress_pos < heading_pos < hide_pos
    assert 'id="pauseOverlayCard"' in html
    assert 'id="resumeTestBtn"' in html
    assert 'id="pauseExitBtn"' in html

    # Locked Pro paper rejects pause/resume calls
    assert client.post("/api/attempt/pause/9501", json={"remaining_seconds": 30}).status_code == 403
    assert client.post("/api/attempt/resume/9501").status_code == 403

    # Start attempt, then pause midway and verify paused state persists across reload
    assert client.post("/api/attempt/start/1").status_code == 200
    pause_res = client.post(
        "/api/attempt/pause/1",
        json={"answers": {"1": 2}, "marked": [2], "remaining_seconds": 185, "current_index": 1},
    )
    assert pause_res.status_code == 200
    assert pause_res.get_json()["remaining_seconds"] == 185

    reopen_html = client.get("/test/1").get_data(as_text=True)
    assert "Restoring your paused test" in reopen_html
    paper_state = client.get("/api/paper/1").get_json()["attempt"]
    assert paper_state["started"] is True
    assert paper_state["submitted"] is False
    assert paper_state["paused"] is True
    assert paper_state["remaining_seconds"] == 185
    assert paper_state["current_index"] == 1
    assert paper_state["answers"] == {"1": 2}
    assert paper_state["marked"] == [2]

    # Resume clears paused flag; submit clears paused flag and prevents late pause overwrites
    resumed = client.post("/api/attempt/resume/1")
    assert resumed.status_code == 200
    assert resumed.get_json()["status"] == "resumed"
    after_resume = client.get("/api/paper/1").get_json()["attempt"]
    assert after_resume["paused"] is False

    sub_res = client.post("/api/submit/1", json={"answers": {"1": 2, "2": 3}, "marked": [2]})
    assert sub_res.status_code == 200
    assert sub_res.get_json()["correct"] == 2

    client.post("/api/attempt/pause/1", json={"answers": {}, "remaining_seconds": 10})
    final_attempt = db.get_attempt(user["id"], 1)
    assert final_attempt is not None
    assert final_attempt["submitted"] is True
    assert final_attempt["paused"] is False
    assert final_attempt["answers"] == {"1": 2, "2": 3}


def test_seo_sitemap_robots_llms_opengraph_and_webmaster_verification(monkeypatch):
    import xml.etree.ElementTree as ET

    db.save_series_dataset(
        "cce",
        {
            "papers": [
                {
                    "id": 1,
                    "series": "cce",
                    "title": "Paper 1",
                    "date": "27/09/2026",
                    "time": "9:00 AM - 11:00 AM",
                    "duration_minutes": 120,
                    "is_pro": False,
                    "sections": ["Reasoning"],
                    "questions": [
                        {
                            "number": 1,
                            "section": "Reasoning",
                            "text": "Q1",
                            "options": [{"id": i, "text": f"O{i}", "images": []} for i in range(1, 5)],
                            "correct_option": 1,
                        }
                    ],
                },
                {
                    "id": 25,
                    "series": "cce",
                    "title": "Paper 25",
                    "date": "27/09/2026",
                    "time": "1:00 PM - 3:00 PM",
                    "duration_minutes": 120,
                    "is_pro": True,
                    "sections": ["Reasoning"],
                    "questions": [
                        {
                            "number": 1,
                            "section": "Reasoning",
                            "text": "Locked Q1",
                            "options": [{"id": i, "text": f"O{i}", "images": []} for i in range(1, 5)],
                            "correct_option": 1,
                        }
                    ],
                },
            ]
        },
    )
    vortex_app._clear_all_paper_caches()

    anon = vortex_app.app.test_client()
    proxy_headers = {"X-Forwarded-Proto": "https", "X-Forwarded-Host": "vortex.example.in"}

    # Default Google Search Console verification token + prefix= format both normalize cleanly
    assert vortex_app._extract_verification_token(
        "google-site-verification=7v3crGzDFxj4p7InLCXYJ0fzAks5YdYpW9eXAr2XJKI"
    ) == "7v3crGzDFxj4p7InLCXYJ0fzAks5YdYpW9eXAr2XJKI"
    monkeypatch.delenv("VORTEX_GOOGLE_SITE_VERIFICATION", raising=False)
    default_home = anon.get("/", headers=proxy_headers).get_data(as_text=True)
    assert '<meta name="google-site-verification" content="7v3crGzDFxj4p7InLCXYJ0fzAks5YdYpW9eXAr2XJKI">' in default_home

    monkeypatch.setenv("VORTEX_GOOGLE_SITE_VERIFICATION", '<meta name="google-site-verification" content="g_token_12345" />')
    monkeypatch.setenv("VORTEX_BING_SITE_VERIFICATION", "bing_token_67890")
    monkeypatch.setenv("VORTEX_GOOGLE_VERIFICATION_FILE", "google1234567890abcdef.html")
    monkeypatch.delenv("VORTEX_SITE_URL", raising=False)

    # 1 & 5. Google Search Console + Bing Webmaster meta tags & Google HTML verification file + /health
    home_res = anon.get("/", headers=proxy_headers)
    assert home_res.status_code == 200
    home_html = home_res.get_data(as_text=True)
    assert '<meta name="google-site-verification" content="g_token_12345">' in home_html
    assert '<meta name="msvalidate.01" content="bing_token_67890">' in home_html
    assert '<link rel="canonical" href="https://vortex.example.in/">' in home_html
    assert '<meta name="robots" content="index, follow">' in home_html

    # 4. Open Graph + Twitter Card + JSON-LD preview tags on public pages, and noindex on private/auth pages
    assert '<meta property="og:title"' in home_html
    assert '<meta property="og:description"' in home_html
    assert '<meta property="og:url" content="https://vortex.example.in/">' in home_html
    assert '<meta property="og:image" content="https://vortex.example.in/static/vortex-logo.jpg?v=2">' in home_html
    assert '<meta name="twitter:card" content="summary">' in home_html
    assert '"@type": "EducationalOrganization"' in home_html

    pro_html = anon.get("/pro", headers=proxy_headers).get_data(as_text=True)
    assert '<meta property="og:url" content="https://vortex.example.in/pro">' in pro_html

    login_html = anon.get("/login", headers=proxy_headers).get_data(as_text=True)
    assert '<meta name="robots" content="noindex, nofollow">' in login_html
    assert '<meta property="og:title"' in login_html

    gfile_ok = anon.get("/google1234567890abcdef.html")
    assert gfile_ok.status_code == 200
    assert gfile_ok.get_data(as_text=True) == "google-site-verification: google1234567890abcdef.html"
    assert anon.get("/googlewrongfile123456.html").status_code == 404

    health_json = anon.get("/health").get_json()
    assert health_json["seo_google_verification_set"] is True
    assert health_json["seo_bing_verification_set"] is True

    # 2. robots.txt + valid XML /sitemap.xml containing hubs, subjects & free paper (excluding locked Pro paper)
    robots_res = anon.get("/robots.txt", headers=proxy_headers)
    assert robots_res.status_code == 200
    robots_txt = robots_res.get_data(as_text=True)
    assert "Disallow: /admin" in robots_txt
    assert "Sitemap: https://vortex.example.in/sitemap.xml" in robots_txt

    sm_res = anon.get("/sitemap.xml", headers=proxy_headers)
    assert sm_res.status_code == 200
    assert "xml" in sm_res.mimetype
    root = ET.fromstring(sm_res.get_data(as_text=True))
    locs = {el.text for el in root.findall(".//{http://www.sitemaps.org/schemas/sitemap/0.9}loc")}
    assert "https://vortex.example.in/" in locs
    assert "https://vortex.example.in/cce-test-series" in locs
    assert "https://vortex.example.in/cce-test-series/chapter-test/reasoning" in locs
    assert "https://vortex.example.in/test/1" in locs
    assert "https://vortex.example.in/test/25" not in locs

    # 3. /llms.txt structured Markdown overview for AI crawlers
    llms_res = anon.get("/llms.txt", headers=proxy_headers)
    assert llms_res.status_code == 200
    assert "text/plain" in llms_res.mimetype
    llms_body = llms_res.get_data(as_text=True)
    assert "# The Vortex Test Series" in llms_body
    assert "https://vortex.example.in/cce-test-series" in llms_body
    assert "https://vortex.example.in/sitemap.xml" in llms_body


def test_per_question_time_tracking_across_pause_submit_and_guest_flow():
    db.save_series_dataset(
        "cce",
        {
            "papers": [
                {
                    "id": 1,
                    "series": "cce",
                    "title": "Paper 1",
                    "date": "27/09/2026",
                    "time": "9:00 AM - 11:00 AM",
                    "duration_minutes": 120,
                    "is_pro": False,
                    "sections": ["Reasoning"],
                    "questions": [
                        {
                            "number": idx,
                            "section": "Reasoning",
                            "text": f"Question {idx}",
                            "options": [{"id": o, "text": f"Opt {o}", "images": []} for o in range(1, 5)],
                            "correct_option": 1,
                        }
                        for idx in range(1, 4)
                    ],
                }
            ]
        },
    )
    vortex_app._clear_all_paper_caches()

    user = db.create_user("Time User", "timeuser@example.com", "Password123", phone="9876540001")
    db.upgrade_user_to_pro(user["id"])
    client = vortex_app.app.test_client()
    login_html = client.get("/login").get_data(as_text=True)
    csrf = _extract_csrf(login_html)
    client.post(
        "/login",
        data={"csrf_token": csrf, "identifier": "timeuser@example.com", "password": "Password123"},
    )

    test_html = client.get("/test/1").get_data(as_text=True)
    assert 'id="questionTimeSpent"' in test_html

    # Pause persists per-question times in attempt
    pause_resp = client.post(
        "/api/attempt/pause/1",
        json={
            "answers": {"1": 1},
            "marked": [2],
            "remaining_seconds": 7000,
            "current_index": 1,
            "question_times": {"1": 18, "2": 7},
        },
    )
    assert pause_resp.status_code == 200
    paused_payload = client.get("/api/paper/1").get_json()
    assert paused_payload["attempt"]["question_times"] == {"1": 18, "2": 7}

    # Submit persists exact per-question times & total time taken
    sub_resp = client.post(
        "/api/submit/1",
        json={
            "answers": {"1": 1, "2": 2},
            "marked": [2],
            "question_times": {"1": 24, "2": 15, "3": 0},
        },
    )
    assert sub_resp.status_code == 200
    sub_json = sub_resp.get_json()
    assert sub_json["total_time_seconds"] == 39
    assert sub_json["question_times"] == {"1": 24, "2": 15, "3": 0}
    assert [item["time_spent_seconds"] for item in sub_json["review"]] == [24, 15, 0]

    # Reloading paper from DB preserves per-question time_spent_seconds
    reloaded = client.get("/api/paper/1").get_json()
    assert reloaded["attempt"]["result"]["total_time_seconds"] == 39
    assert [item["time_spent_seconds"] for item in reloaded["attempt"]["result"]["review"]] == [24, 15, 0]

    # Re-attempt clears stored question_times
    assert client.post("/api/paper/1/reattempt").status_code == 200
    reset_attempt = db.get_attempt(user["id"], 1)
    assert reset_attempt is not None
    assert reset_attempt["question_times"] == {}

    # Guest pending submit preserves question_times after login
    db.create_user("Guest Time", "guesttime@example.com", "Password123", phone="9876540002")
    guest = vortex_app.app.test_client()
    pend = guest.post(
        "/api/pending-submit/1",
        json={"answers": {"1": 1}, "marked": [], "question_times": {"1": 31, "2": 9}},
    )
    assert pend.status_code == 200
    g_csrf = _extract_csrf(guest.get("/login").get_data(as_text=True))
    guest.post(
        "/login",
        data={"csrf_token": g_csrf, "identifier": "guesttime@example.com", "password": "Password123"},
    )
    guest_attempt = db.get_attempt(db.get_user_by_email("guesttime@example.com")["id"], 1)
    assert guest_attempt is not None
    assert guest_attempt["result"]["total_time_seconds"] == 40
    assert guest_attempt["result"]["review"][0]["time_spent_seconds"] == 31


def test_admin_edit_paper_timer_and_chapter_bulk_timers():
    db.save_series_dataset(
        "cce",
        {
            "papers": [
                {
                    "id": 1,
                    "series": "cce",
                    "title": "Paper 1",
                    "date": "27/09/2026",
                    "time": "9:00 AM - 11:00 AM",
                    "duration_minutes": 120,
                    "is_pro": False,
                    "sections": ["Reasoning"],
                    "questions": [
                        {
                            "number": i,
                            "section": "Reasoning",
                            "text": f"CCE Q{i}",
                            "options": [{"id": o, "text": f"O{o}", "images": []} for o in range(1, 5)],
                            "correct_option": 1,
                        }
                        for i in range(1, 3)
                    ],
                }
            ]
        },
    )
    db.save_series_dataset(
        "cce_chapter",
        {
            "papers": [
                {
                    "id": 2001,
                    "series": "cce_chapter",
                    "subject_slug": "reasoning",
                    "subject_label": "Reasoning",
                    "chapter_number": 1,
                    "display_num": 1,
                    "title": "01. Blood Relation",
                    "date": "CCE 2026 PYQs",
                    "time": "Reasoning · Chapter 1",
                    "duration_minutes": 2,
                    "duration_seconds": 120,
                    "is_pro": False,
                    "sections": ["Reasoning"],
                    "questions": [
                        {
                            "number": i,
                            "section": "Reasoning",
                            "text": f"R1 Q{i}",
                            "options": [{"id": o, "text": f"O{o}", "images": []} for o in range(1, 5)],
                            "correct_option": 1,
                        }
                        for i in range(1, 4)
                    ],
                },
                {
                    "id": 2002,
                    "series": "cce_chapter",
                    "subject_slug": "reasoning",
                    "subject_label": "Reasoning",
                    "chapter_number": 2,
                    "display_num": 2,
                    "title": "02. Coding",
                    "date": "CCE 2026 PYQs",
                    "time": "Reasoning · Chapter 2",
                    "duration_minutes": 4,
                    "duration_seconds": 240,
                    "is_pro": False,
                    "sections": ["Reasoning"],
                    "questions": [
                        {
                            "number": i,
                            "section": "Reasoning",
                            "text": f"R2 Q{i}",
                            "options": [{"id": o, "text": f"O{o}", "images": []} for o in range(1, 5)],
                            "correct_option": 1,
                        }
                        for i in range(1, 7)
                    ],
                },
                {
                    "id": 2003,
                    "series": "cce_chapter",
                    "subject_slug": "gujarati",
                    "subject_label": "Gujarati",
                    "chapter_number": 1,
                    "display_num": 1,
                    "title": "01. Sandhi",
                    "date": "CCE 2026 PYQs",
                    "time": "Gujarati · Chapter 1",
                    "duration_minutes": 2,
                    "duration_seconds": 100,
                    "is_pro": False,
                    "sections": ["Gujarati"],
                    "questions": [
                        {
                            "number": i,
                            "section": "Gujarati",
                            "text": f"G1 Q{i}",
                            "options": [{"id": o, "text": f"O{o}", "images": []} for o in range(1, 5)],
                            "correct_option": 1,
                        }
                        for i in range(1, 6)
                    ],
                },
            ]
        },
    )
    vortex_app._clear_all_paper_caches()

    db.create_user("Normal User", "normal@example.com", "Password123", phone="9876540010")
    db.create_user("Timer Admin", "timeradmin@example.com", "Password123", phone="9876540011", role="admin")

    user_client = vortex_app.app.test_client()
    u_csrf = _extract_csrf(user_client.get("/login").get_data(as_text=True))
    user_client.post("/login", data={"csrf_token": u_csrf, "identifier": "normal@example.com", "password": "Password123"})
    assert user_client.put("/api/admin/papers/1", json={"duration_seconds": 600}).status_code == 403
    assert user_client.post("/api/admin/papers/bulk-timer", json={"series": "cce_chapter", "mode": "per_question", "seconds_per_question": 30}).status_code == 403

    adm = vortex_app.app.test_client()
    a_csrf = _extract_csrf(adm.get("/login").get_data(as_text=True))
    adm.post("/login", data={"csrf_token": a_csrf, "identifier": "timeradmin@example.com", "password": "Password123"})

    admin_html = adm.get("/admin").get_data(as_text=True)
    assert 'id="bulkTimerForm"' in admin_html
    assert 'id="pSecPerQInput"' in admin_html
    assert 'id="pDurationSecInput"' in admin_html
    assert 'data-edit-timer-id="2001"' in admin_html

    # 1. Single paper exact timer edit (45m 30s = 2730s)
    upd = adm.put("/api/admin/papers/1", json={"duration_seconds": 2730})
    assert upd.status_code == 200
    assert upd.get_json()["duration_seconds"] == 2730
    assert upd.get_json()["duration_short"] == "45m 30s"
    test1_html = adm.get("/test/1").get_data(as_text=True)
    assert "45 Min 30 Sec" in test1_html
    assert "00:45:30" in test1_html

    # 2. Bulk chapter timer by subject (per_question: 50s/Q for Reasoning -> 150s and 300s)
    bulk_reason = adm.post(
        "/api/admin/papers/bulk-timer",
        json={
            "series": "cce_chapter",
            "subject_slug": "reasoning",
            "mode": "per_question",
            "seconds_per_question": 50,
        },
    )
    assert bulk_reason.status_code == 200
    assert bulk_reason.get_json()["updated_count"] == 2
    assert vortex_app.get_paper(2001)["duration_seconds"] == 150
    assert vortex_app.get_paper(2002)["duration_seconds"] == 300
    # Gujarati untouched
    assert vortex_app.get_paper(2003)["duration_seconds"] == 100

    # 3. Bulk chapter timer fixed mode (7m 30s = 450s for Gujarati)
    bulk_guj = adm.post(
        "/api/admin/papers/bulk-timer",
        json={
            "series": "cce_chapter",
            "subject_slug": "gujarati",
            "mode": "fixed",
            "duration_seconds": 450,
        },
    )
    assert bulk_guj.status_code == 200
    assert bulk_guj.get_json()["updated_count"] == 1
    guj_page = adm.get("/cce-test-series/chapter-test/gujarati").get_data(as_text=True)
    assert "7m 30s" in guj_page
    guj_test = adm.get("/test/2003").get_data(as_text=True)
    assert "7 Min 30 Sec" in guj_test
    assert "00:07:30" in guj_test


def test_gujarati_pdf_normalization_and_cleaned_papers_dataset():
    """Verify extended Gujarati PDF ligature/zero-width normalization and clean papers.json invariants."""
    import json
    import re
    from pathlib import Path

    sample = (
        "ક્ષબિંદુ A\u200b થી પૂર્વ\u200c દદશા માં શુું જિાબ માું કયુાં ઊાંચું "
        "ગાૈરવ અૌર 50 સોન્ટન્ટમીટર ક્ષોત્રફળ?\u200d"
    )
    fixed = db.repair_gujarati_pdf_text(sample, format_blocks=False)
    for zw in ("\u200b", "\u200c", "\u200d", "\ufeff"):
        assert zw not in fixed
    assert "બિંદુ A થી પૂર્વ દિશા માં શું જવાબ માં કયું ઊંચું ગૌરવ ઔર 50 સેન્ટિમીટર ક્ષેત્રફળ?" == fixed

    papers_file = Path(__file__).resolve().parent.parent / "data" / "papers.json"
    dataset = json.loads(papers_file.read_text(encoding="utf-8"))
    cce_qs = [
        q
        for p in dataset["papers"]
        if (p.get("_series_key") or p.get("series")) == "cce"
        for q in p.get("questions", [])
    ]
    chap_qs = [
        q
        for p in dataset["papers"]
        if (p.get("_series_key") or p.get("series")) == "cce_chapter"
        for q in p.get("questions", [])
    ]
    assert len(cce_qs) == 6000
    assert len(chap_qs) == 5977

    # No invisible zero-width artifacts or verified general typos outside spelling/grammar distractors
    skip_markers = (
        "જોડણી",
        "શબ્દશુદ્ધિ",
        "ભાષાશુદ્ધિ",
        "લેખનશુદ્ધિ",
        "spelt",
        "spelling",
        "misspelt",
        "misspelled",
        "સરનામાં",
        "સરનામા",
        "H. No.",
        "House No",
    )
    banned_words = re.compile(
        r"(?<![\u0a80-\u0aff])(?:અંગેજી|નીચેમાંથી|કેન્દ્રિય|રાખવામા|અઠવાડીયાના|પ્રતિક|હારોળમાં|લાગેશે|મઘ્યક|સમિક્ષા)(?![\u0a80-\u0aff])"
        r"|\bbleeting\b"
    )
    for q in cce_qs + chap_qs:
        stem = str(q.get("text") or "")
        assert not re.search(r"[\u200b\u200c\u200d\ufeff\ufffd]", stem)
        assert not banned_words.search(stem), f"Remaining typo in stem: {stem[:80]}"
        skip_opts = any(m in stem for m in skip_markers)
        for opt in q.get("options", []):
            ot = str(opt.get("text") or "")
            assert not re.search(r"[\u200b\u200c\u200d\ufeff\ufffd]", ot)
            if not skip_opts:
                assert not banned_words.search(ot), f"Remaining typo in option: {ot[:80]}"


def test_response_sheet_solutions_toggle_and_admin_solution_crud(tmp_path: Path):
    """Verify per-question Solutions UI hooks, post-submit solution delivery, and Admin solution editing."""
    root = Path(__file__).resolve().parent.parent
    test_html = (root / "templates" / "test.html").read_text(encoding="utf-8")
    test_js = (root / "public" / "static" / "js" / "test.js").read_text(encoding="utf-8")
    modal_html = (root / "templates" / "_question_edit_modal.html").read_text(encoding="utf-8")
    assert 'id="toggleAllSolutionsBtn"' in test_html
    assert "review-solution-btn" in test_js
    assert "review-solution-panel" in test_js
    assert "buildSolutionPanel" in test_js
    assert 'id="qSolutionInput"' in modal_html
    assert 'id="qSolAddImgBtn"' in modal_html

    dataset = {
        "schema_version": 1,
        "papers": [
            {
                "id": 910,
                "series": "cce",
                "title": "CCE Solution Check",
                "date": "2026-10-01",
                "time": "10:00 AM",
                "duration_minutes": 10,
                "question_count": 2,
                "is_pro": False,
                "sections": ["Maths"],
                "bilingual": False,
                "questions": [
                    {
                        "number": 1,
                        "section": "Maths",
                        "text": "What is 15 + 25?",
                        "options": [
                            {"id": 1, "text": "30"},
                            {"id": 2, "text": "40"},
                            {"id": 3, "text": "45"},
                            {"id": 4, "text": "50"},
                        ],
                        "correct_option": 2,
                        "correct_options": [2],
                        "solution": "Add 15 and 25 to get 40.",
                        "solution_images": ["images/p910_sol1.png"],
                    },
                    {
                        "number": 2,
                        "section": "Maths",
                        "text": "What is 6 x 7?",
                        "options": [
                            {"id": 1, "text": "36"},
                            {"id": 2, "text": "42"},
                            {"id": 3, "text": "48"},
                            {"id": 4, "text": "49"},
                        ],
                        "correct_option": 2,
                        "correct_options": [2],
                    },
                ],
            }
        ],
    }
    db.save_series_dataset("cce", dataset)
    vortex_app._clear_all_paper_caches()

    student_client = vortex_app.app.test_client()
    stu_user = db.create_user(
        "Student One",
        "solstudent@example.com",
        "Password123",
        phone="9111222333",
    )
    with student_client.session_transaction() as sess:
        sess["user_id"] = stu_user["id"]
        sess["role"] = "user"

    # Before submit, solution details must NOT leak in paper payload
    pre_resp = student_client.get("/api/paper/910")
    assert pre_resp.status_code == 200
    pre_q1 = pre_resp.get_json()["questions"][0]
    assert "solution" not in pre_q1
    assert "solution_images" not in pre_q1
    assert "correct_option" not in pre_q1

    # Submit attempt -> review includes Q1 solution & image
    sub_resp = student_client.post(
        "/api/submit/910",
        json={"answers": {"1": 2, "2": 1}, "marked": [], "question_times": {"1": 12, "2": 8}},
    )
    assert sub_resp.status_code == 200
    review_map = {r["number"]: r for r in sub_resp.get_json()["review"]}
    assert review_map[1]["solution"] == "Add 15 and 25 to get 40."
    assert review_map[1]["solution_images"] == ["images/p910_sol1.png"]
    assert "solution" not in review_map[2]

    # Admin updates Q2 with a solution; student revisiting /api/paper/910 gets live updated solution
    admin_client = vortex_app.app.test_client()
    adm_user = db.create_user(
        "Admin Two",
        "soladmin@example.com",
        "Password123",
        role="admin",
        phone="9111222444",
    )
    with admin_client.session_transaction() as sess:
        sess["user_id"] = adm_user["id"]
        sess["role"] = "admin"

    upd_resp = admin_client.put(
        "/api/admin/papers/910/questions/2",
        json={
            "section": "Maths",
            "text": "What is 6 x 7?",
            "options": [{"text": "36"}, {"text": "42"}, {"text": "48"}, {"text": "49"}],
            "correct_option": 2,
            "solution": "6 multiplied by 7 equals 42.",
            "solution_images": ["images/p910_sol2.png"],
        },
    )
    assert upd_resp.status_code == 200
    assert upd_resp.get_json()["question"]["solution"] == "6 multiplied by 7 equals 42."

    post_resp = student_client.get("/api/paper/910")
    assert post_resp.status_code == 200
    post_review = {r["number"]: r for r in post_resp.get_json()["attempt"]["result"]["review"]}
    assert post_review[2]["solution"] == "6 multiplied by 7 equals 42."
    assert post_review[2]["solution_images"] == ["images/p910_sol2.png"]


















