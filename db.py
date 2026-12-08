from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import math
import os
import re
import secrets
import tempfile
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from bson.binary import Binary
from pymongo import ASCENDING, DeleteMany, MongoClient, ReplaceOne, ReturnDocument, UpdateOne
from pymongo.database import Database
from pymongo.errors import DuplicateKeyError, PyMongoError
from werkzeug.security import check_password_hash, generate_password_hash

logger = logging.getLogger(__name__)

DEFAULT_MONGODB_URI = "mongodb://localhost:27017"
DEFAULT_MONGODB_DB = "vortex_test_series"
DEFAULT_TIMEOUT_MS = 5000

VALID_ROLES = ("user", "admin")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PRO_PLAN_DAYS = 99
UPDATE_TTL_HOURS = 24
_CHAPTER_PREFIX_RE = re.compile(r"^(\d+\.\s*)(.*)$")
_BILINGUAL_GU_TITLE_RE = re.compile(r"^(.+?)\s*\(([^()]*[\u0a80-\u0aff][^()]*)\)(-\d+)?\s*$")
_CHAPTER_SPLIT_SUFFIX_RE = re.compile(r"^(.+?)(-\d+)$")
CCE_CHAPTER_GU_NAME_MAP: dict[str, dict[str, str]] = {
    "reasoning": {
        "coding decoding": "કોડિંગ-ડિકોડિંગ",
        "conditional coding": "શરતી કોડિંગ",
        "blood relation": "લોહીનો સંબંધ",
        "comparison": "તુલના",
        "direction distance": "દિશા અને અંતર",
        "clock": "ઘડિયાળ",
        "calendar": "કેલેન્ડર",
        "syllogs": "સિલોગ્સ (વિધાન અને તારણ)",
        "order n ranking": "ક્રમ અને સ્થાન",
        "series": "શ્રેણી",
        "sabdo no tarkik krm": "શબ્દોનો તાર્કિક ક્રમ",
        "dictionary": "શબ્દકોશ ક્રમ",
        "meaningful words": "અર્થપૂર્ણ શબ્દો",
        "alpha number symbol": "મૂળાક્ષર, અંક અને ચિહ્ન",
        "alphabet": "મૂળાક્ષર શ્રેણી",
        "jumbling": "શબ્દ ગોઠવણી",
        "analogy": "સામ્યતા",
        "data sufficiency": "માહિતીની પર્યાપ્તતા",
        "sign interchange": "ચિહ્ન અદલાબદલી",
        "approx": "અંદાજિત મૂલ્ય",
        "seating": "બેઠક વ્યવસ્થા",
        "puzzle": "કોયડા (પઝલ)",
        "address": "સરનામા ચકાસણી",
    },
    "maths": {
        "simplification": "સાદું રૂપ",
        "lcm hcf": "લ.સા.અ. અને ગુ.સા.અ.",
        "percentage": "ટકાવારી",
        "partnership": "ભાગીદારી",
        "profit loss": "નફો-ખોટ",
        "simple interest": "સાદું વ્યાજ",
        "compound interest": "ચક્રવૃદ્ધિ વ્યાજ",
        "ratio": "ગુણોત્તર અને પ્રમાણ",
        "mishran": "મિશ્રણ",
        "age related": "ઉંમર સંબંધિત પ્રશ્નો",
        "time and work": "સમય અને કાર્ય",
        "pipe & cistern": "નળ અને ટાંકી",
        "speed distance & time": "સમય, ઝડપ અને અંતર",
        "train": "ટ્રેન",
        "boat and stream": "હોડી અને પ્રવાહ",
        "mean median mode": "મધ્યક, મધ્યસ્થ અને બહુલક",
        "bij ganit": "બીજગણિત",
        "area": "ક્ષેત્રફળ",
        "volume": "ઘનફળ",
        "yam bhumiti": "યામભૂમિતિ",
        "trigonometry": "ત્રિકોણમિતિ",
        "antar n unchai": "અંતર અને ઊંચાઈ",
    },
    "gujarati": {
        "rudhiprayog": "રૂઢિપ્રયોગ",
        "kahevat": "કહેવત",
        "samas": "સમાસ",
        "chhand": "છંદ",
        "alankar": "અલંકાર",
        "shabdasamuh mate ek shabd": "શબ્દસમૂહ માટે એક શબ્દ",
        "jodni shuddhi": "જોડણી શુદ્ધિ",
        "sandhi": "સંધિ જોડો કે છોડો",
        "samanarthi shabd": "સમાનાર્થી શબ્દ",
        "viruddharthi shabd": "વિરુદ્ધાર્થી શબ્દ",
        "vibhakti": "વિભક્તિ",
        "dhvani": "ધ્વનિ",
        "shabdakosh kram": "શબ્દકોશના ક્રમમાં ગોઠવણી",
        "vakya parivartan": "વાક્ય પરિવર્તન",
        "bhashantar": "ભાષાંતર",
    },
    "general-knowledge": {
        "history": "ઇતિહાસ",
        "culture": "સાંસ્કૃતિક વારસો",
        "geography": "ભૂગોળ",
        "polity": "રાજ્યવ્યવસ્થા",
        "economy": "અર્થશાસ્ત્ર",
        "science": "વિજ્ઞાન",
        "current": "વર્તમાન પ્રવાહો",
    },
}
GUJARATI_CHAPTER_NAME_MAP: dict[str, str] = CCE_CHAPTER_GU_NAME_MAP["gujarati"]


def split_cce_chapter_title(
    raw_title: str,
    *,
    explicit_gu: str = "",
    subject_slug: str = "",
) -> tuple[str, str]:
    """Return (english_title, gujarati_title) for bilingual or translated CCE chapter titles."""
    raw = str(raw_title or "").strip()
    slug = str(subject_slug or "").strip().lower()
    m_prefix = _CHAPTER_PREFIX_RE.match(raw)
    prefix = m_prefix.group(1) if m_prefix else ""
    body = m_prefix.group(2).strip() if m_prefix else raw

    m_gu = _BILINGUAL_GU_TITLE_RE.match(body)
    if m_gu:
        part_suffix = m_gu.group(3) or ""
        en_body = f"{m_gu.group(1).strip()}{part_suffix}"
        gu_from_paren = f"{m_gu.group(2).strip()}{part_suffix}"
    else:
        en_body = body
        gu_from_paren = ""

    title_en = f"{prefix}{en_body}"
    if slug == "english":
        return title_en, ""

    gu_clean = str(explicit_gu or "").strip()
    if gu_clean:
        if _CHAPTER_PREFIX_RE.match(gu_clean):
            title_gu = gu_clean
        else:
            title_gu = f"{prefix}{gu_clean}"
    elif gu_from_paren:
        title_gu = f"{prefix}{gu_from_paren}"
    else:
        subject_map = CCE_CHAPTER_GU_NAME_MAP.get(slug, {})
        m_split = _CHAPTER_SPLIT_SUFFIX_RE.match(en_body)
        base_lookup = (m_split.group(1) if m_split else en_body).strip()
        split_sfx = m_split.group(2) if m_split else ""
        gu_core = subject_map.get(re.sub(r"\s+", " ", base_lookup).lower(), "")
        title_gu = f"{prefix}{gu_core}{split_sfx}" if gu_core else ""

    return title_en, title_gu


_CCE_EXAM_TAG_RE = re.compile(
    r"(?P<pre_nl>\r?\n)?[ \t]*\(\s*(?P<inner>(?:(?:CCE|CC\s*E)\b[^()]{2,60}|\d{1,2}\s*[-/]\s*\d{1,2}\s*[-/]\s*(?:20\d{2}\s*)?SHIFT\b[^()]{0,30}))\)(?P<post_spaces>[ \t]*)(?P<post_nl>\r?\n)?",
    re.I | re.S,
)
_LEAKED_OPT_TRAILER_RE = re.compile(
    r"\s+\d{1,3}\s*(?:\.|\s+(?=['\"‘“\u0a80-\u0aff])).*?\(A\).*\(B\).*\(C\).*\(D\).*$",
    re.S,
)
_KEEP_BREAK_LINE_RE = re.compile(
    r"^(?:[0-9]+[.)\s]|[A-Z]\s+[A-Z]|[\(\[]?(?:i|ii|iii|iv|I|II|P|Q|R|S|1|2|3|4|A|B|C|D)[\)\].:]|સંખ્યા|કૂટ|શરત|પ્રશ્ન|વિધાન|તારણ|નિષ્કર્ષ|નોંધ|Note|Statement|Conclusion|[-•*@#$%&+?!])",
    re.I,
)
_GU_LIGATURE_FIXES: tuple[tuple[re.Pattern[str], str], ...] = (
    # Join whitespace inserted inside a word before Gujarati dependent signs / anusvara / virama
    (re.compile(r"([\u0a85-\u0ab9\u0ab3\u0ae0])\s+([\u0a81-\u0a83\u0abc\u0abe-\u0acd\u0ae2\u0ae3]+)"), r"\1\2"),
    # Normalize PDF font-split independent vowels and broken combined vowel signs
    (re.compile(r"\u0abe\u0abe"), "\u0abe"),   # ાા -> ા (collapse double aa before vowel splits)
    (re.compile(r"\u0abe\u0ac1\u0a82"), "\u0abe\u0a82"),  # ાુું -> ાં (e.g. માું -> માં)
    (re.compile(r"\u0ac1\u0abe"), "\u0ac1"),   # ુા -> ુ (e.g. કયુાં -> કયું)
    (re.compile(r"\u0a85\u0abe"), "\u0a86"),   # અા -> આ
    (re.compile(r"\u0a85\u0ac7"), "\u0a8f"),   # અે -> એ
    (re.compile(r"\u0a85\u0acb"), "\u0a93"),   # અો -> ઓ
    (re.compile(r"\u0a85\u0acc"), "\u0a94"),   # અૌ -> ઔ
    (re.compile(r"\u0a8f\u0abe"), "\u0a86"),   # એા -> આ
    (re.compile(r"\u0a8f\u0ac7"), "\u0a8f"),   # એે -> એ
    (re.compile(r"\u0a8f\u0acb"), "\u0a93"),   # એો -> ઓ
    (re.compile(r"\u0a86\u0abe"), "\u0a86"),   # આા -> આ
    (re.compile(r"\u0a86\u0ac7"), "\u0a93"),   # આે -> ઓ
    (re.compile(r"\u0a8a\u0abe"), "\u0a8a"),   # ઊા -> ઊ (e.g. ઊાંચું -> ઊંચું)
    (re.compile(r"\u0abe\u0ac7"), "\u0acb"),   # ાે -> ો (e.g. નાે -> નો)
    (re.compile(r"\u0abe\u0ac8"), "\u0acc"),   # ાૈ -> ૌ (e.g. ગાૈરવ -> ગૌરવ)
    (re.compile(r"\u0abe\u0acb"), "\u0acb"),   # ાો -> ો
    (re.compile(r"\u0abe\u0acc"), "\u0acc"),   # ાૌ -> ૌ
    (re.compile(r"\u0ac1\u0ac1"), "\u0ac1"),   # ુુ -> ુ (e.g. શુું -> શું)
    (re.compile(r"\u0ac7\u0ac7"), "\u0ac7"),   # ેે -> ે
    (re.compile(r"\u0abf\u0abf"), "\u0abf"),   # િિ -> િ
    (re.compile(r"ઓા"), "આ"),
    (re.compile(r"ઓે"), "એ"),
    # Common Gujarati PDF OCR fixes for math/reasoning/question phrases preserved when source has images
    (re.compile(r"સાદ\s*ું\s*રૂપ\s*આા?પાો|સાદું\s+રૂપ\s+આપાો"), "સાદું રૂપ આપો"),
    (re.compile(r"ન\s*ું\s+મૂલ્ય?\s+શાોધાો|ન\s*ું\s+મૂલ્\s+શાોધાો"), "નું મૂલ્ય શોધો"),
    (re.compile(r"ન\s*ું\s+મૂલ્\s+કોટલ\s*ું\s+છો\s*\?"), "નું મૂલ્ય કેટલું છે?"),
    (re.compile(r"કોટલ\s*ું\s+છો"), "કેટલું છે"),
    (re.compile(r"શાોધાો(?![\u0a80-\u0aff])"), "શોધો"),
    (re.compile(r"આાપાો(?![\u0a80-\u0aff])"), "આપો"),
    (re.compile(r"મૂલ્([ોા])"), r"મૂલ્ય\1"),
    (re.compile(r"વાક્([ોા])"), r"વાક્ય\1"),
    (re.compile(r"શબ્([ોે])"), r"શબ્દ\1"),
    (re.compile(r"પ્રશ્([ોા])"), r"પ્રશ્ન\1"),
    (re.compile(r"મૂલ્(?![\u0a80-\u0aff\u0aaf])"), "મૂલ્ય"),
    (re.compile(r"સુંખ્યાઆાો"), "સંખ્યાઓ"),
    (re.compile(r"પદાવનલ"), "પદાવલિ"),
    (re.compile(r"આભિવ્યક્તિ"), "અભિવ્યક્તિ"),
    (re.compile(r"આપૂણાાંક"), "અપૂર્ણાંક"),
    (re.compile(r"આાવૃત્ત"), "આવૃત્ત"),
    (re.compile(r"ઉચચત"), "ઉચિત"),
    (re.compile(r"દશાણવો|દશાણવાો"), "દર્શાવો"),
    (re.compile(r"હાોય(?![\u0a80-\u0aff])"), "હોય"),
    (re.compile(r"તાો(?![\u0a80-\u0aff])"), "તો"),
    (re.compile(r"જ્ાું(?![\u0a80-\u0aff])"), "જ્યાં"),
    (re.compile(r"આનો(?![\u0a80-\u0aff])"), "અને"),
    (re.compile(r"(?<![\u0a80-\u0aff])(?:આેક|ઓોક)(?![\u0a80-\u0aff])"), "એક"),
    (re.compile(r"(?<![\u0a80-\u0aff])(?:આને|એને|ઓિો)(?![\u0a80-\u0aff])"), "અને"),
    (re.compile(r"(?<![\u0a80-\u0aff])એ\s+ક(?![\u0a80-\u0aff])"), "એક"),
    (re.compile(r"(?<![\u0a80-\u0aff])એ\s+ને(?![\u0a80-\u0aff])"), "અને"),
    (re.compile(r"(?<![\u0a80-\u0aff])એ\s+ન(?![\u0a80-\u0aff])"), "અને"),
    (re.compile(r"(?<![\u0a80-\u0aff])છ\s*\.(?=\s|$)"), "છે."),
    (re.compile(r"(?<![\u0a80-\u0aff])છ\s*\?(?=\s|$)"), "છે?"),
    (re.compile(r"(?<![\u0a80-\u0aff])શ\s*ું\s+છ(?=\s*\?)"), "શું છે"),
    (re.compile(r"ક્ષબિંદુ|ક્ષબિંદ|બબિંદુ|બબિંદ"), "બિંદુ"),
    (re.compile(r"જિાબ"), "જવાબ"),
    (re.compile(r"આપિા"), "આપવા"),
    (re.compile(r"અથિા"), "અથવા"),
    (re.compile(r"નિીં"), "નહીં"),
    (re.compile(r"દદશા"), "દિશા"),
    (re.compile(r"દદિસ"), "દિવસ"),
    (re.compile(r"સોન્ટન્ટમીટર"), "સેન્ટિમીટર"),
    (re.compile(r"સમીકિણ"), "સમીકરણ"),
    (re.compile(r"ક્ષોત્રફળ|ક્ષોિફળ"), "ક્ષેત્રફળ"),
    (re.compile(r"ઉત્સોધકોણ"), "ઉત્સેધકોણ"),
    (re.compile(r"ચાેક્કસિકક|ચોક્કસિકક"), "ચોક્કસ તર્ક"),
    (re.compile(r"તવકલ્પ"), "વિકલ્પ"),
    (re.compile(r"ર્ર્ીને"), "વળીને"),
    (re.compile(r"ર્ર્ળે|ર્ળે(?![\u0a80-\u0aff])"), "વળે"),
    (re.compile(r"ર્ળાંક"), "વળાંક"),
    (re.compile(r"એટકે"), "અટકે"),
    (re.compile(r"પિશે"), "પડશે"),
    (re.compile(r"જેઈએ"), "જોઈએ"),
)


