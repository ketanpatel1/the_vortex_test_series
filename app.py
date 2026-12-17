from __future__ import annotations

import gzip
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import tempfile
import time
from datetime import datetime, timezone
from decimal import Decimal
from functools import wraps
from pathlib import Path
from urllib.parse import urlparse
from xml.sax.saxutils import escape as _xml_escape

from flask import (
    Flask,
    Response,
    abort,
    g,
    has_request_context,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.middleware.proxy_fix import ProxyFix

import razorpay

import db
import email_service

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
APP_VERSION = os.environ.get("VORTEX_APP_VERSION", "0.0.1").strip() or "0.0.1"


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
_load_dotenv_file(BASE_DIR.parent / ".env")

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
    if os.environ.get("VORTEX_SKIP_DB_INIT") != "1":
        try:
            return db.get_or_create_secret_key()
        except Exception as exc:
            logger.warning("secret_key_db_fallback: %s", exc)
    return secrets.token_hex(32)


def _lerp_color(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> str:
    t = max(0.0, min(1.0, t))
    r = round(c1[0] + (c2[0] - c1[0]) * t)
    g_val = round(c1[1] + (c2[1] - c1[1]) * t)
    b = round(c1[2] + (c2[2] - c1[2]) * t)
    return f"#{r:02x}{g_val:02x}{b:02x}"


def _shift_colors(avg_marks: float) -> tuple[str, str]:
    """Return (bg_hex, text_hex) smoothly transitioning from very light green to medium orange."""
    stops = [
        (64.13, (251, 146, 60)),
        (67.50, (253, 186, 116)),
        (70.50, (253, 224, 130)),
        (73.50, (217, 249, 157)),
        (74.66, (208, 248, 172)),
        (77.63, (226, 251, 204)),
        (81.17, (235, 252, 220)),
    ]
    for i in range(len(stops) - 1):
        m0, c0 = stops[i]
        m1, c1 = stops[i + 1]
        if avg_marks <= m1:
            t = (avg_marks - m0) / (m1 - m0) if m1 != m0 else 0.0
            return _lerp_color(c0, c1, t), "#14243b"
    return "#ebfcdc", "#14243b"


app = Flask(__name__, static_folder="public/static", static_url_path="/static")
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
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


_COMPRESSIBLE_MIME_TYPES = frozenset(
    {
        "application/json",
        "application/javascript",
        "text/javascript",
        "image/svg+xml",
    }
)


def _is_compressible_mimetype(mimetype: str) -> bool:
    mt = (mimetype or "").split(";")[0].strip().lower()
    return mt.startswith("text/") or mt in _COMPRESSIBLE_MIME_TYPES


@app.after_request
def _apply_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if request.path.startswith("/static/"):
        if request.args.get("v"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        elif not request.path.startswith("/static/images/"):
            response.headers["Cache-Control"] = "public, max-age=3600"
    if (
        not (os.environ.get("VERCEL") or os.environ.get("VERCEL_ENV"))
        and 200 <= response.status_code < 300
        and "Content-Encoding" not in response.headers
        and "gzip" in (request.headers.get("Accept-Encoding") or "").lower()
        and _is_compressible_mimetype(response.mimetype or "")
    ):
        orig_stream = response.response if response.direct_passthrough else None
        response.direct_passthrough = False
        body = response.get_data()
        if orig_stream is not None and hasattr(orig_stream, "close"):
            orig_stream.close()
        if len(body) >= 1024:
            compressed = gzip.compress(body, compresslevel=6)
            if len(compressed) < len(body):
                response.set_data(compressed)
                response.headers["Content-Encoding"] = "gzip"
                response.headers["Content-Length"] = str(len(compressed))
                vary = response.headers.get("Vary", "")
                if "accept-encoding" not in vary.lower():
                    response.headers["Vary"] = (
                        f"{vary}, Accept-Encoding" if vary else "Accept-Encoding"
                    )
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
_CCE_CHAPTER_DATA_CACHE: dict | None = None
_CIVIL_DATA_CACHE: dict | None = None
_GPSC_DATA_CACHE: dict | None = None
_GPSC_CIVIL_DATA_CACHE: dict | None = None
_SERIES_SUMMARIES_CACHE: dict[str, tuple[int, dict]] = {}
_ALL_SUMMARIES_EPOCH: int | None = None
_PAPER_BY_ID_CACHE: dict[int, tuple[int, dict]] = {}


def _clean_paper_questions(paper: dict, series_key: str) -> dict:
    """Apply series-specific question normalization without mutating the source dict."""
    p_copy = dict(paper)
    raw_questions = paper.get("questions") or []
    if series_key == "cce":
        p_copy["questions"] = db.format_questions_list_tables(raw_questions)
    elif series_key == "cce_chapter":
        p_copy["questions"] = db.clean_cce_chapter_questions(raw_questions)
    else:
        p_copy["questions"] = raw_questions
    return p_copy


def load_data() -> dict:
    global _DATA_CACHE
    if _DATA_CACHE is not None:
        return _DATA_CACHE
    data = db.get_series_dataset("cce")
    data["papers"] = [_clean_paper_questions(p, "cce") for p in data.get("papers", [])]
    _DATA_CACHE = data
    return _DATA_CACHE


def load_cce_chapter_data() -> dict:
    global _CCE_CHAPTER_DATA_CACHE
    if _CCE_CHAPTER_DATA_CACHE is not None:
        return _CCE_CHAPTER_DATA_CACHE
    data = db.get_series_dataset("cce_chapter")
    data["papers"] = [
        _clean_paper_questions(p, "cce_chapter") for p in data.get("papers", [])
    ]
    _CCE_CHAPTER_DATA_CACHE = data
    return _CCE_CHAPTER_DATA_CACHE


def load_civil_data() -> dict:
    global _CIVIL_DATA_CACHE
    if _CIVIL_DATA_CACHE is not None:
        return _CIVIL_DATA_CACHE
    _CIVIL_DATA_CACHE = db.get_series_dataset("civil")
    return _CIVIL_DATA_CACHE


def load_gpsc_data() -> dict:
    global _GPSC_DATA_CACHE
    if _GPSC_DATA_CACHE is not None:
        return _GPSC_DATA_CACHE
    _GPSC_DATA_CACHE = db.get_series_dataset("gpsc")
    return _GPSC_DATA_CACHE


def load_gpsc_civil_data() -> dict:
    global _GPSC_CIVIL_DATA_CACHE
    if _GPSC_CIVIL_DATA_CACHE is not None:
        return _GPSC_CIVIL_DATA_CACHE
    _GPSC_CIVIL_DATA_CACHE = db.get_series_dataset("gpsc_civil")
    return _GPSC_CIVIL_DATA_CACHE


def load_all_summaries() -> dict[str, dict]:
    """Return cached metadata summaries (excluding questions) for all test series."""
    global _ALL_SUMMARIES_EPOCH
    epoch = db.get_cache_epoch()
    if _ALL_SUMMARIES_EPOCH == epoch and all(
        s in _SERIES_SUMMARIES_CACHE and _SERIES_SUMMARIES_CACHE[s][0] == epoch
        for s in db.KNOWN_SERIES_KEYS
    ):
        return {s: _SERIES_SUMMARIES_CACHE[s][1] for s in db.KNOWN_SERIES_KEYS}
    summaries = db.get_all_paper_summaries()
    for s, ds in summaries.items():
        _SERIES_SUMMARIES_CACHE[s] = (epoch, ds)
    _ALL_SUMMARIES_EPOCH = epoch
    return summaries


def load_series_summaries(series: str) -> dict:
    """Return cached metadata summary (excluding questions) for a single test series."""
    epoch = db.get_cache_epoch()
    cached = _SERIES_SUMMARIES_CACHE.get(series)
    if cached is not None and cached[0] == epoch:
        return cached[1]
    ds = db.get_series_summaries(series)
    _SERIES_SUMMARIES_CACHE[series] = (epoch, ds)
    return ds


def _invalidate_derived_caches() -> None:
    """Reset summary and per-paper lookup caches after dataset mutations."""
    global _ALL_SUMMARIES_EPOCH
    _ALL_SUMMARIES_EPOCH = None
    _SERIES_SUMMARIES_CACHE.clear()
    _PAPER_BY_ID_CACHE.clear()


def _save_data(data: dict, series: str = "cce") -> None:
    """Persist updated papers dataset to MongoDB and refresh in-memory cache."""
    global _DATA_CACHE, _CCE_CHAPTER_DATA_CACHE, _CIVIL_DATA_CACHE, _GPSC_DATA_CACHE, _GPSC_CIVIL_DATA_CACHE
    db.save_series_dataset(series, data)
    _invalidate_derived_caches()
    if series == "cce_chapter":
        _CCE_CHAPTER_DATA_CACHE = data
    elif series == "civil":
        _CIVIL_DATA_CACHE = data
    elif series == "gpsc":
        _GPSC_DATA_CACHE = data
    elif series == "gpsc_civil":
        _GPSC_CIVIL_DATA_CACHE = data
    else:
        _DATA_CACHE = data


def get_paper(paper_id: int) -> dict | None:
    """Return one normalized paper by ID without downloading full datasets."""
    epoch = db.get_cache_epoch()
    cached = _PAPER_BY_ID_CACHE.get(paper_id)
    if cached is not None and cached[0] == epoch:
        return cached[1]
    for cache_dict in (
        _DATA_CACHE,
        _CCE_CHAPTER_DATA_CACHE,
        _CIVIL_DATA_CACHE,
        _GPSC_DATA_CACHE,
        _GPSC_CIVIL_DATA_CACHE,
    ):
        if cache_dict is not None:
            for paper in cache_dict.get("papers", []):
                if paper.get("id") == paper_id:
                    _PAPER_BY_ID_CACHE[paper_id] = (epoch, paper)
                    return paper
    found = db.get_paper_by_id(paper_id)
    if found is None:
        return None
    raw_paper, series_key = found
    cleaned = _clean_paper_questions(raw_paper, series_key)
    _PAPER_BY_ID_CACHE[paper_id] = (epoch, cleaned)
    return cleaned


def _find_paper_and_dataset(paper_id: int) -> tuple[dict | None, dict | None, str]:
    for series_key, loader in (
        ("cce", load_data),
        ("cce_chapter", load_cce_chapter_data),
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
    if paper.get("series") == "cce_chapter":
        display_num = int(paper.get("display_num") or paper.get("chapter_number") or 1)
        subject_slug = (paper.get("subject_slug") or "").strip().lower()
        subject_label = str(paper.get("subject_label") or "CCE Chapter Test").strip()
        raw_title = paper.get("title") or f"Chapter {display_num}"
        clean_title, title_gu = db.split_cce_chapter_title(
            raw_title,
            explicit_gu=str(paper.get("title_gu") or ""),
            subject_slug=subject_slug,
        )
        return {
            "display_num": display_num,
            "display_title": clean_title,
            "display_title_gu": title_gu,
            "avg_marks": 0.0,
            "bg_color": "#dcfce7",
            "text_color": "#14532d",
            "series": "cce_chapter",
            "series_url": (
                f"/cce-test-series/chapter-test/{subject_slug}"
                if subject_slug
                else "/cce-test-series/chapter-test"
            ),
            "series_label": f"CCE CHAPTER TEST · {subject_label.upper()}",
            "subject_slug": subject_slug,
            "subject_label": subject_label,
        }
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
        "series_url": "/cce-test-series/full-length",
        "series_label": "CCE TEST SERIES",
    }


def _paper_duration_meta(paper: dict) -> dict[str, Any]:
    """Return exact duration_seconds and readable English/Gujarati duration strings."""
    raw_sec = paper.get("duration_seconds")
    if raw_sec is not None and int(raw_sec) > 0:
        total_sec = max(1, int(raw_sec))
    else:
        total_sec = max(1, int(paper.get("duration_minutes") or 120)) * 60
    mins, secs = divmod(total_sec, 60)
    if secs:
        label_en = f"{mins} Min {secs} Sec" if mins else f"{secs} Sec"
        label_gu = f"{mins} મિનિટ {secs} સેકન્ડ" if mins else f"{secs} સેકન્ડ"
        short = f"{mins}m {secs}s" if mins else f"{secs}s"
    else:
        label_en = f"{mins} Minutes" if mins != 1 else "1 Minute"
        label_gu = f"{mins} મિનિટ"
        short = f"{mins} Min"
    return {
        "duration_seconds": total_sec,
        "duration_label_en": label_en,
        "duration_label_gu": label_gu,
        "duration_short": short,
    }


def _build_paper_summaries(data: dict) -> list[dict]:
    """Return lightweight metadata dictionaries sorted Easy to Hard."""
    summaries = []
    for paper in data["papers"]:
        info = _paper_shift_info(paper)
        dur = _paper_duration_meta(paper)
        summaries.append({
            "id": paper["id"],
            "display_num": info["display_num"],
            "title": info["display_title"],
            "title_gu": info.get("display_title_gu", ""),
            "date": paper["date"],
            "time": paper["time"],
            "question_count": paper["question_count"],
            "duration_minutes": paper["duration_minutes"],
            "duration_seconds": dur["duration_seconds"],
            "duration_display": dur["duration_short"],
            "duration_display_gu": dur["duration_label_gu"],
            "avg_marks": info["avg_marks"],
            "bg_color": info["bg_color"],
            "text_color": info["text_color"],
            "series": info["series"],
            "subject_slug": info.get("subject_slug", ""),
            "subject_label": info.get("subject_label", ""),
            "is_pro_paper": _is_hard_paper(paper),
        })
    summaries.sort(key=lambda item: (item.get("subject_slug", ""), item["display_num"], item["id"]))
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
    if request.path.startswith("/static/") or request.path in (
        "/health",
        "/robots.txt",
        "/sitemap.xml",
        "/llms.txt",
    ):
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


def _is_user_pro(user: dict | None) -> bool:
    """Return True if the user has an active Pro Mode plan (within 99 days) or is an admin."""
    return bool(user and (user.get("is_pro") or user.get("role") == "admin"))


def _pro_access_denied_message(user: dict | None, *, default_msg: str) -> str:
    if user and user.get("pro_expired"):
        return f"Your {db.PRO_PLAN_DAYS}-day Pro Mode plan has expired. Renew for ₹99 to access Pro tests."
    return default_msg


def _is_hard_paper(paper: dict) -> bool:
    """Return True if the paper requires Pro Mode (explicit is_pro flag, CCE Chapter Tests, or CCE Hard papers > 20)."""
    if paper.get("is_pro") is not None:
        return bool(paper["is_pro"])
    series = paper.get("series") or "cce"
    if series == "cce_chapter":
        return True
    if series != "cce":
        return False
    info = _paper_shift_info(paper)
    return int(info["display_num"]) > 20


def _paper_lock_default_message(paper: dict) -> str:
    if paper.get("series") == "cce_chapter":
        return "Pro Mode (₹99 · 99 Days) is required to access CCE Chapter Tests."
    return "Pro Mode (₹99 · 99 Days) is required to access Hard papers (Papers 21–40)."


_META_CONTENT_ATTR_RE = re.compile(r'content\s*=\s*["\']([^"\']+)["\']', re.IGNORECASE)
_GOOGLE_VERIFICATION_FILE_RE = re.compile(r"^(google[A-Za-z0-9_-]{8,64})\.html$")
_DEFAULT_GOOGLE_SITE_VERIFICATION = "7v3crGzDFxj4p7InLCXYJ0fzAks5YdYpW9eXAr2XJKI"


def _extract_verification_token(raw_val: str | None) -> str:
    """Normalize a raw token, prefix=token string, or pasted <meta ... content='...'> tag."""
    val = (raw_val or "").strip()
    if not val:
        return ""
    match = _META_CONTENT_ATTR_RE.search(val)
    if match:
        val = match.group(1).strip()
    val = val.strip('"').strip("'")
    if val.lower().startswith("google-site-verification="):
        val = val.split("=", 1)[1].strip()
    return val


def _seo_verification_tokens() -> tuple[str, str, str]:
    """Return (google_meta_token, bing_meta_token, google_verification_filename)."""
    raw_google = os.environ.get("VORTEX_GOOGLE_SITE_VERIFICATION")
    google_token = _extract_verification_token(
        raw_google if raw_google is not None else _DEFAULT_GOOGLE_SITE_VERIFICATION
    )
    bing_token = _extract_verification_token(os.environ.get("VORTEX_BING_SITE_VERIFICATION"))
    raw_file = (os.environ.get("VORTEX_GOOGLE_VERIFICATION_FILE") or "").strip().lstrip("/")
    google_file = raw_file if _GOOGLE_VERIFICATION_FILE_RE.match(raw_file) else ""
    return google_token, bing_token, google_file


def _public_base_url() -> str:
    configured = (os.environ.get("VORTEX_SITE_URL") or "").strip().rstrip("/")
    if configured:
        return configured
    if has_request_context():
        return request.url_root.rstrip("/")
    return ""


@app.context_processor
def inject_user() -> dict:
    user = getattr(g, "current_user", None)
    google_token, bing_token, _ = _seo_verification_tokens()
    base_url = _public_base_url()
    canonical = (
        f"{base_url}{request.path}" if (base_url and has_request_context()) else ""
    )
    og_image_url = (
        f"{base_url}{url_for('static', filename='vortex-logo.jpg')}?v=2"
        if base_url
        else f"{url_for('static', filename='vortex-logo.jpg')}?v=2"
    )
    return {
        "current_user": user,
        "is_pro_user": _is_user_pro(user),
        "pro_plan_days": db.PRO_PLAN_DAYS,
        "app_version": f"v {APP_VERSION}",
        "csrf_token": _get_csrf_token(),
        "seo_google_verification": google_token,
        "seo_bing_verification": bing_token,
        "seo_base_url": base_url,
        "seo_canonical": canonical,
        "seo_og_image_url": og_image_url,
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


def _format_metric_number(value: float) -> int | float:
    """Round a numeric metric to 2 decimals and return an int when exact."""
    rounded = round(float(value), 2)
    return int(rounded) if rounded == int(rounded) else rounded


def _compute_result_metrics(
    score: int | float,
    correct: int,
    attempted: int,
    total_questions: int,
) -> tuple[int | float, int | float]:
    """Compute score percentage after negative marks and attempt accuracy percentage."""
    pct = _format_metric_number((score * 100) / total_questions) if total_questions > 0 else 0
    acc = _format_metric_number((correct * 100) / attempted) if attempted > 0 else 0
    return pct, acc


def _normalize_question_times(
    paper: dict, raw_times: Any
) -> dict[str, int] | None:
    """Sanitize per-question spent seconds keyed by question number."""
    if not isinstance(raw_times, dict):
        return None
    valid_nums = {int(q["number"]) for q in paper.get("questions", [])}
    normalized: dict[str, int] = {}
    for q_num in valid_nums:
        raw_val = raw_times.get(str(q_num), raw_times.get(q_num))
        if raw_val is None or raw_val == "":
            continue
        try:
            sec = int(round(float(raw_val)))
        except (TypeError, ValueError):
            continue
        normalized[str(q_num)] = max(0, min(86400, sec))
    return normalized


def _attach_question_solution(target: dict[str, Any], question: dict[str, Any]) -> None:
    """Copy non-empty question solution text/images onto a post-submission review entry."""
    for key in ("solution", "solution_en", "solution_gu"):
        val = str(question.get(key) or "").strip()
        if val:
            target[key] = val
        else:
            target.pop(key, None)
    sol_imgs = question.get("solution_images")
    if isinstance(sol_imgs, list) and sol_imgs:
        target["solution_images"] = list(sol_imgs)
    else:
        target.pop("solution_images", None)


def _enrich_attempt_result(attempt: dict | None, paper: dict | None = None) -> dict | None:
    """Backfill percentage, accuracy, question-time metrics, and live solutions onto saved attempts."""
    if not attempt or not isinstance(attempt.get("result"), dict):
        return attempt
    res = dict(attempt["result"])
    total_q = int(res.get("total") or 0)
    correct_q = int(res.get("correct") or 0)
    wrong_q = int(res.get("wrong") or 0)
    attempted_q = int(
        res.get("attempted") if res.get("attempted") is not None else (correct_q + wrong_q)
    )
    score_val = float(
        res.get("score") if res.get("score") is not None else (attempt.get("score") or 0)
    )
    pct, acc = _compute_result_metrics(score_val, correct_q, attempted_q, total_q)
    res["attempted"] = attempted_q
    res["percentage"] = pct
    res["accuracy"] = acc

    q_by_num = (
        {str(q.get("number")): q for q in (paper.get("questions") or []) if isinstance(q, dict)}
        if isinstance(paper, dict)
        else {}
    )
    q_times = res.get("question_times")
    if not isinstance(q_times, dict) and isinstance(attempt.get("question_times"), dict) and attempt["question_times"]:
        q_times = attempt["question_times"]
    if isinstance(q_times, dict):
        res["question_times"] = q_times
        if res.get("total_time_seconds") is None:
            res["total_time_seconds"] = sum(
                max(0, int(v)) for v in q_times.values() if isinstance(v, (int, float))
            )

    if isinstance(res.get("review"), list):
        enriched_review = []
        for item in res["review"]:
            if not isinstance(item, dict):
                enriched_review.append(item)
                continue
            q_key = str(item.get("number"))
            item_copy = dict(item)
            if isinstance(q_times, dict) and item_copy.get("time_spent_seconds") is None:
                item_copy["time_spent_seconds"] = max(0, int(q_times.get(q_key, 0) or 0))
            if attempt.get("submitted") and q_key in q_by_num:
                _attach_question_solution(item_copy, q_by_num[q_key])
            enriched_review.append(item_copy)
        res["review"] = enriched_review

    updated = dict(attempt)
    updated["result"] = res
    return updated


def _evaluate_submission(
    paper: dict,
    raw_answers: dict,
    raw_marked: list,
    raw_question_times: dict | None = None,
) -> tuple[dict, dict, list]:
    """Grade answers against paper key and return (normalized_answers, normalized_marked, result_data)."""
    if not isinstance(raw_answers, dict):
        raw_answers = {}
    if not isinstance(raw_marked, list):
        raw_marked = []
    norm_times = _normalize_question_times(paper, raw_question_times)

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

        raw_valid = q.get("correct_options")
        if isinstance(raw_valid, list) and raw_valid:
            valid_keys = [int(k) for k in raw_valid if k in (1, 2, 3, 4)]
        else:
            single_key = q.get("correct_option")
            valid_keys = [int(single_key)] if single_key in (1, 2, 3, 4) else []

        key = valid_keys[0] if valid_keys else None
        is_correct = (
            (selected in valid_keys) if (selected is not None and valid_keys) else False
        )
        if selected is None:
            unanswered += 1
        elif is_correct:
            correct += 1
        elif valid_keys:
            wrong += 1

        review_item: dict[str, Any] = {
            "number": q_num,
            "selected": selected,
            "correct_option": key,
            "correct_options": valid_keys,
            "is_correct": is_correct,
        }
        _attach_question_solution(review_item, q)
        if norm_times is not None:
            review_item["time_spent_seconds"] = norm_times.get(str(q_num), 0)
        review.append(review_item)

    raw_score = round(correct * MARKS_PER_CORRECT + wrong * MARKS_PER_WRONG, 2)
    score = int(raw_score) if raw_score == int(raw_score) else raw_score
    total_questions = paper["question_count"]
    max_score = total_questions * MARKS_PER_CORRECT
    attempted_count = sum(1 for item in review if item["selected"] is not None)
    percentage, accuracy = _compute_result_metrics(score, correct, attempted_count, total_questions)
    result_data: dict[str, Any] = {
        "correct": correct,
        "wrong": wrong,
        "unanswered": unanswered,
        "attempted": attempted_count,
        "total": total_questions,
        "score": score,
        "max_score": max_score,
        "percentage": percentage,
        "accuracy": accuracy,
        "review": review,
    }
    if norm_times is not None:
        result_data["question_times"] = norm_times
        result_data["total_time_seconds"] = sum(norm_times.values())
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
        pending.get("question_times"),
    )
    db.save_attempt_submission(user_id, paper_id, norm_answers, norm_marked, result_data)
    return paper_id


def _verification_failure_message() -> str:
    """Return a clear user/admin-friendly explanation when email dispatch fails."""
    detail = email_service.get_last_email_error()
    if detail:
        return (
            f"Verification email could not be sent right now ({detail}) "
            "Please try Resend again or contact the portal admin."
        )
    return (
        "Verification email could not be sent right now. "
        "Please try Resend again or check server email configuration."
    )


def _send_welcome_email(user: dict, verify_url: str) -> bool:
    """Send a simple HTML welcome & account verification email after registration."""
    email_addr = (user.get("email") or "").strip()
    if not email_addr:
        return False
    portal_url = url_for("home", _external=True)
    current_year = datetime.now(timezone.utc).year
    html_body = render_template(
        "emails/welcome.html",
        full_name=user.get("full_name", "Student"),
        email=email_addr,
        phone=user.get("phone", ""),
        verify_url=verify_url,
        portal_url=portal_url,
        current_year=current_year,
    )
    text_body = (
        f"Welcome to The Vortex Test Series, {user.get('full_name', 'Student')}!\n\n"
        f"Account Email: {email_addr}\n"
        f"Verify your account here (valid for 24 hours): {verify_url}\n\n"
        f"Portal: {portal_url}\n"
    )
    sent = bool(
        email_service.send_html_email(
            to_email=email_addr,
            subject="Welcome to The Vortex · Verify Your Account",
            html_body=html_body,
            text_body=text_body,
        )
    )
    if not sent:
        logger.warning("Email verification dispatch failed for %s (url=%s)", email_addr, verify_url)
    return sent


def _send_password_reset_email(user: dict, reset_url: str) -> bool:
    """Send a secure password reset link email to the user."""
    email_addr = (user.get("email") or "").strip()
    if not email_addr:
        return False
    current_year = datetime.now(timezone.utc).year
    html_body = render_template(
        "emails/password_reset_link.html",
        full_name=user.get("full_name", "Student"),
        email=email_addr,
        reset_url=reset_url,
        current_year=current_year,
    )
    text_body = (
        f"Hello {user.get('full_name', 'Student')},\n\n"
        f"Reset your password for {email_addr} using this secure link (valid for 30 minutes):\n"
        f"{reset_url}\n\n"
        "If you did not request this, you can safely ignore this email.\n"
    )
    sent = bool(
        email_service.send_html_email(
            to_email=email_addr,
            subject="Reset Your Password · The Vortex Test Series",
            html_body=html_body,
            text_body=text_body,
        )
    )
    if not sent:
        logger.warning("Password reset dispatch failed for %s", email_addr)
    return sent


def _send_password_reset_success_email(user: dict) -> None:
    """Send a confirmation email after the user's password is reset."""
    email_addr = (user.get("email") or "").strip()
    if not email_addr:
        return
    login_url = url_for("login_page", _external=True)
    current_year = datetime.now(timezone.utc).year
    html_body = render_template(
        "emails/password_reset_success.html",
        full_name=user.get("full_name", "Student"),
        email=email_addr,
        login_url=login_url,
        current_year=current_year,
    )
    text_body = (
        f"Hello {user.get('full_name', 'Student')},\n\n"
        f"Your password for {email_addr} has been successfully reset.\n"
        f"Sign in here: {login_url}\n"
    )
    email_service.send_html_email(
        to_email=email_addr,
        subject="Password Changed Successfully · The Vortex Test Series",
        html_body=html_body,
        text_body=text_body,
    )


def _render_login_view(
    *,
    error: str | None = None,
    info_message: str | None = None,
    unverified_email: str | None = None,
    identifier: str = "",
    next_url: str = "",
    from_submit: bool = False,
):
    return render_template(
        "login.html",
        error=error,
        info_message=info_message,
        unverified_email=unverified_email,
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
        # Registration always assigns the standard "user" role and requires email verification.
        user = db.create_user(
            full_name=full_name,
            email=email,
            password=password,
            phone=phone,
            role="user",
            is_verified=False,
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

    verify_token = db.create_email_verification_token(user["id"], ttl_hours=24)
    verify_url = url_for("verify_email_page", token=verify_token, _external=True)
    sent = _send_welcome_email(user, verify_url=verify_url)
    return redirect(
        url_for(
            "verify_pending_page",
            email=user["email"],
            send_failed="1" if not sent else None,
        )
    )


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
        if not user.get("is_verified", True):
            return _render_login_view(
                error=(
                    f"Your account is not verified yet. Please check your email "
                    f"({user['email']}) and click the Verify Account link before signing in, "
                    "or use the button below to resend the verification email."
                ),
                unverified_email=user["email"],
                identifier=identifier,
                next_url=next_url,
                from_submit=from_submit,
            ), 403

        _establish_user_session(user)
        return redirect(_safe_next_url(next_url))

    error = None
    info_message = None
    unverified_email = None
    pending_email = (request.args.get("email") or "").strip()
    if request.args.get("reset") == "1":
        info_message = "Your password has been successfully reset. Please sign in with your new password."
    elif request.args.get("verify_pending") == "1":
        info_message = (
            f"Account created! We sent a welcome & verification link to {pending_email}. "
            "Please check your email and verify your account before signing in."
            if pending_email
            else "Account created! Please check your email and verify your account before signing in."
        )
    elif request.args.get("send_failed") == "1":
        error = _verification_failure_message()
        unverified_email = pending_email or None
    elif request.args.get("resent") == "1":
        info_message = (
            f"A new verification link has been sent to {pending_email}."
            if pending_email
            else "A new verification link has been sent to your registered email address."
        )
    elif request.args.get("verified") == "1":
        info_message = "Your email is verified! You can now sign in to your account."
    elif next_url == "/payment":
        info_message = "Please sign in (or create an account) first to continue to the ₹99 Pro Mode payment page."

    return _render_login_view(
        error=error,
        info_message=info_message,
        unverified_email=unverified_email,
        identifier=pending_email,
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


@app.get("/verify-pending")
def verify_pending_page():
    email = (request.args.get("email") or "").strip()
    resent = request.args.get("resent") == "1"
    send_failed = request.args.get("send_failed") == "1"
    email_error = _verification_failure_message() if send_failed else None
    return render_template(
        "verify_pending.html",
        email=email,
        resent=resent,
        send_failed=send_failed,
        email_error=email_error,
    )


@app.get("/verify-email/<token>")
def verify_email_page(token: str):
    user = db.verify_email_token(token)
    if user is None:
        return render_template("verify_email.html", invalid=True), 400
    return render_template("verify_email.html", invalid=False, user=user)


@app.post("/resend-verification")
def resend_verification():
    email = db.normalize_email(request.form.get("email") or "")
    from_pending = request.form.get("from_pending") == "1"
    next_url = request.form.get("next") or ""
    from_submit = request.form.get("from_submit") == "1"
    if not _verify_csrf():
        if from_pending:
            return redirect(url_for("verify_pending_page", email=email))
        return _render_login_view(
            error="Session expired or invalid form token. Please reload and try again.",
            unverified_email=email or None,
            identifier=email,
            next_url=next_url,
            from_submit=from_submit,
        ), 400

    send_failed = False
    if email:
        user = db.get_user_by_email(email)
        if user is not None and not user.get("is_verified", True):
            verify_token = db.create_email_verification_token(user["id"], ttl_hours=24)
            verify_url = url_for("verify_email_page", token=verify_token, _external=True)
            send_failed = not _send_welcome_email(user, verify_url=verify_url)

    if from_pending:
        return redirect(
            url_for(
                "verify_pending_page",
                email=email,
                resent=None if send_failed else "1",
                send_failed="1" if send_failed else None,
            )
        )
    return redirect(
        url_for(
            "login_page",
            email=email or None,
            resent=None if send_failed else "1",
            send_failed="1" if send_failed else None,
            next=next_url or None,
            from_submit="1" if from_submit else None,
        )
    )


@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password_page():
    if g.current_user is not None:
        return redirect(url_for("home"))

    if request.method == "GET":
        return render_template("forgot_password.html", identifier="")

    identifier = (request.form.get("identifier") or "").strip()
    if not _verify_csrf():
        return render_template(
            "forgot_password.html",
            error="Session expired or invalid form token. Please reload and try again.",
            identifier=identifier,
        ), 400

    if not identifier:
        return render_template(
            "forgot_password.html",
            error="Please enter your registered email address or mobile number.",
            identifier=identifier,
        ), 400

    user = db.get_user_by_identifier(identifier)
    if user is not None and user.get("email"):
        raw_token = db.create_password_reset_token(user["id"], ttl_minutes=30)
        reset_url = url_for("reset_password_page", token=raw_token, _external=True)
        _send_password_reset_email(user, reset_url)

    return render_template(
        "forgot_password.html",
        success_message=(
            "If an account exists with that email or mobile number, "
            "we have sent a secure password reset link to your registered email address."
        ),
        identifier="",
    )


@app.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password_page(token: str):
    user = db.get_valid_password_reset_user(token)
    if user is None:
        return render_template("reset_password.html", invalid=True), 400

    if request.method == "GET":
        return render_template("reset_password.html", invalid=False, user=user, token=token)

    if not _verify_csrf():
        return render_template(
            "reset_password.html",
            invalid=False,
            user=user,
            token=token,
            error="Session expired or invalid form token. Please reload and try again.",
        ), 400

    password = request.form.get("password") or ""
    confirm_password = request.form.get("confirm_password") or ""

    pw_error = _validate_password_strength(password)
    if pw_error:
        return render_template(
            "reset_password.html",
            invalid=False,
            user=user,
            token=token,
            error=pw_error,
        ), 400

    if password != confirm_password:
        return render_template(
            "reset_password.html",
            invalid=False,
            user=user,
            token=token,
            error="Passwords do not match. Please enter the same password in both boxes.",
        ), 400

    updated_user = db.consume_password_reset_token(token, password)
    if updated_user is None:
        return render_template("reset_password.html", invalid=True), 400

    _send_password_reset_success_email(updated_user)
    return redirect(url_for("login_page", reset="1"))


# ---------------------------------------------------------------------------
# Portal & Exam routes
# ---------------------------------------------------------------------------

_SERIES_UPDATE_LINKS = {
    "cce": ("GSSSB CCE", "/cce-test-series"),
    "cce_chapter": ("CCE Chapter Test", "/cce-test-series/chapter-test"),
    "gpsc": ("GPSC", "/gpsc-test-series"),
    "civil": ("GSSSB Civil", "/civil-engineering-test"),
    "gpsc_civil": ("GPSC Civil", "/gpsc-civil-engineering-test"),
}


def _enrich_update(upd: dict) -> dict:
    series_key = (upd.get("series") or "").strip().lower()
    label, url = _SERIES_UPDATE_LINKS.get(series_key, ("General Update", ""))
    return {
        **upd,
        "series_label": label,
        "series_url": url,
        "date_display": _format_joined_date(upd.get("created_at", "")),
    }


@app.get("/")
def home():
    all_summaries = load_all_summaries()
    data = all_summaries["cce"]
    chapter_data = all_summaries["cce_chapter"]
    gpsc_data = all_summaries["gpsc"]
    civil_data = all_summaries["civil"]
    gpsc_civil_data = all_summaries["gpsc_civil"]
    papers = _build_paper_summaries(data)
    gpsc_papers = _build_paper_summaries(gpsc_data)
    civil_papers = _build_paper_summaries(civil_data)
    gpsc_civil_papers = _build_paper_summaries(gpsc_civil_data)
    cce_all_paper_ids = list(
        dict.fromkeys(
            [int(p["id"]) for p in papers]
            + [int(p["id"]) for p in chapter_data.get("papers", [])]
        )
    )
    cce_total_paper_count = data["paper_count"] + chapter_data["paper_count"]
    attempted_ids = db.get_user_attempted_paper_ids(g.current_user["id"]) if g.current_user else []
    updates = [_enrich_update(u) for u in db.list_updates(limit=10)]
    hero_quotes = [q["text"] for q in db.list_quotes()]
    homepage_visibility = db.get_homepage_visibility()
    return render_template(
        "index.html",
        papers=papers,
        gpsc_papers=gpsc_papers,
        civil_papers=civil_papers,
        gpsc_civil_papers=gpsc_civil_papers,
        paper_count=data["paper_count"],
        cce_total_paper_count=cce_total_paper_count,
        cce_all_paper_ids=cce_all_paper_ids,
        gpsc_paper_count=gpsc_data["paper_count"],
        civil_paper_count=civil_data["paper_count"],
        gpsc_civil_paper_count=gpsc_civil_data["paper_count"],
        civil_question_count=civil_data["question_count"],
        question_count=data["question_count"],
        sections=data["papers"][0]["sections"] if papers else [],
        marks_correct=MARKS_PER_CORRECT,
        marks_wrong=MARKS_PER_WRONG,
        attempted_ids=attempted_ids,
        updates=updates,
        hero_quotes=hero_quotes,
        homepage_visibility=homepage_visibility,
    )


@app.get("/cce-test-series")
def series_page():
    """Render the CCE Test Series hub with Full Length Test and Chapter Test folders."""
    all_summaries = load_all_summaries()
    data = all_summaries["cce"]
    papers = _build_paper_summaries(data)
    chapter_data = all_summaries["cce_chapter"]
    chapter_papers = _build_paper_summaries(chapter_data)
    chapter_is_pro_locked = (
        any(p["is_pro_paper"] for p in chapter_papers) if chapter_papers else True
    )
    attempted_ids = db.get_user_attempted_paper_ids(g.current_user["id"]) if g.current_user else []
    vortex_paper_ids = [p["id"] for p in (*papers, *chapter_papers)]
    return render_template(
        "cce_hub.html",
        papers=papers,
        paper_count=data["paper_count"],
        chapter_papers=chapter_papers,
        chapter_paper_count=chapter_data["paper_count"],
        chapter_is_pro_locked=chapter_is_pro_locked,
        attempted_ids=attempted_ids,
        series_key="cce",
        vortex_paper_ids=vortex_paper_ids,
        page_title="CCE Test Series · The Vortex",
    )


@app.get("/cce-test-series/full-length")
def cce_full_length_page():
    """Render all CCE Full Length Test papers."""
    data = load_series_summaries("cce")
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
        vortex_series_key="cce_full",
        page_title="CCE Full Length Test (CCE 2026 PYQs) · The Vortex",
        series_eyebrow="GSSSB · CCE FULL LENGTH TEST (CCE 2026 PYQS · EASY TO HARD)",
        series_heading=f"All {data['paper_count']} test papers",
        show_difficulty_legend=True,
        back_url=url_for("series_page"),
        back_label="← Back to CCE Test Series",
    )


CCE_CHAPTER_SUBJECTS: tuple[dict[str, str], ...] = (
    {
        "slug": "reasoning",
        "badge": "CCE 2026 PYQs",
        "title": "REASONING",
        "subtitle": "Chapter-wise Practice",
        "eyebrow": "GSSSB · CCE CHAPTER TEST · REASONING (CCE 2026 PYQS)",
        "label": "Reasoning",
    },
    {
        "slug": "maths",
        "badge": "CCE 2026 PYQs",
        "title": "MATHS",
        "subtitle": "Chapter-wise Practice",
        "eyebrow": "GSSSB · CCE CHAPTER TEST · MATHS (CCE 2026 PYQS)",
        "label": "Maths",
    },
    {
        "slug": "gujarati",
        "badge": "CCE 2026 PYQs",
        "title": "GUJARATI",
        "subtitle": "Chapter-wise Practice",
        "eyebrow": "GSSSB · CCE CHAPTER TEST · GUJARATI (CCE 2026 PYQS)",
        "label": "Gujarati",
    },
    {
        "slug": "english",
        "badge": "CCE 2026 PYQs",
        "title": "ENGLISH",
        "subtitle": "Chapter-wise Practice",
        "eyebrow": "GSSSB · CCE CHAPTER TEST · ENGLISH (CCE 2026 PYQS)",
        "label": "English",
    },
    {
        "slug": "general-knowledge",
        "badge": "CCE 2026 PYQs",
        "title": "GENERAL KNOWLEDGE",
        "subtitle": "Chapter-wise Practice",
        "eyebrow": "GSSSB · CCE CHAPTER TEST · GENERAL KNOWLEDGE (CCE 2026 PYQS)",
        "label": "General Knowledge",
    },
)
CCE_CHAPTER_SUBJECT_MAP: dict[str, dict[str, str]] = {
    item["slug"]: item for item in CCE_CHAPTER_SUBJECTS
}


@app.get("/cce-test-series/chapter-test")
def cce_chapter_test_page():
    """Render the CCE Chapter Test hub containing the 5 subject folders."""
    chapter_data = load_series_summaries("cce_chapter")
    all_chapters = _build_paper_summaries(chapter_data)
    attempted_ids = db.get_user_attempted_paper_ids(g.current_user["id"]) if g.current_user else []

    by_slug: dict[str, list[dict]] = {}
    for ch in all_chapters:
        by_slug.setdefault(ch.get("subject_slug") or "", []).append(ch)

    subjects_view = []
    for subj in CCE_CHAPTER_SUBJECTS:
        subj_papers = by_slug.get(subj["slug"], [])
        subjects_view.append(
            {
                **subj,
                "paper_count": len(subj_papers),
                "paper_ids": [p["id"] for p in subj_papers],
                "is_pro_locked": any(p["is_pro_paper"] for p in subj_papers) if subj_papers else True,
            }
        )

    return render_template(
        "cce_chapter_hub.html",
        subjects=subjects_view,
        papers=all_chapters,
        total_chapter_tests=len(all_chapters),
        attempted_ids=attempted_ids,
        series_key="cce_chapter",
        page_title="CCE Chapter Test (CCE 2026 PYQs) · The Vortex",
    )


@app.get("/cce-test-series/chapter-test/<subject_slug>")
def cce_chapter_subject_page(subject_slug: str):
    """Render an individual CCE Chapter Test subject folder with chapter-wise tests."""
    subj = CCE_CHAPTER_SUBJECT_MAP.get((subject_slug or "").strip().lower())
    if subj is None:
        abort(404)
    label = subj["label"]
    slug = subj["slug"]
    chapter_data = load_series_summaries("cce_chapter")
    raw_subject_papers = [
        p
        for p in chapter_data.get("papers", [])
        if (p.get("subject_slug") or "").strip().lower() == slug
    ]
    papers = _build_paper_summaries({"papers": raw_subject_papers})
    subject_question_count = sum(int(p.get("question_count") or 0) for p in papers)
    attempted_ids = db.get_user_attempted_paper_ids(g.current_user["id"]) if g.current_user else []
    return render_template(
        "series.html",
        papers=papers,
        paper_count=len(papers),
        question_count=subject_question_count,
        sections=[label] if papers else [],
        marks_correct=MARKS_PER_CORRECT,
        marks_wrong=MARKS_PER_WRONG,
        attempted_ids=attempted_ids,
        series_key="cce_chapter",
        vortex_subject=slug,
        vortex_label=f"{label} Chapter Tests",
        page_title=f"{label} · CCE Chapter Test (CCE 2026 PYQs) · The Vortex",
        series_eyebrow=subj["eyebrow"],
        series_heading=f"{label} Chapter Tests",
        show_difficulty_legend=False,
        back_url=url_for("cce_chapter_test_page"),
        back_label="← Back to CCE Chapter Test",
        empty_title=f"{label} chapter tests coming soon",
        empty_message=f"Chapter-wise {label} tests (CCE 2026 PYQs) will be added here soon.",
    )


@app.get("/civil-engineering-test")
def civil_series_page():
    civil_data = load_series_summaries("civil")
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
    gpsc_data = load_series_summaries("gpsc")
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
    gpsc_data = load_series_summaries("gpsc_civil")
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
    if _is_hard_paper(paper) and not _is_user_pro(g.current_user):
        expired_flag = "1" if (g.current_user and g.current_user.get("pro_expired")) else None
        locked_type = "chapter" if paper.get("series") == "cce_chapter" else None
        return redirect(
            url_for(
                "pro_pricing_page",
                locked_paper=paper_id,
                locked_type=locked_type,
                expired=expired_flag,
            )
        )
    if g.current_user is not None:
        _finalize_pending_submission(g.current_user["id"])
    attempt = _enrich_attempt_result(
        db.get_attempt(g.current_user["id"], paper_id) if g.current_user else None,
        paper=paper,
    )
    has_submitted_attempt = bool(
        attempt and attempt.get("submitted") and attempt.get("result")
    )
    has_paused_attempt = bool(
        attempt and attempt.get("started") and attempt.get("paused") and not has_submitted_attempt
    )
    has_started_attempt = bool(
        attempt and attempt.get("started") and not has_submitted_attempt and not has_paused_attempt
    )
    info = _paper_shift_info(paper)
    dur = _paper_duration_meta(paper)
    paper_payload = _build_client_paper_payload(paper, attempt=attempt)
    return render_template(
        "test.html",
        paper=paper,
        display_num=info["display_num"],
        display_title=info["display_title"],
        series_url=info["series_url"],
        series_label=info["series_label"],
        duration_seconds=dur["duration_seconds"],
        duration_label_en=dur["duration_label_en"],
        duration_label_gu=dur["duration_label_gu"],
        marks_correct=MARKS_PER_CORRECT,
        marks_wrong=MARKS_PER_WRONG,
        has_submitted_attempt=has_submitted_attempt,
        has_paused_attempt=has_paused_attempt,
        has_started_attempt=has_started_attempt,
        paper_payload=paper_payload,
    )


def _load_all_cce_papers() -> dict[str, Any]:
    """Return combined CCE Full Length + CCE Chapter Test summaries for the CCE Test Series hub."""
    all_summaries = load_all_summaries()
    return {
        "papers": [
            *all_summaries["cce"].get("papers", []),
            *all_summaries["cce_chapter"].get("papers", []),
        ]
    }


_SERIES_VORTEX_META = {
    "cce": ("GSSSB CCE Test Series", _load_all_cce_papers),
    "cce_full": ("CCE Full Length Test", lambda: load_series_summaries("cce")),
    "cce_chapter": ("CCE Chapter Test", lambda: load_series_summaries("cce_chapter")),
    "gpsc": ("GPSC Test Series", lambda: load_series_summaries("gpsc")),
    "civil": ("GSSSB Civil Engineering Test Series", lambda: load_series_summaries("civil")),
    "gpsc_civil": ("GPSC Civil Engineering Test Series", lambda: load_series_summaries("gpsc_civil")),
}


def _vortex_plan_summary(user: dict | None) -> dict[str, Any]:
    """Return plan validity label, remaining days text, and hint for the Vortex widget."""
    if user is None:
        return {
            "plan_label": "Plan Validity",
            "free_mock_days": "Free Plan",
            "plan_hint": f"Upgrade to Pro ₹99 for {db.PRO_PLAN_DAYS} days",
            "is_pro": False,
            "pro_expired": False,
            "pro_days_remaining": 0,
        }
    if user.get("role") == "admin":
        return {
            "plan_label": "Admin Access",
            "free_mock_days": "Unlimited",
            "plan_hint": "Full access across all papers",
            "is_pro": True,
            "pro_expired": False,
            "pro_days_remaining": None,
        }
    expires_display = _format_joined_date(user.get("pro_expires_at") or "")
    if user.get("is_pro"):
        days_left = int(user.get("pro_days_remaining") or 0)
        days_text = "1 Day Left" if days_left == 1 else f"{days_left} Days Left"
        hint = (
            f"Valid until {expires_display}"
            if expires_display != "—"
            else f"{db.PRO_PLAN_DAYS}-day Pro Mode active"
        )
        return {
            "plan_label": "Pro Plan Validity",
            "free_mock_days": days_text,
            "plan_hint": hint,
            "is_pro": True,
            "pro_expired": False,
            "pro_days_remaining": days_left,
        }
    if user.get("pro_expired"):
        hint = (
            f"Expired {expires_display} · Renew ₹99"
            if expires_display != "—"
            else "Plan expired · Renew Pro ₹99"
        )
        return {
            "plan_label": "Pro Plan Status",
            "free_mock_days": "Expired (0 Days)",
            "plan_hint": hint,
            "is_pro": False,
            "pro_expired": True,
            "pro_days_remaining": 0,
        }
    return {
        "plan_label": "Plan Validity",
        "free_mock_days": "Free Plan",
        "plan_hint": f"Pro ₹99 unlocks all tests for {db.PRO_PLAN_DAYS} days",
        "is_pro": False,
        "pro_expired": False,
        "pro_days_remaining": 0,
    }


@app.get("/api/vortex-stats")
def vortex_stats_api():
    """Return overall or folder/series-specific user performance stats for the Vortex widget."""
    series = (request.args.get("series") or "").strip().lower()
    subject = (request.args.get("subject") or "").strip().lower()
    if series and series in _SERIES_VORTEX_META:
        series_label, loader = _SERIES_VORTEX_META[series]
        scoped_papers = loader().get("papers", [])
        if series == "cce_chapter" and subject:
            subj = CCE_CHAPTER_SUBJECT_MAP.get(subject)
            if subj:
                series_label = f"{subj['label']} Chapter Tests"
                scoped_papers = [
                    p
                    for p in scoped_papers
                    if (p.get("subject_slug") or "").strip().lower() == subject
                ]
            else:
                scoped_papers = []
        else:
            subject = ""
        scoped_paper_ids: list[int] | None = list(dict.fromkeys(int(p["id"]) for p in scoped_papers))
        total_available = len(scoped_paper_ids)
    else:
        series = "all"
        subject = ""
        series_label = "Overall Performance"
        scoped_paper_ids = None
        all_summaries = load_all_summaries()
        total_available = sum(
            int(ds.get("paper_count") or len(ds.get("papers", [])))
            for ds in all_summaries.values()
        )

    plan_info = _vortex_plan_summary(g.current_user)
    if g.current_user is None:
        return jsonify({
            "logged_in": False,
            "series": series,
            "subject": subject,
            "series_label": series_label,
            "tests_attended": 0,
            "tests_submitted": 0,
            "total_available_tests": total_available,
            "overall_accuracy": 0.0,
            "overall_avg_percentage": 0.0,
            "best_percentage": 0.0,
            "total_correct": 0,
            "total_wrong": 0,
            "total_attempted_questions": 0,
            "days_active": 0,
            **plan_info,
        })

    stats = db.get_user_vortex_stats(g.current_user["id"], paper_ids=scoped_paper_ids)
    return jsonify({
        "logged_in": True,
        "series": series,
        "subject": subject,
        "series_label": series_label,
        "full_name": g.current_user["full_name"],
        "email": g.current_user["email"],
        "total_available_tests": total_available,
        **plan_info,
        **stats,
    })


def _build_client_paper_payload(paper: dict, attempt: dict | None = None) -> dict:
    """Build sanitized question payload (without answer keys) plus user attempt state."""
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
    return {
        "id": paper["id"],
        "display_num": info["display_num"],
        "title": info["display_title"],
        "date": paper["date"],
        "time": paper["time"],
        "duration_minutes": paper["duration_minutes"],
        "duration_seconds": paper.get("duration_seconds"),
        "question_count": paper["question_count"],
        "sections": paper["sections"],
        "bilingual": bool(paper.get("bilingual")),
        "questions": questions,
        "attempt": attempt,
    }


@app.get("/api/paper/<int:paper_id>")
def paper_api(paper_id: int):
    """Send question content to the browser without the answer key, plus user attempt state."""
    paper = get_paper(paper_id)
    if paper is None:
        return jsonify({"error": "Paper not found"}), 404
    if _is_hard_paper(paper) and not _is_user_pro(g.current_user):
        return jsonify(
            {
                "error": _pro_access_denied_message(
                    g.current_user,
                    default_msg=_paper_lock_default_message(paper),
                ),
                "upgrade_url": url_for("pro_pricing_page"),
            }
        ), 403

    attempt = _enrich_attempt_result(
        db.get_attempt(g.current_user["id"], paper_id) if g.current_user else None,
        paper=paper,
    )
    return jsonify(_build_client_paper_payload(paper, attempt=attempt))


def _get_accessible_paper_or_json_error(paper_id: int) -> tuple[dict | None, tuple[Any, int] | None]:
    paper = get_paper(paper_id)
    if paper is None:
        return None, (jsonify({"error": "Paper not found"}), 404)
    if _is_hard_paper(paper) and not _is_user_pro(g.current_user):
        return None, (
            jsonify(
                {
                    "error": _pro_access_denied_message(
                        g.current_user,
                        default_msg=_paper_lock_default_message(paper),
                    ),
                    "upgrade_url": url_for("pro_pricing_page"),
                }
            ),
            403,
        )
    return paper, None


@app.post("/api/attempt/start/<int:paper_id>")
def start_attempt_api(paper_id: int):
    paper, err_resp = _get_accessible_paper_or_json_error(paper_id)
    if err_resp is not None:
        return err_resp
    if g.current_user is not None:
        db.mark_attempt_started(g.current_user["id"], paper_id)
    return jsonify({"status": "started"})


@app.post("/api/attempt/pause/<int:paper_id>")
def pause_attempt_api(paper_id: int):
    """Persist an in-progress paused test snapshot (answers, marked, remaining time, current index)."""
    paper, err_resp = _get_accessible_paper_or_json_error(paper_id)
    if err_resp is not None or paper is None:
        return err_resp

    payload = request.get_json(silent=True) or {}
    raw_answers = payload.get("answers", {})
    raw_marked = payload.get("marked", [])
    if not isinstance(raw_answers, dict):
        raw_answers = {}
    if not isinstance(raw_marked, list):
        raw_marked = []
    default_sec = int(paper.get("duration_seconds") or (int(paper.get("duration_minutes") or 120) * 60))
    try:
        remaining_seconds = max(1, min(default_sec or 86400, int(payload.get("remaining_seconds") or default_sec or 1)))
    except (TypeError, ValueError):
        remaining_seconds = max(1, default_sec)
    try:
        current_index = max(0, int(payload.get("current_index") or 0))
    except (TypeError, ValueError):
        current_index = 0

    if g.current_user is not None:
        norm_times = _normalize_question_times(paper, payload.get("question_times"))
        db.save_paused_attempt(
            g.current_user["id"],
            paper_id,
            answers=raw_answers,
            marked=raw_marked,
            remaining_seconds=remaining_seconds,
            current_index=current_index,
            question_times=norm_times,
        )
    return jsonify({"status": "paused", "remaining_seconds": remaining_seconds})


@app.post("/api/attempt/resume/<int:paper_id>")
def resume_attempt_api(paper_id: int):
    """Clear the paused flag when the user resumes an in-progress attempt."""
    _, err_resp = _get_accessible_paper_or_json_error(paper_id)
    if err_resp is not None:
        return err_resp
    if g.current_user is not None:
        db.resume_paused_attempt(g.current_user["id"], paper_id)
    return jsonify({"status": "resumed"})


@app.post("/api/paper/<int:paper_id>/reattempt")
@login_required
def reattempt_paper_api(paper_id: int):
    """Allow Pro users to reset a paper for a 2nd attempt (Free users get 1 attempt)."""
    paper = get_paper(paper_id)
    if paper is None:
        return jsonify({"error": "Paper not found"}), 404
    max_attempts = 2 if _is_user_pro(g.current_user) else 1
    if not db.reset_attempt_for_reattempt(
        g.current_user["id"], paper_id, max_attempts=max_attempts
    ):
        return jsonify(
            {
                "error": _pro_access_denied_message(
                    g.current_user,
                    default_msg="Attempt limit reached. Upgrade to Pro Mode (₹99 · 99 Days) for 2 attempts per paper.",
                ),
                "upgrade_url": url_for("pro_pricing_page"),
            }
        ), 403
    return jsonify({"status": "reset", "max_attempts": max_attempts})


@app.post("/api/pending-submit/<int:paper_id>")
def pending_submit_api(paper_id: int):
    """Store guest test answers in session and require login before revealing results."""
    paper = get_paper(paper_id)
    if paper is None:
        return jsonify({"error": "Paper not found"}), 404
    payload = request.get_json(silent=True) or {}
    raw_answers = payload.get("answers", {})
    raw_marked = payload.get("marked", [])
    raw_q_times = payload.get("question_times")
    if not isinstance(raw_answers, dict):
        raw_answers = {}
    if not isinstance(raw_marked, list):
        raw_marked = []
    norm_q_times = _normalize_question_times(paper, raw_q_times)
    pending_doc: dict[str, Any] = {
        "paper_id": paper_id,
        "answers": raw_answers,
        "marked": raw_marked,
    }
    if norm_q_times is not None:
        pending_doc["question_times"] = norm_q_times
    session["pending_submission"] = pending_doc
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
    if _is_hard_paper(paper) and not _is_user_pro(g.current_user):
        return jsonify(
            {
                "error": _pro_access_denied_message(
                    g.current_user,
                    default_msg=_paper_lock_default_message(paper),
                ),
                "upgrade_url": url_for("pro_pricing_page"),
            }
        ), 403

    existing = _enrich_attempt_result(db.get_attempt(g.current_user["id"], paper_id), paper=paper)
    max_attempts = 2 if _is_user_pro(g.current_user) else 1
    if existing and existing["submitted"] and existing["result"]:
        if existing.get("attempt_count", 1) >= max_attempts:
            return jsonify(existing["result"])
        return jsonify(existing["result"])

    payload = request.get_json(silent=True) or {}
    raw_answers = payload.get("answers", {})
    raw_marked = payload.get("marked", [])
    if not isinstance(raw_answers, dict):
        return jsonify({"error": "Answers must be an object"}), 400
    if not isinstance(raw_marked, list):
        raw_marked = []

    norm_answers, norm_marked, result_data = _evaluate_submission(
        paper, raw_answers, raw_marked, payload.get("question_times")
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

def _all_admin_paper_summaries() -> tuple[list[dict], list[str]]:
    all_summaries = load_all_summaries()
    papers: list[dict] = []
    for ds in all_summaries.values():
        papers.extend(_build_paper_summaries(ds))
    for p in papers:
        p["series"] = (p.get("series") or "cce").strip().lower()
    papers.sort(
        key=lambda p: (
            0 if p["series"] == "cce" else 1,
            p["series"],
            p.get("subject_slug", ""),
            p["display_num"],
            p["id"],
        )
    )
    categories = sorted(
        {p["series"] for p in papers if p["series"]},
        key=lambda c: (0 if c == "cce" else 1, c),
    )
    return papers, categories


def _get_sync_data_dir() -> Path:
    configured = app.config.get("VORTEX_SYNC_DATA_DIR") or os.environ.get("VORTEX_SYNC_DATA_DIR")
    if configured:
        return Path(configured)
    return BASE_DIR / "data"


def _clear_all_paper_caches() -> None:
    """Clear all in-memory test-series paper, summary, and per-paper caches."""
    global _DATA_CACHE, _CCE_CHAPTER_DATA_CACHE, _CIVIL_DATA_CACHE, _GPSC_DATA_CACHE, _GPSC_CIVIL_DATA_CACHE
    _DATA_CACHE = None
    _CCE_CHAPTER_DATA_CACHE = None
    _CIVIL_DATA_CACHE = None
    _GPSC_DATA_CACHE = None
    _GPSC_CIVIL_DATA_CACHE = None
    _invalidate_derived_caches()


@app.get("/admin")
@admin_required
def admin_page():
    papers, categories = _all_admin_paper_summaries()
    raw_paper = request.args.get("paper")
    selected_paper_id = int(raw_paper) if raw_paper and raw_paper.isdigit() else None
    sync_status = db.get_sync_snapshot_status(data_dir=_get_sync_data_dir())
    return render_template(
        "admin.html",
        papers=papers,
        categories=categories,
        chapter_subjects=CCE_CHAPTER_SUBJECTS,
        selected_paper_id=selected_paper_id,
        sync_status=sync_status,
    )


@app.get("/admin/paper/<int:paper_id>")
@admin_required
def admin_paper_detail_page(paper_id: int):
    if get_paper(paper_id) is None:
        abort(404)
    papers, categories = _all_admin_paper_summaries()
    sync_status = db.get_sync_snapshot_status(data_dir=_get_sync_data_dir())
    return render_template(
        "admin.html",
        papers=papers,
        categories=categories,
        chapter_subjects=CCE_CHAPTER_SUBJECTS,
        selected_paper_id=paper_id,
        sync_status=sync_status,
    )


@app.get("/api/admin/sync/status")
@admin_required
def admin_sync_status():
    """Return current DB vs data/ JSON snapshot counts."""
    return jsonify(db.get_sync_snapshot_status(data_dir=_get_sync_data_dir()))


@app.post("/api/admin/sync/export-json")
@admin_required
def admin_export_json_snapshot():
    """Export all papers & images from MongoDB into data/ JSON snapshot files."""
    sync_dir = _get_sync_data_dir()
    actor = str((g.current_user or {}).get("full_name") or (g.current_user or {}).get("email") or "Admin")
    try:
        summary = db.export_papers_and_images_snapshot(data_dir=sync_dir, actor_name=actor)
    except db.ValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    except OSError as exc:
        return jsonify(
            {
                "error": (
                    f"Cannot write snapshot files to {sync_dir} ({exc}). "
                    "Click 'Export DB to JSON' locally, then deploy data/*.json files."
                )
            }
        ), 503
    return jsonify(
        {
            "status": "exported",
            **summary,
            "sync_status": db.get_sync_snapshot_status(data_dir=sync_dir),
        }
    )


@app.post("/api/admin/sync/import-json")
@admin_required
def admin_import_json_snapshot():
    """Idempotently sync papers & images from data/ JSON into MongoDB."""
    sync_dir = _get_sync_data_dir()
    actor = str((g.current_user or {}).get("full_name") or (g.current_user or {}).get("email") or "Admin")
    try:
        summary = db.sync_papers_and_images_from_json(data_dir=sync_dir, actor_name=actor)
    except FileNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except db.ValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    _clear_all_paper_caches()
    return jsonify(
        {
            "status": "synced",
            **summary,
            "sync_status": db.get_sync_snapshot_status(data_dir=sync_dir),
        }
    )


@app.get("/api/admin/papers")
@admin_required
def admin_list_papers():
    papers, _ = _all_admin_paper_summaries()
    return jsonify({"papers": papers})


@app.put("/api/admin/papers/<int:paper_id>")
@admin_required
def admin_update_paper(paper_id: int):
    found = db.get_paper_by_id(paper_id)
    if found is None:
        return jsonify({"error": "Paper not found"}), 404
    paper, _ = found

    payload = request.get_json(silent=True) or {}
    date = str(payload["date"]).strip() if "date" in payload and payload["date"] is not None else str(paper.get("date") or "")
    time_val = str(payload["time"]).strip() if "time" in payload and payload["time"] is not None else str(paper.get("time") or "")

    if payload.get("duration_seconds") is not None:
        try:
            duration_seconds = int(payload["duration_seconds"])
        except (TypeError, ValueError):
            return jsonify({"error": "Duration must be a number"}), 400
        if duration_seconds < 1 or duration_seconds > 36000:
            return jsonify({"error": "Duration must be between 1 second and 600 minutes"}), 400
        duration_minutes = max(1, min(600, round(duration_seconds / 60)))
    else:
        try:
            raw_min = payload.get("duration_minutes")
            duration_minutes = int(raw_min if raw_min is not None else (paper.get("duration_minutes") or 120))
        except (TypeError, ValueError):
            return jsonify({"error": "Duration must be a number"}), 400
        if duration_minutes < 1 or duration_minutes > 600:
            return jsonify({"error": "Duration must be between 1 and 600 minutes"}), 400
        duration_seconds = duration_minutes * 60

    if not db.update_paper_metadata(
        paper_id,
        {
            "date": date,
            "time": time_val,
            "duration_minutes": duration_minutes,
            "duration_seconds": duration_seconds,
        },
    ):
        return jsonify({"error": "Paper not found"}), 404
    _clear_all_paper_caches()
    dur_meta = _paper_duration_meta(
        {"duration_minutes": duration_minutes, "duration_seconds": duration_seconds}
    )
    return jsonify({
        "status": "updated",
        "paper_id": paper_id,
        "duration_minutes": duration_minutes,
        **dur_meta,
    })


@app.post("/api/admin/papers/bulk-timer")
@admin_required
def admin_bulk_update_timers():
    """Bulk-update test timers across CCE Chapter Tests (by subject or all) or a series."""
    payload = request.get_json(silent=True) or {}
    series = str(payload.get("series") or "cce_chapter").strip().lower()
    if series not in db.KNOWN_SERIES_KEYS:
        return jsonify({"error": "Invalid test series"}), 400
    subject_slug = str(payload.get("subject_slug") or "all").strip().lower()
    if subject_slug != "all" and subject_slug not in CCE_CHAPTER_SUBJECT_MAP:
        return jsonify({"error": "Invalid chapter subject"}), 400
    mode = str(payload.get("mode") or "per_question").strip().lower()
    if mode not in ("per_question", "fixed"):
        return jsonify({"error": "Mode must be per_question or fixed"}), 400

    seconds_per_question = 40
    total_seconds = 0
    if mode == "per_question":
        try:
            seconds_per_question = int(payload.get("seconds_per_question"))
        except (TypeError, ValueError):
            return jsonify({"error": "Seconds per question must be a number"}), 400
        if seconds_per_question < 1 or seconds_per_question > 600:
            return jsonify({"error": "Seconds per question must be between 1 and 600"}), 400
    else:
        if payload.get("duration_seconds") is not None:
            try:
                total_seconds = int(payload["duration_seconds"])
            except (TypeError, ValueError):
                return jsonify({"error": "Duration must be a number"}), 400
        else:
            try:
                total_seconds = int(payload.get("duration_minutes") or 0) * 60
            except (TypeError, ValueError):
                return jsonify({"error": "Duration must be a number"}), 400
        if total_seconds < 1 or total_seconds > 36000:
            return jsonify({"error": "Duration must be between 1 second and 600 minutes"}), 400

    updated_count = db.bulk_update_paper_timers(
        series=series,
        subject_slug=subject_slug,
        mode=mode,
        seconds_per_question=seconds_per_question,
        duration_seconds=total_seconds,
    )
    _clear_all_paper_caches()
    return jsonify({
        "status": "updated",
        "updated_count": updated_count,
        "series": series,
        "subject_slug": subject_slug,
        "mode": mode,
    })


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


_VALID_IMAGE_PATH_RE = re.compile(r"^images/[A-Za-z0-9._-]+$")
_MAX_UPLOAD_IMAGE_BYTES = 5 * 1024 * 1024


def _detect_raster_image_type(raw_bytes: bytes) -> tuple[str, str] | None:
    """Validate raster image bytes by signature and return (extension, content_type)."""
    if not raw_bytes or len(raw_bytes) > _MAX_UPLOAD_IMAGE_BYTES:
        return None
    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return ("png", "image/png")
    if raw_bytes.startswith(b"\xff\xd8\xff"):
        return ("jpg", "image/jpeg")
    if raw_bytes.startswith((b"GIF87a", b"GIF89a")):
        return ("gif", "image/gif")
    if len(raw_bytes) >= 12 and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        return ("webp", "image/webp")
    return None


def _sanitize_image_paths(raw_paths: Any) -> list[str]:
    """Filter and normalize stored question/option relative image paths."""
    if not isinstance(raw_paths, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_paths:
        rel = str(item or "").strip().lstrip("/")
        if rel.startswith("static/"):
            rel = rel[7:]
        if not rel or ".." in rel or not _VALID_IMAGE_PATH_RE.match(rel):
            continue
        if rel not in seen:
            seen.add(rel)
            out.append(rel)
    return out


def _parse_question_payload(
    payload: dict,
    default_sections: list[str],
    existing_stem_images: list[str] | None = None,
) -> tuple[dict | None, str | None]:
    section = str(payload.get("section") or (default_sections[0] if default_sections else "General")).strip()
    text = str(payload.get("text") or "").strip()
    has_stem_images_key = "stem_images" in payload
    stem_images = (
        _sanitize_image_paths(payload.get("stem_images"))
        if has_stem_images_key
        else list(existing_stem_images or [])
    )
    if not text and not stem_images:
        return None, "Question text or image is required."
    raw_options = payload.get("options")
    if not isinstance(raw_options, list) or len(raw_options) != 4:
        return None, "Exactly 4 options are required."
    options = []
    for idx, opt in enumerate(raw_options, start=1):
        opt_text = str(opt.get("text") if isinstance(opt, dict) else opt or "").strip()
        has_opt_images = isinstance(opt, dict) and "images" in opt
        opt_images = _sanitize_image_paths(opt.get("images")) if has_opt_images else None
        options.append({"id": idx, "text": opt_text, "images": opt_images})
    try:
        correct_opt = int(payload.get("correct_option"))
    except (TypeError, ValueError):
        correct_opt = 0
    if correct_opt not in (1, 2, 3, 4):
        return None, "Correct option must be 1, 2, 3, or 4."
    has_solution = "solution" in payload
    solution = str(payload.get("solution") or "").strip() if has_solution else None
    has_solution_images = "solution_images" in payload
    solution_images = (
        _sanitize_image_paths(payload.get("solution_images"))
        if has_solution_images
        else None
    )
    return {
        "section": section,
        "text": text,
        "stem_images": stem_images if has_stem_images_key else None,
        "options": options,
        "correct_option": correct_opt,
        "solution": solution,
        "solution_images": solution_images,
    }, None


@app.post("/api/admin/images/upload")
@admin_required
def admin_upload_image():
    """Upload a question/option raster image into MongoDB binary storage for admin editor."""
    file_obj = request.files.get("image")
    if file_obj is None:
        return jsonify({"error": "No image file provided."}), 400
    raw_bytes = file_obj.read(_MAX_UPLOAD_IMAGE_BYTES + 1)
    if not raw_bytes:
        return jsonify({"error": "Uploaded image file is empty."}), 400
    if len(raw_bytes) > _MAX_UPLOAD_IMAGE_BYTES:
        return jsonify({"error": "Image size must be 5 MB or less."}), 400
    detected = _detect_raster_image_type(raw_bytes)
    if detected is None:
        return jsonify({"error": "Unsupported image format. Please upload PNG, JPG, GIF, or WEBP."}), 400

    ext, content_type = detected
    raw_pid = str(request.form.get("paper_id") or "0").strip()
    pid_part = int(raw_pid) if raw_pid.isdigit() else 0
    filename = f"p{pid_part}_upload_{int(time.time())}_{secrets.token_hex(4)}.{ext}"
    db.save_image_binary(filename, raw_bytes, content_type=content_type)
    rel_path = f"images/{filename}"
    return jsonify(
        {
            "status": "uploaded",
            "filename": filename,
            "path": rel_path,
            "url": f"/static/{rel_path}",
        }
    ), 201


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
    clean_options = [
        {"id": opt["id"], "text": opt["text"], "images": list(opt["images"] or [])}
        for opt in parsed["options"]
    ]
    new_q = {
        "number": next_num,
        "section": parsed["section"],
        "text": parsed["text"],
        "options": clean_options,
        "correct_option": parsed["correct_option"],
        "correct_options": [parsed["correct_option"]],
        "stem_images": list(parsed["stem_images"] or []),
    }
    if parsed["solution"]:
        new_q["solution"] = parsed["solution"]
    if parsed["solution_images"]:
        new_q["solution_images"] = list(parsed["solution_images"])
    paper["questions"].append(new_q)
    paper["question_count"] = len(paper["questions"])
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
    parsed, err = _parse_question_payload(
        payload,
        paper.get("sections", []),
        existing_stem_images=question.get("stem_images") or [],
    )
    if err or parsed is None:
        return jsonify({"error": err}), 400

    question["section"] = parsed["section"]
    question["text"] = parsed["text"]
    if parsed["stem_images"] is not None:
        question["stem_images"] = parsed["stem_images"]
    old_opts = question.get("options") or []
    clean_options = []
    for idx, opt in enumerate(parsed["options"]):
        old_images = old_opts[idx].get("images", []) if idx < len(old_opts) else []
        opt_images = opt["images"] if opt["images"] is not None else list(old_images or [])
        clean_options.append({"id": opt["id"], "text": opt["text"], "images": opt_images})
    question["options"] = clean_options
    question["correct_option"] = parsed["correct_option"]
    question["correct_options"] = [parsed["correct_option"]]
    if parsed["solution"] is not None:
        if parsed["solution"]:
            question["solution"] = parsed["solution"]
        else:
            question.pop("solution", None)
    if parsed["solution_images"] is not None:
        if parsed["solution_images"]:
            question["solution_images"] = list(parsed["solution_images"])
        else:
            question.pop("solution_images", None)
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
    paper["question_count"] = len(paper["questions"])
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
    is_pro = bool(payload.get("is_pro", False))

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
        user = db.create_user(full_name, email, password, phone=phone, role=role, is_pro=is_pro)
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
    is_pro = payload.get("is_pro")
    is_pro_val = bool(is_pro) if is_pro is not None else None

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
            user_id, full_name, email, role, new_password, phone=phone_str, is_pro=is_pro_val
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
    all_summaries = load_all_summaries()
    paper_titles = {
        p["id"]: _paper_shift_info(p)["display_title"]
        for ds in all_summaries.values()
        for p in ds.get("papers", [])
    }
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


@app.get("/api/updates")
def list_portal_updates_api():
    """Return latest portal and paper updates shown on the homepage."""
    return jsonify({"updates": [_enrich_update(u) for u in db.list_updates(limit=10)]})


@app.get("/api/admin/updates")
@admin_required
def admin_list_updates():
    return jsonify({"updates": [_enrich_update(u) for u in db.list_updates(limit=50)]})


@app.post("/api/admin/updates")
@admin_required
def admin_create_update():
    payload = request.get_json(silent=True) or {}
    title = str(payload.get("title") or "").strip()
    message = str(payload.get("message") or "").strip()
    series = str(payload.get("series") or "").strip().lower()
    if len(title) < 2:
        return jsonify({"error": "Update title must be at least 2 characters."}), 400
    if series and series not in _SERIES_UPDATE_LINKS:
        return jsonify({"error": "Invalid test series selection."}), 400
    upd = db.create_update(
        title=title,
        message=message,
        series=series,
        created_by=g.current_user["full_name"],
    )
    return jsonify({"update": _enrich_update(upd)}), 201


@app.delete("/api/admin/updates/<int:update_id>")
@admin_required
def admin_delete_update(update_id: int):
    if not db.delete_update(update_id):
        return jsonify({"error": "Update not found"}), 404
    return jsonify({"status": "deleted"})


@app.get("/api/quotes")
def list_homepage_quotes_api():
    """Return active motivational quotes displayed on the homepage."""
    return jsonify({"quotes": db.list_quotes()})


@app.get("/api/admin/quotes")
@admin_required
def admin_list_quotes():
    return jsonify({"quotes": db.list_quotes()})


@app.post("/api/admin/quotes")
@admin_required
def admin_create_quote():
    payload = request.get_json(silent=True) or {}
    text = str(payload.get("text") or "")
    try:
        quote = db.create_quote(text=text, created_by=g.current_user["full_name"])
    except db.ValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"quote": quote}), 201


@app.put("/api/admin/quotes/<int:quote_id>")
@admin_required
def admin_update_quote(quote_id: int):
    payload = request.get_json(silent=True) or {}
    text = str(payload.get("text") or "")
    try:
        updated = db.update_quote(quote_id=quote_id, text=text)
    except db.ValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    if updated is None:
        return jsonify({"error": "Quote not found"}), 404
    return jsonify({"quote": updated})


@app.delete("/api/admin/quotes/<int:quote_id>")
@admin_required
def admin_delete_quote(quote_id: int):
    if not db.delete_quote(quote_id):
        return jsonify({"error": "Quote not found"}), 404
    return jsonify({"status": "deleted"})


@app.get("/api/homepage-visibility")
def get_homepage_visibility_api():
    """Return active visibility settings for homepage cards and sections."""
    return jsonify({"visibility": db.get_homepage_visibility()})


@app.get("/api/admin/homepage-boxes")
@admin_required
def admin_list_homepage_boxes():
    return jsonify(
        {
            "boxes": db.get_homepage_boxes_config(),
            "visibility": db.get_homepage_visibility(),
        }
    )


@app.route("/api/admin/homepage-boxes", methods=["PUT", "POST"])
@admin_required
def admin_update_homepage_boxes():
    payload = request.get_json(silent=True) or {}
    if isinstance(payload.get("visibility"), dict):
        updates = payload["visibility"]
    elif "key" in payload and "visible" in payload:
        updates = {str(payload["key"]): payload["visible"]}
    else:
        return jsonify({"error": "Provide 'visibility' object or 'key' + 'visible'."}), 400
    try:
        vis = db.set_homepage_visibility(updates)
    except db.ValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(
        {
            "boxes": db.get_homepage_boxes_config(),
            "visibility": vis,
        }
    )


_INFO_PAGE_PATHS = {
    "contact": "/contact",
    "privacy": "/privacy-policy",
    "terms": "/terms",
}


def _render_info_page(section_key: str):
    all_meta = db.get_info_pages_meta()
    all_sections = {
        sec: {**vals, "path": _INFO_PAGE_PATHS[sec]}
        for sec, vals in all_meta.items()
    }
    meta = all_sections[section_key]
    points = db.list_footer_points(section=section_key)
    return render_template(
        "info_page.html",
        section_key=section_key,
        page_meta=meta,
        points=points,
        all_sections=all_sections,
    )


@app.get("/contact")
def contact_page():
    return _render_info_page("contact")


@app.get("/privacy-policy")
def privacy_policy_page():
    return _render_info_page("privacy")


@app.get("/terms")
def terms_page():
    return _render_info_page("terms")


@app.get("/api/info-pages")
def get_info_pages_public_api():
    """Return editable Contact, Privacy Policy, and Terms metadata plus points."""
    section = request.args.get("section")
    try:
        points = db.list_footer_points(section=section)
    except db.ValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"meta": db.get_info_pages_meta(), "points": points})


@app.get("/api/admin/info-pages")
@admin_required
def admin_get_info_pages():
    section = request.args.get("section")
    try:
        points = db.list_footer_points(section=section)
    except db.ValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"meta": db.get_info_pages_meta(), "points": points})


@app.put("/api/admin/info-pages/<section>")
@admin_required
def admin_update_info_page_meta(section: str):
    payload = request.get_json(silent=True) or {}
    try:
        updated = db.update_info_page_meta(section, payload)
    except db.ValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"page": updated, "meta": db.get_info_pages_meta()})


