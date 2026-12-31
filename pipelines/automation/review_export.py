"""Offline repair of the pinned seven-card export. Never changes any review records.

Run with --dashboard and --out for a marked archival copy. Supply all of
--store, --evidence-dir, --ledger for private replay on the evidence host.
Exit 1 means a review packet still has incomplete evidence, 2 means bad input.
"""
from __future__ import annotations

import argparse
import hashlib
from html import escape, unescape
import json
import os
from pipelines import host_io
from pathlib import Path
import re
import tempfile

from pipelines.cases import review
from . import evidence, indexed, privacy
from .audit_replay import recover, require

# Only the exact offline upload can supply markup. Everything else is escaped.
INPUT_HASH = "87365f8a17a29dbc84dc579159733bbee5d6598d54925dfc6d1c9b26fe806be7"
# Archived sizes are invariants for these 7 receipts, never limits on new cases.
CASES = {
    "CASE_1951_SC_MACPHERSON_APPANNA": (9, 34, 1211, 3, "MacPherson",
        "Keep FACT_03 in human review. Payment and occupation appear in the judgment. "
        "The quoted account does not establish a completed conveyance."),
    "CASE_1989_SC_ITC_GEORGE_JOSEPH": (6, 25, 8052, 1, "ITC",
        "The old audit accepted AIR 1989 SC 83. The court header gives AIR 1989 SC 839. "
        "Review the Section 20 analysis, the trawlers’ quality, the licence permission, "
        "the arbitration stay and the procedural history before considering a new draft."),
    "CASE_1971_SC_HUKUM_SINGH": (8, 22, 7287, 1, "Hakam Singh",
        "The court uses Hakam Singh. Preserve the historical Hukum alias and stable identifier. "
        "The original citation has no recorded evidence IDs. A corrected display does not resolve that defect."),
    "CASE_1970_SC_MC_CHACKO": (12, 31, 1714, 6, "M.C. Chacko",
        "Check the precise modification of the High Court decree, the relief for Chacko and "
        "Schedule A property, and the costs order. Keep the conflicting AIR pages out of the primary citation."),
    "CASE_1998_SC_TARSEM_SINGH": (13, 34, 13477, 6, "Tarsem Singh",
        "Check the ₹77,000 refund and the limit on enforcing a severable term. "
        "Record the dismissal of the special leave petition accurately on court PDF page 8."),
    "CASE_1954_SC_SATYABRATA_GHOSE": (14, 36, 1001, 9, "Satyabrata Ghose",
        "Explain when an express or implied contingency within the contract brings Section 32 "
        "or a similar provision into play. Distinguish statutory frustration under Section 56. "
        "Apply the distinction to the temporary requisition."),
    "CASE_1959_SC_GHERULAL_PARAKH": (12, 38, 407, 4, "Gherulal Parakh",
        "Require body evidence for wheat. Check the partial award, the two firms and the interest ruling. "
        "Preserve the qualification concerning exceptional developments in public policy on court PDF page 22."),
}
MAC = next(iter(CASES))
CARD = re.compile(r"<section class='card' id='([A-Z0-9_]+)'>(.*?)</section>", re.S)
GROUP = re.compile(r"<ul class='claims'>(.*?)</ul>(?=\s*<h[34]>)", re.S)
SUMMARY = re.compile(r"<li><b>([^<]*)</b>: (.*?) <span class='verdict'>", re.S)
STYLE = """
:root{color-scheme:light;--ink:#18293b;--muted:#475e70;--amber:#965511;--border:#d8dfe2}
*{box-sizing:border-box}html{scroll-padding:1rem;background:#f1f3f3;color:var(--ink)}
body{margin:0 auto;max-width:1100px;font:16px/1.56 system-ui,sans-serif;padding:clamp(12px,3vw,36px);overflow-wrap:anywhere}
h1,h2{font-family:Georgia,serif;line-height:1.15;margin:0 0 .5rem;font-weight:500}
h1{font-size:clamp(2rem,5vw,3.45rem)}h2{font-size:clamp(1.65rem,4vw,2.45rem)}
h3,h4{font-size:1.07rem;margin:1.8rem 0 .5rem}p{margin:.6rem 0}
header,.card,details{border-radius:14px;padding:clamp(14px,3.4vw,36px);margin:0 0 1.4rem;background:white;border:1px solid var(--border)}
header{background:#132837;color:#fff9ec;border:0}header p{max-width:49rem;color:#d3e0e5}
small,.label{font:bold .74rem/1.6 system-ui;letter-spacing:.1em;text-transform:uppercase}
header small{color:#edc988}nav{display:flex;flex-wrap:wrap;gap:.5rem;margin-top:1.4rem}
nav a,.pill,.verdict{display:inline-block;padding:.28rem .65rem;border-radius:5px;background:#e8f1f5;color:#1a3f58;text-decoration:none;font-size:.82rem;font-weight:600}
nav a{background:#213f50;color:white;border:1px solid #4c6473}nav a:hover,nav a:focus{background:#316179}
a{color:#136274;text-underline-offset:3px}a:focus,summary:focus{outline:3px solid #cf9124}
.flex{display:flex;gap:1.4rem;flex-wrap:wrap;margin:1.3rem 0}.flex strong{display:block;font-size:1.7rem;color:white}
.flex div{font-size:.85rem;color:#ebd09c}.flagline,.pending{color:#8b400e}.pending{background:#fff0d8}
.box,aside{background:#fff6e4;border-left:4px solid #b87723;padding:1rem;margin:1.2rem 0}
aside{background:#ebf3f3;border-color:#167076}aside a{display:inline-block;margin-top:.5rem}
.muted,.ev,.role{font-size:.9rem;color:var(--muted)}.ev{margin:.3rem 0}
ul{padding-left:1.35rem}ul.claims{list-style:none;padding:0}
ul.claims>li{padding:.9rem 0;border-top:1px solid var(--border)}
ul.claims>li>b:empty::before{content:'ID unavailable';color:#845123;font-weight:500}
.guide{border-color:#a2c4c2;background:#f6fbfa} .guide li+li{margin-top:.7rem}
.verdict.adverse{background:#ffe1de;color:#81261e;font-weight:700}
ul.passages{font-size:.87rem;margin:.7rem 0 0;padding-left:1rem}
blockquote{margin:.5rem 0 1rem;background:#f4f6f7;border-radius:5px;padding:.8rem;font:1rem/1.65 Georgia,serif;white-space:pre-wrap}
table{border-collapse:collapse;width:100%;font-size:.875rem;table-layout:auto;margin:.6rem 0}
th,td{border:1px solid var(--border);padding:.55rem;vertical-align:top;text-align:left;overflow-wrap:anywhere}
th{background:#eaf0f2}.meta th{width:26%}summary{cursor:pointer;font-weight:bold}
details{padding:1rem}.table-wrap{overflow-x:auto;max-width:100%}.table-wrap>table:not(.meta){min-width:570px}
@media(max-width:600px){.meta th{width:36%}body{font-size:15px}.flex{display:grid;grid-template-columns:1fr 1fr;gap:.7rem}.flex strong{font-size:1.4rem}h1{font-size:2rem}}
@media print{body{max-width:none;padding:0}nav{display:none}.card{break-before:page;border:0}.table-wrap{overflow:visible}}
"""