def strip_leaked_option_trailer(raw_text: str) -> str:
    """Trim an accidentally appended next question block '(N) ... (A)...(B)...(C)...(D)...' from an option."""
    raw = str(raw_text or "")
    if "(A)" in raw and "(B)" in raw and "(C)" in raw and "(D)" in raw:
        cleaned = _LEAKED_OPT_TRAILER_RE.sub("", raw).strip()
        if cleaned:
            return cleaned
    return raw


def unwrap_pdf_linebreaks(raw_text: str) -> str:
    """Join hard-wrapped mid-sentence PDF linebreaks while keeping sentence, table, and item breaks."""
    lines = [ln.strip() for ln in str(raw_text or "").splitlines()]
    if len(lines) <= 1:
        return str(raw_text or "")
    out: list[str] = []
    for ln in lines:
        if not ln:
            if out and out[-1] != "":
                out.append("")
            continue
        if (
            not out
            or out[-1] == ""
            or ln.startswith("|")
            or out[-1].startswith("|")
            or _KEEP_BREAK_LINE_RE.match(ln)
            or re.search(r"[:：.?!]$", out[-1])
        ):
            out.append(ln)
        else:
            out[-1] = f"{out[-1]} {ln}"
    return "\n".join(out).strip()


def repair_gujarati_pdf_text(
    raw_text: str,
    *,
    format_blocks: bool = True,
    unwrap_lines: bool = False,
) -> str:
    """Repair PDF-extracted Gujarati matra spacing, split ligatures, and optional structured blocks."""
    txt = str(raw_text or "")
    if not txt:
        return txt
    txt = re.sub(r"[\u200b\u200c\u200d\ufeff\ufffd]", "", txt)
    if unwrap_lines:
        txt = unwrap_pdf_linebreaks(txt)
    for _ in range(3):
        txt = _GU_LIGATURE_FIXES[0][0].sub(_GU_LIGATURE_FIXES[0][1], txt)
    for pat, repl in _GU_LIGATURE_FIXES[1:]:
        txt = pat.sub(repl, txt)
    txt = re.sub(r"[ \t]+([,;])", r"\1", txt)
    if format_blocks:
        txt = re.sub(r"(?<=[^\n|])\s+(સંખ્યા\s*/\s*પ્રતીક\b)", r"\n\1", txt)
        txt = re.sub(r"(?<=[^\n|])\s+(કૂટ\s*\(કોડ\)\s+(?=[A-Z@#*+\-?!\s]{3,}))", r"\n\1", txt)
        txt = re.sub(r"(?<=[^\n])\s+(શરતો\s*[–:\-])", r"\n\1", txt)
        txt = re.sub(r"(?<=[^\n])\s+(\((?:i|ii|iii|iv)\)\s)", r"\n\1", txt)
        txt = re.sub(r"(?<=[^\n])\s+(પ્રશ્ન\s*[:ઃ]\s*)", r"\n\1", txt)
        txt = re.sub(r"(?<=[^\n])\s+(વિધાનો?\s*[:ઃ]\s*)", r"\n\1", txt)
        txt = re.sub(r"(?<=[^\n])\s+(તારણો?\s*(?:\((?:I|II)\))?\s*[:ઃ]|નિષ્કર્ષો?\s*[:ઃ])", r"\n\1", txt)
        txt = re.sub(r"(?<=[.:ઃ?])\s+(\((?:I|II)\)\s*:?)", r"\n\1", txt)
        txt = re.sub(r"(?<=[^\n])\s+(વિધાન\s+(?:I|II|1|2)\s*[:\-])", r"\n\1", txt)
        txt = re.sub(r"(?<=\.)\s+([0-9@#$%&*+?!A-Z](?:\s+[0-9@#$%&*+?!A-Z]){3,})\s*$", r"\n\1", txt)
    return txt.strip()


def strip_cce_exam_shift_tags(raw_text: str) -> str:
    """Remove trailing or inline parenthesized exam/date/shift tags like (CCE 21-09-2026 SHIFT 2)."""
    raw = str(raw_text or "")
    if not raw:
        return raw

    def _replace(match: re.Match[str]) -> str:
        inner = match.group("inner") or ""
        if not (re.search(r"(?:\bSHIFT\b|SHIFT\s*\d)", inner, re.I) and re.search(r"\d", inner)):
            return match.group(0)
        pre_nl = match.group("pre_nl") or ""
        post_nl = match.group("post_nl") or ""
        before = raw[: match.start()]
        after = raw[match.end() :]
        if pre_nl and post_nl:
            return post_nl
        if pre_nl:
            return pre_nl if after else ""
        if post_nl:
            return post_nl
        if before and after and after[0] not in ".?!,:;":
            return " "
        return ""

    return _CCE_EXAM_TAG_RE.sub(_replace, raw).strip()


_CODING_TOP_LBL = (
    r"(?:સં\s*ખ્ય\s*ા?\s*/\s*પ્ર\s*તી\s*ક|સંખ્યાઓ\s*/\s*પ્રતીકો|સંખ્યા\s*/\s*પ્રતીકો|"
    r"સંખ્ય\s*/\s*પ્રતીક|અક્ષર\s*/\s*પ્રતીક|મૂળાક્ષર\s*/\s*પ્રતીક|"
    r"સંખ્યા\s+અને\s+પ્રતીક|મૂળાક્ષર\s+અને\s+પ્રતીક|અક્ષર\s*/\s*સંખ્યા|સંખ્યા\s*/\s*અક્ષર)"
)
_CODING_BOT_LBL = r"(?:કોડ\s*\(\s*(?:Code|કૂટ)\s*\)|કૂટ\s*\(\s*કોડ\s*\)|સંકેતો|સંકેત|કોડ|કેડ)"
_CODING_TOK = r"[A-Z0-9@#$%&*+?!£^=Ω/\\~©€¥₹∆]"
_CODING_ROW_TOKS = rf"(?:{_CODING_TOK}[ \t]+){{5,}}{_CODING_TOK}"
_SHARAT_AFTER = r"(?=\s*(?:શરત[ોે](?:\s*[–:\-]|\s*\n|\s*\(i\))|$))"
_CODING_LABELED_RE = re.compile(
    rf"(?P<top_lbl>{_CODING_TOP_LBL})(?![\u0a80-\u0aff])\s*(?P<top_vals>{_CODING_ROW_TOKS})\s+"
    rf"(?P<bot_lbl>{_CODING_BOT_LBL})(?![\u0a80-\u0aff])\s*(?P<bot_vals>{_CODING_ROW_TOKS}){_SHARAT_AFTER}"
)
_CODING_UNLABELED_RE = re.compile(
    rf"(?:(?<=[:.?\n])|(?<=જોઈએ)|(?<=રહેશે)|(?<=હશે)|(?<=કરવો)|^)\s*"
    rf"(?P<vals>(?:{_CODING_TOK}\s+){{11,}}{_CODING_TOK})\s*"
    rf"(?=શરત[ોે](?:\s*[–:\-]|\s*\n|\s*\(i\)))"
)
_STATS_COL1_HDR = (
    r"(?:વર્ગ\s*અંતરાલ(?:\s*\([^)]+\))?|દૈનિક\s*વેતન|વેતન\s*\([^)]+\)|"
    r"વાંચેલા\s*પુસ્તકો|ગુણ\s*\(x\)|ગુણ)"
)
_STATS_COL2_HDR = r"(?:આવૃત્તિ(?:\s*\([^)]+\))?|વિદ્યાર્થીઓની\s*સંખ્યા|કામદારોની\s*સંખ્યા)"
_STATS_HORIZ_RE = re.compile(
    rf"(?P<h1>{_STATS_COL1_HDR})\s+"
    rf"(?P<v1>(?:(?:\d+\s*[-–]\s*\d+|\d+(?:\.\d+)?)\s+){{2,}}(?:\d+\s*[-–]\s*\d+|\d+(?:\.\d+)?))\s+"
    rf"(?P<h2>{_STATS_COL2_HDR})\s+"
    rf"(?P<v2>(?:(?:\d+(?:\.\d+)?|[a-zA-Z])\s+){{2,}}(?:\d+(?:\.\d+)?|[a-zA-Z]))(?=\s|$)"
)
_STATS_VERT_RE = re.compile(
    rf"(?P<h1>{_STATS_COL1_HDR})\s+(?P<h2>{_STATS_COL2_HDR})\s+"
    rf"(?P<pairs>(?:(?:\d+\s*-\s*\d+|\d+(?:\.\d+)?)\s+(?:\d+(?:\.\d+)?|[a-z]\b)\s*){{3,}})"
)
_PIPE_ROW_LINE_RE = re.compile(r"^\|.+\|\s*$", re.M)


def _norm_coding_labels(top_raw: str, bot_raw: str) -> tuple[str, str]:
    ts = re.sub(r"\s+", "", top_raw)
    if "અક્ષર" in ts or "મૂળાક્ષર" in ts:
        tl = "અક્ષર/પ્રતીક" if "પ્રતીક" in ts else "અક્ષર/સંખ્યા"
    else:
        tl = "સંખ્યા/પ્રતીક"

    bs = re.sub(r"\s+", "", bot_raw)
    if "સંકેત" in bs:
        bl = "સંકેતો"
    elif "કૂટ" in bs and "કોડ(" not in bs:
        bl = "કૂટ (કોડ)"
    else:
        bl = "કોડ"
    return tl, bl


def format_question_tables(raw_text: str) -> str:
    """Convert flattened single-line coding or frequency tables into pipe-table blocks cleanly."""
    txt = str(raw_text or "")
    if not txt or _PIPE_ROW_LINE_RE.search(txt):
        return txt

    coding_formatted = False
    m = _CODING_LABELED_RE.search(txt)
    if m:
        r1 = m.group("top_vals").split()
        r2 = m.group("bot_vals").split()
        if len(r1) == len(r2) and len(r1) >= 6:
            tl, bl = _norm_coding_labels(m.group("top_lbl"), m.group("bot_lbl"))
            tbl = f"\n| {tl} | {' | '.join(r1)} |\n| {bl} | {' | '.join(r2)} |\n"
            txt = txt[: m.start()].rstrip() + tbl + txt[m.end() :].lstrip()
            coding_formatted = True
    else:
        mb = _CODING_UNLABELED_RE.search(txt)
        if mb:
            toks = mb.group("vals").split()
            if len(toks) % 2 == 0 and len(toks) >= 12:
                half = len(toks) // 2
                r1, r2 = toks[:half], toks[half:]
                if any(not x.isalpha() for x in r1) and all(re.match(r"^[A-Z]$", x) for x in r2):
                    tl = "અક્ષર/પ્રતીક" if (any(x.isalpha() for x in r1) and not any(x.isdigit() for x in r1)) else "સંખ્યા/પ્રતીક"
                    tbl = f"\n| {tl} | {' | '.join(r1)} |\n| કોડ | {' | '.join(r2)} |\n"
                    txt = txt[: mb.start()].rstrip() + tbl + txt[mb.end() :].lstrip()
                    coding_formatted = True

    if coding_formatted:
        txt = re.sub(r"(^|\n)શરતે(?=\s*[–:\-]|\s*\n)", r"\1શરતો", txt)
        txt = re.sub(r"(?<=[^\n])\s+(શરતો\s*[–:\-])", r"\n\1", txt)
        txt = re.sub(r"(?<=[^\n])\s+(\((?:i|ii|iii|iv)\)\s)", r"\n\1", txt)
        txt = re.sub(
            rf"(?<=[.?!।])\s+((?:{_CODING_TOK}[ \t]+){{2,}}{_CODING_TOK}(?:\s+(?:માટે|મ\s+ટે)(?=\s|$).*)?)\s*$",
            r"\n\1",
            txt,
        )
        txt = re.sub(r"(?<=[.?!।])\s+(નીચે\s+આપેલ[^\n]{0,90}(?:કોડ|કૂટ))", r"\n\1", txt)
        txt = re.sub(r"(?<=\.)\s+(નોંધ\s*[:ઃ])", r"\n\1", txt)
        return txt.strip()

    mh = _STATS_HORIZ_RE.search(txt)
    if mh:
        r1 = re.sub(r"\s*[-–]\s*", "-", mh.group("v1")).split()
        r2 = mh.group("v2").split()
        if len(r1) == len(r2) and len(r1) >= 3:
            rows = [
                f"| {mh.group('h1').strip()} | {mh.group('h2').strip()} |",
                "| --- | --- |",
                *[f"| {a} | {b} |" for a, b in zip(r1, r2)],
            ]
            tbl = "\n" + "\n".join(rows) + "\n"
            return (txt[: mh.start()].rstrip() + tbl + txt[mh.end() :].lstrip()).strip()

    mv = _STATS_VERT_RE.search(txt)
    if mv:
        raw_pairs = re.findall(
            r"(\d+\s*-\s*\d+|\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?|[a-z]\b)", mv.group("pairs")
        )
        if len(raw_pairs) >= 3:
            rows = [
                f"| {mv.group('h1').strip()} | {mv.group('h2').strip()} |",
                "| --- | --- |",
                *[f"| {re.sub(r'\s*-\s*', '-', a)} | {b} |" for a, b in raw_pairs],
            ]
            tbl = "\n" + "\n".join(rows) + "\n"
            return (txt[: mv.start()].rstrip() + tbl + txt[mv.end() :].lstrip()).strip()

    return txt


