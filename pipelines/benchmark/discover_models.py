#!/usr/bin/env python3
"""Discover the complete Google Generative Language model catalogue.

Traverses every models.list page token, records only facts exposed by the API,
classifies each model, and maps the operator-supplied AI Studio free-tier
limits onto exact catalogue IDs. No generation endpoint is invoked.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from pipelines.benchmark.common import (  # type: ignore
        DEFAULT_OUT, api_request, get_api_key, utc_now, write_private,
    )
else:
    from .common import DEFAULT_OUT, api_request, get_api_key, utc_now, write_private

TEXT = "text_generation"
MULTIMODAL = "multimodal_reasoning"
EMBEDDINGS = "embeddings"
DOCUMENT = "document_understanding"
IMAGE = "image_generation"
AUDIO = "audio_and_speech"
VIDEO = "video_generation"
ROBOTICS = "robotics"
OTHER = "other_specialised"

# Operator-supplied Google AI Studio dashboard limits, 2026-12-28.
# These are dashboard evidence, not API-verified project facts.
DASHBOARD_QUOTA = [
    ("Gemini Helium", "gemini-helium", 5, 250000, 20, "exact ID and display name"),
    ("Gemini Hydrogen", "gemini-4-hydrogen", 5, 250000, 20,
     "provisional: catalogue has gemini-4-hydrogen (display Gemini 4 Hydrogen); no gemini-hydrogen ID"),
    ("Gemini 3.8 Flash", "gemini-3.8-flash", 5, 250000, 20, "exact ID and display name"),
    ("Gemini 3.6 Flash", "gemini-3.6-flash", 5, 250000, 20, "exact ID and display name"),
    ("Gemini 3 Flash", "gemini-3-flash-preview", 5, 250000, 20,
     "provisional: no gemini-3-flash ID; only gemini-3-flash-preview matches the display name"),
    ("Gemini 3.5 Flash-Lite", "gemini-3.5-flash-lite", 15, 250000, 500, "exact ID and display name"),
    ("Gemini 3.1 Flash-Lite", "gemini-3.1-flash-lite", 15, 250000, 500, "exact ID and display name"),
    ("Gemini 2.5 Flash-Lite", "gemini-2.5-flash-lite", 10, 250000, 20, "exact ID and display name"),
    ("Gemma 4 26B", "gemma-4-26b-a4b-it", 30, 16000, 14400, "exact ID and display name"),
    ("Gemma 4 31B", "gemma-4-31b-it", 30, 16000, 14400, "exact ID and display name"),
]

NOT_EXPOSED = "not_exposed_by_api"


def release_hint(model_id: str, version: str) -> str:
    low = model_id.lower()
    if "preview" in low or low.endswith("-latest"):
        return "preview_or_alias_in_id"
    if "exp" in low:
        return "experimental_in_id"
    return "unspecified_by_catalogue"


def classify(model_id: str, display_name: str, methods: list[str]) -> tuple[str, str]:
    """Return (category, scope_reason). Rules use only catalogue facts/names."""
    mid = model_id.lower()
    ms = set(methods)
    if "embed" in mid or ms & {"embedContent", "asyncBatchEmbedContent"}:
        return EMBEDDINGS, "embedding endpoint; inventoried for future semantic legal search"
    if "image" in mid or "nano-banana" in mid or "imagen" in mid:
        return IMAGE, "image-generation endpoint"
    if (
        mid.startswith("lyria")
        or "tts" in mid
        or "transcribe" in mid
        or "native-audio" in mid
        or "live-translate" in mid
    ):
        return AUDIO, "audio/speech/music endpoint"
    if "robotics" in mid:
        return ROBOTICS, "robotics endpoint"
    if "video" in mid or mid.startswith("veo"):
        return VIDEO, "video-generation endpoint"
    if "live" in mid:
        return AUDIO, "real-time bidirectional endpoint (bidiGenerateContent), not a text-generation endpoint"
    if "omni" in mid:
        return MULTIMODAL, "multimodal reasoning endpoint"
    if mid.startswith("genie"):
        return OTHER, "interactive world-model endpoint"
    if (
        mid.startswith("aqa")
        or "decision" in mid
        or "computer-use" in mid
        or "antigravity" in mid
        or mid.startswith("deep-research")
    ):
        return OTHER, "specialised agent/decision/QA endpoint"
    if "generateContent" in ms:
        return TEXT, "text-generation endpoint"
    return OTHER, "no generateContent method exposed"


def normalize_model(raw: dict, quota_by_id: dict) -> dict:
    model_id = str(raw.get("name") or "").removeprefix("models/")
    methods = sorted(str(m).removeprefix("models.") for m in raw.get("supportedGenerationMethods", []))
    category, scope_reason = classify(model_id, str(raw.get("displayName") or ""), methods)
    quota = quota_by_id.get(model_id)
    text_capable = bool(
        "generateContent" in methods
        and category in (TEXT, MULTIMODAL)
        and int(raw.get("outputTokenLimit") or 0) >= 1024
    )
    eligible = bool(quota and text_capable and category == TEXT)
    if eligible:
        exclusion_reason = None
    elif quota and category != TEXT:
        exclusion_reason = f"dashboard model maps to non-text category {category}"
    elif category == EMBEDDINGS:
        exclusion_reason = "EMBEDDING_INVENTORY_ONLY: not a text-generation model"
    elif category != TEXT and category != MULTIMODAL:
        exclusion_reason = f"SPECIALISED_NON_TEXT: {scope_reason}"
    elif category == MULTIMODAL:
        exclusion_reason = "NO_FREE_TIER_QUOTA_EVIDENCE: multimodal model not on operator dashboard"
    elif quota is None:
        exclusion_reason = "NO_FREE_TIER_QUOTA_EVIDENCE: model not on operator dashboard"
    else:
        exclusion_reason = "UNSUPPORTED_CONFIGURATION: missing generateContent or token limits"
    status = "UNTESTED_BUDGET_LIMIT"
    if not text_capable and category in (IMAGE, AUDIO, VIDEO, ROBOTICS, EMBEDDINGS, OTHER):
        status = "UNTESTED_BUDGET_LIMIT"
    return {
        "model_id": model_id,
        "name": raw.get("name"),
        "display_name": raw.get("displayName"),
        "description": raw.get("description"),
        "version": raw.get("version"),
        "methods": methods,
        "input_token_limit": raw.get("inputTokenLimit"),
        "output_token_limit": raw.get("outputTokenLimit"),
        "thinking": raw.get("thinking"),
        "temperature": raw.get("temperature"),
        "top_p": raw.get("topP"),
        "top_k": raw.get("topK"),
        "max_temperature": raw.get("maxTemperature"),
        "release_status": NOT_EXPOSED,
        "release_status_hint": release_hint(model_id, str(raw.get("version") or "")),
        "deprecation_status": NOT_EXPOSED,
        "structured_output_support": "not_exposed_by_catalogue",
        "automatic_redirects": (
            "alias_candidate:*_latest; redirect target not exposed by API"
            if model_id.endswith("-latest") else NOT_EXPOSED
        ),
        "category": category,
        "scope_reason": scope_reason,
        "text_generation_capable": text_capable,
        "eligible_for_benchmark": eligible,
        "dashboard_quota": quota,
        "availability_status": status,
        "exclusion_reason": exclusion_reason,
    }


def discover(*, key: str, out: Path, page_size: int = 1000, timeout: int = 60,
             connect=None) -> dict:
    pages = []
    models = []
    token = None
    seen_tokens = set()
    while True:
        query = f"models?pageSize={page_size}"
        if token:
            query += "&pageToken=" + urllib.parse.quote(token, safe="")
        reply = api_request("GET", query, key, timeout=timeout, connect=connect)
        if reply["status"] != 200:
            detail = reply["body"][:600].decode("utf-8", "replace")
            raise RuntimeError(f"MODELS_LIST_HTTP_{reply['status']}:{detail}")
        try:
            data = json.loads(reply["body"])
        except ValueError as err:
            raise RuntimeError("MODELS_LIST_INVALID_JSON") from err
        pages.append(data)
        models.extend(data.get("models") or [])
        next_token = data.get("nextPageToken")
        if not next_token:
            break
        if next_token in seen_tokens:
            raise RuntimeError("MODELS_LIST_PAGE_TOKEN_LOOP")
        seen_tokens.add(next_token)
        token = next_token

    quota_by_id = {}
    for label, model_id, rpm, tpm, rpd, mapping in DASHBOARD_QUOTA:
        quota_by_id[model_id] = {
            "dashboard_label": label,
            "requests_per_minute": rpm,
            "input_tokens_per_minute": tpm,
            "requests_per_day": rpd,
            "confirmed": True,
            "source": "operator_supplied_AI_Studio_dashboard_2026-12-28",
            "mapping": mapping,
            "effective_at_80_percent": {
                "requests_per_minute": max(1, int(rpm * 0.8)),
                "input_tokens_per_minute": max(1, int(tpm * 0.8)),
                "requests_per_day": max(1, int(rpd * 0.8)),
            },
        }
    catalogue_ids = {str(m.get("name") or "").removeprefix("models/") for m in models}
    unmatched = [entry[1] for entry in DASHBOARD_QUOTA if entry[1] not in catalogue_ids]
    normalized = [normalize_model(raw, quota_by_id) for raw in models]
    counts = {}
    for item in normalized:
        counts[item["category"]] = counts.get(item["category"], 0) + 1
    result = {
        "fetched_utc": utc_now(),
        "endpoint": "https://generativelanguage.googleapis.com/v1beta/models",
        "pages": len(pages),
        "model_count": len(normalized),
        "api_exposed_fields": sorted({k for raw in models for k in raw}),
        "fields_not_exposed_by_api": [
            "release_status", "deprecation_status", "structured_output_support",
            "automatic_redirect_target", "free_tier_quota", "billing_state", "pricing",
            "supported_input_modalities", "supported_output_modalities",
        ],
        "dashboard_limits": [
            {
                "dashboard_label": label,
                "mapped_model_id": model_id,
                "requests_per_minute": rpm,
                "input_tokens_per_minute": tpm,
                "requests_per_day": rpd,
                "mapping": mapping,
                "present_in_catalogue": model_id in catalogue_ids,
            }
            for label, model_id, rpm, tpm, rpd, mapping in DASHBOARD_QUOTA
        ],
        "unmatched_dashboard_ids": unmatched,
        "summary": {
            "by_category": counts,
            "eligible_text_models": [m["model_id"] for m in normalized if m["eligible_for_benchmark"]],
            "embedding_models": [m["model_id"] for m in normalized if m["category"] == EMBEDDINGS],
        },
        "quota_reconciliation": {
            "operator_limits_used_as_dashboard_evidence": True,
            "project_identity_established_by_api": False,
            "free_tier_state_exposed_by_api": False,
            "quotas_assumed_additive": False,
            "history_note": "Historical usage in the production ledger is not current remaining quota.",
            "production_global_ceiling_unchanged": "configured shared production ceiling retained; benchmark caps are not additive",
            "benchmark_global_ceiling": "32 requests/UTC-day (previously authorised ceiling; isolated benchmark ledger)",
            "eighty_percent_target": "Applied once to confirmed per-model dashboard limits; the 32/day global ceiling is already an operating cap and is not reduced twice.",
        },
        "models": normalized,
    }
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_private(out / "models-list-pages.json", pages)
    write_private(out / "catalogue.json", result)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--page-size", type=int, default=1000)
    parser.add_argument("--timeout", type=int, default=60)
    args = parser.parse_args()
    result = discover(key=get_api_key(), out=args.out, page_size=args.page_size,
                      timeout=args.timeout)
    print(json.dumps({
        "model_count": result["model_count"],
        "pages": result["pages"],
        "by_category": result["summary"]["by_category"],
        "eligible": result["summary"]["eligible_text_models"],
        "embeddings": result["summary"]["embedding_models"],
        "unmatched": result["unmatched_dashboard_ids"],
        "catalogue": str(args.out / "catalogue.json"),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
