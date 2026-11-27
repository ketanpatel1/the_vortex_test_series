from __future__ import annotations

import base64
import json
import os
import secrets
import smtplib
import sqlite3
import time
import urllib.parse
import urllib.request
from email.message import EmailMessage
from functools import wraps
from pathlib import Path
from urllib.parse import urlparse

from flask import (
    Flask,
    abort,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import db

BASE_DIR = Path(__file__).resolve().parent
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
    env_key = os.environ.get("VORTEX_SECRET_KEY")
    if env_key:
        return env_key
    SECRET_KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    if SECRET_KEY_FILE.exists():
        return SECRET_KEY_FILE.read_text(encoding="utf-8").strip()
    key = secrets.token_hex(32)
    SECRET_KEY_FILE.write_text(key, encoding="utf-8")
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


app = Flask(__name__)
app.secret_key = _load_secret_key()
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

db.init_db()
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
    with tmp_path.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))
    tmp_path.replace(target_file)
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
    user_id = session.get("user_id")
    if user_id is None:
        g.current_user = None
        return
    user = db.get_user_by_id(int(user_id))
    if user is None:
        session.clear()
        g.current_user = None
    else:
        g.current_user = user


@app.context_processor
def inject_user() -> dict:
    return {"current_user": getattr(g, "current_user", None)}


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
# Auth, Registration & OTP Verification routes
# ---------------------------------------------------------------------------


def _normalize_phone(raw_phone: str) -> str:
    cleaned = raw_phone.strip()
    digits = "".join(ch for ch in cleaned if ch.isdigit())
    if not (10 <= len(digits) <= 15):
        return ""
    return cleaned


def _format_e164_phone(phone: str) -> str:
    """Format phone into E.164 (defaults 10-digit numbers to +91)."""
    digits = "".join(ch for ch in phone if ch.isdigit())
    if phone.strip().startswith("+"):
        return "+" + digits
    if len(digits) == 10:
        return "+91" + digits
    return "+" + digits


