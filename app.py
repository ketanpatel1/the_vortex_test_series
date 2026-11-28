from __future__ import annotations

import hmac
import json
import logging
import os
import secrets
import tempfile
import time
from functools import wraps
from pathlib import Path
from urllib.parse import urlparse

from flask import (
    Flask,
    abort,
    g,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import db

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
APP_VERSION = os.environ.get("VORTEX_APP_VERSION", "0.0.1").strip() or "0.0.1"
DATA_FILE = BASE_DIR / "data" / "papers.json"
CIVIL_DATA_FILE = BASE_DIR / "data" / "civil_papers.json"
GPSC_DATA_FILE = BASE_DIR / "data" / "gpsc_papers.json"
GPSC_CIVIL_DATA_FILE = BASE_DIR / "data" / "gpsc_civil_papers.json"
SECRET_KEY_FILE = BASE_DIR / "data" / ".secret_key"


def _load_dotenv_file(env_path: Path) -> None:
    """Load key=value pairs from .env into os.environ if not already set."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


_load_dotenv_file(BASE_DIR / ".env")

# Scoring scheme: +1 for correct, -0.25 negative marking for wrong answer.
MARKS_PER_CORRECT = 1
MARKS_PER_WRONG = -0.25

# Shift-wise average marks from the Rankguruji analysis (ordered Easy -> Hard).
SHIFT_EASY_TO_HARD = [
    ("28/09/2026", "5:00 PM - 7:00 PM", 81.17),
    ("29/09/2026", "9:00 AM - 11:00 AM", 77.63),
    ("20/09/2026", "5:00 PM - 7:00 PM", 74.66),
    ("22/09/2026", "1:00 PM - 3:00 PM", 74.55),
    ("21/09/2026", "5:00 PM - 7:00 PM", 74.11),
    ("29/09/2026", "5:00 PM - 7:00 PM", 73.69),
    ("20/09/2026", "1:00 PM - 3:00 PM", 73.29),
    ("29/09/2026", "1:00 PM - 3:00 PM", 73.09),
    ("21/09/2026", "9:00 AM - 11:00 AM", 73.02),
    ("28/09/2026", "1:00 PM - 3:00 PM", 72.82),
    ("27/09/2026", "5:00 PM - 7:00 PM", 72.74),
    ("19/09/2026", "5:00 PM - 7:00 PM", 72.42),
    ("22/09/2026", "9:00 AM - 11:00 AM", 72.37),
    ("27/09/2026", "1:00 PM - 3:00 PM", 71.46),
    ("25/09/2026", "5:00 PM - 7:00 PM", 71.25),
    ("23/09/2026", "5:00 PM - 7:00 PM", 71.16),
    ("25/09/2026", "9:00 AM - 11:00 AM", 70.94),
    ("21/09/2026", "1:00 PM - 3:00 PM", 70.89),
    ("27/09/2026", "9:00 AM - 11:00 AM", 70.86),
    ("17/09/2026", "5:00 PM - 7:00 PM", 70.69),
    ("16/09/2026", "1:00 PM - 3:00 PM", 70.62),
    ("25/09/2026", "1:00 PM - 3:00 PM", 70.18),
    ("23/09/2026", "1:00 PM - 3:00 PM", 70.00),
    ("17/09/2026", "1:00 PM - 3:00 PM", 69.92),
    ("16/09/2026", "5:00 PM - 7:00 PM", 69.78),
    ("16/09/2026", "9:00 AM - 11:00 AM", 69.60),
    ("28/09/2026", "9:00 AM - 11:00 AM", 69.18),
    ("19/09/2026", "1:00 PM - 3:00 PM", 69.15),
    ("26/09/2026", "5:00 PM - 7:00 PM", 68.75),
    ("24/09/2026", "5:00 PM - 7:00 PM", 68.48),
    ("26/09/2026", "9:00 AM - 11:00 AM", 68.21),
    ("17/09/2026", "9:00 AM - 11:00 AM", 67.77),
    ("19/09/2026", "9:00 AM - 11:00 AM", 67.47),
    ("20/09/2026", "9:00 AM - 11:00 AM", 67.46),
    ("23/09/2026", "9:00 AM - 11:00 AM", 66.31),
    ("18/09/2026", "9:00 AM - 11:00 AM", 65.89),
    ("26/09/2026", "1:00 PM - 3:00 PM", 65.61),
    ("18/09/2026", "5:00 PM - 7:00 PM", 65.26),
    ("18/09/2026", "1:00 PM - 3:00 PM", 64.69),
    ("22/09/2026", "5:00 PM - 7:00 PM", 64.13),
]

SHIFT_META = {
    (date, time): {"display_num": idx + 1, "avg_marks": avg}
    for idx, (date, time, avg) in enumerate(SHIFT_EASY_TO_HARD)
}


def _load_secret_key() -> str:
    env_key = os.environ.get("VORTEX_SECRET_KEY") or os.environ.get("SECRET_KEY")
    if env_key:
        return env_key
    if SECRET_KEY_FILE.exists():
        return SECRET_KEY_FILE.read_text(encoding="utf-8").strip()
    key = secrets.token_hex(32)
    try:
        SECRET_KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
        SECRET_KEY_FILE.write_text(key, encoding="utf-8")
        return key
    except OSError:
        tmp_key_file = Path(tempfile.gettempdir()) / ".vortex_secret_key"
        try:
            if tmp_key_file.exists():
                return tmp_key_file.read_text(encoding="utf-8").strip()
            tmp_key_file.write_text(key, encoding="utf-8")
        except OSError:
            pass
        return key


def _lerp_color(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> str:
    t = max(0.0, min(1.0, t))
    r = round(c1[0] + (c2[0] - c1[0]) * t)
    g_val = round(c1[1] + (c2[1] - c1[1]) * t)
    b = round(c1[2] + (c2[2] - c1[2]) * t)
    return f"#{r:02x}{g_val:02x}{b:02x}"


def _shift_colors(avg_marks: float) -> tuple[str, str]:
    """Return (bg_hex, text_hex) smoothly transitioning from light green to medium orange."""
    stops = [
        (64.13, (251, 146, 60)),
        (67.50, (253, 186, 116)),
        (70.50, (253, 224, 130)),
        (73.50, (217, 249, 157)),
        (77.50, (187, 247, 208)),
        (81.17, (134, 239, 172)),
    ]
    for i in range(len(stops) - 1):
        m0, c0 = stops[i]
        m1, c1 = stops[i + 1]
        if avg_marks <= m1:
            t = (avg_marks - m0) / (m1 - m0) if m1 != m0 else 0.0
            return _lerp_color(c0, c1, t), "#14243b"
    return "#86efac", "#14243b"


app = Flask(__name__, static_folder="public/static", static_url_path="/static")
app.secret_key = _load_secret_key()
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = bool(
    os.environ.get("VERCEL") or os.environ.get("VERCEL_ENV")
)

_LOGIN_FAILURES: dict[tuple[str, str], list[float]] = {}
_LOGIN_MAX_ATTEMPTS = 5
_LOGIN_WINDOW_SECONDS = 300


def _get_csrf_token() -> str:
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def _verify_csrf() -> bool:
    expected = session.get("_csrf_token") or ""
    provided = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token") or ""
    if not expected or not provided:
        return False
    return hmac.compare_digest(expected, provided)


def _client_login_key(identifier: str) -> tuple[str, str]:
    ip = (request.headers.get("X-Forwarded-For") or request.remote_addr or "").split(",")[0].strip()
    return (ip, identifier.strip().lower())


def _is_login_throttled(identifier: str) -> bool:
    now = time.monotonic()
    key = _client_login_key(identifier)
    recent = [ts for ts in _LOGIN_FAILURES.get(key, []) if now - ts < _LOGIN_WINDOW_SECONDS]
    if recent:
        _LOGIN_FAILURES[key] = recent
    else:
        _LOGIN_FAILURES.pop(key, None)
    return len(recent) >= _LOGIN_MAX_ATTEMPTS


def _record_login_failure(identifier: str) -> None:
    if len(_LOGIN_FAILURES) > 1000:
        _LOGIN_FAILURES.clear()
    now = time.monotonic()
    key = _client_login_key(identifier)
    recent = [ts for ts in _LOGIN_FAILURES.get(key, []) if now - ts < _LOGIN_WINDOW_SECONDS]
    recent.append(now)
    _LOGIN_FAILURES[key] = recent


def _clear_login_failures(identifier: str) -> None:
    _LOGIN_FAILURES.pop(_client_login_key(identifier), None)


@app.after_request
def _apply_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response

_DB_INITIALIZED = False


def _ensure_db_initialized() -> bool:
    """Initialize MongoDB indexes and admin seed once, deferring cleanly if unreachable at boot."""
    global _DB_INITIALIZED
    if _DB_INITIALIZED or os.environ.get("VORTEX_SKIP_DB_INIT") == "1":
        return True
    try:
        db.init_db()
        _DB_INITIALIZED = True
        return True
    except db.DatabaseError as exc:
        logger.warning("deferring_db_init: %s", exc)
        return False


_ensure_db_initialized()
_DATA_CACHE: dict | None = None
_CIVIL_DATA_CACHE: dict | None = None
_GPSC_DATA_CACHE: dict | None = None
_GPSC_CIVIL_DATA_CACHE: dict | None = None


def load_data() -> dict:
    global _DATA_CACHE
    if _DATA_CACHE is not None:
        return _DATA_CACHE
    if not DATA_FILE.exists():
        raise FileNotFoundError(
            f"Question data not found: {DATA_FILE}. See README.md for setup instructions."
        )
    with DATA_FILE.open("r", encoding="utf-8") as handle:
        _DATA_CACHE = json.load(handle)
    return _DATA_CACHE


def load_civil_data() -> dict:
    global _CIVIL_DATA_CACHE
    if _CIVIL_DATA_CACHE is not None:
        return _CIVIL_DATA_CACHE
    if not CIVIL_DATA_FILE.exists():
        _CIVIL_DATA_CACHE = {"paper_count": 0, "question_count": 0, "papers": []}
        return _CIVIL_DATA_CACHE
    with CIVIL_DATA_FILE.open("r", encoding="utf-8") as handle:
        _CIVIL_DATA_CACHE = json.load(handle)
    return _CIVIL_DATA_CACHE


def load_gpsc_data() -> dict:
    global _GPSC_DATA_CACHE
    if _GPSC_DATA_CACHE is not None:
        return _GPSC_DATA_CACHE
    if not GPSC_DATA_FILE.exists():
        _GPSC_DATA_CACHE = {"paper_count": 0, "question_count": 0, "papers": []}
        return _GPSC_DATA_CACHE
    with GPSC_DATA_FILE.open("r", encoding="utf-8") as handle:
        _GPSC_DATA_CACHE = json.load(handle)
    return _GPSC_DATA_CACHE


def load_gpsc_civil_data() -> dict:
    global _GPSC_CIVIL_DATA_CACHE
    if _GPSC_CIVIL_DATA_CACHE is not None:
        return _GPSC_CIVIL_DATA_CACHE
    if not GPSC_CIVIL_DATA_FILE.exists():
        _GPSC_CIVIL_DATA_CACHE = {"paper_count": 0, "question_count": 0, "papers": []}
        return _GPSC_CIVIL_DATA_CACHE
    with GPSC_CIVIL_DATA_FILE.open("r", encoding="utf-8") as handle:
        _GPSC_CIVIL_DATA_CACHE = json.load(handle)
    return _GPSC_CIVIL_DATA_CACHE


def _save_data(data: dict, series: str = "cce") -> None:
    """Persist updated papers JSON atomically and refresh in-memory cache."""
    global _DATA_CACHE, _CIVIL_DATA_CACHE, _GPSC_DATA_CACHE, _GPSC_CIVIL_DATA_CACHE
    papers = data.get("papers", [])
    for paper in papers:
        paper["question_count"] = len(paper.get("questions", []))
    data["paper_count"] = len(papers)
    data["question_count"] = sum(p["question_count"] for p in papers)

    target_file = (
        CIVIL_DATA_FILE
        if series == "civil"
        else GPSC_DATA_FILE
        if series == "gpsc"
        else GPSC_CIVIL_DATA_FILE
        if series == "gpsc_civil"
        else DATA_FILE
    )
    tmp_path = target_file.with_suffix(".json.tmp")
    try:
        with tmp_path.open("w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))
        tmp_path.replace(target_file)
    except OSError:
        abort(
            make_response(
                jsonify({
                    "error": "Question data files are read-only on this deployment. Update JSON in Git and redeploy."
                }),
                503,
            )
        )
    if series == "civil":
        _CIVIL_DATA_CACHE = data
    elif series == "gpsc":
        _GPSC_DATA_CACHE = data
    elif series == "gpsc_civil":
        _GPSC_CIVIL_DATA_CACHE = data
    else:
        _DATA_CACHE = data


def get_paper(paper_id: int) -> dict | None:
    for loader in (load_data, load_civil_data, load_gpsc_data, load_gpsc_civil_data):
        data = loader()
        for paper in data.get("papers", []):
            if paper.get("id") == paper_id:
                return paper
    return None


def _find_paper_and_dataset(paper_id: int) -> tuple[dict | None, dict | None, str]:
    for series_key, loader in (
        ("cce", load_data),
        ("civil", load_civil_data),
        ("gpsc", load_gpsc_data),
        ("gpsc_civil", load_gpsc_civil_data),
    ):
        data = loader()
        for paper in data.get("papers", []):
            if paper.get("id") == paper_id:
                return paper, data, series_key
    return None, None, "cce"


def _paper_shift_info(paper: dict) -> dict:
    if paper.get("series") in ("civil", "gpsc", "gpsc_civil"):
        series = paper.get("series")
        display_num = int(paper.get("display_num") or 1)
        if series == "gpsc":
            return {
                "display_num": display_num,
                "display_title": paper.get("title") or f"GPSC Test Series — Paper {display_num}",
                "avg_marks": 0.0,
                "bg_color": "#ccfbf1",
                "text_color": "#115e59",
                "series": series,
                "series_url": "/gpsc-test-series",
                "series_label": "GPSC TEST SERIES",
            }
        is_gpsc = series == "gpsc_civil"
        return {
            "display_num": display_num,
            "display_title": paper.get("title") or (
                f"GPSC Civil Engineering Test — Paper {display_num}"
                if is_gpsc
                else f"Civil Engineering Test — Paper {display_num}"
            ),
            "avg_marks": 0.0,
            "bg_color": "#ede9fe" if is_gpsc else "#dbeafe",
            "text_color": "#4c1d95" if is_gpsc else "#1e3a8a",
            "series": series,
            "series_url": "/gpsc-civil-engineering-test" if is_gpsc else "/civil-engineering-test",
            "series_label": "GPSC CIVIL ENGINEERING TEST" if is_gpsc else "GSSSB CIVIL ENGINEERING TEST",
        }
    meta = SHIFT_META.get((paper["date"], paper["time"]))
    display_num = meta["display_num"] if meta else paper["id"]
    avg_marks = meta["avg_marks"] if meta else 70.0
    bg_color, text_color = _shift_colors(avg_marks)
    return {
        "display_num": display_num,
        "display_title": f"CCE 2026 — Paper {display_num}",
        "avg_marks": avg_marks,
        "bg_color": bg_color,
        "text_color": text_color,
        "series": "cce",
        "series_url": "/cce-test-series",
        "series_label": "CCE TEST SERIES",
    }


def _build_paper_summaries(data: dict) -> list[dict]:
    """Return lightweight metadata dictionaries sorted Easy to Hard."""
    summaries = []
    for paper in data["papers"]:
        info = _paper_shift_info(paper)
        summaries.append({
            "id": paper["id"],
            "display_num": info["display_num"],
            "title": info["display_title"],
            "date": paper["date"],
            "time": paper["time"],
            "question_count": paper["question_count"],
            "duration_minutes": paper["duration_minutes"],
            "avg_marks": info["avg_marks"],
            "bg_color": info["bg_color"],
            "text_color": info["text_color"],
            "series": info["series"],
        })
    summaries.sort(key=lambda item: item["display_num"])
    return summaries


def _safe_next_url(raw_next: str | None) -> str:
    if not raw_next:
        return url_for("home")
    parsed = urlparse(raw_next)
    if parsed.scheme or parsed.netloc or not raw_next.startswith("/"):
        return url_for("home")
    return raw_next


@app.before_request
def load_logged_in_user() -> None:
    if request.path.startswith("/static/") or request.path == "/health":
        g.current_user = None
        return
    user_id = session.get("user_id")
    if user_id is None:
        if (
            not _DB_INITIALIZED
            and request.path.startswith(("/login", "/register", "/auth/", "/admin", "/api/"))
            and request.path != "/api/vortex-stats"
        ):
            _ensure_db_initialized()
        g.current_user = None
        return
    _ensure_db_initialized()
    try:
        user = db.get_user_by_id(int(user_id))
    except (db.DatabaseError, db.PyMongoError) as exc:
        logger.warning("load_user_db_failed: %s", exc)
        g.current_user = None
        return
    if user is None:
        session.clear()
        g.current_user = None
    else:
        g.current_user = user


@app.context_processor
def inject_user() -> dict:
    return {
        "current_user": getattr(g, "current_user", None),
        "app_version": f"v {APP_VERSION}",
        "csrf_token": _get_csrf_token(),
    }


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.current_user is None:
            if request.path.startswith("/api/"):
                return jsonify({"error": "Authentication required"}), 401
            return redirect(url_for("login_page", next=request.full_path.rstrip("?")))
        return view(*args, **kwargs)
    return wrapped


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.current_user is None:
            if request.path.startswith("/api/"):
                return jsonify({"error": "Authentication required"}), 401
            return redirect(url_for("login_page", next=request.full_path.rstrip("?")))
        if g.current_user["role"] != "admin":
            if request.path.startswith("/api/"):
                return jsonify({"error": "Admin privileges required"}), 403
            abort(403)
        return view(*args, **kwargs)
    return wrapped


# ---------------------------------------------------------------------------
# Auth & Registration routes
# ---------------------------------------------------------------------------


def _normalize_phone(raw_phone: str) -> str:
    return db.normalize_phone_display(raw_phone)


def _validate_password_strength(password: str) -> str | None:
    if len(password) < 8:
        return "Password must be at least 8 characters long."
    if not any(ch.isalpha() for ch in password) or not any(ch.isdigit() for ch in password):
        return "Password must contain both letters and numbers."
    return None


def _duplicate_warning_message(*, email_exists: bool, phone_exists: bool) -> str:
    if email_exists and phone_exists:
        return "Warning: This email address and mobile number are already registered. Please sign in instead."
    if email_exists:
        return "Warning: This email address is already registered. Please sign in instead."
    if phone_exists:
        return "Warning: This mobile number is already registered. Please sign in instead."
    return "Warning: An account with these details already exists. Please sign in instead."


def _evaluate_submission(paper: dict, raw_answers: dict, raw_marked: list) -> tuple[dict, dict, list]:
    """Grade answers against paper key and return (normalized_answers, normalized_marked, result_data)."""
    if not isinstance(raw_answers, dict):
        raw_answers = {}
    if not isinstance(raw_marked, list):
        raw_marked = []

    correct = 0
    wrong = 0
    unanswered = 0
    review = []
    normalized_answers: dict[str, int] = {}

    for q in paper["questions"]:
        q_num = q["number"]
        selected = raw_answers.get(str(q_num), raw_answers.get(q_num))
        try:
            selected = int(selected) if selected not in (None, "", 0, "0") else None
        except (TypeError, ValueError):
            selected = None
        if selected not in (1, 2, 3, 4):
            selected = None
        else:
            normalized_answers[str(q_num)] = selected

        key = q["correct_option"]
        is_correct = selected == key if selected is not None else False
        if selected is None:
            unanswered += 1
        elif is_correct:
            correct += 1
        else:
            wrong += 1

        review.append({
            "number": q_num,
            "selected": selected,
            "correct_option": key,
            "is_correct": is_correct,
        })

    raw_score = round(correct * MARKS_PER_CORRECT + wrong * MARKS_PER_WRONG, 2)
    score = int(raw_score) if raw_score == int(raw_score) else raw_score
    max_score = paper["question_count"] * MARKS_PER_CORRECT
    result_data = {
        "correct": correct,
        "wrong": wrong,
        "unanswered": unanswered,
        "attempted": correct + wrong,
        "total": paper["question_count"],
        "score": score,
        "max_score": max_score,
        "percentage": round((correct / paper["question_count"]) * 100, 2) if paper["question_count"] else 0,
        "review": review,
    }
    return normalized_answers, raw_marked, result_data


def _finalize_pending_submission(user_id: int) -> int | None:
    """Persist any pending guest submission stored in session under the logged-in user."""
    pending = session.pop("pending_submission", None)
    if not isinstance(pending, dict):
        return None
    try:
        paper_id = int(pending.get("paper_id"))
    except (TypeError, ValueError):
        return None
    paper = get_paper(paper_id)
    if paper is None:
        return None
    existing = db.get_attempt(user_id, paper_id)
    if existing and existing["submitted"] and existing["result"]:
        return paper_id
    norm_answers, norm_marked, result_data = _evaluate_submission(
        paper,
        pending.get("answers", {}),
        pending.get("marked", []),
    )
    db.save_attempt_submission(user_id, paper_id, norm_answers, norm_marked, result_data)
    return paper_id


def _render_login_view(
    *,
    error: str | None = None,
    info_message: str | None = None,
    identifier: str = "",
    next_url: str = "",
    from_submit: bool = False,
):
    return render_template(
        "login.html",
        error=error,
        info_message=info_message,
        identifier=identifier,
        next_url=next_url,
        from_submit=from_submit,
    )


def _render_register_view(
    *,
    error: str | None = None,
    warning: str | None = None,
    form_data: dict | None = None,
    next_url: str = "",
    from_submit: bool = False,
):
    return render_template(
        "register.html",
        error=error,
        warning=warning,
        form_data=form_data or {"full_name": "", "email": "", "phone": ""},
        next_url=next_url,
        from_submit=from_submit,
    )


def _establish_user_session(user: dict) -> None:
    pending = session.pop("pending_submission", None)
    session.clear()
    session["user_id"] = user["id"]
    session["role"] = user["role"]
    _get_csrf_token()
    if pending is not None:
        session["pending_submission"] = pending
        _finalize_pending_submission(user["id"])


def _handle_registration(*, require_confirm: bool) -> tuple[Any, int] | Any:
    next_url = request.args.get("next") or request.form.get("next") or ""
    from_submit = (
        request.args.get("from_submit") == "1"
        or request.form.get("from_submit") == "1"
        or bool(session.get("pending_submission"))
    )

    if g.current_user is not None:
        _finalize_pending_submission(g.current_user["id"])
        return redirect(_safe_next_url(next_url))

    if request.method == "GET":
        return _render_register_view(next_url=next_url, from_submit=from_submit)

    if not _verify_csrf():
        return _render_register_view(
            error="Session expired or invalid form token. Please reload and try again.",
            next_url=next_url,
            from_submit=from_submit,
        ), 400

    full_name = (request.form.get("full_name") or "").strip()
    raw_email = (request.form.get("email") or "").strip()
    email = db.normalize_email(raw_email)
    raw_phone = (request.form.get("phone") or "").strip()
    phone = _normalize_phone(raw_phone)
    password = request.form.get("password") or ""
    confirm = request.form.get("confirm_password")
    form_data = {
        "full_name": full_name,
        "email": raw_email,
        "phone": raw_phone,
    }

    pw_error = _validate_password_strength(password)
    if len(full_name) < 2:
        error = "Please enter your full name (minimum 2 characters)."
    elif not email:
        error = "Please enter a valid email address."
    elif not phone or not db.canonical_phone(phone):
        error = "Please enter a valid 10-digit mobile number."
    elif pw_error:
        error = pw_error
    elif (require_confirm or confirm is not None) and password != (confirm or ""):
        error = "Passwords do not match."
    else:
        error = None

    if error:
        return _render_register_view(
            error=error,
            form_data=form_data,
            next_url=next_url,
            from_submit=from_submit,
        ), 400

    dups = db.find_duplicate_fields(email, phone)
    if dups["email"] or dups["phone"]:
        return _render_register_view(
            warning=_duplicate_warning_message(
                email_exists=dups["email"],
                phone_exists=dups["phone"],
            ),
            form_data=form_data,
            next_url=next_url,
            from_submit=from_submit,
        ), 409

    try:
        # Registration always assigns the standard "user" role; client role fields are ignored.
        user = db.create_user(
            full_name=full_name,
            email=email,
            password=password,
            phone=phone,
            role="user",
        )
    except db.DuplicateUserError as exc:
        return _render_register_view(
            warning=_duplicate_warning_message(
                email_exists=exc.email_exists,
                phone_exists=exc.phone_exists,
            ),
            form_data=form_data,
            next_url=next_url,
            from_submit=from_submit,
        ), 409

    _establish_user_session(user)
    return redirect(_safe_next_url(next_url))


@app.route("/login", methods=["GET", "POST"])
def login_page():
    next_url = request.args.get("next") or request.form.get("next") or ""
    from_submit = (
        request.args.get("from_submit") == "1"
        or request.form.get("from_submit") == "1"
        or bool(session.get("pending_submission"))
    )

    if g.current_user is not None:
        _finalize_pending_submission(g.current_user["id"])
        return redirect(_safe_next_url(next_url))

    if request.method == "POST":
        identifier = (request.form.get("identifier") or "").strip()
        password = request.form.get("password") or ""
        if not _verify_csrf():
            return _render_login_view(
                error="Session expired or invalid form token. Please reload and try again.",
                identifier=identifier,
                next_url=next_url,
                from_submit=from_submit,
            ), 400

        if _is_login_throttled(identifier):
            return _render_login_view(
                error="Too many failed login attempts. Please wait a few minutes and try again.",
                identifier=identifier,
                next_url=next_url,
                from_submit=from_submit,
            ), 429

        user = db.authenticate_user(identifier, password)
        if user is None:
            _record_login_failure(identifier)
            return _render_login_view(
                error="Invalid email / mobile number or password.",
                identifier=identifier,
                next_url=next_url,
                from_submit=from_submit,
            ), 401

        _clear_login_failures(identifier)
        _establish_user_session(user)
        return redirect(_safe_next_url(next_url))

    return _render_login_view(
        next_url=next_url,
        from_submit=from_submit,
    )


@app.post("/auth/signup")
def quick_signup():
    return _handle_registration(require_confirm=False)


@app.route("/register", methods=["GET", "POST"])
def register_page():
    return _handle_registration(require_confirm=True)


@app.route("/logout", methods=["GET", "POST"])
def logout():
    session.clear()
    return redirect(url_for("home"))


# ---------------------------------------------------------------------------
# Portal & Exam routes
# ---------------------------------------------------------------------------

@app.get("/")
def home():
    data = load_data()
    gpsc_data = load_gpsc_data()
    civil_data = load_civil_data()
    gpsc_civil_data = load_gpsc_civil_data()
    papers = _build_paper_summaries(data)
    gpsc_papers = _build_paper_summaries(gpsc_data)
    civil_papers = _build_paper_summaries(civil_data)
    gpsc_civil_papers = _build_paper_summaries(gpsc_civil_data)
    attempted_ids = db.get_user_attempted_paper_ids(g.current_user["id"]) if g.current_user else []
    return render_template(
        "index.html",
        papers=papers,
        gpsc_papers=gpsc_papers,
        civil_papers=civil_papers,
        gpsc_civil_papers=gpsc_civil_papers,
        paper_count=data["paper_count"],
        gpsc_paper_count=gpsc_data["paper_count"],
        civil_paper_count=civil_data["paper_count"],
        gpsc_civil_paper_count=gpsc_civil_data["paper_count"],
        civil_question_count=civil_data["question_count"],
        question_count=data["question_count"],
        sections=data["papers"][0]["sections"] if papers else [],
        marks_correct=MARKS_PER_CORRECT,
        marks_wrong=MARKS_PER_WRONG,
        attempted_ids=attempted_ids,
    )


@app.get("/cce-test-series")
def series_page():
    data = load_data()
    papers = _build_paper_summaries(data)
    attempted_ids = db.get_user_attempted_paper_ids(g.current_user["id"]) if g.current_user else []
    return render_template(
        "series.html",
        papers=papers,
        paper_count=data["paper_count"],
        question_count=data["question_count"],
        sections=data["papers"][0]["sections"] if papers else [],
        marks_correct=MARKS_PER_CORRECT,
        marks_wrong=MARKS_PER_WRONG,
        attempted_ids=attempted_ids,
        series_key="cce",
        page_title="CCE Test Series · The Vortex",
        series_eyebrow="GSSSB · CCE TEST SERIES (EASY TO HARD)",
        series_heading=f"All {data['paper_count']} test papers",
        show_difficulty_legend=True,
    )


@app.get("/civil-engineering-test")
def civil_series_page():
    civil_data = load_civil_data()
    papers = _build_paper_summaries(civil_data)
    attempted_ids = db.get_user_attempted_paper_ids(g.current_user["id"]) if g.current_user else []
    return render_template(
        "series.html",
        papers=papers,
        paper_count=civil_data["paper_count"],
        question_count=civil_data["question_count"],
        sections=civil_data["papers"][0]["sections"] if papers else [],
        marks_correct=MARKS_PER_CORRECT,
        marks_wrong=MARKS_PER_WRONG,
        attempted_ids=attempted_ids,
        series_key="civil",
        page_title="Civil Engineering Test · The Vortex",
        series_eyebrow="GSSSB · CIVIL ENGINEERING TEST (PART-WISE · 210 QUESTIONS · 180 MIN)",
        series_heading="Civil Engineering Test Series",
        show_difficulty_legend=False,
    )


@app.get("/gpsc-test-series")
def gpsc_series_page():
    gpsc_data = load_gpsc_data()
    papers = _build_paper_summaries(gpsc_data)
    attempted_ids = db.get_user_attempted_paper_ids(g.current_user["id"]) if g.current_user else []
    return render_template(
        "series.html",
        papers=papers,
        paper_count=gpsc_data["paper_count"],
        question_count=gpsc_data["question_count"],
        sections=gpsc_data["papers"][0]["sections"] if papers else [],
        marks_correct=MARKS_PER_CORRECT,
        marks_wrong=MARKS_PER_WRONG,
        attempted_ids=attempted_ids,
        series_key="gpsc",
        page_title="GPSC Test Series · The Vortex",
        series_eyebrow="GPSC · GPSC TEST SERIES",
        series_heading="GPSC Test Series",
        show_difficulty_legend=False,
    )


@app.get("/gpsc-civil-engineering-test")
def gpsc_civil_series_page():
    gpsc_data = load_gpsc_civil_data()
    papers = _build_paper_summaries(gpsc_data)
    attempted_ids = db.get_user_attempted_paper_ids(g.current_user["id"]) if g.current_user else []
    return render_template(
        "series.html",
        papers=papers,
        paper_count=gpsc_data["paper_count"],
        question_count=gpsc_data["question_count"],
        sections=gpsc_data["papers"][0]["sections"] if papers else [],
        marks_correct=MARKS_PER_CORRECT,
        marks_wrong=MARKS_PER_WRONG,
        attempted_ids=attempted_ids,
        series_key="gpsc_civil",
        page_title="GPSC Civil Engineering Test · The Vortex",
        series_eyebrow="GPSC · CIVIL ENGINEERING TEST",
        series_heading="GPSC Civil Engineering Test Series",
        show_difficulty_legend=False,
    )


@app.get("/test/<int:paper_id>")
def test_page(paper_id: int):
    paper = get_paper(paper_id)
    if paper is None:
        abort(404)
    if g.current_user is not None:
        _finalize_pending_submission(g.current_user["id"])
    info = _paper_shift_info(paper)
    return render_template(
        "test.html",
        paper=paper,
        display_num=info["display_num"],
        display_title=info["display_title"],
        series_url=info["series_url"],
        series_label=info["series_label"],
        marks_correct=MARKS_PER_CORRECT,
        marks_wrong=MARKS_PER_WRONG,
    )


@app.get("/api/vortex-stats")
def vortex_stats_api():
    """Return user performance stats and portal mock availability for the Vortex widget."""
    total_available = (
        len(load_data().get("papers", []))
        + len(load_gpsc_data().get("papers", []))
        + len(load_civil_data().get("papers", []))
        + len(load_gpsc_civil_data().get("papers", []))
    )
    if g.current_user is None:
        return jsonify({
            "logged_in": False,
            "tests_attended": 0,
            "tests_submitted": 0,
            "total_available_tests": total_available,
            "overall_accuracy": 0.0,
            "overall_avg_percentage": 0.0,
            "best_percentage": 0.0,
            "total_correct": 0,
            "total_wrong": 0,
            "total_attempted_questions": 0,
            "free_mock_days": "Unlimited (Free)",
            "days_active": 0,
        })

    stats = db.get_user_vortex_stats(g.current_user["id"])
    return jsonify({
        "logged_in": True,
        "full_name": g.current_user["full_name"],
        "email": g.current_user["email"],
        "total_available_tests": total_available,
        "free_mock_days": "Unlimited (Free)",
        **stats,
    })


@app.get("/api/paper/<int:paper_id>")
def paper_api(paper_id: int):
    """Send question content to the browser without the answer key, plus user attempt state."""
    paper = get_paper(paper_id)
    if paper is None:
        return jsonify({"error": "Paper not found"}), 404

    info = _paper_shift_info(paper)
    questions = [
        {
            "number": q["number"],
            "section": q["section"],
            "text": q["text"],
            "text_en": q.get("text_en"),
            "text_gu": q.get("text_gu"),
            "options": q["options"],
            "stem_images": q.get("stem_images", []),
        }
        for q in paper["questions"]
    ]
    attempt = db.get_attempt(g.current_user["id"], paper_id) if g.current_user else None

    return jsonify({
        "id": paper["id"],
        "display_num": info["display_num"],
        "title": info["display_title"],
        "date": paper["date"],
        "time": paper["time"],
        "duration_minutes": paper["duration_minutes"],
        "question_count": paper["question_count"],
        "sections": paper["sections"],
        "bilingual": bool(paper.get("bilingual")),
        "questions": questions,
        "attempt": attempt,
    })


@app.post("/api/attempt/start/<int:paper_id>")
def start_attempt_api(paper_id: int):
    paper = get_paper(paper_id)
    if paper is None:
        return jsonify({"error": "Paper not found"}), 404
    if g.current_user is not None:
        db.mark_attempt_started(g.current_user["id"], paper_id)
    return jsonify({"status": "started"})


@app.post("/api/pending-submit/<int:paper_id>")
def pending_submit_api(paper_id: int):
    """Store guest test answers in session and require login before revealing results."""
    paper = get_paper(paper_id)
    if paper is None:
        return jsonify({"error": "Paper not found"}), 404
    payload = request.get_json(silent=True) or {}
    raw_answers = payload.get("answers", {})
    raw_marked = payload.get("marked", [])
    if not isinstance(raw_answers, dict):
        raw_answers = {}
    if not isinstance(raw_marked, list):
        raw_marked = []
    session["pending_submission"] = {
        "paper_id": paper_id,
        "answers": raw_answers,
        "marked": raw_marked,
    }
    return jsonify({
        "status": "login_required",
        "redirect": url_for(
            "login_page",
            next=url_for("test_page", paper_id=paper_id),
            from_submit=1,
        ),
    })


@app.post("/api/submit/<int:paper_id>")
@login_required
def submit_api(paper_id: int):
    paper = get_paper(paper_id)
    if paper is None:
        return jsonify({"error": "Paper not found"}), 404

    existing = db.get_attempt(g.current_user["id"], paper_id)
    if existing and existing["submitted"] and existing["result"]:
        return jsonify(existing["result"])

    payload = request.get_json(silent=True) or {}
    raw_answers = payload.get("answers", {})
    raw_marked = payload.get("marked", [])
    if not isinstance(raw_answers, dict):
        return jsonify({"error": "Answers must be an object"}), 400
    if not isinstance(raw_marked, list):
        raw_marked = []

    norm_answers, norm_marked, result_data = _evaluate_submission(
        paper, raw_answers, raw_marked
    )
    db.save_attempt_submission(
        g.current_user["id"], paper_id, norm_answers, norm_marked, result_data
    )
    return jsonify(result_data)


@app.post("/api/report")
@login_required
def report_api():
    """Persist a user-submitted question or answer key mistake report in SQLite."""
    payload = request.get_json(silent=True) or {}
    try:
        paper_id = int(payload.get("paper_id"))
        question_number = int(payload.get("question_number"))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid paper or question number"}), 400

    paper = get_paper(paper_id)
    if paper is None:
        return jsonify({"error": "Paper not found"}), 404

    issue_type = str(payload.get("issue_type") or "Question / Answer mistake").strip()[:120]
    note = str(payload.get("note") or "").strip()[:1000]
    info = _paper_shift_info(paper)

    db.create_report(
        user_id=g.current_user["id"],
        reporter_name=g.current_user["full_name"],
        paper_id=paper_id,
        display_num=info["display_num"],
        paper_title=info["display_title"],
        question_number=question_number,
        issue_type=issue_type,
        note=note,
    )
    return jsonify({"status": "saved"})


# ---------------------------------------------------------------------------
# Admin panel & CRUD APIs
# ---------------------------------------------------------------------------

@app.get("/admin")
@admin_required
def admin_page():
    papers = (
        _build_paper_summaries(load_data())
        + _build_paper_summaries(load_gpsc_data())
        + _build_paper_summaries(load_civil_data())
        + _build_paper_summaries(load_gpsc_civil_data())
    )
    return render_template("admin.html", papers=papers)


@app.get("/api/admin/papers")
@admin_required
def admin_list_papers():
    papers = (
        _build_paper_summaries(load_data())
        + _build_paper_summaries(load_gpsc_data())
        + _build_paper_summaries(load_civil_data())
        + _build_paper_summaries(load_gpsc_civil_data())
    )
    return jsonify({"papers": papers})


@app.put("/api/admin/papers/<int:paper_id>")
@admin_required
def admin_update_paper(paper_id: int):
    paper, data, series_key = _find_paper_and_dataset(paper_id)
    if paper is None or data is None:
        return jsonify({"error": "Paper not found"}), 404

    payload = request.get_json(silent=True) or {}
    date = str(payload.get("date") or paper["date"]).strip()
    time_val = str(payload.get("time") or paper["time"]).strip()
    try:
        duration = int(payload.get("duration_minutes") or paper["duration_minutes"])
    except (TypeError, ValueError):
        return jsonify({"error": "Duration must be a number"}), 400
    if duration < 1 or duration > 600:
        return jsonify({"error": "Duration must be between 1 and 600 minutes"}), 400

    paper["date"] = date
    paper["time"] = time_val
    paper["duration_minutes"] = duration
    _save_data(data, series=series_key)
    return jsonify({"status": "updated"})


@app.delete("/api/admin/papers/<int:paper_id>")
@admin_required
def admin_delete_paper(paper_id: int):
    paper, data, series_key = _find_paper_and_dataset(paper_id)
    if paper is None or data is None:
        return jsonify({"error": "Paper not found"}), 404
    data["papers"] = [p for p in data["papers"] if p["id"] != paper_id]
    _save_data(data, series=series_key)
    return jsonify({"status": "deleted"})


@app.get("/api/admin/papers/<int:paper_id>/questions")
@admin_required
def admin_list_questions(paper_id: int):
    paper = get_paper(paper_id)
    if paper is None:
        return jsonify({"error": "Paper not found"}), 404
    return jsonify({
        "paper_id": paper["id"],
        "sections": paper["sections"],
        "questions": paper["questions"],
    })


def _parse_question_payload(payload: dict, default_sections: list[str]) -> tuple[dict | None, str | None]:
    section = str(payload.get("section") or (default_sections[0] if default_sections else "General")).strip()
    text = str(payload.get("text") or "").strip()
    if not text:
        return None, "Question text is required."
    raw_options = payload.get("options")
    if not isinstance(raw_options, list) or len(raw_options) != 4:
        return None, "Exactly 4 options are required."
    options = []
    for idx, opt in enumerate(raw_options, start=1):
        opt_text = str(opt.get("text") if isinstance(opt, dict) else opt or "").strip()
        existing_images = opt.get("images", []) if isinstance(opt, dict) else []
        options.append({"id": idx, "text": opt_text, "images": existing_images})
    try:
        correct_opt = int(payload.get("correct_option"))
    except (TypeError, ValueError):
        correct_opt = 0
    if correct_opt not in (1, 2, 3, 4):
        return None, "Correct option must be 1, 2, 3, or 4."
    return {
        "section": section,
        "text": text,
        "options": options,
        "correct_option": correct_opt,
    }, None


@app.post("/api/admin/papers/<int:paper_id>/questions")
@admin_required
def admin_add_question(paper_id: int):
    paper, data, series_key = _find_paper_and_dataset(paper_id)
    if paper is None or data is None:
        return jsonify({"error": "Paper not found"}), 404

    payload = request.get_json(silent=True) or {}
    parsed, err = _parse_question_payload(payload, paper.get("sections", []))
    if err or parsed is None:
        return jsonify({"error": err}), 400

    next_num = max((q["number"] for q in paper["questions"]), default=0) + 1
    new_q = {
        "number": next_num,
        "section": parsed["section"],
        "text": parsed["text"],
        "options": parsed["options"],
        "correct_option": parsed["correct_option"],
        "stem_images": [],
    }
    paper["questions"].append(new_q)
    if parsed["section"] not in paper["sections"]:
        paper["sections"].append(parsed["section"])
    _save_data(data, series=series_key)
    return jsonify({"status": "created", "question": new_q}), 201


@app.put("/api/admin/papers/<int:paper_id>/questions/<int:q_num>")
@admin_required
def admin_update_question(paper_id: int, q_num: int):
    paper, data, series_key = _find_paper_and_dataset(paper_id)
    if paper is None or data is None:
        return jsonify({"error": "Paper not found"}), 404

    question = next((q for q in paper["questions"] if q["number"] == q_num), None)
    if question is None:
        return jsonify({"error": "Question not found"}), 404

    payload = request.get_json(silent=True) or {}
    parsed, err = _parse_question_payload(payload, paper.get("sections", []))
    if err or parsed is None:
        return jsonify({"error": err}), 400

    question["section"] = parsed["section"]
    question["text"] = parsed["text"]
    for idx, opt in enumerate(parsed["options"]):
        old_images = question["options"][idx].get("images", []) if idx < len(question["options"]) else []
        opt["images"] = old_images
    question["options"] = parsed["options"]
    question["correct_option"] = parsed["correct_option"]
    if parsed["section"] not in paper["sections"]:
        paper["sections"].append(parsed["section"])
    _save_data(data, series=series_key)
    return jsonify({"status": "updated", "question": question})


@app.delete("/api/admin/papers/<int:paper_id>/questions/<int:q_num>")
@admin_required
def admin_delete_question(paper_id: int, q_num: int):
    paper, data, series_key = _find_paper_and_dataset(paper_id)
    if paper is None or data is None:
        return jsonify({"error": "Paper not found"}), 404

    before = len(paper["questions"])
    paper["questions"] = [q for q in paper["questions"] if q["number"] != q_num]
    if len(paper["questions"]) == before:
        return jsonify({"error": "Question not found"}), 404
    _save_data(data, series=series_key)
    return jsonify({"status": "deleted"})


@app.get("/api/admin/users")
@admin_required
def admin_list_users():
    return jsonify({"users": db.list_users()})


@app.post("/api/admin/users")
@admin_required
def admin_create_user():
    payload = request.get_json(silent=True) or {}
    full_name = str(payload.get("full_name") or "").strip()
    email = db.normalize_email(str(payload.get("email") or ""))
    raw_phone = str(payload.get("phone") or "").strip()
    phone = _normalize_phone(raw_phone)
    password = str(payload.get("password") or "")
    role = str(payload.get("role") or "user").strip()

    if len(full_name) < 2 or not email:
        return jsonify({"error": "Valid full name (>=2) and email address required."}), 400
    if not phone or not db.canonical_phone(phone):
        return jsonify({"error": "Valid 10-digit mobile number is required."}), 400
    pw_error = _validate_password_strength(password)
    if pw_error:
        return jsonify({"error": pw_error}), 400
    if role not in db.VALID_ROLES:
        return jsonify({"error": "Role must be user or admin."}), 400

    try:
        user = db.create_user(full_name, email, password, phone=phone, role=role)
    except db.DuplicateUserError as exc:
        return jsonify({"error": str(exc)}), 409
    return jsonify({"user": user}), 201


@app.put("/api/admin/users/<int:user_id>")
@admin_required
def admin_update_user(user_id: int):
    payload = request.get_json(silent=True) or {}
    full_name = str(payload.get("full_name") or "").strip()
    email = db.normalize_email(str(payload.get("email") or ""))
    raw_phone = payload.get("phone")
    if raw_phone is None:
        phone_str = None
    else:
        raw_phone_clean = str(raw_phone).strip()
        if raw_phone_clean:
            phone_str = _normalize_phone(raw_phone_clean)
            if not phone_str or not db.canonical_phone(phone_str):
                return jsonify({"error": "Please enter a valid 10-digit mobile number."}), 400
        else:
            phone_str = ""
    role = str(payload.get("role") or "user").strip()
    new_password = str(payload.get("password") or "").strip() or None

    if len(full_name) < 2 or not email:
        return jsonify({"error": "Valid full name and email address required."}), 400
    if role not in db.VALID_ROLES:
        return jsonify({"error": "Role must be user or admin."}), 400
    if user_id == g.current_user["id"] and role != "admin":
        return jsonify({"error": "You cannot remove your own admin role."}), 400
    if new_password is not None:
        pw_error = _validate_password_strength(new_password)
        if pw_error:
            return jsonify({"error": pw_error}), 400

    try:
        updated = db.update_user(
            user_id, full_name, email, role, new_password, phone=phone_str
        )
    except db.DuplicateUserError as exc:
        return jsonify({"error": str(exc)}), 409
    if updated is None:
        return jsonify({"error": "User not found"}), 404
    return jsonify({"user": updated})


@app.delete("/api/admin/users/<int:user_id>")
@admin_required
def admin_delete_user(user_id: int):
    if user_id == g.current_user["id"]:
        return jsonify({"error": "You cannot delete your own account."}), 400
    if not db.delete_user(user_id):
        return jsonify({"error": "User not found"}), 404
    return jsonify({"status": "deleted"})


@app.get("/api/admin/reports")
@admin_required
def admin_list_reports():
    return jsonify({"reports": db.list_reports()})


@app.patch("/api/admin/reports/<int:report_id>")
@admin_required
def admin_update_report(report_id: int):
    payload = request.get_json(silent=True) or {}
    status = str(payload.get("status") or "").strip()
    if status not in ("open", "resolved"):
        return jsonify({"error": "Invalid status"}), 400
    if not db.update_report_status(report_id, status):
        return jsonify({"error": "Report not found"}), 404
    return jsonify({"status": status})


@app.delete("/api/admin/reports/<int:report_id>")
@admin_required
def admin_delete_report(report_id: int):
    if not db.delete_report(report_id):
        return jsonify({"error": "Report not found"}), 404
    return jsonify({"status": "deleted"})


@app.get("/api/admin/attempts")
@admin_required
def admin_list_attempts():
    all_papers = (
        load_data()["papers"]
        + load_gpsc_data()["papers"]
        + load_civil_data()["papers"]
        + load_gpsc_civil_data()["papers"]
    )
    paper_titles = {p["id"]: _paper_shift_info(p)["display_title"] for p in all_papers}
    attempts = db.list_attempts()
    for a in attempts:
        a["paper_title"] = paper_titles.get(a["paper_id"], f"Paper {a['paper_id']}")
    return jsonify({"attempts": attempts})


@app.delete("/api/admin/attempts/<int:attempt_id>")
@admin_required
def admin_delete_attempt(attempt_id: int):
    if not db.delete_attempt(attempt_id):
        return jsonify({"error": "Attempt not found"}), 404
    return jsonify({"status": "deleted"})


@app.get("/health")
def health():
    db_ok = db.ping_db()
    return jsonify(
        {
            "status": "ok" if db_ok else "degraded",
            "version": APP_VERSION,
            "database": "mongodb",
            "db_connected": db_ok,
        }
    )


if __name__ == "__main__":
    # 0.0.0.0 allows another device, such as a phone, to connect on the same Wi-Fi.
    app.run(host="0.0.0.0", port=5000, debug=False)
