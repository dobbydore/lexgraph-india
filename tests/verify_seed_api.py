#!/usr/bin/env python3
"""Phase 5A local API + D1 verification for REL_SEED_STATUTES_1.

Requires `npm run dev` on port 4321 and the local state loaded via
`bash pipelines/seed/load_seed_local.sh --reset`.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = os.environ.get("LEXGRAPH_BASE_URL", "http://127.0.0.1:4321")
INSTRUMENT = "IN_CEN_1872_09"
RELEASE = "REL_SEED_STATUTES_1"
CHILD_COUNTS = {
    "IN_CEN_1872_09:S2": 10,
    "IN_CEN_1872_09:S16": 3,
    "IN_CEN_1872_09:S17": 6,
    "IN_CEN_1872_09:S18": 3,
    "IN_CEN_1872_09:S25": 5,
    "IN_CEN_1872_09:S27": 1,
    "IN_CEN_1872_09:S28": 7,
    "IN_CEN_1872_09:S56": 2,
    "IN_CEN_1872_09:S73": 3,
    "IN_CEN_1872_09:S74": 3,
}


def req(path: str, method: str = "GET") -> tuple[int, dict]:
    request = urllib.request.Request(BASE + path, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        body = exc.read()
        try:
            return exc.code, json.loads(body)
        except Exception:
            return exc.code, {"raw": body.decode("utf-8", "replace")}


def d1_rows(sql: str) -> list[dict]:
    result = subprocess.run(
        ["node_modules/.bin/wrangler", "d1", "execute", "lexgraph-index", "--local", "--command", sql],
        cwd=ROOT, capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr[-2000:])
    text = result.stdout
    payload = json.loads(text[text.find("[") :])
    return payload[0]["results"]


def search(q: str) -> tuple[int, dict]:
    return req("/api/search?q=" + urllib.parse.quote(q))


def main() -> int:
    checks: list[tuple[str, bool]] = []

    # 1. Health + disabled enrichment.
    st, d = req("/api/health")
    checks.append(("GET /api/health 200 with public enrichment disabled", st == 200 and d.get("ok") is True and d.get("public_enrichment_enabled") is False))
    st, d = req("/api/enrich/IN_CEN_1872_09:S25", method="POST")
    checks.append(("POST /api/enrich/:nodeId -> 503 disabled", st == 503 and d.get("public_enrichment_enabled") is False))

    # 2. Manifest counts + immutable content-addressed key.
    st, d = req(f"/api/acts/{INSTRUMENT}/manifest")
    manifest = d.get("manifest", {}) if st == 200 else {}
    counts = manifest.get("counts", {})
    nodes = manifest.get("nodes", [])
    by_type: dict[str, list[dict]] = {}
    for node in nodes:
        by_type.setdefault(node.get("node_type", ""), []).append(node)
    checks.append((
        "manifest active release / immutable content-addressed key",
        st == 200 and d.get("release_id") == RELEASE
        and d.get("meta", {}).get("r2_key") == f"acts/{INSTRUMENT}/manifests/{d.get('meta', {}).get('manifest_hash')}.json"
        and re.fullmatch(r"[0-9a-f]{64}", d.get("meta", {}).get("manifest_hash", "")) is not None,
    ))
    checks.append((
        "manifest counts: 1 instrument, 7 divisions, 75 provisions, 43 sub-clauses, 1 case, 126 statutory, 127 total",
        counts == {"instrument": 1, "divisions": 7, "provisions": 75, "sub_clauses": 43, "cases": 1, "statutory": 126, "total": 127}
        and len(nodes) == 127
        and len(by_type.get("INSTRUMENT", [])) == 1
        and len(by_type.get("DIVISION", [])) == 7
        and len(by_type.get("PROVISION", [])) == 75
        and len(by_type.get("SUB_CLAUSE", [])) == 43
        and len(by_type.get("CASE", [])) == 1,
    ))
    checks.append((
        "manifest partial coverage + Chapter VII repealed explicit",
        "partial coverage" in manifest.get("coverage_notice", "").lower()
        and "sections 1–75" in manifest.get("coverage_notice", "").lower()
        and "19a" in manifest.get("coverage_notice", "").lower()
        and "chapter vii" in manifest.get("coverage_notice", "").lower()
        and "repealed" in manifest.get("coverage_notice", "").lower()
        and "chapters viii onward" in manifest.get("coverage_notice", "").lower()
        and manifest.get("chapter_vii_repealed") is True,
    ))
    div_ids = {n["node_id"] for n in by_type.get("DIVISION", [])}
    checks.append((
        "manifest divisions are PRELIM + CH1..CH6 only (no CH7)",
        div_ids == {f"{INSTRUMENT}:PRELIM", *[f"{INSTRUMENT}:CH{i}" for i in range(1, 7)]},
    ))
    prov_ids = {n["node_id"] for n in by_type.get("PROVISION", [])}
    expected_provs = {f"{INSTRUMENT}:S{n}" for n in [str(i) for i in range(2, 76)] + ["19A"]}
    checks.append(("manifest provisions are S2..S75 + S19A (75, no S1)", prov_ids == expected_provs and f"{INSTRUMENT}:S1" not in prov_ids))
    checks.append((
        "manifest sub-clause rows have 10 Section 2 clauses and no :S1 children",
        sum(1 for n in by_type.get("SUB_CLAUSE", []) if n["node_id"].startswith(f"{INSTRUMENT}:S2:CL_")) == 10
        and not any(":S1:" in n["node_id"] for n in nodes),
    ))
    checks.append((
        "manifest exposes code_label/wikidata-free canonical paths cleanly for compound sections",
        {n["node_id"]: n.get("canonical_path") for n in by_type.get("SUB_CLAUSE", [])}.get(f"{INSTRUMENT}:S2:CL_D")
        == "/acts/indian-contract-act-1872/section-2/clause-d",
    ))

    # 3. Exact-identifier precision.
    st, d = search("Section 1 ICA")
    checks.append(("search 'Section 1 ICA' -> exact IN_CEN_1872_09 root", st == 200 and d.get("mode") == "exact" and [r["node_id"] for r in d.get("results", [])] == [INSTRUMENT]))
    st, d = search("Section 19A ICA")
    checks.append(("search 'Section 19A ICA' -> exact S19A", st == 200 and d.get("mode") == "exact" and [r["node_id"] for r in d.get("results", [])] == [f"{INSTRUMENT}:S19A"]))
    st, d = search("Section 25")
    checks.append(("search 'Section 25' -> scope_required (no wrong-Act guess)", st == 200 and d.get("mode") == "scope_required" and d.get("results") == [] and d.get("candidates") == [INSTRUMENT]))
    st, d = search("2(d)")
    checks.append(("search '2(d)' -> exact S2:CL_D only", st == 200 and d.get("mode") == "exact" and [r["node_id"] for r in d.get("results", [])] == [f"{INSTRUMENT}:S2:CL_D"]))
    st, d = search("250")
    checks.append(("search '250' -> empty exact lookup (never matches S25)", st == 200 and d.get("results") == [] and d.get("mode") == "exact"))
    st, d = search("25A")
    checks.append(("search '25A' -> empty exact lookup", st == 200 and d.get("results") == [] and d.get("mode") == "exact"))
    st, d = search("consideration")
    checks.append(("search 'consideration' -> ranked FTS rows constrained to active seed release", st == 200 and d.get("mode") == "fts" and len(d.get("results", [])) >= 3 and all(r.get("release_id") == RELEASE for r in d.get("results", []))))
    st, d = search("!!!")
    checks.append(("punctuation-only search -> empty", st == 200 and d.get("mode") == "empty"))
    st, d = search("अनुबंध")
    checks.append(("Devanagari-only search -> empty", st == 200 and d.get("mode") == "empty"))
    st, _ = req("/api/search?q=contract&limit=-1")
    checks.append(("search invalid limit -> 400", st == 400))

    # 4. Node content and ReviewState gating.
    st, d = req(f"/api/node/{INSTRUMENT}:S2")
    s2_text = d.get("data", {}).get("bareAct", "") if st == 200 else ""
    checks.append((
        "node S2 full parent bareAct keeps all ten clauses (a)-(j)",
        st == 200 and d.get("release_id") == RELEASE
        and all(marker in s2_text for marker in [f"({c}) " for c in "abcdefghij"])
        and "consideration" in s2_text.lower(),
    ))
    st, d = req(f"/api/node/{INSTRUMENT}:S19A")
    checks.append(("node S19A exists with full bareAct", st == 200 and "Power to set aside contract induced by undue influence" in d.get("data", {}).get("bareAct", "")))
    st, d = req(f"/api/node/{INSTRUMENT}:S25")
    raw_s25 = json.dumps(d, ensure_ascii=False)
    checks.append((
        "node S25 parent has 3 clauses / 2 explanations / 7 illustrations and all bareAct text",
        st == 200 and len(d.get("data", {}).get("clauses", [])) == 3
        and len(d.get("data", {}).get("explanations", [])) == 2
        and len(d.get("data", {}).get("illustrations", [])) == 7
        and "(g) A agrees to sell a horse" in d.get("data", {}).get("bareAct", ""),
    ))
    checks.append(("node S25 UNREVIEWED fixtures suppressed", "UNREVIEWED FIXTURE" not in raw_s25 and "UNREVIEWED_EDITORIAL_S25" not in raw_s25 and "editorialFixtures" not in raw_s25))
    st, d = req(f"/api/node/{INSTRUMENT}:S2:CL_A")
    checks.append((
        "new child 2(a) has verbatim bareAct and sibling pointers (next 2(b))",
        st == 200 and "(a) When one person signifies to another" in d.get("data", {}).get("bareAct", "")
        and (d.get("data", {}).get("nextSibling") or {}).get("node_id") == f"{INSTRUMENT}:S2:CL_B"
        and d.get("data", {}).get("prevSibling") is None,
    ))
    st, d = req(f"/api/node/{INSTRUMENT}:S2:CL_D")
    checks.append((
        "new child 2(d) preserves prev/next chain (2(c) <-> 2(e))",
        st == 200
        and (d.get("data", {}).get("prevSibling") or {}).get("node_id") == f"{INSTRUMENT}:S2:CL_C"
        and (d.get("data", {}).get("nextSibling") or {}).get("node_id") == f"{INSTRUMENT}:S2:CL_E",
    ))
    st, d = req(f"/api/node/{INSTRUMENT}:S16:SUB_2")
    checks.append(("child 16(2) is a SUB_SECTION child page with verbatim content", st == 200 and "(2) In particular and without prejudice" in d.get("data", {}).get("bareAct", "") and d.get("data", {}).get("child_kind") == "SUB_SECTION"))
    st, d = req(f"/api/node/{INSTRUMENT}:S17:EXP_1")
    checks.append(("child 17 Explanation is distinct EXPLANATION child", st == 200 and "Mere silence" in d.get("data", {}).get("bareAct", "") and d.get("data", {}).get("child_kind") == "EXPLANATION"))
    st, d = req(f"/api/node/{INSTRUMENT}:S28:EXC_2")
    checks.append(("child 28 Exception 2 is distinct EXCEPTION child", st == 200 and "questions that have already arisen" in d.get("data", {}).get("bareAct", "") and d.get("data", {}).get("child_kind") == "EXCEPTION"))
    st, d = req("/api/node/CASE_1903_PC_MOHORI_BIBEE")
    checks.append((
        "verified Mohori case node: citation, 5 dropboxes, zero Ratio Decidendi",
        st == 200 and d.get("release_id") == RELEASE and "ratio decidendi" not in json.dumps(d).lower()
        and set(d.get("data", {}).get("dropboxes", {})) == {"factsInSummary", "legalIssuesDiscussed", "judgment", "keyLegalTakeaways", "connectedNodes"}
    ))
    st, _ = req("/api/node/IN_CEN_1872_09:S99")
    checks.append(("node unknown -> 404", st == 404))
    st, _ = req("/api/node/bad-id")
    checks.append(("node invalid id -> 400", st == 400))

    # 5. Graph ego S2 exposes all ten statutorily linked child pages.
    st, d = req("/api/graph/ego/IN_CEN_1872_09:S2?limit=60")
    neighbor_ids = {n["node_id"] for n in d.get("nodes", [])} if st == 200 else set()
    checks.append((
        "graph ego S2 includes all 10 S2 sub-clause child nodes",
        st == 200 and {f"{INSTRUMENT}:S2:CL_{c}" for c in "ABCDEFGHIJ"} <= neighbor_ids,
    ))
    st, d = req("/api/graph/ego/CASE_1903_PC_MOHORI_BIBEE")
    checks.append((
        "graph CASE suppresses unreviewed treatment and exposes only verified S11",
        st == 200 and [n["node_id"] for n in d.get("nodes", [])] == ["CASE_1903_PC_MOHORI_BIBEE", f"{INSTRUMENT}:S11"],
    ))
    st, _ = req("/api/graph/ego/IN_CEN_1872_09:S25?offset=-1")
    checks.append(("graph negative offset -> 400", st == 400))
    st, _ = req("/api/graph/ego/IN_CEN_1872_09:S25?limit=abc")
    checks.append(("graph invalid limit -> 400", st == 400))
    st, _ = req("/api/graph/ego/IN_CEN_1872_09:S99")
    checks.append(("graph unknown node -> 404", st == 404))

    # 6. Direct local D1 integrity.
    active = d1_rows("SELECT release_id, last_action FROM active_release WHERE id = 1")
    checks.append(("D1 active release is REL_SEED_STATUTES_1", len(active) == 1 and active[0]["release_id"] == RELEASE and active[0]["last_action"] == "ACTIVATE"))
    counts_row = d1_rows(
        "SELECT (SELECT COUNT(*) FROM releases) releases, "
        "(SELECT COUNT(*) FROM release_nodes) release_nodes, "
        "(SELECT COUNT(*) FROM release_edges) release_edges, "
        "(SELECT COUNT(*) FROM release_search_index) fts_rows, "
        "(SELECT COUNT(*) FROM release_manifests) manifests"
    )[0]
    checks.append((
        "D1 retains pilot releases and adds seed release (3 releases / 143 nodes / 143 FTS / 3 manifests)",
        counts_row["releases"] == 3 and counts_row["release_nodes"] == 143
        and counts_row["fts_rows"] == 143 and counts_row["manifests"] == 3,
    ))
    seed_counts = d1_rows(
        "SELECT node_type, COUNT(*) c, SUM(subclause_count) sc, SUM(has_subclauses) hs "
        "FROM release_nodes WHERE release_id = 'REL_SEED_STATUTES_1' GROUP BY node_type"
    )
    by_nodetype = {r["node_type"]: r for r in seed_counts}
    checks.append((
        "D1 seed node types: 1 root / 7 division / 75 provision / 43 child / 1 case",
        by_nodetype.get("INSTRUMENT", {}).get("c") == 1 and by_nodetype.get("DIVISION", {}).get("c") == 7
        and by_nodetype.get("PROVISION", {}).get("c") == 75
        and by_nodetype.get("SUB_CLAUSE", {}).get("c") == 43
        and by_nodetype.get("CASE", {}).get("c") == 1,
    ))
    checks.append((
        "D1 seed subclause_count per parent matches frozen manifest counts (S2=10, S16=3, S17=6, S18=3, S25=5, S27=1, S28=7, S56=2, S73=3, S74=3)",
        {r["node_id"]: r["subclause_count"] for r in d1_rows(
            "SELECT node_id, subclause_count FROM release_nodes WHERE release_id='REL_SEED_STATUTES_1' AND node_type='PROVISION' AND subclause_count > 0"
        )} == CHILD_COUNTS,
    ))
    pilot_fixtures = d1_rows(
        "SELECT (SELECT COUNT(*) FROM release_nodes WHERE release_id='REL_PILOT_1') p1_nodes, "
        "(SELECT COUNT(*) FROM release_nodes WHERE release_id='REL_PILOT_2') p2_nodes, "
        "(SELECT status FROM releases WHERE release_id='REL_PILOT_1') p1_status, "
        "(SELECT status FROM releases WHERE release_id='REL_PILOT_2') p2_status"
    )[0]
    checks.append((
        "REL_PILOT_1/REL_PILOT_2 regression fixtures remain present and testable",
        pilot_fixtures["p1_nodes"] == 8 and pilot_fixtures["p2_nodes"] == 8
        and pilot_fixtures["p1_status"] == "PUBLISHED" and pilot_fixtures["p2_status"] == "ROLLED_BACK",
    ))
    checks.append((
        "D1 history records pilot lifecycle then seed activation (4 events, last seed)",
        d1_rows("SELECT COUNT(*) c, (SELECT release_id FROM release_activation_history ORDER BY event_id DESC LIMIT 1) last FROM release_activation_history")[0]
        == {"c": 4, "last": RELEASE},
    ))
    checks.append((
        "D1 seed edges include 82 PART_OF, 43 SUB_CLAUSE, 15 CROSS_REF and 1 VERIFIED INTERPRETS",
        d1_rows("SELECT rel_type, COUNT(*) c FROM release_edges WHERE release_id='REL_SEED_STATUTES_1' GROUP BY rel_type ORDER BY rel_type")
        == [{"rel_type": "CROSS_REF", "c": 15}, {"rel_type": "INTERPRETS", "c": 1}, {"rel_type": "PART_OF", "c": 82}, {"rel_type": "SUB_CLAUSE", "c": 43}],
    ))
    checks.append((
        "D1 S2 third child payload revision matches active seed release",
        d1_rows("SELECT revision_id FROM release_nodes WHERE release_id='REL_SEED_STATUTES_1' AND node_id='IN_CEN_1872_09:S2:CL_C'")[0]["revision_id"]
        == "REV_SEED_IN_CEN_1872_09_S2_CL_C",
    ))

    for name, ok in checks:
        print(f"{'PASS' if ok else 'FAIL'} - {name}")
    passed = sum(1 for _, ok in checks if ok)
    print(f"PHASE 5A SEED API + D1 INTEGRATION: {passed}/{len(checks)} passed")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
