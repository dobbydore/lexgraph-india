"""Completeness checks for new evidence-indexed audits. Never confer publication authority."""
from __future__ import annotations

TOPICS = ("facts", "procedure", "issues", "reasoning", "qualifications",
          "disposition", "financial_relief", "costs")
OPTIONAL = frozenset({"qualifications", "financial_relief", "costs"})
STATES = ("COVERED", "OMITTED", "NOT_APPLICABLE")
RULES = """Include coverage as an array with one entry per topic in the supplied coverage_topics.
Each entry has topic, status (COVERED, OMITTED or NOT_APPLICABLE), claim_ids,
evidence_ids and reason. Inspect the whole judgment separately from the draft.
Give source evidence and a specific reason for every entry, even when inapplicable
(cite the operative order for absent relief). COVERED means present in one or more
content claims. Cite those claim IDs, never metadata IDs. Evaluate the truth of
those claims separately in checks. For OMITTED or NOT_APPLICABLE use empty claim_ids.
Only qualifications, financial_relief and costs may be NOT_APPLICABLE.
Anchor covered facts in factsInSummary, issues in legalIssuesDiscussed, and disposition
in judgment. Check procedure at each level and any relief modified on appeal. For reasoning
include the court's application of the rule. For qualifications check exceptions,
scope and conflicting descriptions. For disposition distinguish orders requested
from orders actually granted. Check proven versus alleged amounts, award or
refund, rate and interest period, and costs. Exclude examples in cited precedents.
Use OMITTED for material missing points. material_omission must be true exactly
when any topic is OMITTED. omission_evidence_ids is the deduplicated union of
the omitted topic references. Do not substitute a generic assertion of coverage.
"""


def schema():
    ids = {"type": "ARRAY", "items": {"type": "STRING"}}
    props = {"topic": {"type": "STRING", "enum": list(TOPICS)},
             "status": {"type": "STRING", "enum": list(STATES)},
             "claim_ids": ids, "evidence_ids": ids, "reason": {"type": "STRING"}}
    return {"type": "ARRAY", "items": {"type": "OBJECT", "properties": props,
                                      "required": list(props)}}


def verify(answer, content_ids, resolve, claim_boxes=None):
    """Check structure and source binding. Semantic support still needs review."""
    rows = answer.get("coverage")
    if not isinstance(rows, list) or len(rows) != len(TOPICS):
        raise ValueError("INCOMPLETE_TOPIC_COVERAGE")
    seen = set()
    omitted = []
    missing_ids = set()
    nrefs = 0
    for row in rows:
        if not isinstance(row, dict) or set(row) != {
            "topic", "status", "claim_ids", "evidence_ids", "reason"
        }:
            raise ValueError("INVALID_COVERAGE_ROW")
        topic, state = row["topic"], row["status"]
        if topic not in TOPICS or topic in seen or state not in STATES:
            raise ValueError("INVALID_COVERAGE_TOPIC")
        seen.add(topic)
        if state == "NOT_APPLICABLE" and topic not in OPTIONAL:
            raise ValueError("REQUIRED_COVERAGE_TOPIC")
        reason = row["reason"]
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("MISSING_COVERAGE_REASON")
        ids = row["claim_ids"]
        if (not isinstance(ids, list) or any(not isinstance(i, str) or i not in content_ids for i in ids)
                or len(set(ids)) != len(ids) or bool(ids) != (state == "COVERED")):
            raise ValueError("INVALID_COVERAGE_CLAIM")
        anchor = {"facts": "factsInSummary", "issues": "legalIssuesDiscussed",
                  "disposition": "judgment"}.get(topic)
        if claim_boxes is not None and anchor and state == "COVERED":
            if not any(claim_boxes.get(i) == anchor for i in ids):
                raise ValueError("WRONG_COVERAGE_SECTION")
        nrefs += len(resolve(row["evidence_ids"], "coverage." + topic))
        if state == "OMITTED":
            missing_ids.update(row["evidence_ids"])
            omitted.append({"topic": topic, "reason": reason, "evidence_ids": row["evidence_ids"]})
    if (bool(omitted) != answer["material_omission"]
            or missing_ids != set(answer["omission_evidence_ids"])):
        raise ValueError("COVERAGE_OMISSION_CONFLICT")
    return omitted, nrefs
