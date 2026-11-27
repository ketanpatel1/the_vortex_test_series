from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Any

from pymongo import ASCENDING, MongoClient, ReturnDocument
from pymongo.database import Database
from pymongo.errors import DuplicateKeyError, PyMongoError
from werkzeug.security import check_password_hash, generate_password_hash

logger = logging.getLogger(__name__)

DEFAULT_MONGODB_URI = "mongodb://localhost:27017"
DEFAULT_MONGODB_DB = "vortex_test_series"
DEFAULT_TIMEOUT_MS = 5000

_client: MongoClient | None = None
_db_name_override: str | None = None


class DatabaseError(Exception):
    """Base exception for all database layer failures."""


class DuplicateUserError(DatabaseError):
    """Raised when a user with the same username or email already exists."""


class ValidationError(DatabaseError):
    """Raised when an invalid value is passed to a database operation."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _get_mongodb_uri() -> str:
    return (
        os.environ.get("VORTEX_MONGODB_URI")
        or os.environ.get("MONGODB_URI")
        or DEFAULT_MONGODB_URI
    )


def _get_mongodb_db_name() -> str:
    if _db_name_override:
        return _db_name_override
    return (
        os.environ.get("VORTEX_MONGODB_DB")
        or os.environ.get("MONGODB_DB")
        or DEFAULT_MONGODB_DB
    )


def _get_timeout_ms() -> int:
    raw = os.environ.get("VORTEX_MONGODB_TIMEOUT_MS", str(DEFAULT_TIMEOUT_MS))
    try:
        return max(500, int(raw))
    except ValueError:
        return DEFAULT_TIMEOUT_MS


def get_client() -> MongoClient:
    """Return the shared MongoClient instance, creating it lazily if needed."""
    global _client
    if _client is None:
        uri = _get_mongodb_uri()
        timeout_ms = _get_timeout_ms()
        _client = MongoClient(
            uri,
            serverSelectionTimeoutMS=timeout_ms,
            connectTimeoutMS=timeout_ms,
        )
    return _client


def set_client(client: MongoClient | None, db_name: str | None = None) -> None:
    """Override the MongoClient and optional database name (primarily for tests)."""
    global _client, _db_name_override
    _client = client
    _db_name_override = db_name


def reset_client() -> None:
    """Close and clear the cached MongoClient instance."""
    global _client, _db_name_override
    if _client is not None:
        _client.close()
    _client = None
    _db_name_override = None


def get_db() -> Database:
    """Return the configured MongoDB database handle."""
    return get_client()[_get_mongodb_db_name()]


def ping_db() -> bool:
    """Check whether MongoDB is reachable and responding to ping."""
    try:
        get_client().admin.command("ping")
        return True
    except PyMongoError as exc:
        logger.warning("mongodb_ping_failed: %s", exc)
        return False


def _next_seq(database: Database, counter_name: str) -> int:
    """Atomically increment and return the next integer sequence ID for a collection."""
    doc = database["counters"].find_one_and_update(
        {"_id": counter_name},
        {"$inc": {"seq": 1}},
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    return int(doc["seq"])


def _ensure_indexes(database: Database) -> None:
    """Create required unique and query indexes across all collections."""
    users = database["users"]
    users.create_index([("id", ASCENDING)], unique=True)
    users.create_index([("username_lower", ASCENDING)], unique=True)
    users.create_index([("email", ASCENDING)], unique=True)

    attempts = database["attempts"]
    attempts.create_index([("id", ASCENDING)], unique=True)
    attempts.create_index(
        [("user_id", ASCENDING), ("paper_id", ASCENDING)], unique=True
    )
    attempts.create_index([("user_id", ASCENDING)])

    reports = database["reports"]
    reports.create_index([("id", ASCENDING)], unique=True)
    reports.create_index([("status", ASCENDING), ("id", ASCENDING)])


def _seed_default_admin(database: Database) -> None:
    """Seed the default administrator account if no admin exists yet."""
    users = database["users"]
    if users.find_one({"role": "admin"}, {"_id": 1}) is not None:
        return
    admin_password = os.environ.get("VORTEX_DEFAULT_ADMIN_PASSWORD", "admin123")
    admin_id = _next_seq(database, "users")
    try:
        users.insert_one(
            {
                "id": admin_id,
                "full_name": "Administrator",
                "username": "admin",
                "username_lower": "admin",
                "email": "admin@vortex.local",
                "phone": "",
                "password_hash": generate_password_hash(admin_password),
                "role": "admin",
                "created_at": _utc_now(),
            }
        )
        logger.info("default_admin_seeded", extra={"user_id": admin_id})
    except DuplicateKeyError:
        logger.debug("default_admin_already_exists")


def init_db() -> None:
    """Initialize MongoDB collections, indexes, and the default admin account."""
    try:
        database = get_db()
        _ensure_indexes(database)
        _seed_default_admin(database)
    except PyMongoError as exc:
        logger.error("mongodb_init_failed: %s", exc, exc_info=True)
        raise DatabaseError("Failed to initialize MongoDB database") from exc


def _doc_to_user(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    if doc is None:
        return None
    return {
        "id": int(doc["id"]),
        "full_name": doc["full_name"],
        "username": doc["username"],
        "email": doc["email"],
        "phone": doc.get("phone", ""),
        "role": doc["role"],
        "created_at": doc["created_at"],
    }


def _doc_to_attempt(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    if doc is None:
        return None
    return {
        "id": int(doc["id"]),
        "user_id": int(doc["user_id"]),
        "paper_id": int(doc["paper_id"]),
        "started": bool(doc.get("started", True)),
        "submitted": bool(doc.get("submitted", False)),
        "score": doc.get("score"),
        "max_score": doc.get("max_score"),
        "answers": doc.get("answers") or {},
        "marked": doc.get("marked") or [],
        "result": doc.get("result"),
        "started_at": doc.get("started_at"),
        "submitted_at": doc.get("submitted_at"),
    }


def _doc_to_report(doc: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(doc["id"]),
        "user_id": int(doc["user_id"]) if doc.get("user_id") is not None else None,
        "username": doc.get("username", "anonymous"),
        "paper_id": int(doc["paper_id"]),
        "display_num": int(doc["display_num"]),
        "paper_title": doc["paper_title"],
        "question_number": int(doc["question_number"]),
        "issue_type": doc["issue_type"],
        "note": doc.get("note", ""),
        "status": doc.get("status", "open"),
        "reported_at": doc["reported_at"],
    }


def create_user(
    full_name: str,
    username: str,
    email: str,
    password: str,
    role: str = "user",
    phone: str = "",
) -> dict[str, Any]:
    """Create a new user document and return its public dictionary."""
    if role not in ("admin", "user"):
        raise ValidationError("Invalid role")

    database = get_db()
    clean_username = username.strip()
    clean_email = email.strip().lower()
    user_id = _next_seq(database, "users")
    doc = {
        "id": user_id,
        "full_name": full_name.strip(),
        "username": clean_username,
        "username_lower": clean_username.lower(),
        "email": clean_email,
        "phone": phone.strip(),
        "password_hash": generate_password_hash(password),
        "role": role,
        "created_at": _utc_now(),
    }
    try:
        database["users"].insert_one(doc)
    except DuplicateKeyError as exc:
        raise DuplicateUserError("Username or email already exists") from exc
    return _doc_to_user(doc)  # type: ignore[return-value]


def get_user_by_username_or_email(username: str, email: str) -> dict[str, Any] | None:
    """Find a user matching either username or email (case-insensitive)."""
    database = get_db()
    clean_username = username.strip().lower()
    clean_email = email.strip().lower()
    doc = database["users"].find_one(
        {"$or": [{"username_lower": clean_username}, {"email": clean_email}]}
    )
    return _doc_to_user(doc)


def authenticate_user(identifier: str, password: str) -> dict[str, Any] | None:
    """Verify credentials by username or email and return the user dict if valid."""
    ident = identifier.strip().lower()
    if not ident or not password:
        return None
    database = get_db()
    doc = database["users"].find_one(
        {"$or": [{"username_lower": ident}, {"email": ident}]}
    )
    if doc is None or not check_password_hash(doc["password_hash"], password):
        return None
    return _doc_to_user(doc)


def get_user_by_id(user_id: int) -> dict[str, Any] | None:
    """Fetch a single user by their integer ID."""
    database = get_db()
    doc = database["users"].find_one({"id": int(user_id)})
    return _doc_to_user(doc)


def list_users() -> list[dict[str, Any]]:
    """Return all users ordered with admins first, then by ascending ID."""
    database = get_db()
    docs = list(database["users"].find({}))
    users = [_doc_to_user(d) for d in docs]
    clean_users = [u for u in users if u is not None]
    clean_users.sort(key=lambda u: (0 if u["role"] == "admin" else 1, u["id"]))
    return clean_users


def update_user(
    user_id: int,
    full_name: str,
    username: str,
    email: str,
    role: str,
    new_password: str | None = None,
    phone: str | None = None,
) -> dict[str, Any] | None:
    """Update an existing user's profile, role, and optional password."""
    if role not in ("admin", "user"):
        raise ValidationError("Invalid role")

    database = get_db()
    users = database["users"]
    existing = users.find_one({"id": int(user_id)})
    if existing is None:
        return None

    clean_username = username.strip()
    phone_val = existing.get("phone", "") if phone is None else phone.strip()
    updates: dict[str, Any] = {
        "full_name": full_name.strip(),
        "username": clean_username,
        "username_lower": clean_username.lower(),
        "email": email.strip().lower(),
        "phone": phone_val,
        "role": role,
    }
    if new_password:
        updates["password_hash"] = generate_password_hash(new_password)

    try:
        updated = users.find_one_and_update(
            {"id": int(user_id)},
            {"$set": updates},
            return_document=ReturnDocument.AFTER,
        )
    except DuplicateKeyError as exc:
        raise DuplicateUserError("Username or email already exists") from exc
    return _doc_to_user(updated)


