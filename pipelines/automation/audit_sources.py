"""Source-boundary and substantive-evidence guards for new indexed processing.

Historical receipts remain replayable through audit_replay; these checks govern
only new writer/auditor/repair validation and never mutate stored answers.
"""
from __future__ import annotations

import re

# Deterministic, independently verifiable judgment headings.  Whitespace is
# flexible so that split headings, OCR spacing and line wrapping are handled
# without semantic guesswork.
_GAP = r"[\s\u200b-\u200d\ufeff]*"
_WGAP = r"[\s\u200b-\u200d\ufeff]+"
BODY = re.compile(
    r"(?i)(?<![A-Za-z])(?:JUDG(?:E)?MENT" + _GAP +
    r"(?:(?:/|&|AND)" + _GAP + r")?" + _GAP + r"ORDER|ORDER)" +
    _WGAP + r"OF" + _WGAP + r"(?:THE" + _WGAP + r")?SUPREME" +
    _WGAP + r"COURT(?![A-Za-z])"
    r"|(?<![A-Za-z])JUDG(?:E)?MENT" + _WGAP + r"OF" + _WGAP +
    r"(?:THE" + _WGAP + r")?SUPREME" + _WGAP + r"COURT(?![A-Za-z])"
)

# Reporter-generated material that is never substantive judicial support.
_REPORTER_PATTERNS = (
    ("RESULT_SUMMARY", re.compile(r"(?im)(?:^|\n)\s*result\s+of\s+the\s+case\s*:")),
    ("HEADNOTE_CREDIT", re.compile(r"(?im)(?:^|\n)\s*[†*]?\s*headnotes?\s+prepared\s+by\s*:")),
    ("SUBSEQUENT_JUDGMENT", re.compile(r"(?im)(?:^|\n)\s*(?:subsequent|second|further)\s+judgment\s*:")),
)

# Costs directions are kept distinct: no order, own-costs direction and an
# affirmative costs order.  Genuine silence is the absence of all three.
NO_COSTS = re.compile(r"(?:^|\s)\d{1,3}\.\s+no\s+order\s+as\s+to\s+costs\s*\.", re.I)
_COSTS_PATTERNS = (
    ("NO_ORDER_AS_TO_COSTS", re.compile(r"\bno\s+order\s+as\s+to\s+(?:the\s+)?costs?\b", re.I)),
    ("NO_ORDER_AS_TO_COSTS", re.compile(r"\bno\s+costs?\b", re.I)),
    ("PARTIES_BEAR_OWN_COSTS", re.compile(
        r"\b(?:each|both|all|either)\s+(?:the\s+)?(?:party|parties|petitioner|respondent|appellant)?\s*"
        r"(?:shall|will|would|to)?\s*bear\s+(?:their|its|his|her|own)(?:\s+own)?\s+costs?\b|"
        r"\bpart(?:y|ies)\s+(?:shall|will|would|to)\s+bear\s+(?:their|its|his|her|own)(?:\s+own)?\s+costs?\b", re.I)),
    ("EXPLICIT_COSTS_ORDER", re.compile(
        r"\b(?:petitioner|respondent|appellant|plaintiff|defendant|claimant)s?\s+"
        r"(?:shall|will|would|to)\s+(?:pay|bear)\b[^.;\n]{0,100}\bcosts?\b|"
        r"\b(?:petitioner|respondent|appellant|plaintiff|defendant|claimant)s?\s+"
        r"(?:was|were|is|are)\s+directed\s+to\s+(?:pay|bear)\b[^.;\n]{0,100}\bcosts?\b|"
        r"\bcosts?\s+(?:are|is|shall\s+be|be)\s+(?:awarded|allowed|ordered|imposed)\b|"
        r"\b(?:award|allow|order)(?:ed)?\s+(?:the\s+)?costs?\b|"
        r"\b(?:with|without)\s+costs?\b|\bcosts?\s+throughout\b", re.I)),
)
_QUOTED = re.compile(r"[“\"](.*?)[”\"]", re.S)


def _blocks(index):
    blocks = index.get("blocks") if isinstance(index, dict) else None
    return blocks if isinstance(blocks, list) else []