def format_questions_list_tables(questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return question copies with stem tables formatted into clean pipe-table blocks."""
    out: list[dict[str, Any]] = []
    for q in questions or []:
        q_copy = dict(q)
        for fld in ("text", "text_en", "text_gu", "solution", "solution_en", "solution_gu"):
            if q_copy.get(fld):
                q_copy[fld] = format_question_tables(str(q_copy[fld]))
        out.append(q_copy)
    return out


def clean_cce_chapter_questions(questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strip CCE exam/date/shift metadata and normalize Gujarati/PDF formatting on chapter questions."""
    cleaned_list: list[dict[str, Any]] = []
    for q in questions or []:
        q_copy = dict(q)
        raw_stem = strip_cce_exam_shift_tags(str(q.get("text") or ""))
        q_copy["text"] = format_question_tables(
            repair_gujarati_pdf_text(raw_stem, format_blocks=True, unwrap_lines=True)
        )
        for sol_fld in ("solution", "solution_en", "solution_gu"):
            if q.get(sol_fld):
                raw_sol = strip_cce_exam_shift_tags(str(q.get(sol_fld) or ""))
                q_copy[sol_fld] = format_question_tables(
                    repair_gujarati_pdf_text(raw_sol, format_blocks=False)
                )
        q_copy.pop("exam", None)
        cleaned_opts = []
        for opt in q.get("options") or []:
            opt_copy = dict(opt)
            if "text" in opt_copy:
                raw_opt = strip_cce_exam_shift_tags(str(opt_copy.get("text") or ""))
                raw_opt = strip_leaked_option_trailer(raw_opt)
                opt_copy["text"] = repair_gujarati_pdf_text(raw_opt, format_blocks=False)
            cleaned_opts.append(opt_copy)
        q_copy["options"] = cleaned_opts
        cleaned_list.append(q_copy)
    return cleaned_list


DEFAULT_HERO_QUOTES: tuple[str, ...] = (
    "Every mistake you make in a test series is one less mistake you will make on exam day.",
    "Treat every mock test like the final exam, so the final exam feels like just another mock test.",
    "Don't fear a low score in a test series; fear walking into the real exam without knowing your weak spots.",
    "A test series doesn't just measure your knowledge—it builds the speed, accuracy, and temperament to perform under pressure.",
    "Studying builds the foundation, but consistent testing turns that preparation into a rank.",
    "Don't stop. No matter how hard the storm is. If you persist, the day will come when you say: I'm so glad I didn't give up.",
)
HOMEPAGE_BOX_DEFS: tuple[dict[str, str], ...] = (
    {"key": "cce", "label": "GSSSB — CCE Test Series", "category": "Test Series Card", "url": "/cce-test-series"},
    {"key": "gpsc", "label": "GPSC — GPSC Test Series", "category": "Test Series Card", "url": "/gpsc-test-series"},
    {"key": "civil", "label": "GSSSB — Civil Engineering Test", "category": "Test Series Card", "url": "/civil-engineering-test"},
    {"key": "gpsc_civil", "label": "GPSC — Civil Engineering Test", "category": "Test Series Card", "url": "/gpsc-civil-engineering-test"},
    {"key": "hero_box", "label": "Hero Motivational Quotes Banner", "category": "Homepage Section", "url": ""},
    {"key": "updates_box", "label": "Latest Updates Box", "category": "Homepage Section", "url": ""},
    {"key": "footer_box", "label": "Bottom Contact & Policy Panel", "category": "Homepage Section", "url": ""},
)
HOMEPAGE_BOX_KEYS: tuple[str, ...] = tuple(item["key"] for item in HOMEPAGE_BOX_DEFS)
FOOTER_SECTION_LABELS: dict[str, str] = {
    "contact": "Contact Details",
    "privacy": "Privacy Policy",
    "terms": "Terms & Conditions",
}
VALID_FOOTER_SECTIONS: tuple[str, ...] = tuple(FOOTER_SECTION_LABELS.keys())
DEFAULT_INFO_PAGE_META: dict[str, dict[str, str]] = {
    "contact": {
        "eyebrow": "HELP & SUPPORT",
        "title": "Contact Details",
        "subtitle": "Support details and how to reach The Vortex Test Series team.",
        "email": "",
        "phone": "",
        "whatsapp": "",
        "hours": "Monday to Saturday, 10:00 AM - 6:00 PM IST",
        "address": "",
    },
    "privacy": {
        "eyebrow": "DATA & PRIVACY",
        "title": "Privacy Policy",
        "subtitle": "How your account, exam progress, and payment data are handled on The Vortex.",
    },
    "terms": {
        "eyebrow": "PORTAL GUIDELINES",
        "title": "Terms & Conditions",
        "subtitle": "Mock exam rules, 99-day Pro Mode validity, and important guidelines.",
    },
}
FEEDBACK_CATEGORY_LABELS: dict[str, str] = {
    "general": "General Feedback",
    "papers": "Test Series & Questions",
    "feature": "Feature Request",
    "bug": "Bug / Technical Issue",
    "ui": "Design & Experience",
}
VALID_FEEDBACK_STATUSES: tuple[str, ...] = ("new", "reviewed")
DEFAULT_FOOTER_POINTS: tuple[tuple[str, str, str], ...] = (
    (
        "contact",
        "Portal Support Hours",
        "Monday to Saturday, 10:00 AM - 6:00 PM IST for student account, test access, and Pro plan assistance.",
    ),
    (
        "contact",
        "Question & Answer Key Issues",
        "Use the 'Report' button inside any exam paper or review card to report question text or answer key errors directly to admins.",
    ),
    (
        "contact",
        "Account & Billing Verification",
        "Keep your registered email and 10-digit mobile number updated in My Profile so account verification, password resets, and Pro receipts reach you properly.",
    ),
    (
        "privacy",
        "Information We Collect",
        "We store only the details needed for your account and test progress: Full Name, Email Address, Mobile Number, securely hashed password, exam attempts, and question reports.",
    ),
    (
        "privacy",
        "Payment Security",
        "Pro Mode (₹99) payments are processed via Razorpay Checkout. Card numbers, UPI PINs, and banking credentials are never stored on The Vortex servers.",
    ),
    (
        "privacy",
        "Session & Language Preferences",
        "Session cookies and browser storage are used solely to keep you signed in and remember your exam progress and English/Gujarati preferences.",
    ),
    (
        "privacy",
        "Data Control",
        "You can update your profile name or mobile number anytime in My Profile or contact support to request account deletion.",
    ),
    (
        "terms",
        "Single Attempt Exam Rule",
        "Once a mock test begins, exiting, refreshing, or navigating away automatically submits the attempt and opens the response review.",
    ),
    (
        "terms",
        "Pro Mode 99-Day Access",
        "Pro Mode unlocks Hard shift papers and 2 attempts per paper for 99 days from the date of fee payment, after which renewal is required for Pro papers.",
    ),
    (
        "terms",
        "Educational Practice Disclaimer",
        "The Vortex Test Series provides mock practice exams strictly for Gujarat competitive exam preparation.",
    ),
)

_client: MongoClient | None = None
_db_name_override: str | None = None


class DatabaseError(Exception):
    """Base exception for all database layer failures."""


class DuplicateUserError(DatabaseError):
    """Raised when a user with the same email or mobile number already exists."""

    def __init__(
        self,
        message: str = "Email or mobile number already exists",
        *,
        email_exists: bool = False,
        phone_exists: bool = False,
    ) -> None:
        super().__init__(message)
        self.email_exists = email_exists
        self.phone_exists = phone_exists


class ValidationError(DatabaseError):
    """Raised when an invalid value is passed to a database operation."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_phone_display(raw_phone: str) -> str:
    """Return trimmed phone string if it has 10-15 digits, else empty string."""
    cleaned = raw_phone.strip()
    digits = "".join(ch for ch in cleaned if ch.isdigit())
    if not (10 <= len(digits) <= 15):
        return ""
    return cleaned


def canonical_phone(raw_phone: str) -> str:
    """Return canonical digits used for uniqueness and phone login matching."""
    digits = "".join(ch for ch in raw_phone.strip() if ch.isdigit())
    if not (10 <= len(digits) <= 15):
        return ""
    if len(digits) == 11 and digits.startswith("0"):
        return digits[1:]
    if len(digits) == 12 and digits.startswith("91"):
        return digits[2:]
    return digits


def normalize_email(raw_email: str) -> str:
    cleaned = raw_email.strip().lower()
    if not EMAIL_RE.match(cleaned):
        return ""
    return cleaned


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


_CACHE_EPOCH = 0
_METADATA_EPOCH = 0
_QUOTES_SEEDED_DBS: set[str] = set()


def get_cache_epoch() -> int:
    """Return monotonic generation counter for paper dataset caches."""
    return _CACHE_EPOCH


def get_metadata_epoch() -> int:
    """Return monotonic generation counter for homepage metadata caches."""
    return _METADATA_EPOCH


def _bump_cache_epoch() -> None:
    global _CACHE_EPOCH
    _CACHE_EPOCH += 1


def _bump_metadata_epoch() -> None:
    global _METADATA_EPOCH
    _METADATA_EPOCH += 1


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
            compressors="zlib",
        )
    return _client


def set_client(client: MongoClient | None, db_name: str | None = None) -> None:
    """Override the MongoClient and optional database name (primarily for tests)."""
    global _client, _db_name_override
    _client = client
    _db_name_override = db_name
    _QUOTES_SEEDED_DBS.clear()
    _bump_cache_epoch()
    _bump_metadata_epoch()


def reset_client() -> None:
    """Close and clear the cached MongoClient instance."""
    global _client, _db_name_override
    if _client is not None:
        _client.close()
    _client = None
    _db_name_override = None
    _QUOTES_SEEDED_DBS.clear()
    _bump_cache_epoch()
    _bump_metadata_epoch()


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


def _backfill_phone_normalized(users: Any) -> None:
    """Populate phone_normalized on legacy user docs that have a valid phone."""
    for doc in users.find({}, {"_id": 1, "phone": 1, "phone_normalized": 1}):
        raw_phone = str(doc.get("phone") or "")
        norm = canonical_phone(raw_phone)
        if norm and doc.get("phone_normalized") != norm:
            users.update_one({"_id": doc["_id"]}, {"$set": {"phone_normalized": norm}})
        elif not norm and "phone_normalized" in doc:
            users.update_one({"_id": doc["_id"]}, {"$unset": {"phone_normalized": ""}})


def _ensure_indexes(database: Database) -> None:
    """Create required unique and query indexes across all collections."""
    users = database["users"]
    existing_indexes = users.index_information()
    if "username_lower_1" in existing_indexes:
        users.drop_index("username_lower_1")

    _backfill_phone_normalized(users)

    users.create_index([("id", ASCENDING)], unique=True)
    users.create_index([("email", ASCENDING)], unique=True)
    users.create_index([("phone_normalized", ASCENDING)], unique=True, sparse=True)

    attempts = database["attempts"]
    attempts.create_index([("id", ASCENDING)], unique=True)
    attempts.create_index(
        [("user_id", ASCENDING), ("paper_id", ASCENDING)], unique=True
    )
    attempts.create_index([("user_id", ASCENDING)])

    reports = database["reports"]
    reports.create_index([("id", ASCENDING)], unique=True)
    reports.create_index([("status", ASCENDING), ("id", ASCENDING)])

    payments = database["payments"]
    payments.create_index([("id", ASCENDING)], unique=True)
    payments.create_index([("transaction_id", ASCENDING)], unique=True)
    payments.create_index([("user_id", ASCENDING)])

    papers = database["papers"]
    papers.create_index([("id", ASCENDING)], unique=True)
    papers.create_index([("_series_key", ASCENDING), ("id", ASCENDING)])

    images = database["images"]
    images.create_index([("filename", ASCENDING)], unique=True)

    resets = database["password_resets"]
    resets.create_index([("token_hash", ASCENDING)], unique=True)
    resets.create_index([("user_id", ASCENDING)])

    verifications = database["email_verifications"]
    verifications.create_index([("token_hash", ASCENDING)], unique=True)
    verifications.create_index([("user_id", ASCENDING)])

    updates = database["updates"]
    updates.create_index([("id", ASCENDING)], unique=True)

    quotes = database["quotes"]
    quotes.create_index([("id", ASCENDING)], unique=True)

    footer_points = database["footer_points"]
    footer_points.create_index([("id", ASCENDING)], unique=True)
    footer_points.create_index([("section", ASCENDING), ("id", ASCENDING)])

    feedbacks = database["feedbacks"]
    feedbacks.create_index([("id", ASCENDING)], unique=True)
    feedbacks.create_index([("status", ASCENDING), ("id", ASCENDING)])


SCHEMA_INDEX_VERSION = 2
_SCHEMA_INIT_DOC_ID = "vortex_schema_init"


def init_db(force: bool = False) -> None:
    """Initialize MongoDB collections and indexes, skipping redundant passes once stamped."""
    try:
        database = get_db()
        if not force:
            marker = database["settings"].find_one(
                {"_id": _SCHEMA_INIT_DOC_ID},
                {"_id": 0, "version": 1},
            )
            if marker and int(marker.get("version") or 0) >= SCHEMA_INDEX_VERSION:
                return
        _ensure_indexes(database)
        database["settings"].update_one(
            {"_id": _SCHEMA_INIT_DOC_ID},
            {"$set": {"version": SCHEMA_INDEX_VERSION}},
            upsert=True,
        )
    except PyMongoError as exc:
        logger.error("mongodb_init_failed: %s", exc, exc_info=True)
        raise DatabaseError("Failed to initialize MongoDB database") from exc


def _parse_utc_iso(raw_ts: str | None) -> datetime | None:
    if not raw_ts:
        return None
    try:
        dt = datetime.fromisoformat(str(raw_ts))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _evaluate_pro_status(
    doc: dict[str, Any], now: datetime | None = None
) -> tuple[bool, str | None, bool, int]:
    """Return (is_active_pro, expires_at_iso, is_expired, days_remaining) for 99-day validity."""
    current = now or datetime.now(timezone.utc)
    raw_is_pro = bool(doc.get("is_pro", False))
    upgraded_dt = _parse_utc_iso(doc.get("pro_upgraded_at"))
    expires_dt = _parse_utc_iso(doc.get("pro_expires_at"))
    if expires_dt is None and upgraded_dt is not None and (raw_is_pro or doc.get("pro_upgraded_at")):
        expires_dt = upgraded_dt + timedelta(days=PRO_PLAN_DAYS)

    expires_iso = expires_dt.isoformat() if expires_dt is not None else None
    if not raw_is_pro:
        expired = bool(expires_dt is not None and current >= expires_dt)
        return False, expires_iso, expired, 0

    if expires_dt is None:
        return True, None, False, PRO_PLAN_DAYS

    remaining_secs = (expires_dt - current).total_seconds()
    if remaining_secs <= 0:
        return False, expires_iso, True, 0

    days_left = max(1, math.ceil(remaining_secs / 86400))
    return True, expires_iso, False, days_left


def _sync_expired_pro(database: Database, doc: dict[str, Any] | None) -> dict[str, Any] | None:
    """Persist is_pro=False in MongoDB if a user's 99-day Pro plan has elapsed."""
    if doc is None:
        return None
    is_active, expires_iso, _, _ = _evaluate_pro_status(doc)
    if doc.get("is_pro") and not is_active:
        updates: dict[str, Any] = {"is_pro": False}
        if expires_iso is not None and not doc.get("pro_expires_at"):
            updates["pro_expires_at"] = expires_iso
        database["users"].update_one({"id": int(doc["id"])}, {"$set": updates})
        doc = {**doc, **updates}
    return _doc_to_user(doc)


def _doc_to_user(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    if doc is None:
        return None
    role = doc.get("role", "user")
    if role not in VALID_ROLES:
        role = "user"
    is_active, expires_iso, is_expired, days_remaining = _evaluate_pro_status(doc)
    return {
        "id": int(doc["id"]),
        "full_name": doc["full_name"],
        "email": doc["email"],
        "phone": doc.get("phone", ""),
        "role": role,
        "is_pro": is_active,
        "pro_upgraded_at": doc.get("pro_upgraded_at"),
        "pro_expires_at": expires_iso,
        "pro_expired": is_expired,
        "pro_days_remaining": days_remaining,
        "is_verified": bool(doc.get("is_verified", True)),
        "verified_at": doc.get("verified_at"),
        "created_at": doc["created_at"],
    }


def _doc_to_attempt(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    if doc is None:
        return None
    submitted = bool(doc.get("submitted", False))
    paused = bool(doc.get("paused", False)) and not submitted
    raw_remaining = doc.get("remaining_seconds")
    remaining_seconds = int(raw_remaining) if raw_remaining is not None else None
    return {
        "id": int(doc["id"]),
        "user_id": int(doc["user_id"]),
        "paper_id": int(doc["paper_id"]),
        "started": bool(doc.get("started", True)),
        "submitted": submitted,
        "paused": paused,
        "remaining_seconds": remaining_seconds,
        "current_index": max(0, int(doc.get("current_index") or 0)),
        "attempt_count": int(doc.get("attempt_count", 1 if submitted else 0)),
        "score": doc.get("score"),
        "max_score": doc.get("max_score"),
        "answers": doc.get("answers") or {},
        "marked": doc.get("marked") or [],
        "question_times": doc.get("question_times") or {},
        "total_time_seconds": doc.get("total_time_seconds"),
        "result": doc.get("result"),
        "started_at": doc.get("started_at"),
        "paused_at": doc.get("paused_at") if paused else None,
        "submitted_at": doc.get("submitted_at"),
    }


def _doc_to_report(doc: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(doc["id"]),
        "user_id": int(doc["user_id"]) if doc.get("user_id") is not None else None,
        "reporter_name": doc.get("reporter_name") or doc.get("username") or "anonymous",
        "paper_id": int(doc["paper_id"]),
        "display_num": int(doc["display_num"]),
        "paper_title": doc["paper_title"],
        "question_number": int(doc["question_number"]),
        "issue_type": doc["issue_type"],
        "note": doc.get("note", ""),
        "status": doc.get("status", "open"),
        "reported_at": doc["reported_at"],
    }


def find_duplicate_fields(
    email: str,
    phone: str = "",
    *,
    exclude_user_id: int | None = None,
) -> dict[str, bool]:
    """Check whether normalized email or phone is already registered."""
    database = get_db()
    users = database["users"]
    clean_email = email.strip().lower()
    phone_norm = canonical_phone(phone)

    email_query: dict[str, Any] = {"email": clean_email}
    if exclude_user_id is not None:
        email_query["id"] = {"$ne": int(exclude_user_id)}
    email_exists = bool(clean_email and users.find_one(email_query, {"_id": 1}) is not None)

    phone_exists = False
    if phone_norm:
        phone_query: dict[str, Any] = {"phone_normalized": phone_norm}
        if exclude_user_id is not None:
            phone_query["id"] = {"$ne": int(exclude_user_id)}
        phone_exists = users.find_one(phone_query, {"_id": 1}) is not None

    return {"email": email_exists, "phone": phone_exists}


def create_user(
    full_name: str,
    email: str,
    password: str,
    phone: str = "",
    role: str = "user",
    is_pro: bool = False,
    is_verified: bool = True,
) -> dict[str, Any]:
    """Create a new user document and return its public dictionary."""
    if role not in VALID_ROLES:
        raise ValidationError("Invalid role")

    clean_name = full_name.strip()
    clean_email = normalize_email(email)
    if len(clean_name) < 2:
        raise ValidationError("Full name must be at least 2 characters")
    if not clean_email:
        raise ValidationError("Valid email address is required")

    clean_phone = phone.strip()
    phone_norm = canonical_phone(clean_phone)
    if clean_phone and not phone_norm:
        raise ValidationError("Invalid mobile number")

    dups = find_duplicate_fields(clean_email, clean_phone)
    if dups["email"] or dups["phone"]:
        if dups["email"] and dups["phone"]:
            msg = "Both this email address and mobile number are already registered."
        elif dups["email"]:
            msg = "This email address is already registered."
        else:
            msg = "This mobile number is already registered."
        raise DuplicateUserError(
            msg,
            email_exists=dups["email"],
            phone_exists=dups["phone"],
        )

    database = get_db()
    user_id = _next_seq(database, "users")
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()
    pro_expires = (now_dt + timedelta(days=PRO_PLAN_DAYS)).isoformat() if is_pro else None
    doc: dict[str, Any] = {
        "id": user_id,
        "full_name": clean_name,
        "email": clean_email,
        "phone": clean_phone,
        "password_hash": generate_password_hash(password),
        "role": role,
        "is_pro": bool(is_pro),
        "pro_upgraded_at": now if is_pro else None,
        "pro_expires_at": pro_expires,
        "is_verified": bool(is_verified),
        "verified_at": now if is_verified else None,
        "created_at": now,
    }
    if phone_norm:
        doc["phone_normalized"] = phone_norm

    try:
        database["users"].insert_one(doc)
    except DuplicateKeyError as exc:
        raise DuplicateUserError(
            "An account with this email address or mobile number already exists."
        ) from exc
    return _doc_to_user(doc)  # type: ignore[return-value]


def authenticate_user(identifier: str, password: str) -> dict[str, Any] | None:
    """Verify credentials by email or mobile number and return user dict if valid."""
    raw = identifier.strip()
    if not raw or not password:
        return None

    database = get_db()
    users = database["users"]
    if "@" in raw:
        doc = users.find_one({"email": raw.lower()})
    else:
        phone_norm = canonical_phone(raw)
        if not phone_norm:
            return None
        doc = users.find_one({"phone_normalized": phone_norm})

    if doc is None or not check_password_hash(doc["password_hash"], password):
        return None
    return _sync_expired_pro(database, doc)


def get_user_by_id(user_id: int) -> dict[str, Any] | None:
    """Fetch a single user by their integer ID."""
    database = get_db()
    doc = database["users"].find_one({"id": int(user_id)})
    return _sync_expired_pro(database, doc)


def get_user_by_email(email: str) -> dict[str, Any] | None:
    """Fetch a single user by email address (case-insensitive)."""
    clean_email = email.strip().lower()
    if not clean_email:
        return None
    database = get_db()
    doc = database["users"].find_one({"email": clean_email})
    return _sync_expired_pro(database, doc)


def get_user_by_identifier(identifier: str) -> dict[str, Any] | None:
    """Fetch a single user by email address or mobile number."""
    raw = (identifier or "").strip()
    if not raw:
        return None
    database = get_db()
    users = database["users"]
    if "@" in raw:
        doc = users.find_one({"email": raw.lower()})
    else:
        phone_norm = canonical_phone(raw)
        if not phone_norm:
            return None
        doc = users.find_one({"phone_normalized": phone_norm})
    return _sync_expired_pro(database, doc)


def set_user_role(user_id: int, role: str) -> dict[str, Any] | None:
    """Update only the role of an existing user to 'user' or 'admin'."""
    if role not in VALID_ROLES:
        raise ValidationError("Invalid role")
    database = get_db()
    updated = database["users"].find_one_and_update(
        {"id": int(user_id)},
        {"$set": {"role": role}},
        return_document=ReturnDocument.AFTER,
    )
    return _doc_to_user(updated)


def list_users() -> list[dict[str, Any]]:
    """Return all users ordered with admins first, then by ascending ID."""
    database = get_db()
    docs = list(database["users"].find({}))
    users = [_sync_expired_pro(database, d) for d in docs]
    clean_users = [u for u in users if u is not None]
    clean_users.sort(key=lambda u: (0 if u["role"] == "admin" else 1, u["id"]))
    return clean_users


def update_user(
    user_id: int,
    full_name: str,
    email: str,
    role: str,
    new_password: str | None = None,
    phone: str | None = None,
    is_pro: bool | None = None,
) -> dict[str, Any] | None:
    """Update an existing user's profile, role, and optional password."""
    if role not in VALID_ROLES:
        raise ValidationError("Invalid role")

    database = get_db()
    users = database["users"]
    uid = int(user_id)
    existing = users.find_one({"id": uid})
    if existing is None:
        return None

    clean_name = full_name.strip()
    clean_email = normalize_email(email)
    if len(clean_name) < 2:
        raise ValidationError("Full name must be at least 2 characters")
    if not clean_email:
        raise ValidationError("Valid email address is required")

    phone_val = existing.get("phone", "") if phone is None else phone.strip()
    phone_norm = canonical_phone(phone_val)
    if phone_val and not phone_norm:
        raise ValidationError("Invalid mobile number")

    dups = find_duplicate_fields(clean_email, phone_val, exclude_user_id=uid)
    if dups["email"] or dups["phone"]:
        if dups["email"] and dups["phone"]:
            msg = "Both this email address and mobile number are already registered."
        elif dups["email"]:
            msg = "This email address is already registered."
        else:
            msg = "This mobile number is already registered."
        raise DuplicateUserError(
            msg,
            email_exists=dups["email"],
            phone_exists=dups["phone"],
        )

    updates: dict[str, Any] = {
        "full_name": clean_name,
        "email": clean_email,
        "phone": phone_val,
        "role": role,
    }
    if new_password:
        updates["password_hash"] = generate_password_hash(new_password)
    if is_pro is not None:
        currently_active, _, _, _ = _evaluate_pro_status(existing)
        updates["is_pro"] = bool(is_pro)
        if is_pro and not currently_active:
            now_dt = datetime.now(timezone.utc)
            updates["pro_upgraded_at"] = now_dt.isoformat()
            updates["pro_expires_at"] = (now_dt + timedelta(days=PRO_PLAN_DAYS)).isoformat()
        elif not is_pro:
            updates["pro_upgraded_at"] = None
            updates["pro_expires_at"] = None

    update_op: dict[str, Any] = {"$set": updates}
    if phone_norm:
        updates["phone_normalized"] = phone_norm
    else:
        update_op["$unset"] = {"phone_normalized": ""}

    try:
        updated = users.find_one_and_update(
            {"id": uid},
            update_op,
            return_document=ReturnDocument.AFTER,
        )
    except DuplicateKeyError as exc:
        raise DuplicateUserError(
            "An account with this email address or mobile number already exists."
        ) from exc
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
                "paused": False,
                "remaining_seconds": None,
                "current_index": 0,
                "score": None,
                "max_score": None,
                "correct_count": None,
                "wrong_count": None,
                "unanswered_count": None,
                "answers": {},
                "marked": [],
                "question_times": {},
                "total_time_seconds": None,
                "result": None,
                "started_at": _utc_now(),
                "paused_at": None,
                "submitted_at": None,
            }
        )
    except DuplicateKeyError:
        logger.debug("attempt_already_started", extra={"user_id": uid, "paper_id": pid})


def save_paused_attempt(
    user_id: int,
    paper_id: int,
    *,
    answers: dict[str, Any],
    marked: list[Any],
    remaining_seconds: int,
    current_index: int = 0,
    question_times: dict[str, int] | None = None,
) -> dict[str, Any] | None:
    """Persist an in-progress paused test so the student can resume later without auto-submitting."""
    database = get_db()
    uid = int(user_id)
    pid = int(paper_id)
    now = _utc_now()
    attempts = database["attempts"]
    pause_fields: dict[str, Any] = {
        "started": True,
        "submitted": False,
        "paused": True,
        "remaining_seconds": max(1, int(remaining_seconds)),
        "current_index": max(0, int(current_index)),
        "answers": answers,
        "marked": marked,
        "paused_at": now,
    }
    if isinstance(question_times, dict):
        pause_fields["question_times"] = question_times
    updated = attempts.find_one_and_update(
        {"user_id": uid, "paper_id": pid, "submitted": {"$ne": True}},
        {"$set": pause_fields},
        return_document=ReturnDocument.AFTER,
    )
    if updated is not None:
        return _doc_to_attempt(updated)
    if attempts.find_one({"user_id": uid, "paper_id": pid}, {"_id": 1}) is not None:
        return None
    attempt_id = _next_seq(database, "attempts")
    doc = {
        "id": attempt_id,
        "user_id": uid,
        "paper_id": pid,
        "attempt_count": 0,
        "score": None,
        "max_score": None,
        "correct_count": None,
        "wrong_count": None,
        "unanswered_count": None,
        "result": None,
        "started_at": now,
        "submitted_at": None,
        **pause_fields,
    }
    try:
        attempts.insert_one(doc)
        return _doc_to_attempt(doc)
    except DuplicateKeyError:
        updated_retry = attempts.find_one_and_update(
            {"user_id": uid, "paper_id": pid, "submitted": {"$ne": True}},
            {"$set": pause_fields},
            return_document=ReturnDocument.AFTER,
        )
        return _doc_to_attempt(updated_retry)


def resume_paused_attempt(user_id: int, paper_id: int) -> dict[str, Any] | None:
    """Clear the paused flag when a student resumes an in-progress attempt."""
    database = get_db()
    updated = database["attempts"].find_one_and_update(
        {"user_id": int(user_id), "paper_id": int(paper_id), "submitted": {"$ne": True}},
        {"$set": {"started": True, "paused": False, "paused_at": None, "resumed_at": _utc_now()}},
        return_document=ReturnDocument.AFTER,
    )
    return _doc_to_attempt(updated)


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
        "paused": False,
        "remaining_seconds": None,
        "paused_at": None,
        "score": result_data["score"],
        "max_score": result_data["max_score"],
        "correct_count": result_data["correct"],
        "wrong_count": result_data["wrong"],
        "unanswered_count": result_data["unanswered"],
        "answers": answers,
        "marked": marked,
        "question_times": result_data.get("question_times") or {},
        "total_time_seconds": result_data.get("total_time_seconds"),
        "result": result_data,
        "submitted_at": now,
    }

    res = attempts.update_one(
        {"user_id": uid, "paper_id": pid},
        {"$set": update_fields, "$inc": {"attempt_count": 1}},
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
                "attempt_count": 1,
                "started_at": now,
                **update_fields,
            }
        )
    except DuplicateKeyError:
        attempts.update_one(
            {"user_id": uid, "paper_id": pid},
            {"$set": update_fields, "$inc": {"attempt_count": 1}},
        )