# These numbers are reading order in the pinned archive, never claim IDs or
# substitutes for the absent private audit. Pages refer only to the linked copy.
READING_GUIDE = {
    "MacPherson": [
        ("Disputed fact", 3, "The original description of White as a friend and the later assertion of transfer require separate checks. Keep the narrower payment and occupation proposal pending."),
    ],
    "ITC": [
        ("Identity", 1, "Retain the old audit with the page error visible. Require fresh citation evidence before using the corrected metadata."),
        ("Coverage", 26, "Check which order the Supreme Court left standing, how it treated the arbitration clause and the limits of its intervention. Trace each point back through the reasons."),
    ],
    "Hakam Singh": [
        ("Title and jurisdiction", 3, "Check the contract clause against the court’s reasoning. The parties could choose one of the courts that already had jurisdiction. They could not give jurisdiction to a court that lacked it."),
        ("Application", 4, "Check the company’s principal office and the basis for the Bombay court’s jurisdiction. Keep the stable identifier despite the spelling correction."),
    ],
    "M.C. Chacko": [
        ("1–2, 5", 2, "Distinguish the bank’s overdraft, the father’s guarantee and the separate claims against family members. The guarantor died during the proceedings."),
        ("3–4", 3, "Describe Exhibit D-1 as styled a partition. Explain the allocation of property and clause 17 without assuming it imposed a charge."),
        ("6, 8, 11", 4, "Check the intention to make specific property answer for the debt. The arrangement among family members did not by itself give the bank a charge."),
        ("7, 9, 12", 5, "Distinguish the bank’s position as an outsider from a person entitled to enforce a recognised beneficiary or family arrangement exception."),
        ("10", 6, "The Court modified the decree. Chacko had no personal liability and the Schedule A property was not liable for this guarantee. Each side bore its own costs."),
    ],
    "Tarsem Singh": [
        ("1–3", 1, "Preserve the sequence. The trial court granted specific performance. The lower appellate court changed the relief."),
        ("2–3, 9", 3, "Include both the area and the rate dispute. The lower appellate relief included 6% yearly interest from contract to refund. Keep that distinct from the earlier cases discussed later."),
        ("4, 7, 11", 5, "Link the Section 20 analysis to the essential factual mistake shared by the parties."),
        ("5, 8, 12", 6, "The forfeiture term fell with this agreement. A term that constitutes a separate, independent, severable agreement may be considered separately."),
        ("6, 9–10, 13", 8, "Connect the Section 65 restitution discussion to the ₹77,000 received. The Court dismissed the special leave petition."),
    ],
    "Satyabrata Ghose": [
        ("1–2", 3, "The judgment dates the purchaser’s agreement to 5 August 1940. Avoid assigning that date or year to the launch of the entire development scheme without separate proof."),
        ("3–4", 4, "Distinguish the successive requisition orders beginning in 1941 from the company’s November 1943 notice. Check the response on the following page."),
        ("5, 8, 12–14", 9, "Explain why a contractual contingency can engage Section 32 or a similar provision. Section 56 operates by law when the event falls outside the contractual arrangement."),
        ("6, 9", 10, "Check the reasoning about Indian contracts for sale of land before generalising from English law."),
        ("7, 10", 12, "Connect the temporary interruption, lack of a fixed development deadline and wartime conditions to the conclusion on frustration."),
        ("11", 13, "The Court set aside the High Court judgment and decree, restored those of the courts below and awarded the plaintiff costs in all courts."),
    ],
    "Gherulal Parakh": [
        ("1", 3, "The commodity appears in the headnote of this court copy. Omit the commodity unless a judgment-body passage is located."),
        ("2–3", 4, "Separate the two firms. Payment was established for one and lacked satisfactory evidence for the other. The High Court granted partial relief and disallowed interest."),
        ("4–7, 10", 7, "Check both the Section 30 treatment of wagers and the separate Section 23 question concerning the collateral partnership."),
        ("8, 11", 22, "The Court counselled restraint on new grounds of public policy while acknowledging the possibility of exceptional developments."),
        ("8–9, 12", 27, "Read the closing pages for the scope of the immorality discussion and the order dismissing the appeal with costs. Avoid turning the holding into a universal statement about all betting laws."),
    ],
}


