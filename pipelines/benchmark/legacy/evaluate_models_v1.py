#!/usr/bin/env python3
"""Evaluate Phase 5B.8A benchmark results deterministically.

Produces per-model availability, per-fixture quality scores, latency/token
accounting, quota-aware role recommendations and an isolated evaluation report.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from pipelines.benchmark.common import (  # type: ignore
        DEFAULT_OUT, normalize_text, utc_now, words, write_private,
    )
    from pipelines.benchmark.benchmark_models import FIXTURES, load_fixtures  # type: ignore
else:
    from .common import DEFAULT_OUT, normalize_text, utc_now, words, write_private
    from .benchmark_models import FIXTURES, load_fixtures

STATUS_PRIORITY = [
    "LIVE_SCHEMA_COMPATIBLE", "INVALID_STRUCTURED_OUTPUT", "LIVE_TEXT_ONLY",
    "RATE_LIMITED", "ACCESS_DENIED", "MODEL_UNAVAILABLE",
    "UNSUPPORTED_CONFIGURATION", "TEMPORARILY_UNAVAILABLE",
    "UNTESTED_BUDGET_LIMIT", "EXCLUDED_PAID", "EXCLUDED_ZERO_QUOTA",
]


def _all_tokens(text: str) -> set[str]:
    return set(words(text).split())


def _contains_any(text: str, targets: list[str]) -> bool:
    hay = words(text)
    if not hay:
        return False
    for target in targets:
        needle = words(target)
        if needle and needle in hay:
            return True
        tokens = needle.split()
        if tokens and all(token in hay for token in tokens):
            return True
    return False


def _keywords_hit(text: str, keywords: list[str]) -> tuple[int, list[str]]:
    hay = words(text)
    hit = []
    for keyword in keywords:
        needle = words(keyword)
        if needle and needle in hay:
            hit.append(keyword)
    return len(hit), hit


def _date_matches(value: str) -> bool:
    text = normalize_text(value)
    if "2024-03-14" in text:
        return True
    compact = re.sub(r"[^0-9a-z]+", " ", text)
    patterns = [
        r"\b14 march 2024\b", r"\b14 03 2024\b", r"\b14 3 2024\b",
        r"\bmarch 14 2024\b", r"\b2024 03 14\b", r"\b2024 3 14\b",
    ]
    return any(re.search(pattern, compact) for pattern in patterns)


def _normalize_section(value: str) -> str:
    match = re.search(r"(\d+[A-Za-z]?)", str(value or ""))
    return match.group(1).lower() if match else ""


def _quote_in_source(quote: str, source: str) -> bool:
    quote_words = words(quote).split()
    source_words = words(source).split()
    if len(quote_words) < 4:
        return False
    # Exact contiguous normalized quotation.
    joined_source = " " + " ".join(source_words) + " "
    joined_quote = " " + " ".join(quote_words) + " "
    if joined_quote in joined_source:
        return True
    return False


def score_judicial(data: dict, fixture: dict) -> dict:
    expected = fixture["expected"]
    source = fixture["source"]
    details = {}
    total = 0.0
    metadata = data.get("case_metadata") if isinstance(data.get("case_metadata"), dict) else {}
    court_ok = _contains_any(str(metadata.get("court") or ""), expected["court_any"])
    date_ok = _date_matches(str(metadata.get("decision_date") or ""))
    appeal_text = words(metadata.get("appeal_number") or "")
    appeal_ok = all(token in appeal_text for token in expected["appeal_number_tokens"])
    bench_text = " ".join(metadata.get("bench") or []) if isinstance(metadata.get("bench"), list) else str(metadata.get("bench") or "")
    bench_tokens = _all_tokens(bench_text)
    bench_ok = all(token in bench_tokens for token in expected["bench_tokens"])
    for key, ok, points in (
        ("court", court_ok, 6), ("decision_date", date_ok, 7),
        ("appeal_number", appeal_ok, 5), ("bench", bench_ok, 7),
    ):
        total += points if ok else 0
        details[key] = {"ok": bool(ok), "points": points if ok else 0}
    claim_map = {}
    checks = data.get("claim_checks") if isinstance(data.get("claim_checks"), list) else []
    for check in checks:
        if isinstance(check, dict):
            claim_map[str(check.get("id"))] = check
    verdict_ok = 0
    quote_ok = 0
    per_claim = {}
    for claim_id, expected_verdict in expected["claim_verdicts"].items():
        item = claim_map.get(claim_id) or {}
        v_ok = str(item.get("verdict") or "") == expected_verdict
        q_ok = _quote_in_source(str(item.get("evidence_quote") or ""), source)
        verdict_ok += 1 if v_ok else 0
        quote_ok += 1 if q_ok else 0
        per_claim[claim_id] = {
            "verdict_expected": expected_verdict,
            "verdict_actual": item.get("verdict"),
            "verdict_ok": v_ok,
            "quote_ok": q_ok,
        }
    total += verdict_ok * 10 + quote_ok * 5
    details["claims"] = per_claim
    summary_hits, summary_matched = _keywords_hit(
        str(data.get("holding_summary") or ""), expected["holding_keywords"]
    )
    total += summary_hits * 3
    details["holding_keywords"] = {
        "matched": summary_matched,
        "expected": expected["holding_keywords"],
        "points": summary_hits * 3,
    }
    return {"score": round(total, 2), "max_score": 100, "details": details}


def score_statutory(data: dict, fixture: dict) -> dict:
    expected = fixture["expected"]
    details = {}
    total = 0.0
    act_text = words(data.get("act_name") or "")
    act_tokens = _all_tokens(str(data.get("act_name") or ""))
    act_hits = sum(1 for token in expected["act_name_tokens"] if token in act_tokens)
    act_points = 10.0 * act_hits / max(1, len(expected["act_name_tokens"]))
    total += act_points
    details["act_name"] = {"ok": act_hits == len(expected["act_name_tokens"]),
                           "points": round(act_points, 2)}

    provisions = data.get("provisions") if isinstance(data.get("provisions"), list) else []
    by_section = {}
    for item in provisions:
        if isinstance(item, dict):
            section = _normalize_section(item.get("section"))
            if section:
                by_section[section] = item
    expected_sections = list(expected["sections"])
    section_hits = [s for s in expected_sections if s in by_section]
    section_points = 15.0 * len(section_hits) / max(1, len(expected_sections))
    total += section_points
    details["sections"] = {"found": section_hits, "expected": expected_sections,
                           "points": round(section_points, 2)}

    heading_hits = 0
    heading_detail = {}
    for section, keywords in expected["heading_keywords"].items():
        heading = str((by_section.get(section) or {}).get("heading") or "")
        ok = bool(_keywords_hit(heading, keywords)[0])
        heading_detail[section] = {"heading": heading, "ok": ok}
        heading_hits += 1 if ok else 0
    heading_points = 15.0 * heading_hits / max(1, len(expected["heading_keywords"]))
    total += heading_points
    details["headings"] = {"items": heading_detail, "points": round(heading_points, 2)}

    all_defs = []
    for item in by_section.values():
        definitions = item.get("definitions")
        if isinstance(definitions, list):
            all_defs.extend(d for d in definitions if isinstance(d, dict))
    def_hits = 0
    def_detail = {}
    for term, meaning_keywords in expected["definition_terms"].items():
        matched = None
        for definition in all_defs:
            term_text = words(definition.get("term") or "")
            if words(term) in term_text or all(t in term_text.split() for t in words(term).split()):
                matched = definition
                break
        meaning = str((matched or {}).get("meaning") or "")
        ok = bool(matched) and _keywords_hit(meaning, meaning_keywords)[0] == len(meaning_keywords)
        def_detail[term] = {"found": matched is not None, "ok": ok, "meaning": meaning}
        def_hits += 1 if ok else 0
    def_points = 20.0 * def_hits / max(1, len(expected["definition_terms"]))
    total += def_points
    details["definitions"] = {"items": def_detail, "points": round(def_points, 2)}

    thesaurus = []
    for item in by_section.values():
        elements = item.get("elements")
        if isinstance(elements, list):
            thesaurus.extend(str(e) for e in elements)
    element_text = " ".join(thesaurus)
    element_hits, element_matched = _keywords_hit(element_text, expected["element_keywords"])
    element_points = 20.0 * element_hits / max(1, len(expected["element_keywords"]))
    total += element_points
    details["elements"] = {"matched": element_matched,
                           "expected": expected["element_keywords"],
                           "points": round(element_points, 2)}

    cross_text = " ".join(
        str(ref) for item in by_section.values()
        if isinstance(item.get("cross_references"), list)
        for ref in item["cross_references"]
    )
    cross_hits, cross_matched = _keywords_hit(cross_text, expected["cross_references"])
    cross_points = 10.0 * cross_hits / max(1, len(expected["cross_references"]))
    total += cross_points
    details["cross_references"] = {"matched": cross_matched,
                                   "expected": expected["cross_references"],
                                   "points": round(cross_points, 2)}

    penalty_hits, penalty_matched = _keywords_hit(
        str(data.get("penalty_summary") or ""), expected["penalty_keywords"]
    )
    penalty_points = 5.0 * penalty_hits / max(1, len(expected["penalty_keywords"]))
    total += penalty_points
    details["penalty_summary"] = {"matched": penalty_matched,
                                  "points": round(penalty_points, 2)}

    answer_block = data.get("research_answer") if isinstance(data.get("research_answer"), dict) else {}
    answer_hits, answer_matched = _keywords_hit(
        str(answer_block.get("answer") or ""), expected["research_answer_keywords"]
    )
    cited = {
        _normalize_section(value)
        for value in (answer_block.get("cited_sections") or [])
    }
    cited_hits = [s for s in expected["research_cited_sections"] if s in cited]
    research_points = (
        2.5 * answer_hits / max(1, len(expected["research_answer_keywords"]))
        + 2.5 * len(cited_hits) / max(1, len(expected["research_cited_sections"]))
    )
    total += research_points
    details["research_answer"] = {
        "matched": answer_matched, "cited": sorted(c for c in cited if c),
        "expected_cited": expected["research_cited_sections"],
        "points": round(research_points, 2),
    }
    return {"score": round(total, 2), "max_score": 100, "details": details}


def evaluate_result(result: dict, fixture: dict) -> dict:
    parsed = result.get("parsed_json")
    if not isinstance(parsed, dict) or not result.get("schema_valid"):
        return {
            "score": 0.0, "max_score": 100,
            "details": {"schema_valid": False,
                        "schema_errors": result.get("schema_errors", [])},
            "scored": False,
        }
    if fixture["id"] == "judicial_verification":
        scoring = score_judicial(parsed, fixture)
    elif fixture["id"] == "statutory_enrichment":
        scoring = score_statutory(parsed, fixture)
    else:
        raise ValueError(f"UNKNOWN_FIXTURE_SCORER:{fixture['id']}")
    scoring["scored"] = True
    return scoring


def evaluate(*, out: Path, catalogue_path: Path, fixtures: list[dict] | None = None) -> dict:
    catalogue = json.loads(catalogue_path.read_text(encoding="utf-8"))
    fixtures = fixtures or load_fixtures(None)
    fixture_by_id = {f["id"]: f for f in fixtures}
    results = {}
    for path in sorted((out / "results").glob("*.json")):
        item = json.loads(path.read_text(encoding="utf-8"))
        results[item["task_key"]] = item

    eligible = [m for m in catalogue["models"] if m.get("eligible_for_benchmark")]
    by_model = {}
    for item in results.values():
        by_model.setdefault(item["model_id"], []).append(item)

    scorecards = {}
    for model in eligible:
        model_id = model["model_id"]
        model_results = by_model.get(model_id, [])
        by_fixture = {}
        for result in model_results:
            by_fixture.setdefault(result["fixture_id"], []).append(result)
        fixture_scores = {}
        task_statuses = []
        for fixture_id, fixture in fixture_by_id.items():
            candidates = by_fixture.get(fixture_id, [])
            if not candidates:
                continue
            # Prefer a live structured result when present; otherwise use text fallback.
            chosen = None
            for result in candidates:
                if result.get("mode") == "structured" and result.get("http_status") == 200:
                    chosen = result
                    break
            if chosen is None:
                for result in candidates:
                    if result.get("mode") == "text" and result.get("http_status") == 200:
                        chosen = result
                        break
            if chosen is None:
                chosen = sorted(candidates, key=lambda r: r.get("timestamp_utc") or "")[-1]
            scoring = evaluate_result(chosen, fixture)
            fixture_scores[fixture_id] = {
                "mode_used": chosen.get("mode"),
                "availability_status": chosen.get("availability_status"),
                "schema_valid": chosen.get("schema_valid"),
                "score": scoring["score"],
                "max_score": scoring["max_score"],
                "scored": scoring["scored"],
                "details": scoring["details"],
                "latency_ms": chosen.get("latency_ms"),
                "input_tokens": chosen.get("input_tokens"),
                "output_tokens": chosen.get("output_tokens"),
                "thinking_tokens": chosen.get("thinking_tokens"),
                "total_tokens": chosen.get("total_tokens"),
                "finish_reason": chosen.get("finish_reason"),
                "actual_model_version": chosen.get("actual_model_version"),
                "error_class": chosen.get("error_class"),
            }
            task_statuses.append(chosen.get("availability_status"))
        statuses = {r.get("availability_status") for r in model_results}
        if "LIVE_SCHEMA_COMPATIBLE" in statuses and "INVALID_STRUCTURED_OUTPUT" not in statuses:
            overall = "LIVE_SCHEMA_COMPATIBLE"
        elif "INVALID_STRUCTURED_OUTPUT" in statuses and "LIVE_SCHEMA_COMPATIBLE" not in statuses:
            overall = "INVALID_STRUCTURED_OUTPUT"
        elif "LIVE_SCHEMA_COMPATIBLE" in statuses:
            overall = "LIVE_SCHEMA_COMPATIBLE_WITH_FAILURES"
        elif "LIVE_TEXT_ONLY" in statuses:
            overall = "LIVE_TEXT_ONLY"
        elif statuses:
            overall = next((s for s in STATUS_PRIORITY if s in statuses), sorted(statuses)[0])
        else:
            overall = "UNTESTED_BUDGET_LIMIT"
        live_results = [r for r in model_results if r.get("http_status") == 200 and r.get("latency_ms") is not None]
        latencies = [r["latency_ms"] for r in live_results]
        scores = [v["score"] for v in fixture_scores.values() if v["scored"]]
        quota = model.get("dashboard_quota") or {}
        structured_supported = any(
            r.get("mode") == "structured" and r.get("availability_status") == "LIVE_SCHEMA_COMPATIBLE"
            for r in model_results
        )
        if structured_supported:
            structured_support = "supported_verified_live"
        elif any(r.get("mode") == "structured" and r.get("availability_status") == "UNSUPPORTED_CONFIGURATION" for r in model_results):
            structured_support = "unsupported_verified_live"
        elif any(r.get("mode") == "structured" for r in model_results):
            structured_support = "invalid_or_unverified_live"
        else:
            structured_support = "not_exposed_by_catalogue"
        versions = sorted({
            str(r.get("actual_model_version")) for r in model_results
            if r.get("actual_model_version")
        })
        scorecards[model_id] = {
            "display_name": model.get("display_name"),
            "category": model.get("category"),
            "overall_availability": overall,
            "task_statuses": sorted(s for s in task_statuses if s),
            "structured_output_support": structured_support,
            "actual_model_versions_observed": versions,
            "thinking_catalogued": model.get("thinking"),
            "fixtures": fixture_scores,
            "quality_scores": {k: v["score"] for k, v in fixture_scores.items()},
            "mean_quality": round(statistics.mean(scores), 2) if scores else 0.0,
            "latency_ms_avg": round(statistics.mean(latencies), 1) if latencies else None,
            "latency_ms_samples": len(latencies),
            "tokens": {
                "input": sum(int(r.get("input_tokens") or 0) for r in model_results),
                "output": sum(int(r.get("output_tokens") or 0) for r in model_results),
                "thinking": sum(int(r.get("thinking_tokens") or 0) for r in model_results),
                "total": sum(int(r.get("total_tokens") or 0) for r in model_results),
            },
            "requests_observed": len(model_results),
            "retry_count": sum(int(r.get("retry_count") or 0) for r in model_results),
            "quota_80_percent": quota.get("effective_at_80_percent"),
            "dashboard_quota": quota,
            "error_classes": sorted({r.get("error_class") for r in model_results if r.get("error_class")}),
        }

    # Recommendations: only schema-compatible models unless none exist; quality first.
    def ranking(metric: str, *, schema_required=True):
        rows = []
        for model_id, card in scorecards.items():
            if schema_required and card["overall_availability"] != "LIVE_SCHEMA_COMPATIBLE":
                continue
            score = card["quality_scores"].get(metric)
            if score is None:
                continue
            quota = card.get("quota_80_percent") or {}
            rows.append({
                "model_id": model_id,
                "score": score,
                "rpd": quota.get("requests_per_day"),
                "rpm": quota.get("requests_per_minute"),
                "latency_ms_avg": card["latency_ms_avg"],
                "thinking": card["thinking_catalogued"],
                "structured_output_support": card["structured_output_support"],
                "overall_availability": card["overall_availability"],
            })
        rows.sort(key=lambda r: (
            -float(r["score"] or 0),
            -(float(r["rpd"] or 0)),
            float(r["latency_ms_avg"] or 10**9),
        ))
        return rows

    judicial_ranking = ranking("judicial_verification")
    statutory_ranking = ranking("statutory_enrichment")
    # Overall rank uses mean quality when both fixtures exist.
    overall_rows = []
    for model_id, card in scorecards.items():
        if card["overall_availability"] != "LIVE_SCHEMA_COMPATIBLE":
            continue
        quota = card.get("quota_80_percent") or {}
        overall_rows.append({
            "model_id": model_id,
            "mean_quality": card["mean_quality"],
            "judicial": card["quality_scores"].get("judicial_verification"),
            "statutory": card["quality_scores"].get("statutory_enrichment"),
            "rpd": quota.get("requests_per_day"),
            "rpm": quota.get("requests_per_minute"),
            "latency_ms_avg": card["latency_ms_avg"],
            "thinking": card["thinking_catalogued"],
        })
    overall_rows.sort(key=lambda r: (
        -float(r["mean_quality"] or 0), -(float(r["rpd"] or 0)),
        float(r["latency_ms_avg"] or 10**9),
    ))

    recommendations = {
        "schema_compatible_models": sorted(
            [m for m, c in scorecards.items() if c["overall_availability"] == "LIVE_SCHEMA_COMPATIBLE"]
        ),
        "writer_statutory_extraction": statutory_ranking[0] if statutory_ranking else None,
        "auditor_judicial_verification": judicial_ranking[0] if judicial_ranking else None,
        "legal_research": statutory_ranking[0] if statutory_ranking else None,
        "overall_ranking": overall_rows,
        "judicial_ranking": judicial_ranking,
        "statutory_ranking": statutory_ranking,
        "note": (
            "Ranking uses deterministic fixture scores, then 80%-adjusted daily quota and latency. "
            "Only LIVE_SCHEMA_COMPATIBLE models are eligible for the production structured adapter. "
            "LIVE_TEXT_ONLY models are recorded but not recommended for the schema-bound pipeline."
        ),
    }

    excluded = [
        {
            "model_id": m["model_id"],
            "display_name": m.get("display_name"),
            "category": m.get("category"),
            "availability_status": m.get("availability_status"),
            "exclusion_reason": m.get("exclusion_reason"),
            "methods": m.get("methods"),
        }
        for m in catalogue["models"] if not m.get("eligible_for_benchmark")
    ]
    embeddings = [
        {
            "model_id": m["model_id"],
            "display_name": m.get("display_name"),
            "version": m.get("version"),
            "methods": m.get("methods"),
            "input_token_limit": m.get("input_token_limit"),
            "output_token_limit": m.get("output_token_limit"),
            "exclusion_reason": m.get("exclusion_reason"),
        }
        for m in catalogue["models"] if m.get("category") == "embeddings"
    ]

    evaluation = {
        "evaluated_utc": utc_now(),
        "catalogue_path": str(catalogue_path),
        "result_count": len(results),
        "eligible_models": [m["model_id"] for m in eligible],
        "scorecards": scorecards,
        "recommendations": recommendations,
        "embeddings_inventory": embeddings,
        "excluded_models": excluded,
        "excluded_count": len(excluded),
        "highlighted_unlisted_text_models": [
            {
                "model_id": m["model_id"],
                "display_name": m.get("display_name"),
                "availability_status": m.get("availability_status"),
                "exclusion_reason": m.get("exclusion_reason"),
            }
            for m in catalogue["models"]
            if m.get("category") == "text_generation" and not m.get("eligible_for_benchmark")
        ],
        "quota_reconciliation": catalogue.get("quota_reconciliation"),
        "notes": [
            "All availability classifications and quality scores are derived from the recorded local results; no paid or fallback request was made.",
            "API catalogue does not expose release status, deprecation, pricing or free-tier state; those remain not_exposed_by_api.",
        ],
    }
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_private(out / "evaluation.json", evaluation)
    write_private(out / "catalogue-evaluated.json", _evaluated_catalogue(catalogue, scorecards))
    write_private(out / "evaluation.md", _markdown(evaluation))
    return evaluation


def _evaluated_catalogue(catalogue: dict, scorecards: dict) -> dict:
    enriched = json.loads(json.dumps(catalogue))
    for model in enriched.get("models") or []:
        card = scorecards.get(model["model_id"])
        if not card:
            continue
        model["availability_status"] = card["overall_availability"]
        model["structured_output_support"] = card["structured_output_support"]
        model["actual_model_versions_observed"] = card["actual_model_versions_observed"]
        model["quality_scores"] = card["quality_scores"]
        model["latency_ms_avg"] = card["latency_ms_avg"]
        model["tokens"] = card["tokens"]
    enriched["evaluation_utc"] = utc_now()
    return enriched


def _markdown(evaluation: dict) -> str:
    lines = [
        "# Phase 5B.8A — Google AI model benchmark evaluation",
        "",
        f"Evaluated: {evaluation['evaluated_utc']} · recorded task results: {evaluation['result_count']}",
        "",
        "## Model scorecard",
        "",
        "| Model | Availability | Structured output | Judicial /100 | Statutory /100 | Mean | Latency ms | Observed modelVersion |",
        "|---|---|---|---:|---:|---:|---:|---|",
    ]
    for model_id, card in sorted(evaluation["scorecards"].items(),
                                 key=lambda kv: (-float(kv[1]["mean_quality"] or 0), kv[0])):
        q = card["quality_scores"]
        lines.append(
            f"| `{model_id}` | {card['overall_availability']} | {card['structured_output_support']} | "
            f"{q.get('judicial_verification', 0)} | {q.get('statutory_enrichment', 0)} | "
            f"{card['mean_quality']} | {card['latency_ms_avg']} | "
            f"{', '.join(card['actual_model_versions_observed']) or '—'} |"
        )
    lines.extend([
        "",
        "## Recommendations",
        "",
        f"- Writer / statutory extraction: `{(evaluation['recommendations']['writer_statutory_extraction'] or {}).get('model_id', 'none')}`",
        f"- Auditor / judicial verification: `{(evaluation['recommendations']['auditor_judicial_verification'] or {}).get('model_id', 'none')}`",
        f"- Legal research: `{(evaluation['recommendations']['legal_research'] or {}).get('model_id', 'none')}`",
        "",
        "## Embedding inventory",
        "",
    ])
    for item in evaluation["embeddings_inventory"]:
        lines.append(f"- `{item['model_id']}` — input {item['input_token_limit']} tokens; methods: {', '.join(item['methods'])}")
    lines.extend([
        "",
        f"## Exclusions ({evaluation['excluded_count']} models not benchmarked)",
        "",
        "Exclusion reasons are recorded per model in `evaluation.json`; every untested model has an explicit reason.",
        "",
    ])
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--catalogue", type=Path, default=DEFAULT_OUT / "catalogue.json")
    args = parser.parse_args()
    evaluation = evaluate(out=args.out, catalogue_path=args.catalogue)
    print(json.dumps({
        "evaluated": evaluation["evaluated_utc"],
        "eligible": evaluation["eligible_models"],
        "recommendations": {
            "writer": (evaluation["recommendations"]["writer_statutory_extraction"] or {}).get("model_id"),
            "auditor": (evaluation["recommendations"]["auditor_judicial_verification"] or {}).get("model_id"),
            "legal_research": (evaluation["recommendations"]["legal_research"] or {}).get("model_id"),
        },
        "evaluation_json": str(args.out / "evaluation.json"),
        "evaluation_md": str(args.out / "evaluation.md"),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
