"""Exact regression fixtures, independent of the campaign and compiler."""
from fractions import Fraction
import json
from pathlib import Path
import subprocess
import sys
import unittest

from tools.decision_witness import build_witness


class DecisionWitnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = build_witness()
        cls.worlds = cls.data["worlds"]
        cls.dynamic = cls.data["dynamic"]

    def test_cli_json(self):
        path = Path(__file__).resolve().parents[1] / "tools" / "decision_witness.py"
        stdout = subprocess.check_output([sys.executable, "-B", str(path)], text=True)
        self.assertEqual(json.loads(stdout), self.data)

    def test_hidden_weight_and_baseline_recovery(self):
        low, high = self.worlds["1"], self.worlds["5"]
        self.assertEqual(low["visible"], high["visible"])
        self.assertEqual(low["visible"], {
            "t": 0, "jobs": {"A": [0, 2, 2, 3], "B": [0, 1, 2, 2]},
            "features": [False, True, True, True, False, True]})
        self.assertEqual(low["jobs"]["C"], [1, 1, 2, 1])
        self.assertEqual(high["jobs"]["C"], [1, 1, 2, 5])
        self.assertEqual(low["paths"], {"base": "ABC", "first": "BAC"})
        self.assertEqual(high["paths"], {"base": "ACB", "first": "BCA"})

    def test_all_orders_and_waits(self):
        expected = [
            [(4, 16), (5, 17), (5, 15), (6, 16), (12, 24), (11, 23)],
            [(12, 32), (9, 29), (13, 31), (6, 24), (12, 32), (11, 31)],
            [(0, 17), (2, 18), (1, 16), (3, 15), (4, 17), (3, 16)],
        ]
        for case, pairs in zip([self.worlds["1"], self.worlds["5"], self.dynamic], expected, strict=True):
            rows = case["orders"]
            self.assertEqual(sorted(rows), ["ABC", "ACB", "BAC", "BCA", "CAB", "CBA"])
            self.assertEqual([(rows[o]["wt"], rows[o]["wc"]) for o in sorted(rows)], pairs)
            waiting = [o for o in sorted(rows) if not rows[o]["non_delay"]]
            self.assertEqual(waiting, [] if case is self.dynamic else ["CAB", "CBA"])
        self.assertEqual(self.worlds["5"]["orders"]["CBA"]["completion"], [2, 3, 5])

    def test_joint_thresholds_from_best_continuations(self):
        limits = self.data["thresholds"]
        self.assertEqual(limits["difference_A_minus_B"], {"1": [-1, 1], "5": [3, 5]})
        self.assertEqual(Fraction(limits["q_at_lambda0"]), Fraction(1, 4))
        self.assertEqual(Fraction(limits["lambda_at_z1"]), 1)
        self.assertEqual(Fraction(limits["fee_at_q_half_lambda0"]), Fraction(1, 2))
        self.assertEqual(Fraction(limits["fee_peak_lambda0"]), Fraction(3, 4))
        for lam in (0, Fraction(1, 2), 1, 2):
            def best(world, action):
                return min(row["wt"] + lam*row["wc"] for order, row in world["orders"].items()
                           if row["non_delay"] and order.startswith(action))

            a, b = (best(self.worlds["1"], j) for j in "AB")
            c, d = (best(self.worlds["5"], j) for j in "AB")
            for q in (0, Fraction(1, 12), Fraction(1, 4), Fraction(1, 2), 1):
                first_a, first_b = (1-q)*a + q*c, (1-q)*b + q*d
                informed = (1-q)*min(a, b) + q*min(c, d)
                self.assertEqual(first_a-first_b, 4*q-1 + (1+4*q)*lam)
                self.assertEqual(min(first_a, first_b)-informed,
                                 max(0, min(q*(3+5*lam), (1-q)*(1-lam))))

    def test_dynamic_reversal(self):
        self.assertEqual(self.dynamic["paths"], dict(base="ACB", first="BAC", second="ABC", persistent="BCA"))
        self.assertEqual(self.dynamic["gains"], dict(first=1, second=2, persistent=-1))
        self.assertEqual((self.dynamic["additive_gain"], self.dynamic["actual_gain"]), (3, -1))

    def test_independent_and_combined_units(self):
        checks = self.data["checks"]
        self.assertEqual(checks["scale_factors"], [[2, 1], [1, 2], [3, 5]])
        self.assertEqual(checks["scaled_orders"], 3*3*6)
        self.assertEqual(checks["scaled_paths"], 3*(2+2+4))
        self.assertTrue(checks["same_visible"] and checks["optimal_continuations"])


if __name__ == "__main__":
    unittest.main()