def reading_guide(name, doc):
    items = "".join(
        f'<li><strong>{escape(label)}</strong> · <a href="https://api.sci.gov.in/jonew/judis/{doc}.pdf#page={page}">'
        f'Court PDF p. {page} ↗</a><p>{escape(note)}</p></li>'
        for label, page, note in READING_GUIDE[name])
    return ('<details class="guide"><summary>Source notes and proposed edits</summary>'
            '<p>Numbers follow the order of the statements below. They are local reading aids only. '
            'The links open the Supreme Court copy at the start of the relevant discussion. '
            'These notes carry no audit verdict.</p><ul>' + items + '</ul></details>')


def norm(s):
    return " ".join(s.split())


def render_claim(claim, record):
    key = claim["claim_id"]
    check = record["checks"][key]
    evidence = list(dict.fromkeys(claim["evidence_ids"] + check["evidence_ids"]
                                  + check["contrary_evidence_ids"]))
    require(evidence and check["id"] == key, "CHECK_ID_MISMATCH")
    parts = [f'<li><b>{escape(key)}</b>: {escape(claim["summary"])} ',
             f'<span class="verdict">{escape(check["verdict"])}</span>',
             f'<div class="muted">Auditor: {escape(check["reason"])}</div>',
             f'<div class="ev">Evidence: {escape(", ".join(evidence))}</div>',
             '<ul class="passages">']
    for ref in evidence:
        block = record["blocks"][ref]
        require(block["case_id"] == record["case_id"] and block["evidence_id"] == ref,
                "CROSS_CASE_EVIDENCE_ID")
        roles = [name for name, refs in (("writer", claim["evidence_ids"]),
                                        ("audit support", check["evidence_ids"]),
                                        ("contrary", check["contrary_evidence_ids"])) if ref in refs]
        parts.extend((
            f'<li><b>{escape(ref)}</b> — physical PDF page {block["page"]}, printed reporter page unverified',
            f'<div class="role">{", ".join(roles)} · document characters [{block["start"]}, {block["end"]})</div>',
            f'<blockquote>{escape(block["text"])}</blockquote></li>',
        ))
    return "".join(parts) + "</ul></li>"