def delete_user(user_id: int) -> bool:
    """Delete a user, cascade-delete their attempts, and anonymize their reports."""
    database = get_db()
    uid = int(user_id)
    res = database["users"].delete_one({"id": uid})
    if res.deleted_count == 0:
        return False
    database["attempts"].delete_many({"user_id": uid})
    database["reports"].update_many({"user_id": uid}, {"$set": {"user_id": None}})
    return True


def get_attempt(user_id: int, paper_id: int) -> dict[str, Any] | None:
    """Fetch a user's attempt for a specific paper, if one exists."""
    database = get_db()
    doc = database["attempts"].find_one(
        {"user_id": int(user_id), "paper_id": int(paper_id)}
    )
    return _doc_to_attempt(doc)


def mark_attempt_started(user_id: int, paper_id: int) -> None:
    """Record that a user has started a paper if no attempt exists yet."""
    database = get_db()
    uid = int(user_id)
    pid = int(paper_id)
    attempts = database["attempts"]
    if attempts.find_one({"user_id": uid, "paper_id": pid}, {"_id": 1}) is not None:
        return

    attempt_id = _next_seq(database, "attempts")
    try:
        attempts.insert_one(
            {
                "id": attempt_id,
                "user_id": uid,
                "paper_id": pid,
                "started": True,
                "submitted": False,
                "score": None,
                "max_score": None,
                "correct_count": None,
                "wrong_count": None,
                "unanswered_count": None,
                "answers": {},
                "marked": [],
                "result": None,
                "started_at": _utc_now(),
                "submitted_at": None,
            }
        )
    except DuplicateKeyError:
        logger.debug("attempt_already_started", extra={"user_id": uid, "paper_id": pid})