@app.get("/api/footer-points")
def list_footer_points_api():
    """Return Contact, Privacy Policy, and Terms points for footer/info pages."""
    section = request.args.get("section")
    try:
        points = db.list_footer_points(section=section)
    except db.ValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"points": points})


@app.get("/api/admin/footer-points")
@admin_required
def admin_list_footer_points():
    section = request.args.get("section")
    try:
        points = db.list_footer_points(section=section)
    except db.ValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"points": points})


@app.post("/api/admin/footer-points")
@admin_required
def admin_create_footer_point():
    payload = request.get_json(silent=True) or {}
    section = str(payload.get("section") or "contact")
    label = str(payload.get("label") or "")
    text = str(payload.get("text") or "")
    try:
        point = db.create_footer_point(
            section=section,
            text=text,
            label=label,
            created_by=g.current_user["full_name"],
        )
    except db.ValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"point": point}), 201


@app.put("/api/admin/footer-points/<int:point_id>")
@admin_required
def admin_update_footer_point(point_id: int):
    payload = request.get_json(silent=True) or {}
    section = payload.get("section")
    label = str(payload.get("label") or "")
    text = str(payload.get("text") or "")
    try:
        updated = db.update_footer_point(
            point_id,
            section=str(section) if section is not None else None,
            text=text,
            label=label,
        )
    except db.ValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    if updated is None:
        return jsonify({"error": "Point not found"}), 404
    return jsonify({"point": updated})