def boundary_info(index):
    """Return deterministic boundary classification without guessing.

    ``ok`` is true only for exactly one recognized judgment-body heading.  The
    result distinguishes wholly pre-body blocks, blocks overlapping the unique
    boundary marker, and wholly body blocks.
    """
    blocks = _blocks(index)
    text_parts, ranges = [], []
    pos = 0
    for block in blocks:
        text = block.get("text", "")
        if not isinstance(text, str):
            return {"ok": False, "reason": "INVALID_INDEX_TEXT", "marker_count": 0,
                    "before": set(), "prebody": set(), "mixed": set(), "body": set(),
                    "marker_start": None, "marker_end": None}
        text_parts.append(text)
        ranges.append((block, pos, pos + len(text)))
        pos += len(text)
    text = "".join(text_parts)
    matches = list(BODY.finditer(text))
    if len(matches) != 1:
        reason = "MISSING" if not matches else "AMBIGUOUS"
        return {
            "ok": False, "reason": reason, "marker_count": len(matches),
            "before": set(), "prebody": set(), "mixed": set(), "body": set(),
            "marker_start": None, "marker_end": None,
            "matches": [(m.start(), m.end(), m.group(0)) for m in matches],
        }
    marker = matches[0]
    prebody, mixed, body = set(), set(), set()
    legacy_before = set()
    for block, start, end in ranges:
        eid = block.get("evidence_id")
        if not isinstance(eid, str):
            continue
        if end <= marker.start():
            prebody.add(eid)
        elif start >= marker.end():
            body.add(eid)
        elif start <= marker.start() < end:
            # A block beginning with the boundary marker and then continuing
            # into body text has no reporter prefix and is body-only.  Any
            # substantive reporter prefix makes it a mixed block.  A marker
            # that continues into a later block, or has no body after it,
            # cannot establish body support by itself.
            local = marker.start() - start
            prefix = re.sub(r"[\W\d_]+", "", block.get("text", "")[:local])
            suffix = block.get("text", "")[max(0, marker.end() - start):]
            if marker.end() > end or len(prefix) >= 4 or not suffix.strip():
                mixed.add(eid)
            else:
                body.add(eid)
        else:
            # Block starts inside a split heading.  If it continues past the
            # marker with text, it is body; a heading-only fragment is not
            # substantive body support.
            suffix = block.get("text", "")[max(0, marker.end() - start):]
            if suffix.strip():
                body.add(eid)
            else:
                mixed.add(eid)
        if end <= marker.end():
            legacy_before.add(eid)
    return {
        "ok": True, "reason": None, "marker_count": 1,
        "marker_start": marker.start(), "marker_end": marker.end(),
        "before": legacy_before, "prebody": prebody, "mixed": mixed, "body": body,
        "ranges": {b.get("evidence_id"): (start, end) for b, start, end in ranges},
        "matches": [(marker.start(), marker.end(), marker.group(0))],
    }


def require_boundary(index):
    info = boundary_info(index)
    if not info["ok"]:
        raise ValueError("SOURCE_REVIEW_REQUIRED:JUDGMENT_BODY_BOUNDARY_REVIEW_REQUIRED:" + info["reason"])
    return info


def boundary(index):
    """Legacy read-only helper: returns the pre-marker block set or None.

    New validation paths must use boundary_info()/require_boundary().  Missing
    or duplicate headings intentionally return None here for compatibility
    with historical diagnostics, but guard()/require_body_quotes() hold.
    """
    info = boundary_info(index)
    return info["before"] if info["ok"] else None


def _block_by_id(index):
    return {b.get("evidence_id"): b for b in _blocks(index) if isinstance(b.get("evidence_id"), str)}


