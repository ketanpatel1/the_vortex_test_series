from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import zipfile
from pathlib import Path
from typing import Any

import db

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_ZIP_PATH = BASE_DIR / "cce_chapter_test.zip"


def _load_dotenv(env_path: Path) -> None:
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


_load_dotenv(BASE_DIR / ".env")
CHAPTER_PAPER_ID_START = 2001

SUBJECT_SLUG_MAP: dict[str, tuple[str, str]] = {
    "Reasoning": ("reasoning", "Reasoning"),
    "Maths": ("maths", "Maths"),
    "Gujarati": ("gujarati", "Gujarati"),
    "English": ("english", "English"),
    "General Knowledge": ("general-knowledge", "General Knowledge"),
}
SUBJECT_SECONDS_PER_QUESTION: dict[str, int] = {
    "reasoning": 40,
    "maths": 40,
    "english": 40,
    "gujarati": 20,
    "general-knowledge": 20,
}


def compute_chapter_duration(subject_slug: str, question_count: int) -> tuple[int, int]:
    """Return (duration_seconds, duration_minutes) for a subject chapter based on question count."""
    sec_per_q = SUBJECT_SECONDS_PER_QUESTION.get(subject_slug, 40)
    total_seconds = max(0, int(question_count)) * sec_per_q
    approx_minutes = max(1, round(total_seconds / 60)) if total_seconds > 0 else 10
    return total_seconds, approx_minutes

_LETTER_TO_INDEX: dict[str, int] = {"A": 1, "B": 2, "C": 3, "D": 4}
_CHAPTER_PREFIX_RE = re.compile(r"^\d+\.\s*")
CHAPTER_SPLIT_RULES: dict[tuple[str, int], int] = {
    ("reasoning", 13): 2,   # 13. Analogy (224 -> 112, 112)
    ("reasoning", 15): 2,   # 15. Alpha Number Symbol (200 -> 100, 100)
    ("reasoning", 18): 2,   # 18. Alphabet (166 -> 83, 83)
    ("reasoning", 23): 3,   # 23. Data Sufficiency (317 -> 106, 106, 105)
    ("maths", 5): 2,        # 05. Profit Loss (126 -> 63, 63)
    ("general-knowledge", 1): 2,  # 01. History (182 -> 91, 91)
    ("general-knowledge", 3): 2,  # 03. Geography (152 -> 76, 76)
    ("general-knowledge", 4): 2,  # 04. Polity (141 -> 71, 70)
    ("general-knowledge", 5): 2,  # 05. Economy (136 -> 68, 68)
    ("general-knowledge", 7): 4,  # 07. Current (383 -> 96, 96, 96, 95)
}
CHAPTER_TITLE_OVERRIDES: dict[tuple[str, int], str] = {
    ("maths", 8): "Mishran",  # Orig 08. Kachchrpatti -> Mishran
}
# Official CCE syllabus chapter-wise ordering (by manifest/source chapter_number per subject)
CHAPTER_SYLLABUS_ORDER: dict[str, tuple[int, ...]] = {
    "reasoning": (3, 4, 2, 8, 5, 7, 6, 12, 9, 1, 21, 20, 19, 15, 18, 14, 13, 23, 17, 16, 10, 11, 22),
    "maths": (1, 2, 4, 10, 5, 6, 7, 3, 8, 9, 11, 12, 13, 14, 15, 18, 19, 16, 17, 22, 20, 21),
    "gujarati": (2, 1, 3, 5, 4, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15),
    "english": (1, 2, 3, 4, 6, 7, 5, 8, 9, 10, 11, 12, 13),
    "general-knowledge": (1, 2, 3, 4, 5, 6, 7),
}


def _chapter_sort_key(subject_slug: str, item: dict[str, Any]) -> tuple[int, int]:
    """Sort chapters by PDF syllabus priority, keeping unlisted chapters sorted after."""
    orig_num = int(item.get("chapter_number") or 0)
    order_seq = CHAPTER_SYLLABUS_ORDER.get(subject_slug, ())
    if orig_num in order_seq:
        return (0, order_seq.index(orig_num))
    return (1, orig_num)