@app.delete("/api/admin/footer-points/<int:point_id>")
@admin_required
def admin_delete_footer_point(point_id: int):
    if not db.delete_footer_point(point_id):
        return jsonify({"error": "Point not found"}), 404
    return jsonify({"status": "deleted"})


@app.get("/feedback")
def feedback_page():
    """Render the dedicated user Feedback form page."""
    _get_csrf_token()
    all_meta = db.get_info_pages_meta()
    return render_template(
        "feedback.html",
        section_key="feedback",
        all_sections=all_meta,
        feedback_categories=db.FEEDBACK_CATEGORY_LABELS,
    )


@app.post("/api/feedback")
def submit_feedback_api():
    """Accept feedback submissions from signed-in users or portal visitors."""
    if not _verify_csrf():
        return jsonify({"error": "Invalid CSRF token. Please refresh the page."}), 400
    payload = request.get_json(silent=True)
    if payload is None:
        payload = request.form
    user = g.current_user
    raw_name = str(payload.get("name") or "").strip()
    raw_contact = str(payload.get("contact") or "").strip()
    if user:
        if not raw_name:
            raw_name = str(user.get("full_name") or "").strip()
        if not raw_contact:
            raw_contact = str(user.get("email") or user.get("phone") or "").strip()
    try:
        fb = db.create_feedback(
            user_id=user["id"] if user else None,
            name=raw_name,
            contact=raw_contact,
            category=str(payload.get("category") or "general"),
            rating=payload.get("rating", 5),
            message=str(payload.get("message") or ""),
        )
    except db.ValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(
        {
            "feedback": fb,
            "message": "Thank you! Your feedback has been submitted.",
        }
    ), 201


