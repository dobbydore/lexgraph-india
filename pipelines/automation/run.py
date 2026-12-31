"""Private shadow run for the ICA seed. No credentials, publication or approval writer."""

from __future__ import annotations

import argparse
import os
import random
import secrets
import sys
from collections import Counter
from pathlib import Path

from pipelines.cases import review

from .agents import Pending, Tasks, dump, process, write_private, initial_size_check
from .evidence import packet, sources, statute_report
from . import privacy
from .pilot_guard import single_case
from . import operations

PROJECT = Path(__file__).resolve().parents[2]


def calculate_sample(rows, seed):
    # Stratify by queue, independent of file traversal order. Retain the seed for replay.
    rng = random.Random(seed)
    selected = []
    for category, states in (
        ("case", {"AUTO_VERIFIED", "SOURCE_VERIFIED"}),
        ("statute", {"EXACT_MATCH", "LAYOUT_ONLY"}),
    ):
        group = sorted(
            row["id"]
            for row in rows
            if row["category"] == category and row["state"] in states
        )
        selected += rng.sample(group, (len(group) + 9) // 10)
    for row in rows:
        row["sample"] = row["id"] in selected
    return selected


def evaluate(rows, labels):
    """Measure human-reviewed blind labels. Unlabelled cases never count as correct."""
    known = {
        row["id"]: row
        for row in rows
        if row.get("draft_sha256") and row["state"] == "AUTO_VERIFIED"
    }
    counts = Counter()
    for key, decision in review.indexed_rows(labels, "id").items():
        if (
            key not in known
            or decision.get("draft_sha256") != known[key]["draft_sha256"]
        ):
            raise ValueError("LABEL_DOES_NOT_MATCH_DRAFT")
        if decision.get("verdict") not in ("ACCEPT", "REJECT") or not decision.get(
            "reviewer"
        ):
            raise ValueError("Incomplete evaluation labels")
        counts[decision["verdict"]] += 1
    n = sum(counts.values())
    return dict(
        assessed=n,
        available=len(known),
        rejected=counts["REJECT"],
        observed_acceptance=counts["ACCEPT"] / n if n else None,
    )


def check_cases(rows, jobs, agents, folder, only, screens=None, gemini=False):
    completed = {}
    if not agents:
        return
    for row in rows:
        cid = row["id"]
        if cid not in jobs or (only and cid not in only):
            continue
        try:
            if gemini:
                from .indexed import process_indexed

                result, metrics, _ = process_indexed(
                    jobs[cid], agents, screens.get(cid) if screens else None, folder, cid
                )
            else:
                from . import metadata

                metadata.preflight_job(jobs[cid], cid)
                result, metrics = process(
                    jobs[cid], agents, screens.get(cid) if screens else None
                )
            row.update(metrics)
            completed[cid] = result
            row.update(
                state="AUTO_VERIFIED",
                action="Machine checks passed. Private draft only. Publication remains blocked.",
            )
        except Pending as exc:
            row.update(
                action="Continue the private workflow after this pending step.",
                reasons=[str(exc)],
            )
        except (
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            IndexError,
            OSError,
        ) as exc:
            code = str(exc)
            if not code.isupper() or len(code) > 65 or " " in code:
                code = "INVALID_AGENT_RESPONSE"
            row.update(
                state="FLAGGED",
                reasons=[code],
                action="Check source evidence and agent responses privately.",
            )
    # Check all identities including pending registry slots, even for a single-case run.
    identities = {
        cid: dict(slug=item["slug"], reporter_citations=[{"value": item["citation"]}])
        for cid, item in review.indexed_rows(
            review.read_json(review.REGISTRY)["cases"], "id"
        ).items()
    }
    for cid, result in completed.items():
        identities[cid] = dict(
            result["metadata"],
            source_sha256=result["source_sha256"],
            aliases=result["aliases"],
        )
    collisions = review.identity_conflicts(identities)
    for row in rows:
        cid = row["id"]
        if cid not in completed:
            continue
        if cid in collisions:
            row.update(
                state="FLAGGED",
                reasons=["IDENTITY_CONFLICT"],
                action="Resolve duplicate citation or identity.",
            )

        # Private only. Content-addressed so corrections never overwrite a previous draft.
        dump(
            folder / "private-drafts" / (row["draft_sha256"] + ".json"), completed[cid]
        )


def require_machine_result(rows, jobs, folder, case_id, *, audit_only=False):
    """A child process can exit successfully only after the selected case replays."""
    from .audit_replay import recover
    matches = [r for r in rows if r["id"] == case_id]
    prefix = "AUDIT_ONLY" if audit_only else "GEMINI_CASE"
    if len(matches) != 1 or matches[0]["state"] != "AUTO_VERIFIED":
        raise ValueError(prefix + "_NOT_ACCEPTED")
    result = recover(jobs[case_id], folder, case_id)
    if (result["case_id"] != case_id or result["mode"] != "HASH_BOUND"
            or result["coverage_recorded"] is not True or result.get("terminal") is not False
            or not matches[0].get("draft_sha256")
            or result["receipt"]["draft_sha256"] != matches[0]["draft_sha256"]
            or ("audit_sha256" in matches[0]
                and result["receipt"]["audit_sha256"] != matches[0]["audit_sha256"])):
        raise ValueError(prefix + "_REPLAY_FAILED")


def run(args):
    audit_key = getattr(args, "audit_only_key", None)
    if audit_key is not None and (args.mode != "gemini" or len(args.case) != 1):
        raise ValueError("AUDIT_ONLY_REQUIRES_ONE_GEMINI_CASE")
    folder = args.out.resolve()
    evidence = args.evidence_dir.resolve() if args.evidence_dir else None
    if args.mode == "gemini":
        from .quota import QuotaManager

        if args.port:
            raise ValueError("--port is only used with --mode local")
        configured_ceiling = int(
            QuotaManager(folder, create=False).config["shared"]["requests_per_day"]
        )
        if args.max_calls is None:
            max_calls = configured_ceiling
        elif not 1 <= args.max_calls <= configured_ceiling:
            raise ValueError(
                f"Gemini mode allows at most {configured_ceiling} generation requests "
                "per configured quota window (raise quota-config.json only after approval)"
            )
        else:
            max_calls = args.max_calls
    else:
        max_calls = args.max_calls if args.max_calls is not None else 10
        if not 1 <= max_calls <= 100:
            raise ValueError("Choose 1–100 requests per UTC day")
    if folder.is_relative_to(PROJECT) or (
        evidence
        and (folder.is_relative_to(evidence) or evidence.is_relative_to(folder))
    ):
        raise ValueError(
            "Choose a dedicated private output directory outside the checkout and separate from source files"
        )
    if bool(evidence) != bool(args.ledger):
        raise ValueError("Supply both --evidence-dir and --ledger, or neither")
    if args.case and args.mode == "scan":
        raise ValueError("Use --case only in agent modes")
    if args.mode != "scan" and not evidence:
        raise ValueError("Agent tasks require verified evidence files")
    if args.mode != "scan" and not args.models:
        raise ValueError("Specify independent writer and auditor identifiers")
    if args.mode == "local" and not args.port:
        raise ValueError("Specify the port of the authorized local inference server")
    if args.port and (args.mode != "local" or not 1 <= args.port <= 65535):
        raise ValueError("Invalid local model port")
    if args.mode == "gemini" and len(args.case) != 1:
        raise ValueError("GEMINI_REQUIRES_ONE_EXPLICIT_CASE")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.stat().st_mode & 0o077:
        raise ValueError("Output directory permissions must be private (0700)")
    for name in ("tasks", "responses", "private-drafts"):
        child = folder / name
        if child.is_symlink():
            raise ValueError("Refusing linked output folder")
        child.mkdir(mode=0o700, exist_ok=True)
    if (folder / "usage.sqlite").is_symlink():
        raise ValueError("Refusing linked database")
    seedfile = folder / "sample-seed.txt"
    if args.sample_seed is not None:
        seed = args.sample_seed
    elif seedfile.exists():
        seed = seedfile.read_text().strip()
    else:
        seed = secrets.token_hex(12)
        write_private(seedfile, seed)
    statutes, ref, issues = statute_report(args.base)
    rows, jobs = sources(evidence, args.ledger)
    if set(args.case) - jobs.keys():
        raise ValueError("Requested case outside the eligible evidence set")
    if args.mode == "scan":
        agents = None
    elif args.mode == "gemini":
        from .gemini import Gemini

        if audit_key is None:
            client = Gemini(folder)
            agents = Tasks(folder, args.models, max_calls, None, client=client)
        else:
            from .agents import SingleAuditTasks
            cid = args.case[0]
            writer = folder / "validated-writers" / (cid + ".json")
            if writer.is_symlink() or not writer.is_file() or any(
                path.exists() or path.is_symlink() for path in (
                    folder / "pending-audit-disputes" / (cid + ".json"),
                    folder / "repair-state" / (cid + ".json"),
                    folder / "audit-history" / (cid + ".jsonl"),
                    folder / "STOP",
                )
            ):
                raise ValueError("AUDIT_ONLY_CHECKPOINT_REQUIRED")
            client = Gemini(folder, delays=())
            agents = SingleAuditTasks(folder, args.models, max_calls, None,
                                      client=client, audit_key=audit_key)
    else:
        agents = Tasks(folder, args.models, max_calls, args.port)
    for row in rows:
        if args.mode != "gemini" and row["state"] == "SOURCE_VERIFIED":
            try:
                initial_size_check(jobs[row["id"]])
            except ValueError:
                row.update(
                    state="FLAGGED",
                    reasons=["CONTEXT_TOO_LONG"],
                    action="Review the complete judgment separately. No pages were silently dropped.",
                )
    eligible = {
        row["id"]: jobs[row["id"]] for row in rows if row["state"] == "SOURCE_VERIFIED"
    }
    if set(args.case) - eligible.keys():
        raise ValueError("Resolve source exceptions before issuing tasks for this case")
    screens = {}
    blocked = 0
    if args.mode == "gemini":
        by_id = {row["id"]: row for row in rows}
        selected = set(args.case)
        for cid in list(eligible):
            if selected and cid not in selected:
                continue
            try:
                screens[cid] = privacy.screen_packet(packet(eligible[cid]))
            except privacy.ScreenBlocked as exc:
                blocked += 1
                eligible.pop(cid)
                by_id[cid].update(
                    state="FLAGGED",
                    reasons=[exc.code],
                    action="Privacy screening blocked API transmission. Review locally.",
                )
    if args.mode == "local":
        if len(args.case) != 1:
            raise ValueError("LOCAL_REQUIRES_ONE_EXPLICIT_CASE")
        with single_case(folder, args.case[0], "cli"):
            check_cases(rows, eligible, agents, folder, set(args.case), screens)
            if not any(r["id"] == args.case[0] and r["state"] == "AUTO_VERIFIED" for r in rows):
                raise ValueError("LOCAL_CASE_NOT_ACCEPTED")
    elif args.mode != "gemini":
        check_cases(rows, eligible, agents, folder, set(args.case), screens)
    else:
        with single_case(folder, args.case[0], "cli"):
            try:
                check_cases(rows, eligible, agents, folder, set(args.case), screens, gemini=True)
                require_machine_result(rows, jobs, folder, args.case[0], audit_only=audit_key is not None)
            finally:
                print("This CLI invocation · countTokens POST attempts "
                      f"{client.count_posts} · generateContent POST attempts {client.generation_posts}")
        if audit_key is not None:
            print("AUDIT_ONLY_HASH_BOUND · private machine check only")
            return
        print("GEMINI_CASE_HASH_BOUND · private machine check only")
    proposed = review.assess()[0]["proposed_treatments"]
    links = {row["id"]: row for row in rows}
    for edge in proposed:
        leads = links[edge["case_id"]]["leads"]
        match = next((x for x in leads if x["target"] == edge["target_id"]), None)
        edge["possible_pages"] = match["pages"] if match else []
    if len(statutes) + len(rows) != 176:
        raise ValueError("Incomplete coverage")
    sample = calculate_sample(rows + statutes, seed)
    # The machine report has no writer for the public schema. Run the official gate separately.
    blockers = [
        "MACHINE_CHECKS_CANNOT_PUBLISH",
        "HISTORICAL_REVISION_PLAN_REQUIRED",
        "EVIDENCE_BOUND_HUMAN_REVIEW_REQUIRED",
        "STORAGE_ISOLATION_NOT_ESTABLISHED",
    ]
    blockers += issues
    report = dict(
        version="5B.7",
        mode=args.mode,
        release_eligible=False,
        blockers=blockers,
        reference_sha256=ref,
        sample_seed=seed,
        sample=sample,
        source_count=len(jobs),
        eligible_count=len(eligible),
        pdf_pages=sum(j[2]["page_count"] for j in jobs.values()),
        case_counts=dict(Counter(r["state"] for r in rows)),
        statute_counts=dict(Counter(r["state"] for r in statutes)),
        evaluation=evaluate(rows, review.read_json(args.labels) if args.labels else []),
        tasks=agents.pending if agents else [],
        privacy={
            "screened_cases": len(screens),
            "redactions": sum(screen.redactions for screen in screens.values()),
            "blocked_cases": blocked,
        },
        cases=rows,
        statutes=statutes,
        relationships=proposed,
        mentions=sum(bool(row["possible_pages"]) for row in proposed),
        operations=operations.snapshot(folder),
    )
    report["exceptions"] = [
        r["id"] for r in rows + statutes if r["state"] in {"FLAGGED", "TEXT_CHANGE"}
    ]
    report["snapshot"] = review.digest(report)
    save_report(folder, report, html=getattr(args, "html", False))
    print(
        f"Local checks · {len(jobs)} PDF/text pairs, {len(statutes)} statutes, {len(sample)} audit samples"
    )
    print(
        f"Exceptions {len(report['exceptions'])} · {report['case_counts']} · pending tasks {len(report['tasks'])}"
    )
    print(f"Report {folder / 'triage.json'} · RELEASE BLOCKED")
    if args.mode == "gemini":
        usage = client.usage_summary()
        print(
            "Gemini usage · "
            + f"{usage['requests']} responses · {usage['prompt_tokens']} prompt tokens · "
            + f"{usage['candidate_tokens']} output tokens · {usage['thought_tokens']} thinking tokens"
        )


def save_report(folder, report, *, html=False):
    dump(folder / "triage.json", report)
    if html:
        from .report import render
        write_private(folder / "index.html", render(report))


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--base", type=Path, default=PROJECT / "build/seed")
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--evidence-dir", type=Path)
    p.add_argument("--ledger", type=Path, action="append", default=[])
    p.add_argument("--audit-only-key", help="Pin one new Gemini audit for an intact writer checkpoint")
    p.add_argument("--mode", choices=["scan", "hermes", "local", "gemini"], default="scan")
    p.add_argument("--case", action="append", default=[])
    p.add_argument("--models", nargs=2, metavar=("WRITER", "AUDITOR"))
    p.add_argument("--port", type=int)
    p.add_argument("--max-calls", type=int)
    p.add_argument("--sample-seed")
    p.add_argument("--labels", type=Path)
    p.add_argument("--html", action="store_true", help="Also export optional private HTML")
    args = p.parse_args()
    try:
        if args.mode == "gemini":
            from .preflight import assert_safe_to_run
            assert_safe_to_run()
        run(args)
    except (OSError, ValueError, KeyError) as exc:
        print("Run blocked:", str(exc)[:200], file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())