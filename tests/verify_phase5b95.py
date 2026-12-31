"""Phase 5B.9.5. Synthetic evidence only."""
import unittest
from pipelines.automation import metadata as m, evidence_index as ei, indexed
from tests import verify_evidence_index as v


def make_index(*texts):
    pages = [{"page": i, "text": t} for i, t in enumerate(texts, 1)]
    return ei.build_index(v.CASE["id"], "a"*64, "b"*64, pages)


class Citation(unittest.TestCase):
    def proof(self, txt, ids=("P001_B001",)):
        return m.citation_proof({}, "AIR 1989 SC 839", evidence_text=txt, citation_evidence_ids=ids)

    def test_competing_page(self):
        self.assertIsNone(self.proof("AIR 1989 SC 839 and AIR 1989 SC 83"))

    def test_competing_court(self):
        self.assertIsNone(self.proof("AIR 1989 SC 839, AIR 1989 Bom 839"))

    def test_broken_id(self):
        self.assertIsNone(self.proof("AIR 1989 SC 839", [""]))

    def test_duplicate_id(self):
        self.assertIsNone(self.proof("AIR 1989 SC 839", ["P001_B001"]*2))

    def test_parallel_reporter(self):
        self.assertTrue(self.proof("AIR 1989 SC 839, [1989] 1 SCR 469"))

    def test_citation_single_block_multiline(self):
        self.assertTrue(self.proof("AIR 1989 SC\n839"))

    def test_do_not_stitch_pages(self):
        w = v.writer_answer(v.build_index())
        idx = make_index(v.PAGE1.replace("AIR 2000 SC 1.", "citation omitted"),
                         "This is another report. AIR 2000 SC", "intervening text", "1 more case")
        w['metadata']['citation_evidence_ids'] = ['P002_B001', 'P004_B001']
        cache = dict(v.CACHE, pages=idx['pages'])
        with self.assertRaisesRegex(ValueError, "CITATION_UNSUPPORTED"):
            indexed.validate_writer(v.CASE, v.SPEC, cache, idx, w)

    def test_competing_pages_different_blocks(self):
        idx = make_index(v.PAGE1, "AIR 2000 SC 2")
        w = v.writer_answer(idx)
        w['metadata']['citation_evidence_ids'].append('P002_B001')
        with self.assertRaisesRegex(ValueError, 'CITATION_UNSUPPORTED'):
            indexed.validate_writer(v.CASE, v.SPEC, dict(v.CACHE, pages=idx['pages']), idx, w)

    def test_no_name_stitching(self):
        idx = make_index("Text " * 16 + "A.B.", "Gap", "Example and the rest " * 8)
        with self.assertRaisesRegex(ValueError, 'CORAM_EVIDENCE_MISMATCH'):
            ei.select_coram(idx, ['P001_B001','P003_B001'], ['A.B. Example'])

    def test_distinct_names_on_two_pages(self):
        # Use a unique excerpt for the first-page pinpoint.
        idx = make_index("A.B. Example, hearing submissions at the start of the morning session on the merits.", "C.D. Sample")
        self.assertEqual(ei.select_coram(idx, ['P001_B001','P002_B001'], ['A.B. Example','C.D. Sample'])[2],1)

    def test_cannot_manufacture_id_order(self):
        idx = make_index("1 was cited " + "x"*927 + "\nAIR 2000 SC")
        self.assertFalse(indexed.citation_supported("AIR 2000 SC 1",idx["blocks"][::-1]))

    def test_nonadjacent_same_page(self):
        idx = make_index("x"*925 + " AIR 2000 SC\n" + "x"*937 + "\n1 plus other text")
        self.assertEqual(len(idx["blocks"]),3)
        self.assertFalse(indexed.citation_supported("AIR 2000 SC 1",idx["blocks"][::2]))

    def test_natural_wrap(self):
        idx = make_index("x"*925 + " AIR 2000 SC\n1 " + "after " * 20)
        self.assertEqual(len(idx["blocks"]), 2)
        self.assertTrue(indexed.citation_supported("AIR 2000 SC 1",idx["blocks"]))

    def test_adjacent_blocks_no_extra_spaces(self):
        idx = make_index("x"*940 + " AIR 2000 " + "SC 1 " + "after " * 20)
        self.assertTrue(indexed.citation_supported("AIR 2000 SC 1",idx["blocks"]))