def _quote_location(info, index, offsets):
    """Classify a selected quote using its actual document offsets."""
    if not isinstance(offsets, (list, tuple)) or len(offsets) != 2:
        return "review"
    try:
        start, end = int(offsets[0]), int(offsets[1])
    except (TypeError, ValueError):
        return "review"
    if start < 0 or end <= start:
        return "review"
    overlapping = []
    for block in _blocks(index):
        bstart, bend = block.get("start"), block.get("end")
        if not isinstance(bstart, int) or not isinstance(bend, int):
            continue
        if start < bend and end > bstart:
            overlapping.append(block.get("evidence_id"))
    if not overlapping:
        return "review"
    kinds = set()
    for eid in overlapping:
        if eid in info["prebody"]:
            kinds.add("prebody")
        elif eid in info["mixed"]:
            kinds.add("mixed")
        elif eid in info["body"]:
            kinds.add("body")
        else:
            kinds.add("review")
    if kinds == {"body"}:
        return "body"
    if "mixed" in kinds or ("prebody" in kinds and "body" in kinds):
        return "mixed"
    if "prebody" in kinds:
        return "prebody"
    return "review"


def reporter_quotes(index, binding):
    info = require_boundary(index)
    claims = binding.get("claims", []) if isinstance(binding, dict) else []
    found = []
    for claim in claims:
        if not isinstance(claim, dict):
            continue
        if _quote_location(info, index, claim.get("quote_offsets")) == "prebody":
            found.append(claim.get("claim_id"))
    return found


def require_body_quotes(index, binding):
    info = require_boundary(index)
    claims = binding.get("claims", []) if isinstance(binding, dict) else []
    affected, mixed, review = [], [], []
    for claim in claims:
        if not isinstance(claim, dict):
            continue
        cid = claim.get("claim_id")
        location = _quote_location(info, index, claim.get("quote_offsets"))
        if location == "prebody":
            affected.append(cid)
        elif location == "mixed":
            mixed.append(cid)
        elif location != "body":
            review.append(cid)
    if affected:
        raise ValueError("SOURCE_REVIEW_REQUIRED:USE_JUDGMENT_BODY_FOR_PRIMARY_QUOTES:" + ",".join(str(x) for x in affected))
    if mixed:
        raise ValueError("SOURCE_REVIEW_REQUIRED:MIXED_BOUNDARY_BLOCK_QUOTE:" + ",".join(str(x) for x in mixed))
    if review:
        raise ValueError("SOURCE_REVIEW_REQUIRED:BOUNDARY_PASSAGE_REVIEW:" + ",".join(str(x) for x in review))


def _reporter_material(index, info):
    """Return pure reporter/result blocks and mixed-footer block metadata."""
    pure, mixed, spans = set(), set(), {}
    for block in _blocks(index):
        eid = block.get("evidence_id")
        if not isinstance(eid, str) or eid in info["prebody"]:
            continue
        text = block.get("text", "")
        found = []
        for name, pattern in _REPORTER_PATTERNS:
            for match in pattern.finditer(text):
                # Reporter credits/results are line-oriented; expand to the
                # complete line so trailing credit text is excluded too.  The
                # pattern's leading newline belongs to the separator, not the
                # line content.
                start_at = match.start()
                if start_at < len(text) and text[start_at] == "\n":
                    start_at += 1
                line_start = text.rfind("\n", 0, start_at) + 1
                line_end = text.find("\n", match.end())
                if line_end < 0:
                    line_end = len(text)
                found.append((name, line_start, line_end))
        if not found:
            continue
        spans[eid] = found
        remainder = list(text)
        for _, start, end in found:
            for i in range(start, min(end, len(remainder))):
                remainder[i] = " "
        rem = "".join(remainder)
        rem = re.sub(r"(?m)^\s*(?:\[\d{4}\]\s*\d+\s*S\.C\.R\.|Digital Supreme Court Reports|\d+\s*$|.*?S\.C\.R\.\s*$)", "", rem)
        substantive = re.sub(r"[\W\d_]+", "", rem)
        if len(substantive) < 20:
            pure.add(eid)
        else:
            mixed.add(eid)
    return pure, mixed, spans


def _quoted_precedent(index, info):
    """Heuristic reviewer signal for blocks dominated by quoted precedent."""
    quoted = set()
    for block in _blocks(index):
        eid = block.get("evidence_id")
        if not isinstance(eid, str) or eid not in info["body"]:
            continue
        text = block.get("text", "")
        quoted_chars = sum(len(m.group(1)) for m in _QUOTED.finditer(text))
        nonspace = len(re.sub(r"\s+", "", text))
        if nonspace >= 120 and quoted_chars / max(1, nonspace) >= 0.80:
            quoted.add(eid)
    return quoted


