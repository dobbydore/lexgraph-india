#!/usr/bin/env python3
"""Offline Phase 5B statutory audit and semantic mutation gates.

Each negative is serialized from fresh cards into a real disposable R2/SQLite
reference chain before the semantic validator sees it. The fixture is a review
store: it has no activation path and no fabricated legal effective dates.
"""
from copy import deepcopy
from pathlib import Path
import re
import shutil
import sqlite3
from contextlib import closing
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pipelines.pilot.build_pilot_8 import build_all as build_pilot
from pipelines.seed import statutory_v2 as statutory
from pipelines.seed.build_ica_statutes import RELEASE_ID, build_artifacts as build_seed
from pipelines.seed.statutory_review_store import ACT, REVIEW, build_review_store, read_json, serialize_review_store, sha, write_json
from pipelines.seed.validate_seed import validate_seed_corpus
from pipelines.validate_corpus import self_test_negative_illustration_g, validate_corpus

class StatutoryV2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.context = tempfile.TemporaryDirectory(prefix="statutory-5b-")
        cls.addClassCleanup(cls.context.cleanup)
        cls.path = Path(cls.context.name)
        cls.seed_artifact = cls.path / "legacy-seed"
        cls.seed_report = build_seed(cls.seed_artifact)
        cls.ref = statutory.load_reference()

    def run_fixture(self, mutate=None):
        """Assert structural/hash/search integrity *before* validating legal semantics."""
        before = statutory.REFERENCE_PATH.read_bytes()
        original = read_json(self.seed_artifact / "corpus.json")
        cards = statutory.apply_statutory_source(original["nodes"], reference=self.ref)
        if mutate is not None:
            mutate(cards)
        with tempfile.TemporaryDirectory(dir=self.path, prefix="rebuilt-") as temp:
            path = Path(temp)
            serialize_review_store(path, cards, original["releases"][RELEASE_ID]["edges"])
            index = read_json(path / "r2-index.json")
            pointer = read_json(path / "manifest-pointer.json")
            manifest = read_json(path / "r2" / pointer["r2_key"])
            self.assertEqual(len(index), len(cards) + 1)
            self.assertEqual(set(index), {f.relative_to(path / "r2").as_posix() for f in (path / "r2").rglob("*.json")})
            for key, details in index.items():
                data = (path / "r2" / key).read_bytes()
                self.assertEqual((key.rsplit("/", 1)[-1], details),
                                 (f"{sha(data)}.json", {"sha256": sha(data), "bytes": len(data)}))
            self.assertEqual(pointer["manifest_hash"], index[pointer["r2_key"]]["sha256"])
            with closing(sqlite3.connect(path / "review.sqlite")) as db, db:
                db.executescript((path / "review-store.sql").read_text(encoding="utf-8"))
                self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
                self.assertEqual(db.execute("SELECT release_id, r2_key, manifest_hash FROM release_manifests").fetchall(),
                                 [(REVIEW, pointer["r2_key"], pointer["manifest_hash"])])
                r2 = path / "r2"
                physical = []
                for ref in manifest["nodes"]:
                    row = db.execute("""SELECT rn.revision_id, rn.r2_key, r.r2_key, r.source_hash, n.parent_id,
                                        f.revision_id, f.r2_key, f.keywords
                                        FROM release_nodes rn JOIN revisions r USING (node_id, revision_id)
                                        JOIN nodes n USING (node_id) JOIN release_search_index f USING (node_id, release_id)
                                        WHERE rn.node_id = ? AND rn.release_id = ?""", (ref["node_id"], REVIEW)).fetchone()
                    node = read_json(r2 / ref["r2_key"])
                    self.assertEqual(ref["source_hash"], index[ref["r2_key"]]["sha256"])
                    self.assertEqual(row, (ref["revision_id"], ref["r2_key"], ref["r2_key"], ref["source_hash"],
                                           node.get("parent_id"), ref["revision_id"], ref["r2_key"],
                                           statutory.normalize_layout(node.get("bareAct", ""))))
                    physical.append(node)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM release_search_index").fetchone()[0], len(cards))
                self.assertEqual(set(db.execute("""SELECT release_id, source_id, target_id, rel_type,
                                    source_revision_id, target_revision_id FROM release_edges""")),
                                 {tuple(e[k] for k in ("release_id", "source_id", "target_id", "rel_type",
                                                       "source_revision_id", "target_revision_id")) for e in manifest["edges"]})
                refs = {n["node_id"]: n["revision_id"] for n in manifest["nodes"]}
                for e in manifest["edges"]:
                    self.assertEqual((e["source_revision_id"],e["target_revision_id"]),
                                     (refs[e["source_id"]],refs[e["target_id"]]))
                self.assertEqual(db.execute("SELECT COUNT(*) FROM revisions WHERE effective_from IS NOT NULL").fetchone()[0], 0)
                if not any(n["node_id"] == ACT+":S19A" for n in physical):
                    self.assertNotIn(ACT+":S19A", (path / "review-store.sql").read_text(encoding="utf-8"))
                errors = statutory.validate_statutory_nodes(physical, reference=self.ref)
        self.assertEqual(statutory.REFERENCE_PATH.read_bytes(), before)
        return errors

    def expect(self, mutate, code, target, details=None):
        values = self.run_fixture(mutate)
        self.assertTrue(values, f"mutation unexpectedly accepted: {target}")
        self.assertEqual({(v.code, v.node_id) for v in values}, {(code, target)}, values)
        if details is not None:
            self.assertEqual({v.detail for v in values}, set(details), values)

    def mutate_card(self, node_id, fn):
        return lambda cards: fn(next(n for n in cards if n["node_id"] == node_id))

    def remove_word(self, key, old, new):
        def change(node):
            self.assertIn(old, node["bareAct"])
            node["bareAct"] = node["bareAct"].replace(old, new, 1)
            node["completeness"]["span_sha256"] = sha(statutory.normalize_layout(node["bareAct"]))
        return self.mutate_card(key, change)

    def test_candidate_remains_unapproved_and_preserves_omissions(self):
        self.assertEqual(self.ref["review"]["status"], "PROPOSED")
        source = statutory.derive_source_nodes(reference=self.ref)
        self.assertEqual(statutory.statutory_counts(self.ref), {"INSTRUMENT":1,"DIVISION":7,"PROVISION":75,"SUB_CLAUSE":43})
        body = source[ACT]["bareAct"]
        self.assertIn("Saving—*** Nothing herein", body)
        self.assertIn("India ***;", body)
        self.assertNotIn("4***", body)
        self.assertIn("coercion,***", source[ACT+":S19"]["bareAct"])
        self.assertIn("*****", source[ACT+":S28"]["bareAct"])
        self.assertEqual(source[ACT+":S28:EXC_2"]["completeness"]["page_end"], 18)
        self.assertEqual(source[ACT+":S19A"]["temporal"]["effective_from"], None)
        self.assertEqual(source[ACT+":S19A"]["temporal"]["component_events"][0]["amending_instrument"], "Act 6 of 1899, s. 3")
        projected = statutory.apply_statutory_source(source.values(), reference=self.ref)
        self.assertEqual([x.code for x in statutory.validate_statutory_nodes(projected, reference=self.ref, require_approved=True)],
                         ["REFERENCE_NOT_APPROVED"])

    def test_positive_original_full_chain(self):
        self.assertEqual(self.run_fixture(), [])

    def test_corrected_review_store_is_reproducible_and_nonactivatable(self):
        outputs = [self.path / f"statutory-review-{i}" for i in range(2)]
        reports = [build_review_store(path, self.seed_artifact) for path in outputs]
        self.assertEqual(reports[0], reports[1])
        self.assertEqual(sum(reports[0]["counts"].values()), 126)
        self.assertFalse(reports[0]["release_eligible"])
        files = [{p.relative_to(path): p.read_bytes() for p in path.rglob("*") if p.is_file()} for path in outputs]
        self.assertEqual(files[0], files[1])
        with sqlite3.connect(":memory:") as db:
            db.executescript(files[0][Path("review-store.sql")].decode("utf-8"))
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
            self.assertEqual(db.execute("SELECT count(*) FROM revisions WHERE effective_from IS NULL").fetchone()[0], 126)
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='active_release'").fetchone())
        temporal = read_json(outputs[0] / "temporal-evidence.json")
        self.assertEqual(temporal["review_status"], "PROPOSED")
        self.assertTrue(all(not row["eligible_for_historical_claims"] for row in temporal["nodes"].values()))

    def test_positive_permitted_layout_full_chain(self):
        def rewrap(node):
            node["bareAct"] = "\t" + re.sub(r"[ \r\n\t]+", "\r\n  ", node["bareAct"]) + "\t\n"
        self.assertEqual(self.run_fixture(self.mutate_card(ACT+":S25", rewrap)), [])

    def test_section_1_saving_clause(self):
        def remove(node):
            node["bareAct"] = node["bareAct"].split("\nSaving—", 1)[0]
            node["completeness"]["markers"] = [m for m in node["completeness"]["markers"] if not m.startswith("Saving")]
        self.expect(self.mutate_card(ACT, remove), "ROOT_TEXT_INCOMPLETE", ACT, ["Saving"])

    def test_section_4_illustrations_with_regenerated_bounds_and_markers(self):
        key = ACT+":S4"
        def shorten(node):
            text = node["bareAct"].split("\nIllustrations\n", 1)[0]
            self.assertLess(len(text),len(node["bareAct"]))
            node["bareAct"] = text
            node["completeness"].update(end_anchor="Illustrations", end_offset=len(text),
                                        markers=[text.splitlines()[0]], span_sha256=sha(statutory.normalize_layout(text)))
        self.expect(self.mutate_card(key, shorten), "MISSING_ILLUSTRATION", key, ["(a)","(b)","(c)"])

    def test_section_2_ten_distinct_clause_mutations(self):
        key = ACT+":S2"
        for letter in "abcdefghij":
            with self.subTest(clause=letter):
                label = f"({letter})"
                def remove(node):
                    text, count = re.subn(rf"(?ms)^\({letter}\).*?(?=^\([a-j]\)|\Z)", "", node["bareAct"])
                    self.assertEqual(count, 1)
                    node["bareAct"] = text
                    node["completeness"].update(span_sha256=sha(statutory.normalize_layout(text)),
                                               markers=[m for m in node["completeness"]["markers"] if not m.startswith(label)])
                self.expect(self.mutate_card(key, remove), "MISSING_SECTION_2_CLAUSE", key, [label])

    def test_significant_word_deletion_in_section_11(self):
        key = ACT+":S11"
        self.expect(self.remove_word(key, "is not disqualified", "is disqualified"), "FULL_TEXT_MISMATCH", key)

    def test_significant_word_deletion_in_section_25(self):
        key = ACT+":S25"
        self.expect(self.remove_word(key, "for no consideration", "for consideration"), "FULL_TEXT_MISMATCH", key)

    def test_section_25_illustration_g(self):
        key = ACT+":S25"
        def remove(node):
            self.assertIn("\n(g) ", node["bareAct"])
            node["bareAct"] = node["bareAct"].split("\n(g) ", 1)[0]
            node["completeness"]["markers"] = [m for m in node["completeness"]["markers"] if not m.startswith("(g)")]
        self.expect(self.mutate_card(key, remove), "MISSING_ILLUSTRATION", key, ["(g)"])

    def test_section_19a_and_all_derived_references(self):
        key = ACT+":S19A"
        self.expect(lambda cards: cards.__setitem__(slice(None), [n for n in cards if n["node_id"] != key]),
                    "MISSING_REQUIRED_PROVISION", key)

    def test_shift_child_span(self):
        key = ACT+":S28:EXC_2"
        def shift(node):
            node["bareAct"] = node["bareAct"].split("\n", 1)[1]
            node["completeness"].update(start_anchor=node["bareAct"].splitlines()[0],
                                        start_offset=node["completeness"]["start_offset"]+len(node["bareAct"].splitlines()[0]),
                                        span_sha256=sha(statutory.normalize_layout(node["bareAct"])))
        self.expect(self.mutate_card(key, shift), "INVALID_CHILD_BOUNDARY", key)

    def test_change_child_parent_with_rebuilt_edge(self):
        key = ACT+":S2:CL_D"
        self.expect(self.mutate_card(key, lambda n: n.update(parent_id=ACT+":S11")), "INVALID_CHILD_HIERARCHY", key)

    def test_root_footnotes_and_state_amendments_keep_explicit_provenance(self):
        root = self.ref["nodes"][ACT]
        edits = {edit["before"]: edit for edit in root["annotations"]}
        self.assertEqual(edits["India 2[ 3***]"]["after"], "India ***")
        self.assertEqual({note["number"] for note in edits["India 2[ 3***]"]["footnotes"]}, {2, 3})
        self.assertEqual(edits["Saving—4***"]["after"], "Saving—***")
        self.assertEqual([note["number"] for note in edits["Saving—4***"]["footnotes"]], [4])

        for section, instrument in (("S5", "Uttar Pradesh Act, 57 of 1976, s. 2"),
                                    ("S55", "Uttar Pradesh 57 of 1976, s. 26")):
            with self.subTest(section=section):
                evidence = self.ref["nodes"][ACT + ":" + section]["jurisdictional_evidence"]
                self.assertEqual(len(evidence), 1)
                self.assertEqual(evidence[0]["jurisdiction"], "IN_UP")
                self.assertEqual(evidence[0]["amending_instrument"], instrument)
                self.assertIsNone(evidence[0]["effective_from"])
                self.assertEqual(evidence[0]["effective_date_status"], "UNKNOWN")

    def test_merge_state_amendment_into_central_copy_for_each_section(self):
        pages = read_json(statutory.SOURCES / "a1872-9.pages.json")
        entries = self.ref["nodes"]
        for key in (ACT+":S5", ACT+":S55"):
            with self.subTest(section=key):
                annex = entries[key]["jurisdictional_evidence"][0]["segments"][0]
                state = pages[annex["page"]-1][annex["start"]:annex["end"]]
                self.assertTrue(state.startswith("STATE AMENDMENT"))
                self.expect(self.mutate_card(key, lambda node: node.update(bareAct=node["bareAct"]+"\n"+state)),
                            "JURISDICTION_MISMATCH", key)

    def test_merge_state_amendment_without_header(self):
        key = ACT+":S55"
        annex = self.ref["nodes"][key]["jurisdictional_evidence"][0]["segments"][0]
        page = read_json(statutory.SOURCES / "a1872-9.pages.json")[annex["page"]-1]
        quote = re.findall(r"“([^”]+)”", page[annex["start"]:annex["end"]])[-1]
        self.expect(self.mutate_card(key, lambda node: node.update(bareAct=node["bareAct"]+"\n"+quote)),
                    "JURISDICTION_MISMATCH", key)

    def test_pin_rejects_modified_pdf_separately_from_metadata(self):
        with tempfile.TemporaryDirectory(dir=self.path) as temp:
            local = Path(temp)
            for name in statutory.PINS:
                shutil.copyfile(statutory.SOURCES / name, local / name)
            with (local / "a1872-9.pdf").open("ab") as fp:
                fp.write(b"\n")
            with self.assertRaisesRegex(statutory.StatutoryReferenceError, r"SHA-256 mismatch: a1872-9\.pdf"):
                statutory.load_reference(sources=local)

    def test_pin_rejects_mutated_reference_even_if_marked_approved(self):
        with tempfile.TemporaryDirectory(dir=self.path) as temp:
            forged = deepcopy(dict(self.ref))
            forged["review"]["approved"] = True
            path = Path(temp) / "untrusted.json"
            write_json(path, forged)
            with self.assertRaisesRegex(statutory.StatutoryReferenceError, "SHA-256 mismatch: untrusted.json"):
                statutory.load_reference(path)

    def test_old_pilot_validation_and_seed_bytes(self):
        pilot = self.path / "legacy-pilot"
        build_pilot(pilot)
        self.assertEqual(validate_corpus(pilot), [])
        ok, reason = self_test_negative_illustration_g(pilot)
        self.assertTrue(ok, reason)
        self.assertIn("completeness marker missing", reason)
        self.assertEqual(validate_seed_corpus(self.seed_artifact), [])
        self.assertTrue(self.seed_report["tree_sha256"].startswith("b616a60a682f5468"))


if __name__ == "__main__":
    unittest.main(verbosity=2)