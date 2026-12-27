#!/usr/bin/env python3
"""Phase 2 local API smoke + Wrangler D1 integration checks.

Requires `npm run dev` on port 4321 and the local D1/R2 loaded via
`bash pipelines/pilot/load_local.sh`.
"""
from __future__ import annotations

import json
import os
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = os.environ.get("LEXGRAPH_BASE_URL", "http://127.0.0.1:4321")


def req(path: str, method: str = "GET") -> tuple[int, dict]:
    request = urllib.request.Request(BASE + path, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def d1_rows(sql: str) -> list[dict]:
    result = subprocess.run(
        ["npx", "wrangler", "d1", "execute", "lexgraph-index", "--local", "--command", sql],
        cwd=ROOT, capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr[-1500:])
    text = result.stdout
    payload = json.loads(text[text.find("[") :])
    return payload[0]["results"]


def search(q: str) -> tuple[int, dict]:
    return req("/api/search?q=" + urllib.parse.quote(q))


def main() -> int:
    checks: list[tuple[str, bool]] = []

    # 1. health
    st, d = req("/api/health")
    checks.append(("GET /api/health 200", st == 200 and d.get("ok") is True and d.get("public_enrichment_enabled") is False))

    # 2. search
    st, d = search("Section 1 ICA")
    checks.append(("'Section 1 ICA' exact router -> IN_CEN_1872_09 first (single row)", st == 200 and d["mode"] == "exact" and len(d["results"]) == 1 and d["results"][0]["node_id"] == "IN_CEN_1872_09"))
    st, d = search("25")
    checks.append(("'25' precision -> only IN_CEN_1872_09:S25", st == 200 and [r["node_id"] for r in d["results"]] == ["IN_CEN_1872_09:S25"]))
    st, d = search("250")
    checks.append(("'250' precision -> empty", st == 200 and d["results"] == []))
    st, d = search("25A")
    checks.append(("'25A' precision -> empty", st == 200 and d["results"] == []))
    st, d = search("consideration")
    checks.append(("FTS consideration returns ranked rows", st == 200 and d["mode"] == "fts" and len(d["results"]) >= 3))
    st, d = search("correction")
    checks.append(("FTS5 isolation after rollback: REL2-only token returns []", st == 200 and d["mode"] == "fts" and d["results"] == [] and d.get("release_id") == "REL_PILOT_1"))
    st, d = search("!!!")
    checks.append(("punctuation-only -> empty", st == 200 and d["mode"] == "empty"))
    st, d = search("अनुबंध")
    checks.append(("Hindi-only -> empty", st == 200 and d["mode"] == "empty"))
    st, _ = req("/api/search?q=contract&limit=-1")
    checks.append(("search invalid limit -> 400", st == 400))

    # 3. graph
    st, d = req("/api/graph/ego/CASE_1903_PC_MOHORI_BIBEE")
    checks.append(("graph CASE suppresses UNREVIEWED CASE->S2 treatment edge", st == 200 and [n["node_id"] for n in d["nodes"]] == ["CASE_1903_PC_MOHORI_BIBEE", "IN_CEN_1872_09:S11"]))
    st, d = req("/api/graph/ego/IN_CEN_1872_09:S11")
    checks.append(("graph S11 exposes VERIFIED CASE edge", st == 200 and any(e["rel_type"] == "INTERPRETS" and e["review_state"] == "VERIFIED" for e in d["edges"])))
    st, _ = req("/api/graph/ego/IN_CEN_1872_09:S25?offset=-1")
    checks.append(("graph negative offset -> 400", st == 400))
    st, _ = req("/api/graph/ego/IN_CEN_1872_09:S25?limit=abc")
    checks.append(("graph invalid limit -> 400", st == 400))
    st, _ = req("/api/graph/ego/IN_CEN_1872_09:S99")
    checks.append(("graph unknown node -> 404", st == 404))

    # 4. node
    st, d = req("/api/node/IN_CEN_1872_09:S25")
    raw = json.dumps(d, ensure_ascii=False)
    checks.append(("node S25 active REL_PILOT_1 / REV_S25_1", st == 200 and d["release_id"] == "REL_PILOT_1" and d["meta"]["revision_id"] == "REV_S25_1"))
    checks.append(("node S25 3 clauses / 2 explanations / 7 illustrations", len(d["data"]["clauses"]) == 3 and len(d["data"]["explanations"]) == 2 and len(d["data"]["illustrations"]) == 7))
    checks.append(("node S25 UNREVIEWED commentary suppressed", "UNREVIEWED FIXTURE" not in raw and "editorialFixtures" not in raw))
    st, d = req("/api/node/CASE_1903_PC_MOHORI_BIBEE")
    checks.append(("node CASE verified, zero Ratio Decidendi, 5 dropboxes", st == 200 and "ratio decidendi" not in json.dumps(d).lower() and set(d["data"]["dropboxes"]) == {"factsInSummary", "legalIssuesDiscussed", "judgment", "keyLegalTakeaways", "connectedNodes"}))
    st, _ = req("/api/node/IN_CEN_1872_09:S99")
    checks.append(("node unknown -> 404", st == 404))
    st, _ = req("/api/node/bad-id")
    checks.append(("node invalid id -> 400", st == 400))

    # 5. manifest
    st, d = req("/api/acts/IN_CEN_1872_09/manifest")
    expected_manifest_key = f"acts/IN_CEN_1872_09/manifests/{d.get('meta', {}).get('manifest_hash', '')}.json"
    checks.append(("manifest REL_PILOT_1 baseline hash + 8 nodes", st == 200 and d["release_id"] == "REL_PILOT_1" and d["meta"]["manifest_hash"].startswith("9f6a06eb0440") and len(d["manifest"]["nodes"]) == 8))
    checks.append(("manifest uses immutable content-addressed key", d.get("meta", {}).get("r2_key") == expected_manifest_key and "/manifest.json" not in d.get("meta", {}).get("r2_key", "")))
    st, _ = req("/api/acts/not-an-act/manifest")
    checks.append(("manifest invalid instrument -> 400", st == 400))
    st, _ = req("/api/acts/IN_CEN_9999_00/manifest")
    checks.append(("manifest unknown instrument -> 404", st == 404))

    # 6. enrich
    st, d = req("/api/enrich/IN_CEN_1872_09:S25", method="POST")
    checks.append(("POST /api/enrich/:nodeId -> 503 disabled", st == 503 and d.get("public_enrichment_enabled") is False))

    # ----- Wrangler D1 integration -----
    active = d1_rows("SELECT release_id, last_action, updated_at FROM active_release WHERE id = 1")
    history = d1_rows("SELECT event_id, release_id, previous_release_id, action FROM release_activation_history ORDER BY event_id")
    checks.append(("D1 active_release is REL_PILOT_1 after rollback", len(active) == 1 and active[0]["release_id"] == "REL_PILOT_1" and active[0]["last_action"] == "ROLLBACK"))
    checks.append(("release_activation_history matches active_release (3 events, last=ROLLBACK REL1)", len(history) == 3 and history[0]["release_id"] == "REL_PILOT_1" and history[0]["action"] == "ACTIVATE" and history[1]["release_id"] == "REL_PILOT_2" and history[1]["previous_release_id"] == "REL_PILOT_1" and history[2]["release_id"] == "REL_PILOT_1" and history[2]["previous_release_id"] == "REL_PILOT_2" and history[2]["action"] == "ROLLBACK" and history[-1]["release_id"] == active[0]["release_id"]))
    counts = d1_rows("SELECT (SELECT COUNT(*) FROM releases) releases, (SELECT COUNT(*) FROM release_nodes) release_nodes, (SELECT COUNT(*) FROM release_search_index) fts_rows")
    checks.append(("D1 has 2 releases / 16 release_nodes / 16 FTS rows", counts[0]["releases"] == 2 and counts[0]["release_nodes"] == 16 and counts[0]["fts_rows"] == 16))
    rel2_fts = d1_rows("SELECT node_id, keywords FROM release_search_index WHERE release_id = 'REL_PILOT_2' AND node_id = 'IN_CEN_1872_09:S25'")
    checks.append(("REL_PILOT_2 FTS row exists with correction token (isolated from active REL1)", len(rel2_fts) == 1 and "correction" in rel2_fts[0]["keywords"]))
    checks.append(("D1 S25 revision split matches rollback (REV_S25_1 active)", d1_rows("SELECT rn.revision_id FROM release_nodes rn JOIN active_release ar ON ar.release_id = rn.release_id WHERE ar.id = 1 AND rn.node_id = 'IN_CEN_1872_09:S25'")[0]["revision_id"] == "REV_S25_1"))
    checks.append(("D1 S25 bitemporal interval unchanged across REL2", [r["effective_from"] for r in d1_rows("SELECT effective_from FROM legal_revisions WHERE node_id = 'IN_CEN_1872_09:S25' ORDER BY published_at")] == ["1872-09-01", "1872-09-01"]))

    for name, ok in checks:
        print(f"{'PASS' if ok else 'FAIL'} - {name}")
    passed = sum(1 for _, ok in checks if ok)
    print(f"PHASE 2 API + INTEGRATION: {passed}/{len(checks)} passed")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
