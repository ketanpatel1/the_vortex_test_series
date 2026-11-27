from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from werkzeug.security import check_password_hash, generate_password_hash

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "vortex.db"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def get_conn():
    """Yield a SQLite connection with row_factory enabled and foreign keys on."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    """Create SQLite tables if missing and seed a default admin account."""
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT NOT NULL,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                phone TEXT NOT NULL DEFAULT '',
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('admin', 'user')) DEFAULT 'user',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                paper_id INTEGER NOT NULL,
                started INTEGER NOT NULL DEFAULT 1,
                submitted INTEGER NOT NULL DEFAULT 0,
                score REAL,
                max_score REAL,
                correct_count INTEGER,
                wrong_count INTEGER,
                unanswered_count INTEGER,
                answers_json TEXT NOT NULL DEFAULT '{}',
                marked_json TEXT NOT NULL DEFAULT '[]',
                result_json TEXT,
                started_at TEXT NOT NULL,
                submitted_at TEXT,
                UNIQUE(user_id, paper_id)
            );

            CREATE TABLE IF NOT EXISTS reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
                username TEXT NOT NULL DEFAULT 'anonymous',
                paper_id INTEGER NOT NULL,
                display_num INTEGER NOT NULL,
                paper_title TEXT NOT NULL,
                question_number INTEGER NOT NULL,
                issue_type TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL CHECK(status IN ('open', 'resolved')) DEFAULT 'open',
                reported_at TEXT NOT NULL
            );
            """
        )

        user_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()
        }
        if "phone" not in user_cols:
            conn.execute(
                "ALTER TABLE users ADD COLUMN phone TEXT NOT NULL DEFAULT ''"
            )

        existing_admin = conn.execute(
            "SELECT id FROM users WHERE role = 'admin' LIMIT 1"
        ).fetchone()
        if existing_admin is None:
            conn.execute(
                """
                INSERT INTO users (full_name, username, email, phone, password_hash, role, created_at)
                VALUES (?, ?, ?, ?, ?, 'admin', ?)
                """,
                (
                    "Administrator",
                    "admin",
                    "admin@vortex.local",
                    "",
                    generate_password_hash("admin123"),
                    _utc_now(),
                ),
            )


def _row_to_user(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    return {
        "id": row["id"],
        "full_name": row["full_name"],
        "username": row["username"],
        "email": row["email"],
        "phone": row["phone"] if "phone" in row.keys() else "",
        "role": row["role"],
        "created_at": row["created_at"],
    }


def create_user(
    full_name: str,
    username: str,
    email: str,
    password: str,
    role: str = "user",
    phone: str = "",
) -> dict:
    if role not in ("admin", "user"):
        raise ValueError("Invalid role")
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO users (full_name, username, email, phone, password_hash, role, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                full_name.strip(),
                username.strip(),
                email.strip().lower(),
                phone.strip(),
                generate_password_hash(password),
                role,
                _utc_now(),
            ),
        )
        row = conn.execute(
            "SELECT * FROM users WHERE id = ?", (cur.lastrowid,)
        ).fetchone()
        return _row_to_user(row)  # type: ignore[return-value]


def get_user_by_username_or_email(username: str, email: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE username = ? OR email = ? LIMIT 1",
            (username.strip(), email.strip().lower()),
        ).fetchone()
    return _row_to_user(row)


def authenticate_user(identifier: str, password: str) -> dict | None:
    ident = identifier.strip()
    if not ident or not password:
        return None
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE username = ? OR email = ? LIMIT 1",
            (ident, ident),
        ).fetchone()
    if row is None or not check_password_hash(row["password_hash"], password):
        return None
    return _row_to_user(row)


def get_user_by_id(user_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE id = ?", (user_id,)
        ).fetchone()
    return _row_to_user(row)


def list_users() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM users ORDER BY CASE WHEN role = 'admin' THEN 0 ELSE 1 END, id ASC"
        ).fetchall()
    return [_row_to_user(r) for r in rows if r is not None]


def update_user(
    user_id: int,
    full_name: str,
    username: str,
    email: str,
    role: str,
    new_password: str | None = None,
    phone: str | None = None,
) -> dict | None:
    if role not in ("admin", "user"):
        raise ValueError("Invalid role")
    with get_conn() as conn:
        existing = conn.execute("SELECT phone FROM users WHERE id = ?", (user_id,)).fetchone()
        if existing is None:
            return None
        phone_val = existing["phone"] if phone is None else phone.strip()
        if new_password:
            conn.execute(
                """
                UPDATE users
                SET full_name = ?, username = ?, email = ?, phone = ?, role = ?, password_hash = ?
                WHERE id = ?
                """,
                (
                    full_name.strip(),
                    username.strip(),
                    email.strip().lower(),
                    phone_val,
                    role,
                    generate_password_hash(new_password),
                    user_id,
                ),
            )
        else:
            conn.execute(
                """
                UPDATE users
                SET full_name = ?, username = ?, email = ?, phone = ?, role = ?
                WHERE id = ?
                """,
                (
                    full_name.strip(),
                    username.strip(),
                    email.strip().lower(),
                    phone_val,
                    role,
                    user_id,
                ),
            )
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return _row_to_user(row)


