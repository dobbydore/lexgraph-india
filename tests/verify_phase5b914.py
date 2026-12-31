#!/usr/bin/env python3
"""Offline regressions for Phase 5B.9.14 source-guard hardening."""
from __future__ import annotations

import unittest

from pipelines.automation import audit_sources


def make_index(blocks):
    idx = {"blocks": []}
    start = 0
    for n, (eid, text) in enumerate(blocks, 1):
        idx["blocks"].append({"evidence_id": eid, "page": n, "text": text,
                              "start": start, "end": start + len(text)})
        start += len(text)
    return idx


def answer(costs_status="NOT_APPLICABLE", claim_ids=None, evidence_ids=None,
           checks=None, topics=None):
    costs = {"topic": "costs", "status": costs_status,
             "claim_ids": [] if claim_ids is None else claim_ids,
             "evidence_ids": [] if evidence_ids is None else evidence_ids}
    return {"checks": checks or [], "coverage": [costs] if topics is None else topics}


def binding(quote_offsets, summary="Finding.", evidence_ids=None, claim_id="C"):
    return {"claims": [{"claim_id": claim_id, "quote_offsets": list(quote_offsets),
                        "summary": summary,
                        "evidence_ids": evidence_ids or ["B"]}]}


def quote_of(idx, eid):
    b = next(x for x in idx["blocks"] if x["evidence_id"] == eid)
    return [b["start"], b["end"]]


