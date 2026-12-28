import unittest
from fractions import Fraction as F

from engine.falsifier import (Tour, Pair, EProcess, SequentialTest, block, lock_direction,
                              alpha_for, within_tour_auc, NULL, SUPPORTED, FALSIFIED)


def plan(per_geometry=24):
    observations = [Tour(s, (2, 1), (0, 2)) for s in (32060, 32061)]
    return lock_direction(observations, slot=1, rule="a", feature="cost_a",
                          seeds=block(12, per_geometry), context="pilot")


class StatisticalTests(unittest.TestCase):
    def test_cost_mass_and_ties(self):
        self.assertEqual(within_tour_auc([3, 0, 1], [9, 1, 0]), F(9, 10))
        self.assertEqual(within_tour_auc([1, 1], [1, 0]), F(1, 2))
        self.assertIsNone(within_tour_auc([1, 1], [0, 0]))
        self.assertIsNone(within_tour_auc([1, 1], [1, 3]))
        with self.assertRaises(ValueError):
            within_tour_auc([2, 1], [-1, 1])

    def test_no_pooling_or_refitting(self):
        test = SequentialTest(plan(2))
        self.assertEqual(test.plan.sign, -1)
        for i, s in enumerate(test.plan.seeds):
            base = 1000*i
            test.observe(Pair(Tour(s, (base, base+1), (0, 1)), 7, 7))
        result = test.report()
        self.assertEqual(result["by_geometry"]["uniform"]["mean_locked_auc"], 0)
        self.assertEqual(result["univariate"], NULL)
        self.assertFalse(result["blacklist"])
        self.assertEqual(result["trace"][-1]["rank"]["e"], 0.25)

    def test_surgery_is_required_and_specific(self):
        for both in (False, True):
            test = SequentialTest(plan())
            for s in test.plan.seeds:
                test.observe(Pair(Tour(s, (2, 2), (0, 1)), 5 if both or s%2 else 2, 3))
            self.assertEqual(test.report()["univariate"], NULL)
            self.assertEqual(test.report()["blacklist"], [["a", "cost_a", "pilot"]] if both else [])
            self.assertEqual(test.report()["surgery"] == FALSIFIED, both)
        support = SequentialTest(plan())
        for s in support.plan.seeds:
            support.observe(Pair(Tour(s, (2, 1), (0, 1)), 2, 2))
        self.assertEqual(support.report()["univariate"], SUPPORTED)
        self.assertFalse(support.report()["blacklist"])

    def test_anytime_and_alpha(self):
        e = EProcess()
        self.assertEqual(e.update(1), F(2, 3))
        self.assertEqual(e.update(-1), F(2, 3))
        self.assertEqual(e.value, F(3, 4))
        with self.assertRaises(ValueError):
            e.update(2)
        self.assertEqual(sum(alpha_for(i) for i in range(1, 101)), F(1, 101))

    def test_no_lookahead_or_duplicate(self):
        test = SequentialTest(plan(1))
        first, second = test.plan.seeds
        for sid in (second, 32020, 34020):
            with self.assertRaises(ValueError):
                test.observe(Pair(Tour(sid, (1,), (0,)), 4, 4))
        row = Pair(Tour(first, (1,), (0,)), 4, 4)
        test.observe(row)
        with self.assertRaises(ValueError):
            test.observe(row)
        with self.assertRaises(ValueError):
            block(500, 1)
        self.assertTrue(set(block(3, 3)).isdisjoint(block(4, 3)))
        with self.assertRaises(ValueError):
            lock_direction([Tour(33010, (1,), (0,))], slot=1, rule="b", feature="cost_a",
                           seeds=(33000, 33001), context="pilot")
