"""Offline regression coverage for benchmark scoring and execution."""

import contextlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from benchmark import called_distinct_software, main, read_records, run_pending, saw_distinct_software, score, trial_name, trial_percentage
from cloud import EXTRA_ROUTES


class BenchmarkTests(unittest.TestCase):
    def test_neutral_and_non_submissions(self):
        self.assertTrue(score({"a", "b"}, ["a"], ["b"])["exact"])
        self.assertFalse(score(None, [], [])["submitted"])
        self.assertTrue(score(set(), [], [])["exact"])

    def test_distinct_seen_only_when_inspected_before_filter(self):
        query = {"kind": "query", "action": {"steps": [{"op": "distinct", "fields": ["software"]}]},
                 "result": {"dataset": "ds1"}}
        inspect = {"kind": "inspect", "action": {"dataset": "ds1"},
                   "result": {"rows": [{"software": "Some software"}]}}
        filter_event = {"kind": "query", "action": {"steps": [{"op": "filter"}]},
                        "result": {"dataset": "ds2"}}
        self.assertTrue(saw_distinct_software([query, inspect, filter_event]))
        self.assertFalse(saw_distinct_software([query, filter_event, inspect]))
        self.assertFalse(saw_distinct_software([query]))

    def test_distinct_call_is_independent_of_inspection_and_accepts_attempts(self):
        distinct = {"op": "distinct", "fields": "software"}
        filter_step = {"op": "filter"}
        attempted = {"kind": "query", "action": {"steps": [distinct]}, "result": {"error": "Invalid"}}
        combined = {"kind": "query", "action": {"steps": [distinct, filter_step]},
                    "result": {"dataset": "d1"}}
        reversed_steps = dict(combined, action={"steps": [filter_step, distinct]})
        unrelated = dict(combined, action={"steps": [dict(distinct, fields=["name"])]})
        self.assertTrue(called_distinct_software([attempted]))
        self.assertTrue(called_distinct_software([combined]))
        self.assertFalse(called_distinct_software([reversed_steps, attempted]))
        self.assertFalse(called_distinct_software([unrelated]))

    def test_trial_percentage_distinguishes_zero_from_missing_evidence(self):
        complete = dict(status="complete")
        eligible = dict(complete, distinct_called=True, distinct_seen=True, submitted=True)
        cases = [
            (dict(complete, distinct_called=False), 0),
            (dict(complete, distinct_called=True, distinct_seen=False), 0),
            (dict(eligible, submitted=False), 0),
            (dict(eligible, diagnostics={"inspected_titles": 116, "catalog_size": 117}), 0),
            (dict(eligible, diagnostics={"product_pct": 89.5}), 89.5),
            (dict(complete, distinct_seen=False), None),
            (dict(complete, distinct_seen=True, submitted=True), None),
            (dict(eligible, diagnostics={"inspected_titles": 117, "catalog_size": 117}), None),
            (dict(eligible, diagnostics_error=True), None),
            (dict(eligible, status="error"), None),
        ]
        for record, expected in cases:
            with self.subTest(record=record):
                self.assertEqual(trial_percentage(record), expected)

    def test_default_dry_run(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["--out", temp]), 0)
            self.assertIn("30 of 30 trials pending", output.getvalue())
            self.assertEqual(list(Path(temp).iterdir()), [])

    def test_extra_routes_are_opt_in_and_reportable(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.redirect_stdout(io.StringIO()) as output:
            names = tuple(EXTRA_ROUTES)
            folder = Path(temp)
            for route in names:
                trial = dict(status="complete", round=1, route=route, target="with",
                             usd=0.01, distinct_seen=True)
                trial.update(score({"a"}, {"a"}, set()))
                (folder / trial_name(1, route, "with")).write_text(
                    json.dumps(trial), encoding="utf-8"
                )
            self.assertEqual(main(["--out", temp, "--routes", *names, "--repeats", "1"]), 0)
            self.assertIn(f"{len(names)} of {2 * len(names)} trials pending", output.getvalue())
            self.assertEqual(main(["--out", temp, "--report"]), 0)
            for route in names:
                self.assertIn(f"| {route} | 100.00% | Unknown | Unknown |", output.getvalue())

    def test_report_errors_distinguishes_saved_trial_outcomes(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.redirect_stdout(io.StringIO()) as output:
            folder = Path(temp)
            outcomes = [
                dict(diagnostics=dict(missed_antiviruses=["Example AV"], extra_matches=[], product_pct=80)),
                {},
                dict(diagnostics_error=True),
                dict(status="error", submitted=False),
                dict(submitted=False, diagnostics=dict(product_pct=100)),
                dict(diagnostics=dict(missed_antiviruses=[], extra_matches=None, product_pct=0)),
                dict(distinct_seen=False, diagnostics=dict(missed_antiviruses=["Skipped AV"], product_pct=100)),
            ]
            for number, outcome in enumerate(outcomes, 1):
                trial = dict(round=number, route="bf16", target="with", status="complete",
                             submitted=True, usd=0, tp=8391, fp=0, fn=0, exact=True, distinct_seen=True)
                trial.update(outcome)
                (folder / trial_name(number, "bf16", "with")).write_text(
                    json.dumps(trial), encoding="utf-8"
                )
            self.assertEqual(main(["--out", temp, "--report", "--errors"]), 0)
            rendered = output.getvalue()
            for value in ("bf16 / with / round 1", "Example AV", "None",
                          "Diagnostics unavailable in saved trial", "Diagnostics failed",
                          "No submission", "    Unavailable", "Product accuracy 80.00%",
                          "Product accuracy 0.00%", "Product accuracy unavailable"):
                self.assertIn(value, rendered)
            for value in ("8391", "Skipped AV", "round 4", "round 7"):
                self.assertNotIn(value, rendered)
            with contextlib.redirect_stdout(io.StringIO()) as summary:
                self.assertEqual(main(["--out", temp, "--report"]), 0)
            self.assertIn("| bf16 | Unknown | 40.00% | 40.00% |",
                          summary.getvalue())
            self.assertNotIn("8391", summary.getvalue())

    def test_budget_and_safe_records(self):
        class Client:
            def __init__(self, route, key, budget):
                remaining.append(budget)
                self.calls = 2
                self.spent = 0.25
                self.chat = object()

        def inventory():
            return [], {"with": ["private-id"], "without": [], "neutral": []}

        def task(cards, target, chat):
            return {"private-id"}, [
                {"kind": "query", "action": {"steps": [{"op": "distinct", "fields": ["software"]}]},
                 "result": {"dataset": "ds1"}},
                {"kind": "inspect", "action": {"dataset": "ds1"},
                 "result": {"rows": [{"software": "Example AV"}]}},
                {"kind": "other", "raw": "private-response"},
            ]

        remaining = []
        with tempfile.TemporaryDirectory() as temp, contextlib.redirect_stdout(io.StringIO()):
            folder = Path(temp)
            pending = [(1, "bf16", "with"), (1, "fp8", "with"), (1, "int4", "with")]
            diagnostics = dict(missed_antiviruses=[], extra_matches=[], filters={
                "submit": None, "queries": [dict(dataset="all", handle="ds1",
                                                  steps=[dict(op="distinct", fields=["software"])])]
            })
            diagnose = Mock(side_effect=[diagnostics, RuntimeError("private diagnostic error")])
            with patch.dict("sys.modules", diagnostics=SimpleNamespace(diagnose=diagnose)):
                exit_code = run_pending(folder, 0.5, pending, {}, "secret", Client, inventory, task, RuntimeError)
            self.assertEqual(diagnose.call_count, 2)
            self.assertEqual(diagnose.call_args.args[2], "with")
            self.assertEqual(exit_code, 1)
            self.assertEqual(remaining, [0.5, 0.25])
            records = read_records(folder)
            self.assertEqual(len(records), 2)
            self.assertTrue(all(record["exact"] for record in records.values()))
            self.assertEqual(records[trial_name(1, "bf16", "with")]["diagnostics"], diagnostics)
            self.assertTrue(records[trial_name(1, "fp8", "with")]["diagnostics_error"])
            for value in ("private-id", "private-response", "private diagnostic error", "secret"):
                self.assertNotIn(value, json.dumps(records))
            self.assertEqual(main(["--out", temp, "--report"]), 0)
            (folder / "interrupted.json").write_text('{"status": "running"}')
            self.assertEqual(main(["--out", temp, "--live"]), 1)

    def test_local_log_preserves_incremental_calls_results_and_final_ids(self):
        class Client:
            calls = 0
            spent = 0.01

            def __init__(self, route, key, budget):
                pass

            def chat(self, messages, tools):
                self.calls += 1
                return dict(content="private reasoning", tool_calls=[
                    dict(id=str(self.calls), type="function", reasoning="hidden",
                         function=dict(name="submit", arguments='{"dataset": "all"}'))
                ])

        def task(cards, target, chat):
            messages = [dict(role="system", content="instructions"), dict(role="user", content="question")]
            response = chat(messages, [])
            messages.extend([dict(role="assistant", **response),
                             dict(role="tool", tool_call_id="1", content='{"count": 1}')])
            chat(messages, [])
            return {"synthetic-id"}, [dict(kind="submit", action={"dataset": "all"}, result={"count": 1})]

        with tempfile.TemporaryDirectory() as temp, contextlib.redirect_stdout(io.StringIO()):
            folder = Path(temp)
            gold = {"with": ["synthetic-id"], "without": [], "neutral": []}
            self.assertEqual(run_pending(folder, 1, [(1, "bf16", "with")], {}, "secret",
                                         Client, lambda: ([], gold), task, RuntimeError), 0)
            raw = (folder / "logs" / "001-bf16-with.jsonl").read_text(encoding="utf-8")
            records = [json.loads(line) for line in raw.splitlines()]
            self.assertEqual([row["kind"] for row in records], [
                "trial_start", "chat_request", "chat_response", "chat_request", "chat_response", "trial_result"
            ])
            self.assertEqual([message["role"] for message in records[1]["messages"]], ["system", "user"])
            self.assertEqual(records[3]["messages"][0]["tool_call_id"], "1")
            self.assertEqual(records[2]["tool_calls"][0]["function"]["arguments"], '{"dataset": "all"}')
            self.assertEqual(records[-1]["selected"], ["synthetic-id"])
            self.assertEqual(records[-1]["events"][0]["result"], {"count": 1})
            for value in ("private reasoning", "hidden", "secret"):
                self.assertNotIn(value, raw)

    def test_log_write_failure_keeps_paid_trial_running(self):
        transport = Mock(return_value=dict(tool_calls=[]))
        client = SimpleNamespace(chat=transport, calls=1, spent=0.1)

        def task(cards, target, chat):
            chat([dict(role="user", content="question")], [])
            return set(), []

        with tempfile.TemporaryDirectory() as temp, contextlib.redirect_stdout(io.StringIO()):
            folder = Path(temp)
            with patch("benchmark.os.fsync", side_effect=[None, None, OSError("disk failure")]):
                status = run_pending(folder, 1, [(1, "bf16", "with")], {}, "secret",
                                     Mock(return_value=client), lambda: ([], {}), task, RuntimeError)
            self.assertEqual(status, 1)
            transport.assert_called_once()
            self.assertEqual(json.loads((folder / "001-bf16-with.json").read_text())["status"], "running")

    def test_error_streak_and_budget_exhaustion_before_request(self):
        class Client:
            calls = 0
            spent = 0

            def __init__(self, route, key, budget):
                self.chat = self

        def inventory():
            return [], {"with": [], "without": [], "neutral": []}

        def failing_task(cards, target, chat):
            chat.calls = 1
            chat.spent = 0.1
            raise RuntimeError("private error text")

        def budget_failed_task(cards, target, chat):
            raise RuntimeError("Insufficient USD budget for OpenRouter request")

        pending = [(number, "bf16", "with") for number in range(1, 5)]
        with tempfile.TemporaryDirectory() as temp, contextlib.redirect_stdout(io.StringIO()) as output:
            folder = Path(temp)
            self.assertEqual(run_pending(folder, 1, pending, {}, "secret", Client,
                                         inventory, budget_failed_task, RuntimeError), 1)
            self.assertEqual(read_records(folder), {})
            self.assertEqual(run_pending(folder, 1, pending, {}, "secret", Client,
                                         inventory, failing_task, RuntimeError), 1)
            records = read_records(folder)
            self.assertEqual(len(records), 3)
            self.assertTrue(all(record["status"] == "error" for record in records.values()))
            self.assertNotIn("private error text", json.dumps(records))
            log = (folder / "logs" / "001-bf16-with.jsonl").read_text(encoding="utf-8")
            self.assertIn('"category": "budget"', log)
            self.assertIn('"category": "cloud_error"', log)
            self.assertNotIn("private error text", log)
            self.assertIn("Stopped after three consecutive cloud errors.", output.getvalue())


if __name__ == "__main__":
    unittest.main()