def save_attempt_submission(
    user_id: int,
    paper_id: int,
    answers: dict[str, Any],
    marked: list[Any],
    result_data: dict[str, Any],
) -> None:
    """Insert or update a submitted attempt with scores, answers, and result payload."""
    database = get_db()
    uid = int(user_id)
    pid = int(paper_id)
    now = _utc_now()
    attempts = database["attempts"]

    update_fields = {
        "started": True,
        "submitted": True,
        "score": result_data["score"],
        "max_score": result_data["max_score"],
        "correct_count": result_data["correct"],
        "wrong_count": result_data["wrong"],
        "unanswered_count": result_data["unanswered"],
        "answers": answers,
        "marked": marked,
        "result": result_data,
        "submitted_at": now,
    }

    res = attempts.update_one(
        {"user_id": uid, "paper_id": pid},
        {"$set": update_fields},
    )
    if res.matched_count > 0:
        return

    attempt_id = _next_seq(database, "attempts")
    try:
        attempts.insert_one(
            {
                "id": attempt_id,
                "user_id": uid,
                "paper_id": pid,
                "started_at": now,
                **update_fields,
            }
        )
    except DuplicateKeyError:
        attempts.update_one(
            {"user_id": uid, "paper_id": pid},
            {"$set": update_fields},
        )


def get_user_attempted_paper_ids(user_id: int) -> list[int]:
    """Return paper IDs that a user has started or submitted."""
    database = get_db()
    cursor = database["attempts"].find(
        {
            "user_id": int(user_id),
            "$or": [{"submitted": True}, {"started": True}],
        },
        {"paper_id": 1, "_id": 0},
    )
    return [int(doc["paper_id"]) for doc in cursor]