@app.get("/api/admin/feedback")
@admin_required
def admin_list_feedback():
    return jsonify({"feedbacks": db.list_feedbacks()})


@app.patch("/api/admin/feedback/<int:feedback_id>")
@admin_required
def admin_update_feedback(feedback_id: int):
    payload = request.get_json(silent=True) or {}
    status = str(payload.get("status") or "").strip().lower()
    if status not in db.VALID_FEEDBACK_STATUSES:
        return jsonify({"error": "Invalid status"}), 400
    if not db.update_feedback_status(feedback_id, status):
        return jsonify({"error": "Feedback not found"}), 404
    return jsonify({"status": status})


@app.delete("/api/admin/feedback/<int:feedback_id>")
@admin_required
def admin_delete_feedback(feedback_id: int):
    if not db.delete_feedback(feedback_id):
        return jsonify({"error": "Feedback not found"}), 404
    return jsonify({"status": "deleted"})


PAYMENT_AMOUNT_INR = Decimal("99.00")
PAYMENT_AMOUNT_PAISE = 9900


def _get_razorpay_keys() -> tuple[str, str]:
    key_id = os.environ.get("RAZORPAY_KEY_ID", "").strip()
    key_secret = os.environ.get("RAZORPAY_KEY_SECRET", "").strip()
    return key_id, key_secret