class BoundaryHardening(unittest.TestCase):
    def test_missing_boundary_is_hold_not_empty_quote_list(self):
        idx = make_index([("P1", "Reporter summary only.")])
        with self.assertRaisesRegex(ValueError, "JUDGMENT_BODY_BOUNDARY_REVIEW_REQUIRED:MISSING"):
            audit_sources.reporter_quotes(idx, binding([0, 10], evidence_ids=["P1"]))
        with self.assertRaisesRegex(ValueError, "JUDGMENT_BODY_BOUNDARY_REVIEW_REQUIRED:MISSING"):
            audit_sources.guard(idx, binding([0, 10], evidence_ids=["P1"]), answer())
        self.assertFalse(audit_sources.inspect(idx, binding([0, 10], evidence_ids=["P1"]), answer())["marker_found"])

    def test_duplicate_boundary_is_ambiguous_hold(self):
        idx = make_index([("H", "Reporter.\n"),
                          ("B1", "JUDGMENT / ORDER OF THE SUPREME COURT. 1. Finding.\n"),
                          ("B2", "JUDGMENT / ORDER OF THE SUPREME COURT. 2. More."),
                          ("B3", "3. End.")])
        info = audit_sources.boundary_info(idx)
        self.assertFalse(info["ok"])
        self.assertEqual(info["reason"], "AMBIGUOUS")
        with self.assertRaisesRegex(ValueError, "JUDGMENT_BODY_BOUNDARY_REVIEW_REQUIRED:AMBIGUOUS"):
            audit_sources.guard(idx, binding(quote_of(idx, "B1"), evidence_ids=["B1"]), answer())

    def test_deterministic_heading_variants_and_ocr(self):
        variants = [
            "JUDGMENT / ORDER OF THE SUPREME COURT. 1. Finding.",
            "JUDGEMENT/ORDER OF SUPREME COURT. 1. Finding.",
            "JUDGMENT AND ORDER OF THE SUPREME COURT. 1. Finding.",
            "Judgment\u200b / Order of the Supreme Court. 1. Finding.",
            "JUDGMENT\nOF THE SUPREME COURT. 1. Finding.",
        ]
        for text in variants:
            with self.subTest(text=text):
                idx = make_index([("H", "Reporter summary.\n"), ("B", text)])
                info = audit_sources.boundary_info(idx)
                self.assertTrue(info["ok"], info)
                self.assertEqual(info["marker_count"], 1)
                audit_sources.guard(idx, binding(quote_of(idx, "B"), evidence_ids=["B"]),
                                    answer())

    def test_split_heading_positive_and_mixed_block_negative(self):
        idx = make_index([("H", "Reporter summary.\n"),
                          ("M1", "JUDGMENT / "),
                          ("M2", "ORDER OF THE SUPREME COURT."),
                          ("B", "1. Findings on the merits.")])
        info = audit_sources.boundary_info(idx)
        self.assertTrue(info["ok"])
        self.assertIn("B", info["body"])
        self.assertIn("M1", info["mixed"])
        audit_sources.guard(idx, binding(quote_of(idx, "B"), evidence_ids=["B"]), answer())
        with self.assertRaisesRegex(ValueError, "MIXED_BOUNDARY_BLOCK_QUOTE"):
            audit_sources.guard(idx, binding(quote_of(idx, "M1"),
                                              evidence_ids=["M1", "B"]), answer())

    def test_mixed_block_rejected_even_if_it_contains_body_text(self):
        idx = make_index([("M", "Reporter summary plus body text.\n"
                                "JUDGMENT / ORDER OF THE SUPREME COURT. Body finding.")])
        with self.assertRaisesRegex(ValueError, "MIXED_BOUNDARY_BLOCK"):
            audit_sources.guard(idx, binding(quote_of(idx, "M"), evidence_ids=["M"]),
                                answer())

    def test_marker_heading_only_prefix_is_body(self):
        idx = make_index([("B", "JUDGMENT / ORDER OF THE SUPREME COURT. 1. Finding.")])
        audit_sources.guard(idx, binding(quote_of(idx, "B"), evidence_ids=["B"]), answer())

    def test_reporter_footer_and_result_summary_excluded(self):
        idx = make_index([("B", "JUDGMENT / ORDER OF THE SUPREME COURT. 1. Appeal dismissed."),
                          ("F", "Headnotes prepared by: Editor. Result of the Case: Appeal dismissed.")])
        ans = answer(checks=[{"id": "disposition", "evidence_ids": ["F"], "reason": "Reporter summary."},
                             {"id": "C", "evidence_ids": ["B"], "reason": "Dismissed."}])
        with self.assertRaisesRegex(ValueError, "NONJUDICIAL_MATERIAL:auditor.disposition"):
            audit_sources.guard(idx, binding(quote_of(idx, "B"), "Appeal dismissed.", ["B"]), ans)

    def test_judicial_text_with_footer_preserved_but_quote_overlap_held(self):
        text = "1. The appeal is dismissed with reasons. 2. The respondent shall pay costs of the appeal.\nHeadnotes prepared by: Editor."
        idx = make_index([("B", "JUDGMENT / ORDER OF THE SUPREME COURT. " + text)])
        info = audit_sources.inspect(idx, binding(quote_of(idx, "B"), "Appeal dismissed.", ["B"]),
                                     answer(costs_status="COVERED", claim_ids=["C"],
                                            evidence_ids=["B"], checks=[{"id": "C", "evidence_ids": ["B"], "reason": "ok"}]))
        self.assertIn("B", info["footer_mixed"])
        # Whole-block quote includes footer and must be held.
        with self.assertRaisesRegex(ValueError, "NONJUDICIAL_QUOTE:C"):
            audit_sources.guard(idx, binding(quote_of(idx, "B"), "Appeal dismissed.", ["B"]),
                                answer(costs_status="COVERED", claim_ids=["C"], evidence_ids=["B"],
                                       checks=[{"id": "C", "evidence_ids": ["B"], "reason": "ok"}]))

    def test_quoted_precedent_review_distinguishes_present_finding(self):
        quote = ("“" + "The negative covenant during employment is not a restraint of trade. " * 8 + "”")
        idx = make_index([("B", "JUDGMENT / ORDER OF THE SUPREME COURT. " + quote)])
        with self.assertRaisesRegex(ValueError, "QUOTED_PRECEDENT_REVIEW"):
            audit_sources.guard(idx, binding(quote_of(idx, "B"), "A restraint of trade.", ["B"]),
                                answer(checks=[{"id": "C", "evidence_ids": ["B"], "reason": "quoted precedent only"}]))
        mixed = "JUDGMENT / ORDER OF THE SUPREME COURT. After discussing Golikari and several other authorities on restrictive covenants in employment contracts, the Court applies the law to clause 11(k), examines the facts and the bank's public-sector context, considers the employee's senior pay package, and holds that clause 11(k) is valid and enforceable. " + quote
        idx2 = make_index([("B", mixed)])
        audit_sources.guard(idx2, binding(quote_of(idx2, "B"), "Clause 11(k) is valid.", ["B"]),
                            answer(checks=[{"id": "C", "evidence_ids": ["B"], "reason": "present application"}]))


