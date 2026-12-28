from itertools import permutations
from random import Random
import unittest
from engine.ftlc_runner import FTLC_DEFAULT_PATH

from engine.obfuscated_routing import Instance, verify, double_bridge, _moves, classic, WEIGHT
from engine.execution_router import ExecutionRouter
from prototypes.cf_popper_v03_d2.ast_dsl import SEED_AST


class AngleTests(unittest.TestCase):
    def test_independent_and_closing_angle(self):
        pts = [(0,0), (1,0), (2,0), (2,1), (2,2), (1,2), (0,2), (0,1)]
        t = tuple(range(8))
        self.assertEqual(verify(pts, t, 8+4*WEIGHT), 8+4*WEIGHT)
        for bad in [t[:-1], t[1:]+(0,), (False,)+t[1:], t[:-1]+(0,)]:
            with self.assertRaises(ValueError):
                verify(pts, bad, 8+4*WEIGHT)
        with self.assertRaises(ValueError):
            verify(pts, t, 8+3*WEIGHT)

    def test_exact_regrets_vs_enumeration(self):
        for seed in [32080, 32081]:
            p = Instance("train_discover", seed, n=8)
            mins = {}
            for perm in permutations(range(1, 8)):
                t = (0,) + perm
                cost = p.cost(t)
                for i in range(8):
                    e = tuple(sorted((t[i-1], t[i])))
                    mins[e] = min(mins.get(e, cost), cost)
            opt, regrets = p.regrets()
            self.assertEqual(opt, min(mins.values()))
            for i, u in enumerate(p.initial):
                v = p.initial[(i+1) % 8]
                self.assertEqual(opt + regrets[i], mins[tuple(sorted((u, v)))])
            self.assertEqual(p.forced_opt(2, 1), p.forced_opt(1, 2))
            alt_opt, alt_regrets = p.regrets("nn")
            self.assertEqual(opt, alt_opt)
            for i, u in enumerate(p.nearest):
                v = p.nearest[(i+1) % 8]
                self.assertEqual(opt + alt_regrets[i], mins[tuple(sorted((u, v)))])

    @unittest.skipUnless(FTLC_DEFAULT_PATH.is_file(), "optional FTLC 0.4.26 native test")
    def test_baselines_and_actual_abi(self):
        with ExecutionRouter() as router:
            for seed in (32082, 32083):
                p = Instance("train_discover", seed)
                self.assertEqual(sum(x[0] for x in p.features(p.initial)), 2*p.initial_cost)
                gls = p.solve(steps=5)
                self.assertEqual(gls, p.solve(steps=5, scorer=router.scorer(SEED_AST)))
                self.assertEqual(gls, p.solve(steps=5, scorer=classic))
                for sol in (gls, p.solve("ils", steps=5)):
                    verify(p.points, sol.tour, sol.cost)
                    self.assertLessEqual(sol.cost, p.initial_cost)
                    self.assertTrue(all(p.cost(t) >= sol.cost for i in range(p.n)
                                        for t in _moves(sol.tour, i)))

    def test_strict_splits(self):
        for split, sid in [("train_falsify", 32000), ("train_discover", 34000),
                           ("holdout", 32000), ("validation", 35000), ("validation", True)]:
            with self.assertRaises(ValueError):
                Instance(split, sid)
        with self.assertRaises(ValueError):
            Instance("validation", 34082).regrets()

    def test_double_bridge_and_neighborhood(self):
        def edges(t):
            return {frozenset((x, t[i-1])) for i, x in enumerate(t)}
        for n in range(8, 17):
            t = tuple(range(n))
            for j in range(25):
                u = double_bridge(t, Random(32410+j))
                cuts = edges(t) - edges(u)
                self.assertEqual((len(cuts), len(set.union(set(), *cuts))), (4, 8))
                self.assertEqual(sorted(u), list(t))
            self.assertTrue(all(alt[0] == 0 and tuple(sorted(alt)) == t
                                for i in range(n) for alt in _moves(t, i)))