@app.get("/pro")
def pro_pricing_page():
    """Render the Free vs Pro Mode (₹99 · 99 Days) pricing comparison page."""
    locked_paper = request.args.get("locked_paper")
    locked_type = request.args.get("locked_type")
    chapter_count = load_series_summaries("cce_chapter")["paper_count"] or 93
    pro_expires_display = (
        _format_joined_date(g.current_user.get("pro_expires_at") or "")
        if g.current_user
        else "—"
    )
    return render_template(
        "pro.html",
        locked_paper=locked_paper,
        locked_type=locked_type,
        chapter_count=chapter_count,
        pro_expires_display=pro_expires_display,
    )


def _format_joined_date(raw_iso: str) -> str:
    """Format an ISO timestamp into a readable date string."""
    if not raw_iso:
        return "—"
    try:
        from datetime import datetime
        dt = datetime.fromisoformat(raw_iso)
        return dt.strftime("%d %b %Y, %I:%M %p")
    except ValueError:
        return raw_iso


@app.get("/profile")
@login_required
def profile_page():
    """Render the logged-in user's basic profile details."""
    _get_csrf_token()
    stats = db.get_user_vortex_stats(g.current_user["id"])
    payments = db.list_user_payments(g.current_user["id"])
    return render_template(
        "profile.html",
        stats=stats,
        payments=payments,
        joined_display=_format_joined_date(g.current_user.get("created_at", "")),
        pro_expires_display=_format_joined_date(g.current_user.get("pro_expires_at") or ""),
        error=None,
        success=None,
    )


