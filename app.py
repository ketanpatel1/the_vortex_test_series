from __future__ import annotations

import json
from pathlib import Path
from flask import Flask, abort, jsonify, render_template, request

BASE_DIR = Path(__file__).resolve().parent
DATA_FILE = BASE_DIR / "data" / "papers.json"

# Practice scoring defaults. The uploaded PDF does not specify a marking scheme.
# Change these two values if you want to simulate a different scheme.
MARKS_PER_CORRECT = 1
MARKS_PER_WRONG = 0

app = Flask(__name__)
_DATA_CACHE: dict | None = None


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


def get_paper(paper_id: int) -> dict | None:
    data = load_data()
    for paper in data.get("papers", []):
        if paper.get("id") == paper_id:
            return paper
    return None


@app.get("/")
def home():
    data = load_data()
    papers = []
    for paper in data["papers"]:
        papers.append({
            "id": paper["id"],
            "title": paper["title"],
            "date": paper["date"],
            "time": paper["time"],
            "question_count": paper["question_count"],
            "duration_minutes": paper["duration_minutes"],
            "source_pages": paper["source_pages"],
        })
    return render_template(
        "index.html",
        papers=papers,
        paper_count=data["paper_count"],
        question_count=data["question_count"],
        sections=data["papers"][0]["sections"] if papers else [],
        marks_correct=MARKS_PER_CORRECT,
        marks_wrong=MARKS_PER_WRONG,
    )


@app.get("/test/<int:paper_id>")
def test_page(paper_id: int):
    paper = get_paper(paper_id)
    if paper is None:
        abort(404)
    return render_template("test.html", paper=paper)


@app.get("/api/paper/<int:paper_id>")
def paper_api(paper_id: int):
    """Send question content to the browser without the answer key."""
    paper = get_paper(paper_id)
    if paper is None:
        return jsonify({"error": "Paper not found"}), 404

    questions = []
    for q in paper["questions"]:
        questions.append({
            "number": q["number"],
            "section": q["section"],
            "text": q["text"],
            "options": q["options"],
            "stem_images": q.get("stem_images", []),
            "source_pages": q.get("source_pages", []),
        })

    return jsonify({
        "id": paper["id"],
        "title": paper["title"],
        "date": paper["date"],
        "time": paper["time"],
        "duration_minutes": paper["duration_minutes"],
        "question_count": paper["question_count"],
        "sections": paper["sections"],
        "questions": questions,
    })


@app.post("/api/submit/<int:paper_id>")
def submit_api(paper_id: int):
    paper = get_paper(paper_id)
    if paper is None:
        return jsonify({"error": "Paper not found"}), 404

    payload = request.get_json(silent=True) or {}
    raw_answers = payload.get("answers", {})
    if not isinstance(raw_answers, dict):
        return jsonify({"error": "Answers must be an object"}), 400

    correct = 0
    wrong = 0
    unanswered = 0
    review = []

    for q in paper["questions"]:
        q_num = q["number"]
        selected = raw_answers.get(str(q_num), raw_answers.get(q_num))
        try:
            selected = int(selected) if selected not in (None, "", 0, "0") else None
        except (TypeError, ValueError):
            selected = None
        if selected not in (1, 2, 3, 4):
            selected = None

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

    score = correct * MARKS_PER_CORRECT + wrong * MARKS_PER_WRONG
    max_score = paper["question_count"] * MARKS_PER_CORRECT
    return jsonify({
        "correct": correct,
        "wrong": wrong,
        "unanswered": unanswered,
        "attempted": correct + wrong,
        "total": paper["question_count"],
        "score": score,
        "max_score": max_score,
        "percentage": round((correct / paper["question_count"]) * 100, 2) if paper["question_count"] else 0,
        "review": review,
    })


@app.get("/health")
def health():
    return jsonify({"status": "ok"})


if __name__ == "__main__":
    # 0.0.0.0 allows another device, such as a phone, to connect on the same Wi-Fi.
    app.run(host="0.0.0.0", port=5000, debug=False)
