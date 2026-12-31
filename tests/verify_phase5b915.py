"""Durable offline regression coverage for operative-order source binding."""
import unittest

from pipelines.automation import audit_sources as source


def index(*texts):
    blocks = []
    cursor = 0
    for number, text in enumerate(texts, 1):
        blocks.append({"evidence_id": f"P{number:03}_B001", "page": number,
                       "start": cursor, "end": cursor + len(text), "text": text})
        cursor += len(text)
    return {"blocks": blocks, "pages": [{"page": number, "text": text}
                                      for number, text in enumerate(texts, 1)]}


def guard_claim(index_data, summary):
    info = source.require_boundary(index_data)
    direction = source.costs_direction(index_data, info)
    ids = direction["evidence_ids"]
    block = index_data["blocks"][1]
    binding = {"claims": [{"claim_id": "C", "summary": summary,
                           "evidence_ids": ids, "quote_offsets": [block["start"], block["end"]],
                           "quote": block["text"]}]}
    answer = {"checks": [{"id": "C", "evidence_ids": ids}],
              "coverage": [{"topic": "costs", "status": "COVERED", "claim_ids": ["C"],
                            "evidence_ids": ids}]}
    source.guard(index_data, binding, answer)


class OperativeOrderRegression(unittest.TestCase):
    def test_precedent_costs_do_not_override_present_order(self):
        idx = index("Judgment / Order of the Supreme Court\n",
                    'Earlier order: “appeal dismissed with costs.”\n',
                    "66. The parties shall bear their own costs.")
        result = source.costs_direction(idx, source.require_boundary(idx))
        self.assertEqual(result["status"], "PARTIES_BEAR_OWN_COSTS")
        self.assertEqual(result["evidence_ids"], ["P003_B001"])

    def test_conflicting_current_orders_require_review(self):
        idx = index("Judgment / Order of the Supreme Court\n",
                    "Costs are awarded against the appellant. Each party shall bear its own costs.")
        self.assertEqual(source.costs_direction(idx, source.require_boundary(idx))["status"],
                         "CONFLICTING_DIRECTIONS")

    def test_footer_costs_are_excluded(self):
        idx = index("Judgment / Order of the Supreme Court\n",
                    "The appeal is allowed.\nResult of the case: dismissed with costs.")
        self.assertEqual(source.costs_direction(idx, source.require_boundary(idx))["status"], "SILENCE")

    def test_wrapped_heading_is_recognized(self):
        idx = index("JUDGMENT / ORDER OF THE\nSUPREME COURT\n", "The appeal is dismissed.")
        self.assertTrue(source.require_boundary(idx)["ok"])

    def test_two_present_directions_never_use_regex_priority(self):
        idx = index("ORDER OF THE SUPREME COURT\n",
                    "No order as to costs. The respondent shall pay costs.")
        self.assertEqual(source.costs_direction(idx, source.require_boundary(idx))["status"],
                         "CONFLICTING_DIRECTIONS")


    def test_selected_costs_passage_is_exact_and_footer_free(self):
        from pipelines.automation import evidence_index as ei
        text = ("Judgment / Order of the Supreme Court\n"
                "66. Parties shall bear their own costs in this proceeding.\n"
                "Result of the case: appeal dismissed with costs.\n")
        idx = ei.build_index("CASE_SYNTHETIC", "a" * 64, "b" * 64,
                             [{"page": 1, "text": text}])
        direction = source.costs_direction(idx, source.require_boundary(idx))
        self.assertEqual(direction["status"], "PARTIES_BEAR_OWN_COSTS")
        match = direction["matches"][0]
        quote, selected, _ = ei.select_block_quote(
            idx, [match["evidence_id"]], required_span=(match["start"], match["end"]))
        local = text.find(quote, selected["page_start"], selected["page_end"])
        offsets = [selected["start"] + local - selected["page_start"],
                   selected["start"] + local - selected["page_start"] + len(quote)]
        self.assertIn("bear their own costs", quote)
        self.assertNotIn("Result of the case", quote)
        binding = {"claims": [{"claim_id": "C", "summary": "The parties shall bear their own costs.",
                               "evidence_ids": [match["evidence_id"]],
                               "quote_offsets": offsets, "quote": quote}]}
        answer = {"checks": [{"id": "C", "evidence_ids": [match["evidence_id"]]}],
                  "coverage": [{"topic": "costs", "status": "COVERED", "claim_ids": ["C"],
                                "evidence_ids": [match["evidence_id"]]}]}
        source.guard(idx, binding, answer)

    def test_explicit_costs_order_preserves_payer_and_amount(self):
        idx = index("Judgment / Order of the Supreme Court\n",
                    "The appellant shall pay the respondent Rs 10,000 as costs.")
        with self.assertRaisesRegex(ValueError, "COSTS_BINDING_REVIEW"):
            guard_claim(idx, "The respondent shall pay the appellant Rs 10,000 as costs.")
        with self.assertRaisesRegex(ValueError, "COSTS_BINDING_REVIEW"):
            guard_claim(idx, "The appellant shall pay the respondent Rs 100,000 as costs.")
        guard_claim(idx, "The appellant shall pay the respondent Rs 10,000 as costs.")

    def test_split_costs_direction_binds_every_contiguous_block(self):
        from pipelines.automation import evidence_index as ei
        heading = "Judgment / Order of the Supreme Court\n"
        prefix = "The appellant shall pay the respondent Rs 10,000 as "
        suffix = "costs."
        idx = ei.build_index("CASE_SYNTHETIC", "a" * 64, "b" * 64,
                             [{"page": 1, "text": heading},
                              {"page": 2, "text": prefix + suffix}])
        original = idx["blocks"][-1]
        left = {**original, "evidence_id": "P002_B001", "page_block": 1,
                "end": original["start"] + len(prefix), "page_end": len(prefix),
                "text": prefix, "block_sha256": ei._sha(prefix),
                "continues_to": "P002_B002"}
        right = {**original, "evidence_id": "P002_B002",
                 "sequence": original["sequence"] + 1, "page_block": 2,
                 "start": left["end"], "page_start": len(prefix),
                 "page_end": len(prefix) + len(suffix), "text": suffix,
                 "block_sha256": ei._sha(suffix), "continues_from": "P002_B001"}
        idx["blocks"] = [idx["blocks"][0], left, right]
        direction = source.costs_direction(idx, source.require_boundary(idx))
        self.assertEqual(direction["status"], "EXPLICIT_COSTS_ORDER")
        self.assertEqual(direction["evidence_ids"], ["P002_B001", "P002_B002"])
        match = direction["matches"][0]
        quote, block, resolved = ei.select_block_quote(
            idx, direction["evidence_ids"], required_span=(match["start"], match["end"]))
        self.assertEqual([item["evidence_id"] for item in resolved], direction["evidence_ids"])
        page_text = next(page["text"] for page in idx["pages"] if page["page"] == block["page"])
        local = page_text.find(quote, block["page_start"], block["page_end"])
        offsets = [block["start"] + local - block["page_start"],
                   block["start"] + local - block["page_start"] + len(quote)]
        binding = {"claims": [{"claim_id": "C", "summary": "The appellant shall pay the respondent Rs 10,000 as costs.",
                               "evidence_ids": direction["evidence_ids"],
                               "quote_offsets": offsets, "quote": quote}]}
        answer = {"checks": [{"id": "C", "evidence_ids": direction["evidence_ids"]}],
                  "coverage": [{"topic": "costs", "status": "COVERED", "claim_ids": ["C"],
                                "evidence_ids": direction["evidence_ids"]}]}
        source.guard(idx, binding, answer)
        binding["claims"][0]["evidence_ids"] = ["P002_B002"]
        with self.assertRaisesRegex(ValueError, "COSTS_.*BINDING_REVIEW"):
            source.guard(idx, binding, answer)

    def test_selected_quote_overlapping_reporter_footer_is_held(self):
        from pipelines.automation import evidence_index as ei
        heading = "Judgment / Order of the Supreme Court\n"
        body = "66. Parties shall bear their own costs.\nResult of the case: appeal dismissed with costs.\n"
        idx = ei.build_index("CASE_SYNTHETIC", "a" * 64, "b" * 64,
                             [{"page": 1, "text": heading}, {"page": 2, "text": body}])
        direction = source.costs_direction(idx, source.require_boundary(idx))
        match = direction["matches"][0]
        quote, block, _ = ei.select_block_quote(
            idx, [match["evidence_id"]], required_span=(match["start"], match["end"]))
        self.assertIn("Result of the case", quote)
        binding = {"claims": [{"claim_id": "C", "summary": "The parties bear their own costs.",
                               "evidence_ids": [match["evidence_id"]],
                               "quote_offsets": [block["start"], block["start"] + len(quote)],
                               "quote": quote}]}
        with self.assertRaisesRegex(ValueError, "NONJUDICIAL_QUOTE"):
            source.require_body_quotes(idx, binding)

    def test_non_unique_selected_passage_is_rejected(self):
        from pipelines.automation import evidence_index as ei
        heading = "Judgment / Order of the Supreme Court\n"
        sentence = "The Court holds that this exact substantive passage governs the issue."
        idx = ei.build_index("CASE_SYNTHETIC", "a" * 64, "b" * 64,
                             [{"page": 1, "text": heading},
                              {"page": 2, "text": sentence + "\n" + sentence}])
        first = idx["blocks"][1]
        left, right = sentence + "\n", sentence
        blocks = []
        for number, (text, start, page_start) in enumerate(
                ((left, first["start"], 0), (right, first["start"] + len(left), len(left))), 1):
            blocks.append({**first, "evidence_id": f"P002_B00{number}",
                           "sequence": first["sequence"] + number - 1,
                           "page_block": number, "start": start, "end": start + len(text),
                           "page_start": page_start, "page_end": page_start + len(text),
                           "text": text, "block_sha256": ei._sha(text),
                           "continues_from": None, "continues_to": None})
        idx["blocks"] = [idx["blocks"][0], *blocks]
        with self.assertRaisesRegex(ei.EvidenceError, "EVIDENCE_PASSAGE_NOT_UNIQUE"):
            ei.select_block_quote(idx, ["P002_B001"])

    def test_selected_quote_offsets_must_match_source_exactly(self):
        from pipelines.automation import evidence_index as ei
        heading = "Judgment / Order of the Supreme Court\n"
        body = "A distinct judicial paragraph that is long enough to select as an exact passage."
        idx = ei.build_index("CASE_SYNTHETIC", "a" * 64, "b" * 64,
                             [{"page": 1, "text": heading}, {"page": 2, "text": body}])
        block = idx["blocks"][-1]
        binding = {"claims": [{"claim_id": "C", "summary": "The court decided the issue.",
                               "evidence_ids": [block["evidence_id"]], "quote": body,
                               "quote_offsets": [block["start"] + 1, block["end"]]}]}
        with self.assertRaisesRegex(ValueError, "QUOTE_OFFSETS_MISMATCH"):
            source.require_body_quotes(idx, binding)

    def test_claim_cannot_bind_cost_id_without_passing_order_text(self):
        idx = index("Judgment / Order of the Supreme Court\n",
                    "66. Parties shall bear their own costs.\n")
        direction = source.costs_direction(idx, source.require_boundary(idx))
        eid = direction["evidence_ids"][0]
        block = idx["blocks"][1]
        binding = {"claims": [{"claim_id": "C", "summary": "The parties shall bear their own costs.",
                               "evidence_ids": [eid], "quote_offsets": [block["start"], block["start"] + 20],
                               "quote": block["text"][:20]}]}
        answer = {"checks": [{"id": "C", "evidence_ids": [eid]}],
                  "coverage": [{"topic": "costs", "status": "COVERED", "claim_ids": ["C"],
                                "evidence_ids": [eid]}]}
        with self.assertRaisesRegex(ValueError, "COSTS_PASSAGE_BINDING_REVIEW"):
            source.guard(idx, binding, answer)


if __name__ == "__main__":
    unittest.main(verbosity=2)
