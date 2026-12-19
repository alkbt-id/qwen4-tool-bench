"""Regression tests for offline scoring of preliminary filters."""

from copy import deepcopy
import unittest

from benchmark import trial_percentage
from rescore import rescore
from test_diagnostics import CARDS, TITLES, trace


class RescoreTest(unittest.TestCase):
    def setUp(self):
        self.record = dict(status="complete", target="with", submitted=True,
                           distinct_seen=False)
        self.events = trace(value="ESET|360 Total Security")
        self.filter = deepcopy(self.events[2]["action"]["steps"][0])
        self.events.insert(0, dict(kind="query",
                                   action={"steps": [dict(op="distinct", fields=["software"]),
                                                      self.filter]},
                                   result={"dataset": "preliminary"}))

    def score(self):
        return rescore(self.record, self.events, CARDS, {}, {"retained"})

    def test_unrelated_preliminary_filter_does_not_end_discovery(self):
        before = deepcopy(self.events)
        updated = self.score()
        self.assertTrue(updated["distinct_called"])
        self.assertEqual(trial_percentage(updated), 100)
        self.assertEqual(updated["diagnostics"]["filters"]["queries"][0]["steps"][-1],
                         self.filter)
        self.assertEqual(self.events, before)
        self.assertFalse(self.record["distinct_seen"])

    def test_filter_before_first_distinct_is_zero(self):
        self.events[0]["action"]["steps"].reverse()
        self.assertEqual(trial_percentage(self.score()), 0)

    def test_filter_in_submitted_ancestry_ends_discovery(self):
        self.events[-2]["action"]["dataset"] = "preliminary"
        self.assertEqual(trial_percentage(self.score()), 0)

    def test_partial_coverage_is_zero(self):
        self.events[2]["result"]["rows"] = [{"software": title} for title in TITLES[:-1]]
        self.assertEqual(trial_percentage(self.score()), 0)

    def test_unsupported_final_rule_remains_unscored(self):
        self.events[-2]["action"]["steps"][0]["field"] = "name"
        self.assertIsNone(trial_percentage(self.score()))

    def test_no_submission_skips_product_diagnostics(self):
        record = dict(self.record, submitted=False)
        updated = rescore(record, self.events[:-1], CARDS, {}, None)
        self.assertTrue(updated["distinct_called"])
        self.assertEqual(trial_percentage(updated), 0)
        self.assertNotIn("diagnostics", updated)