def _dispatch_otp(email: str, phone: str, code: str) -> dict:
    """Send the same 6-digit OTP to email (SMTP) and mobile number (Twilio/Fast2SMS/Webhook)."""
    email_sent = False
    sms_sent = False
    errors: list[str] = []

    smtp_user = os.environ.get("VORTEX_SMTP_USER", "").strip()
    smtp_pass = os.environ.get("VORTEX_SMTP_PASS", "").strip()
    smtp_host = os.environ.get("VORTEX_SMTP_HOST", "").strip()
    if not smtp_host and smtp_user.lower().endswith("@gmail.com"):
        smtp_host = "smtp.gmail.com"
    smtp_port = int(os.environ.get("VORTEX_SMTP_PORT", "587") or 587)
    smtp_from = os.environ.get("VORTEX_SMTP_FROM", smtp_user or "no-reply@vortex.local").strip()

    if smtp_host and smtp_user and smtp_pass:
        try:
            msg = EmailMessage()
            msg["Subject"] = "The Vortex - Your Verification OTP"
            msg["From"] = smtp_from
            msg["To"] = email
            msg.set_content(
                f"Your verification OTP for The Vortex is: {code}\n"
                "This same OTP is valid for 10 minutes. Do not share it with anyone."
            )
            if smtp_port == 465:
                with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=15) as server:
                    server.login(smtp_user, smtp_pass)
                    server.send_message(msg)
            else:
                with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as server:
                    server.starttls()
                    server.login(smtp_user, smtp_pass)
                    server.send_message(msg)
            email_sent = True
        except Exception as exc:
            errors.append(f"Email failed: {exc}")
            print(f"[VORTEX OTP] SMTP send failed: {exc}", flush=True)

    twilio_sid = os.environ.get("VORTEX_TWILIO_ACCOUNT_SID", "").strip()
    twilio_token = os.environ.get("VORTEX_TWILIO_AUTH_TOKEN", "").strip()
    twilio_from = os.environ.get("VORTEX_TWILIO_FROM_NUMBER", "").strip()
    fast2sms_key = os.environ.get("VORTEX_FAST2SMS_API_KEY", "").strip()
    sms_webhook = os.environ.get("VORTEX_SMS_WEBHOOK", "").strip()

    if twilio_sid and twilio_token and twilio_from:
        try:
            to_number = _format_e164_phone(phone)
            body = urllib.parse.urlencode({
                "To": to_number,
                "From": twilio_from,
                "Body": f"Your The Vortex verification OTP is {code}. Valid for 10 minutes.",
            }).encode("utf-8")
            auth_b64 = base64.b64encode(f"{twilio_sid}:{twilio_token}".encode("utf-8")).decode("ascii")
            req = urllib.request.Request(
                f"https://api.twilio.com/2010-04-01/Accounts/{twilio_sid}/Messages.json",
                data=body,
                headers={
                    "Authorization": f"Basic {auth_b64}",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                sms_sent = 200 <= resp.status < 300
        except Exception as exc:
            errors.append(f"Twilio SMS failed: {exc}")
            print(f"[VORTEX OTP] Twilio SMS failed: {exc}", flush=True)
    elif fast2sms_key:
        try:
            digits = "".join(ch for ch in phone if ch.isdigit())[-10:]
            payload = json.dumps({
                "route": "otp",
                "variables_values": code,
                "numbers": digits,
            }).encode("utf-8")
            req = urllib.request.Request(
                "https://www.fast2sms.com/dev/bulkV2",
                data=payload,
                headers={
                    "authorization": fast2sms_key,
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                sms_sent = 200 <= resp.status < 300
        except Exception as exc:
            errors.append(f"Fast2SMS failed: {exc}")
            print(f"[VORTEX OTP] Fast2SMS failed: {exc}", flush=True)
    elif sms_webhook:
        try:
            headers = {"Content-Type": "application/json"}
            token = os.environ.get("VORTEX_SMS_WEBHOOK_TOKEN", "").strip()
            if token:
                headers["Authorization"] = f"Bearer {token}"
            req = urllib.request.Request(
                sms_webhook,
                data=json.dumps({
                    "phone": _format_e164_phone(phone),
                    "otp": code,
                    "message": f"Your The Vortex OTP is {code}",
                }).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                sms_sent = 200 <= resp.status < 300
        except Exception as exc:
            errors.append(f"SMS webhook failed: {exc}")
            print(f"[VORTEX OTP] SMS webhook failed: {exc}", flush=True)

    return {
        "email_sent": email_sent,
        "sms_sent": sms_sent,
        "errors": errors,
    }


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
    active_tab: str = "verify",
    form_data: dict | None = None,
    from_submit: bool = False,
):
    challenge = session.get("otp_challenge")
    step = "otp" if isinstance(challenge, dict) and time.time() < challenge.get("expires_at", 0) else "details"
    otp_meta = None
    if step == "otp" and isinstance(challenge, dict):
        otp_meta = {
            "email": challenge.get("email", ""),
            "phone": challenge.get("phone", ""),
            "dispatch": challenge.get("dispatch", {}),
        }
        active_tab = "verify"
    return render_template(
        "login.html",
        error=error,
        info_message=info_message,
        identifier=identifier,
        next_url=next_url,
        active_tab=active_tab,
        step=step,
        otp_meta=otp_meta,
        from_submit=from_submit,
        form_data=form_data or {"full_name": "", "email": "", "phone": "", "username": ""},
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
        user = db.authenticate_user(identifier, password)
        if user is None:
            return _render_login_view(
                error="Invalid username/email or password.",
                identifier=identifier,
                next_url=next_url,
                active_tab="signin",
                from_submit=from_submit,
            )
        pending = session.pop("pending_submission", None)
        session.clear()
        session["user_id"] = user["id"]
        session["role"] = user["role"]
        if pending is not None:
            session["pending_submission"] = pending
            _finalize_pending_submission(user["id"])
        return redirect(_safe_next_url(next_url))

    default_tab = "signin" if request.args.get("tab") == "signin" else "verify"
    return _render_login_view(
        next_url=next_url,
        active_tab=default_tab,
        from_submit=from_submit,
    )


@app.post("/auth/request-otp")
def request_otp():
    next_url = request.form.get("next") or ""
    from_submit = request.form.get("from_submit") == "1" or bool(session.get("pending_submission"))

    if g.current_user is not None:
        _finalize_pending_submission(g.current_user["id"])
        return redirect(_safe_next_url(next_url))

    full_name = (request.form.get("full_name") or "").strip()
    email = (request.form.get("email") or "").strip().lower()
    raw_phone = (request.form.get("phone") or "").strip()
    username = (request.form.get("username") or "").strip()
    password = request.form.get("password") or ""
    form_data = {
        "full_name": full_name,
        "email": email,
        "phone": raw_phone,
        "username": username,
    }

    phone = _normalize_phone(raw_phone)
    if len(full_name) < 2:
        error = "Please enter your full name."
    elif "@" not in email or "." not in email.split("@")[-1]:
        error = "Please enter a valid email address."
    elif not phone:
        error = "Please enter a valid 10-digit mobile number."
    elif len(username) < 3 or not all(ch.isalnum() or ch in "._-" for ch in username):
        error = "Username must be at least 3 characters (letters, numbers, ., _, -)."
    elif len(password) < 6:
        error = "Password must be at least 6 characters long."
    elif db.get_user_by_username_or_email(username, email) is not None:
        error = "An account with this username or email already exists. Please use Existing Account Sign In."
    else:
        error = None

    if error:
        return _render_login_view(
            error=error,
            next_url=next_url,
            active_tab="verify",
            form_data=form_data,
            from_submit=from_submit,
        )

    code = f"{secrets.randbelow(900000) + 100000}"
    dispatch = _dispatch_otp(email, phone, code)
    if not dispatch["email_sent"] and not dispatch["sms_sent"]:
        return _render_login_view(
            error=(
                "Live Email & SMS OTP delivery is not configured on the server yet. "
                "Please add SMTP (VORTEX_SMTP_USER / VORTEX_SMTP_PASS) and SMS credentials "
                "(Twilio / Fast2SMS / SMS webhook) in .env to send real OTPs."
            ),
            next_url=next_url,
            active_tab="verify",
            form_data=form_data,
            from_submit=from_submit,
        )

    session["otp_challenge"] = {
        "full_name": full_name,
        "username": username,
        "email": email,
        "phone": phone,
        "password": password,
        "code": code,
        "expires_at": time.time() + 600,
        "attempts": 0,
        "next_url": next_url,
        "from_submit": from_submit,
        "dispatch": dispatch,
    }
    channels = []
    if dispatch["email_sent"]:
        channels.append(f"Email ({email})")
    if dispatch["sms_sent"]:
        channels.append(f"Mobile ({phone})")
    return _render_login_view(
        info_message=f"6-digit OTP sent to {' and '.join(channels)}.",
        next_url=next_url,
        active_tab="verify",
        form_data=form_data,
        from_submit=from_submit,
    )


@app.post("/auth/resend-otp")
def resend_otp():
    challenge = session.get("otp_challenge")
    next_url = request.form.get("next") or (challenge.get("next_url", "") if isinstance(challenge, dict) else "")
    from_submit = (
        request.form.get("from_submit") == "1"
        or (challenge.get("from_submit", False) if isinstance(challenge, dict) else False)
        or bool(session.get("pending_submission"))
    )
    if not isinstance(challenge, dict):
        return _render_login_view(
            error="OTP session expired. Please enter your details again.",
            next_url=next_url,
            active_tab="verify",
            from_submit=from_submit,
        )

    code = f"{secrets.randbelow(900000) + 100000}"
    dispatch = _dispatch_otp(challenge["email"], challenge["phone"], code)
    if not dispatch["email_sent"] and not dispatch["sms_sent"]:
        return _render_login_view(
            error="Unable to send OTP. Please check Email/SMS gateway configuration in .env.",
            next_url=next_url,
            active_tab="verify",
            from_submit=from_submit,
        )

    challenge["code"] = code
    challenge["expires_at"] = time.time() + 600
    challenge["attempts"] = 0
    challenge["dispatch"] = dispatch
    session["otp_challenge"] = challenge

    channels = []
    if dispatch["email_sent"]:
        channels.append(f"Email ({challenge['email']})")
    if dispatch["sms_sent"]:
        channels.append(f"Mobile ({challenge['phone']})")
    return _render_login_view(
        info_message=f"New OTP sent to {' and '.join(channels)}.",
        next_url=next_url,
        active_tab="verify",
        from_submit=from_submit,
    )


@app.post("/auth/reset-otp")
def reset_otp():
    challenge = session.pop("otp_challenge", None)
    next_url = request.form.get("next") or (challenge.get("next_url", "") if isinstance(challenge, dict) else "")
    from_submit = (
        request.form.get("from_submit") == "1"
        or (challenge.get("from_submit", False) if isinstance(challenge, dict) else False)
        or bool(session.get("pending_submission"))
    )
    form_data = {
        "full_name": challenge.get("full_name", "") if isinstance(challenge, dict) else "",
        "email": challenge.get("email", "") if isinstance(challenge, dict) else "",
        "phone": challenge.get("phone", "") if isinstance(challenge, dict) else "",
        "username": challenge.get("username", "") if isinstance(challenge, dict) else "",
    }
    return _render_login_view(
        next_url=next_url,
        active_tab="verify",
        form_data=form_data,
        from_submit=from_submit,
    )


@app.post("/auth/verify-otp")
def verify_otp():
    challenge = session.get("otp_challenge")
    next_url = request.form.get("next") or (challenge.get("next_url", "") if isinstance(challenge, dict) else "")
    from_submit = (
        request.form.get("from_submit") == "1"
        or (challenge.get("from_submit", False) if isinstance(challenge, dict) else False)
        or bool(session.get("pending_submission"))
    )

    if not isinstance(challenge, dict) or time.time() > challenge.get("expires_at", 0):
        session.pop("otp_challenge", None)
        return _render_login_view(
            error="OTP has expired. Please enter your details and request a new OTP.",
            next_url=next_url,
            active_tab="verify",
            from_submit=from_submit,
        )

    entered_otp = (request.form.get("otp") or "").strip()
    if not entered_otp or entered_otp != challenge.get("code"):
        challenge["attempts"] = int(challenge.get("attempts", 0)) + 1
        if challenge["attempts"] >= 5:
            session.pop("otp_challenge", None)
            return _render_login_view(
                error="Too many invalid OTP attempts. Please request a new OTP.",
                next_url=next_url,
                active_tab="verify",
                from_submit=from_submit,
            )
        session["otp_challenge"] = challenge
        return _render_login_view(
            error="Invalid OTP. Please enter the 6-digit OTP sent to your email and mobile number.",
            next_url=next_url,
            active_tab="verify",
            from_submit=from_submit,
        )

    try:
        user = db.create_user(
            challenge["full_name"],
            challenge["username"],
            challenge["email"],
            challenge["password"],
            role="user",
            phone=challenge["phone"],
        )
    except sqlite3.IntegrityError:
        session.pop("otp_challenge", None)
        return _render_login_view(
            error="An account with that username or email already exists. Please sign in.",
            next_url=next_url,
            active_tab="signin",
            from_submit=from_submit,
        )

    pending = session.pop("pending_submission", None)
    session.clear()
    session["user_id"] = user["id"]
    session["role"] = user["role"]
    if pending is not None:
        session["pending_submission"] = pending
        _finalize_pending_submission(user["id"])

    return redirect(_safe_next_url(next_url))


@app.route("/register", methods=["GET", "POST"])
def register_page():
    if g.current_user is not None:
        return redirect(url_for("home"))

    error = None
    form_data = {"full_name": "", "username": "", "email": "", "phone": ""}

    if request.method == "POST":
        full_name = (request.form.get("full_name") or "").strip()
        username = (request.form.get("username") or "").strip()
        email = (request.form.get("email") or "").strip()
        phone = _normalize_phone(request.form.get("phone") or "")
        password = request.form.get("password") or ""
        confirm = request.form.get("confirm_password") or ""
        form_data = {
            "full_name": full_name,
            "username": username,
            "email": email,
            "phone": (request.form.get("phone") or "").strip(),
        }

        if len(full_name) < 2:
            error = "Please enter your full name."
        elif len(username) < 3 or not all(ch.isalnum() or ch in "._-" for ch in username):
            error = "Username must be at least 3 characters (letters, numbers, ., _, -)."
        elif "@" not in email or "." not in email.split("@")[-1]:
            error = "Please enter a valid email address."
        elif not phone:
            error = "Please enter a valid 10-digit mobile number."
        elif len(password) < 6:
            error = "Password must be at least 6 characters long."
        elif password != confirm:
            error = "Passwords do not match."
        else:
            try:
                user = db.create_user(full_name, username, email, password, role="user", phone=phone)
            except sqlite3.IntegrityError:
                error = "An account with that username or email already exists."
            else:
                session.clear()
                session["user_id"] = user["id"]
                session["role"] = user["role"]
                return redirect(url_for("home"))

    return render_template("register.html", error=error, form_data=form_data)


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
        "username": g.current_user["username"],
        "full_name": g.current_user["full_name"],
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
    """Store guest test answers in session and require login/OTP before revealing results."""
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
        username=g.current_user["username"],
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
    username = str(payload.get("username") or "").strip()
    email = str(payload.get("email") or "").strip()
    phone = str(payload.get("phone") or "").strip()
    password = str(payload.get("password") or "")
    role = str(payload.get("role") or "user").strip()

    if len(full_name) < 2 or len(username) < 3 or "@" not in email or len(password) < 6:
        return jsonify({"error": "Valid full name, username (>=3), email, and password (>=6) required."}), 400
    if role not in ("admin", "user"):
        return jsonify({"error": "Role must be admin or user."}), 400

    try:
        user = db.create_user(full_name, username, email, password, role=role, phone=phone)
    except sqlite3.IntegrityError:
        return jsonify({"error": "Username or email already exists."}), 409
    return jsonify({"user": user}), 201


@app.put("/api/admin/users/<int:user_id>")
@admin_required
def admin_update_user(user_id: int):
    payload = request.get_json(silent=True) or {}
    full_name = str(payload.get("full_name") or "").strip()
    username = str(payload.get("username") or "").strip()
    email = str(payload.get("email") or "").strip()
    phone = payload.get("phone")
    phone_str = str(phone).strip() if phone is not None else None
    role = str(payload.get("role") or "user").strip()
    new_password = str(payload.get("password") or "").strip() or None

    if len(full_name) < 2 or len(username) < 3 or "@" not in email:
        return jsonify({"error": "Valid full name, username, and email required."}), 400
    if role not in ("admin", "user"):
        return jsonify({"error": "Role must be admin or user."}), 400
    if user_id == g.current_user["id"] and role != "admin":
        return jsonify({"error": "You cannot remove your own admin role."}), 400
    if new_password is not None and len(new_password) < 6:
        return jsonify({"error": "New password must be at least 6 characters."}), 400

    try:
        updated = db.update_user(
            user_id, full_name, username, email, role, new_password, phone=phone_str
        )
    except sqlite3.IntegrityError:
        return jsonify({"error": "Username or email already exists."}), 409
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
    return jsonify({"status": "ok"})


if __name__ == "__main__":
    # 0.0.0.0 allows another device, such as a phone, to connect on the same Wi-Fi.
    app.run(host="0.0.0.0", port=5000, debug=False)