_INLINE_OPTIONS_RE = re.compile(
    r"(?:\n|\s)+(?:\(A\)|A\))\s*(.*?)\s+(?:\(B\)|B\))\s*(.*?)\s+(?:\(C\)|C\))\s*(.*?)\s+(?:\(D\)|D\))\s*(.+?)\s*$",
    flags=re.S,
)


def _parse_valid_options(raw_answer: Any) -> tuple[int | None, list[int]]:
    """Parse 'A', 'A&C', 'C/D', or blank answer strings into (primary_opt, valid_opts)."""
    raw = str(raw_answer or "").strip().upper()
    if not raw:
        return None, []
    tokens = [tok.strip() for tok in re.split(r"[&/,;\s]+", raw) if tok.strip()]
    valid: list[int] = []
    for tok in tokens:
        idx = _LETTER_TO_INDEX.get(tok)
        if idx is not None and idx not in valid:
            valid.append(idx)
    if not valid:
        return None, []
    return valid[0], valid


def _convert_question(raw_q: dict[str, Any], *, number: int, section: str) -> dict[str, Any]:
    """Convert one chapter JSON question into The Vortex's normalized question schema."""
    stem = db.strip_cce_exam_shift_tags(str(raw_q.get("question") or "").strip())
    raw_opts = raw_q.get("options") if isinstance(raw_q.get("options"), dict) else {}
    opt_texts = {
        letter: db.strip_cce_exam_shift_tags(str(raw_opts.get(letter) or "").strip())
        for letter in ("A", "B", "C", "D")
    }

    if all(not val for val in opt_texts.values()):
        match = _INLINE_OPTIONS_RE.search(stem)
        if match:
            opt_texts = {
                "A": db.strip_cce_exam_shift_tags(match.group(1).strip()),
                "B": db.strip_cce_exam_shift_tags(match.group(2).strip()),
                "C": db.strip_cce_exam_shift_tags(match.group(3).strip()),
                "D": db.strip_cce_exam_shift_tags(match.group(4).strip()),
            }
            stem = stem[: match.start()].strip()

    stem = db.format_question_tables(
        db.repair_gujarati_pdf_text(stem, format_blocks=True, unwrap_lines=True)
    )
    options = [
        {
            "id": idx,
            "text": db.repair_gujarati_pdf_text(
                db.strip_leaked_option_trailer(opt_texts[letter]),
                format_blocks=False,
            )
            or f"Option {letter}",
            "images": [],
        }
        for idx, letter in enumerate(("A", "B", "C", "D"), start=1)
    ]

    primary_opt, valid_opts = _parse_valid_options(raw_q.get("answer"))
    q_doc: dict[str, Any] = {
        "number": number,
        "section": section,
        "text": stem,
        "options": options,
        "correct_option": primary_opt,
        "stem_images": [],
    }
    if valid_opts:
        q_doc["correct_options"] = valid_opts
    return q_doc


def _partition_even(items: list[Any], parts: int) -> list[list[Any]]:
    """Split items into `parts` contiguous slices as evenly as possible."""
    base, rem = divmod(len(items), parts)
    slices: list[list[Any]] = []
    start = 0
    for idx in range(parts):
        size = base + (1 if idx < rem else 0)
        slices.append(items[start : start + size])
        start += size
    return slices


