"""Isolated experimental Google-hosted Gemma workstream (Phase 5B.8 section 9).

Never injected into the legal approval pipeline. Outputs are written only to
`gemma-experimental/` with experimental_only=true and no publication/review
state. Strict Python validation and constrained-JSON fallback are always used.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from . import agents, gemini, pilot_guard, quota as quota_mod

GEMMA_26B = "gemma-4-26b-a4b-it"
GEMMA_31B = "gemma-4-31b-it"
GEMMA_MODELS = (GEMMA_26B, GEMMA_31B)
MODEL_TASKS = {
    GEMMA_26B: (
        "document_classification",
        "metadata_extraction",
        "evidence_block_categorisation",
        "preliminary_statutory_reference_detection",
    ),
    GEMMA_31B: (
        "preliminary_case_summary",
        "legal_issue_identification",
        "factual_claim_extraction",
        "preliminary_simple_language_draft",
    ),
}
MODEL_LIMITS = {
    GEMMA_26B: {"requests_per_minute": 30, "input_tokens_per_minute": 16000,
                "requests_per_day": 14400, "confirmed": True},
    GEMMA_31B: {"requests_per_minute": 30, "input_tokens_per_minute": 16000,
                "requests_per_day": 14400, "confirmed": True},
}
MIN_MAIN_PILOT_RESERVE = 2
MAX_CHUNK_INPUT_TOKENS = 10000

TASK_SCHEMAS = {
    "document_classification": {
        "type": "OBJECT",
        "properties": {
            "document_type": {"type": "STRING",
                              "enum": ["judgment", "order", "statute", "other"]},
            "confidence": {"type": "NUMBER"},
            "evidence_ids": {"type": "ARRAY", "items": {"type": "STRING"}},
        },
        "required": ["document_type", "confidence", "evidence_ids"],
    },
    "metadata_extraction": {
        "type": "OBJECT",
        "properties": {
            "court": {"type": "STRING"},
            "decision_date": {"type": "STRING"},
            "citation": {"type": "STRING"},
            "bench": {"type": "ARRAY", "items": {"type": "STRING"}},
            "evidence_ids": {"type": "ARRAY", "items": {"type": "STRING"}},
        },
        "required": ["court", "decision_date", "citation", "bench", "evidence_ids"],
    },
    "evidence_block_categorisation": {
        "type": "OBJECT",
        "properties": {
            "blocks": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "evidence_id": {"type": "STRING"},
                        "category": {"type": "STRING"},
                        "relevance": {"type": "STRING",
                                      "enum": ["high", "medium", "low"]},
                    },
                    "required": ["evidence_id", "category", "relevance"],
                },
            }
        },
        "required": ["blocks"],
    },
    "preliminary_statutory_reference_detection": {
        "type": "OBJECT",
        "properties": {
            "references": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "act": {"type": "STRING"},
                        "section": {"type": "STRING"},
                        "evidence_ids": {"type": "ARRAY", "items": {"type": "STRING"}},
                        "confidence": {"type": "NUMBER"},
                    },
                    "required": ["act", "section", "evidence_ids", "confidence"],
                },
            }
        },
        "required": ["references"],
    },
    "preliminary_case_summary": {
        "type": "OBJECT",
        "properties": {
            "summary": {"type": "STRING"},
            "evidence_ids": {"type": "ARRAY", "items": {"type": "STRING"}},
        },
        "required": ["summary", "evidence_ids"],
    },
    "legal_issue_identification": {
        "type": "OBJECT",
        "properties": {
            "issues": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "issue": {"type": "STRING"},
                        "evidence_ids": {"type": "ARRAY", "items": {"type": "STRING"}},
                    },
                    "required": ["issue", "evidence_ids"],
                },
            }
        },
        "required": ["issues"],
    },
    "factual_claim_extraction": {
        "type": "OBJECT",
        "properties": {
            "claims": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "claim_id": {"type": "STRING"},
                        "summary": {"type": "STRING"},
                        "evidence_ids": {"type": "ARRAY", "items": {"type": "STRING"}},
                    },
                    "required": ["claim_id", "summary", "evidence_ids"],
                },
            }
        },
        "required": ["claims"],
    },
    "preliminary_simple_language_draft": {
        "type": "OBJECT",
        "properties": {
            "draft": {"type": "STRING"},
            "evidence_ids": {"type": "ARRAY", "items": {"type": "STRING"}},
        },
        "required": ["draft", "evidence_ids"],
    },
}

INSTRUCTIONS = {
    "document_classification": (
        "Classify the supplied judgment chunks for an experiment. Return strict JSON with "
        "document_type, confidence (0-1), and evidence_ids from the supplied blocks only."
    ),
    "metadata_extraction": (
        "Extract court, decision_date ISO, citation, bench, and supporting evidence_ids "
        "from the supplied blocks only. Return strict JSON. Do not guess."
    ),
    "evidence_block_categorisation": (
        "Categorise each supplied evidence block (facts, issue, reasoning, disposition, "
        "other) with relevance high/medium/low. Return strict JSON with one block entry per "
        "supplied evidence_id."
    ),
    "preliminary_statutory_reference_detection": (
        "Detect preliminary statutory references (act, section, evidence_ids, confidence) "
        "in the supplied blocks. Return strict JSON."
    ),
    "preliminary_case_summary": (
        "Write a concise preliminary summary using only the supplied blocks and list its "
        "supporting evidence_ids. Return strict JSON. This is not a legal publication."
    ),
    "legal_issue_identification": (
        "Identify legal issues discussed in the supplied blocks with supporting evidence_ids. "
        "Return strict JSON."
    ),
    "factual_claim_extraction": (
        "Extract factual claims with unique claim_id, short summary and supporting "
        "evidence_ids from the supplied blocks. Return strict JSON."
    ),
    "preliminary_simple_language_draft": (
        "Produce a preliminary plain-language draft with supporting evidence_ids from the "
        "supplied blocks. Return strict JSON; never add legal status or advice."
    ),
}


class GemmaSchemaError(ValueError):
    pass


class GemmaQuotaReserved(RuntimeError):
    pass


def estimate_tokens(text: str) -> int:
    return max(1, len(text or "") // 4)


def build_chunks(blocks, max_tokens=MAX_CHUNK_INPUT_TOKENS):
    """Group complete evidence blocks into token-bounded chunks without truncation."""
    chunks = []
    current, current_tokens = [], 0

    def tokens_for(items):
        return estimate_tokens(json.dumps(items, ensure_ascii=False))

    for block in blocks:
        if not isinstance(block, dict) or "evidence_id" not in block or "text" not in block:
            raise ValueError("GEMMA_BLOCK_INVALID")
        candidate = current + [block]
        if current and tokens_for(candidate) > max_tokens:
            chunks.append(current)
            current = [block]
            current_tokens = tokens_for(current)
        else:
            current = candidate
            current_tokens = tokens_for(current)
        if tokens_for(current) > max_tokens:
            raise ValueError("GEMMA_BLOCK_EXCEEDS_TOKEN_LIMIT")
    if current:
        chunks.append(current)
    return chunks


def _evidence_refs(task, output):
    refs = []
    if isinstance(output.get("evidence_ids"), list):
        refs += output["evidence_ids"]
    if task == "evidence_block_categorisation":
        refs += [item.get("evidence_id") for item in output.get("blocks", [])]
    for group in ("references", "issues", "claims"):
        for item in output.get(group, []) if isinstance(output.get(group), list) else []:
            if isinstance(item, dict):
                refs += item.get("evidence_ids") or []
    return refs


def validate_output(task, output, allowed_evidence_ids):
    if task not in TASK_SCHEMAS:
        raise GemmaSchemaError("GEMMA_UNKNOWN_TASK")
    if not isinstance(output, dict):
        raise GemmaSchemaError("GEMMA_NOT_OBJECT")
    schema = TASK_SCHEMAS[task]
    if set(output) != set(schema["required"]):
        raise GemmaSchemaError("GEMMA_TOP_LEVEL_FIELDS")
    allowed = set(allowed_evidence_ids or [])
    for field, spec in schema["properties"].items():
        value = output[field]
        kind = spec["type"]
        if kind == "STRING" and not isinstance(value, str):
            raise GemmaSchemaError("GEMMA_TYPE_STRING")
        if kind == "NUMBER" and not isinstance(value, (int, float)):
            raise GemmaSchemaError("GEMMA_TYPE_NUMBER")
        if kind == "ARRAY" and not isinstance(value, list):
            raise GemmaSchemaError("GEMMA_TYPE_ARRAY")
        if "enum" in spec and value not in spec["enum"]:
            raise GemmaSchemaError("GEMMA_ENUM")
    if task == "document_classification":
        if not 0 <= output["confidence"] <= 1:
            raise GemmaSchemaError("GEMMA_CONFIDENCE")
    if task == "metadata_extraction":
        if not all(isinstance(x, str) for x in output["bench"]):
            raise GemmaSchemaError("GEMMA_BENCH")
    if task == "evidence_block_categorisation":
        for item in output["blocks"]:
            if set(item) != {"evidence_id", "category", "relevance"}:
                raise GemmaSchemaError("GEMMA_BLOCK_FIELDS")
            if item["relevance"] not in ("high", "medium", "low"):
                raise GemmaSchemaError("GEMMA_RELEVANCE")
    if task == "preliminary_statutory_reference_detection":
        for item in output["references"]:
            if set(item) != {"act", "section", "evidence_ids", "confidence"}:
                raise GemmaSchemaError("GEMMA_REFERENCE_FIELDS")
            if not 0 <= item["confidence"] <= 1:
                raise GemmaSchemaError("GEMMA_CONFIDENCE")
    if task in ("preliminary_case_summary", "preliminary_simple_language_draft"):
        body = output.get("summary" if task == "preliminary_case_summary" else "draft")
        if not isinstance(body, str) or not body.strip() or len(body) > 4000:
            raise GemmaSchemaError("GEMMA_BODY_INVALID")
    if task == "legal_issue_identification":
        for item in output["issues"]:
            if set(item) != {"issue", "evidence_ids"}:
                raise GemmaSchemaError("GEMMA_ISSUE_FIELDS")
    if task == "factual_claim_extraction":
        for item in output["claims"]:
            if set(item) != {"claim_id", "summary", "evidence_ids"}:
                raise GemmaSchemaError("GEMMA_CLAIM_FIELDS")
    refs = _evidence_refs(task, output)
    if not refs:
        raise GemmaSchemaError("GEMMA_NO_EVIDENCE_REFS")
    if any(not isinstance(ref, str) or ref not in allowed for ref in refs):
        raise GemmaSchemaError("GEMMA_UNKNOWN_EVIDENCE_ID")
    if task == "evidence_block_categorisation":
        ids = [item["evidence_id"] for item in output["blocks"]]
        if len(ids) != len(set(ids)):
            raise GemmaSchemaError("GEMMA_DUPLICATE_BLOCK")
    if task == "factual_claim_extraction":
        ids = [item["claim_id"] for item in output["claims"]]
        if len(ids) != len(set(ids)) or any(not x.strip() for x in ids):
            raise GemmaSchemaError("GEMMA_CLAIM_IDS")
    return True


def evaluate_output(task, output, allowed_evidence_ids, trusted=None):
    result = {
        "schema_valid": False, "evidence_refs_total": 0,
        "evidence_refs_valid": 0, "evidence_validity_rate": None,
        "extraction_accuracy": None, "unsupported_claim_rate": None,
    }
    try:
        validate_output(task, output, allowed_evidence_ids)
        result["schema_valid"] = True
    except GemmaSchemaError:
        return result
    refs = _evidence_refs(task, output)
    valid = sum(1 for ref in refs if ref in set(allowed_evidence_ids))
    result["evidence_refs_total"] = len(refs)
    result["evidence_refs_valid"] = valid
    result["evidence_validity_rate"] = valid / len(refs) if refs else None
    if task == "metadata_extraction" and isinstance(trusted, dict):
        fields = ["court", "decision_date", "citation"]
        matches = sum(1 for field in fields if output.get(field) == trusted.get(field))
        result["extraction_accuracy"] = matches / len(fields)
    if task == "factual_claim_extraction":
        claims = output.get("claims") or []
        unsupported = sum(
            1 for claim in claims
            if not claim.get("evidence_ids")
            or any(ref not in set(allowed_evidence_ids) for ref in claim["evidence_ids"])
        )
        result["unsupported_claim_rate"] = unsupported / len(claims) if claims else None
    return result


class GemmaExperimental:
    """Isolated Google-hosted Gemma runner using the existing API credentials."""

    def __init__(self, folder, *, key=None, client=None, quota_folder=None,
                 reserve_for_main_pilot=MIN_MAIN_PILOT_RESERVE):
        self.folder = Path(folder)
        self.output_folder = self.folder / "gemma-experimental"
        self.output_folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.client = client or gemini.Gemini(self.folder, key=key)
        self.quota = quota_mod.QuotaManager(quota_folder or self.folder, create=False)
        self.reserve_for_main_pilot = int(reserve_for_main_pilot)

    def _check_quota(self):
        remaining = self.quota.remaining()["requests_remaining_today"]
        if remaining < 1 + self.reserve_for_main_pilot:
            raise GemmaQuotaReserved("EXPERIMENTAL_QUOTA_RESERVED_FOR_MAIN_PILOT")

    def offline_check(self):
        return {
            "models": list(GEMMA_MODELS),
            "tasks": {m: list(t) for m, t in MODEL_TASKS.items()},
            "uses_system_instruction_payload": False,
            "native_structured_output_default": True,
            "constrained_json_fallback": True,
            "limits_80_percent": {
                GEMMA_26B: {"requests_per_minute": 24, "input_tokens_per_minute": 12800,
                            "requests_per_day": 11520},
                GEMMA_31B: {"requests_per_minute": 24, "input_tokens_per_minute": 12800,
                            "requests_per_day": 11520},
            },
            "approval_isolation": "gemma-experimental only; never published or legal status",
        }

    def run_task(self, model, task, blocks, *, trusted=None, native_schema=True):
        if model not in GEMMA_MODELS:
            raise ValueError("GEMMA_UNMODEL_ALLOWED")
        if task not in MODEL_TASKS[model]:
            raise ValueError("GEMMA_TASK_MODEL_MISMATCH")
        if not blocks:
            raise ValueError("GEMMA_NO_EVIDENCE")
        case_id = pilot_guard.require_input(self.folder, {"source": blocks[0]})
        if any(block.get("case_id") != case_id for block in blocks):
            raise ValueError("GEMMA_CROSS_CASE_INPUT")
        self._check_quota()
        allowed = [block["evidence_id"] for block in blocks]
        if not allowed:
            raise ValueError("GEMMA_NO_EVIDENCE")
        payload_input = {"blocks": blocks}
        token_estimate = estimate_tokens(INSTRUCTIONS[task] + json.dumps(payload_input))
        digest_payload = {
            "model": model, "task": task, "blocks": blocks,
            "prompt": INSTRUCTIONS[task], "schema": TASK_SCHEMAS[task],
            "native_schema": native_schema,
        }
        request_id = hashlib.sha256(
            json.dumps(digest_payload, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
        response_path = self.output_folder / f"{model}-{task}-{request_id[:12]}.json"
        if response_path.is_file():
            saved = json.loads(response_path.read_text(encoding="utf-8"))
            if saved.get("request_id") == request_id:
                return saved
        pilot_guard.require_current(self.folder, case_id)
        state = self.quota.reserve(request_id, "gemma_experimental", model,
                                   tokens=token_estimate)
        if state == "RESERVED":
            raise GemmaQuotaReserved("EXPERIMENTAL_REQUEST_ALREADY_RESERVED")
        if state not in ("NEW",):
            raise GemmaQuotaReserved(state)
        started = time.monotonic()
        generation = {
            "temperature": 0,
            "maxOutputTokens": 4096,
            "responseMimeType": "application/json",
        }
        if native_schema:
            generation["responseSchema"] = TASK_SCHEMAS[task]
        instruction = (
            INSTRUCTIONS[task]
            + " Return only one JSON object exactly matching keys: "
            + ",".join(TASK_SCHEMAS[task]["required"])
            + ". Cite only supplied evidence_ids; do not add commentary."
        )
        payload = {
            "contents": [
                {"role": "user", "parts": [
                    {"text": instruction},
                    {"text": json.dumps(payload_input, ensure_ascii=False)},
                ]}
            ],
            "generationConfig": generation,
        }
        fallback_used = False
        physical_id = request_id
        pilot_guard.require_current(self.folder, case_id)
        try:
            answer = self.client._post(f"models/{model}:generateContent", payload, case_id=case_id)
        except ValueError as error:
            if native_schema and "GEMINI_HTTP_400" in str(error):
                native_schema = False
                fallback_used = True
                generation.pop("responseSchema", None)
                payload["generationConfig"] = generation
                pilot_guard.require_current(self.folder, case_id)
                self._check_quota()
                physical_id = hashlib.sha256((request_id + "/fallback").encode()).hexdigest()
                state = self.quota.reserve(physical_id, "gemma_experimental", model,
                                           tokens=token_estimate, logical_key=request_id, attempt=2)
                if state != "NEW":
                    raise GemmaQuotaReserved(state)
                pilot_guard.require_current(self.folder, case_id)
                answer = self.client._post(f"models/{model}:generateContent", payload, case_id=case_id)
            else:
                raise
        latency_ms = int((time.monotonic() - started) * 1000)
        output_text = None
        try:
            candidates = answer.get("candidates") or []
            parts = candidates[0]["content"]["parts"]
            texts = [p.get("text", "") for p in parts if not p.get("thought")]
            output_text = "".join(texts)
            output = json.loads(output_text)
        except (ValueError, KeyError, IndexError, TypeError) as error:
            raise GemmaSchemaError("GEMMA_OUTPUT_NOT_JSON") from error
        validate_output(task, output, allowed)
        evaluation = evaluate_output(task, output, allowed, trusted=trusted)
        usage = answer.get("usageMetadata") or {}
        record = {
            "request_id": request_id, "model": model, "task": task,
            "experimental_only": True, "approval_state": "NOT_FOR_PUBLICATION",
            "used_native_schema": bool(native_schema and not fallback_used),
            "constrained_json_fallback_used": fallback_used,
            "latency_ms": latency_ms, "output": output,
            "evaluation": evaluation,
            "usage": {
                "prompt_tokens": int(usage.get("promptTokenCount") or 0),
                "candidate_tokens": int(usage.get("candidatesTokenCount") or 0),
                "thought_tokens": int(usage.get("thoughtsTokenCount") or 0),
                "total_tokens": int(usage.get("totalTokenCount") or 0),
            },
            "input_token_limit_checked": token_estimate <= MAX_CHUNK_INPUT_TOKENS,
        }
        self.client.record_usage({
            "time_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "request_id": physical_id, "role": "gemma_experimental", "model": model,
            "prompt_tokens": record["usage"]["prompt_tokens"],
            "candidate_tokens": record["usage"]["candidate_tokens"],
            "thought_tokens": record["usage"]["thought_tokens"],
            "total_tokens": record["usage"]["total_tokens"],
            "duration_ms": latency_ms, "counted_input_tokens": None,
        })
        agents.write_private(response_path, json.dumps(record, indent=1, ensure_ascii=False) + "\n")
        return record
