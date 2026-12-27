#!/usr/bin/env python3
"""Independent, read-only statutory audit recipe. No builder imports.

The coordinates below were transcribed from the numbered lines of the frozen
India Code page snapshot, not from generated corpus cards. --propose creates a
new review file only; it cannot bless a proposal or replace the pinned file.
"""
from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import re
from pathlib import Path

SEED = Path(__file__).resolve().parent
SOURCES = SEED.parent / "pilot" / "sources"
REFERENCE_PATH = SEED / "reference" / "ica_126_reference.json"
INSTRUMENT_ID = "IN_CEN_1872_09"
VERSION = "ica-5b-raw-spans-v1"

# Physical PDF pages (1-based), frozen extraction lines (1-based). Each page
# begins with its number + blank line; these are the first non-body tail lines
# (footnote rule where present, otherwise the IndiaCode running footer).
TAIL = dict(zip(range(10, 33), (21,47,45,38,47,47,64,51,61,43,44,46,45,44,47,51,42,45,44,45,55,46,43)))
# Printed headings in the actual body, including 19A (not the PDF TOC).
SECTION_LINES = {
    10: ((2,16),), 11: ((3,22),(4,26)), 12: ((5,3),(6,22),(7,29),(8,37),(9,40)),
    13: ((10,5),(11,11),(12,14),(13,25),(14,27),(15,35)), 14: ((16,11),(17,36)),
    15: ((18,12),(19,20),("19A",44)), 16: ((20,11),(21,24),(22,55),(23,57)),
    17: ((24,35),(25,42)), 18: ((26,25),(27,27),(28,44)), 19: ((29,26),(30,40)),
    20: ((31,12),(32,16),(33,26),(34,32),(35,40)), 21: ((36,12),(37,22),(38,32)),
    22: ((39,8),(40,21),(41,30),(42,32),(43,36)), 23: ((44,14),(45,18),(46,28),(47,33),(48,40)),
    24: ((49,5),(50,12),(51,26),(52,37)), 25: ((53,3),(54,12),(55,31)),
    26: ((56,3),(57,21),(58,30),(59,36)), 27: ((60,8),(61,13),(62,18),(63,27),(64,40)),
    28: ((65,3),(66,18),(67,21),(68,30),(69,39)), 29: ((70,8),(71,16),(72,18),(73,29)),
    31: ((74,24),), 32: ((75,14),),
}
DIVISIONS = {
    "PRELIM": ((10,9),(10,10)), "CH1": ((11,20),(11,22)), "CH2": ((13,3),(13,5)),
    "CH3": ((20,10),(20,12)), "CH4": ((21,19),(21,22)), "CH5": ((28,28),(28,30)),
    "CH6": ((29,27),(29,29)),
}
GROUP_HEADINGS = {24:(17,34), 40:(22,20), 46:(23,27), 51:(24,25), 59:(26,35), 62:(27,17)}
SECTION_ENDS = {2:(11,20), 9:(13,3), 30:(20,10), 36:(21,19), 67:(28,28), 72:(29,27), 75:(32,22),
                5:(12,13), 55:(25,45)} | {n-1:p for n,p in GROUP_HEADINGS.items()}
STATE_BLOCKS = {"5": ((12,13),(12,22),"Uttar Pradesh Act, 57 of 1976, s. 2"),
                "55": ((25,45),(25,51),"Uttar Pradesh 57 of 1976, s. 26")}