def build_chapter_papers_from_zip(zip_path: Path) -> list[dict[str, Any]]:
    """Read manifest.json and all subject chapter JSONs from a zip archive into Vortex paper dicts."""
    if not zip_path.exists():
        raise FileNotFoundError(f"Chapter archive not found: {zip_path}")

    papers: list[dict[str, Any]] = []
    next_id = CHAPTER_PAPER_ID_START

    with zipfile.ZipFile(zip_path) as zf:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        subjects_map = manifest.get("subjects") or {}

        for raw_subject, chapters in subjects_map.items():
            if raw_subject not in SUBJECT_SLUG_MAP:
                logger.warning("Skipping unknown subject folder %r in manifest", raw_subject)
                continue
            subject_slug, subject_label = SUBJECT_SLUG_MAP[raw_subject]

            ordered_chapters = sorted(
                chapters,
                key=lambda item: _chapter_sort_key(subject_slug, item),
            )
            seq_num = (
                min(int(c.get("chapter_number") or 1) for c in ordered_chapters)
                if ordered_chapters
                else 1
            )
            for ch in ordered_chapters:
                json_rel = f"{raw_subject}/{ch['json_file']}"
                ch_data = json.loads(zf.read(json_rel).decode("utf-8"))
                orig_chapter_num = int(ch_data.get("chapter_number") or ch.get("chapter_number") or seq_num)
                chapter_title = str(
                    ch_data.get("chapter") or ch.get("chapter_name") or f"Chapter {orig_chapter_num}"
                ).strip()
                base_title = _CHAPTER_PREFIX_RE.sub("", chapter_title).strip() or chapter_title
                base_title = CHAPTER_TITLE_OVERRIDES.get((subject_slug, orig_chapter_num), base_title)
                clean_base, gu_base = db.split_cce_chapter_title(
                    base_title, subject_slug=subject_slug
                )

                raw_questions = ch_data.get("questions") or []
                split_parts = CHAPTER_SPLIT_RULES.get((subject_slug, orig_chapter_num), 1)
                if split_parts > 1 and len(raw_questions) >= split_parts:
                    chunks = _partition_even(raw_questions, split_parts)
                    part_entries = []
                    for idx, chunk in enumerate(chunks, start=1):
                        gu_title = f"{seq_num:02d}. {gu_base}-{idx}" if gu_base else ""
                        part_entries.append((seq_num, f"{seq_num:02d}. {clean_base}-{idx}", gu_title, chunk))
                        seq_num += 1
                else:
                    gu_title = f"{seq_num:02d}. {gu_base}" if gu_base else ""
                    part_entries = [(seq_num, f"{seq_num:02d}. {clean_base}", gu_title, raw_questions)]
                    seq_num += 1

                for part_num, part_title, part_title_gu, part_raw_questions in part_entries:
                    questions = [
                        _convert_question(raw_q, number=idx, section=subject_label)
                        for idx, raw_q in enumerate(part_raw_questions, start=1)
                    ]
                    q_count = len(questions)
                    duration_seconds, duration_minutes = compute_chapter_duration(
                        subject_slug, q_count
                    )
                    paper_doc: dict[str, Any] = {
                        "id": next_id,
                        "series": "cce_chapter",
                        "subject_slug": subject_slug,
                        "subject_label": subject_label,
                        "chapter_number": part_num,
                        "display_num": part_num,
                        "title": part_title,
                        "date": "CCE 2026 PYQs",
                        "time": f"{subject_label} · Chapter {part_num}",
                        "duration_seconds": duration_seconds,
                        "duration_minutes": duration_minutes,
                        "question_count": q_count,
                        "is_pro": True,
                        "sections": [subject_label],
                        "questions": questions,
                    }
                    if part_title_gu:
                        paper_doc["title_gu"] = part_title_gu
                    papers.append(paper_doc)
                    next_id += 1

    return papers


def import_chapters_from_zip(zip_path: Path, *, dry_run: bool = False) -> dict[str, Any]:
    """Import all CCE chapter tests from zip_path into MongoDB under series 'cce_chapter'."""
    papers = build_chapter_papers_from_zip(zip_path)
    total_questions = sum(p["question_count"] for p in papers)
    by_subject: dict[str, int] = {}
    for p in papers:
        slug = p["subject_slug"]
        by_subject[slug] = by_subject.get(slug, 0) + 1

    if not dry_run:
        db.init_db()
        db.save_series_dataset("cce_chapter", {"papers": papers})

    return {
        "chapters": len(papers),
        "questions": total_questions,
        "by_subject": by_subject,
        "dry_run": dry_run,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Import CCE Chapter-Wise Practice Tests from a zip archive into MongoDB."
    )
    parser.add_argument(
        "--zip",
        type=Path,
        default=DEFAULT_ZIP_PATH,
        help="Path to cce_chapter_test.zip",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse and validate all chapters without writing to MongoDB.",
    )
    args = parser.parse_args()

    summary = import_chapters_from_zip(args.zip, dry_run=args.dry_run)
    logger.info(
        "CCE chapter import complete: %d chapters, %d questions (dry_run=%s, by_subject=%s)",
        summary["chapters"],
        summary["questions"],
        summary["dry_run"],
        summary["by_subject"],
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