def hydrate(body, record, key):
    expected, occurrences = CASES[key][:2]
    stats = record["stats"]
    adverse = int(key == MAC)
    require(record["case_id"] == key and len(record["claims"]) == expected and
            stats["checks"] == expected + 5 and stats["evidence_requested"] == occurrences
            and stats["evidence_resolved"] == occurrences and
            stats["verdicts"] == {"SUPPORTED": expected + 5 - adverse,
                                  "CONTRADICTED": 0, "INSUFFICIENT": adverse}, "TOTALS_CONFLICT")
    if adverse:
        require(record["checks"]["FACT_03"]["verdict"] in ("INSUFFICIENT", "INSUFFICIENT_EVIDENCE"),
                "DISPUTE_CONFLICT")
    # Reconcile the whole archived transcript before replacing a single list.
    # Only a verified claim ID can select a verdict.
    groups = list(GROUP.finditer(body))
    require(len(groups) == 4, "CLAIM_GROUPS_CHANGED")
    mapped = {}
    for group, box in zip(groups, review.CASE_BOXES, strict=True):
        original = SUMMARY.findall(group[1])
        claims = [c for c in record["claims"] if c["box"] == box]
        require(claims and len(original) == len(claims), "CLAIM_COUNT_CONFLICT")
        for (old_id, text), claim in zip(original, claims, strict=True):
            require(norm(unescape(text)) == norm(claim["summary"])
                    and (not old_id or old_id == claim["claim_id"]), "ARCHIVE_TEXT_MISMATCH")
        mapped[group.start()] = "<ul class='claims'>" + "".join(
            render_claim(claim, record) for claim in claims) + "</ul>"
    # Keep historical metadata text visible. Check its reasons against the same audit.
    for name in indexed.RESERVED_CHECKS:
        check = record["checks"][name]
        rows = re.findall(r"<tr><td>" + name + r"</td><td>(.*?)</td><td>(.*?)</td></tr>", body, re.S)
        require(len(rows) == 1 and norm(unescape(rows[0][0])) == check["verdict"]
                and norm(unescape(rows[0][1])) == norm(check["reason"]), "METADATA_AUDIT_CONFLICT")
    return GROUP.sub(lambda m: mapped[m.start()], body)


