#!/usr/bin/env python3
"""Offline tests for the isolated experimental Google-hosted Gemma workstream."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from pipelines.automation import gemma_experimental as ge, model_router, quota

NOW = "2026-12-28T09:00:00Z"


class GemmaExperimentalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        from pipelines.automation.pilot_guard import single_case
        self.enterContext(single_case(self.folder, "CASE_GEMMA", "cli"))
        cfg = quota._deep_merge(quota.DEFAULT_CONFIG, {
            "shared": {"requests_per_day": 100, "requests_per_minute": 100,
                       "input_tokens_per_minute": 500000, "confirmed": False},
            "models": {
                ge.GEMMA_26B: {"requests_per_minute": 30, "input_tokens_per_minute": 16000,
                               "requests_per_day": 14400, "confirmed": True},
                ge.GEMMA_31B: {"requests_per_minute": 30, "input_tokens_per_minute": 16000,
                               "requests_per_day": 14400, "confirmed": True},
            },
        })
        (self.folder / "quota-config.json").write_text(json.dumps(cfg))

    def blocks(self):
        return [
            {"case_id": "CASE_GEMMA", "evidence_id": "P001_B001", "page": 1, "text": "Supreme Court of India"},
            {"case_id": "CASE_GEMMA", "evidence_id": "P001_B002", "page": 1,
             "text": "MacPherson v Appanna, 9 February 1951, AIR 1951 SC 184"},
            {"case_id": "CASE_GEMMA", "evidence_id": "P002_B003", "page": 2,
             "text": "The Indian Contract Act, 1872 section 25 discussion."},
        ]

    def test_model_tasks_limits_and_isolation(self):
        self.assertEqual(ge.MODEL_TASKS[ge.GEMMA_26B], (
            "document_classification", "metadata_extraction",
            "evidence_block_categorisation",
            "preliminary_statutory_reference_detection",
        ))
        self.assertEqual(ge.MODEL_TASKS[ge.GEMMA_31B], (
            "preliminary_case_summary", "legal_issue_identification",
            "factual_claim_extraction", "preliminary_simple_language_draft",
        ))
        manager = quota.QuotaManager(self.folder, create=False)
        self.assertEqual(manager.model_limit(ge.GEMMA_26B, "requests_per_minute"), 24)
        self.assertEqual(manager.model_limit(ge.GEMMA_26B, "input_tokens_per_minute"), 12800)
        self.assertEqual(manager.model_limit(ge.GEMMA_31B, "requests_per_day"), 11520)
        for model in ge.GEMMA_MODELS:
            self.assertNotIn(model, model_router.WRITER_CHAIN)
            self.assertNotIn(model, model_router.AUDITOR_CHAIN)
        check = ge.GemmaExperimental(self.folder, client=object()).offline_check()
        self.assertFalse(check["uses_system_instruction_payload"])
        self.assertTrue(check["constrained_json_fallback"])
        self.assertIn("never published", check["approval_isolation"])

    def test_chunking_respects_token_limit_without_dropping_blocks(self):
        blocks = [
            {"evidence_id": f"P001_B{i:03d}", "page": 1, "text": "x" * 400}
            for i in range(10)
        ]
        chunks = ge.build_chunks(blocks, max_tokens=800)
        flattened = [b["evidence_id"] for chunk in chunks for b in chunk]
        self.assertEqual(flattened, [b["evidence_id"] for b in blocks])
        for chunk in chunks:
            self.assertLessEqual(ge.estimate_tokens(json.dumps(chunk)), 800)
        with self.assertRaisesRegex(ValueError, "GEMMA_BLOCK_EXCEEDS_TOKEN_LIMIT"):
            ge.build_chunks([{"evidence_id": "B1", "page": 1, "text": "x" * 10000}],
                            max_tokens=10)

    def test_strict_schema_validation_and_evaluation(self):
        allowed = [b["evidence_id"] for b in self.blocks()]
        good = {"document_type": "judgment", "confidence": 0.9,
                "evidence_ids": ["P001_B001"]}
        self.assertTrue(ge.validate_output("document_classification", good, allowed))
        metrics = ge.evaluate_output("document_classification", good, allowed)
        self.assertTrue(metrics["schema_valid"])
        self.assertEqual(metrics["evidence_validity_rate"], 1.0)
        cases = [
            ({"document_type": "judgment", "confidence": 1.2,
              "evidence_ids": ["P001_B001"]}, "GEMMA_CONFIDENCE"),
            ({"document_type": "judgment", "confidence": 0.5,
              "evidence_ids": ["P999_B999"]}, "GEMMA_UNKNOWN_EVIDENCE_ID"),
            ({"document_type": "judgment", "confidence": 0.5,
              "evidence_ids": ["P001_B001"], "extra": 1}, "GEMMA_TOP_LEVEL_FIELDS"),
            ({"document_type": "poem", "confidence": 0.5,
              "evidence_ids": ["P001_B001"]}, "GEMMA_ENUM"),
        ]
        for output, code in cases:
            with self.assertRaisesRegex(ge.GemmaSchemaError, code):
                ge.validate_output("document_classification", output, allowed)
        metadata = {
            "court": "Supreme Court of India", "decision_date": "1951-02-09",
            "citation": "AIR 1951 SC 184", "bench": ["Fazal Ali", "Mukherjea", "Aiyar"],
            "evidence_ids": ["P001_B001", "P001_B002"],
        }
        metrics = ge.evaluate_output("metadata_extraction", metadata, allowed, trusted=metadata)
        self.assertEqual(metrics["extraction_accuracy"], 1.0)
        claims = {"claims": [
            {"claim_id": "C1", "summary": "Offer and acceptance", "evidence_ids": ["P001_B002"]},
            {"claim_id": "C2", "summary": "Unsupported", "evidence_ids": ["P999_B999"]},
        ]}
        with self.assertRaises(ge.GemmaSchemaError):
            ge.validate_output("factual_claim_extraction", claims, allowed)
        valid_claims = {"claims": [
            {"claim_id": "C1", "summary": "Offer and acceptance", "evidence_ids": ["P001_B002"]},
        ]}
        metrics = ge.evaluate_output("factual_claim_extraction", valid_claims, allowed)
        self.assertEqual(metrics["unsupported_claim_rate"], 0.0)

    def test_quota_reserved_for_main_pilot_blocks_experimental(self):
        cfg = quota._deep_merge(quota.DEFAULT_CONFIG, {
            "shared": {"requests_per_day": 3, "requests_per_minute": 100,
                       "input_tokens_per_minute": 500000, "confirmed": False},
        })
        (self.folder / "quota-config.json").write_text(json.dumps(cfg))
        q = quota.QuotaManager(self.folder, create=False)
        self.assertEqual(q.reserve("used1", "writer", "gemini-3.5-flash-lite", 10), "NEW")
        self.assertEqual(q.reserve("used2", "writer", "gemini-3.5-flash-lite", 10), "NEW")
        # One request remains; main legal pilot reserve (2) leaves no room.
        client = FakeClient([{"ok": True}])
        runner = ge.GemmaExperimental(self.folder, client=client, reserve_for_main_pilot=2)
        with self.assertRaisesRegex(ge.GemmaQuotaReserved, "RESERVED_FOR_MAIN_PILOT"):
            runner.run_task(ge.GEMMA_26B, "document_classification", self.blocks())
        self.assertEqual(client.payloads, [])

    def test_run_task_native_schema_and_isolated_output(self):
        output = {"document_type": "judgment", "confidence": 0.95,
                  "evidence_ids": ["P001_B001"]}
        client = FakeClient([output])
        runner = ge.GemmaExperimental(self.folder, client=client, reserve_for_main_pilot=0)
        record = runner.run_task(ge.GEMMA_26B, "document_classification", self.blocks())
        self.assertTrue(record["used_native_schema"])
        self.assertFalse(record["constrained_json_fallback_used"])
        self.assertTrue(record["experimental_only"])
        self.assertEqual(record["approval_state"], "NOT_FOR_PUBLICATION")
        payload = client.payloads[0]
        self.assertNotIn("systemInstruction", payload)
        self.assertIn("responseSchema", payload["generationConfig"])
        self.assertEqual(payload["generationConfig"]["temperature"], 0)
        stored = list((self.folder / "gemma-experimental").glob("*.json"))
        self.assertEqual(len(stored), 1)
        self.assertFalse((self.folder / "validated-writers").exists())
        self.assertFalse((self.folder / "responses").exists())
        # A second identical request is served from the experimental cache.
        record2 = runner.run_task(ge.GEMMA_26B, "document_classification", self.blocks())
        self.assertEqual(record2["request_id"], record["request_id"])
        self.assertEqual(len(client.payloads), 1)
        usage = client.usage
        self.assertEqual(usage[0]["model"], ge.GEMMA_26B)
        self.assertEqual(usage[0]["role"], "gemma_experimental")

    def test_constrained_json_fallback_after_native_schema_400(self):
        output = {"summary": "Preliminary experiment summary.",
                  "evidence_ids": ["P001_B002"]}
        client = FakeClient([ValueError("GEMINI_HTTP_400:responseSchema unsupported"), output])
        runner = ge.GemmaExperimental(self.folder, client=client, reserve_for_main_pilot=0)
        record = runner.run_task(ge.GEMMA_31B, "preliminary_case_summary", self.blocks())
        self.assertFalse(record["used_native_schema"])
        self.assertTrue(record["constrained_json_fallback_used"])
        self.assertNotIn("responseSchema", client.payloads[1]["generationConfig"])
        self.assertIn("responseMimeType", client.payloads[1]["generationConfig"])

    def test_malformed_json_fails_closed(self):
        client = FakeClient(["not json"])
        runner = ge.GemmaExperimental(self.folder, client=client, reserve_for_main_pilot=0)
        with self.assertRaisesRegex(ge.GemmaSchemaError, "GEMMA_OUTPUT_NOT_JSON"):
            runner.run_task(ge.GEMMA_26B, "document_classification", self.blocks())
        self.assertEqual(list((self.folder / "gemma-experimental").glob("*.json")), [])


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.payloads = []
        self.usage = []

    def _post(self, path, payload, *, case_id):
        if case_id != "CASE_GEMMA":
            raise AssertionError(case_id)
        self.payloads.append(json.loads(json.dumps(payload)))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        text = item if isinstance(item, str) else json.dumps(item)
        return {
            "modelVersion": path.split("/")[1].split(":")[0] + "-001",
            "candidates": [{"finishReason": "STOP",
                            "content": {"role": "model", "parts": [{"text": text}]}}],
            "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 20,
                              "totalTokenCount": 70},
        }

    def record_usage(self, entry):
        self.usage.append(entry)


if __name__ == "__main__":
    unittest.main(verbosity=2)