def get_user_vortex_stats(user_id: int) -> dict[str, Any]:
    """Compute overall accuracy, average percentage, and tests attended for a user."""
    database = get_db()
    uid = int(user_id)
    user_doc = database["users"].find_one({"id": uid}, {"created_at": 1, "_id": 0})
    docs = list(
        database["attempts"].find(
            {"user_id": uid},
            {
                "paper_id": 1,
                "started": 1,
                "submitted": 1,
                "score": 1,
                "max_score": 1,
                "correct_count": 1,
                "wrong_count": 1,
                "unanswered_count": 1,
                "_id": 0,
            },
        )
    )

    submitted_docs = [d for d in docs if d.get("submitted")]
    attended_count = len(
        {
            int(d["paper_id"])
            for d in docs
            if d.get("submitted") or d.get("started")
        }
    )
    submitted_count = len(submitted_docs)

    total_correct = sum(int(d.get("correct_count") or 0) for d in submitted_docs)
    total_wrong = sum(int(d.get("wrong_count") or 0) for d in submitted_docs)
    total_attempted = total_correct + total_wrong
    overall_accuracy = (
        round((total_correct / total_attempted) * 100, 1) if total_attempted else 0.0
    )

    percentages: list[float] = []
    for d in submitted_docs:
        score = float(d.get("score") or 0)
        max_score = float(d.get("max_score") or 0)
        if max_score > 0:
            percentages.append(max(0.0, (score / max_score) * 100))
    overall_avg_pct = (
        round(sum(percentages) / len(percentages), 1) if percentages else 0.0
    )
    best_pct = round(max(percentages), 1) if percentages else 0.0

    days_active = 1
    if user_doc and user_doc.get("created_at"):
        try:
            joined = datetime.fromisoformat(user_doc["created_at"])
            days_active = max(1, (datetime.now(timezone.utc) - joined).days + 1)
        except ValueError:
            days_active = 1

    return {
        "tests_attended": attended_count,
        "tests_submitted": submitted_count,
        "total_correct": total_correct,
        "total_wrong": total_wrong,
        "total_attempted_questions": total_attempted,
        "overall_accuracy": overall_accuracy,
        "overall_avg_percentage": overall_avg_pct,
        "best_percentage": best_pct,
        "days_active": days_active,
    }


def list_attempts() -> list[dict[str, Any]]:
    """Return all attempts enriched with user info, ordered newest first."""
    database = get_db()
    attempt_docs = list(database["attempts"].find({}))
    if not attempt_docs:
        return []

    user_ids = list({int(d["user_id"]) for d in attempt_docs})
    user_docs = database["users"].find(
        {"id": {"$in": user_ids}},
        {"id": 1, "username": 1, "full_name": 1, "_id": 0},
    )
    user_map = {int(u["id"]): u for u in user_docs}

    results: list[dict[str, Any]] = []
    for doc in attempt_docs:
        user_info = user_map.get(int(doc["user_id"]))
        if user_info is None:
            continue
        results.append(
            {
                "id": int(doc["id"]),
                "user_id": int(doc["user_id"]),
                "username": user_info["username"],
                "full_name": user_info["full_name"],
                "paper_id": int(doc["paper_id"]),
                "started": bool(doc.get("started", True)),
                "submitted": bool(doc.get("submitted", False)),
                "score": doc.get("score"),
                "max_score": doc.get("max_score"),
                "correct_count": doc.get("correct_count"),
                "wrong_count": doc.get("wrong_count"),
                "unanswered_count": doc.get("unanswered_count"),
                "started_at": doc.get("started_at"),
                "submitted_at": doc.get("submitted_at"),
            }
        )

    results.sort(
        key=lambda r: (r.get("submitted_at") or r.get("started_at") or "", r["id"]),
        reverse=True,
    )
    return results


def delete_attempt(attempt_id: int) -> bool:
    """Delete a single attempt by its integer ID."""
    database = get_db()
    res = database["attempts"].delete_one({"id": int(attempt_id)})
    return res.deleted_count > 0


def create_report(
    user_id: int | None,
    username: str,
    paper_id: int,
    display_num: int,
    paper_title: str,
    question_number: int,
    issue_type: str,
    note: str,
) -> int:
    """Create a question issue report and return its integer ID."""
    database = get_db()
    report_id = _next_seq(database, "reports")
    database["reports"].insert_one(
        {
            "id": report_id,
            "user_id": int(user_id) if user_id is not None else None,
            "username": username,
            "paper_id": int(paper_id),
            "display_num": int(display_num),
            "paper_title": paper_title,
            "question_number": int(question_number),
            "issue_type": issue_type,
            "note": note,
            "status": "open",
            "reported_at": _utc_now(),
        }
    )
    return report_id


def list_reports() -> list[dict[str, Any]]:
    """Return all reports ordered with open reports first, then newest first."""
    database = get_db()
    docs = list(database["reports"].find({}))
    reports = [_doc_to_report(d) for d in docs]
    reports.sort(key=lambda r: (0 if r["status"] == "open" else 1, -r["id"]))
    return reports


def update_report_status(report_id: int, status: str) -> bool:
    """Update the status of a report to 'open' or 'resolved'."""
    if status not in ("open", "resolved"):
        raise ValidationError("Invalid status")
    database = get_db()
    res = database["reports"].update_one(
        {"id": int(report_id)},
        {"$set": {"status": status}},
    )
    return res.matched_count > 0


def delete_report(report_id: int) -> bool:
    """Delete a report by its integer ID."""
    database = get_db()
    res = database["reports"].delete_one({"id": int(report_id)})
    return res.deleted_count > 0