def reset_attempt_for_reattempt(
    user_id: int, paper_id: int, max_attempts: int = 2
) -> bool:
    """Reset a submitted attempt for a re-attempt if attempt_count < max_attempts."""
    database = get_db()
    uid = int(user_id)
    pid = int(paper_id)
    attempts = database["attempts"]
    doc = attempts.find_one({"user_id": uid, "paper_id": pid})
    if doc is None:
        return False
    count = int(doc.get("attempt_count", 1 if doc.get("submitted") else 0))
    if count >= max_attempts:
        return False
    attempts.update_one(
        {"user_id": uid, "paper_id": pid},
        {
            "$set": {
                "attempt_count": count,
                "started": False,
                "submitted": False,
                "paused": False,
                "remaining_seconds": None,
                "current_index": 0,
                "answers": {},
                "marked": [],
                "question_times": {},
                "total_time_seconds": None,
                "result": None,
                "paused_at": None,
                "submitted_at": None,
            }
        },
    )
    return True


def upgrade_user_to_pro(user_id: int) -> dict[str, Any] | None:
    """Activate or renew Pro Mode for 99 days from the payment timestamp."""
    database = get_db()
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    expires_iso = (now_dt + timedelta(days=PRO_PLAN_DAYS)).isoformat()
    updated = database["users"].find_one_and_update(
        {"id": int(user_id)},
        {
            "$set": {
                "is_pro": True,
                "pro_upgraded_at": now_iso,
                "pro_expires_at": expires_iso,
            }
        },
        return_document=ReturnDocument.AFTER,
    )
    return _doc_to_user(updated)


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


