"""Offline tests for retry selection and budget accounting."""

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmark import trial_name
from retry_errors import main


class RetryTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.source = Path(folder.name) / "original"
        self.output = Path(folder.name) / "retry"
        self.source.mkdir()
        self.args = ["--source", str(self.source), "--out", str(self.output), "--budget", "0.35"]

    def save(self, folder, number, status, **fields):
        path = folder / trial_name(number, "bf16", "with")
        path.write_text(json.dumps(dict(round=number, route="bf16", target="with", status=status,
                                        **fields)), encoding="utf-8")
        return path

    def test_dry_run_only_selects_cloud_errors_and_skips_existing_retry(self):
        self.save(self.source, 1, "error")
        self.save(self.source, 2, "running")
        self.save(self.source, 3, "complete", submitted=False)
        self.save(self.source, 4, "error")
        nested = self.source / "other"
        nested.mkdir()
        self.save(nested, 5, "error")
        self.output.mkdir()
        existing = self.save(self.output, 4, "running")
        with redirect_stdout(io.StringIO()) as printed, patch("retry_errors.run_pending") as run:
            self.assertEqual(main(self.args), 0)
            self.assertIn("1 of 2 cloud errors pending retry", printed.getvalue())
            run.assert_not_called()
        self.assertEqual(json.loads(existing.read_text())["status"], "running")

    def test_live_delegates_only_pending_error_and_accounts_only_retry_cost(self):
        self.save(self.source, 1, "error", usd=0.34)
        self.save(self.source, 2, "error", usd=0.32)
        self.save(self.source, 3, "complete", usd=0.30)
        self.output.mkdir()
        self.save(self.output, 2, "error", usd=0.03)
        before = {p.name: p.read_bytes() for p in self.source.glob("*.json")}
        with patch.dict("os.environ", OPENROUTER_API_KEY="fake"), patch(
            "retry_errors.run_pending", return_value=0
        ) as run:
            self.assertEqual(main([*self.args, "--live"]), 0)
            output, budget, slots, records, *_ = run.call_args.args
        self.assertEqual((output, budget, slots), (self.output.resolve(), 0.35, [(1, "bf16", "with")]))
        self.assertEqual(list(records), [trial_name(2, "bf16", "with")])
        self.assertEqual(next(iter(records.values()))["usd"], 0.03)
        self.assertEqual({p.name: p.read_bytes() for p in self.source.glob("*.json")}, before)

    def test_wrong_filename_and_same_output_are_rejected(self):
        bad = self.save(self.source, 1, "error")
        bad.rename(self.source / "other.json")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(self.args), 1)
        with self.assertRaises(SystemExit), patch("sys.stderr", io.StringIO()):
            main([*self.args, "--out", str(self.source)])
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
