"""Reusable deterministic legal dictionary and extractors.

Used before any LLM call: Act aliases, reporter abbreviations, citation
detection, section identification, court-normalisation and basic metadata
extraction. Outputs are deterministic clues; they never create approvals or
verified legal claims.
"""

from __future__ import annotations

import re
import unicodedata

ACT_ALIASES = {
    "indian contract act": {"instrument_id": "IN_CEN_1872_09", "year": 1872, "short": "ICA"},
    "indian contract act, 1872": {"instrument_id": "IN_CEN_1872_09", "year": 1872, "short": "ICA"},
    "contract act": {"instrument_id": "IN_CEN_1872_09", "year": 1872, "short": "ICA"},
    "ica 1872": {"instrument_id": "IN_CEN_1872_09", "year": 1872, "short": "ICA"},
    "ica": {"instrument_id": "IN_CEN_1872_09", "year": 1872, "short": "ICA"},
    "act 9 of 1872": {"instrument_id": "IN_CEN_1872_09", "year": 1872, "short": "ICA"},
    "sale of goods act": {"instrument_id": None, "year": 1930, "short": "SOGA"},
    "specific relief act": {"instrument_id": None, "year": 1963, "short": "SRA"},
    "limitation act": {"instrument_id": None, "year": 1963, "short": "LA"},
    "arbitration act": {"instrument_id": None, "year": 1940, "short": "ARB_1940"},
    "arbitration and conciliation act": {"instrument_id": None, "year": 1996, "short": "AACA"},
    "code of civil procedure": {"instrument_id": None, "year": 1908, "short": "CPC"},
    "cpc": {"instrument_id": None, "year": 1908, "short": "CPC"},
    "indian penal code": {"instrument_id": None, "year": 1860, "short": "IPC"},
    "bharatiya nyaya sanhita": {"instrument_id": None, "year": 2023, "short": "BNS"},
    "constitution of india": {"instrument_id": None, "year": 1950, "short": "COI"},
    "indian evidence act": {"instrument_id": None, "year": 1872, "short": "IEA"},
}

REPORTER_ALIASES = {
    "AIR": "All India Reporter",
    "SCR": "Supreme Court Reports",
    "SCC": "Supreme Court Cases",
    "SCC OnLine": "SCC OnLine",
    "ILR": "Indian Law Reports",
    "IA": "Indian Appeals",
    "CWN": "Calcutta Weekly Notes",
    "MLJ": "Madras Law Journal",
    "All ER": "All England Law Reports",
    "K.B.": "King's Bench",
    "A.C.": "Appeal Cases",
}

COURT_ALIASES = {
    "supreme court of india": "Supreme Court of India",
    "supreme court": "Supreme Court of India",
    "privy council": "Privy Council",
    "allahabad high court": "Allahabad High Court",
    "madras high court": "Madras High Court",
    "calcutta high court": "Calcutta High Court",
    "bombay high court": "Bombay High Court",
}

CITATION_PATTERNS = (
    ("AIR", re.compile(r"\bAIR\s+(?:19|20)\d{2}\s+[A-Z][A-Za-z]{0,12}\.?\s+\d+\b")),
    ("SCR", re.compile(r"(?:\(|\[)\s*(?:19|20)\d{2}\s*(?:\)|\])\s*\d+\s*S\.?\s*C\.?\s*R\.?\s*\d+")),
    ("SCC", re.compile(r"(?:\(|\[)\s*(?:19|20)\d{2}\s*(?:\)|\])\s*\d+\s*S\.?\s*C\.?\s*C\.?\s*\d+")),
    ("SCC_ONLINE", re.compile(r"\b(?:19|20)\d{2}\s*SCC\s*OnLine\s*[A-Za-z]+\s*\d+\b")),
    ("INSC", re.compile(r"\b(?:19|20)\d{2}\s*INSC\s*\d+\b")),
    ("ILR", re.compile(r"\bILR\s*\d+\s+[A-Za-z]+\s+\d+\b")),
    ("ILR_ALT", re.compile(r"\(\s*(?:18|19|20)\d{2}\s*\)\s*ILR\s*\d+\s+[A-Za-z]+\s+\d+")),
)

