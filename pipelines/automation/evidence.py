"""Phase 5B.5. Verify source bytes, triage exceptions, locate possible ICA references."""

import re
from collections import defaultdict
from difflib import SequenceMatcher
from pathlib import Path

from pipelines.cases import review
from . import metadata
from pipelines.pilot.common import sha256_hex
from pipelines.seed import statutory_v2 as statute

INVENTORY = Path(review.__file__).parent / "sources/phase5b_acquisition_addendum.json"
ROOT_ID = statute.INSTRUMENT_ID
# A mention can be a party's submission, a different statute, or a headnote.
# Matches are private leads. Never emit legal edges.
MENTION = re.compile(r"(?i)(?<!\w)(?:section|sec\.?|s\.|§)\s*(\d{1,3}[a-z]?)(?!\w)")


def statute_report(base):
    ref = statute.load_reference()
    old = [review.read_json(f) for f in sorted((base / "r2/nodes").glob("*/*.json"))]
    if len(old) != 126 or len({n["node_id"] for n in old}) != 126:
        raise ValueError(
            "Expected the unchanged 126 statutory cards. Build Phase 5A first."
        )
    proposed = statute.apply_statutory_source(old, reference=ref)
    issues = statute.validate_statutory_nodes(
        proposed, reference=ref, require_approved=True
    )
    errors = [e for e in issues if e.code != "REFERENCE_NOT_APPROVED"]
    if errors:
        raise ValueError("Invalid statutory projection: " + str(errors[:3]))
    records = []
    for before, after in zip(old, proposed, strict=True):
        cid = after["node_id"]
        left, right = before["bareAct"], after["bareAct"]
        a, b = left.split(), right.split()
        edits = []
        if a != b:
            for change, i, j, m, n in SequenceMatcher(
                None, a, b, autojunk=False
            ).get_opcodes():
                if change != "equal":
                    edits.append([" ".join(a[i:j]), " ".join(b[m:n])])
        state = (
            "TEXT_CHANGE"
            if edits
            else ("EXACT_MATCH" if left == right else "LAYOUT_ONLY")
        )
        records.append(
            dict(
                id=cid,
                title=before["title"],
                category="statute",
                state=state,
                pages=after["provenance"]["page_or_para"],
                edits=edits,
                baseline_sha256=sha256_hex(left.encode()),
                proposed_sha256=sha256_hex(right.encode()),
                action="Compare source boundaries, amendments and dates."
                if edits
                else "Covered by the common reference approval gate.",
            )
        )
    return records, ref.digest, [e.code for e in issues]