# Per-occurrence raw source substitutions. Context spelling and counts must
# match exactly. Every edit points to the PDF footnote, even where an
# insertion's opening/closing delimiter lands on a different physical page.
EDITS = {
    "ROOT": ((10,"India 2[ 3***]","India ***",10,(2,3)), (10,"Saving—4***","Saving—***",10,(4,))),
    "10": ((13,"in 1[India] and","in India and",13,(1,)),(13,"writing2 or","writing or",13,(2,))),
    "11": ((13,"subject3, and","subject, and",13,(3,)),),
    "16": ((14,"1[16.","16.",14,(1,)),(14,"not induced by undue influence.]","not induced by undue influence.",14,(1,))),
    "17": ((14,"agent2, with","agent, with",14,(2,)),(14,"speak3, or","speak, or",14,(3,))),
    "19": ((15,"coercion,1***","coercion,***",15,(1,)),),
    "19A": ((15,"2[19A.","19A.",15,(2,)),(16,"interest as may seem just.]","interest as may seem just.",15,(2,))),
    "21": ((16,"1[India]","India",16,(1,)),(16,"\n2*","\n*",16,(2,)),(16,"\n3*","\n*",16,(3,))),
    "23": ((16,"law4; or","law; or",16,(4,)),),
    "25": ((17,"1[documents]","documents",17,(1,)),),
    "27": ((18,"1*","*",18,(1,)),),
    "28": ((18,"2[Every agreement,—","Every agreement,—",18,(2,)),(18,"is void to the extent.]","is void to the extent.",18,(2,)),
           (18,"3*****","*****",18,(3,)),(18,"arbitration4.","arbitration.",18,(4,)),
           (19,"1[Exception 3.—","Exception 3.—",19,(1,)),(19,"1956(1 of 1956).]","1956(1 of 1956).",19,(1,))),
    "43": ((22,"1[one or","one or",22,(1,)),(22,"more] of such joint","more of such joint",22,(1,))),
    "44": ((23,"promisors.1","promisors.",23,(1,)),),
    "45": ((23,"all jointly.2","all jointly.",23,(2,)),),
    "53": ((25,"compensation 1from","compensation from",25,(1,)),),
    "55": ((25,"intention to do so.2","intention to do so.",25,(2,)),),
    "56": ((26,"impossible or unlawful.1","impossible or unlawful.",26,(1,)),),
    "63": ((27,"performance1,or","performance,or",27,(1,)),(27,"claim2.","claim.",27,(2,)),
           (27,"3[composition]","composition",27,(3,))),
    "64": ((27,"received.4","received.",27,(4,)),),
    "66": ((28,"proposal1.","proposal.",28,(1,)),),
    "68": ((28,"incapable person.2","incapable person.",28,(2,)),),
    "70": ((29,"delivered1.","delivered.",29,(1,)),),
    "71": ((29,"bailee2.","bailee.",29,(2,)),),
    "74": ((31,"1[When a contract","When a contract",31,(1,)),(31,"way of penalty.]","way of penalty.",31,(1,)),
           (31,"2[Central Government]","Central Government",31,(2,)),(31,"3[State Government]","State Government",31,(3,)),
           (32,"1[(d)A gives","(d)A gives",32,(1,)),(32,"way of penalty.]","way of penalty.",32,(1,))),
}
# Amendment footnotes in the consolidation identify amending instruments.
# Only record the actual event date where the footnote reports one. A component
# event date is not the start of the entire consolidated current revision.
EVENTS = {
    "ROOT": (("Act 3 of 1951, s. 3 and Sch.","SUBSTITUTED",None,10,2),
             ("Act 34 of 2019, s. 95 and Fifth Schedule","OMITTED","2019-10-31",10,3),
             ("Act 10 of 1914, s. 3 and Second Schedule","REPEALED",None,10,4)),
    "16": (("Act 6 of 1899, s. 2","SUBSTITUTED",None,14,1),),
    "19": (("Act 6 of 1899, s. 3","REPEALED",None,15,1),),
    "19A": (("Act 6 of 1899, s. 3","INSERTED",None,15,2),),
    "25": (("Act 12 of 1891, s. 2 and Second Schedule, Pt. I","SUBSTITUTED",None,17,1),),
    "28": (("Act 1 of 1997, s. 2","SUBSTITUTED","1997-01-08",18,2),
           ("Act 1 of 1877, s. 2 and Schedule","REPEALED",None,18,3),
           ("Act 4 of 2013, s. 17 and Schedule","INSERTED","2013-01-18",19,1)),
    "74": (("Act 6 of 1899, s. 4","SUBSTITUTED",None,31,1),
           ("A.O. 1937","SUBSTITUTED",None,31,2),("A.O. 1950","SUBSTITUTED",None,31,3),
           ("Act 6 of 1899, s. 4","ADDED",None,32,1)),
}