def costs_direction(index, info):
    """Find an express costs direction/posture; never infer from silence."""
    blocks = _blocks(index)
    text_parts, ranges = [], []
    pos = 0
    for block in blocks:
        text = block.get("text", "")
        text_parts.append(text)
        ranges.append((block, pos, pos + len(text)))
        pos += len(text)
    text = "".join(text_parts)
    start_at = info["marker_start"] if info["ok"] and info["marker_start"] is not None else 0
    found = []
    for status, pattern in _COSTS_PATTERNS:
        for match in pattern.finditer(text):
            if match.start() < start_at:
                continue
            eid = None
            local_start = None
            for block, bstart, bend in ranges:
                if bstart <= match.start() < bend:
                    eid = block.get("evidence_id")
                    local_start = match.start() - bstart
                    break
            found.append({"status": status, "evidence_id": eid, "start": match.start(),
                          "end": match.end(), "text": match.group(0),
                          "local_start": local_start})
    out, seen = [], set()
    for item in sorted(found, key=lambda x: (x["start"], x["end"])):
        key = (item["status"], item["start"], item["end"])
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    status = "SILENCE"
    for preferred in ("NO_ORDER_AS_TO_COSTS", "PARTIES_BEAR_OWN_COSTS", "EXPLICIT_COSTS_ORDER"):
        if any(x["status"] == preferred for x in out):
            status = preferred
            break
    return {"status": status, "matches": out,
            "evidence_ids": sorted({x["evidence_id"] for x in out if x["evidence_id"]})}