def sources(evidence, ledgers):
    registry = review.indexed_rows(review.read_json(review.REGISTRY)["cases"], "id")
    inventory = review.read_json(INVENTORY)
    info = review.indexed_rows(inventory["cases"], "case_id")
    if set(registry) != set(info) or len(info) != 50:
        raise ValueError("Inventory does not match the frozen register")
    acquired = review.read_acquisition(evidence, ledgers)
    if set(acquired) - registry.keys():
        raise ValueError("Unknown case in private ledger")
    notes = defaultdict(list)
    for note in inventory["source_metadata_notes"]:
        notes[note["case_id"]].append(
            note["field"] + " · " + note["observed"] + " · " + note["pinpoint"]
        )
    jobs, rows = {}, []
    catalog = metadata.load_catalog()
    for cid, plan in registry.items():
        spec, entry = info[cid], acquired.get(cid)
        record = catalog.get(cid)
        if record:
            row_title = record["canonical_display_title"]
            row_citation = record["primary_citation"] or plan["citation"]
        else:
            row_title = plan["title"]
            row_citation = plan["citation"]
        row = dict(
            id=cid,
            category="case",
            title=row_title,
            citation=row_citation,
            state="FLAGGED",
            notes=notes[cid],
            reasons=[],
            leads=[],
            source_status=spec["status"],
            metadata_verification_state=record["verification_state"] if record else "UNKNOWN",
            metadata_conflicts=list(record["registry_conflicts"]) if record else [],
            metadata_review_required=bool(record and record["unresolved_conflicts"]),
        )
        rows.append(row)
        if cid == review.PILOT_CASE:
            row.update(
                state="HUMAN_VERIFIED", action="Existing pilot review. No new decision."
            )
            continue
        if spec["status"] != "ACQUIRED_BASELINE_RECONCILED":
            row["reasons"].append(spec["status"])
            row["action"] = (
                spec.get("next_action")
                or "Inspect the scan boundaries, parties, coram and disposition."
            )
            continue
        if not entry or entry.get("status") != "ACQUIRED":
            row.update(
                state="UNREVIEWED",
                action="Load the private ledger and frozen files on the evidence host.",
            )
            row["reasons"].append(
                "EVIDENCE_UNAVAILABLE" if not entry else "LEDGER_CONFLICT"
            )
            if entry:
                row["state"] = "FLAGGED"
            continue
        try:
            if (entry.get("document_sha256"), entry.get("text_sha256")) != (
                spec["document_sha256"],
                spec["text_sha256"],
            ):
                raise ValueError("INVENTORY_DIGEST_MISMATCH")
            cached = review.verify_cached(entry, evidence)
            if cached["page_count"] != spec["page_count"] or cached["image_only_pages"]:
                raise ValueError("CHECK_IMAGE_OR_PAGE_COUNT")
        except (
            ValueError,
            KeyError,
            OSError,
            TypeError,
            AttributeError,
            IndexError,
        ) as err:
            reason = str(err)
            row["reasons"].append(
                reason
                if re.fullmatch("[A-Z_]{3,60}", reason)
                else "INVALID_SOURCE_CACHE"
            )
            row["action"] = (
                "Reconcile the private copy with the recorded source before processing."
            )
            continue
        index = spec.get("index_metadata", {})
        row.update(
            source_sha256=cached["source_sha256"],
            extraction_version=entry["extraction_version"],
            source_url=spec["source_url"],
            inventory_date=inventory["as_of_utc"],
            index_date=index.get("decision_date"),
            effective_decision_date=record.get("decision_date") if record else index.get("decision_date"),
            text_sha256=cached["text_sha256"],
            pages=str(cached["page_count"]) + " PDF pages",
            state="SOURCE_VERIFIED",
            action="Queued for private drafting. Source hashes match. Identity still needs checking.",
        )
        if record and record["unresolved_conflicts"]:
            row.update(
                state="FLAGGED",
                reasons=[f"METADATA_CONFLICT_{x}" for x in record["unresolved_conflicts"]],
                action="Resolve primary-source metadata conflicts before any inference.",
            )
            continue
        if index.get("decision_year") != plan.get("decision_year"):
            row["notes"].append(
                f"Metadata reconciled: verified decision year {index.get('decision_year')} "
                f"(registry year {plan.get('decision_year')} is an unverified discovery clue)."
            )
        if record and record["registry_conflicts"]:
            for conflict in record["registry_conflicts"]:
                row["notes"].append(
                    f"Verified primary-source correction {conflict.get('field')}: "
                    f"registry {conflict.get('registry')} -> {conflict.get('verified')}."
                )
        for note in inventory["source_metadata_notes"]:
            if (
                note["case_id"] == cid
                and note["field"] == "decision_date"
                and note["observed"] != index.get("decision_date")
            ):
                resolution = (record or {}).get("decision_date_resolution") or {}
                resolved = (
                    record is not None
                    and record.get("decision_date") == note["observed"]
                    and resolution.get("status") in {"SIGNATURE_PAGE_VERIFIED", "FROZEN_JUDGMENT_VERIFIED"}
                    and resolution.get("original_index_decision_date") == index.get("decision_date")
                )
                if resolved:
                    row["notes"].append(
                        f"Metadata reconciled: verified decision date {record.get('decision_date')} "
                        f"(original acquisition index date {index.get('decision_date')} preserved as a clue)."
                    )
                else:
                    row.update(
                        state="FLAGGED",
                        reasons=["REPORTED_DATE_CONFLICT"],
                        action="Compare the date on the judgment with the index before drafting.",
                    )
        scan = defaultdict(set)
        for p in cached["pages"]:
            for token in MENTION.findall(p["text"]):
                scan[token.upper()].add(p["page"])
        for target in plan["linked_provisions"]:
            token = target.split(":S")[-1]
            row["leads"].append(dict(target=target, pages=sorted(scan[token])))
        verified_plan = dict(plan)
        if record:
            verified_plan["title"] = record["canonical_display_title"]
            if record["primary_citation"]:
                verified_plan["citation"] = record["primary_citation"]
            verified_plan["decision_year"] = record["decision_year"]
            verified_plan["decision_date"] = record.get("decision_date")
            verified_plan["index_decision_date"] = record.get("index_decision_date")
            verified_plan["historical_title_aliases"] = list(record["historical_title_aliases"])
            verified_plan["registry_title"] = plan["title"]
            verified_plan["registry_citation"] = plan["citation"]
            verified_plan["metadata_verification_state"] = record["verification_state"]
        jobs[cid] = (verified_plan, spec, cached)
    documents = defaultdict(list)
    for cid, (_, _, data) in jobs.items():
        for field in ("source_sha256", "text_sha256"):
            documents[data[field]].append(cid)
    duplicates = {cid for ids in documents.values() if len(ids) > 1 for cid in ids}
    for row in rows:
        if row["id"] in duplicates:
            jobs.pop(row["id"])
            row.update(
                state="FLAGGED",
                reasons=["SOURCE_COLLISION"],
                action="Compare identities and report boundaries.",
            )
    return rows, jobs


def packet(job):
    plan, spec, cached = job
    return {
        "case_id": plan["id"],
        "source_sha256": cached["source_sha256"],
        "text_sha256": cached["text_sha256"],
        "registry_hint": plan,
        "index_hint": spec["index_metadata"],
        "pages": [{"page": p["page"], "text": p["text"]} for p in cached["pages"]],
    }