class CostsDirections(unittest.TestCase):
    def test_express_directions_are_distinguished(self):
        cases = [
            ("33. No order as to costs.", "NO_ORDER_AS_TO_COSTS"),
            ("The parties shall bear their own costs.", "PARTIES_BEAR_OWN_COSTS"),
            ("The appellant shall pay the costs of this appeal.", "EXPLICIT_COSTS_ORDER"),
            ("The respondent was directed to pay costs of the appeal.", "EXPLICIT_COSTS_ORDER"),
            ("The appeal is dismissed.", "SILENCE"),
        ]
        for text, status in cases:
            with self.subTest(status=status):
                idx = make_index([("B", "JUDGMENT / ORDER OF THE SUPREME COURT. " + text)])
                info = audit_sources.boundary_info(idx)
                self.assertEqual(audit_sources.costs_direction(idx, info)["status"], status)

    def test_silence_not_applicable_allowed_positive(self):
        idx = make_index([("B", "JUDGMENT / ORDER OF THE SUPREME COURT. The appeal is dismissed.")])
        audit_sources.guard(idx, binding(quote_of(idx, "B"), "Appeal dismissed.", ["B"]),
                            answer(costs_status="NOT_APPLICABLE"))

    def test_express_costs_not_applicable_held(self):
        for text in ["No order as to costs.", "The parties shall bear their own costs.",
                     "The appellant shall pay the costs of this appeal."]:
            idx = make_index([("B", "JUDGMENT / ORDER OF THE SUPREME COURT. " + text)])
            with self.subTest(text=text):
                with self.assertRaisesRegex(ValueError, "EXPRESS_COSTS_REVIEW"):
                    audit_sources.guard(idx, binding(quote_of(idx, "B"), "Appeal dismissed.", ["B"]),
                                        answer(costs_status="NOT_APPLICABLE"))

    def test_express_costs_bound_claim_passes_positive(self):
        idx = make_index([("B", "JUDGMENT / ORDER OF THE SUPREME COURT. 1. The appellant shall pay the respondent's costs of this appeal.")])
        bind = binding(quote_of(idx, "B"), "The appellant must pay the respondent's costs.", ["B"])
        ans = answer(costs_status="COVERED", claim_ids=["C"], evidence_ids=["B"],
                     checks=[{"id": "C", "evidence_ids": ["B"], "reason": "Explicit order."}])
        audit_sources.guard(idx, bind, ans)
        bad = binding(quote_of(idx, "B"), "Appeal dismissed.", ["B"])
        with self.assertRaisesRegex(ValueError, "COSTS_BINDING_REVIEW"):
            audit_sources.guard(idx, bad, ans)

    def test_omitted_costs_claim_cannot_infer_silence(self):
        idx = make_index([("B", "JUDGMENT / ORDER OF THE SUPREME COURT. 1. The parties shall bear their own costs.")])
        bind = binding(quote_of(idx, "B"), "The appeal is dismissed.", ["B"])
        with self.assertRaisesRegex(ValueError, "EXPRESS_COSTS_REVIEW"):
            audit_sources.guard(idx, bind, answer(costs_status="NOT_APPLICABLE"))


class ProcessBoundaryHold(unittest.TestCase):
    def test_missing_boundary_holds_before_any_generation(self):
        import tempfile
        from pathlib import Path
        from pipelines.automation import agents, indexed
        from tests import verify_evidence_index as v
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name); v.write_verification(folder)
        job = (v.CASE, v.SPEC, {"source_sha256": v.CACHE["source_sha256"],
                                "text_sha256": v.CACHE["text_sha256"],
                                "pages": [{"page": 1, "text": v.PAGE1.replace(
                                    "JUDGMENT / ORDER OF THE SUPREME COURT.\n", "")},
                                          {"page": 2, "text": v.PAGE2}]})
        class Client:
            def generate(self, *a, **kw):
                raise AssertionError("must not generate without a verified boundary")
        tasks = agents.Tasks(folder, ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"],
                             limit=8, client=Client())
        with self.assertRaisesRegex(ValueError, "JUDGMENT_BODY_BOUNDARY_REVIEW_REQUIRED:MISSING"):
            indexed.process_indexed(job, tasks, None, folder, v.CASE["id"])


if __name__ == "__main__":
    unittest.main()
