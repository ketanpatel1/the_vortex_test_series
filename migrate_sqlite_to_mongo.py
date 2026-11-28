from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from typing import Any

import db

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_SQLITE_PATH = BASE_DIR / "data" / "vortex.db"


def _sync_counter(database: Any, counter_name: str, max_id: int) -> None:
    """Ensure the sequence counter is at least max_id."""
    if max_id <= 0:
        return
    database["counters"].update_one(
        {"_id": counter_name},
        {"$max": {"seq": max_id}},
        upsert=True,
    )


def migrate(sqlite_path: Path = DEFAULT_SQLITE_PATH) -> dict[str, int]:
    """Migrate users, attempts, and reports from SQLite into MongoDB idempotently."""
    if not sqlite_path.exists():
        raise FileNotFoundError(f"SQLite database not found: {sqlite_path}")

    database = db.get_db()
    db._ensure_indexes(database)

    conn = sqlite3.connect(sqlite_path)
    conn.row_factory = sqlite3.Row
    counts = {"users": 0, "attempts": 0, "reports": 0}

    try:
        user_rows = conn.execute("SELECT * FROM users ORDER BY id ASC").fetchall()
        max_user_id = 0
        for row in user_rows:
            uid = int(row["id"])
            max_user_id = max(max_user_id, uid)
            raw_phone = row["phone"] if "phone" in row.keys() else ""
            phone_norm = db.canonical_phone(raw_phone)
            role = row["role"] if row["role"] in db.VALID_ROLES else "user"
            doc: dict[str, Any] = {
                "id": uid,
                "full_name": row["full_name"],
                "email": row["email"].strip().lower(),
                "phone": raw_phone.strip(),
                "password_hash": row["password_hash"],
                "role": role,
                "created_at": row["created_at"],
            }
            if phone_norm:
                doc["phone_normalized"] = phone_norm
            database["users"].update_one({"id": uid}, {"$setOnInsert": doc}, upsert=True)
            counts["users"] += 1
        _sync_counter(database, "users", max_user_id)

        attempt_rows = conn.execute("SELECT * FROM attempts ORDER BY id ASC").fetchall()
        max_attempt_id = 0
        for row in attempt_rows:
            aid = int(row["id"])
            max_attempt_id = max(max_attempt_id, aid)
            doc = {
                "id": aid,
                "user_id": int(row["user_id"]),
                "paper_id": int(row["paper_id"]),
                "started": bool(row["started"]),
                "submitted": bool(row["submitted"]),
                "score": row["score"],
                "max_score": row["max_score"],
                "correct_count": row["correct_count"],
                "wrong_count": row["wrong_count"],
                "unanswered_count": row["unanswered_count"],
                "answers": json.loads(row["answers_json"] or "{}"),
                "marked": json.loads(row["marked_json"] or "[]"),
                "result": json.loads(row["result_json"]) if row["result_json"] else None,
                "started_at": row["started_at"],
                "submitted_at": row["submitted_at"],
            }
            database["attempts"].update_one(
                {"user_id": doc["user_id"], "paper_id": doc["paper_id"]},
                {"$setOnInsert": doc},
                upsert=True,
            )
            counts["attempts"] += 1
        _sync_counter(database, "attempts", max_attempt_id)

        report_rows = conn.execute("SELECT * FROM reports ORDER BY id ASC").fetchall()
        max_report_id = 0
        for row in report_rows:
            rid = int(row["id"])
            max_report_id = max(max_report_id, rid)
            reporter_name = (
                row["reporter_name"]
                if "reporter_name" in row.keys()
                else row["username"]
                if "username" in row.keys()
                else "anonymous"
            )
            doc = {
                "id": rid,
                "user_id": int(row["user_id"]) if row["user_id"] is not None else None,
                "reporter_name": reporter_name,
                "paper_id": int(row["paper_id"]),
                "display_num": int(row["display_num"]),
                "paper_title": row["paper_title"],
                "question_number": int(row["question_number"]),
                "issue_type": row["issue_type"],
                "note": row["note"],
                "status": row["status"],
                "reported_at": row["reported_at"],
            }
            database["reports"].update_one(
                {"id": rid}, {"$setOnInsert": doc}, upsert=True
            )
            counts["reports"] += 1
        _sync_counter(database, "reports", max_report_id)
    finally:
        conn.close()

    logger.info("sqlite_to_mongo_migration_complete", extra=counts)
    return counts


if __name__ == "__main__":
    migrated = migrate()
    logger.info(
        "Migrated %d users, %d attempts, %d reports to MongoDB.",
        migrated["users"],
        migrated["attempts"],
        migrated["reports"],
    )