def digest(value: bytes | str) -> str:
    return hashlib.sha256(value.encode("utf-8") if isinstance(value, str) else value).hexdigest()


def serialized(reference: dict) -> bytes:
    return (json.dumps(reference, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def flat(text: str) -> str:
    return re.sub(r"[ \t\r\n\f\v]+", " ", text).strip(" ")


class Pages:
    def __init__(self, value: list[str]):
        self.value = value
        self.lines = {p: [0] for p in TAIL}
        for p, offsets in self.lines.items():
            for ln in value[p-1].splitlines(keepends=True):
                offsets.append(offsets[-1] + len(ln))
        self.starts = {p: self.offset((p,3)) for p in TAIL}
        self.ends = {p: self.offset((p,n)) for p,n in TAIL.items()}

    def offset(self, coord: tuple[int, int]) -> int:
        p,line = coord
        return self.lines[p][line-1]

    def slices(self, start: tuple[int,int], end: tuple[int,int]) -> list[dict]:
        points = []
        for p in range(start[0], end[0]+1):
            a = start[1] if p == start[0] else self.starts[p]
            b = end[1] if p == end[0] else self.ends[p]
            if a < b and self.value[p-1][a:b].strip():
                points.append({"page":p,"start":a,"end":b})
        return points

    def marker(self, p: int, n: int) -> dict:
        # Preserve multiline footnote text, without the next footnote/footer.
        text = self.value[p-1]
        tail = text[self.ends[p]:]
        labels = list(re.finditer(r"(?m)^(\d+)\. |^IndiaCode$", tail))
        matches = [i for i,m in enumerate(labels) if m[1] == str(n)]
        if len(matches) != 1 or matches[0]+1 == len(labels):
            raise ValueError(f"missing or ambiguous footnote {p}:{n}")
        i = matches[0]
        a,b = (self.ends[p]+labels[j].start() for j in (i,i+1))
        return {"page":p,"number":n,"start":a,"end":b,"sha256":digest(text[a:b])}

    def evidence(self, spans: list[dict]) -> dict:
        raw = "".join(self.value[s["page"]-1][s["start"]:s["end"]] for s in spans)
        return {"segments":spans,"raw_sha256":digest(raw)}

    def boundary(self, pos: tuple[int,int], *, exclusive: bool = False) -> dict:
        p,i = pos
        line = bisect.bisect_right(self.lines[p], i)
        # Locate at a specific PDF character offset; context makes a short or
        # repeated lexical anchor (notably 'Illustrations') unambiguous.
        text = self.value[p-1]
        return {"page":p,"line":line,"offset":i,"anchor":text[i:i+100].rstrip(),
                "preceding_context":text[max(0,i-60):i].lstrip(),"exclusive":exclusive}

    def child_anchor(self, parent: dict, anchor: str, *, end: bool) -> tuple[int,int]:
        # Match the approved child's lexical key inside its exact raw parent,
        # in a character map that collapses wrap whitespace only. No global
        # first-match; an absent or repeated match stops proposal generation.
        strings = []
        positions = []
        space = True
        for seg in parent["segments"]:
            p,a,b = (seg[x] for x in ("page","start","end"))
            for i,c in enumerate(self.value[p-1][a:b], a):
                if c in " \t\r\n\v\f":
                    if space:
                        continue
                    c = " "
                space = c == " "
                strings.append(c)
                positions.append((p,i))
        hay = "".join(strings)
        matches = list(re.finditer(re.escape(anchor), hay))
        if not matches and end:
            edge = parent["end_boundary"]
            following = flat(self.value[edge["page"]-1][edge["offset"]:])
            if following.startswith(anchor):
                return (edge["page"], edge["offset"])
        if len(matches) != 1:
            raise ValueError(f"expected unique {anchor!r} in {parent['node_id']}, got {len(matches)}")
        p,i = positions[matches[0].start()]
        # Include the substitution's opening annotation in the raw child when
        # it starts there; exclude it from the previous child's raw span.
        if anchor.startswith("Exception 3.—") and self.value[p-1][i-2:i] == "1[":
            i -= 2
        return (p,i)


def edits_for(pages: Pages, key: str, spans: list[dict]) -> list[dict]:
    edits = []
    for p,before,after,footpage,notes in EDITS.get(key, ()):
        hits = [m.start() for m in re.finditer(re.escape(before), pages.value[p-1])
                if any(s["page"] == p and s["start"] <= m.start() and m.end() <= s["end"] for s in spans)]
        if len(hits) != (2 if before == "1[India]" else 1):
            raise ValueError(f"wrong annotation occurrence count for {key} {p}:{before!r}: {hits}")
        for offset in hits:
            edits.append({"page":p,"start":offset,"end":offset+len(before),"before":before,"after":after,
                          "footnotes":[pages.marker(footpage,n) for n in notes]})
    return sorted(edits,key=lambda x:(x["page"],x["start"]))


def audit_text(pages: Pages, spans: list[dict], edits: list[dict]) -> str:
    # Audit implementation walks character positions independently of the
    # production span splicer. It retains source line breaks.
    output = []
    for seg in spans:
        p,a,b = (seg[x] for x in ("page","start","end"))
        changes = {e["start"]: e for e in edits if e["page"] == p and a <= e["start"] < b}
        i = a
        while i < b:
            if i in changes:
                e = changes[i]
                if e["end"] > b:
                    raise ValueError("annotation straddles reference span")
                output.append(e["after"])
                i = e["end"]
            else:
                output.append(pages.value[p-1][i])
                i += 1
    return "\n".join(ln.rstrip(" \t") for ln in "".join(output).split("\n")).strip(" \t\n")


def markers(key: str, text: str) -> list[dict]:
    first = text.splitlines()[0].strip()
    result = [{"kind":"HEADING", "label":first.split("—",1)[0], "literal":first.split("—",1)[0]}]
    for ln in text.splitlines():
        m = re.match(r"^\s*(\([a-z0-9]+\)|Explanation(?: [1-9])?\.|Exception(?: [1-9])?\.|Illustrations?$)\s*(.*)", ln)
        if m:
            label, rest = m.groups()
            result.append({"kind":"STRUCTURAL","label":label,"literal":flat(label + (" " if ln.lstrip().startswith(label+" ") else "") + " ".join(rest.split()[:3]))})
    if key == "ROOT":
        result += [{"kind":"REQUIRED_ROOT","label":label,"literal":literal} for label,literal in (
            ("Section 1","1. Short title.—"),("Commencement","Extent, Commencement.—"),
            ("Saving","Saving—*** Nothing herein contained shall affect"))]
    if key in {"2","4","25"}:
        labels = ("abcdefghij" if key == "2" else "abc" if key == "4" else "abcdefg")
        if key == "25":
            for label in ("(1)","(2)","(3)","Explanation 1.—","Explanation 2.—"):
                result.append({"kind":"REQUIRED_S25_STRUCTURE","label":label,"literal":label})
        for c in labels:
            label = f"({c})"
            found = [m for m in result if m["kind"] == "STRUCTURAL" and m["label"] == label]
            if len(found) != 1:
                raise ValueError(f"expected one reference marker S{key}{label}")
            result.append({**found[0],"kind":"REQUIRED_CLAUSE" if key=="2" else "REQUIRED_ILLUSTRATION"})
    return result


def propose() -> dict:
    snapshot = (SOURCES / "a1872-9.pages.json").read_bytes()
    raw = Pages(json.loads(snapshot))
    pdf = (SOURCES / "a1872-9.pdf").read_bytes()
    meta_bytes = (SOURCES / "source_metadata.json").read_bytes()
    meta = json.loads(meta_bytes)
    record = (SOURCES / "india_code_item.json").read_bytes()
    child_bytes = (SEED / "manifests" / "ica_43_children.json").read_bytes()
    records = {}

    def at(pl: tuple[int,int]) -> tuple[int,int]:
        return pl[0], raw.offset(pl)

    def build(key: str, suffix: str, kind: str, begin: tuple[int,int], end: tuple[int,int],
              parent: dict | None = None, child: dict | None = None, parent_id: str | None = None) -> None:
        node_id = INSTRUMENT_ID + suffix
        spans = raw.slices(begin,end)
        if child:
            edits = [e for e in parent["annotations"]
                     if any(s["page"]==e["page"] and s["start"] <= e["start"] < s["end"] for s in spans)]
        else:
            edits = edits_for(raw,key,spans)
        canonical = audit_text(raw,spans,edits)
        entry = {"node_id":node_id,"node_type":kind,"parent_id":parent_id,
                 "page_start":spans[0]["page"],"page_end":spans[-1]["page"],
                 "start_boundary":raw.boundary(begin),"end_boundary":raw.boundary(end,exclusive=True),
                 **raw.evidence(spans), "annotations":edits,"markers":markers(key,canonical),
                 "normalized_sha256":digest(flat(canonical)),"line_preserved_sha256":digest(canonical),
                 "review":{"status":"PROPOSED","review_state":"UNREVIEWED","reviewer":None,"reviewed_at":None,
                           "comparand":"India Code English PDF + frozen page extraction; binding via reference SHA-256"}}
        if child:
            entry["child"] = {**{k:child[k] for k in ("kind","legal_marker","sort_order")},
                              "parent_segments":parent["segments"],"parent_raw_sha256":parent["raw_sha256"]}
            if canonical not in audit_text(raw,parent["segments"],parent["annotations"]):
                raise ValueError(f"child text is not contained in its exact parent: {node_id}")
        if key in STATE_BLOCKS:
            state_start,state_end,citation = STATE_BLOCKS[key]
            entry["jurisdictional_evidence"] = [{"jurisdiction":"IN_UP","amending_instrument":citation,
                                                  "effective_from":None,"effective_date_status":"UNKNOWN",
                                                  **raw.evidence(raw.slices(at(state_start),at(state_end)))}]
        entry["temporal"] = {"effective_from":None,"effective_to":None,"effective_date_status":"UNKNOWN",
                             "eligible_for_historical_claims": False,
                             "component_events":[{"amending_instrument":act,"event":event,"effective_date":day,
                                                 "effective_date_status":"REPORTED_BY_CONSOLIDATION" if day else "UNKNOWN",
                                                 "citation_evidence":raw.marker(p,n)} for act,event,day,p,n in EVENTS.get(key,())]}
        records[node_id] = entry

    build("ROOT","","INSTRUMENT",at((10,6)),at((10,16)))
    for name,(start,end) in DIVISIONS.items():
        build(name,":"+name,"DIVISION",at(start),at(end),parent_id=INSTRUMENT_ID)
    coords = [(n,(p,line)) for p,v in SECTION_LINES.items() for n,line in v]
    for i,(n,here) in enumerate(coords):
        nkey = str(n)
        numeric = int(nkey.rstrip("A"))
        parent = next(name for end,name in ((2,"PRELIM"),(9,"CH1"),(30,"CH2"),(36,"CH3"),(67,"CH4"),(72,"CH5"),(75,"CH6")) if numeric<=end)
        if not re.match(rf"(?:\d+\[)?{nkey}\.",raw.value[here[0]-1][raw.offset(here):]):
            raise ValueError(f"misindexed S{nkey}")
        stop = SECTION_ENDS.get(n) or coords[i+1][1]
        build(nkey,":S"+nkey,"PROVISION",at(here),at(stop),parent_id=INSTRUMENT_ID+":"+parent)
        if n in GROUP_HEADINGS:
            group = raw.slices(at(GROUP_HEADINGS[n]),at(here))
            records[INSTRUMENT_ID+":S"+nkey]["group_heading"] = raw.evidence(group)
    for item in json.loads(child_bytes)["children"]:
        parent = records[item["parent_id"]]
        span = item["source_span"]
        a = raw.child_anchor(parent,span["start_anchor"],end=False)
        b = at((18,34)) if item["id"].endswith(":S27:EXC_1") else raw.child_anchor(parent,span["end_anchor"],end=True)
        build(item["id"],item["id"][len(INSTRUMENT_ID):],"SUB_CLAUSE",a,b,
              parent=parent,child=item,parent_id=parent["node_id"])
        entry = records[item["id"]]
        legacy_pages = (span["page"],span.get("page_end",span["page"]))
        expected_pages = (18,18) if item["id"].endswith(":S28:EXC_2") else legacy_pages
        if (entry["page_start"],entry["page_end"]) != expected_pages:
            raise ValueError(f"child page range mismatch: {item['id']}")
        if expected_pages != legacy_pages:
            entry["legacy_page_range_correction"] = (
                "Exception 2 ends on PDF p.18; p.19 opens the separate Exception 3 insertion (1[)."
            )
    if len(records) != 126:
        raise ValueError("expected exactly 126 statutory nodes")
    return {"schema_version":"2.0","extraction_version":VERSION,
            "source":{"legislature":"CENTRAL","act_number":"9","act_year":1872,"handle":meta["india_code_handle"],
                      "identifier":meta["act_identifier"],"pdf_sha256":digest(pdf),"pdf_bytes":len(pdf),
                      "pages_sha256":digest(snapshot),"item_sha256":digest(record),"metadata_sha256":digest(meta_bytes),
                      "pages":len(raw.value),"extraction_tool":meta["extraction"]["tool"],
                      "retrieved_at":meta["retrieved_at"],"enacted_on":meta["enactment_date"],
                      "original_act_commenced_on":meta["enforcement_date"],
                      "extraction_at":None,"editorial_published_at":None},
            "children_manifest_sha256":digest(child_bytes),
            "review":{"status":"PROPOSED","review_state":"UNREVIEWED","approved":False,
                      "reviewer":None,"reviewed_at":None,"approval_evidence":None},
            "chapter_vii_repeal_evidence":raw.evidence(raw.slices(at((32,22)),at((32,23)))),
            "transformation_log":["Read exact half-open Unicode character spans from pinned physical PDF page extraction.",
                                  "Exclude page numbers and footer/footnote blocks; retain linked annotation source offsets.",
                                  "Exclude separately identified Uttar Pradesh blocks and preserve their exact raw spans/digests.",
                                  "Apply only per-occurrence annotation edits with exact bytes and footnote citations; preserve omission stars.",
                                  "Keep raw line breaks via spans; display removes trailing horizontal padding and outer blank lines only.",
                                  "Equality collapses runs of ASCII layout whitespace; no case, punctuation, ligature or vocabulary rewrites."],
            "nodes":records}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    opts = parser.add_mutually_exclusive_group()
    opts.add_argument("--propose", type=Path, help="write a new unapproved proposal outside reference/; never overwrite")
    opts.add_argument("--check", action="store_true", help="compare checked-in proposal to independent audit (default)")
    args = parser.parse_args()
    if args.propose and args.propose.resolve().is_relative_to(REFERENCE_PATH.parent):
        parser.error("proposal output must be outside the pinned reference directory")
    data = serialized(propose())
    if args.propose:
        with args.propose.open("xb") as f:
            f.write(data)
        print(f"PROPOSED / NOT APPROVED: {args.propose} sha256={digest(data)}")
    elif REFERENCE_PATH.read_bytes() != data:
        parser.error("checked-in proposal differs from the independent page/line audit; inspect in a disposable proposal")
    else:
        print(f"REFERENCE REPRODUCED: 126 statutory nodes; PROPOSED / NOT APPROVED; sha256={digest(data)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
