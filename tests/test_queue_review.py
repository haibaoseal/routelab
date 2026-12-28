"""Offline CLI, hostile labels, queue masking and old gate compatibility."""

import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from tools import queue_review as q
from tools import wait_gate as w

ROOT = Path(__file__).resolve().parents[1]
LIMITS = w.Limits(200, 50, 86400)
BASE = ROOT / "examples/queues-base.csv"
NEW = ROOT / "examples/queues-trial.csv"
FLAGS = [
    "--max-delayed-bp",
    "200",
    "--max-over-hour-bp",
    "50",
    "--max-delay-s",
    "86400",
]


class QueueReview(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)

    def write(self, name, jobs):
        file = self.d / name
        with file.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(w.HEADER)
            writer.writerows(jobs)
        return file

    def test_cluster_misses_interactive_tail(self):
        report = q.review(BASE, NEW, LIMITS)
        old = w.decide(w.pair_csv(BASE, NEW), LIMITS)
        self.assertEqual(report["cluster_gate"], old)
        self.assertEqual((old["decision"], old["saved_s"]), ("review", 6700))
        self.assertEqual(report["decision"], "hold")
        self.assertEqual(report["failed_queues"], 1)
        first = report["queues"][0]
        self.assertEqual(first["queue"], "interactive")
        self.assertEqual(first["checks"], ["p99", "delayed"])
        self.assertEqual(first["metrics"]["p99_s"], 200)
        self.assertNotIn("R100", json.dumps(report))

    def test_no_gain_and_perfectly_neutral_queue(self):
        base = self.write(
            "original", [["X", "a", "1", 0, 9, 8], ["X", "b", "2", 0, 9, ""]]
        )
        trial = self.write(
            "trial", [["X", "a", "1", 0, 9, 6], ["X", "b", "2", 0, 9, ""]]
        )
        self.assertEqual(q.review(base, trial, LIMITS)["decision"], "review")
        self.assertEqual(q.review(base, base, LIMITS)["decision"], "hold")
        self.assertEqual(
            q.review(base, trial, LIMITS)["queues"][1]["metrics"]["unstarted"], 1
        )

    def test_cluster_boundaries_and_escaping(self):
        rows = [
            [name, "<img src=x> @TOTAL@", "sensitive", 1, 10, 8] for name in ("X", "Y")
        ]
        file = self.write("input", rows)
        result = q.review(file, file, LIMITS)
        self.assertEqual(len(result["queues"]), 2)
        page = q.render(result)
        self.assertNotIn("<img", page)
        self.assertNotIn("sensitive", page)
        self.assertIn("&lt;img src=x&gt; @TOTAL@", page)
        self.assertIn("default-src 'none'", page)

    def test_cli_input_failures_and_exclusive_export(self):
        page = self.d / "report.html"
        out, err = io.StringIO(), io.StringIO()
        bad = self.write("input", [["X", "Y", "secret", 1, 10, 8]])
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(
                q.main([str(BASE), str(bad), *FLAGS, "--html", str(page)]), 2
            )
            self.assertFalse(page.exists())
            self.assertNotIn("secret", err.getvalue())
            args = [str(BASE), str(NEW), *FLAGS, "--html", str(page)]
            self.assertEqual(q.main(args), 1)
            before = page.read_bytes()
            self.assertEqual(q.main(args), 2)
            self.assertEqual(page.read_bytes(), before)
        self.assertEqual(json.loads(out.getvalue())["decision"], "hold")

    def test_changed_cutoff_same_cluster_different_queues(self):
        f = self.write("input", [["X", "A", "1", 1, 10, 2], ["X", "B", "2", 1, 11, 5]])
        with self.assertRaises(ValueError):
            q.review(f, f, LIMITS)
