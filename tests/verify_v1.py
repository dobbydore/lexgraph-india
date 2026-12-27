#!/usr/bin/env python3
"""
LexGraph India — SPEC v1.0 Local SQLite & Canonical ID Verification Suite.
Verifies all P0/P1 findings from the v1.0, v2.0, and v2.1 audits.
"""
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from pipelines.common.ids import assert_canonical_id


def expect_sql_fail(conn: sqlite3.Connection, sql: str, params=(), label: str = ""):
    try:
        conn.execute(sql, params)
    except sqlite3.IntegrityError:
        return
    raise AssertionError(f"Expected SQL IntegrityError to be raised for: {label}")


def run():
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON;")

    schema_path = os.path.join(ROOT, "migrations", "0001_initial_schema.sql")
    with open(schema_path, "r", encoding="utf-8") as f:
        conn.executescript(f.read())

    checks_passed = 0

    # 1. Identifier constraints (all v2.0 + v2.1 edge cases)
    bad_provisions = [
        "IN_CEN_1872_09:S1",
        "IN_CEN_1872_09:S01",
        "IN_CEN_1872_09:S001",
        "IN_CEN_1872_09:ART01",
        "IN_CEN_1872_09:S1 ",
        "IN_CEN_1872_09:S+1",
        "IN_CEN_1872_09:S1.0",
        "IN_CEN_1872_09:S",
        "X:S25",
    ]
    for bad_id in bad_provisions:
        expect_sql_fail(
            conn,
            "INSERT INTO legal_nodes (id, node_type) VALUES (?, 'PROVISION')",
            (bad_id,),
            f"bad PROVISION {bad_id!r}",
        )
        try:
            assert_canonical_id("PROVISION", bad_id)
            raise AssertionError(f"Python validator accepted bad PROVISION {bad_id!r}")
        except ValueError:
            pass
        checks_passed += 1

    # Bad SUB_CLAUSE & JURISDICTION & unknown node_type
    for nt, bad_id in [
        ("SUB_CLAUSE", "IN_CEN_1872_09:S1:CL_A"),
        ("SUB_CLAUSE", "X:S25:CL_A"),
        ("JURISDICTION", "INVALID"),
    ]:
        expect_sql_fail(
            conn,
            "INSERT INTO legal_nodes (id, node_type) VALUES (?, ?)",
            (bad_id, nt),
            f"bad {nt} {bad_id!r}",
        )
        try:
            assert_canonical_id(nt, bad_id)
            raise AssertionError(f"Python validator accepted bad {nt} {bad_id!r}")
        except ValueError:
            pass
        checks_passed += 1

    try:
        assert_canonical_id("UNKNOWN_TYPE", "IN_CEN_1872_09")
        raise AssertionError("Python validator accepted UNKNOWN_TYPE")
    except ValueError:
        checks_passed += 1

    # Valid provisions including S1A, S19A, ART1
    for ok_id in ["IN_CEN_1872_09:S1A", "IN_CEN_1872_09:S19A", "IN_CEN_1950_01:ART1"]:
        assert_canonical_id("PROVISION", ok_id)
        conn.execute("INSERT INTO legal_nodes (id, node_type) VALUES (?, 'PROVISION')", (ok_id,))
        checks_passed += 1

    # 2. Insert 8-node pilot identities
    pilot_nodes = [
        ("IN_CEN_1872_09", "INSTRUMENT"),
        ("IN_CEN_1872_09:PRELIM", "DIVISION"),
        ("IN_CEN_1872_09:CH2", "DIVISION"),
        ("IN_CEN_1872_09:S2", "PROVISION"),
        ("IN_CEN_1872_09:S11", "PROVISION"),
        ("IN_CEN_1872_09:S25", "PROVISION"),
        ("IN_CEN_1872_09:S2:CL_D", "SUB_CLAUSE"),
        ("CASE_1903_PC_MOHORI_BIBEE", "CASE"),
    ]
    for nid, ntype in pilot_nodes:
        assert_canonical_id(ntype, nid)
        conn.execute("INSERT INTO legal_nodes (id, node_type) VALUES (?, ?)", (nid, ntype))
        checks_passed += 1

    # 3. Source evidence + bitemporal legal revisions + immutability check
    conn.execute(
        """INSERT INTO source_evidence
           (evidence_id, source_url, final_url, source_authority, provenance, page_or_para,
            retrieved_at, licence, document_hash, review_state, reviewer, reviewed_at)
           VALUES ('EV_ICA_VER', 'https://www.indiacode.nic.in/handle/123456789/496413',
                   'https://www.indiacode.nic.in/handle/123456789/496413', 'OFFICIAL_GOVERNMENT',
                   'OFFICIAL_TEXT', 'pp. 17-18', '2026-12-26T00:00:00Z', 'Public Domain',
                   'sha256_doc_1', 'VERIFIED', 'auditor', '2026-12-26T01:00:00Z')"""
    )
    conn.execute(
        """INSERT INTO source_evidence
           (evidence_id, source_url, final_url, source_authority, provenance, page_or_para,
            retrieved_at, licence, document_hash, review_state)
           VALUES ('EV_UNVER', 'https://example.org/case', 'https://example.org/case',
                   'HISTORIC_ARCHIVE', 'HISTORIC_ARCHIVE_VERIFIED', NULL,
                   '2026-12-26T00:00:00Z', 'Archive', 'sha256_doc_2', 'UNREVIEWED')"""
    )

    # Insert S25 REV_1 and S11 REV_1 and CASE REV_1
    conn.execute(
        """INSERT INTO legal_revisions
           (revision_id, node_id, effective_from, published_at, status, source_evidence_id,
            source_hash, extraction_version, editorial_review_state, editorial_reviewer,
            editorial_reviewed_at, r2_key)
           VALUES ('REV_S25_1', 'IN_CEN_1872_09:S25', '1872-09-01', '2026-12-26T02:00:00Z',
                   'IN_FORCE', 'EV_ICA_VER', 'hash_s25_v1', 'v1', 'VERIFIED', 'auditor',
                   '2026-12-26T02:00:00Z', 'nodes/IN_CEN_1872_09/S25_v1.json')"""
    )
    conn.execute(
        """INSERT INTO legal_revisions
           (revision_id, node_id, effective_from, published_at, status, source_evidence_id,
            source_hash, extraction_version, editorial_review_state, editorial_reviewer,
            editorial_reviewed_at, r2_key)
           VALUES ('REV_S11_1', 'IN_CEN_1872_09:S11', '1872-09-01', '2026-12-26T02:00:00Z',
                   'IN_FORCE', 'EV_ICA_VER', 'hash_s11_v1', 'v1', 'VERIFIED', 'auditor',
                   '2026-12-26T02:00:00Z', 'nodes/IN_CEN_1872_09/S11_v1.json')"""
    )
    conn.execute(
        """INSERT INTO legal_revisions
           (revision_id, node_id, effective_from, published_at, status, source_evidence_id,
            source_hash, extraction_version, editorial_review_state, editorial_reviewer,
            editorial_reviewed_at, r2_key)
           VALUES ('REV_CASE_1', 'CASE_1903_PC_MOHORI_BIBEE', '1903-03-04', '2026-12-26T02:00:00Z',
                   'GOOD_LAW', 'EV_ICA_VER', 'hash_case_v1', 'v1', 'VERIFIED', 'auditor',
                   '2026-12-26T02:00:00Z', 'cases/1903/MOHORI_v1.json')"""
    )

    # Block mutating source_hash on existing revision
    expect_sql_fail(
        conn,
        "UPDATE legal_revisions SET source_hash = 'tampered' WHERE revision_id = 'REV_S25_1'",
        (),
        "immutable source_hash",
    )
    checks_passed += 1

    # Block overlapping active legal interval
    expect_sql_fail(
        conn,
        """INSERT INTO legal_revisions
           (revision_id, node_id, effective_from, published_at, status, source_evidence_id,
            source_hash, extraction_version, r2_key)
           VALUES ('REV_S25_BAD', 'IN_CEN_1872_09:S25', '1872-09-01', '2026-12-26T03:00:00Z',
                   'IN_FORCE', 'EV_ICA_VER', 'hash_bad', 'v1', 'nodes/S25_bad.json')""",
        (),
        "overlapping active legal interval",
    )
    checks_passed += 1

    # Bitemporal editorial correction: supersede REV_S25_1, insert REV_S25_2 for same legal period
    conn.execute(
        "UPDATE legal_revisions SET superseded_at = '2026-12-26T04:00:00Z' WHERE revision_id = 'REV_S25_1'"
    )
    conn.execute(
        """INSERT INTO legal_revisions
           (revision_id, node_id, effective_from, published_at, status, source_evidence_id,
            source_hash, extraction_version, editorial_review_state, editorial_reviewer,
            editorial_reviewed_at, r2_key)
           VALUES ('REV_S25_2', 'IN_CEN_1872_09:S25', '1872-09-01', '2026-12-26T04:00:00Z',
                   'IN_FORCE', 'EV_ICA_VER', 'hash_s25_v2', 'v2', 'VERIFIED', 'auditor',
                   '2026-12-26T04:00:00Z', 'nodes/IN_CEN_1872_09/S25_v2.json')"""
    )
    checks_passed += 1

    # 4. Release isolation, referential integrity, and activation/rollback tests
    conn.execute("INSERT INTO releases (release_id, coverage_notice) VALUES ('REL_1', 'Pilot R1')")
    conn.execute("INSERT INTO releases (release_id, coverage_notice) VALUES ('REL_1_NEXT', 'Pilot R2')")

    # Block activating STAGED release
    expect_sql_fail(
        conn,
        "INSERT INTO active_release (id, release_id) VALUES (1, 'REL_1')",
        (),
        "activate STAGED release",
    )
    checks_passed += 1

    # Block cross-node revision mismatch in release_nodes
    expect_sql_fail(
        conn,
        """INSERT INTO release_nodes
           (release_id, node_id, revision_id, slug, node_type, code_label, title, status,
            editorial_review_state, r2_key)
           VALUES ('REL_1', 'IN_CEN_1872_09:S25', 'REV_S11_1', 'acts/ica/s25', 'PROVISION',
                   'S. 25', 'Agreement without consideration', 'IN_FORCE', 'VERIFIED', 'k1')""",
        (),
        "mismatched node_id/revision_id",
    )
    checks_passed += 1

    # Populate REL_1
    conn.execute(
        """INSERT INTO release_nodes
           (release_id, node_id, revision_id, slug, node_type, code_label, title, status,
            editorial_review_state, r2_key)
           VALUES ('REL_1', 'IN_CEN_1872_09:S25', 'REV_S25_1', 'acts/ica/s25', 'PROVISION',
                   'S. 25', 'Consideration original', 'IN_FORCE', 'VERIFIED', 'nodes/IN_CEN_1872_09/S25_v1.json')"""
    )
    conn.execute(
        """INSERT INTO release_nodes
           (release_id, node_id, revision_id, slug, node_type, code_label, title, status,
            editorial_review_state, r2_key)
           VALUES ('REL_1', 'IN_CEN_1872_09:S11', 'REV_S11_1', 'acts/ica/s11', 'PROVISION',
                   'S. 11', 'Competent to contract', 'IN_FORCE', 'VERIFIED', 'nodes/IN_CEN_1872_09/S11_v1.json')"""
    )
    conn.execute(
        """INSERT INTO release_nodes
           (release_id, node_id, revision_id, slug, node_type, code_label, title, status,
            editorial_review_state, r2_key)
           VALUES ('REL_1', 'CASE_1903_PC_MOHORI_BIBEE', 'REV_CASE_1', 'cases/mohori', 'CASE',
                   'Mohori Bibee', 'Mohori Bibee v. Dharmodas Ghose', 'GOOD_LAW', 'VERIFIED', 'cases/1903/MOHORI_v1.json')"""
    )

    # Block edge pointing to node absent from REL_1
    expect_sql_fail(
        conn,
        """INSERT INTO release_edges (release_id, source_id, target_id, rel_type)
           VALUES ('REL_1', 'IN_CEN_1872_09:S25', 'IN_CEN_1872_09:S2', 'CROSS_REF')""",
        (),
        "edge to node absent from release",
    )
    checks_passed += 1

    # Block VERIFIED judicial treatment without evidence or with unverified evidence
    expect_sql_fail(
        conn,
        """INSERT INTO release_edges (release_id, source_id, target_id, rel_type, review_state)
           VALUES ('REL_1', 'CASE_1903_PC_MOHORI_BIBEE', 'IN_CEN_1872_09:S11', 'INTERPRETS', 'VERIFIED')""",
        (),
        "VERIFIED treatment without evidence",
    )
    expect_sql_fail(
        conn,
        """INSERT INTO release_edges (release_id, source_id, target_id, rel_type, evidence_id, review_state)
           VALUES ('REL_1', 'CASE_1903_PC_MOHORI_BIBEE', 'IN_CEN_1872_09:S11', 'INTERPRETS', 'EV_UNVER', 'VERIFIED')""",
        (),
        "VERIFIED treatment with unverified evidence",
    )
    checks_passed += 2

    # Valid VERIFIED judicial treatment with verified pinpoint evidence succeeds
    conn.execute(
        """INSERT INTO release_edges (release_id, source_id, target_id, rel_type, evidence_id, review_state)
           VALUES ('REL_1', 'CASE_1903_PC_MOHORI_BIBEE', 'IN_CEN_1872_09:S11', 'INTERPRETS', 'EV_ICA_VER', 'VERIFIED')"""
    )
    checks_passed += 1

    # Populate REL_1_NEXT (tests REL_1 vs REL_1_NEXT FTS5 isolation)
    conn.execute(
        """INSERT INTO release_nodes
           (release_id, node_id, revision_id, slug, node_type, code_label, title, status,
            editorial_review_state, r2_key)
           VALUES ('REL_1_NEXT', 'IN_CEN_1872_09:S25', 'REV_S25_2', 'acts/ica/s25', 'PROVISION',
                   'S. 25', 'Consideration corrected', 'IN_FORCE', 'VERIFIED', 'nodes/IN_CEN_1872_09/S25_v2.json')"""
    )

    # Index both releases in FTS5
    conn.execute(
        """INSERT INTO release_search_index
           (release_id, node_id, slug, node_type, instrument_id, code_label, title, citation, keywords)
           VALUES ('REL_1', 'IN_CEN_1872_09:S25', 'acts/ica/s25', 'PROVISION', 'IN_CEN_1872_09',
                   'S. 25', 'Consideration original', '', 'consideration gift')"""
    )
    conn.execute(
        """INSERT INTO release_search_index
           (release_id, node_id, slug, node_type, instrument_id, code_label, title, citation, keywords)
           VALUES ('REL_1_NEXT', 'IN_CEN_1872_09:S25', 'acts/ica/s25', 'PROVISION', 'IN_CEN_1872_09',
                   'S. 25', 'Consideration corrected', '', 'consideration gift')"""
    )

    # Test FTS5 isolation (REL_1 must NOT return REL_1_NEXT)
    rows = conn.execute(
        """SELECT rn.release_id, rn.title, bm25(release_search_index, 0, 0, 0, 0, 0, 10, 6, 8, 2)
           FROM release_search_index AS f
           JOIN release_nodes AS rn ON rn.release_id = ?1 AND rn.node_id = f.node_id
           WHERE f.release_id = ?1 AND release_search_index MATCH ?2""",
        ("REL_1", '"consideration"*'),
    ).fetchall()
    assert len(rows) == 1 and rows[0][0] == "REL_1" and rows[0][1] == "Consideration original", rows
    checks_passed += 1

    # Promote & activate REL_1 -> verify freeze -> promote & activate REL_1_NEXT -> rollback to REL_1
    conn.execute("UPDATE releases SET status = 'VERIFIED' WHERE release_id = 'REL_1'")
    conn.execute("UPDATE releases SET status = 'PUBLISHED', published_at = '2026-12-26T05:00:00Z' WHERE release_id = 'REL_1'")
    expect_sql_fail(
        conn,
        "UPDATE release_nodes SET title = 'hacked' WHERE release_id = 'REL_1' AND node_id = 'IN_CEN_1872_09:S25'",
        (),
        "mutate published release_nodes",
    )
    conn.execute(
        """INSERT INTO active_release (id, release_id, last_action, updated_at)
           VALUES (1, 'REL_1', 'ACTIVATE', '2026-12-26T05:00:00Z')"""
    )
    conn.execute("UPDATE releases SET status = 'VERIFIED' WHERE release_id = 'REL_1_NEXT'")
    conn.execute("UPDATE releases SET status = 'PUBLISHED', published_at = '2026-12-26T06:00:00Z' WHERE release_id = 'REL_1_NEXT'")
    conn.execute(
        """UPDATE active_release
           SET release_id = 'REL_1_NEXT', last_action = 'ACTIVATE', updated_at = '2026-12-26T06:00:00Z'
           WHERE id = 1"""
    )
    # Rollback to REL_1, then mark REL_1_NEXT as ROLLED_BACK
    conn.execute(
        """UPDATE active_release
           SET release_id = 'REL_1', last_action = 'ROLLBACK', updated_at = '2026-12-26T07:00:00Z'
           WHERE id = 1"""
    )
    conn.execute("UPDATE releases SET status = 'ROLLED_BACK' WHERE release_id = 'REL_1_NEXT'")

    # Verify point-in-time query matches active_release after rollback
    hist_now = conn.execute(
        """WITH hr AS (
             SELECT release_id FROM release_activation_history
             WHERE activated_at <= '2026-12-26T07:30:00Z'
             ORDER BY activated_at DESC, event_id DESC LIMIT 1
           )
           SELECT rn.revision_id FROM release_nodes rn JOIN hr ON hr.release_id = rn.release_id
           WHERE rn.node_id = 'IN_CEN_1872_09:S25'"""
    ).fetchone()[0]
    active_now = conn.execute(
        """SELECT rn.revision_id FROM active_release ar
           JOIN release_nodes rn ON rn.release_id = ar.release_id
           WHERE ar.id = 1 AND rn.node_id = 'IN_CEN_1872_09:S25'"""
    ).fetchone()[0]
    assert hist_now == active_now == "REV_S25_1", (hist_now, active_now)
    checks_passed += 1

    # 5. Enrichment: inactive revision completion blocked after rollback + EXHAUSTED sweep
    conn.execute(
        """INSERT INTO enrichment_jobs
           (job_key, revision_id, source_hash, prompt_version, model_version, status,
            owner_token, lease_expires_at, attempt_count, max_attempts, updated_at)
           VALUES ('JOB_ROLLED_BACK', 'REV_S25_2', 'hash_s25_v2', 'p1', 'm1', 'PENDING',
                   'tok_1', '2026-12-26T09:00:00Z', 1, 3, '2026-12-26T06:05:00Z')"""
    )
    cur = conn.execute(
        """UPDATE enrichment_jobs
           SET status = 'COMPLETED', completed_at = '2026-12-26T07:05:00Z'
           WHERE job_key = 'JOB_ROLLED_BACK'
             AND status = 'PENDING' AND owner_token = 'tok_1'
             AND lease_expires_at > '2026-12-26T07:05:00Z' AND revision_id = 'REV_S25_2'
             AND EXISTS (
               SELECT 1 FROM active_release ar
               JOIN release_nodes rn ON rn.release_id = ar.release_id AND rn.revision_id = enrichment_jobs.revision_id
               WHERE ar.id = 1
             )"""
    )
    assert cur.rowcount == 0, "Inactive rolled-back revision should not be allowed to complete"
    checks_passed += 1

    conn.execute(
        """INSERT INTO enrichment_jobs
           (job_key, revision_id, source_hash, prompt_version, model_version, status,
            owner_token, lease_expires_at, attempt_count, max_attempts, updated_at)
           VALUES ('JOB_CRASH_FINAL', 'REV_S25_1', 'hash_s25_v1', 'p1', 'm1', 'PENDING',
                   'tok_3', '2026-12-26T07:00:00Z', 3, 3, '2026-12-26T06:55:00Z')"""
    )
    conn.execute(
        """UPDATE enrichment_jobs
           SET status = 'EXHAUSTED', error_message = COALESCE(error_message, 'LEASE_EXPIRED_AT_MAX_ATTEMPTS'),
               updated_at = '2026-12-26T07:10:00Z'
           WHERE status = 'PENDING' AND lease_expires_at <= '2026-12-26T07:10:00Z'
             AND attempt_count >= max_attempts"""
    )
    st = conn.execute("SELECT status FROM enrichment_jobs WHERE job_key = 'JOB_CRASH_FINAL'").fetchone()[0]
    assert st == "EXHAUSTED", st
    checks_passed += 1

    print(f"ALL VERIFICATION CHECKS PASSED ({checks_passed} assertions green).")


if __name__ == "__main__":
    run()