def delete_user(user_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        return cur.rowcount > 0


def get_attempt(user_id: int, paper_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM attempts WHERE user_id = ? AND paper_id = ?",
            (user_id, paper_id),
        ).fetchone()
    if row is None:
        return None
    return {
        "id": row["id"],
        "user_id": row["user_id"],
        "paper_id": row["paper_id"],
        "started": bool(row["started"]),
        "submitted": bool(row["submitted"]),
        "score": row["score"],
        "max_score": row["max_score"],
        "answers": json.loads(row["answers_json"] or "{}"),
        "marked": json.loads(row["marked_json"] or "[]"),
        "result": json.loads(row["result_json"]) if row["result_json"] else None,
        "started_at": row["started_at"],
        "submitted_at": row["submitted_at"],
    }


def mark_attempt_started(user_id: int, paper_id: int) -> None:
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT id FROM attempts WHERE user_id = ? AND paper_id = ?",
            (user_id, paper_id),
        ).fetchone()
        if existing is None:
            conn.execute(
                """
                INSERT INTO attempts (user_id, paper_id, started, submitted, started_at)
                VALUES (?, ?, 1, 0, ?)
                """,
                (user_id, paper_id, _utc_now()),
            )


def save_attempt_submission(
    user_id: int,
    paper_id: int,
    answers: dict,
    marked: list,
    result_data: dict,
) -> None:
    now = _utc_now()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO attempts (
                user_id, paper_id, started, submitted,
                score, max_score, correct_count, wrong_count, unanswered_count,
                answers_json, marked_json, result_json, started_at, submitted_at
            )
            VALUES (?, ?, 1, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, paper_id) DO UPDATE SET
                started = 1,
                submitted = 1,
                score = excluded.score,
                max_score = excluded.max_score,
                correct_count = excluded.correct_count,
                wrong_count = excluded.wrong_count,
                unanswered_count = excluded.unanswered_count,
                answers_json = excluded.answers_json,
                marked_json = excluded.marked_json,
                result_json = excluded.result_json,
                submitted_at = excluded.submitted_at
            """,
            (
                user_id,
                paper_id,
                result_data["score"],
                result_data["max_score"],
                result_data["correct"],
                result_data["wrong"],
                result_data["unanswered"],
                json.dumps(answers),
                json.dumps(marked),
                json.dumps(result_data),
                now,
                now,
            ),
        )


def get_user_attempted_paper_ids(user_id: int) -> list[int]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT paper_id FROM attempts WHERE user_id = ? AND (submitted = 1 OR started = 1)",
            (user_id,),
        ).fetchall()
    return [int(r["paper_id"]) for r in rows]


def get_user_vortex_stats(user_id: int) -> dict:
    """Compute overall accuracy, average percentage, and tests attended for a user."""
    with get_conn() as conn:
        user_row = conn.execute(
            "SELECT created_at FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        rows = conn.execute(
            """
            SELECT paper_id, started, submitted, score, max_score,
                   correct_count, wrong_count, unanswered_count, result_json
            FROM attempts
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchall()

    submitted_rows = [r for r in rows if r["submitted"]]
    attended_count = len({int(r["paper_id"]) for r in rows if r["submitted"] or r["started"]})
    submitted_count = len(submitted_rows)

    total_correct = sum(int(r["correct_count"] or 0) for r in submitted_rows)
    total_wrong = sum(int(r["wrong_count"] or 0) for r in submitted_rows)
    total_attempted = total_correct + total_wrong
    overall_accuracy = round((total_correct / total_attempted) * 100, 1) if total_attempted else 0.0

    percentages: list[float] = []
    for r in submitted_rows:
        score = float(r["score"] or 0)
        max_score = float(r["max_score"] or 0)
        if max_score > 0:
            percentages.append(max(0.0, (score / max_score) * 100))
    overall_avg_pct = round(sum(percentages) / len(percentages), 1) if percentages else 0.0
    best_pct = round(max(percentages), 1) if percentages else 0.0

    days_active = 1
    if user_row and user_row["created_at"]:
        try:
            joined = datetime.fromisoformat(user_row["created_at"])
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


def list_attempts() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT a.*, u.username, u.full_name
            FROM attempts a
            JOIN users u ON u.id = a.user_id
            ORDER BY COALESCE(a.submitted_at, a.started_at) DESC, a.id DESC
            """
        ).fetchall()
    return [
        {
            "id": r["id"],
            "user_id": r["user_id"],
            "username": r["username"],
            "full_name": r["full_name"],
            "paper_id": r["paper_id"],
            "started": bool(r["started"]),
            "submitted": bool(r["submitted"]),
            "score": r["score"],
            "max_score": r["max_score"],
            "correct_count": r["correct_count"],
            "wrong_count": r["wrong_count"],
            "unanswered_count": r["unanswered_count"],
            "started_at": r["started_at"],
            "submitted_at": r["submitted_at"],
        }
        for r in rows
    ]


def delete_attempt(attempt_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM attempts WHERE id = ?", (attempt_id,))
        return cur.rowcount > 0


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
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO reports (
                user_id, username, paper_id, display_num, paper_title,
                question_number, issue_type, note, status, reported_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?)
            """,
            (
                user_id,
                username,
                paper_id,
                display_num,
                paper_title,
                question_number,
                issue_type,
                note,
                _utc_now(),
            ),
        )
        return int(cur.lastrowid)


def list_reports() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM reports ORDER BY CASE WHEN status = 'open' THEN 0 ELSE 1 END, id DESC"
        ).fetchall()
    return [dict(r) for r in rows]


def update_report_status(report_id: int, status: str) -> bool:
    if status not in ("open", "resolved"):
        raise ValueError("Invalid status")
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE reports SET status = ? WHERE id = ?", (status, report_id)
        )
        return cur.rowcount > 0


def delete_report(report_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM reports WHERE id = ?", (report_id,))
        return cur.rowcount > 0
