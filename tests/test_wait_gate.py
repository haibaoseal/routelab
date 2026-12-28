"""Contract, edge cases and negative controls for the paired wait gate."""

import csv
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import tempfile
import unittest

from tools import wait_gate as gate

LIMITS = gate.Limits(200, 50, 86400)
FLAGS = [
    "--max-delayed-bp",
    "200",
    "--max-over-hour-bp",
    "50",
    "--max-delay-s",
    "86400",
]


class GateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name) / "base.csv"
        self.candidate = self.base.with_name("candidate.csv")
        self.original = [
            ["cluster", "queue", "01", 1, 100, 70],
            ["cluster", "queue", "02", 1, 100, ""],
        ]
        self.write(self.base, self.original)

    @staticmethod
    def write(path, rows):
        with path.open("w", encoding="utf8", newline="") as f:
            csv.writer(f).writerows([gate.HEADER, *rows])

    def pair(self):
        return gate.pair_csv(self.base, self.candidate)

    def test_pair_review_and_censored_start(self):
        self.write(
            self.candidate, [self.original[0], ["cluster", "queue", "02", 1, 100, 81]]
        )
        result = gate.decide(self.pair(), LIMITS)
        self.assertEqual((result["decision"], result["saved_s"]), ("review", 19))
        self.assertEqual(result["totals"]["baseline_unstarted"], 1)
        self.assertEqual(result["clusters"]["cluster"]["p99_s"], 80)
        self.assertNotIn("job_id", json.dumps(result))

    def test_empty_or_misaligned_cohorts_refused(self):
        first, second = self.original
        for data in (
            [first],
            [first, first],
            [second, first],
            [first, second, second],
            [first, ["cluster", "other", "02", 1, 100, 90]],
            [first, ["cluster", "queue", "02", 1, 101, 90]],
            [first, ["cluster", "queue", "02", 2, 100, 90]],
            [first, ["cluster", "queue", "02", 1, 100, 101]],
            [first, ["cluster", "queue", "02", 1, 100, 0]],
        ):
            self.write(self.candidate, data)
            with self.assertRaises(ValueError):
                self.pair()
        self.write(self.candidate, [])
        self.write(self.base, [])
        with self.assertRaises(ValueError):
            self.pair()

    def test_strict_limits_and_one_hour_boundary(self):
        cohort = gate.Cohort(20000)
        cohort.add("q", 0, 20000, 10000, 0)
        cohort.add("q", 0, 20000, 0, 3600)
        g = {"x": cohort.stats()}
        self.assertEqual(g["x"]["over_hour"], 0)
        self.assertEqual(
            gate.decide(g, gate.Limits(5000, 0, 3600))["decision"], "review"
        )
        self.assertEqual(gate.decide(g, gate.Limits(4999, 0, 3600))["decision"], "hold")
        with self.assertRaises(ValueError):
            gate.Limits(1, 2, 3)

    def test_local_loss_cannot_hide_behind_other_queues(self):
        cohort = gate.Cohort(20000)
        cohort.add("large", 0, 20000, 10000, 0)
        cohort.add("small", 0, 20000, 0, 3601)
        result = gate.decide({"x": cohort.stats()}, gate.Limits(10000, 0, 3600))
        self.assertGreater(result["saved_s"], 0)
        self.assertEqual(
            result["failed_checks"]["x"], ["queue_regression", "over_hour", "max_delay"]
        )

    def test_tie_is_hold(self):
        self.write(self.candidate, self.original)
        self.assertTrue(gate.decide(self.pair(), LIMITS)["no_net_gain"])

    def test_recorded_cluster_harm(self):
        g = gate.published("fit_5")
        report = gate.decide(g, LIMITS)
        self.assertEqual(report["totals"]["jobs"], 460477)
        self.assertEqual(report["totals"]["max_delay_s"], 172300)
        self.assertEqual(
            report["failed_checks"],
            {"Saturn": ["delayed", "max_delay"], "Venus": ["over_hour"]},
        )
        self.assertEqual(report["decision"], "hold")

    def test_cli_status_contract(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(gate.main(["--published", "fit_5", *FLAGS]), 1)
        self.assertEqual(json.loads(out.getvalue())["decision"], "hold")
        with redirect_stderr(io.StringIO()):
            self.assertEqual(gate.main(["--published", "unknown", *FLAGS]), 2)
        self.write(
            self.candidate, [["cluster", "queue", "01", 1, 100, 4], self.original[1]]
        )
        with redirect_stdout(io.StringIO()):
            self.assertEqual(
                gate.main(["--pair", str(self.base), str(self.candidate), *FLAGS]), 0
            )

    def test_unstarted_and_p99_checked_locally(self):
        cohort = gate.Cohort(100)
        cohort.add("a", 0, 100, 80, 0)
        cohort.add("a", 0, 100, 70, 100)
        report = gate.decide({"x": cohort.stats()}, gate.Limits(10000, 10000, 100))
        self.assertEqual(report["failed_checks"]["x"], ["p99", "unstarted"])