@app.post("/profile")
@login_required
def update_profile():
    """Update the logged-in user's own profile details."""
    if not _verify_csrf():
        abort(400)
    full_name = (request.form.get("full_name") or "").strip()
    email = (request.form.get("email") or "").strip()
    phone = (request.form.get("phone") or "").strip()
    new_password = (request.form.get("new_password") or "").strip() or None

    error = None
    success = None
    pw_error = _validate_password_strength(new_password) if new_password is not None else None
    if pw_error:
        error = pw_error
    else:
        try:
            updated = db.update_user(
                g.current_user["id"],
                full_name=full_name,
                email=email,
                role=g.current_user["role"],
                new_password=new_password,
                phone=phone,
            )
            if updated is not None:
                g.current_user = updated
                success = "Profile updated successfully."
        except (db.DuplicateUserError, db.ValidationError) as exc:
            error = str(exc)

    stats = db.get_user_vortex_stats(g.current_user["id"])
    payments = db.list_user_payments(g.current_user["id"])
    return render_template(
        "profile.html",
        stats=stats,
        payments=payments,
        joined_display=_format_joined_date(g.current_user.get("created_at", "")),
        pro_expires_display=_format_joined_date(g.current_user.get("pro_expires_at") or ""),
        error=error,
        success=success,
    )


