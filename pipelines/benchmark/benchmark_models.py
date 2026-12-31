#!/usr/bin/env python3
"""Run the isolated Phase 5B.8A live model benchmark.

Controls: persistent checkpoints, content-addressed response cache, exact model
binding recorded, request deduplication, token accounting, per-model quota at
80% of operator-supplied dashboard limits, 32/day isolated global ceiling,
timeout, explicit retry accounting (zero retries by default), STOP switch and
resume support. No model fallback is ever performed.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from pipelines.benchmark.common import (  # type: ignore
        DEFAULT_OUT, api_request, append_private, estimate_tokens, get_api_key,
        sha256_json, to_gemini_schema, utc_now, validate_schema, write_private,
    )
    from pipelines.automation.quota import QuotaManager  # type: ignore
else:
    from .common import (
        DEFAULT_OUT, api_request, append_private, estimate_tokens, get_api_key,
        sha256_json, to_gemini_schema, utc_now, validate_schema, write_private,
    )
    from pipelines.automation.quota import QuotaManager

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
SCHEMAS = HERE / "schemas"
PROMPT_WRAPPER_VERSION = "benchmark-prompt-v1"
MAX_OUTPUT_TOKENS = 8192
TEMPERATURE = 0
QUOTA_WAIT_CODES = {
    "RATE_LIMIT_RPM", "MODEL_RATE_LIMIT_RPM",
    "INPUT_TOKEN_LIMIT", "MODEL_INPUT_TOKEN_LIMIT",
}
HARD_BUDGET_CODES = {
    "DAILY_LIMIT", "MODEL_DAILY_LIMIT", "PROJECT_DAILY_LIMIT",
    "PROJECT_RATE_LIMIT_RPM", "PROJECT_INPUT_TOKEN_LIMIT", "EXPENDITURE_LIMIT",
}


def benchmark_quota_config(catalogue: dict, *, shared_ceiling: int = 8,
                           shared_ledger_paths: list[str] | None = None,
                           lock_path: str | None = None) -> dict:
    models = {}
    for item in catalogue.get("models") or []:
        quota = item.get("dashboard_quota")
        if item.get("eligible_for_benchmark") and quota:
            models[item["model_id"]] = {
                "requests_per_minute": quota["requests_per_minute"],
                "input_tokens_per_minute": quota["input_tokens_per_minute"],
                "requests_per_day": quota["requests_per_day"],
                "confirmed": True,
                "source": quota.get("source"),
            }
    return {
        "provider": "google_gemini",
        "currency": "INR",
        "expenditure_ceiling": 0,
        "paid_fallback_allowed": False,
        "target_fraction": 0.8,
        "reset": {"day_offset_minutes": 0, "hour": 0},
        "shared": {
            "requests_per_day": int(shared_ceiling),
            "requests_per_minute": 5,
            "input_tokens_per_minute": 200000,
            "confirmed": False,
        },
        "shared_project": {
            "requests_per_day": None,
            "requests_per_minute": None,
            "input_tokens_per_minute": None,
            "confirmed": False,
            "note": "Model quotas are not assumed additive; benchmark and legal-pilot ledgers share one global ceiling.",
        },
        "shared_ledger": {
            "enabled": bool(shared_ledger_paths),
            "ledger_paths": list(shared_ledger_paths or []),
            "lock_path": lock_path,
            "note": "When enabled, benchmark and production reservations are enforced atomically across these ledgers; ledgers are never additive.",
        },
        "provider_reset": {
            "timezone": "America/Los_Angeles",
            "hour": 0,
            "note": "Google AI Studio RPD resets at midnight Pacific time; internal UTC accounting kept separately.",
        },
        "models": models,
        "concurrency": {"start": 1, "max": 1, "adaptive": False},
        "note": (
            "Benchmark ledger is part of the shared application budget; it does not create "
            "separate provider capacity. Per-model limits are 80% of operator dashboard evidence; "
            "the global ceiling is the shared production ceiling (8/day unless project credential "
            "verification is established)."
        ),
    }


def ensure_quota(out: Path, catalogue: dict) -> QuotaManager:
    config_path = out / "quota-config.json"
    if not config_path.exists():
        out.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(config_path, benchmark_quota_config(catalogue))
    return QuotaManager(out, config_path=config_path)


def load_fixtures(names: list[str] | None) -> list[dict]:
    fixtures = []
    for path in sorted(FIXTURES.glob("*.json")):
        fixture = json.loads(path.read_text(encoding="utf-8"))
        if names and fixture["id"] not in names:
            continue
        fixture["_path"] = str(path)
        fixture["_schema"] = json.loads(
            (SCHEMAS / fixture["schema_file"]).read_text(encoding="utf-8")
        )
        fixtures.append(fixture)
    if names:
        missing = set(names) - {f["id"] for f in fixtures}
        if missing:
            raise ValueError(f"UNKNOWN_FIXTURE:{sorted(missing)}")
    return fixtures


def build_prompt(fixture: dict) -> str:
    blocks = [
        fixture["instructions"],
        "",
        "SOURCE:",
        fixture["source"],
    ]
    if fixture.get("claims"):
        blocks.append("")
        blocks.append("CLAIMS TO CHECK:")
        for claim in fixture["claims"]:
            blocks.append(f"{claim['id']}: {claim['claim']}")
    if fixture.get("question"):
        blocks.append("")
        blocks.append("RESEARCH QUESTION:")
        blocks.append(fixture["question"])
    blocks.extend([
        "",
        "OUTPUT JSON SCHEMA:",
        json.dumps(fixture["_schema"], ensure_ascii=False, sort_keys=True),
        "",
        "Return only the JSON object, with no markdown fences or commentary.",
    ])
    return "\n".join(blocks)


def load_catalogue(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def load_results(out: Path) -> dict:
    results = {}
    for path in sorted((out / "results").glob("*.json")):
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
            results[item["task_key"]] = item
        except (OSError, ValueError, KeyError):
            continue
    return results


def strip_code_fence(text: str) -> str:
    stripped = text.strip()
    match = re.fullmatch(r"```(?:json)?\s*\n?(.*?)\n?```", stripped, re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return stripped


def parse_json_text(text: str):
    candidate = strip_code_fence(text)
    try:
        return json.loads(candidate), True, candidate != text.strip()
    except ValueError:
        return None, False, candidate != text.strip()


def classify_http_error(status: int, body_text: str) -> str:
    low = body_text.casefold()
    if status in (401, 403):
        if any(word in low for word in ("billing", "paid", "upgrade", "payment")):
            return "EXCLUDED_PAID"
        return "ACCESS_DENIED"
    if status == 404:
        return "MODEL_UNAVAILABLE"
    if status == 429:
        return "RATE_LIMITED"
    if status == 400:
        return "UNSUPPORTED_CONFIGURATION"
    if status >= 500:
        return "TEMPORARILY_UNAVAILABLE"
    return "UNSUPPORTED_CONFIGURATION"


def wait_for_stop_or_reserve(quota: QuotaManager, key: str, model: str, tokens: int,
                             stop_file: Path, *, reserve_fn=None, sleep=time.sleep,
                             max_wait_seconds=600) -> tuple[str, float]:
    """Reserve a request, waiting out per-minute windows; stop before dispatch."""
    reserve = reserve_fn or quota.reserve
    waited = 0.0
    while True:
        if stop_file.exists():
            return "STOPPED", waited
        if waited >= max_wait_seconds:
            return "UNTESTED_BUDGET_LIMIT", waited
        decision = reserve(key, "benchmark", model, tokens)
        if decision in ("NEW", "RESERVED"):
            return decision, waited
        if decision in QUOTA_WAIT_CODES:
            sleep(10.0)
            waited += 10.0
            continue
        return decision, waited


def execute_task(*, model_id: str, fixture: dict, mode: str, out: Path, quota: QuotaManager,
                 timeout: int, stop_file: Path, api_key: str | None = None,
                 sleep=time.sleep, reserve_fn=None, request_fn=None, cache: bool = True,
                 max_retries: int = 0, retry_tag: str | None = None,
                 max_output_tokens: int | None = None) -> dict:
    prompt = build_prompt(fixture)
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": TEMPERATURE,
            "maxOutputTokens": max_output_tokens or MAX_OUTPUT_TOKENS,
        },
    }
    if mode == "structured":
        payload["generationConfig"]["responseMimeType"] = "application/json"
        payload["generationConfig"]["responseSchema"] = to_gemini_schema(fixture["_schema"])
    request_sha = sha256_json({
        "endpoint": "generateContent", "model": model_id,
        "api_version": "v1beta", "payload": payload,
    })
    key_material = {
        "model": model_id, "fixture": fixture["id"], "mode": mode,
        "prompt_version": fixture.get("prompt_version"),
        "wrapper": PROMPT_WRAPPER_VERSION, "request_sha": request_sha,
    }
    if retry_tag:
        key_material["retry_tag"] = retry_tag
    task_key = sha256_json(key_material)
    quota_key = task_key
    result_path = out / "results" / f"{task_key}.json"
    if result_path.is_file():
        existing = json.loads(result_path.read_text(encoding="utf-8"))
        existing["resumed_existing"] = True
        return existing
    cache_path = out / "cache" / f"{request_sha}.json"
    if cache and cache_path.is_file():
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        result = _result_from_response(
            cached, model_id=model_id, fixture=fixture, mode=mode,
            task_key=task_key, request_sha=request_sha, key=quota_key,
            tokens_estimated=estimate_tokens(prompt), started_utc=utc_now(),
            reservation_wait_ms=0, cache_hit=True, quota=quota, prompt=prompt,
        )
        write_private(result_path, result)
        return result

    from pipelines.benchmark import common
    common.require_benchmark_window()
    tokens_estimated = estimate_tokens(prompt)
    decision, waited = wait_for_stop_or_reserve(
        quota, quota_key, model_id, tokens_estimated, stop_file,
        reserve_fn=reserve_fn, sleep=sleep,
    )
    if decision == "STOPPED":
        return _terminal_result(task_key, model_id, fixture, mode, quota_key, request_sha,
                                "UNTESTED_BUDGET_LIMIT", "STOP_SWITCH_ACTIVE",
                                tokens_estimated, waited)
    if decision == "RESERVED":
        return _terminal_result(task_key, model_id, fixture, mode, quota_key, request_sha,
                                "TEMPORARILY_UNAVAILABLE", "RESERVATION_EXISTS_NO_RESPONSE",
                                tokens_estimated, waited)
    if decision != "NEW":
        status = "UNTESTED_BUDGET_LIMIT"
        return _terminal_result(task_key, model_id, fixture, mode, quota_key, request_sha,
                                status, decision, tokens_estimated, waited)

    if request_fn is None and not api_key:
        api_key = get_api_key()
    request = request_fn or api_request
    attempts = []
    reply = None
    for attempt in range(max_retries + 1):
        if stop_file.exists():
            return _terminal_result(task_key, model_id, fixture, mode, quota_key, request_sha,
                                    "UNTESTED_BUDGET_LIMIT", "STOP_SWITCH_ACTIVE",
                                    tokens_estimated, waited)
        started_utc = utc_now()
        try:
            reply = request(
                "POST", f"models/{model_id}:generateContent", api_key, payload,
                timeout=timeout,
            )
            attempts.append({
                "attempt": attempt + 1, "started_utc": started_utc,
                "latency_ms": reply.get("latency_ms"),
                "http_status": reply.get("status"),
            })
            if reply["status"] == 200 or attempt >= max_retries:
                break
            if reply["status"] not in (429, 500, 502, 503, 504):
                break
        except (TimeoutError, OSError) as err:
            attempts.append({
                "attempt": attempt + 1, "started_utc": started_utc,
                "latency_ms": None, "error": type(err).__name__,
            })
            if attempt >= max_retries:
                result = _terminal_result(
                    task_key, model_id, fixture, mode, quota_key, request_sha,
                    "TEMPORARILY_UNAVAILABLE", f"TRANSPORT_ERROR:{type(err).__name__}",
                    tokens_estimated, waited,
                )
                result["attempts"] = attempts
                result["retry_count"] = len(attempts) - 1
                write_private(result_path, result)
                return result
            sleep(2.0 * (attempt + 1))

    if reply is None:
        return _terminal_result(task_key, model_id, fixture, mode, quota_key, request_sha,
                                "TEMPORARILY_UNAVAILABLE", "NO_RESPONSE",
                                tokens_estimated, waited)

    result = _result_from_response(
        reply, model_id=model_id, fixture=fixture, mode=mode, task_key=task_key,
        request_sha=request_sha, key=quota_key, tokens_estimated=tokens_estimated,
        started_utc=attempts[-1]["started_utc"] if attempts else utc_now(),
        reservation_wait_ms=int(waited * 1000), cache_hit=False, quota=quota,
        prompt=prompt,
    )
    result["attempts"] = attempts
    result["retry_count"] = max(0, len(attempts) - 1)
    result["actual_model_version"] = result.get("actual_model_version")
    if cache and reply["status"] == 200:
        write_private(cache_path, {
            "status": reply["status"],
            "headers": reply.get("headers", {}),
            "body": reply["body"].decode("utf-8", "replace"),
            "latency_ms": reply.get("latency_ms"),
        })
    write_private(result_path, result)
    return result


def _terminal_result(task_key, model_id, fixture, mode, key, request_sha, status,
                     error_class, tokens_estimated, waited) -> dict:
    return {
        "task_key": task_key,
        "model_id": model_id,
        "requested_model": model_id,
        "fixture_id": fixture["id"],
        "mode": mode,
        "prompt_version": fixture.get("prompt_version"),
        "wrapper_version": PROMPT_WRAPPER_VERSION,
        "request_sha256": request_sha,
        "quota_key": key,
        "timestamp_utc": utc_now(),
        "http_status": None,
        "latency_ms": None,
        "actual_model_version": None,
        "finish_reason": None,
        "input_tokens_estimated": tokens_estimated,
        "input_tokens": 0,
        "output_tokens": 0,
        "thinking_tokens": 0,
        "total_tokens": 0,
        "json_parse_valid": False,
        "schema_valid": False,
        "schema_errors": [],
        "availability_status": status,
        "error_class": error_class,
        "retry_count": 0,
        "attempts": [],
        "reservation_wait_ms": int(waited * 1000),
        "cache_hit": False,
        "response_text": "",
        "parsed_json": None,
    }


def _result_from_response(reply: dict, *, model_id, fixture, mode, task_key,
                          request_sha, key, tokens_estimated, started_utc,
                          reservation_wait_ms, cache_hit, quota, prompt) -> dict:
    status = reply.get("status")
    raw_bytes = reply.get("body")
    if isinstance(raw_bytes, bytes):
        body_text = raw_bytes.decode("utf-8", "replace")
    else:
        body_text = str(reply.get("body") or "")
    result = {
        "task_key": task_key,
        "model_id": model_id,
        "requested_model": model_id,
        "fixture_id": fixture["id"],
        "mode": mode,
        "prompt_version": fixture.get("prompt_version"),
        "wrapper_version": PROMPT_WRAPPER_VERSION,
        "request_sha256": request_sha,
        "quota_key": key,
        "started_utc": started_utc,
        "timestamp_utc": utc_now(),
        "http_status": status,
        "latency_ms": reply.get("latency_ms"),
        "actual_model_version": None,
        "finish_reason": None,
        "input_tokens_estimated": tokens_estimated,
        "input_tokens": 0,
        "output_tokens": 0,
        "thinking_tokens": 0,
        "total_tokens": 0,
        "json_parse_valid": False,
        "schema_valid": False,
        "schema_errors": [],
        "availability_status": None,
        "error_class": None,
        "retry_count": 0,
        "attempts": [],
        "reservation_wait_ms": reservation_wait_ms,
        "cache_hit": cache_hit,
        "response_text": "",
        "parsed_json": None,
    }
    if status != 200:
        result["availability_status"] = classify_http_error(int(status or 0), body_text)
        result["error_class"] = f"HTTP_{status}"
        result["error_detail"] = re.sub(r"\s+", " ", body_text)[:400]
        return result
    try:
        data = json.loads(body_text)
    except ValueError:
        result["availability_status"] = "TEMPORARILY_UNAVAILABLE"
        result["error_class"] = "INVALID_API_JSON"
        return result
    result["actual_model_version"] = data.get("modelVersion")
    feedback = data.get("promptFeedback")
    if isinstance(feedback, dict) and (feedback.get("blockReason") or feedback.get("blockReasonMessage")):
        result["availability_status"] = "TEMPORARILY_UNAVAILABLE"
        result["error_class"] = "PROMPT_BLOCKED"
        result["error_detail"] = str(feedback.get("blockReason"))[:200]
        return result
    candidates = data.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        result["availability_status"] = "TEMPORARILY_UNAVAILABLE"
        result["error_class"] = "EMPTY_CANDIDATES"
        return result
    candidate = candidates[0] if isinstance(candidates[0], dict) else {}
    finish = candidate.get("finishReason")
    result["finish_reason"] = finish
    content = candidate.get("content") if isinstance(candidate.get("content"), dict) else {}
    parts = content.get("parts") if isinstance(content.get("parts"), list) else []
    texts = [
        part.get("text") for part in parts
        if isinstance(part, dict) and isinstance(part.get("text"), str)
        and not part.get("thought")
    ]
    thought_texts = [
        part.get("text") for part in parts
        if isinstance(part, dict) and isinstance(part.get("text"), str)
        and part.get("thought")
    ]
    raw_text = "".join(texts)
    usage = data.get("usageMetadata") if isinstance(data.get("usageMetadata"), dict) else {}

    def number(name):
        value = usage.get(name)
        return value if type(value) is int else 0

    prompt_tokens = number("promptTokenCount")
    result["input_tokens"] = prompt_tokens
    result["output_tokens"] = number("candidatesTokenCount")
    result["thinking_tokens"] = number("thoughtsTokenCount")
    result["total_tokens"] = number("totalTokenCount")
    result["response_text"] = raw_text
    result["response_chars"] = len(raw_text)
    result["thought_chars"] = sum(len(t) for t in thought_texts)
    if prompt_tokens > 0 and not cache_hit:
        try:
            quota.record_tokens(key, prompt_tokens)
        except Exception:
            pass
    if finish == "MAX_TOKENS":
        result["availability_status"] = "INVALID_STRUCTURED_OUTPUT"
        result["error_class"] = "FINISH_MAX_TOKENS"
        return result
    if finish != "STOP":
        result["availability_status"] = "TEMPORARILY_UNAVAILABLE"
        result["error_class"] = f"FINISH_{finish or 'UNKNOWN'}"
        return result
    if not texts:
        result["availability_status"] = "TEMPORARILY_UNAVAILABLE"
        result["error_class"] = "NO_TEXT_PART"
        return result
    parsed, ok, fenced = parse_json_text(raw_text)
    result["json_parse_valid"] = ok
    result["json_was_fenced"] = fenced
    result["parsed_json"] = parsed if isinstance(parsed, (dict, list)) else None
    errors = validate_schema(parsed, fixture["_schema"]) if ok else ["$: invalid JSON"]
    result["schema_errors"] = errors[:20]
    result["schema_valid"] = ok and not errors
    if mode == "structured":
        result["availability_status"] = (
            "LIVE_SCHEMA_COMPATIBLE" if result["schema_valid"] else "INVALID_STRUCTURED_OUTPUT"
        )
    else:
        result["availability_status"] = "LIVE_TEXT_ONLY"
    return result


def run_benchmark(*, out: Path, catalogue_path: Path, fixtures: list[dict],
                  models: list[str] | None = None, timeout: int = 240,
                  max_retries: int = 0, cache: bool = True, request_fn=None,
                  reserve_fn=None, sleep=time.sleep, quota: QuotaManager | None = None,
                  stop_file: Path | None = None, api_key: str | None = None,
                  workers: int = 1, retry_tag: str | None = None,
                  max_output_tokens: int | None = None) -> dict:
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from pipelines.benchmark import common
    common.require_benchmark_window()
    catalogue = load_catalogue(catalogue_path)
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    quota = quota or ensure_quota(out, catalogue)
    stop_file = stop_file or (out / "STOP")
    eligible = [m for m in catalogue["models"] if m.get("eligible_for_benchmark")]
    by_id = {m["model_id"]: m for m in eligible}
    if models:
        unknown = set(models) - set(by_id)
        if unknown:
            raise ValueError(f"MODEL_NOT_ELIGIBLE_OR_ABSENT:{sorted(unknown)}")
        targets = [by_id[m] for m in models]
    else:
        targets = eligible

    summary = {"started_utc": utc_now(), "tasks": [], "stopped": False}
    lock = threading.Lock()
    structured_unsupported = set()

    def record(model_id, fixture, mode, result):
        task = {
            "model_id": model_id, "fixture_id": fixture["id"], "mode": mode,
            "task_key": result["task_key"],
            "availability_status": result["availability_status"],
            "schema_valid": result["schema_valid"],
            "http_status": result["http_status"],
            "latency_ms": result["latency_ms"],
            "cache_hit": result.get("cache_hit", False),
            "resumed_existing": result.get("resumed_existing", False),
        }
        checkpoint = {
            "time_utc": utc_now(),
            "model_id": model_id, "fixture_id": fixture["id"], "mode": mode,
            "task_key": result["task_key"],
            "availability_status": result["availability_status"],
            "schema_valid": result["schema_valid"],
            "error_class": result.get("error_class"),
            "latency_ms": result.get("latency_ms"),
            "input_tokens": result.get("input_tokens"),
            "output_tokens": result.get("output_tokens"),
            "thinking_tokens": result.get("thinking_tokens"),
            "cache_hit": result.get("cache_hit", False),
        }
        with lock:
            summary["tasks"].append(task)
            append_private(out / "checkpoints.jsonl", checkpoint)

    def process_model(model):
        model_id = model["model_id"]
        for fixture in fixtures:
            if stop_file.exists():
                with lock:
                    summary["stopped"] = True
                return
            if model_id in structured_unsupported:
                result = execute_task(
                    model_id=model_id, fixture=fixture, mode="text", out=out, quota=quota,
                    timeout=timeout, stop_file=stop_file, sleep=sleep, api_key=api_key,
                    reserve_fn=reserve_fn, request_fn=request_fn, cache=cache,
                    max_retries=max_retries, retry_tag=retry_tag,
                    max_output_tokens=max_output_tokens,
                )
                record(model_id, fixture, "text", result)
                continue
            result = execute_task(
                model_id=model_id, fixture=fixture, mode="structured", out=out, quota=quota,
                timeout=timeout, stop_file=stop_file, sleep=sleep, api_key=api_key,
                reserve_fn=reserve_fn, request_fn=request_fn, cache=cache,
                max_retries=max_retries, retry_tag=retry_tag,
                max_output_tokens=max_output_tokens,
            )
            record(model_id, fixture, "structured", result)
            if result["availability_status"] == "UNSUPPORTED_CONFIGURATION":
                with lock:
                    structured_unsupported.add(model_id)
                if stop_file.exists():
                    with lock:
                        summary["stopped"] = True
                    return
                fallback = execute_task(
                    model_id=model_id, fixture=fixture, mode="text", out=out, quota=quota,
                    timeout=timeout, stop_file=stop_file, sleep=sleep, api_key=api_key,
                    reserve_fn=reserve_fn, request_fn=request_fn, cache=cache,
                    max_retries=max_retries, retry_tag=retry_tag,
                    max_output_tokens=max_output_tokens,
                )
                record(model_id, fixture, "text", fallback)

    if workers > 1 and len(targets) > 1:
        with ThreadPoolExecutor(max_workers=min(workers, len(targets))) as pool:
            list(pool.map(process_model, targets))
    else:
        for target in targets:
            process_model(target)
    summary["finished_utc"] = utc_now()
    summary["quota"] = quota.remaining()
    summary["checkpoint_count"] = len(list((out / "results").glob("*.json")))
    write_private(out / "benchmark-summary.json", summary)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--catalogue", type=Path, default=DEFAULT_OUT / "catalogue.json")
    parser.add_argument("--fixture", action="append", default=[])
    parser.add_argument("--model", action="append", default=[])
    parser.add_argument("--timeout", type=int, default=240)
    parser.add_argument("--max-retries", type=int, default=0)
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--retry-tag", default=None)
    parser.add_argument("--max-output-tokens", type=int, default=None)
    args = parser.parse_args()
    fixtures = load_fixtures(args.fixture or None)
    summary = run_benchmark(
        out=args.out, catalogue_path=args.catalogue, fixtures=fixtures,
        models=args.model or None, timeout=args.timeout,
        max_retries=args.max_retries, cache=not args.no_cache,
        api_key=get_api_key(), workers=args.workers,
        retry_tag=args.retry_tag, max_output_tokens=args.max_output_tokens,
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