def render(raw, records=None, failures=None):
    require(hashlib.sha256(raw).hexdigest() == INPUT_HASH, "DASHBOARD_INPUT_HASH_MISMATCH")
    source = raw.decode("utf-8")
    cards = CARD.findall(source)
    require([cid for cid, _ in cards] == list(CASES), "ARCHIVE_IDENTITY_CONFLICT")
    records, failures = records or {}, dict(failures or {})
    sections, recovered, missing, clipped = [], 0, 0, 0
    nav = []
    for i, (cid, body) in enumerate(cards, 1):
        count, refs, doc, page, name, note = CASES[cid]
        nav.append(f'<a href="#{cid}">{escape(name)}</a>')
        updated = None
        if cid in records:
            try:
                updated = hydrate(body, records[cid], cid)
            except (KeyError, TypeError, ValueError, IndexError) as e:
                failures[cid] = safe_code(e)
        if updated:
            body = updated
            recovered += count
            label = f'{count} claims reconciled with original evidence · {records[cid]["mode"]}'
        else:
            failures.setdefault(cid, "PRIVATE_RECORDS_UNAVAILABLE")
            if cid == MAC:
                clipped += 25
                label = "9 visible checks · all 25 passage previews are clipped · adverse finding retained"
            else:
                missing += count
                label = f"{count} claims lack individual checks in the archive · {refs} references reported in aggregate"
        body = body.replace("Approved six-field metadata grid", "Case metadata")
        body = body.replace("Complete metadata provenance", "Recorded provenance")
        body = body.replace("Five approved case sections", "Archived case summary")
        body = body.replace("Official source links", "Source copies")
        body = body.replace("Connected Nodes (fifth approved section)", "Connected Nodes · pending")
        body = body.replace("<span class='verdict'>NO_AUDIT_CHECK</span>",
                            "<span class='verdict pending'>NO_AUDIT_CHECK</span>")
        body = re.sub(r"""<span class=['"]verdict['"]>INSUFFICIENT""",
                      "<span class='verdict adverse'>INSUFFICIENT", body)
        body = body.replace("<div class='ev'>Evidence: </div>", "<div class='ev'>Evidence detail missing from export</div>")
        body = re.sub(r"(<table(?: class='meta')?>.*?</table>)", r'<div class="table-wrap">\1</div>', body, flags=re.S)
        body = body.replace("<h3>Physical generation usage", "<details><summary>Recorded usage</summary><h3>Physical generation usage")
        if "<summary>Recorded usage" in body:
            body += "</details>"
        if not updated:
            label += " · " + failures[cid]
        insert = f"""<aside><span class="label">Editorial review · proposal only</span>
        <p>{escape(note)}</p><a href="https://api.sci.gov.in/jonew/judis/{doc}.pdf#page={page}">Supreme Court PDF · page {page} ↗</a></aside>"""
        insert += reading_guide(name, doc)
        body = body.replace("</h2>", f"</h2><p class='flagline'>{escape(label)}</p>{insert}", 1)
        sections.append(f"<section class='card' id='{cid}'><small>CASE {i:02} / 07</small>{body}<a href='#top'>Back to index ↑</a></section>")
    status = "REVIEW_DATA_INCOMPLETE" if failures else "EVIDENCE_REPLAYED"
    html = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
    <title>LexGraph India · Evidence review</title><style>{STYLE}</style></head>
    <body><header id="top"><small>LexGraph India &nbsp; / &nbsp; Private editorial review &nbsp; / &nbsp; 5B.9.4</small>
    <h1>Seven cases under review</h1><p data-state="{status}"><b>{"Evidence incomplete" if failures else "Evidence replayed"}</b> · Release ineligible</p>
    <div class="flex"><div><strong>{74-missing} / 74</strong>Checks visible</div>
    <div><strong>{missing}</strong>Checks missing</div><div><strong>{clipped}</strong>Clipped previews</div>
    <div><strong>{recovered} / 74</strong>Claims replayed</div></div>
    <p>All historical verdicts remain machine findings. The four recent cards report 71 supported checks,
    including 20 metadata checks. The reported 139 references count occurrences. Only the original records
    can establish what each check covered. NO_AUDIT_CHECK marks a missing display record.
    It says nothing about whether an audit ran.</p>
    <p>Connected Nodes await review on all seven cards. Court PDFs and SCR scans have separate pagination.
    Proposals below are outside the audited text. No case receives human approval here.</p>
    <nav aria-label="Jump to case">{''.join(nav)}</nav></header>
    {''.join(sections)}<footer>Private review only · 127 candidate nodes · 1 of 50 human-reviewed at the recorded checkpoint.
    <p>Indian Supreme Court Judgments · Dattam Labs · <a href="https://creativecommons.org/licenses/by/4.0/">CC BY 4.0</a>.
    The archived extracts and summaries have been reformatted and annotated for review.</p></footer></body></html>"""
    return html, dict(status=status, claims_replayed=recovered, checks_missing=missing,
                      clipped_previews=clipped, failures=failures, publication_eligible=False)


def safe_code(error):
    text = str(error).split(":")[0]
    return text if re.fullmatch(r"[A-Z_]{4,60}", text) else "RECONCILIATION_REQUIRED"


def export_private(path, content):
    # Create once, including on interrupted writes and concurrent attempts.
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(stream.name)
    try:
        with stream:
            host_io.private_fd(stream.fileno(), tmp)
            stream.write(content.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        os.link(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("dashboard", "out", "store", "evidence-dir"):
        parser.add_argument("--" + name, type=Path, required=name in ("dashboard", "out"))
    parser.add_argument("--ledger", type=Path, action="append")
    args = parser.parse_args()
    supplied = (args.store, args.evidence_dir, args.ledger)
    if any(supplied) and not all(supplied):
        parser.error("Provide all private inputs or none")
    out = args.out.resolve()
    if out.is_relative_to(review.ROOT.resolve()) or out.exists() or args.out.is_symlink():
        parser.error("Choose a new private HTML file outside the repository")
    raw = args.dashboard.read_bytes()
    if hashlib.sha256(raw).hexdigest() != INPUT_HASH:
        parser.error("Expected the pinned later export. Original left unchanged.")
    records, failures = {}, {}
    if args.store:
        if not args.store.is_dir() or not args.evidence_dir.is_dir():
            parser.error("Private inputs must already exist")
        if any(out.is_relative_to(p.resolve()) for p in (args.store, args.evidence_dir)):
            parser.error("Keep export separate from the input evidence and audit stores")
        rows, jobs = evidence.sources(args.evidence_dir, args.ledger)
        for row in rows:
            key = row["id"]
            if key not in CASES:
                continue
            try:
                require(row["state"] == "SOURCE_VERIFIED" and key in jobs, "SOURCE_BLOCKED")
                # Do not export private restored values or cases blocked by screening.
                screen = privacy.screen_packet(evidence.packet(jobs[key]))
                require(not screen.redactions, "REDACTION_REVIEW_REQUIRED")
                records[key] = recover(jobs[key], args.store, key, terminal=(key == MAC))
            except (ValueError, KeyError, IndexError, TypeError, AttributeError, OSError) as e:
                failures[key] = safe_code(e)
    html, summary = render(raw, records, failures)
    export_private(out, html)
    print(json.dumps(summary, sort_keys=True))
    return int(bool(summary["failures"]))


if __name__ == "__main__":
    raise SystemExit(main())
