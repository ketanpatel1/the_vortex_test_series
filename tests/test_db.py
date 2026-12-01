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
    client = mongomock.MongoClient()
    db.set_client(client, db_name="vortex_test_suite")
    db.init_db()
    yield client
    db.reset_client()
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

    pay_page = client.get("/payment")
    assert pay_page.status_code == 200
    pay_html = pay_page.get_data(as_text=True)
    assert "Pay ₹99 with Razorpay" in pay_html
    assert "checkout.razorpay.com/v1/checkout.js" in pay_html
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

    # Valid HMAC-SHA256 signature succeeds and saves to MongoDB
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
    assert verify_data["payment"]["amount"] == "99.00"
    assert verify_data["payment"]["razorpay_payment_id"] == "pay_test_001"
    assert verify_data["payment"]["razorpay_order_id"] == "order_test_001"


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
    assert "99 days left" in client.get("/profile").get_data(as_text=True)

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
    assert 'test.js?v=3' in fresh_html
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