SECTION_RE = re.compile(
    r"\b(?:Section|Sec\.?|S\.?)\s*(\d{1,3}[A-Za-z]?)\b", re.IGNORECASE
)
SECTION_RANGE_RE = re.compile(
    r"\bSections?\s*(\d{1,3}[A-Za-z]?)\s*(?:to|–|-|—)\s*(\d{1,3}[A-Za-z]?)\b",
    re.IGNORECASE,
)


def _norm(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value or "").split())


def resolve_act(name: str):
    key = _norm(name).casefold().strip(" .,")
    if key in ACT_ALIASES:
        return dict(ACT_ALIASES[key])
    return None


def normalize_court_name(value: str):
    """Controlled normalisation only; returns None for unknown official courts."""
    key = _norm(value).casefold()
    return COURT_ALIASES.get(key)


def extract_citations(text: str):
    found = {}
    normalized = _norm(text)
    for reporter, pattern in CITATION_PATTERNS:
        for match in pattern.finditer(normalized):
            value = _norm(match.group(0))
            year_match = re.search(r"(?:18|19|20)\d{2}", value)
            key = re.sub(r"[^a-z0-9]+", "", value.casefold())
            if not key:
                continue
            found.setdefault(
                key,
                {
                    "value": value,
                    "reporter": "SCC_OnLine" if reporter == "SCC_ONLINE" else
                                ("ILR" if reporter.startswith("ILR") else reporter),
                    "reporter_full": REPORTER_ALIASES.get(
                        "SCC OnLine" if reporter == "SCC_ONLINE" else reporter, reporter
                    ),
                    "year": int(year_match.group(0)) if year_match else None,
                },
            )
    return sorted(found.values(), key=lambda item: (item["year"] or 0, item["value"]))


def identify_sections(text: str, instrument_id: str = "IN_CEN_1872_09"):
    normalized = _norm(text)
    numbers = []
    for match in SECTION_RANGE_RE.finditer(normalized):
        start = match.group(1).upper()
        end = match.group(2).upper()
        try:
            if start.rstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ").isdigit() and end.rstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ").isdigit():
                lo, hi = int(re.sub(r"\D", "", start)), int(re.sub(r"\D", "", end))
                if 0 < hi - lo <= 50:
                    numbers.extend(str(n) for n in range(lo, hi + 1))
        except ValueError:
            pass
    for match in SECTION_RE.finditer(normalized):
        numbers.append(match.group(1).upper())
    ids = sorted({f"{instrument_id}:S{n}" for n in numbers})
    return ids


def extract_metadata(text: str):
    normalized = _norm(text)
    citations = extract_citations(text)
    acts = []
    lowered = normalized.casefold()
    for alias, value in ACT_ALIASES.items():
        if re.search(r"\b" + re.escape(alias) + r"\b", lowered):
            acts.append(value["short"])
    courts = sorted({
        canonical for key, canonical in COURT_ALIASES.items()
        if re.search(r"\b" + re.escape(key) + r"\b", lowered)
    })
    dates = re.findall(
        r"\b\d{1,2}(?:st|nd|rd|th)?\s+(?:January|February|March|April|May|June|July|"
        r"August|September|October|November|December)\s*,?\s*(?:18|19|20)\d{2}\b",
        normalized,
    )
    return {
        "courts": courts,
        "citations": citations,
        "acts": sorted(set(acts)),
        "date_phrases": dates[:10],
        "sections": identify_sections(text),
    }


def detect_duplicate_judgments(records):
    """Deterministic duplicate candidates from normalized citations/titles."""
    buckets = {}
    for record in records:
        keys = []
        for citation in record.get("citations") or []:
            value = citation.get("value") if isinstance(citation, dict) else citation
            if value:
                keys.append("cite:" + re.sub(r"[^a-z0-9]+", "", _norm(str(value)).casefold()))
        title = record.get("title")
        year = record.get("decision_year")
        if title and year:
            keys.append("title:" + re.sub(r"[^a-z0-9]+", "", _norm(str(title)).casefold()) + f":{year}")
        for key in keys:
            buckets.setdefault(key, set()).add(record.get("case_id") or record.get("id"))
    return {
        key: sorted(cid for cid in ids if cid)
        for key, ids in buckets.items()
        if len({cid for cid in ids if cid}) > 1
    }
