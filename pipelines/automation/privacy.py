"""Deterministic privacy screening for outbound model requests.

Public court judgments sometimes carry contact details, identifiers or sealed
material. Before any text leaves the host, known sensitive patterns are replaced
with stable local placeholders; the local mapping can restore the exact evidence
for validation. Documents carrying sealed/confidential or especially sensitive
content are blocked from transmission instead of being altered.
"""

from __future__ import annotations

import re
from copy import deepcopy
from collections import Counter

PLACEHOLDER = "__LG_REDACTED_{category}_{index}__"

# (category, pattern) - values are replaced with placeholders.
IDENTIFIERS = (
    ("EMAIL", re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b")),
    ("PHONE", re.compile(r"(?<!\d)(?:\+91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")),
    ("AADHAAR", re.compile(r"(?<!\d)\d{4}[ -]\d{4}[ -]\d{4}(?!\d)")),
    ("PAN", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")),
    ("ACCOUNT", re.compile(r"(?<!\d)\d{10,18}(?!\d)")),
)
DOB_PATTERN = re.compile(
    r"(?i)(?P<prefix>\b(?:date of birth|d\.?o\.?b\.?|born on)\s*(?:is|:|on)?\s*)"
    r"(?P<value>\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4}|\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]+[\s,]+\d{4})"
)
# Whole-document blockers: these are not safely pseudonymisable by pattern.
BLOCKERS = (
    ("SEALED_OR_CONFIDENTIAL", re.compile(
        r"(?i)\b(?:in camera|sealed cover|sealed envelope|not for publication|"
        r"privileged communication|restricted document|redacted version)\b"
    )),
    ("SENSITIVE_PERSONAL", re.compile(
        r"(?i)\b(?:sexual assault|rape|outraging the modesty|juvenile|minor victim|"
        r"child victim|victim of sexual)\b"
    )),
)


class ScreenBlocked(ValueError):
    """The document must stay local and be flagged for human inspection."""

    def __init__(self, categories):
        self.code = "PRIVACY_BLOCKED"
        self.categories = sorted(set(categories))
        super().__init__(f"{self.code}: {','.join(self.categories)}")


class Screen:
    """Local, reversible mapping for one document packet."""

    def __init__(self, mapping: dict[str, str], counts: dict[str, int]):
        self.mapping = mapping  # placeholder -> original text
        self.counts = counts
        self.reverse = {original: placeholder for placeholder, original in mapping.items()}
        self.blocked: list[str] = []

    @property
    def redactions(self) -> int:
        return sum(self.counts.values())

    def restore_text(self, text: str) -> str:
        for placeholder, original in self.mapping.items():
            if placeholder in text:
                text = text.replace(placeholder, original)
        return text

    def scrub_text(self, text: str) -> str:
        # Longest originals first so overlapping spans prefer the longest match.
        for original in sorted(self.reverse, key=len, reverse=True):
            if original in text:
                text = text.replace(original, self.reverse[original])
        return text

    def restore(self, value):
        if isinstance(value, str):
            return self.restore_text(value)
        if isinstance(value, list):
            return [self.restore(item) for item in value]
        if isinstance(value, dict):
            return {key: self.restore(item) for key, item in value.items()}
        return value

    def scrub(self, value):
        if isinstance(value, str):
            return self.scrub_text(value)
        if isinstance(value, list):
            return [self.scrub(item) for item in value]
        if isinstance(value, dict):
            return {key: self.scrub(item) for key, item in value.items()}
        return value


def _scan_for_blockers(text: str) -> list[str]:
    found = []
    for category, pattern in BLOCKERS:
        if pattern.search(text):
            found.append(category)
    return found


def screen_packet(packet: dict) -> Screen:
    """Return a Screen; raise ScreenBlocked if the document cannot be sent safely."""
    pages = packet.get("pages")
    if not isinstance(pages, list) or not pages:
        raise ScreenBlocked(["INVALID_PACKET"])
    texts = [page.get("text") if isinstance(page, dict) else None for page in pages]
    if any(not isinstance(text, str) for text in texts):
        raise ScreenBlocked(["INVALID_PACKET"])
    joined = "\n".join(texts)
    blockers = _scan_for_blockers(joined)
    if blockers:
        raise ScreenBlocked(blockers)

    mapping: dict[str, str] = {}
    counts: Counter[str] = Counter()
    placeholder_for: dict[tuple[str, str], str] = {}

    def placeholder(category: str, value: str) -> str:
        key = (category, value)
        if key not in placeholder_for:
            counts[category] += 1
            token = PLACEHOLDER.format(category=category, index=counts[category])
            placeholder_for[key] = token
            mapping[token] = value
        return placeholder_for[key]

    def scrub_text(text: str) -> str:
        def dob(match: re.Match) -> str:
            return match.group("prefix") + placeholder("DOB", match.group("value"))

        text = DOB_PATTERN.sub(dob, text)
        for category, pattern in IDENTIFIERS:
            text = pattern.sub(lambda match, cat=category: placeholder(cat, match.group(0)), text)
        return text

    screened = deepcopy(packet)
    for page in screened["pages"]:
        page["text"] = scrub_text(page["text"])
    # The hints and identifiers are public registry fields, but scrub them too so
    # a stray sensitive value cannot travel in metadata.
    for field in ("registry_hint", "index_hint"):
        if field in screened:
            screened[field] = scrub_field(screened[field], placeholder)
    screen = Screen(mapping, dict(counts))
    screen.screened_packet = screened
    # Scrub function used for the outer packet object on restore/scrub calls.
    return screen


def scrub_field(value, placeholder_factory):
    if isinstance(value, str):
        def dob(match: re.Match) -> str:
            return match.group("prefix") + placeholder_factory("DOB", match.group("value"))

        value = DOB_PATTERN.sub(dob, value)
        for category, pattern in IDENTIFIERS:
            value = pattern.sub(lambda match, cat=category: placeholder_factory(cat, match.group(0)), value)
        return value
    if isinstance(value, list):
        return [scrub_field(item, placeholder_factory) for item in value]
    if isinstance(value, dict):
        return {key: scrub_field(item, placeholder_factory) for key, item in value.items()}
    return value


def packet_for_model(packet: dict) -> tuple[dict, Screen]:
    """Screen a packet and return the scrubbed copy plus its Screen."""
    screen = screen_packet(packet)
    return screen.screened_packet, screen