def get_user_vortex_stats(
    user_id: int,
    paper_ids: list[int] | set[int] | None = None,
) -> dict[str, Any]:
    """Compute accuracy, average percentage, and tests attended for a user (optionally scoped to paper_ids)."""
    database = get_db()
    uid = int(user_id)
    user_doc = database["users"].find_one({"id": uid}, {"created_at": 1, "_id": 0})
    docs: list[dict[str, Any]] = []
    scoped_ids = [int(pid) for pid in paper_ids] if paper_ids is not None else None
    if scoped_ids is None or scoped_ids:
        query: dict[str, Any] = {"user_id": uid}
        if scoped_ids is not None:
            query["paper_id"] = {"$in": scoped_ids}
        docs = list(
            database["attempts"].find(
                query,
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
        {"id": 1, "full_name": 1, "email": 1, "_id": 0},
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
                "full_name": user_info["full_name"],
                "email": user_info["email"],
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
    reporter_name: str,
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
            "reporter_name": reporter_name.strip() or "anonymous",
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


def _doc_to_payment(doc: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(doc["id"]),
        "transaction_id": doc["transaction_id"],
        "user_id": int(doc["user_id"]) if doc.get("user_id") is not None else None,
        "payer_name": doc.get("payer_name", "Guest"),
        "amount": doc["amount"],
        "currency": doc.get("currency", "INR"),
        "method": doc.get("method", "Razorpay"),
        "gateway": doc.get("gateway", "razorpay"),
        "razorpay_order_id": doc.get("razorpay_order_id"),
        "razorpay_payment_id": doc.get("razorpay_payment_id"),
        "status": doc.get("status", "success"),
        "paid_at": doc["paid_at"],
    }


def create_payment(
    user_id: int | None,
    payer_name: str,
    amount: Decimal,
    method: str = "Razorpay",
    gateway: str = "razorpay",
    razorpay_order_id: str | None = None,
    razorpay_payment_id: str | None = None,
) -> dict[str, Any]:
    """Record a verified ₹100 (or specified Decimal) payment in MongoDB and return the receipt."""
    if amount <= Decimal("0"):
        raise ValidationError("Payment amount must be positive")

    database = get_db()
    payment_id = _next_seq(database, "payments")
    txn_id = razorpay_payment_id or f"VTXPAY-{secrets.token_hex(4).upper()}"
    doc = {
        "id": payment_id,
        "transaction_id": txn_id,
        "user_id": int(user_id) if user_id is not None else None,
        "payer_name": (payer_name or "Guest").strip() or "Guest",
        "amount": str(amount.quantize(Decimal("0.01"))),
        "currency": "INR",
        "method": (method or "Razorpay").strip() or "Razorpay",
        "gateway": gateway,
        "razorpay_order_id": razorpay_order_id,
        "razorpay_payment_id": razorpay_payment_id,
        "status": "success",
        "paid_at": _utc_now(),
    }
    database["payments"].insert_one(doc)
    return _doc_to_payment(doc)


def list_user_payments(user_id: int) -> list[dict[str, Any]]:
    """Return all payments for a user, newest first."""
    database = get_db()
    docs = list(database["payments"].find({"user_id": int(user_id)}))
    payments = [_doc_to_payment(d) for d in docs]
    payments.sort(key=lambda p: p["id"], reverse=True)
    return payments


def get_or_create_secret_key() -> str:
    """Return the persisted Flask secret key from MongoDB, creating one if absent."""
    database = get_db()
    settings = database["settings"]
    doc = settings.find_one({"_id": "app_secret_key"})
    if doc and doc.get("value"):
        return str(doc["value"])
    new_key = secrets.token_hex(32)
    settings.update_one(
        {"_id": "app_secret_key"},
        {"$setOnInsert": {"value": new_key}},
        upsert=True,
    )
    stored = settings.find_one({"_id": "app_secret_key"})
    return str(stored["value"]) if stored and stored.get("value") else new_key


KNOWN_SERIES_KEYS: tuple[str, ...] = (
    "cce",
    "cce_chapter",
    "civil",
    "gpsc",
    "gpsc_civil",
)
_PAPER_SUMMARY_PROJECTION: dict[str, int] = {"_id": 0, "questions": 0}


def _fill_missing_question_counts(
    database: Database, docs: list[dict[str, Any]]
) -> None:
    """Populate question_count via a targeted query only for docs missing it."""
    missing_ids = [
        int(doc["id"])
        for doc in docs
        if doc.get("question_count") is None and doc.get("id") is not None
    ]
    if not missing_ids:
        return
    counts_by_id: dict[int, int] = {}
    for row in database["papers"].find(
        {"id": {"$in": missing_ids}},
        {"_id": 0, "id": 1, "questions": 1},
    ):
        counts_by_id[int(row["id"])] = len(row.get("questions") or [])
    for doc in docs:
        if doc.get("question_count") is None and doc.get("id") is not None:
            doc["question_count"] = counts_by_id.get(int(doc["id"]), 0)


def get_series_summaries(series: str) -> dict[str, Any]:
    """Load paper metadata for one series without downloading question arrays."""
    database = get_db()
    raw_docs = list(
        database["papers"]
        .find({"_series_key": series}, {**_PAPER_SUMMARY_PROJECTION, "_series_key": 0})
        .sort("id", ASCENDING)
    )
    _fill_missing_question_counts(database, raw_docs)
    for doc in raw_docs:
        doc["question_count"] = int(doc.get("question_count") or 0)
    return {
        "paper_count": len(raw_docs),
        "question_count": sum(doc["question_count"] for doc in raw_docs),
        "papers": raw_docs,
    }


def get_all_paper_summaries() -> dict[str, dict[str, Any]]:
    """Fetch metadata for all series in one projected query (excluding questions)."""
    database = get_db()
    raw_docs = list(
        database["papers"]
        .find({}, _PAPER_SUMMARY_PROJECTION)
        .sort([("_series_key", ASCENDING), ("id", ASCENDING)])
    )
    _fill_missing_question_counts(database, raw_docs)
    grouped: dict[str, list[dict[str, Any]]] = {k: [] for k in KNOWN_SERIES_KEYS}
    for doc in raw_docs:
        series_key = (
            str(doc.pop("_series_key", None) or doc.get("series") or "cce")
            .strip()
            .lower()
        )
        doc["question_count"] = int(doc.get("question_count") or 0)
        grouped.setdefault(series_key, []).append(doc)
    return {
        series_key: {
            "paper_count": len(plist),
            "question_count": sum(p["question_count"] for p in plist),
            "papers": plist,
        }
        for series_key, plist in grouped.items()
    }


def get_paper_by_id(paper_id: int) -> tuple[dict[str, Any], str] | None:
    """Fetch a single full paper document and its series key by numeric ID."""
    database = get_db()
    doc = database["papers"].find_one({"id": int(paper_id)})
    if doc is None:
        return None
    series_key = (
        str(doc.get("_series_key") or doc.get("series") or "cce").strip().lower()
    )
    clean_paper = {k: v for k, v in doc.items() if k not in ("_id", "_series_key")}
    return clean_paper, series_key


def get_series_dataset(series: str) -> dict[str, Any]:
    """Load a full test-series dataset from MongoDB without altering question data."""
    database = get_db()
    paper_docs = list(
        database["papers"].find({"_series_key": series}).sort("id", ASCENDING)
    )
    papers: list[dict[str, Any]] = []
    for doc in paper_docs:
        clean_paper = {
            k: v for k, v in doc.items() if k not in ("_id", "_series_key")
        }
        papers.append(clean_paper)

    return {
        "paper_count": len(papers),
        "question_count": sum(
            int(p.get("question_count", len(p.get("questions", []))))
            for p in papers
        ),
        "papers": papers,
    }


def save_series_dataset(series: str, data: dict[str, Any]) -> None:
    """Persist a test-series dataset to MongoDB."""
    database = get_db()
    papers = data.get("papers", [])
    for paper in papers:
        paper["question_count"] = len(paper.get("questions", []))

    keep_ids: list[int] = []
    for paper in papers:
        pid = int(paper["id"])
        keep_ids.append(pid)
        paper_doc = {**paper, "_series_key": series}
        database["papers"].replace_one(
            {"id": pid},
            paper_doc,
            upsert=True,
        )

    if keep_ids:
        database["papers"].delete_many(
            {"_series_key": series, "id": {"$nin": keep_ids}}
        )
    else:
        database["papers"].delete_many({"_series_key": series})
    _bump_cache_epoch()


def save_image_binary(
    filename: str, raw_bytes: bytes, content_type: str = "image/png"
) -> None:
    """Store an image file in MongoDB as BSON Binary."""
    database = get_db()
    clean_name = filename.strip().lstrip("/")
    database["images"].update_one(
        {"filename": clean_name},
        {
            "$set": {
                "filename": clean_name,
                "content_type": content_type,
                "data": Binary(raw_bytes),
                "size": len(raw_bytes),
            }
        },
        upsert=True,
    )


def get_image_binary(filename: str) -> dict[str, Any] | None:
    """Fetch a binary image document from MongoDB by filename."""
    database = get_db()
    clean_name = filename.strip().lstrip("/")
    doc = database["images"].find_one({"filename": clean_name})
    if doc is None:
        return None
    return {
        "filename": doc["filename"],
        "content_type": doc.get("content_type", "image/png"),
        "data": bytes(doc["data"]),
        "size": int(doc.get("size", len(doc["data"]))),
    }


def set_paper_pro_status(paper_id: int, is_pro: bool) -> bool:
    """Set or clear the Pro Mode requirement flag on a paper in MongoDB."""
    database = get_db()
    res = database["papers"].update_one(
        {"id": int(paper_id)},
        {"$set": {"is_pro": bool(is_pro)}},
    )
    if res.matched_count > 0:
        _bump_cache_epoch()
    return res.matched_count > 0


def update_paper_metadata(paper_id: int, fields: dict[str, Any]) -> bool:
    """Update paper metadata fields (date, time, duration_minutes, duration_seconds) in MongoDB."""
    allowed_keys = ("date", "time", "duration_minutes", "duration_seconds")
    clean_fields = {k: fields[k] for k in allowed_keys if k in fields}
    if not clean_fields:
        return False
    database = get_db()
    res = database["papers"].update_one(
        {"id": int(paper_id)},
        {"$set": clean_fields},
    )
    if res.matched_count > 0:
        _bump_cache_epoch()
    return res.matched_count > 0


def bulk_update_paper_timers(
    *,
    series: str = "cce_chapter",
    subject_slug: str = "all",
    mode: str = "per_question",
    seconds_per_question: int = 40,
    duration_seconds: int = 0,
) -> int:
    """Bulk-update test timers across a series or chapter subject and bump cache epoch."""
    database = get_db()
    query: dict[str, Any] = {"_series_key": str(series or "cce_chapter").strip().lower()}
    clean_slug = str(subject_slug or "all").strip().lower()
    if clean_slug and clean_slug != "all":
        query["subject_slug"] = clean_slug

    if mode == "fixed":
        total_sec = max(1, min(36000, int(duration_seconds)))
        approx_min = max(1, min(600, round(total_sec / 60)))
        res = database["papers"].update_many(
            query,
            {
                "$set": {
                    "duration_seconds": int(total_sec),
                    "duration_minutes": int(approx_min),
                }
            },
        )
        updated_count = int(res.matched_count)
        if updated_count > 0:
            _bump_cache_epoch()
        return updated_count

    docs = list(
        database["papers"].find(
            query,
            {"_id": 0, "id": 1, "question_count": 1, "questions": 1},
        )
    )
    if not docs:
        return 0

    updated_count = 0
    for doc in docs:
        pid = int(doc["id"])
        q_count = int(doc.get("question_count") or len(doc.get("questions") or []) or 0)
        total_sec = (
            max(1, min(36000, q_count * max(1, int(seconds_per_question))))
            if q_count > 0
            else max(1, min(36000, int(seconds_per_question)))
        )
        approx_min = max(1, min(600, round(total_sec / 60)))
        res = database["papers"].update_one(
            {"id": pid},
            {
                "$set": {
                    "duration_seconds": int(total_sec),
                    "duration_minutes": int(approx_min),
                }
            },
        )
        if res.matched_count > 0:
            updated_count += 1

    if updated_count > 0:
        _bump_cache_epoch()
    return updated_count


def _hash_reset_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def create_password_reset_token(user_id: int, ttl_minutes: int = 30) -> str:
    """Create a single-use, time-limited password reset token and store its SHA-256 hash."""
    database = get_db()
    uid = int(user_id)
    now = datetime.now(timezone.utc)
    expires_at = (now + timedelta(minutes=ttl_minutes)).isoformat()
    raw_token = secrets.token_urlsafe(32)
    token_hash = _hash_reset_token(raw_token)

    resets = database["password_resets"]
    resets.update_many({"user_id": uid, "used": False}, {"$set": {"used": True}})
    resets.insert_one(
        {
            "user_id": uid,
            "token_hash": token_hash,
            "used": False,
            "created_at": now.isoformat(),
            "expires_at": expires_at,
        }
    )
    return raw_token


def get_valid_password_reset_user(raw_token: str) -> dict[str, Any] | None:
    """Return the user associated with a valid, unexpired, unused reset token."""
    clean_token = (raw_token or "").strip()
    if not clean_token:
        return None
    database = get_db()
    doc = database["password_resets"].find_one(
        {"token_hash": _hash_reset_token(clean_token), "used": False}
    )
    if doc is None:
        return None
    try:
        expires_at = datetime.fromisoformat(str(doc["expires_at"]))
    except (KeyError, ValueError):
        return None
    if datetime.now(timezone.utc) > expires_at:
        return None
    return get_user_by_id(int(doc["user_id"]))


def consume_password_reset_token(raw_token: str, new_password: str) -> dict[str, Any] | None:
    """Consume a valid reset token once, update the user's password, and return the user."""
    clean_token = (raw_token or "").strip()
    if not clean_token:
        return None
    database = get_db()
    token_hash = _hash_reset_token(clean_token)
    doc = database["password_resets"].find_one_and_update(
        {"token_hash": token_hash, "used": False},
        {"$set": {"used": True, "used_at": _utc_now()}},
        return_document=ReturnDocument.AFTER,
    )
    if doc is None:
        return None
    try:
        expires_at = datetime.fromisoformat(str(doc["expires_at"]))
    except (KeyError, ValueError):
        return None
    if datetime.now(timezone.utc) > expires_at:
        return None

    uid = int(doc["user_id"])
    updated = database["users"].find_one_and_update(
        {"id": uid},
        {"$set": {"password_hash": generate_password_hash(new_password)}},
        return_document=ReturnDocument.AFTER,
    )
    return _doc_to_user(updated)


def create_email_verification_token(user_id: int, ttl_hours: int = 24) -> str:
    """Create a single-use email verification token and store its SHA-256 hash."""
    database = get_db()
    uid = int(user_id)
    now = datetime.now(timezone.utc)
    expires_at = (now + timedelta(hours=ttl_hours)).isoformat()
    raw_token = secrets.token_urlsafe(32)
    token_hash = _hash_reset_token(raw_token)

    verifications = database["email_verifications"]
    verifications.update_many({"user_id": uid, "used": False}, {"$set": {"used": True}})
    verifications.insert_one(
        {
            "user_id": uid,
            "token_hash": token_hash,
            "used": False,
            "created_at": now.isoformat(),
            "expires_at": expires_at,
        }
    )
    return raw_token


def verify_email_token(raw_token: str) -> dict[str, Any] | None:
    """Verify an email token once, mark the user as verified in DB, and return the user."""
    clean_token = (raw_token or "").strip()
    if not clean_token:
        return None
    database = get_db()
    token_hash = _hash_reset_token(clean_token)
    doc = database["email_verifications"].find_one_and_update(
        {"token_hash": token_hash, "used": False},
        {"$set": {"used": True, "used_at": _utc_now()}},
        return_document=ReturnDocument.AFTER,
    )
    if doc is None:
        return None
    try:
        expires_at = datetime.fromisoformat(str(doc["expires_at"]))
    except (KeyError, ValueError):
        return None
    if datetime.now(timezone.utc) > expires_at:
        return None

    uid = int(doc["user_id"])
    updated = database["users"].find_one_and_update(
        {"id": uid},
        {"$set": {"is_verified": True, "verified_at": _utc_now()}},
        return_document=ReturnDocument.AFTER,
    )
    return _doc_to_user(updated)


def _update_expiry_dt(doc: dict[str, Any]) -> datetime | None:
    expires_dt = _parse_utc_iso(doc.get("expires_at"))
    if expires_dt is None:
        created_dt = _parse_utc_iso(doc.get("created_at"))
        if created_dt is not None:
            expires_dt = created_dt + timedelta(hours=UPDATE_TTL_HOURS)
    return expires_dt


def _doc_to_update(doc: dict[str, Any] | None, now: datetime | None = None) -> dict[str, Any] | None:
    if doc is None:
        return None
    current = now or datetime.now(timezone.utc)
    expires_dt = _update_expiry_dt(doc)
    remaining_hours = 0
    if expires_dt is not None:
        remaining_secs = (expires_dt - current).total_seconds()
        if remaining_secs > 0:
            remaining_hours = max(1, math.ceil(remaining_secs / 3600))
    return {
        "id": int(doc["id"]),
        "title": doc["title"],
        "message": doc.get("message", ""),
        "series": doc.get("series", ""),
        "created_by": doc.get("created_by", "Admin"),
        "created_at": doc["created_at"],
        "expires_at": expires_dt.isoformat() if expires_dt is not None else None,
        "expires_in_hours": remaining_hours,
    }


def create_update(
    title: str,
    message: str = "",
    series: str = "",
    created_by: str = "Admin",
) -> dict[str, Any]:
    """Create a portal/paper update announcement in MongoDB (auto-expires after 24 hours)."""
    clean_title = title.strip()
    if len(clean_title) < 2:
        raise ValidationError("Update title must be at least 2 characters")
    clean_msg = message.strip()[:500]
    clean_series = series.strip().lower()
    clean_author = created_by.strip() or "Admin"

    database = get_db()
    update_id = _next_seq(database, "updates")
    now_dt = datetime.now(timezone.utc)
    expires_dt = now_dt + timedelta(hours=UPDATE_TTL_HOURS)
    doc = {
        "id": update_id,
        "title": clean_title[:140],
        "message": clean_msg,
        "series": clean_series,
        "created_by": clean_author,
        "created_at": now_dt.isoformat(),
        "expires_at": expires_dt.isoformat(),
    }
    database["updates"].insert_one(doc)
    _bump_metadata_epoch()
    return _doc_to_update(doc, now=now_dt)  # type: ignore[return-value]


def list_updates(limit: int = 20) -> list[dict[str, Any]]:
    """Purge expired (>24h) updates and return active updates ordered newest first."""
    database = get_db()
    current = datetime.now(timezone.utc)
    docs = list(database["updates"].find({}))
    expired_ids: list[int] = []
    active: list[dict[str, Any]] = []
    for d in docs:
        exp_dt = _update_expiry_dt(d)
        if exp_dt is not None and current >= exp_dt:
            if "id" in d:
                expired_ids.append(int(d["id"]))
            continue
        upd = _doc_to_update(d, now=current)
        if upd is not None:
            active.append(upd)
    if expired_ids:
        database["updates"].delete_many({"id": {"$in": expired_ids}})
    active.sort(key=lambda u: u["id"], reverse=True)
    return active[: max(1, int(limit))]


def delete_update(update_id: int) -> bool:
    """Delete a portal/paper update by its integer ID."""
    database = get_db()
    res = database["updates"].delete_one({"id": int(update_id)})
    if res.deleted_count > 0:
        _bump_metadata_epoch()
    return res.deleted_count > 0


def _normalize_quote_text(raw_text: str) -> str:
    clean = (raw_text or "").strip()
    if len(clean) >= 2 and (
        (clean.startswith('"') and clean.endswith('"'))
        or (clean.startswith("\u201c") and clean.endswith("\u201d"))
    ):
        clean = clean[1:-1].strip()
    if len(clean) < 3:
        raise ValidationError("Quote must be at least 3 characters")
    return clean[:320]


def _doc_to_quote(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    if doc is None:
        return None
    return {
        "id": int(doc["id"]),
        "text": doc["text"],
        "created_by": doc.get("created_by", "Admin"),
        "created_at": doc["created_at"],
        "updated_at": doc.get("updated_at") or doc["created_at"],
    }


def _ensure_default_quotes(database: Database) -> None:
    """Seed the initial hero quotes once when the quotes collection has never been populated."""
    if database.name in _QUOTES_SEEDED_DBS:
        return
    marker = database["counters"].find_one({"_id": "quotes_seeded"})
    if marker is not None:
        _QUOTES_SEEDED_DBS.add(database.name)
        return
    quotes_col = database["quotes"]
    if quotes_col.count_documents({}, limit=1) == 0:
        now_iso = _utc_now()
        for q_text in DEFAULT_HERO_QUOTES:
            qid = _next_seq(database, "quotes")
            quotes_col.insert_one(
                {
                    "id": qid,
                    "text": q_text,
                    "created_by": "System",
                    "created_at": now_iso,
                    "updated_at": now_iso,
                }
            )
    database["counters"].update_one(
        {"_id": "quotes_seeded"},
        {"$set": {"seeded": True}},
        upsert=True,
    )
    _QUOTES_SEEDED_DBS.add(database.name)


def _quote_norm_key(text: str) -> str:
    return " ".join((text or "").strip().lower().split())


def list_quotes() -> list[dict[str, Any]]:
    """Return unique homepage hero quotes ordered cleanly by ID ascending."""
    database = get_db()
    _ensure_default_quotes(database)
    docs = list(database["quotes"].find({}).sort("id", ASCENDING))
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for d in docs:
        q = _doc_to_quote(d)
        if q is None:
            continue
        key = _quote_norm_key(q["text"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(q)
    return unique


def create_quote(text: str, created_by: str = "Admin") -> dict[str, Any]:
    """Add a new motivational quote for the homepage hero banner."""
    clean_text = _normalize_quote_text(text)
    clean_author = created_by.strip() or "Admin"
    database = get_db()
    _ensure_default_quotes(database)
    new_key = _quote_norm_key(clean_text)
    for existing in database["quotes"].find({}):
        if _quote_norm_key(existing.get("text", "")) == new_key:
            raise ValidationError("This quote already exists")
    qid = _next_seq(database, "quotes")
    now_iso = _utc_now()
    doc = {
        "id": qid,
        "text": clean_text,
        "created_by": clean_author,
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    database["quotes"].insert_one(doc)
    _bump_metadata_epoch()
    return _doc_to_quote(doc)  # type: ignore[return-value]


def update_quote(quote_id: int, text: str) -> dict[str, Any] | None:
    """Update an existing homepage quote's text by ID."""
    clean_text = _normalize_quote_text(text)
    database = get_db()
    _ensure_default_quotes(database)
    new_key = _quote_norm_key(clean_text)
    for existing in database["quotes"].find({"id": {"$ne": int(quote_id)}}):
        if _quote_norm_key(existing.get("text", "")) == new_key:
            raise ValidationError("This quote already exists")
    updated = database["quotes"].find_one_and_update(
        {"id": int(quote_id)},
        {"$set": {"text": clean_text, "updated_at": _utc_now()}},
        return_document=ReturnDocument.AFTER,
    )
    if updated is not None:
        _bump_metadata_epoch()
    return _doc_to_quote(updated)


def delete_quote(quote_id: int) -> bool:
    """Delete a homepage quote by its integer ID."""
    database = get_db()
    _ensure_default_quotes(database)
    res = database["quotes"].delete_one({"id": int(quote_id)})
    if res.deleted_count > 0:
        _bump_metadata_epoch()
    return res.deleted_count > 0


def get_homepage_visibility() -> dict[str, bool]:
    """Return homepage section and series card visibility flags (default all True)."""
    database = get_db()
    doc = database["settings"].find_one({"_id": "homepage_visibility"}) or {}
    return {key: bool(doc.get(key, True)) for key in HOMEPAGE_BOX_KEYS}


def get_homepage_boxes_config() -> list[dict[str, Any]]:
    """Return ordered metadata and visibility status for all homepage boxes."""
    vis = get_homepage_visibility()
    return [
        {
            "key": item["key"],
            "label": item["label"],
            "category": item["category"],
            "url": item.get("url", ""),
            "visible": vis[item["key"]],
        }
        for item in HOMEPAGE_BOX_DEFS
    ]


def set_homepage_visibility(updates: dict[str, Any]) -> dict[str, bool]:
    """Persist visibility flags for one or more homepage boxes in MongoDB."""
    if not isinstance(updates, dict) or not updates:
        raise ValidationError("Visibility update payload must not be empty")
    clean: dict[str, Any] = {}
    for raw_key, raw_val in updates.items():
        key = str(raw_key or "").strip()
        if key not in HOMEPAGE_BOX_KEYS:
            raise ValidationError(f"Unknown homepage box: {key}")
        if not isinstance(raw_val, bool):
            if isinstance(raw_val, (int, float)) and raw_val in (0, 1):
                raw_val = bool(raw_val)
            elif isinstance(raw_val, str) and raw_val.strip().lower() in ("true", "false", "1", "0"):
                raw_val = raw_val.strip().lower() in ("true", "1")
            else:
                raise ValidationError(f"Visibility for '{key}' must be a boolean")
        clean[key] = raw_val
    clean["updated_at"] = _utc_now()
    database = get_db()
    database["settings"].update_one(
        {"_id": "homepage_visibility"},
        {"$set": clean},
        upsert=True,
    )
    _bump_metadata_epoch()
    return get_homepage_visibility()


def _normalize_footer_section(raw_section: str) -> str:
    sec = (raw_section or "").strip().lower()
    if sec not in FOOTER_SECTION_LABELS:
        raise ValidationError("Invalid section. Choose contact, privacy, or terms.")
    return sec


def get_info_pages_meta() -> dict[str, dict[str, str]]:
    """Return editable headings, subtitles, and contact info for info pages."""
    database = get_db()
    stored = database["settings"].find_one({"_id": "info_pages_meta"}) or {}
    out: dict[str, dict[str, str]] = {}
    for sec, defaults in DEFAULT_INFO_PAGE_META.items():
        saved_sec = stored.get(sec)
        merged: dict[str, str] = {}
        for key, default_val in defaults.items():
            if isinstance(saved_sec, dict) and key in saved_sec and saved_sec[key] is not None:
                merged[key] = str(saved_sec[key]).strip()
            else:
                merged[key] = default_val
        out[sec] = merged
    return out


def update_info_page_meta(section: str, updates: dict[str, Any]) -> dict[str, str]:
    """Update editable heading, subtitle, and contact fields for one section."""
    sec = _normalize_footer_section(section)
    if not isinstance(updates, dict):
        raise ValidationError("Update payload must be an object.")
    defaults = DEFAULT_INFO_PAGE_META[sec]
    max_lens = {
        "eyebrow": 60,
        "title": 80,
        "subtitle": 400,
        "email": 120,
        "phone": 40,
        "whatsapp": 80,
        "hours": 140,
        "address": 240,
    }
    current = get_info_pages_meta()[sec]
    clean_sec: dict[str, str] = dict(current)
    for key in defaults:
        if key not in updates:
            continue
        val = str(updates[key] or "").strip()[: max_lens.get(key, 200)]
        if key == "title" and len(val) < 2:
            raise ValidationError("Page title must be at least 2 characters.")
        clean_sec[key] = val

    database = get_db()
    database["settings"].update_one(
        {"_id": "info_pages_meta"},
        {"$set": {sec: clean_sec, "updated_at": _utc_now()}},
        upsert=True,
    )
    return clean_sec


def _doc_to_footer_point(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    if doc is None:
        return None
    sec = str(doc.get("section") or "contact").strip().lower()
    if sec not in FOOTER_SECTION_LABELS:
        sec = "contact"
    return {
        "id": int(doc["id"]),
        "section": sec,
        "section_label": FOOTER_SECTION_LABELS[sec],
        "label": str(doc.get("label") or "").strip(),
        "text": str(doc.get("text") or "").strip(),
        "created_by": doc.get("created_by", "Admin"),
        "created_at": doc["created_at"],
        "updated_at": doc.get("updated_at") or doc["created_at"],
    }


def _ensure_default_footer_points(database: Database) -> None:
    """Seed initial contact, privacy policy, and terms points once on first use."""
    marker = database["counters"].find_one({"_id": "footer_points_seeded"})
    if marker is not None:
        return
    col = database["footer_points"]
    if col.count_documents({}, limit=1) == 0:
        now_iso = _utc_now()
        for sec, label, text in DEFAULT_FOOTER_POINTS:
            pid = _next_seq(database, "footer_points")
            col.insert_one(
                {
                    "id": pid,
                    "section": sec,
                    "label": label,
                    "text": text,
                    "created_by": "System",
                    "created_at": now_iso,
                    "updated_at": now_iso,
                }
            )
    database["counters"].update_one(
        {"_id": "footer_points_seeded"},
        {"$set": {"seeded": True}},
        upsert=True,
    )


def list_footer_points(section: str | None = None) -> list[dict[str, Any]]:
    """Return footer info/policy points, optionally filtered by section."""
    database = get_db()
    _ensure_default_footer_points(database)
    query: dict[str, Any] = {}
    if section is not None and str(section).strip():
        query["section"] = _normalize_footer_section(section)
    docs = list(database["footer_points"].find(query).sort("id", ASCENDING))
    clean = [_doc_to_footer_point(d) for d in docs]
    return [item for item in clean if item is not None]


def create_footer_point(
    section: str,
    text: str,
    label: str = "",
    created_by: str = "Admin",
) -> dict[str, Any]:
    """Add a Contact Details, Privacy Policy, or Terms point in MongoDB."""
    clean_sec = _normalize_footer_section(section)
    clean_text = (text or "").strip()[:1200]
    if len(clean_text) < 3:
        raise ValidationError("Point text must be at least 3 characters")
    clean_label = (label or "").strip()[:80]
    clean_author = (created_by or "").strip() or "Admin"

    database = get_db()
    _ensure_default_footer_points(database)
    pid = _next_seq(database, "footer_points")
    now_iso = _utc_now()
    doc = {
        "id": pid,
        "section": clean_sec,
        "label": clean_label,
        "text": clean_text,
        "created_by": clean_author,
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    database["footer_points"].insert_one(doc)
    return _doc_to_footer_point(doc)  # type: ignore[return-value]


def update_footer_point(
    point_id: int,
    *,
    section: str | None = None,
    text: str,
    label: str = "",
) -> dict[str, Any] | None:
    """Update an existing footer info/policy point by ID."""
    clean_text = (text or "").strip()[:1200]
    if len(clean_text) < 3:
        raise ValidationError("Point text must be at least 3 characters")
    clean_label = (label or "").strip()[:80]
    updates: dict[str, Any] = {
        "label": clean_label,
        "text": clean_text,
        "updated_at": _utc_now(),
    }
    if section is not None and str(section).strip():
        updates["section"] = _normalize_footer_section(section)

    database = get_db()
    _ensure_default_footer_points(database)
    updated = database["footer_points"].find_one_and_update(
        {"id": int(point_id)},
        {"$set": updates},
        return_document=ReturnDocument.AFTER,
    )
    return _doc_to_footer_point(updated)


def delete_footer_point(point_id: int) -> bool:
    """Delete a footer info/policy point by ID."""
    database = get_db()
    _ensure_default_footer_points(database)
    res = database["footer_points"].delete_one({"id": int(point_id)})
    return res.deleted_count > 0


def _doc_to_feedback(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    if doc is None:
        return None
    cat = str(doc.get("category") or "general").strip().lower()
    if cat not in FEEDBACK_CATEGORY_LABELS:
        cat = "general"
    status = str(doc.get("status") or "new").strip().lower()
    if status not in VALID_FEEDBACK_STATUSES:
        status = "new"
    return {
        "id": int(doc["id"]),
        "user_id": int(doc["user_id"]) if doc.get("user_id") is not None else None,
        "name": str(doc.get("name") or "Anonymous").strip() or "Anonymous",
        "contact": str(doc.get("contact") or "").strip(),
        "category": cat,
        "category_label": FEEDBACK_CATEGORY_LABELS[cat],
        "rating": max(1, min(5, int(doc.get("rating") or 5))),
        "message": str(doc.get("message") or "").strip(),
        "status": status,
        "created_at": doc["created_at"],
        "updated_at": doc.get("updated_at") or doc["created_at"],
    }


def create_feedback(
    *,
    user_id: int | None = None,
    name: str = "",
    contact: str = "",
    category: str = "general",
    rating: Any = 5,
    message: str = "",
) -> dict[str, Any]:
    """Store a user feedback submission in MongoDB."""
    clean_cat = (category or "general").strip().lower()
    if clean_cat not in FEEDBACK_CATEGORY_LABELS:
        raise ValidationError("Please choose a valid feedback category.")
    try:
        clean_rating = int(rating)
    except (TypeError, ValueError) as exc:
        raise ValidationError("Rating must be between 1 and 5.") from exc
    if clean_rating < 1 or clean_rating > 5:
        raise ValidationError("Rating must be between 1 and 5.")
    clean_msg = (message or "").strip()[:1500]
    if len(clean_msg) < 5:
        raise ValidationError("Feedback message must be at least 5 characters.")
    clean_name = (name or "").strip()[:80] or "Anonymous"
    clean_contact = (contact or "").strip()[:120]

    database = get_db()
    fb_id = _next_seq(database, "feedbacks")
    now_iso = _utc_now()
    doc = {
        "id": fb_id,
        "user_id": int(user_id) if user_id is not None else None,
        "name": clean_name,
        "contact": clean_contact,
        "category": clean_cat,
        "rating": clean_rating,
        "message": clean_msg,
        "status": "new",
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    database["feedbacks"].insert_one(doc)
    return _doc_to_feedback(doc)  # type: ignore[return-value]


def list_feedbacks() -> list[dict[str, Any]]:
    """Return user feedbacks ordered with new submissions first, then newest."""
    database = get_db()
    docs = list(database["feedbacks"].find({}))
    items = [_doc_to_feedback(d) for d in docs]
    clean = [item for item in items if item is not None]
    clean.sort(key=lambda f: (0 if f["status"] == "new" else 1, -f["id"]))
    return clean


def update_feedback_status(feedback_id: int, status: str) -> bool:
    """Update a feedback item status to 'new' or 'reviewed'."""
    clean_status = (status or "").strip().lower()
    if clean_status not in VALID_FEEDBACK_STATUSES:
        raise ValidationError("Invalid feedback status")
    database = get_db()
    res = database["feedbacks"].update_one(
        {"id": int(feedback_id)},
        {"$set": {"status": clean_status, "updated_at": _utc_now()}},
    )
    return res.matched_count > 0


def delete_feedback(feedback_id: int) -> bool:
    """Delete a feedback entry by ID."""
    database = get_db()
    res = database["feedbacks"].delete_one({"id": int(feedback_id)})
    return res.deleted_count > 0


# ---------------------------------------------------------------------------
# Papers & Images JSON Snapshot Export / Idempotent Database Sync
# ---------------------------------------------------------------------------

DEFAULT_SYNC_DATA_DIR = Path(__file__).resolve().parent / "data"
PAPERS_SNAPSHOT_FILENAME = "papers.json"
IMAGES_SNAPSHOT_FILENAME = "images.json"


def _resolve_sync_dir(data_dir: Path | str | None = None) -> Path:
    return Path(data_dir) if data_dir is not None else DEFAULT_SYNC_DATA_DIR


def _normalize_paper_for_sync(doc: dict[str, Any]) -> dict[str, Any]:
    """Return a clean paper document stripped of _id with normalized ID, series key, and count."""
    if "id" not in doc:
        raise ValidationError("Paper document is missing required 'id' field.")
    try:
        pid = int(doc["id"])
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"Invalid paper id: {doc.get('id')!r}") from exc

    clean = {k: v for k, v in doc.items() if k != "_id"}
    clean["id"] = pid
    series_key = str(clean.get("_series_key") or clean.get("series") or "cce").strip().lower()
    if not series_key:
        series_key = "cce"
    clean["_series_key"] = series_key
    clean["series"] = str(clean.get("series") or series_key).strip().lower() or series_key
    questions = clean.get("questions") or []
    clean["question_count"] = len(questions)
    return clean


def _paper_canonical_key(doc: dict[str, Any]) -> str:
    """Deterministic serialized representation for equality comparison during DB sync."""
    return json.dumps(
        _normalize_paper_for_sync(doc),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _atomic_write_json(target_path: Path, payload: dict[str, Any]) -> None:
    """Write JSON atomically via a sibling temporary file."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    raw_text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    fd, tmp_name = tempfile.mkstemp(
        dir=str(target_path.parent),
        prefix=f".{target_path.stem}_",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(raw_text)
        os.replace(tmp_path, target_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _read_snapshot_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValidationError(f"Invalid JSON in {path.name}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValidationError(f"Snapshot {path.name} must contain a JSON object.")
    return data


def _series_counts(papers: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for p in papers:
        key = str(p.get("_series_key") or p.get("series") or "cce").strip().lower()
        counts[key] = counts.get(key, 0) + 1
    return counts


def _apply_paper_sync_ops(
    col: Any,
    upserts: list[dict[str, Any]],
    stale_by_series: dict[str, list[int]],
) -> None:
    """Apply paper upserts and stale-ID pruning using bulk_write on PyMongo or direct calls on mongomock."""
    if not upserts and not stale_by_series:
        return
    use_bulk = type(col).__module__.startswith("pymongo.")
    if use_bulk:
        ops: list[Any] = [ReplaceOne({"id": p["id"]}, p, upsert=True) for p in upserts]
        for s_key, stale_ids in stale_by_series.items():
            if stale_ids:
                ops.append(DeleteMany({"_series_key": s_key, "id": {"$in": stale_ids}}))
        if ops:
            col.bulk_write(ops, ordered=False)
        return

    for p in upserts:
        col.replace_one({"id": p["id"]}, p, upsert=True)
    for s_key, stale_ids in stale_by_series.items():
        if stale_ids:
            col.delete_many({"_series_key": s_key, "id": {"$in": stale_ids}})


def _apply_image_sync_ops(col: Any, image_docs: list[dict[str, Any]]) -> None:
    """Apply image upserts using bulk_write on PyMongo or direct update_one on mongomock."""
    if not image_docs:
        return
    use_bulk = type(col).__module__.startswith("pymongo.")
    if use_bulk:
        ops = [
            UpdateOne({"filename": doc["filename"]}, {"$set": doc}, upsert=True)
            for doc in image_docs
        ]
        col.bulk_write(ops, ordered=False)
        return

    for doc in image_docs:
        col.update_one({"filename": doc["filename"]}, {"$set": doc}, upsert=True)


def _record_json_sync_event(
    database: Database,
    *,
    kind: str,
    entry: dict[str, Any],
) -> None:
    """Persist the latest Export or DB Sync summary and recent log history in settings."""
    meta = database["settings"].find_one({"_id": "json_sync_meta"}) or {}
    logs = list(meta.get("logs") or [])
    logs.insert(0, {"kind": kind, **entry})
    update_fields: dict[str, Any] = {
        "logs": logs[:15],
        "updated_at": _utc_now(),
    }
    if kind == "export":
        update_fields["last_export"] = entry
    elif kind == "sync":
        update_fields["last_sync"] = entry
    database["settings"].update_one(
        {"_id": "json_sync_meta"},
        {"$set": update_fields},
        upsert=True,
    )


def get_sync_snapshot_status(data_dir: Path | str | None = None) -> dict[str, Any]:
    """Return current DB counts, data/ JSON snapshot counts, and last export/sync logs."""
    sync_dir = _resolve_sync_dir(data_dir)
    papers_path = sync_dir / PAPERS_SNAPSHOT_FILENAME
    images_path = sync_dir / IMAGES_SNAPSHOT_FILENAME

    database = get_db()
    db_papers_docs = list(
        database["papers"].find(
            {}, {"_id": 0, "_series_key": 1, "series": 1, "question_count": 1}
        )
    )
    db_questions = sum(int(d.get("question_count") or 0) for d in db_papers_docs)
    db_images_count = int(database["images"].count_documents({}))

    snapshot_papers = 0
    snapshot_questions = 0
    snapshot_images = 0
    snapshot_by_series: dict[str, int] = {}
    exported_at = ""
    papers_file_bytes = 0
    images_file_bytes = 0
    snapshot_exists = papers_path.exists()

    if snapshot_exists:
        try:
            papers_file_bytes = int(papers_path.stat().st_size)
            pdata = _read_snapshot_json(papers_path)
            raw_list = pdata.get("papers") if isinstance(pdata.get("papers"), list) else []
            snapshot_papers = len(raw_list)
            raw_q_total = pdata.get("total_questions")
            if raw_q_total is not None:
                snapshot_questions = int(raw_q_total)
            else:
                snapshot_questions = sum(
                    int(p.get("question_count") or len(p.get("questions") or []))
                    for p in raw_list
                )
            snapshot_by_series = _series_counts(raw_list)
            exported_at = str(pdata.get("exported_at") or "")
        except (ValidationError, OSError, ValueError):
            snapshot_exists = False

    if images_path.exists():
        try:
            images_file_bytes = int(images_path.stat().st_size)
            idata = _read_snapshot_json(images_path)
            raw_imgs = idata.get("images") if isinstance(idata.get("images"), list) else []
            snapshot_images = len(raw_imgs)
            if not exported_at:
                exported_at = str(idata.get("exported_at") or "")
        except (ValidationError, OSError):
            pass

    meta = database["settings"].find_one({"_id": "json_sync_meta"}) or {}
    last_export = meta.get("last_export")
    if last_export is None and snapshot_exists:
        last_export = {
            "timestamp": exported_at,
            "actor": "",
            "papers_exported": snapshot_papers,
            "questions_exported": snapshot_questions,
            "images_exported": snapshot_images,
            "by_series": snapshot_by_series,
        }

    return {
        "data_dir": str(sync_dir),
        "db_papers": len(db_papers_docs),
        "db_questions": db_questions,
        "db_by_series": _series_counts(db_papers_docs),
        "db_images": db_images_count,
        "snapshot_exists": snapshot_exists,
        "images_snapshot_exists": images_path.exists(),
        "snapshot_papers": snapshot_papers,
        "snapshot_questions": snapshot_questions,
        "snapshot_by_series": snapshot_by_series,
        "snapshot_images": snapshot_images,
        "papers_file_bytes": papers_file_bytes,
        "images_file_bytes": images_file_bytes,
        "exported_at": exported_at,
        "last_export": last_export,
        "last_sync": meta.get("last_sync"),
        "recent_logs": list(meta.get("logs") or []),
    }


def export_papers_and_images_snapshot(
    data_dir: Path | str | None = None,
    *,
    actor_name: str = "",
) -> dict[str, Any]:
    """Export all MongoDB papers and binary images into data/papers.json and data/images.json."""
    sync_dir = _resolve_sync_dir(data_dir)
    database = get_db()
    exported_at = _utc_now()

    raw_papers = list(database["papers"].find({}))
    papers: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    for doc in raw_papers:
        norm = _normalize_paper_for_sync(doc)
        if norm["id"] in seen_ids:
            raise ValidationError(f"Duplicate paper id {norm['id']} detected during export.")
        seen_ids.add(norm["id"])
        papers.append(norm)
    papers.sort(key=lambda p: (p["_series_key"], p["id"]))

    raw_images = list(database["images"].find({}))
    images: list[dict[str, Any]] = []
    seen_files: set[str] = set()
    for doc in raw_images:
        clean_name = str(doc.get("filename") or "").strip().lstrip("/")
        if not clean_name or clean_name in seen_files:
            continue
        seen_files.add(clean_name)
        raw_bytes = bytes(doc.get("data") or b"")
        content_type = str(doc.get("content_type") or "image/png").strip() or "image/png"
        images.append(
            {
                "filename": clean_name,
                "content_type": content_type,
                "size": len(raw_bytes),
                "sha256": hashlib.sha256(raw_bytes).hexdigest(),
                "data_b64": base64.b64encode(raw_bytes).decode("ascii"),
            }
        )
    images.sort(key=lambda img: img["filename"])

    by_series = _series_counts(papers)
    total_questions = sum(int(p.get("question_count") or 0) for p in papers)
    papers_path = sync_dir / PAPERS_SNAPSHOT_FILENAME
    images_path = sync_dir / IMAGES_SNAPSHOT_FILENAME

    _atomic_write_json(
        papers_path,
        {
            "schema_version": 1,
            "exported_at": exported_at,
            "total_papers": len(papers),
            "total_questions": total_questions,
            "by_series": by_series,
            "papers": papers,
        },
    )
    _atomic_write_json(
        images_path,
        {
            "schema_version": 1,
            "exported_at": exported_at,
            "total_images": len(images),
            "images": images,
        },
    )

    export_entry = {
        "timestamp": exported_at,
        "actor": str(actor_name or "").strip(),
        "papers_exported": len(papers),
        "questions_exported": total_questions,
        "images_exported": len(images),
        "by_series": by_series,
        "papers_file_bytes": int(papers_path.stat().st_size),
        "images_file_bytes": int(images_path.stat().st_size),
    }
    _record_json_sync_event(database, kind="export", entry=export_entry)

    return {
        "papers_exported": len(papers),
        "questions_exported": total_questions,
        "images_exported": len(images),
        "by_series": by_series,
        "exported_at": exported_at,
        "papers_file_bytes": export_entry["papers_file_bytes"],
        "images_file_bytes": export_entry["images_file_bytes"],
        "papers_path": str(papers_path),
        "images_path": str(images_path),
        "last_export": export_entry,
    }


def _parse_and_validate_papers_snapshot(papers_path: Path) -> list[dict[str, Any]]:
    pdata = _read_snapshot_json(papers_path)
    raw_list = pdata.get("papers")
    if not isinstance(raw_list, list):
        raise ValidationError(f"{papers_path.name} is missing a valid 'papers' list.")

    incoming: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    for raw in raw_list:
        if not isinstance(raw, dict):
            raise ValidationError(f"{papers_path.name} contains a non-object paper entry.")
        norm = _normalize_paper_for_sync(raw)
        if norm["id"] in seen_ids:
            raise ValidationError(
                f"Duplicate paper id {norm['id']} in {papers_path.name}; aborting sync to prevent mismatch."
            )
        seen_ids.add(norm["id"])
        incoming.append(norm)
    return incoming


def _parse_and_validate_images_snapshot(images_path: Path) -> list[dict[str, Any]]:
    if not images_path.exists():
        return []
    idata = _read_snapshot_json(images_path)
    raw_list = idata.get("images")
    if not isinstance(raw_list, list):
        raise ValidationError(f"{images_path.name} is missing a valid 'images' list.")

    parsed: list[dict[str, Any]] = []
    seen_files: set[str] = set()
    for raw in raw_list:
        if not isinstance(raw, dict):
            raise ValidationError(f"{images_path.name} contains a non-object image entry.")
        fname = str(raw.get("filename") or "").strip().lstrip("/")
        if not fname:
            raise ValidationError(f"{images_path.name} contains an image without a filename.")
        if fname in seen_files:
            raise ValidationError(f"Duplicate image filename {fname!r} in {images_path.name}.")
        seen_files.add(fname)

        b64 = raw.get("data_b64")
        if not isinstance(b64, str):
            raise ValidationError(f"Image {fname!r} is missing base64 data.")
        try:
            raw_bytes = base64.b64decode(b64.encode("ascii"), validate=True)
        except (ValueError, binascii.Error) as exc:
            raise ValidationError(f"Corrupted base64 image data for {fname!r}: {exc}") from exc

        actual_sha = hashlib.sha256(raw_bytes).hexdigest()
        expected_sha = str(raw.get("sha256") or "").strip().lower()
        if expected_sha and expected_sha != actual_sha:
            raise ValidationError(f"Checksum mismatch for image {fname!r}; aborting sync.")

        content_type = str(raw.get("content_type") or "image/png").strip() or "image/png"
        parsed.append(
            {
                "filename": fname,
                "content_type": content_type,
                "raw_bytes": raw_bytes,
                "sha256": actual_sha,
            }
        )
    return parsed


def sync_papers_and_images_from_json(
    data_dir: Path | str | None = None,
    *,
    prune_series_stale: bool = True,
    actor_name: str = "",
) -> dict[str, Any]:
    """Idempotently sync data/papers.json and data/images.json into MongoDB without recreating matching records."""
    sync_dir = _resolve_sync_dir(data_dir)
    papers_path = sync_dir / PAPERS_SNAPSHOT_FILENAME
    images_path = sync_dir / IMAGES_SNAPSHOT_FILENAME

    if not papers_path.exists():
        raise FileNotFoundError(
            f"Snapshot file not found: {papers_path}. Click 'Export DB to JSON' first."
        )

    # Validate snapshots completely before modifying MongoDB
    incoming_papers = _parse_and_validate_papers_snapshot(papers_path)
    incoming_images = _parse_and_validate_images_snapshot(images_path)

    database = get_db()
    _ensure_indexes(database)

    existing_papers_by_id: dict[int, dict[str, Any]] = {
        int(doc["id"]): doc for doc in database["papers"].find({})
    }
    paper_upserts: list[dict[str, Any]] = []
    papers_created = 0
    papers_updated = 0
    papers_unchanged = 0
    incoming_all_ids: set[int] = set()
    synced_series_keys: set[str] = set()

    for inc in incoming_papers:
        pid = inc["id"]
        incoming_all_ids.add(pid)
        synced_series_keys.add(inc["_series_key"])
        existing = existing_papers_by_id.get(pid)
        if existing is None:
            paper_upserts.append(inc)
            papers_created += 1
        elif _paper_canonical_key(existing) == _paper_canonical_key(inc):
            papers_unchanged += 1
        else:
            paper_upserts.append(inc)
            papers_updated += 1

    stale_by_series: dict[str, list[int]] = {}
    papers_removed = 0
    if prune_series_stale and synced_series_keys:
        for pid, doc in existing_papers_by_id.items():
            s_key = str(doc.get("_series_key") or doc.get("series") or "cce").strip().lower()
            if s_key in synced_series_keys and pid not in incoming_all_ids:
                stale_by_series.setdefault(s_key, []).append(pid)
                papers_removed += 1

    existing_images_by_name: dict[str, dict[str, Any]] = {
        str(doc.get("filename") or "").strip().lstrip("/"): doc
        for doc in database["images"].find({})
    }
    image_upserts: list[dict[str, Any]] = []
    images_created = 0
    images_updated = 0
    images_unchanged = 0

    for item in incoming_images:
        fname = item["filename"]
        existing = existing_images_by_name.get(fname)
        db_img_doc = {
            "filename": fname,
            "content_type": item["content_type"],
            "data": Binary(item["raw_bytes"]),
            "size": len(item["raw_bytes"]),
        }
        if existing is None:
            image_upserts.append(db_img_doc)
            images_created += 1
        else:
            ex_bytes = bytes(existing.get("data") or b"")
            ex_sha = hashlib.sha256(ex_bytes).hexdigest()
            ex_type = str(existing.get("content_type") or "image/png").strip() or "image/png"
            if ex_type == item["content_type"] and ex_sha == item["sha256"]:
                images_unchanged += 1
            else:
                image_upserts.append(db_img_doc)
                images_updated += 1

    _apply_paper_sync_ops(database["papers"], paper_upserts, stale_by_series)
    _apply_image_sync_ops(database["images"], image_upserts)

    final_by_series = _series_counts(incoming_papers)
    questions_in_snapshot = sum(int(p.get("question_count") or 0) for p in incoming_papers)
    total_papers_in_db = int(database["papers"].count_documents({}))
    total_images_in_db = int(database["images"].count_documents({}))
    synced_at = _utc_now()

    sync_entry = {
        "timestamp": synced_at,
        "actor": str(actor_name or "").strip(),
        "papers_created": papers_created,
        "papers_updated": papers_updated,
        "papers_unchanged": papers_unchanged,
        "papers_removed": papers_removed,
        "questions_in_snapshot": questions_in_snapshot,
        "total_papers_in_db": total_papers_in_db,
        "images_created": images_created,
        "images_updated": images_updated,
        "images_unchanged": images_unchanged,
        "total_images_in_db": total_images_in_db,
        "by_series": final_by_series,
    }
    _record_json_sync_event(database, kind="sync", entry=sync_entry)
    _bump_cache_epoch()

    return {
        "synced_at": synced_at,
        "papers_created": papers_created,
        "papers_updated": papers_updated,
        "papers_unchanged": papers_unchanged,
        "papers_removed": papers_removed,
        "questions_in_snapshot": questions_in_snapshot,
        "total_papers_in_db": total_papers_in_db,
        "images_created": images_created,
        "images_updated": images_updated,
        "images_unchanged": images_unchanged,
        "total_images_in_db": total_images_in_db,
        "by_series": final_by_series,
        "last_sync": sync_entry,
    }
