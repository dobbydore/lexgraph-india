#!/usr/bin/env python3
"""Deterministic Phase 1 pilot builder for LexGraph India (8-node ICA 1872 pilot).

Run with the standard library only:
    python3 pipelines/pilot/build_pilot_8.py

Emits immutable content-addressed R2 JSON objects, act manifests, a corpus
index used by validate_corpus.py, and chunked D1 SQL for two releases.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from pipelines.pilot.common import (  # noqa: E402
    BUILD_DIR,
    SOURCES,
    canonical_json_bytes,
    clean_inline,
    extract_span,
    load_pages,
    normalize_ws,
    sha256_hex,
)

COVERAGE_NOTICE = (
    "Partial coverage — Phase 1 read-only pilot: 8 verified nodes from the Indian Contract Act, 1872 "
    "(Preliminary and Chapter II only; Chapters VIII onward are excluded). Public AI enrichment is disabled."
)
INSTRUMENT_ID = "IN_CEN_1872_09"
EVIDENCE_ACT = "EV_ICA_1872_OFFICIAL_EN"
EVIDENCE_HISTORY = "EV_ICA_1872_HISTORY"
EVIDENCE_CASE = "EV_MOHORI_1903_ARCHIVE"
EVIDENCE_TREATMENT = "EV_MOHORI_1903_TREATS_S11"
REVIEWER = "Avish Kumar (pilot corpus audit)"
RETRIEVED_AT = "2026-12-27T03:56:00Z"
REVIEWED_AT = "2026-12-27T04:10:00Z"
PUBLISHED_AT_1 = "2026-12-27T04:20:00Z"
PUBLISHED_AT_2 = "2026-12-27T05:00:00Z"
EXTRACTION_VERSION = "pilot-1.0"


def sql_literal(value: object) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value).replace("'", "''")
    return f"'{text}'"


def sql_insert(table: str, row: dict) -> str:
    cols = ", ".join(row.keys())
    vals = ", ".join(sql_literal(v) for v in row.values())
    return f"INSERT INTO {table} ({cols}) VALUES ({vals});"


def split_items(text: str, pattern: str) -> list[tuple[str, str]]:
    """Split a bareAct block into labelled items (e.g. illustrations (a)-(g))."""
    items: list[tuple[str, str]] = []
    current_label: str | None = None
    current_lines: list[str] = []
    rx = re.compile(pattern)
    for line in text.splitlines():
        m = rx.match(line)
        if m:
            if current_label is not None:
                items.append((current_label, " ".join(" ".join(current_lines).split())))
            current_label = m.group(1)
            current_lines = [line[m.end():].strip()]
        elif current_label is not None:
            current_lines.append(line.strip())
    if current_label is not None:
        items.append((current_label, " ".join(" ".join(current_lines).split())))
    return items


def build_node_bodies() -> tuple[list[dict], dict]:
    pages, metadata = load_pages()
    en_meta = metadata["files"][0]
    item_hash = metadata["item_metadata_sha256"]

    spans = {
        "root": ("Preamble—WHEREAS", "2. Interpretation-clause"),
        "prelim": ("PRELIMINARY", "1. Short title"),
        "ch2": ("CHAPTER II", "10. What agreements are contracts"),
        "s2": ("2. Interpretation-clause.—", "CHAPTER I"),
        "s11": ("11. Who are competent to contract", "12. What is a sound mind"),
        "s25": ("25. Agreement without consideration", "26. Agreement in restraint of marriage"),
        "s2_cl_d": ("(d) When, at the desire of the promisor", "(e) Every promise and every set"),
    }
    raw_text = {
        key: clean_inline(extract_span(pages, start, end))
        for key, (start, end) in spans.items()
    }
    bare = {
        "root": raw_text["root"],
        "prelim": raw_text["prelim"],
        "ch2": raw_text["ch2"],
        "s2": raw_text["s2"],
        "s11": raw_text["s11"],
        "s25": raw_text["s25"],
        "s2_cl_d": raw_text["s2_cl_d"],
    }

    # Verify the expected structural content before emitting anything.
    s2_items = split_items(bare["s2"], r"^\(([a-j])\)\s+")
    assert [label for label, _ in s2_items] == list("abcdefghij"), s2_items
    s25_illustrations = split_items(
        bare["s25"].split("Illustrations", 1)[1], r"^\(([a-g])\)\s+"
    )
    assert [label for label, _ in s25_illustrations] == list("abcdefg")
    s25_clauses = split_items(
        bare["s25"].split("Explanation 1.—", 1)[0], r"^\(([123])\)\s+"
    )
    assert [label for label, _ in s25_clauses] == ["1", "2", "3"]

    # Basic Legislative History comes from the official India Code item metadata.
    item = json.loads((SOURCES / "india_code_item.json").read_text(encoding="utf-8"))
    history_html = item["metadata"]["dc.legislation.history"][0]["value"]
    history_text = re.sub(r"<[^>]+>", "\n", history_html)
    history_lines = [normalize_ws(line) for line in history_text.splitlines()]
    history = [line for line in history_lines if line]

    def completeness(key: str, page_start: int, page_end: int, markers: list[str]) -> dict:
        span = raw_text[key]
        return {
            "source_id": EVIDENCE_ACT,
            "kind": "official_pdf_span",
            "page_start": page_start,
            "page_end": page_end,
            "start_anchor": spans[key][0],
            "end_anchor": spans[key][1],
            "span_sha256": sha256_hex(normalize_ws(span).encode("utf-8")),
            "markers": markers,
        }

    provenance_base = {
        "evidence_id": EVIDENCE_ACT,
        "source_authority": "OFFICIAL_GOVERNMENT",
        "provenance": "OFFICIAL_TEXT",
        "source_url": metadata["item_api_url"],
        "source_handle": metadata["india_code_handle"],
        "retrieved_at": metadata["retrieved_at"],
        "licence": metadata["licence"],
        "document_hash": en_meta["sha256"],
    }

    def prov(page_or_para: str) -> dict:
        return {**provenance_base, "page_or_para": page_or_para}

    base = {
        "instrument_id": INSTRUMENT_ID,
        "coverage_notice": COVERAGE_NOTICE,
    }

    nodes: list[dict] = []

    nodes.append({
        **base,
        "node_id": INSTRUMENT_ID,
        "node_type": "INSTRUMENT",
        "slug": "indian-contract-act-1872",
        "parent_id": None,
        "code_label": "ICA, 1872",
        "title": "The Indian Contract Act, 1872",
        "citation": None,
        "neutral_citation": None,
        "decision_year": None,
        "status": "IN_FORCE",
        "provenance": prov("p. 10 (Preamble and s. 1)"),
        "provenance_history": {
            "evidence_id": EVIDENCE_HISTORY,
            "page_or_para": "India Code item metadata dc.legislation.history",
            "document_hash": item_hash,
        },
        "basicLegislativeHistory": history,
        "bareAct": bare["root"],
        "editorial": {
            "review_state": "VERIFIED",
            "simpleLanguage": [
                "The Indian Contract Act, 1872 (Act No. 9 of 1872) was enacted on 25 April 1872 and came into force on 1 September 1872.",
                "This pilot publishes only the Preliminary portion (including the folded Section 1) and Chapter II; it is explicitly partial coverage.",
            ],
        },
        "connectedNodes": [
            {"node_id": "IN_CEN_1872_09:PRELIM", "title": "Preliminary", "rel_type": "PART_OF"},
            {"node_id": "IN_CEN_1872_09:CH2", "title": "Chapter II", "rel_type": "PART_OF"},
        ],
        "completeness": completeness("root", 10, 10, [
            "Preamble—WHEREAS it is expedient to define and amend certain parts of the law relating to contracts",
            "1. Short title.—This Act may be called the Indian Contract Act, 1872.",
            "Saving.—Nothing herein contained shall affect the provisions of any Statute",
        ]),
    })

    nodes.append({
        **base,
        "node_id": "IN_CEN_1872_09:PRELIM",
        "node_type": "DIVISION",
        "slug": "indian-contract-act-1872-preliminary",
        "parent_id": INSTRUMENT_ID,
        "code_label": "PRELIM",
        "title": "Preliminary",
        "citation": None,
        "neutral_citation": None,
        "decision_year": None,
        "status": "IN_FORCE",
        "provenance": prov("p. 10"),
        "bareAct": bare["prelim"],
        "editorial": {
            "review_state": "VERIFIED",
            "simpleLanguage": [
                "The Preliminary division contains Sections 1 and 2, including the short title, extent, commencement and the interpretation clause."
            ],
            "children": ["IN_CEN_1872_09:S2"],
        },
        "connectedNodes": [
            {"node_id": "IN_CEN_1872_09", "title": "The Indian Contract Act, 1872", "rel_type": "PART_OF"},
            {"node_id": "IN_CEN_1872_09:S2", "title": "Interpretation-clause", "rel_type": "PART_OF"},
        ],
        "completeness": completeness("prelim", 10, 10, ["PRELIMINARY"]),
    })

    nodes.append({
        **base,
        "node_id": "IN_CEN_1872_09:CH2",
        "node_type": "DIVISION",
        "slug": "indian-contract-act-1872-chapter-2",
        "parent_id": INSTRUMENT_ID,
        "code_label": "CH. II",
        "title": "Chapter II — Of Contracts, Voidable Contracts and Void Agreements",
        "citation": None,
        "neutral_citation": None,
        "decision_year": None,
        "status": "IN_FORCE",
        "provenance": prov("p. 13"),
        "bareAct": bare["ch2"],
        "editorial": {
            "review_state": "VERIFIED",
            "simpleLanguage": [
                "Chapter II covers Sections 10 to 30: what agreements are contracts, who is competent to contract, void agreements and related rules.",
                "Only Sections 11 and 25 are included in this 8-node pilot.",
            ],
            "children": ["IN_CEN_1872_09:S11", "IN_CEN_1872_09:S25"],
        },
        "connectedNodes": [
            {"node_id": "IN_CEN_1872_09", "title": "The Indian Contract Act, 1872", "rel_type": "PART_OF"},
            {"node_id": "IN_CEN_1872_09:S11", "title": "Who are competent to contract", "rel_type": "PART_OF"},
            {"node_id": "IN_CEN_1872_09:S25", "title": "Agreement without consideration, void", "rel_type": "PART_OF"},
        ],
        "completeness": completeness("ch2", 13, 13, [
            "CHAPTER II",
            "OF CONTRACTS, VOIDABLE CONTRACTS AND VOID AGREEMENTS",
        ]),
    })

    nodes.append({
        **base,
        "node_id": "IN_CEN_1872_09:S2",
        "node_type": "PROVISION",
        "slug": "indian-contract-act-1872-section-2",
        "parent_id": "IN_CEN_1872_09:PRELIM",
        "code_label": "s. 2",
        "title": "Interpretation-clause",
        "citation": None,
        "neutral_citation": None,
        "decision_year": None,
        "status": "IN_FORCE",
        "provenance": prov("pp. 10–11"),
        "clauses": [{"label": label, "text": text} for label, text in s2_items],
        "bareAct": bare["s2"],
        "editorial": {
            "review_state": "VERIFIED",
            "simpleLanguage": [
                "Section 2 defines the core words used throughout the Act: proposal, acceptance, promisor, promisee, consideration, agreement, reciprocal promises, void, contract and voidable contract."
            ],
        },
        "connectedNodes": [
            {"node_id": "IN_CEN_1872_09:PRELIM", "title": "Preliminary", "rel_type": "PART_OF"},
            {"node_id": "IN_CEN_1872_09:S2:CL_D", "title": "Consideration — clause (d)", "rel_type": "SUB_CLAUSE"},
            {"node_id": "IN_CEN_1872_09:S25", "title": "Agreement without consideration, void", "rel_type": "CROSS_REF"},
            {"node_id": "CASE_1903_PC_MOHORI_BIBEE", "title": "Mohori Bibee v. Dharmodas Ghose", "rel_type": "INTERPRETS"},
        ],
        "completeness": completeness("s2", 10, 11, [
            "2. Interpretation-clause.—In this Act the following words and expressions are used in the following senses",
            "(a) When one person signifies to another his willingness",
            "(b) When the person to whom the proposal is made signifies his assent thereto",
            "(d) When, at the desire of the promisor, the promisee or any other person has done or abstained from doing",
            "(i) An agreement which is enforceable by law at the option of one or more of the parties thereto",
            "(j) A contract which ceases to be enforceable by law becomes void when it ceases to be enforceable.",
        ]),
    })

    nodes.append({
        **base,
        "node_id": "IN_CEN_1872_09:S11",
        "node_type": "PROVISION",
        "slug": "indian-contract-act-1872-section-11",
        "parent_id": "IN_CEN_1872_09:CH2",
        "code_label": "s. 11",
        "title": "Who are competent to contract",
        "citation": None,
        "neutral_citation": None,
        "decision_year": None,
        "status": "IN_FORCE",
        "provenance": prov("p. 13"),
        "bareAct": bare["s11"],
        "editorial": {
            "review_state": "VERIFIED",
            "simpleLanguage": [
                "A person can make a contract only if they have attained the age of majority, are of sound mind, and are not disqualified by any other law."
            ],
        },
        "connectedNodes": [
            {"node_id": "IN_CEN_1872_09:CH2", "title": "Chapter II", "rel_type": "PART_OF"},
            {"node_id": "CASE_1903_PC_MOHORI_BIBEE", "title": "Mohori Bibee v. Dharmodas Ghose", "rel_type": "INTERPRETS"},
        ],
        "completeness": completeness("s11", 13, 13, [
            "11. Who are competent to contract.—Every person is competent to contract who is of the age of majority",
            "who is of sound mind, and is not disqualified from contracting by any law to which he is subject.",
        ]),
    })

    illustrations = [
        {"label": f"({label})", "text": text} for label, text in s25_illustrations
    ]
    clauses_s25 = [{"label": f"({label})", "text": text} for label, text in s25_clauses]
    explanations = [
        {"label": "Explanation 1", "text": normalize_ws(
            bare["s25"].split("Explanation 1.—", 1)[1].split("Explanation 2.—", 1)[0]
        )},
        {"label": "Explanation 2", "text": normalize_ws(
            bare["s25"].split("Explanation 2.—", 1)[1].split("Illustrations", 1)[0]
        )},
    ]

    s25_node = {
        **base,
        "node_id": "IN_CEN_1872_09:S25",
        "node_type": "PROVISION",
        "slug": "indian-contract-act-1872-section-25",
        "parent_id": "IN_CEN_1872_09:CH2",
        "code_label": "s. 25",
        "title": "Agreement without consideration, void, unless it is in writing and registered",
        "citation": None,
        "neutral_citation": None,
        "decision_year": None,
        "status": "IN_FORCE",
        "provenance": prov("pp. 17–18"),
        "clauses": clauses_s25,
        "explanations": explanations,
        "illustrations": illustrations,
        "bareAct": bare["s25"],
        "editorial": {
            "review_state": "VERIFIED",
            "simpleLanguage": [
                "An agreement made without consideration is generally void. Section 25 lists three exceptions: (1) a written and registered agreement made on account of natural love and affection between near relatives; (2) a promise to compensate someone who has already voluntarily done something for the promisor; and (3) a written and signed promise to pay a debt that would otherwise be barred by limitation."
            ],
        },
        "editorialFixtures": [
            {
                "fixture_id": "UNREVIEWED_EDITORIAL_S25",
                "review_state": "UNREVIEWED",
                "text": "UNREVIEWED FIXTURE — this editorial commentary must never appear in public SSR or API responses.",
            }
        ],
        "connectedNodes": [
            {"node_id": "IN_CEN_1872_09:CH2", "title": "Chapter II", "rel_type": "PART_OF"},
            {"node_id": "IN_CEN_1872_09:S2", "title": "Interpretation-clause", "rel_type": "CROSS_REF"},
        ],
        "completeness": completeness("s25", 17, 18, [
            "(1) it is expressed in writing and registered under the law for the time being in force for the registration of documents",
            "(2) it is a promise to compensate, wholly or in part, a person who has already voluntarily done something for the promisor",
            "(3) it is a promise, made in writing and signed by the person to be charged therewith",
            "Explanation 1.—Nothing in this section shall affect the validity, as between the donor and donee, of any gift actually made.",
            "Explanation 2.—An agreement to which the consent of the promisor is freely given is not void merely because the consideration is inadequate",
            "(a) A promises, for no consideration, to give to B Rs. 1,000. This is a void agreement.",
            "(b) A, for natural love and affection, promises to give his son, B, Rs. 1,000.",
            "(c) A finds B’s purse and gives it to him.",
            "(d) A supports B’s infant son.",
            "(e) A owes B Rs. 1,000, but the debt is barred by the Limitation Act.",
            "(f) A agrees to sell a horse worth Rs. 1,000 for Rs. 10. A’s consent to the agreement was freely given. The agreement is a contract notwithstanding the inadequacy of the consideration.",
            "(g) A agrees to sell a horse worth Rs. 1,000 for Rs. 10. A denies that his consent to the agreement was freely given.",
            "The inadequacy of the consideration is a fact which the Court should take into account in considering whether or not A’s consent was freely given.",
        ]),
    }
    nodes.append(s25_node)

    clause_d_text = split_items(bare["s2"], r"^\(([a-j])\)\s+")[3][1]
    nodes.append({
        **base,
        "node_id": "IN_CEN_1872_09:S2:CL_D",
        "node_type": "SUB_CLAUSE",
        "slug": "indian-contract-act-1872-section-2-clause-d",
        "parent_id": "IN_CEN_1872_09:S2",
        "code_label": "s. 2(d)",
        "title": "Consideration — clause (d)",
        "citation": None,
        "neutral_citation": None,
        "decision_year": None,
        "status": "IN_FORCE",
        "provenance": prov("p. 11"),
        "bareAct": f"(d) {clause_d_text}",
        "breadcrumbs": [
            {"node_id": INSTRUMENT_ID, "title": "The Indian Contract Act, 1872"},
            {"node_id": "IN_CEN_1872_09:S2", "title": "Interpretation-clause"},
            {"node_id": "IN_CEN_1872_09:S2:CL_D", "title": "Consideration — clause (d)"},
        ],
        "editorial": {
            "review_state": "VERIFIED",
            "simpleLanguage": [
                "Consideration is something of value that the promisee (or another person) has done, abstained from doing, or promised to do at the promisor's desire. It is the price or reason for a promise."
            ],
        },
        "connectedNodes": [
            {"node_id": "IN_CEN_1872_09:S2", "title": "Interpretation-clause", "rel_type": "SUB_CLAUSE"},
        ],
        "completeness": completeness("s2_cl_d", 11, 11, [
            "When, at the desire of the promisor, the promisee or any other person has done or abstained from doing",
            "such act or abstinence or promise is called a consideration for the promise;",
        ]),
    })

    # --- Case node: Mohori Bibee v. Dharmodas Ghose ---
    case_source = metadata["case_source"]
    case_prov = {
        "evidence_id": EVIDENCE_CASE,
        "source_authority": "HISTORIC_ARCHIVE",
        "provenance": "HISTORIC_ARCHIVE_VERIFIED",
        "source_url": case_source["source_url"],
        "retrieved_at": case_source["retrieved_at"],
        "licence": "Historic law report — public record",
        "document_hash": case_source["file_sha256"],
        "page_or_para": "MANU/PR/0049/1903, pp. 1–5 (Coram and judgment of Sir Ford North, 4 March 1903)",
    }
    case_text = (SOURCES / case_source["extracted_file"]).read_text(encoding="utf-8")
    nodes.append({
        **base,
        "node_id": "CASE_1903_PC_MOHORI_BIBEE",
        "node_type": "CASE",
        "slug": "mohori-bibee-v-dharmodas-ghose",
        "parent_id": None,
        "code_label": "Mohori Bibee (1903)",
        "title": "Mohori Bibee v. Dharmodas Ghose",
        "citation": "(1903) 30 IA 114",
        "neutral_citation": None,
        "decision_year": 1903,
        "status": "GOOD_LAW",
        "provenance": case_prov,
        "metadataGrid": {
            "citation": "(1903) 30 IA 114",
            "neutralCitation": None,
            "court": "Judicial Committee of the Privy Council",
            "year": 1903,
            "bench": [
                "Lord Macnaghten",
                "Lord Davey",
                "Lord Lindley",
                "Sir Ford North",
                "Sir Andrew Scoble",
                "Sir Arthur Wilson",
            ],
            "status": "GOOD_LAW",
        },
        "editorial": {
            "review_state": "VERIFIED",
            "simpleLanguage": [
                "The Privy Council held that an agreement made by a minor is void from the beginning because a minor is not competent to contract under Section 11.",
                "Because the moneylender's attorney knew the borrower was a minor, the minor's false statement about age did not create an estoppel, and the money advanced was not ordered to be repaid."
            ],
        },
        "dropboxes": {
            "factsInSummary": [
                "On 20 July 1895, Dharmodas Ghose, then a minor under 21, executed a mortgage of his houses in favour of Brahmo Dutt, a moneylender, to secure a loan of Rs. 20,000 at 12 per cent interest.",
                "The transaction was handled by Dutt's attorney, Kedar Nath Mitter, who received a letter from the minor's mother and guardian warning that Ghose was still an infant.",
                "Ghose, through his mother and guardian, sued for a declaration that the mortgage was void. Brahmo Dutt died during the litigation and Mohori Bibee, his legal representative, continued the defence."
            ],
            "legalIssuesDiscussed": [
                "Whether an agreement or mortgage executed by a minor is void or voidable under the Indian Contract Act, 1872.",
                "Whether Sections 10 and 11 make competence to contract an essential requirement for a binding contract.",
                "Whether a minor who misrepresented his age can be estopped from pleading minority.",
                "Whether Sections 64 and 65 of the Contract Act require repayment of money advanced under a void agreement with a minor."
            ],
            "judgment": [
                "The Judicial Committee of the Privy Council, in a judgment delivered by Sir Ford North, held that the mortgage was absolutely void from inception.",
                "Their Lordships held that Section 11 makes competence to contract essential, and a person who is incompetent by reason of infancy cannot make a contract within the meaning of the Act.",
                "The plea of estoppel failed because the moneylender's attorney knew the facts, and the Privy Council did not order repayment of the money advanced."
            ],
            "keyLegalTakeaways": [
                "A minor is not competent to contract under Section 11 of the Indian Contract Act, 1872.",
                "An agreement made by a minor is void ab initio, not merely voidable at the minor's option.",
                "A false representation of age does not create an estoppel where the other party knew the true facts.",
                "Sections 64 and 65 do not necessarily require restitution of money advanced under a void agreement with a minor."
            ],
            "connectedNodes": [
                {"node_id": "IN_CEN_1872_09:S11", "title": "Who are competent to contract", "rel_type": "INTERPRETS"},
            ],
        },
        "connectedNodes": [
            {"node_id": "IN_CEN_1872_09:S11", "title": "Who are competent to contract", "rel_type": "INTERPRETS"},
        ],
        "completeness": {
            "source_id": EVIDENCE_CASE,
            "kind": "historic_archive_text",
            "file": case_source["extracted_file"],
            "file_sha256": case_source["extracted_sha256"],
            "span_sha256": sha256_hex(normalize_ws(case_text).encode("utf-8")),
            "markers": [
                "Mohori Bibee",
                "Dharmodas Ghose",
                "Lord Macnaghten",
                "Lord Davey",
                "Lord Lindley",
                "Sir Ford North",
                "Sir A. Scoble",
                "Sir A. Wilson",
                "04.03.1903",
                "30 I.A. 114",
            ],
        },
    })

    # Release 2 editorial correction for S25 (same legal interval; Bare Act unchanged).
    s25_v2 = json.loads(json.dumps(s25_node))
    s25_v2["editorial"] = {
        "review_state": "VERIFIED",
        "simpleLanguage": [
            "An agreement made without consideration is void unless it falls within one of the three exceptions in Section 25: registration on account of natural love and affection, compensation for something already done, or a written and signed promise to pay a limitation-barred debt. (Editorial correction: wording clarified; the Bare Act text is unchanged.)"
        ],
    }
    return nodes, {"s25_v2": s25_v2, "metadata": metadata}


NODE_REVISIONS = {
    "IN_CEN_1872_09": ("REV_ICA_ROOT_1", "1872-09-01", "IN_FORCE", EVIDENCE_ACT, "p. 10"),
    "IN_CEN_1872_09:PRELIM": ("REV_ICA_PRELIM_1", "1872-09-01", "IN_FORCE", EVIDENCE_ACT, "p. 10"),
    "IN_CEN_1872_09:CH2": ("REV_ICA_CH2_1", "1872-09-01", "IN_FORCE", EVIDENCE_ACT, "p. 13"),
    "IN_CEN_1872_09:S2": ("REV_S2_1", "1872-09-01", "IN_FORCE", EVIDENCE_ACT, "pp. 10–11"),
    "IN_CEN_1872_09:S11": ("REV_S11_1", "1872-09-01", "IN_FORCE", EVIDENCE_ACT, "p. 13"),
    "IN_CEN_1872_09:S25": ("REV_S25_1", "1872-09-01", "IN_FORCE", EVIDENCE_ACT, "pp. 17–18"),
    "IN_CEN_1872_09:S2:CL_D": ("REV_S2_CL_D_1", "1872-09-01", "IN_FORCE", EVIDENCE_ACT, "p. 11"),
    "CASE_1903_PC_MOHORI_BIBEE": ("REV_CASE_MOHORI_1", "1903-03-04", "GOOD_LAW", EVIDENCE_CASE, "MANU/PR/0049/1903 pp. 1–5"),
}

# Remaining release metadata used by the builder.
NODE_AUTHORITY = {
    "IN_CEN_1872_09": (1.0, 0, 0, 0),
    "IN_CEN_1872_09:PRELIM": (0.60, 1, 0, 0),
    "IN_CEN_1872_09:CH2": (0.70, 2, 0, 0),
    "IN_CEN_1872_09:S2": (0.90, 3, 1, 10),
    "IN_CEN_1872_09:S11": (0.95, 4, 0, 0),
    "IN_CEN_1872_09:S25": (0.95, 5, 0, 0),
    "IN_CEN_1872_09:S2:CL_D": (0.85, 6, 0, 0),
    "CASE_1903_PC_MOHORI_BIBEE": (0.90, 7, 0, 0),
}

SEARCH_KEYWORDS = {
    "IN_CEN_1872_09": "indian contract act 1872 ica act 9 of 1872 preamble preliminary",
    "IN_CEN_1872_09:PRELIM": "preliminary short title extent commencement saving",
    "IN_CEN_1872_09:CH2": "chapter ii contracts voidable contracts void agreements",
    "IN_CEN_1872_09:S2": "interpretation clause proposal acceptance promisor promisee consideration agreement voidable contract",
    "IN_CEN_1872_09:S11": "competent to contract majority sound mind minority",
    "IN_CEN_1872_09:S25": "agreement without consideration void registered natural love affection compensation debt limitation illustrations explanations",
    "IN_CEN_1872_09:S2:CL_D": "consideration clause d promisor promisee desire",
    "CASE_1903_PC_MOHORI_BIBEE": "mohori bibee dharmodas ghose privy council minority 1903",
}


def build_edges(release_id: str, revisions: dict[str, str], nodes_by_id: dict) -> list[dict]:
    raw_edges = [
        ("IN_CEN_1872_09:PRELIM", "IN_CEN_1872_09", "PART_OF", "VERIFIED", EVIDENCE_ACT, "Preliminary division of the Act", 1.0),
        ("IN_CEN_1872_09:CH2", "IN_CEN_1872_09", "PART_OF", "VERIFIED", EVIDENCE_ACT, "Chapter II of the Act", 1.0),
        ("IN_CEN_1872_09:S2", "IN_CEN_1872_09:PRELIM", "PART_OF", "VERIFIED", EVIDENCE_ACT, "Section 2 falls in the Preliminary division", 1.0),
        ("IN_CEN_1872_09:S11", "IN_CEN_1872_09:CH2", "PART_OF", "VERIFIED", EVIDENCE_ACT, "Section 11 falls in Chapter II", 1.0),
        ("IN_CEN_1872_09:S25", "IN_CEN_1872_09:CH2", "PART_OF", "VERIFIED", EVIDENCE_ACT, "Section 25 falls in Chapter II", 1.0),
        ("IN_CEN_1872_09:S2:CL_D", "IN_CEN_1872_09:S2", "SUB_CLAUSE", "VERIFIED", EVIDENCE_ACT, "Clause (d) of Section 2", 1.0),
        ("IN_CEN_1872_09:S25", "IN_CEN_1872_09:S2", "CROSS_REF", "VERIFIED", EVIDENCE_ACT, "Consideration is defined in Section 2", 0.8),
        (
            "CASE_1903_PC_MOHORI_BIBEE",
            "IN_CEN_1872_09:S11",
            "INTERPRETS",
            "VERIFIED",
            EVIDENCE_TREATMENT,
            "Minor's agreement is void; Section 11 makes competence essential",
            0.9,
        ),
        (
            "CASE_1903_PC_MOHORI_BIBEE",
            "IN_CEN_1872_09:S2",
            "INTERPRETS",
            "UNREVIEWED",
            EVIDENCE_CASE,
            "UNREVIEWED FIXTURE — treatment edge must be suppressed publicly",
            0.1,
        ),
    ]
    edges = []
    for source_id, target_id, rel_type, review_state, evidence_id, label, weight in raw_edges:
        edges.append({
            "release_id": release_id,
            "source_id": source_id,
            "target_id": target_id,
            "rel_type": rel_type,
            "source_revision_id": revisions[source_id],
            "target_revision_id": revisions[target_id],
            "evidence_id": evidence_id,
            "review_state": review_state,
            "weight": weight,
            "label": label,
            "effective_from": "1872-09-01" if not source_id.startswith("CASE_") else "1903-03-04",
            "effective_to": None,
        })
    return edges


def base_evidence_rows(metadata: dict) -> list[dict]:
    en = metadata["files"][0]
    case = metadata["case_source"]
    return [
        {
            "evidence_id": EVIDENCE_ACT,
            "source_url": metadata["item_api_url"],
            "final_url": en["download_url"],
            "source_authority": "OFFICIAL_GOVERNMENT",
            "provenance": "OFFICIAL_TEXT",
            "page_or_para": "pp. 10–18 (Preliminary ss. 1–2; s. 11; s. 25)",
            "retrieved_at": metadata["retrieved_at"],
            "licence": metadata["licence"],
            "document_hash": en["sha256"],
            "review_state": "VERIFIED",
            "reviewer": REVIEWER,
            "reviewed_at": REVIEWED_AT,
        },
        {
            "evidence_id": EVIDENCE_HISTORY,
            "source_url": metadata["item_api_url"],
            "final_url": metadata["handle_url"],
            "source_authority": "OFFICIAL_GOVERNMENT",
            "provenance": "OFFICIAL_TEXT",
            "page_or_para": "India Code item metadata dc.legislation.history",
            "retrieved_at": metadata["retrieved_at"],
            "licence": metadata["licence"],
            "document_hash": metadata["item_metadata_sha256"],
            "review_state": "VERIFIED",
            "reviewer": REVIEWER,
            "reviewed_at": REVIEWED_AT,
        },
        {
            "evidence_id": EVIDENCE_CASE,
            "source_url": case["source_url"],
            "final_url": case["source_url"],
            "source_authority": "HISTORIC_ARCHIVE",
            "provenance": "HISTORIC_ARCHIVE_VERIFIED",
            "page_or_para": "MANU/PR/0049/1903, pp. 1–5 (Coram and judgment of Sir Ford North)",
            "retrieved_at": case["retrieved_at"],
            "licence": "Historic law report — public record",
            "document_hash": case["file_sha256"],
            "review_state": "VERIFIED",
            "reviewer": REVIEWER,
            "reviewed_at": REVIEWED_AT,
        },
        {
            "evidence_id": EVIDENCE_TREATMENT,
            "source_url": case["source_url"],
            "final_url": case["source_url"],
            "source_authority": "HISTORIC_ARCHIVE",
            "provenance": "HISTORIC_ARCHIVE_VERIFIED",
            "page_or_para": "MANU/PR/0049/1903 p. 4: s. 11 makes competence essential and the minor's agreement is void",
            "retrieved_at": case["retrieved_at"],
            "licence": "Historic law report — public record",
            "document_hash": case["file_sha256"],
            "review_state": "VERIFIED",
            "reviewer": REVIEWER,
            "reviewed_at": REVIEWED_AT,
        },
    ]


def build_release(
    release_id: str,
    nodes: list[dict],
    revisions: dict[str, str],
    published_at: str,
    meta_nodes: dict[str, dict],
    manifest_extra: dict,
) -> tuple[dict, list[dict], list[dict]]:
    """Write R2 node objects/manifest and return release metadata and index rows."""
    r2_records: list[dict] = []
    release_nodes_rows = []
    search_rows = []
    manifest_nodes = []

    for node in nodes:
        node_id = node["node_id"]
        revision_id = revisions[node_id]
        body = json.loads(json.dumps(node))
        content = canonical_json_bytes(body)
        digest = sha256_hex(content)
        if node_id == "CASE_1903_PC_MOHORI_BIBEE":
            r2_key = f"cases/1903/MOHORI_BIBEE/{digest}.json"
        else:
            r2_key = f"nodes/{node_id.replace(':', '_')}/{digest}.json"
        r2_records.append({"r2_key": r2_key, "bytes": content, "sha256": digest})

        prov = node["provenance"]
        authority, sort_order, has_sub, sub_count = NODE_AUTHORITY[node_id]
        meta = meta_nodes[node_id]
        keywords = SEARCH_KEYWORDS[node_id]
        if release_id == "REL_PILOT_2" and node_id == "IN_CEN_1872_09:S25":
            keywords = keywords + " correction rev2"

        release_nodes_rows.append({
            "release_id": release_id,
            "node_id": node_id,
            "revision_id": revision_id,
            "slug": node["slug"],
            "node_type": node["node_type"],
            "instrument_id": INSTRUMENT_ID,
            "parent_id": node["parent_id"],
            "code_label": node["code_label"],
            "title": node["title"],
            "citation": node["citation"],
            "neutral_citation": node["neutral_citation"],
            "decision_year": node["decision_year"],
            "status": node["status"],
            "editorial_review_state": "VERIFIED",
            "authority_score": authority,
            "sort_order": sort_order,
            "has_subclauses": has_sub,
            "subclause_count": sub_count,
            "r2_key": r2_key,
        })
        search_rows.append({
            "release_id": release_id,
            "node_id": node_id,
            "slug": node["slug"],
            "node_type": node["node_type"],
            "instrument_id": INSTRUMENT_ID,
            "code_label": node["code_label"],
            "title": node["title"],
            "citation": node["citation"],
            "keywords": keywords,
        })
        manifest_nodes.append({
            "node_id": node_id,
            "node_type": node["node_type"],
            "title": node["title"],
            "slug": node["slug"],
            "revision_id": revision_id,
            "r2_key": r2_key,
            "source_hash": digest,
        })

    edges = build_edges(release_id, revisions, meta_nodes)

    manifest = {
        "manifest_version": "1.0",
        "instrument_id": INSTRUMENT_ID,
        "title": "The Indian Contract Act, 1872",
        "release_id": release_id,
        "published_at": published_at,
        "coverage_notice": COVERAGE_NOTICE,
        "source": {
            "source_id": EVIDENCE_ACT,
            "handle": "123456789/496413",
            "act_identifier": "AC_CEN_3_20_00035_187209_1523268996428",
            "document_hash": meta_nodes["_metadata"]["files"][0]["sha256"],
        },
        "nodes": manifest_nodes,
        "edges": [
            {
                "source_id": e["source_id"],
                "target_id": e["target_id"],
                "rel_type": e["rel_type"],
                "review_state": e["review_state"],
            }
            for e in edges
        ],
    }
    manifest.update(manifest_extra)
    manifest_bytes = canonical_json_bytes(manifest)
    manifest_hash = sha256_hex(manifest_bytes)
    # Every release manifest is immutable and content-addressed; there is no
    # mutable fixed manifest path. Resolution goes active_release -> release_manifests.
    manifest_key = f"acts/{INSTRUMENT_ID}/manifests/{manifest_hash}.json"
    r2_records.append({"r2_key": manifest_key, "bytes": manifest_bytes, "sha256": manifest_hash})

    release = {
        "release_id": release_id,
        "status": "PUBLISHED",
        "coverage_notice": COVERAGE_NOTICE,
        "created_at": published_at,
        "published_at": published_at,
        "nodes": release_nodes_rows,
        "edges": edges,
        "manifest": {
            "release_id": release_id,
            "instrument_id": INSTRUMENT_ID,
            "r2_key": manifest_key,
            "manifest_hash": manifest_hash,
        },
        "search_rows": search_rows,
    }
    return release, r2_records, []


def build_all(out_dir: Path) -> dict:
    if out_dir.exists():
        shutil.rmtree(out_dir)
    (out_dir / "r2").mkdir(parents=True)
    (out_dir / "sql").mkdir(parents=True)

    nodes, extras = build_node_bodies()
    metadata = extras["metadata"]
    nodes_by_id = {n["node_id"]: n for n in nodes}

    # Replace S25 body in release 2.
    nodes_rel2 = []
    for node in nodes:
        if node["node_id"] == "IN_CEN_1872_09:S25":
            nodes_rel2.append(extras["s25_v2"])
        else:
            nodes_rel2.append(node)

    rev_meta = {
        "IN_CEN_1872_09": {"published_at": PUBLISHED_AT_1},
    }

    # Meta mapping kept for edge/revision wiring.
    meta_nodes = {**nodes_by_id, "_metadata": metadata}
    for nid in NODE_REVISIONS:
        meta_nodes.setdefault(nid, nodes_by_id[nid])

    # Release 1
    revs1 = {nid: info[0] for nid, info in NODE_REVISIONS.items()}
    rel1, r2_1, _ = build_release("REL_PILOT_1", nodes, revs1, PUBLISHED_AT_1, meta_nodes, {})

    # Release 2: S25 gets a new revision, everything else keeps its revision.
    revs2 = dict(revs1)
    revs2["IN_CEN_1872_09:S25"] = "REV_S25_2"
    rel2, r2_2, _ = build_release("REL_PILOT_2", nodes_rel2, revs2, PUBLISHED_AT_2, meta_nodes, {})

    # Persist R2 objects and record hashes.
    r2_index = {}
    for rec in [*r2_1, *r2_2]:
        path = out_dir / "r2" / rec["r2_key"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(rec["bytes"])
        r2_index[rec["r2_key"]] = {"sha256": rec["sha256"], "bytes": len(rec["bytes"])}

    # Map revision -> r2 key/source hash.
    rev_rows = []
    for release in (rel1, rel2):
        for row in release["nodes"]:
            rid = row["revision_id"]
            if any(r["revision_id"] == rid for r in rev_rows):
                continue
            src_hash = r2_index[row["r2_key"]]["sha256"]
            if rid == "REV_S25_2":
                effective_from, status, evidence_id, page = "1872-09-01", "IN_FORCE", EVIDENCE_ACT, "pp. 17–18"
                published_at = PUBLISHED_AT_2
            else:
                effective_from, status, evidence_id, page = NODE_REVISIONS[row["node_id"]][1:]
                published_at = PUBLISHED_AT_1
            rev_rows.append({
                "revision_id": rid,
                "node_id": row["node_id"],
                "jurisdiction": "IN_CENTRAL",
                "effective_from": effective_from,
                "effective_to": None,
                "published_at": published_at,
                "superseded_at": None,
                "status": status,
                "amending_instrument": None,
                "source_evidence_id": evidence_id,
                "source_hash": src_hash,
                "extraction_version": EXTRACTION_VERSION,
                "editorial_review_state": "VERIFIED",
                "editorial_reviewer": REVIEWER,
                "editorial_reviewed_at": REVIEWED_AT,
                "r2_key": row["r2_key"],
            })

    # legal_nodes rows.
    legal_nodes = []
    for node in nodes:
        legal_nodes.append({
            "id": node["node_id"],
            "node_type": node["node_type"],
            "jurisdiction": "IN_CENTRAL",
            "domain": "contract",
            "instrument_id": INSTRUMENT_ID,
            "parent_id": node["parent_id"],
            "created_at": REVIEWED_AT,
        })

    evidence = base_evidence_rows(metadata)

    corpus = {
        "schema_version": "1.0",
        "coverage_notice": COVERAGE_NOTICE,
        "source_metadata": {
            "source_id": EVIDENCE_ACT,
            "handle": "123456789/496413",
            "act_identifier": "AC_CEN_3_20_00035_187209_1523268996428",
            "english_pdf_sha256": metadata["files"][0]["sha256"],
            "pages_json_sha256": metadata["extraction"]["sha256"],
            "item_metadata_sha256": metadata["item_metadata_sha256"],
            "case_pdf_sha256": metadata["case_source"]["file_sha256"],
            "case_text_sha256": metadata["case_source"]["extracted_sha256"],
        },
        "evidence": evidence,
        "legal_nodes": legal_nodes,
        "revisions": rev_rows,
        "releases": {"REL_PILOT_1": rel1, "REL_PILOT_2": rel2},
        "r2_files": r2_index,
    }

    (out_dir / "corpus.json").write_text(
        json.dumps(corpus, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )

    # ---- SQL generation ----
    rel1_sql: list[str] = ["-- LexGraph India pilot REL_PILOT_1 (generated deterministically)"]
    for row in evidence:
        rel1_sql.append(sql_insert("source_evidence", row))
    for row in legal_nodes:
        rel1_sql.append(sql_insert("legal_nodes", row))
    for row in rev_rows:
        if row["revision_id"] == "REV_S25_2":
            continue
        rel1_sql.append(sql_insert("legal_revisions", row))

    releases_row = {
        "release_id": "REL_PILOT_1",
        "status": "STAGED",
        "coverage_notice": COVERAGE_NOTICE,
        "created_at": PUBLISHED_AT_1,
        "published_at": None,
    }
    rel1_sql.append(sql_insert("releases", releases_row))
    for row in rel1["nodes"]:
        rel1_sql.append(sql_insert("release_nodes", row))
    for row in rel1["edges"]:
        rel1_sql.append(sql_insert("release_edges", row))
    rel1_sql.append(sql_insert("release_manifests", rel1["manifest"]))
    for row in rel1["search_rows"]:
        rel1_sql.append(sql_insert("release_search_index", row))
    rel1_sql.append("UPDATE releases SET status = 'VERIFIED' WHERE release_id = 'REL_PILOT_1';")
    rel1_sql.append(
        f"UPDATE releases SET status = 'PUBLISHED', published_at = {sql_literal(PUBLISHED_AT_1)} "
        "WHERE release_id = 'REL_PILOT_1';"
    )

    rel2_sql: list[str] = ["-- LexGraph India pilot REL_PILOT_2 (bitemporal editorial correction)"]
    rel2_sql.append(
        f"UPDATE legal_revisions SET superseded_at = {sql_literal(PUBLISHED_AT_2)} "
        "WHERE revision_id = 'REV_S25_1' AND superseded_at IS NULL;"
    )
    rev2 = next(r for r in rev_rows if r["revision_id"] == "REV_S25_2")
    rel2_sql.append(sql_insert("legal_revisions", rev2))
    rel2_sql.append(sql_insert("releases", {
        "release_id": "REL_PILOT_2",
        "status": "STAGED",
        "coverage_notice": COVERAGE_NOTICE,
        "created_at": PUBLISHED_AT_2,
        "published_at": None,
    }))
    for row in rel2["nodes"]:
        rel2_sql.append(sql_insert("release_nodes", row))
    for row in rel2["edges"]:
        rel2_sql.append(sql_insert("release_edges", row))
    rel2_sql.append(sql_insert("release_manifests", rel2["manifest"]))
    for row in rel2["search_rows"]:
        rel2_sql.append(sql_insert("release_search_index", row))
    rel2_sql.append("UPDATE releases SET status = 'VERIFIED' WHERE release_id = 'REL_PILOT_2';")
    rel2_sql.append(
        f"UPDATE releases SET status = 'PUBLISHED', published_at = {sql_literal(PUBLISHED_AT_2)} "
        "WHERE release_id = 'REL_PILOT_2';"
    )

    (out_dir / "sql" / "REL_PILOT_1.sql").write_text("\n".join(rel1_sql) + "\n", encoding="utf-8", newline="\n")
    (out_dir / "sql" / "REL_PILOT_2.sql").write_text("\n".join(rel2_sql) + "\n", encoding="utf-8", newline="\n")

    activation_sql = {
        "activate_rel_pilot_1.sql": (
            "INSERT INTO active_release (id, release_id, last_action, updated_by, change_reason, updated_at)\n"
            "VALUES (1, 'REL_PILOT_1', 'ACTIVATE', 'pilot-loader', 'Initial pilot release activation', '2026-12-27T06:00:00Z');\n"
        ),
        "activate_rel_pilot_2.sql": (
            "UPDATE active_release\n"
            "SET release_id = 'REL_PILOT_2', last_action = 'ACTIVATE', updated_by = 'pilot-loader',\n"
            "    change_reason = 'Activate S25 editorial correction release', updated_at = '2026-12-27T07:00:00Z'\n"
            "WHERE id = 1;\n"
        ),
        "rollback_rel_pilot_1.sql": (
            "UPDATE active_release\n"
            "SET release_id = 'REL_PILOT_1', last_action = 'ROLLBACK', updated_by = 'pilot-loader',\n"
            "    change_reason = 'Rollback to baseline release', updated_at = '2026-12-27T08:00:00Z'\n"
            "WHERE id = 1;\n"
            "UPDATE releases SET status = 'ROLLED_BACK' WHERE release_id = 'REL_PILOT_2' AND status = 'PUBLISHED';\n"
        ),
    }
    for name, script in activation_sql.items():
        (out_dir / "sql" / name).write_text(script, encoding="utf-8", newline="\n")

    # Deterministic tree summary for idempotency checks.
    tree = {}
    for path in sorted(out_dir.rglob("*")):
        if path.is_file():
            tree[path.relative_to(out_dir).as_posix()] = sha256_hex(path.read_bytes())
    report = {
        "release_ids": ["REL_PILOT_1", "REL_PILOT_2"],
        "node_count": len(legal_nodes),
        "revision_count": len(rev_rows),
        "r2_object_count": len(r2_index),
        "sql_statements": {
            "REL_PILOT_1.sql": len(rel1_sql),
            "REL_PILOT_2.sql": len(rel2_sql),
        },
        "tree_sha256": sha256_hex(json.dumps(tree, sort_keys=True).encode("utf-8")),
        "files": tree,
    }
    (out_dir / "build_report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )
    return corpus


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", default=str(BUILD_DIR))
    args = parser.parse_args()
    corpus = build_all(Path(args.out_dir))
    print(f"Built pilot corpus in {args.out_dir}")
    for rid, rel in corpus["releases"].items():
        print(f"  {rid}: {len(rel['nodes'])} nodes, {len(rel['edges'])} edges, manifest {rel['manifest']['manifest_hash'][:12]}")
    print(f"  R2 objects: {len(corpus['r2_files'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
