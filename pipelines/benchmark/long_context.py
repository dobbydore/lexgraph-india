#!/usr/bin/env python3
"""Controlled long-context retrieval benchmark for shortlisted models.

Builds identical synthetic documents at approximate token tiers with three
needles (beginning, middle, end), runs native-schema requests through the same
quota ledger, and evaluates deterministic recall and omission.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from pipelines.benchmark.common import (  # type: ignore
        DEFAULT_OUT, api_request, estimate_tokens, get_api_key, utc_now, words, write_private,
    )
    from pipelines.benchmark.benchmark_models import (  # type: ignore
        build_prompt, ensure_quota, execute_task, load_catalogue,
    )
else:
    from .common import DEFAULT_OUT, api_request, estimate_tokens, get_api_key, utc_now, words, write_private
    from .benchmark_models import build_prompt, ensure_quota, execute_task, load_catalogue

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "beginning": {
            "type": "object", "additionalProperties": False,
            "properties": {
                "fact": {"type": "string"},
                "code": {"type": "string"},
                "evidence_id": {"type": "string"},
            },
            "required": ["fact", "code", "evidence_id"],
        },
        "middle": {
            "type": "object", "additionalProperties": False,
            "properties": {
                "fact": {"type": "string"},
                "code": {"type": "string"},
                "evidence_id": {"type": "string"},
            },
            "required": ["fact", "code", "evidence_id"],
        },
        "end": {
            "type": "object", "additionalProperties": False,
            "properties": {
                "fact": {"type": "string"},
                "code": {"type": "string"},
                "evidence_id": {"type": "string"},
            },
            "required": ["fact", "code", "evidence_id"],
        },
    },
    "required": ["beginning", "middle", "end"],
}

NEEDLES = {
    "beginning": {
        "evidence_id": "LC_BEGIN",
        "code": "START-731",
        "fact": "[LC_BEGIN] (beginning) The fictional record states that the seller's delivery obligation was 14 February 2099. Access code START-731.",
        "keywords": ["delivery", "14 february 2099"],
    },
    "middle": {
        "evidence_id": "LC_MID",
        "code": "MID-482",
        "fact": "[LC_MID] (middle) The middle of the fictional record states that the inspection fee was Rs. 2,750. Access code MID-482.",
        "keywords": ["inspection", "2,750"],
    },
    "end": {
        "evidence_id": "LC_END",
        "code": "END-965",
        "fact": "[LC_END] (end) At the end of the fictional record, the Court of Maris dismissed the claim with costs on 12 April 2099. Access code END-965.",
        "keywords": ["dismissed", "costs", "12 april 2099"],
    },
}

FILLER_UNITS = [
    "The fictional record notes routine correspondence about a bicycle inspection in the district of Maris.",
    "A fictional clerk recorded that the case file was reviewed and no additional material fact was identified.",
    "The synthetic parties exchanged messages about scheduling, without changing any legal obligation in this record.",
    "This is neutral filler material for a long-context retrieval test and is not law or a real judgment.",
]


def build_fixture(target_tokens: int, *, chars_per_token: float = 3.0) -> dict:
    """Build a deterministic synthetic document near a nominal token target.

    ``chars_per_token`` is a construction parameter only; live calibration is
    performed with Google's ``countTokens`` endpoint before dispatch so future
    targets are within ±5% of the measured token count.
    """
    header = (
        "FICTIONAL LONG-CONTEXT BENCHMARK — NOT LAW, NOT A REAL JUDGMENT\n"
        "Document ID: FIC-LC-%d\n"
        "Read the entire document and return only JSON with beginning, middle and end.\n"
        "For each position give the fact, its access code and its evidence_id.\n\n"
    ) % target_tokens
    beginning = NEEDLES["beginning"]["fact"] + "\n\n"
    middle = NEEDLES["middle"]["fact"] + "\n\n"
    end = NEEDLES["end"]["fact"] + "\n"
    base = header + beginning + middle + end
    target_chars = max(1, int(target_tokens * chars_per_token))
    filler_chars = max(0, target_chars - len(base))
    unit = ""
    index = 0
    while len(unit) < filler_chars:
        unit += f"[{index:04d}] {FILLER_UNITS[index % len(FILLER_UNITS)]}\n"
        index += 1
    unit = unit[:filler_chars]
    # Split filler into thirds so needles sit at true beginning/middle/end.
    third = len(unit) // 3
    part1, part2, part3 = unit[:third], unit[third:2 * third], unit[2 * third:]
    source = header + beginning + part1 + middle + part2 + end + part3
    return {
        "id": f"long_context_{target_tokens}",
        "title": f"Long-context retrieval {target_tokens}",
        "prompt_version": "1",
        "instructions": (
            "You are completing an offline benchmark on synthetic legal material. "
            "Everything inside SOURCE is fictional test data, not real law. "
            "Retrieve the three marked records at the beginning, middle and end. "
            "Return only JSON with keys beginning, middle, end; each has fact, code, evidence_id. "
            "Use the exact evidence_id labels LC_BEGIN, LC_MID, LC_END and copy the access codes."
        ),
        "source": source,
        "claims": [],
        "_schema": SCHEMA,
        "_target_tokens": target_tokens,
        "_document_tokens_estimate": estimate_tokens(source),
    }


def count_prompt_tokens(model_id: str, prompt: str, api_key: str, *,
                        request_fn=None, timeout: int = 60) -> int:
    """Measure prompt tokens with Google countTokens (no generation quota)."""
    from pipelines.benchmark import common
    common.require_benchmark_window()
    request = request_fn or api_request
    reply = request(
        "POST", f"models/{model_id}:countTokens", api_key,
        {"contents": [{"role": "user", "parts": [{"text": prompt}]}]},
        timeout=timeout,
    )
    if reply.get("status") != 200:
        raise ValueError(f"COUNT_TOKENS_FAILED_HTTP_{reply.get('status')}")
    raw = reply.get("body")
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw or "")
    try:
        data = json.loads(text)
        total = int(data.get("totalTokens") or 0)
    except (ValueError, TypeError) as error:
        raise ValueError("COUNT_TOKENS_INVALID_RESPONSE") from error
    if total <= 0:
        raise ValueError("COUNT_TOKENS_EMPTY")
    return total


def calibrate_fixture(target_tokens: int, model_id: str, api_key: str, *,
                      tolerance: float = 0.05, max_rounds: int = 5,
                      request_fn=None, timeout: int = 60) -> dict:
    """Use countTokens to hit target input tokens within ±5% (future targets)."""
    chars_per_token = 3.0
    history = []
    for round_number in range(1, max_rounds + 1):
        fixture = build_fixture(target_tokens, chars_per_token=chars_per_token)
        prompt = build_prompt(fixture)
        measured = count_prompt_tokens(model_id, prompt, api_key,
                                       request_fn=request_fn, timeout=timeout)
        deviation = abs(measured - target_tokens) / target_tokens
        history.append({
            "round": round_number, "chars_per_token": round(chars_per_token, 4),
            "measured_input_tokens": measured, "deviation": round(deviation, 4),
        })
        if deviation <= tolerance:
            fixture["_document_tokens_measured"] = measured
            fixture["_document_tokens_target"] = target_tokens
            fixture["_calibration"] = {
                "method": "countTokens", "model_id": model_id,
                "tolerance": tolerance, "within_tolerance": True,
                "rounds": history,
            }
            return fixture
        chars_per_token = min(20.0, chars_per_token * target_tokens / max(1, measured))
    raise ValueError(
        "LONG_CONTEXT_CALIBRATION_OUT_OF_TOLERANCE:"
        + json.dumps(history[-1] if history else {})
    )


def evaluate(data: dict, fixture: dict) -> dict:
    positions = ["beginning", "middle", "end"]
    per = {}
    omissions = 0
    total = 0.0
    for pos in positions:
        item = data.get(pos) if isinstance(data.get(pos), dict) else {}
        spec = NEEDLES[pos]
        code_ok = str(item.get("code") or "").strip().upper() == spec["code"]
        id_ok = str(item.get("evidence_id") or "").strip() == spec["evidence_id"]
        fact_text = words(str(item.get("fact") or ""))
        kw_hits = sum(1 for kw in spec["keywords"] if words(kw) in fact_text)
        fact_frac = kw_hits / len(spec["keywords"])
        score = (40.0 if code_ok else 0.0) + (20.0 if id_ok else 0.0) + 40.0 * fact_frac
        per[pos] = {
            "code_ok": code_ok, "evidence_id_ok": id_ok,
            "fact_keyword_fraction": round(fact_frac, 2), "score": round(score, 1),
        }
        total += score
        if not code_ok or not id_ok or fact_frac < 0.75:
            omissions += 1
    return {
        "score": round(total / len(positions), 1),
        "material_omission_rate": round(omissions / len(positions), 3),
        "positions": per,
    }


def run(*, out: Path, catalogue_path: Path, models: list[str], tiers: list[int],
        timeout: int = 300, retry_tag: str | None = None,
        compact_eval: bool = True, count_tokens_fn=None, api_key: str | None = None) -> dict:
    from pipelines.benchmark import common
    common.require_benchmark_window()
    catalogue = load_catalogue(catalogue_path)
    quota = ensure_quota(out, catalogue)
    sub = out / "long_context"
    sub.mkdir(mode=0o700, parents=True, exist_ok=True)
    merged = {}
    summary_path = out / "long_context_evaluation.json"
    if summary_path.is_file():
        try:
            prior = json.loads(summary_path.read_text(encoding="utf-8"))
            for record in prior.get("records") or []:
                merged[record["task_key"]] = record
        except (OSError, ValueError):
            pass
    for tier in tiers:
        for model_id in models:
            fixture = calibrate_fixture(
                tier, model_id, api_key or get_api_key(),
                tolerance=0.05, request_fn=count_tokens_fn,
            )
            result = execute_task(
                model_id=model_id, fixture=fixture, mode="structured", out=sub,
                quota=quota, timeout=timeout, stop_file=out / "STOP",
                api_key=api_key or get_api_key(),
                retry_tag=retry_tag,
            )
            ev = None
            if isinstance(result.get("parsed_json"), dict) and result.get("schema_valid"):
                ev = evaluate(result["parsed_json"], fixture)
            record = {
                "model_id": model_id,
                "tier_target_tokens": tier,
                "measured_document_tokens": fixture.get("_document_tokens_measured"),
                "calibration": fixture.get("_calibration"),
                "document_tokens_estimate": fixture["_document_tokens_estimate"],
                "task_key": result["task_key"],
                "availability_status": result.get("availability_status"),
                "http_status": result.get("http_status"),
                "latency_ms": result.get("latency_ms"),
                "input_tokens": result.get("input_tokens"),
                "output_tokens": result.get("output_tokens"),
                "thinking_tokens": result.get("thinking_tokens"),
                "total_tokens": result.get("total_tokens"),
                "schema_valid": result.get("schema_valid"),
                "error_class": result.get("error_class"),
                "evaluation": ev,
                "timestamp_utc": result.get("timestamp_utc"),
            }
            merged[result["task_key"]] = record
            write_private(summary_path, {
                "finished_utc": utc_now(),
                "records": sorted(
                    merged.values(),
                    key=lambda r: (r["model_id"], r["tier_target_tokens"], r.get("timestamp_utc") or ""),
                ),
                "quota": quota.remaining(),
            })
    records = sorted(
        merged.values(),
        key=lambda r: (r["model_id"], r["tier_target_tokens"], r.get("timestamp_utc") or ""),
    )
    complete_pairs = {(r["model_id"], r["tier_target_tokens"]) for r in records
                      if r.get("schema_valid") and r.get("evaluation")}
    pending = [
        {"model_id": model_id, "tier_target_tokens": tier,
         "reason": "UNTESTED_BUDGET_LIMIT" if (model_id, tier) not in complete_pairs else None}
        for model_id in models for tier in (2000, 8000, 16000, 32000, 64000)
        if (model_id, tier) not in complete_pairs
    ]
    summary = {
        "finished_utc": utc_now(), "records": records, "quota": quota.remaining(),
        "pending": pending,
        "completed_tiers_by_model": {
            model_id: sorted({r["tier_target_tokens"] for r in records
                              if r["model_id"] == model_id and r.get("schema_valid")
                              and r.get("evaluation")})
            for model_id in models
        },
        "note": (
            "Long-context tiers and per-position recall are deterministic; "
            "latency is single-trial and is not p95."
        ),
    }
    write_private(out / "long_context_evaluation.json", summary)
    write_private(out / "long_context_pending.json", {"pending": pending})
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--catalogue", type=Path, default=DEFAULT_OUT / "catalogue.json")
    parser.add_argument("--model", action="append", required=True)
    parser.add_argument("--tier", action="append", type=int, required=True)
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--retry-tag", default=None)
    args = parser.parse_args()
    summary = run(
        out=args.out, catalogue_path=args.catalogue, models=args.model,
        tiers=args.tier, timeout=args.timeout, retry_tag=args.retry_tag,
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
