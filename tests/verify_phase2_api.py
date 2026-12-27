#!/usr/bin/env python3
"""Phase 2 local API smoke checks (requires `npm run dev` on port 4321)."""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("LEXGRAPH_BASE_URL", "http://127.0.0.1:4321")


def req(path: str, method: str = "GET") -> tuple[int, dict]:
    request = urllib.request.Request(BASE + path, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def main() -> int:
    checks: list[tuple[str, bool]] = []

    st, d = req("/api/search?q=Section%201%20ICA")
    checks.append(("Section 1 ICA -> instrument root", st == 200 and d["mode"] == "exact" and d["results"][0]["node_id"] == "IN_CEN_1872_09"))
    st, d = req("/api/search?q=25%20ICA")
    checks.append(("25 ICA -> S25", st == 200 and d["results"][0]["node_id"] == "IN_CEN_1872_09:S25"))
    st, d = req("/api/search?q=250%20ICA")
    checks.append(("250 ICA precision empty", st == 200 and d["results"] == []))
    st, d = req("/api/search?q=consideration")
    checks.append(("FTS consideration", st == 200 and d["mode"] == "fts" and len(d["results"]) >= 3))
    st, d = req("/api/search?q=%21%21%21")
    checks.append(("punctuation-only empty", st == 200 and d["mode"] == "empty"))
    st, d = req("/api/search?q=%E0%A4%85%E0%A4%A8%E0%A5%81%E0%A4%AC%E0%A4%82%E0%A4%A7")
    checks.append(("Hindi-only empty", st == 200 and d["mode"] == "empty"))
    st, _ = req("/api/search?q=contract&limit=-1")
    checks.append(("search invalid limit 400", st == 400))

    st, d = req("/api/node/IN_CEN_1872_09:S25")
    raw = json.dumps(d)
    checks.append(("S25 node active REL_PILOT_1", st == 200 and d["release_id"] == "REL_PILOT_1" and d["meta"]["revision_id"] == "REV_S25_1"))
    checks.append(("S25 clauses/explanations/illustrations complete", len(d["data"]["clauses"]) == 3 and len(d["data"]["explanations"]) == 2 and len(d["data"]["illustrations"]) == 7))
    checks.append(("S25 unreviewed fixture suppressed", "UNREVIEWED FIXTURE" not in raw and "editorialFixtures" not in raw))

    st, d = req("/api/node/CASE_1903_PC_MOHORI_BIBEE")
    checks.append(("case node verified, no Ratio Decidendi", st == 200 and "ratio decidendi" not in json.dumps(d).lower()))
    st, _ = req("/api/node/IN_CEN_1872_09:S99")
    checks.append(("unknown node 404", st == 404))
    st, _ = req("/api/node/bad-id")
    checks.append(("invalid node id 400", st == 400))

    st, d = req("/api/acts/IN_CEN_1872_09/manifest")
    checks.append(("manifest REL_PILOT_1 + 8 nodes", st == 200 and d["release_id"] == "REL_PILOT_1" and len(d["manifest"]["nodes"]) == 8))
    st, _ = req("/api/acts/not-an-act/manifest")
    checks.append(("invalid instrument 400", st == 400))
    st, _ = req("/api/acts/IN_CEN_9999_00/manifest")
    checks.append(("unknown instrument 404", st == 404))

    st, d = req("/api/graph/ego/CASE_1903_PC_MOHORI_BIBEE")
    checks.append(("graph suppresses unreviewed CASE->S2 edge", st == 200 and [n["node_id"] for n in d["nodes"]] == ["CASE_1903_PC_MOHORI_BIBEE", "IN_CEN_1872_09:S11"]))
    st, _ = req("/api/graph/ego/IN_CEN_1872_09:S25?offset=-1")
    checks.append(("graph negative offset 400", st == 400))
    st, _ = req("/api/graph/ego/IN_CEN_1872_09:S25?limit=abc")
    checks.append(("graph invalid limit 400", st == 400))
    st, _ = req("/api/graph/ego/IN_CEN_1872_09:S99")
    checks.append(("graph unknown node 404", st == 404))

    st, _ = req("/api/enrich/IN_CEN_1872_09:S25", method="POST")
    checks.append(("public enrichment disabled 503", st == 503))

    for name, ok in checks:
        print(f"{'PASS' if ok else 'FAIL'} - {name}")
    passed = sum(1 for _, ok in checks if ok)
    print(f"PHASE 2 API SMOKE: {passed}/{len(checks)} passed")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
