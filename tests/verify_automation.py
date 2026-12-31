"""Synthetic-only contract tests for the private automation workflow."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pipelines.automation import agents, run
from pipelines.automation.report import render
from pipelines.cases import review
from tests.verify_case_review import ANCHOR, metadata

CASE = dict(id="CASE_SYNTHETIC_1", slug="synthetic-case", court="Synthetic")
CACHE = dict(
    source_sha256="a" * 64,
    text_sha256="b" * 64,
    pages=[dict(page=1, text=ANCHOR["quote"] + " [1954] 1 SCR 9. AIR 1954 SC 7.")],
)
JOB = CASE, dict(index_metadata=dict(decision_date="1953-11-16")), CACHE


def writer():
    return dict(
        metadata=dict(metadata(), status=dict(value="UNKNOWN", as_of=None)),
        boxes={
            k: [dict(summary="Synthetic claim", pinpoint=ANCHOR)]
            for k in review.CASE_BOXES
        },
    )


def auditor(ids):
    return dict(
        checks=[
            dict(id=k, verdict="SUPPORTED", pinpoint=ANCHOR, reason="Synthetic finding")
            for k in ids
        ],
        material_omission=False,
        high_risk=False,
    )


class Simulation:
    def __init__(self, failures=0):
        self.events = []
        self.failures = failures

    def ask(self, role, data):
        self.events.append(role)
        if role == "writer":
            return writer()
        a = auditor(data["check_ids"])
        if self.failures:
            self.failures -= 1
            a["checks"][-1]["verdict"] = "INSUFFICIENT"
        return a


class AutomationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.tasks = agents.Tasks(self.out, ("writer-test", "auditor-test"), limit=1)
        self.payload = dict(source=dict(case_id=CASE["id"]))

    def submit(self):
        with self.assertRaisesRegex(agents.Pending, "AWAITING_WRITER"):
            self.tasks.ask("writer", self.payload)
        key = self.tasks.pending[0]["id"]
        answer = dict(
            request_id=key, role="writer", model="writer-test", result=writer()
        )
        return key, self.out / "responses" / (key + ".json"), answer

    def test_approval_never_generated(self):
        d, stats = agents.process(JOB, Simulation())
        self.assertEqual(stats["claims_checked"], 4)
        self.assertEqual(stats["draft_sha256"], review.digest(d))
        self.assertNotIn("VERIFIED", json.dumps(d))
        self.assertEqual(d["metadata"]["status"]["value"], "UNKNOWN")

    def test_one_repair_pass_and_second_audit(self):
        sim = Simulation(1)
        _, stats = agents.process(JOB, sim)
        self.assertEqual(sim.events, ["writer", "auditor"] * 2)
        self.assertEqual(stats["attempts"], 2)

    def test_unresolved_dispute(self):
        sim = Simulation(2)
        with self.assertRaisesRegex(ValueError, "UNRESOLVED_DISPUTE"):
            agents.process(JOB, sim)
        self.assertEqual(len(sim.events), 4)

    def test_anchor_not_found(self):
        raw = writer()
        raw["boxes"]["judgment"][0]["pinpoint"] = dict(
            ANCHOR, quote="This passage was never in the synthetic evidence."
        )
        with self.assertRaisesRegex(ValueError, "PINPOINT"):
            agents.draft(CASE, raw, CACHE)

    def test_no_citation_prefix_or_status_guess(self):
        raw = writer()
        raw["metadata"]["status"]["value"] = "GOOD_LAW"
        with self.assertRaises(ValueError):
            agents.draft(CASE, raw, CACHE)
        wrong = dict(
            CACHE,
            pages=[
                dict(
                    page=1, text=CACHE["pages"][0]["text"].replace("SCR 9.", "SCR 99.")
                )
            ],
        )
        with self.assertRaisesRegex(ValueError, "CITATION_UNSUPPORTED"):
            agents.draft(CASE, writer(), wrong)

    def test_missing_duplicate_or_high_risk_checks(self):
        for result in (
            auditor([]),
            auditor(["a", "a"]),
            dict(auditor(["a"]), high_risk=True),
        ):
            with self.assertRaises(ValueError):
                agents.inspect_checks(result, ["a"], CACHE["pages"])

    def test_no_date_override(self):
        with self.assertRaisesRegex(ValueError, "DATE_DISAGREEMENT"):
            agents.process(
                (CASE, dict(index_metadata=dict(decision_date="1953-11-17")), CACHE),
                Simulation(),
            )

    def test_distinct_agent_ids(self):
        with self.assertRaises(ValueError):
            agents.Tasks(self.out, ["Same", "same"])

    def test_no_double_dispatch_or_wrong_model(self):
        key, path, answer = self.submit()
        self.assertEqual(key, self.submit()[0])
        agents.dump(path, dict(answer, model="other"))
        with self.assertRaisesRegex(ValueError, "AGENT_BINDING_MISMATCH"):
            self.tasks.ask("writer", self.payload)
        agents.dump(path, answer)
        self.assertEqual(self.tasks.ask("writer", self.payload), writer())
        with self.assertRaisesRegex(agents.Pending, "DAILY_LIMIT"):
            self.tasks.ask("writer", dict(self.payload, changed=True))

    def test_tampered_or_missing_request(self):
        key, path, answer = self.submit()
        agents.dump(path, answer)
        job = self.out / "tasks" / path.name
        agents.dump(job, {"request_id": key})
        with self.assertRaisesRegex(ValueError, "REQUEST_TAMPERED"):
            self.tasks.ask("writer", self.payload)
        job.unlink()
        with self.assertRaisesRegex(ValueError, "UNREQUESTED_RESPONSE"):
            self.tasks.ask("writer", self.payload)

    def test_stale_response(self):
        _, path, answer = self.submit()
        agents.dump(path, dict(answer, request_id="0" * 64))
        with self.assertRaisesRegex(ValueError, "AGENT_BINDING_MISMATCH"):
            self.tasks.ask("writer", self.payload)

    def test_stop_and_input_budget(self):
        (self.out / "STOP").touch()
        with self.assertRaisesRegex(agents.Pending, "STOPPED"):
            self.tasks.ask("writer", self.payload)
        with self.assertRaisesRegex(ValueError, "CONTEXT_TOO_LONG"):
            self.tasks.ask("writer", dict(self.payload, data="x" * agents.MAX_INPUT))
        self.assertFalse((self.out / "usage.sqlite").exists())

    def test_failed_local_attempt_does_not_repeat(self):
        from pipelines.automation.pilot_guard import single_case
        self.enterContext(single_case(self.out, CASE["id"], "cli"))
        obj = agents.Tasks(self.out, ["A", "B"], port=8000)
        with patch.object(agents, "local_model", side_effect=OSError("offline")) as m:
            for code in ["MODEL_CALL_FAILED", "CHECK_PREVIOUS_ATTEMPT"]:
                with self.assertRaisesRegex(agents.Pending, code):
                    obj.ask("writer", self.payload)
            self.assertEqual(m.call_count, 1)

    def test_replay_local_response(self):
        from pipelines.automation.pilot_guard import single_case
        self.enterContext(single_case(self.out, CASE["id"], "cli"))
        obj = agents.Tasks(self.out, ["A", "B"], port=8000)
        with patch.object(agents, "local_model", return_value=writer()) as m:
            for _ in range(2):
                self.assertEqual(obj.ask("writer", self.payload), writer())
            self.assertEqual(m.call_count, 1)

    def test_sample_and_blind_evaluation(self):
        rows = [
            dict(
                id=str(i),
                category="case",
                state="AUTO_VERIFIED",
                draft_sha256=str(i) * 64,
            )
            for i in range(20)
        ]
        first = run.calculate_sample(rows, "seed")
        self.assertEqual(len(first), 2)
        self.assertEqual(first, run.calculate_sample(list(reversed(rows)), "seed"))
        self.assertIsNone(run.evaluate(rows, [])["observed_acceptance"])
        label = dict(
            id="0", draft_sha256="0" * 64, reviewer="fixture", verdict="REJECT"
        )
        self.assertEqual(run.evaluate(rows, [label])["rejected"], 1)
        with self.assertRaisesRegex(ValueError, "LABEL_DOES_NOT_MATCH"):
            run.evaluate(rows, [dict(label, draft_sha256="f" * 64)])

    def test_full_file_exchange_and_cached_rerun(self):
        # Simulated responses are deliberately confined to this temporary folder.
        obj = agents.Tasks(self.out, ["A", "B"], limit=2)
        for role in ("writer", "auditor"):
            with self.assertRaisesRegex(agents.Pending, "AWAITING_" + role.upper()):
                agents.process(JOB, obj)
            pending = obj.pending[-1]
            path = pending["id"] + ".json"
            request = review.read_json(self.out / "tasks" / path)
            self.assertEqual(request["role"], role)
            answer = (
                writer() if role == "writer" else auditor(request["input"]["check_ids"])
            )
            agents.dump(
                self.out / "responses" / path,
                dict(
                    request_id=pending["id"],
                    model=request["model"],
                    role=role,
                    result=answer,
                ),
            )
        self.assertEqual(agents.process(JOB, obj), agents.process(JOB, obj))
        self.assertEqual(len(list((self.out / "tasks").glob("*.json"))), 2)

    def test_long_judgment_never_silently_shortened(self):
        huge = dict(CACHE, pages=[dict(page=1, text="x" * agents.MAX_INPUT)])
        with self.assertRaisesRegex(ValueError, "CONTEXT_TOO_LONG"):
            agents.initial_size_check((CASE, JOB[1], huge))
        self.assertEqual(len(huge["pages"][0]["text"]), agents.MAX_INPUT)

    def test_safe_offline_dashboard(self):
        payload = "</script><script>alert(1)</script>"
        self.assertNotIn(payload, render(dict(title=payload)))


if __name__ == "__main__":
    unittest.main()