@app.get("/papers")
@admin_required
def all_papers_page():
    """Render the Admin All Papers browser, dynamic categories, and Pro Mode toggles."""
    all_summaries = load_all_summaries()
    all_raw = [p for ds in all_summaries.values() for p in ds.get("papers", [])]
    summaries = []
    for paper in all_raw:
        info = _paper_shift_info(paper)
        series_key = (paper.get("series") or "cce").strip().lower()
        summaries.append(
            {
                "id": paper["id"],
                "series": series_key,
                "subject_slug": info.get("subject_slug", ""),
                "display_num": info["display_num"],
                "display_title": info["display_title"],
                "date": paper.get("date", ""),
                "time": paper.get("time", ""),
                "duration_minutes": paper.get("duration_minutes", 120),
                "question_count": paper.get("question_count", len(paper.get("questions", []))),
                "sections": paper.get("sections", []),
                "bg_color": info["bg_color"],
                "text_color": info["text_color"],
                "is_pro_paper": _is_hard_paper(paper),
            }
        )
    summaries.sort(
        key=lambda p: (
            0 if p["series"] == "cce" else 1,
            p["series"],
            p.get("subject_slug", ""),
            p["display_num"],
            p["id"],
        )
    )
    categories = sorted(
        {p["series"] for p in summaries if p["series"]},
        key=lambda c: (0 if c == "cce" else 1, c),
    )
    return render_template("papers.html", papers=summaries, categories=categories)


@app.get("/api/papers/<int:paper_id>/questions")
@admin_required
def api_public_paper_questions(paper_id: int):
    """Return questions for a paper so the admin /papers viewer can display them on click."""
    paper = get_paper(paper_id)
    if paper is None:
        return jsonify({"error": "Paper not found"}), 404
    info = _paper_shift_info(paper)
    return jsonify(
        {
            "paper": {
                "id": paper["id"],
                "series": paper.get("series") or "cce",
                "display_num": info["display_num"],
                "display_title": info["display_title"],
                "date": paper.get("date", ""),
                "time": paper.get("time", ""),
                "duration_minutes": paper.get("duration_minutes", 120),
                "question_count": paper.get("question_count", len(paper.get("questions", []))),
                "sections": paper.get("sections", []),
                "is_pro_paper": _is_hard_paper(paper),
            },
            "questions": paper.get("questions", []),
        }
    )


@app.post("/api/admin/papers/<int:paper_id>/pro")
@admin_required
def admin_toggle_paper_pro(paper_id: int):
    """Toggle or set whether a paper belongs to the Pro Mode (₹99) plan."""
    paper = get_paper(paper_id)
    if paper is None:
        return jsonify({"error": "Paper not found"}), 404
    payload = request.get_json(silent=True) or {}
    if "is_pro" in payload:
        next_pro = bool(payload["is_pro"])
    else:
        next_pro = not _is_hard_paper(paper)

    if not db.set_paper_pro_status(paper_id, next_pro):
        return jsonify({"error": "Paper not found"}), 404
    _clear_all_paper_caches()
    return jsonify({"paper_id": paper_id, "is_pro": next_pro})


def _active_pro_payment_block_message(user: dict | None) -> str | None:
    """Return an explanation if the user already has an active Pro plan (or admin unlimited access)."""
    if not _is_user_pro(user):
        return None
    if user and user.get("role") == "admin":
        return "Admin accounts already have full access to all tests without payment."
    days_left = int((user or {}).get("pro_days_remaining") or 0)
    expires_display = _format_joined_date((user or {}).get("pro_expires_at") or "")
    days_label = f"{days_left} day{'s' if days_left != 1 else ''} remaining"
    if expires_display and expires_display != "—":
        return (
            f"Your Pro Mode plan is already active ({days_label}, valid until {expires_display}). "
            "Payment will open again only after your current plan expires."
        )
    return (
        f"Your Pro Mode plan is already active ({days_label}). "
        "Payment will open again only after your current plan expires."
    )