def _dedupe(items):
    seen, out = set(), []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def inspect(index, binding, answer):
    """Return deterministic source-review holds; diagnostic only."""
    info = boundary_info(index)
    holds, mixed_labels, excluded_material = [], [], []
    if not info["ok"]:
        holds.append("JUDGMENT_BODY_BOUNDARY_REVIEW_REQUIRED:" + info["reason"])
        return {
            "holds": holds, "mixed": [], "marker_found": False,
            "final_no_costs_cue": False, "costs": {"status": "REVIEW_REQUIRED",
                                                   "matches": [], "evidence_ids": []},
            "boundary": {"ok": False, "reason": info["reason"], "marker_count": info["marker_count"]},
            "reporter_material": [], "quoted_precedent": [],
        }
    pure_footer, mixed_footer, footer_spans = _reporter_material(index, info)
    excluded_material = sorted(pure_footer)
    quoted_blocks = _quoted_precedent(index, info)
    by_id = {c.get("claim_id"): c for c in (binding.get("claims", []) if isinstance(binding, dict) else [])
             if isinstance(c, dict)}
    before, mixed_ids = info["prebody"], info["mixed"]

    def inspect_refs(label, ids):
        if not isinstance(ids, list) or not ids:
            return
        ids = [x for x in ids if isinstance(x, str)]
        if not ids:
            return
        if any(x in pure_footer for x in ids):
            holds.append("NONJUDICIAL_MATERIAL:" + label)
            excluded_material.extend(x for x in ids if x in pure_footer)
        # Mixed-footer blocks retain substantive judicial text; the footer
        # spans are excluded from selected quotes and kept as reviewer signal.
        # Only wholly non-judicial footer blocks are rejected above.
        if any(x in mixed_ids for x in ids):
            mixed_labels.append(label)
            holds.append("MIXED_BOUNDARY_BLOCK:" + label)
        pre = set(ids) & before
        bod = set(ids) & info["body"]
        if pre and not bod and not (set(ids) & mixed_ids):
            holds.append("PREAMBLE_ONLY:" + label)
        if quoted_blocks and set(ids).issubset(quoted_blocks):
            holds.append("QUOTED_PRECEDENT_REVIEW:" + label)

    for cid, claim in by_id.items():
        ids = claim.get("evidence_ids") or []
        inspect_refs("writer." + cid, ids)
        location = _quote_location(info, index, claim.get("quote_offsets"))
        if location == "prebody":
            holds.append("USE_JUDGMENT_BODY_FOR_PRIMARY_QUOTES:" + cid)
        elif location == "mixed":
            mixed_labels.append("writer." + cid)
            holds.append("MIXED_BOUNDARY_BLOCK_QUOTE:" + cid)
        elif location != "body":
            holds.append("BOUNDARY_PASSAGE_REVIEW:" + cid)
        if isinstance(claim.get("quote_offsets"), (list, tuple)) and len(claim["quote_offsets"]) == 2:
            qs, qe = claim["quote_offsets"]
            for block_id, spans in footer_spans.items():
                block = _block_by_id(index).get(block_id)
                if not block:
                    continue
                for _, fs, fe in spans:
                    if isinstance(block.get("start"), int) and block.get("start") + fs < qe and block.get("start") + fe > qs:
                        holds.append("NONJUDICIAL_QUOTE:" + cid)
        if claim.get("quote_offsets"):
            overlap = [b.get("evidence_id") for b in _blocks(index)
                       if isinstance(b.get("start"), int) and b.get("end", 0) > claim["quote_offsets"][0]
                       and b.get("start", 0) < claim["quote_offsets"][1]]
            if overlap and set(overlap).issubset(quoted_blocks):
                holds.append("QUOTED_PRECEDENT_REVIEW:writer." + cid)

    answer = answer if isinstance(answer, dict) else {}
    for check in answer.get("checks", []):
        if not isinstance(check, dict):
            continue
        label = "auditor." + str(check.get("id"))
        ids = check.get("evidence_ids") or []
        if any(x in pure_footer for x in ids if isinstance(x, str)):
            holds.append("NONJUDICIAL_MATERIAL:" + label)
        if check.get("id") in by_id or check.get("id") == "disposition":
            inspect_refs(label, ids)
    for row in answer.get("coverage", []):
        if isinstance(row, dict):
            inspect_refs("coverage." + str(row.get("topic")), row.get("evidence_ids") or [])

    costs = costs_direction(index, info)
    costs_row = next((r for r in answer.get("coverage", [])
                      if isinstance(r, dict) and r.get("topic") == "costs"), None)
    if costs["status"] != "SILENCE":
        order_ids = set(costs["evidence_ids"])
        if costs_row is None:
            holds.append("COSTS_COVERAGE_REVIEW")
        elif costs_row.get("status") == "NOT_APPLICABLE":
            holds.append("EXPRESS_COSTS_REVIEW")
        elif costs_row.get("status") == "COVERED":
            bound = False
            for cid in costs_row.get("claim_ids") or []:
                claim = by_id.get(cid)
                if (claim and re.search(r"\bcost", str(claim.get("summary", "")), re.I)
                        and order_ids.intersection(claim.get("evidence_ids") or [])
                        and order_ids.intersection(costs_row.get("evidence_ids") or [])):
                    bound = True
                    break
            if not bound:
                holds.append("COSTS_BINDING_REVIEW")
    final_costs_cue = bool(NO_COSTS.search("".join(b.get("text", "") for b in _blocks(index)
                                                   if b.get("page") == (_blocks(index)[-1].get("page") if _blocks(index) else None))))
    return {
        "holds": _dedupe(holds), "mixed": _dedupe(mixed_labels), "marker_found": True,
        "final_no_costs_cue": final_costs_cue, "costs": costs,
        "boundary": {"ok": True, "reason": None, "marker_count": 1,
                     "prebody": sorted(before), "mixed": sorted(mixed_ids), "body": sorted(info["body"])},
        "reporter_material": sorted(set(excluded_material)),
        "footer_mixed": sorted(mixed_footer), "quoted_precedent": sorted(quoted_blocks),
    }


def guard(index, binding, answer):
    require_boundary(index)
    require_body_quotes(index, binding)
    flags = inspect(index, binding, answer)
    if flags["holds"]:
        raise ValueError("SOURCE_REVIEW_REQUIRED:" + flags["holds"][0])
