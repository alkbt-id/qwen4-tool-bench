"""Verify the optional attempt deadline without contacting a provider."""

import json
from pathlib import Path
import signal
import tempfile
from time import monotonic, sleep
import unittest
from unittest.mock import patch

import benchmark
import session


CARDS = [dict(id="42", name="station", user="user", hardware=[], software=[])]


def tool_call(name, arguments):
    """Build a native reply for a tool name string and its argument dictionary."""
    return {"tool_calls": [{"id": name, "function": {
        "name": name, "arguments": json.dumps(arguments),
    }}]}


class TrialDeadlineTests(unittest.TestCase):
    def test_deadline_preserves_events_and_restores_signals(self):
        replies = iter([tool_call("inspect", {"dataset": "all"})])

        def chat(messages, tools):
            """Return a native reply from ordered messages and tool schemas."""
            reply = next(replies, None)
            if reply is None:
                sleep(2)
            return reply

        previous = signal.getsignal(signal.SIGUSR1)
        alarm = signal.getsignal(signal.SIGALRM)
        start = monotonic()
        with patch.object(session, "TRIAL_DEADLINE_SECONDS", 0.1):
            selected, events = session.run_task(CARDS, True, chat)
            self.assertIsNone(selected)
            self.assertEqual([event["kind"] for event in events], ["inspect", "timeout"])
            self.assertEqual(events[-1]["result"], {"seconds": 0.1})
            self.assertLess(monotonic() - start, 1)
            selected, events = session.run_task(
                CARDS, True, lambda *_: tool_call("submit", {"dataset": "all"})
            )
            self.assertEqual(selected, {"42"})
            self.assertEqual([event["kind"] for event in events], ["submit"])
        sleep(0.15)
        self.assertIs(signal.getsignal(signal.SIGUSR1), previous)
        self.assertIs(signal.getsignal(signal.SIGALRM), alarm)

    def test_deadline_preserves_an_accepted_submission(self):
        def submit_then_pause(engine, target, chat, events, deadline):
            """Submit to the engine before a pause following the recorded event."""
            action = {"dataset": "all"}
            result = engine.execute(dict(op="submit", **action))
            events.append(dict(kind="submit", turn=1, action=action, result=result))
            sleep(2)

        with (patch.object(session, "TRIAL_DEADLINE_SECONDS", 0.1),
              patch.object(session, "_run_task", submit_then_pause)):
            selected, events = session.run_task(CARDS, True, None)
        self.assertEqual(selected, {"42"})
        self.assertEqual([event["kind"] for event in events], ["submit"])

    def test_late_chat_reply_expires_without_the_signal(self):
        def late_submit(messages, tools):
            """Return a native submit reply after the deadline elapsed."""
            sleep(0.15)
            return tool_call("submit", {"dataset": "all"})

        with (patch.object(session, "TRIAL_DEADLINE_SECONDS", 0.1),
              patch.object(session.Timer, "start")):
            selected, events = session.run_task(CARDS, True, late_submit)
        self.assertIsNone(selected)
        self.assertEqual([event["kind"] for event in events], ["timeout"])

    def test_timeout_is_saved_as_one_completed_attempt(self):
        class Client:
            def __init__(self, route, key, budget):
                """Build a fake client from route string, key string and USD budget float."""
                self.calls = 0
                self.spent = 0

            def chat(self, messages, tools):
                """Simulate a reserved charge while handling message and tool lists."""
                self.calls += 1
                self.spent += 0.01
                sleep(2)

        gold = {"with": ["42"], "without": [], "neutral": []}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch.object(session, "TRIAL_DEADLINE_SECONDS", 0.1):
                result = benchmark.run_pending(
                    root, 1.0, [(1, "bf16", "with")], {}, "unused",
                    Client, lambda: (CARDS, gold), session.run_task, RuntimeError,
                )
            row = json.loads((root / "001-bf16-with.json").read_text())
            journal = [json.loads(line) for line in
                       (root / "logs" / "001-bf16-with.jsonl").read_text().splitlines()]
        self.assertEqual(result, 0)
        self.assertEqual(row["status"], "complete")
        self.assertTrue(row["timed_out"])
        self.assertFalse(row["submitted"])
        self.assertEqual(benchmark.trial_percentage(row), 0)
        self.assertEqual(row["calls"], 1)
        self.assertEqual(row["usd"], 0.01)
        self.assertEqual(journal[-1]["kind"], "trial_result")
        self.assertEqual(journal[-1]["events"][-1]["kind"], "timeout")


if __name__ == "__main__":
    unittest.main()