@app.get("/payment")
@login_required
def payment_page():
    """Render the ₹99 Razorpay checkout page for the signed-in user."""
    _get_csrf_token()
    active_plan_message = _active_pro_payment_block_message(g.current_user)
    key_id, key_secret = _get_razorpay_keys()
    return render_template(
        "payment.html",
        payment=None,
        razorpay_configured=bool(key_id and key_secret),
        razorpay_key_id=key_id,
        plan_already_active=bool(active_plan_message),
        active_plan_message=active_plan_message,
        pro_expires_display=_format_joined_date((g.current_user or {}).get("pro_expires_at") or ""),
    )


@app.post("/api/razorpay/create-order")
@login_required
def razorpay_create_order():
    """Create a ₹99 (9900 paise) Razorpay order for the signed-in user."""
    if not _verify_csrf():
        return jsonify({"error": "Invalid CSRF token."}), 400

    active_plan_message = _active_pro_payment_block_message(g.current_user)
    if active_plan_message:
        return jsonify({"error": active_plan_message}), 409

    key_id, key_secret = _get_razorpay_keys()
    if not key_id or not key_secret:
        return jsonify(
            {"error": "Razorpay keys (RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET) are not configured in .env."}
        ), 503

    try:
        client = razorpay.Client(auth=(key_id, key_secret))
        order = client.order.create(
            {
                "amount": PAYMENT_AMOUNT_PAISE,
                "currency": "INR",
                "receipt": f"vortex_{secrets.token_hex(6)}",
                "notes": {"purpose": "The Vortex Test Series"},
            }
        )
    except Exception as exc:
        logger.error("razorpay_order_create_failed: %s", exc, exc_info=True)
        return jsonify({"error": "Could not create Razorpay order. Check your Razorpay keys."}), 502

    return jsonify(
        {
            "order_id": order["id"],
            "amount": order["amount"],
            "currency": order["currency"],
            "key_id": key_id,
        }
    ), 201


@app.post("/api/razorpay/verify")
@login_required
def razorpay_verify_payment():
    """Verify Razorpay payment signature, record payment in MongoDB, and unlock Pro Mode."""
    if not _verify_csrf():
        return jsonify({"error": "Invalid CSRF token."}), 400

    active_plan_message = _active_pro_payment_block_message(g.current_user)
    if active_plan_message:
        return jsonify({"error": active_plan_message}), 409

    key_id, key_secret = _get_razorpay_keys()
    if not key_id or not key_secret:
        return jsonify({"error": "Razorpay keys are not configured."}), 503

    payload = request.get_json(silent=True) or {}
    order_id = str(payload.get("razorpay_order_id") or "").strip()
    payment_id = str(payload.get("razorpay_payment_id") or "").strip()
    signature = str(payload.get("razorpay_signature") or "").strip()
    payer_name = str(payload.get("payer_name") or "").strip()
    if not payer_name and g.current_user:
        payer_name = g.current_user["full_name"]

    if not order_id or not payment_id or not signature:
        return jsonify({"error": "Missing Razorpay payment verification fields."}), 400

    expected_sig = hmac.new(
        key_secret.encode("utf-8"),
        f"{order_id}|{payment_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(expected_sig, signature):
        return jsonify({"error": "Payment signature verification failed."}), 400

    user_id = g.current_user["id"] if g.current_user else None
    payment = db.create_payment(
        user_id=user_id,
        payer_name=payer_name or "Guest",
        amount=PAYMENT_AMOUNT_INR,
        method="Razorpay",
        gateway="razorpay",
        razorpay_order_id=order_id,
        razorpay_payment_id=payment_id,
    )
    pro_unlocked = False
    pro_expires_at = None
    if user_id is not None:
        upgraded = db.upgrade_user_to_pro(user_id)
        if upgraded is not None:
            g.current_user = upgraded
            pro_unlocked = True
            pro_expires_at = upgraded.get("pro_expires_at")
    return jsonify(
        {
            "status": "success",
            "message": "Successful Payment!",
            "pro_unlocked": pro_unlocked,
            "pro_expires_at": pro_expires_at,
            "pro_valid_days": db.PRO_PLAN_DAYS,
            "payment": payment,
        }
    )


@app.get("/sw.js")
def service_worker():
    """Serve the offline/slow-network test cache Service Worker at root scope."""
    sw_path = Path(app.static_folder) / "sw.js"
    if not sw_path.exists():
        abort(404)
    resp = Response(sw_path.read_text(encoding="utf-8"), mimetype="application/javascript; charset=utf-8")
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["Service-Worker-Allowed"] = "/"
    return resp


@app.get("/static/images/<path:filename>")
def serve_binary_image(filename: str):
    """Serve question/option binary images stored in MongoDB."""
    img = db.get_image_binary(filename)
    if img is None:
        abort(404)
    return Response(
        img["data"],
        mimetype=img["content_type"],
        headers={"Cache-Control": "public, max-age=31536000"},
    )


def _safe_load_seo_summaries() -> dict[str, dict]:
    try:
        return load_all_summaries()
    except Exception as exc:
        logger.warning("seo_summary_load_failed: %s", exc)
        return {}


@app.get("/robots.txt")
def robots_txt():
    """Serve search crawler directives and dynamic XML sitemap pointer."""
    base_url = _public_base_url()
    lines = [
        "User-agent: *",
        "Allow: /",
        "Disallow: /admin",
        "Disallow: /api/",
        "Disallow: /papers",
        "Disallow: /payment",
        "Disallow: /profile",
        "Disallow: /reset-password/",
        "Disallow: /verify-email/",
        "Disallow: /verify-pending",
        "",
        f"Sitemap: {base_url}/sitemap.xml" if base_url else "Sitemap: /sitemap.xml",
    ]
    return Response("\n".join(lines) + "\n", mimetype="text/plain; charset=utf-8")


@app.get("/sitemap.xml")
def sitemap_xml():
    """Generate a dynamic XML sitemap covering hubs, subjects, info pages, and free papers."""
    base_url = _public_base_url()
    urls: list[tuple[str, str, str]] = [
        ("/", "daily", "1.0"),
        ("/cce-test-series", "daily", "0.9"),
        ("/cce-test-series/full-length", "daily", "0.9"),
        ("/cce-test-series/chapter-test", "daily", "0.9"),
    ]
    for subj in CCE_CHAPTER_SUBJECTS:
        urls.append((f"/cce-test-series/chapter-test/{subj['slug']}", "weekly", "0.85"))
    urls.extend(
        [
            ("/civil-engineering-test", "weekly", "0.85"),
            ("/gpsc-test-series", "weekly", "0.85"),
            ("/gpsc-civil-engineering-test", "weekly", "0.85"),
            ("/pro", "weekly", "0.75"),
            ("/contact", "monthly", "0.6"),
            ("/privacy-policy", "monthly", "0.5"),
            ("/terms", "monthly", "0.5"),
            ("/feedback", "monthly", "0.5"),
        ]
    )

    summaries = _safe_load_seo_summaries()
    seen_paths: set[str] = {u[0] for u in urls}
    for ds in summaries.values():
        for paper in ds.get("papers", []):
            if not _is_hard_paper(paper):
                path = f"/test/{int(paper['id'])}"
                if path not in seen_paths:
                    seen_paths.add(path)
                    urls.append((path, "weekly", "0.7"))

    xml_entries = [
        (
            "  <url>\n"
            f"    <loc>{_xml_escape(f'{base_url}{path}')}</loc>\n"
            f"    <changefreq>{changefreq}</changefreq>\n"
            f"    <priority>{priority}</priority>\n"
            "  </url>"
        )
        for path, changefreq, priority in urls
    ]
    xml_doc = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(xml_entries)
        + "\n</urlset>\n"
    )
    return Response(xml_doc, mimetype="application/xml; charset=utf-8")


@app.get("/llms.txt")
def llms_txt():
    """Provide structured Markdown site overview for AI search and LLM crawlers."""
    base_url = _public_base_url()
    summaries = _safe_load_seo_summaries()
    cce_papers = summaries.get("cce", {}).get("paper_count", 0)
    cce_questions = summaries.get("cce", {}).get("question_count", 0)
    chap_papers = summaries.get("cce_chapter", {}).get("paper_count", 0)
    chap_questions = summaries.get("cce_chapter", {}).get("question_count", 0)
    gpsc_papers = summaries.get("gpsc", {}).get("paper_count", 0)
    civil_papers = summaries.get("civil", {}).get("paper_count", 0)
    gpsc_civil_papers = summaries.get("gpsc_civil", {}).get("paper_count", 0)

    def _link(path: str) -> str:
        return f"{base_url}{path}" if base_url else path

    content = f"""# The Vortex Test Series

> Bilingual (English & Gujarati) online CBT mock test portal for Gujarat Government Competitive Exams — including GSSSB CCE 2026 PYQ full-length papers, CCE chapter-wise PYQ tests, GSSSB Civil Engineering, GPSC Prelims, and GPSC Civil Engineering.

## Core Test Series

- [Home Portal]({_link("/")}): Main dashboard with exam categories, latest announcements, and live Vortex performance tracker.
- [GSSSB CCE Test Series]({_link("/cce-test-series")}): Combined CCE portal with {cce_papers} full-length shift papers ({cce_questions} questions) and {chap_papers} chapter-wise tests ({chap_questions} questions).
- [CCE Full Length Tests]({_link("/cce-test-series/full-length")}): {cce_papers} complete 2026 shift papers ordered Easy to Hard with +1 / -0.25 negative marking.
- [CCE Chapter-Wise PYQ Tests]({_link("/cce-test-series/chapter-test")}): {chap_papers} subject-wise chapters across Reasoning, Maths, Gujarati, English, and General Knowledge.
- [Reasoning Chapters]({_link("/cce-test-series/chapter-test/reasoning")}): Topic-wise CCE Reasoning PYQs (40s/question).
- [Maths Chapters]({_link("/cce-test-series/chapter-test/maths")}): Topic-wise CCE Quantitative Aptitude PYQs (40s/question).
- [Gujarati Chapters]({_link("/cce-test-series/chapter-test/gujarati")}): Topic-wise CCE Gujarati Grammar & Literature PYQs (20s/question).
- [English Chapters]({_link("/cce-test-series/chapter-test/english")}): Topic-wise CCE English Grammar & Vocabulary PYQs (40s/question).
- [General Knowledge Chapters]({_link("/cce-test-series/chapter-test/general-knowledge")}): Topic-wise CCE GK PYQs (20s/question).
- [GSSSB Civil Engineering Test Series]({_link("/civil-engineering-test")}): {civil_papers} Part-wise Civil Engineering tests.
- [GPSC Test Series]({_link("/gpsc-test-series")}): {gpsc_papers} GPSC full-length mock tests.
- [GPSC Civil Engineering Test Series]({_link("/gpsc-civil-engineering-test")}): {gpsc_civil_papers} GPSC Civil Engineering mock tests.

## Platform Features & Policies

- Authentic CBT Exam Interface with Question Palette, Mark for Review, Section Filter, Pause & Resume timer, and instant Percentage + Accuracy analytics.
- Detailed answer key review with question-level mistake reporting.
- [Pro Mode Plan (₹99 / {db.PRO_PLAN_DAYS} Days)]({_link("/pro")}): Unlocks all Hard shift papers, all CCE Chapter Tests, and 2 attempts per paper.
- [Contact Details]({_link("/contact")}) | [Privacy Policy]({_link("/privacy-policy")}) | [Terms & Info]({_link("/terms")}) | [Feedback]({_link("/feedback")})

## Discovery Files

- [XML Sitemap]({_link("/sitemap.xml")})
- [Robots Policy]({_link("/robots.txt")})
"""
    return Response(content, mimetype="text/plain; charset=utf-8")


@app.get("/<google_filename>.html")
def google_html_verification_file(google_filename: str):
    """Serve Google Search Console HTML verification file when configured in env."""
    _, _, configured_file = _seo_verification_tokens()
    requested = f"{google_filename}.html"
    if not configured_file or requested != configured_file:
        abort(404)
    return Response(
        f"google-site-verification: {configured_file}",
        mimetype="text/html; charset=utf-8",
    )


@app.get("/health")
def health():
    db_ok = db.ping_db()
    email_status = email_service.get_email_status()
    google_token, bing_token, google_file = _seo_verification_tokens()
    return jsonify(
        {
            "status": "ok" if db_ok else "degraded",
            "version": APP_VERSION,
            "database": "mongodb",
            "db_connected": db_ok,
            "email_configured": bool(email_status["configured"]),
            "email_provider": email_status["provider"],
            "email_last_error": email_status["last_error"],
            "seo_google_verification_set": bool(google_token or google_file),
            "seo_bing_verification_set": bool(bing_token),
        }
    )


if __name__ == "__main__":
    # 0.0.0.0 allows another device, such as a phone, to connect on the same Wi-Fi.
    port = int(os.environ.get("PORT", "5001"))
    app.run(host="0.0.0.0", port=port, debug=False)
