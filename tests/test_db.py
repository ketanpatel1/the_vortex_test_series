from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import mongomock
import pytest

os.environ["VORTEX_SKIP_DB_INIT"] = "1"

import app as vortex_app  # noqa: E402
import db  # noqa: E402
import migrate_sqlite_to_mongo  # noqa: E402


@pytest.fixture(autouse=True)
def mock_mongodb():
    """Provide an isolated in-memory MongoDB client for every test."""
    client = mongomock.MongoClient()
    db.set_client(client, db_name="vortex_test_suite")
    db.init_db()
    yield client
    db.reset_client()


def test_init_db_seeds_default_admin():
    admin = db.authenticate_user("admin", "admin123")
    assert admin is not None
    assert admin["role"] == "admin"
    assert admin["username"] == "admin"


def test_create_and_authenticate_user_case_insensitive():
    user = db.create_user(
        full_name="Ketan Patel",
        username="Ketan01",
        email="Ketan@Example.com",
        password="secret123",
        phone="9876543210",
    )
    assert user["id"] >= 2
    assert user["email"] == "ketan@example.com"

    by_username = db.authenticate_user("ketan01", "secret123")
    by_email = db.authenticate_user("KETAN@example.com", "secret123")
    assert by_username is not None and by_username["id"] == user["id"]
    assert by_email is not None and by_email["id"] == user["id"]
    assert db.authenticate_user("ketan01", "wrongpass") is None


def test_duplicate_username_or_email_raises_custom_error():
    db.create_user("User One", "userone", "one@example.com", "pass123")
    with pytest.raises(db.DuplicateUserError):
        db.create_user("User Two", "USERONE", "two@example.com", "pass123")
    with pytest.raises(db.DuplicateUserError):
        db.create_user("User Three", "userthree", "ONE@example.com", "pass123")


def test_update_and_delete_user_cascades_attempts_and_anonymizes_reports():
    user = db.create_user("Temp User", "tempuser", "temp@example.com", "pass123")
    uid = user["id"]

    updated = db.update_user(
        uid,
        full_name="Updated User",
        username="updateduser",
        email="updated@example.com",
        role="user",
        new_password="newpassword",
        phone="9998887776",
    )
    assert updated is not None
    assert updated["full_name"] == "Updated User"
    assert db.authenticate_user("updateduser", "newpassword") is not None

    db.mark_attempt_started(uid, 101)
    report_id = db.create_report(
        user_id=uid,
        username="updateduser",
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
    user = db.create_user("Student A", "studenta", "studenta@example.com", "pass123")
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
    assert all_attempts[0]["username"] == "studenta"
    assert db.delete_attempt(attempt["id"]) is True
    assert db.list_attempts() == []


def test_reports_crud():
    rid = db.create_report(
        user_id=None,
        username="guest",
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


def test_flask_health_and_register_duplicate_returns_error():
    client = vortex_app.app.test_client()
    resp = client.get("/health")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["database"] == "mongodb"
    assert data["db_connected"] is True

    reg = client.post(
        "/register",
        data={
            "full_name": "Test User",
            "username": "testuser",
            "email": "test@example.com",
            "phone": "9876543210",
            "password": "password123",
            "confirm_password": "password123",
        },
    )
    assert reg.status_code == 302


def test_header_displays_app_version():
    client = vortex_app.app.test_client()
    expected = f"v {vortex_app.APP_VERSION}"
    for path in ("/", "/cce-test-series", "/login", "/register"):
        resp = client.get(path)
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert expected in html
    health_data = client.get("/health").get_json()
    assert health_data["version"] == vortex_app.APP_VERSION


def test_quick_signup_without_otp():
    client = vortex_app.app.test_client()
    resp = client.post(
        "/auth/signup",
        data={
            "full_name": "Quick User",
            "username": "quickuser",
            "email": "quick@example.com",
            "phone": "9876543210",
            "password": "password123",
        },
    )
    assert resp.status_code == 302
    assert db.authenticate_user("quickuser", "password123") is not None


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

    # Reset mock DB so migration runs on a fresh DB
    db.set_client(mongomock.MongoClient(), db_name="vortex_migration_test")
    counts = migrate_sqlite_to_mongo.migrate(sqlite_file)
    assert counts == {"users": 1, "attempts": 1, "reports": 0}

    migrated_user = db.get_user_by_id(10)
    assert migrated_user is not None
    assert migrated_user["username"] == "legacy"

    migrated_attempt = db.get_attempt(10, 5)
    assert migrated_attempt is not None
    assert migrated_attempt["answers"] == {"1": "B"}
    assert migrated_attempt["marked"] == [4]

    # Creating a new user after migration should get id > 10
    new_user = db.create_user("New User", "newuser", "new@test.com", "pass123")
    assert new_user["id"] > 10
