"""Regression and integrity tests for H11 (exact micro-worlds, merge-loss generation, FTLC parity)."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
import unittest
from engine.ftlc_runner import FTLC_DEFAULT_PATH

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.execution_router import ExecutionRouter  # noqa: E402
from engine import h11_generate as gen  # noqa: E402
from engine import h11_pack as pack  # noqa: E402
from engine import h11_space as space  # noqa: E402



class TestH11ExactWorlds(unittest.TestCase):
    def test_h11a_c10_h5_exact_numbers_and_merge_loss(self) -> None:
        w = space.world(10, 5)
        self.assertEqual(w["n"], 9)
        self.assertEqual(w["action_denominator"], 6 ** 5)
        self.assertEqual(w["loss_denominator"], 9 * (6 ** 5))
        self.assertEqual(w["tight_classes"], 6)
        self.assertEqual(w["intervention_classes"], 9)
        # States 0..6 prefer tight (0), states 7..8 prefer open-new (2)
        self.assertEqual(w["optimal_actions"], [0, 0, 0, 0, 0, 0, 0, 2, 2])
        # Minimum nonzero pair merge-loss is between state 6 (3,5) and state 7 (3,6): 28 / (9 * 7776)
        edge_map = {(i, j): loss for loss, i, j in w["edges"]}
        self.assertEqual(edge_map[(6, 7)], 28)
        # Control tree extra cost: depth 0 = 270, depth 1 = 34, depth 2 = 0 (raw); depth 1 = 0 (translated)
        self.assertEqual([r["control_extra"] for r in w["raw"][:3]], [270, 34, 0])
        self.assertEqual([r["control_extra"] for r in w["translated"][:3]], [270, 0, 0])
        # Sensor s-only floor cannot beat constant tight action (270)
        self.assertEqual(w["sensor_s_only_floor"], 270)


class TestH11PackingAndCausality(unittest.TestCase):
    def test_o4_anchor_exact_and_no_future_leakage(self) -> None:
        insts = pack.panel("dry", 0)
        for inst in insts:
            k, assign, events = pack.python_play(pack.O4, inst, trace=True)
            self.assertEqual(assign, pack.o4_ref(inst))
            self.assertEqual(k, max(assign) + 1)
            # Causality check: perturbing suffix weights strictly after step t must NOT change prefix assign[:t+1] or x
            if events:
                ev = events[len(events) // 2]
                t = ev["t"]
                if t + 1 < len(inst.weights):
                    mod_w = list(inst.weights[: t + 1]) + [inst.capacity] * (len(inst.weights) - t - 1)
                    inst2 = pack.case(inst.capacity, mod_w, "manual", inst.seed)
                    _, assign2, events2 = pack.python_play(pack.O4, inst2, trace=True)
                    self.assertEqual(assign[: t + 1], assign2[: t + 1])
                    ev2 = next(e for e in events2 if e["t"] == t)
                    self.assertEqual(ev["x"], ev2["x"])
                    self.assertEqual(ev["node"], ev2["node"])
                    self.assertEqual(ev["chosen"], ev2["chosen"])

    def test_tree_validation_and_bounds(self) -> None:
        self.assertEqual(pack.check(pack.O4), (2, ()))
        t1 = pack.split_rule(pack.O4, (0, 2, 100, 0))
        self.assertEqual(t1, (2, ((0, 2, 100, 0),)))
        # Invalid target node (node 1 not live when root==0)
        with self.assertRaises(ValueError):
            pack.check((0, ((1, 0, 100, 0),)))
        # Exceeding depth 6
        with self.assertRaises(ValueError):
            pack.check((2, ((0, 0, 10, 0),) * 7))
        # Out-of-range cut or feature
        with self.assertRaises(ValueError):
            pack.check((2, ((0, 16, 10, 0),)))
        with self.assertRaises(ValueError):
            pack.check((2, ((0, 0, 6001, 0),)))

    def test_dev_namespace_isolated_from_formal_blind_pool(self) -> None:

        with self.assertRaises(ValueError):
            pack.panel("blind", 0)
        with self.assertRaises(ValueError):
            pack.panel("eval", 1000)
        p0 = pack.panel("eval", 0)
        p1 = pack.panel("eval", 1)
        self.assertEqual(len(p0), 128)
        self.assertNotEqual([x.weights for x in p0], [x.weights for x in p1])

    @unittest.skipUnless(FTLC_DEFAULT_PATH.is_file(), "optional FTLC 0.4.26 native test")
    def test_ftlc_kernel_parity_and_counterfactual_invariants(self) -> None:
        insts = pack.panel("probe", 251, 0)[:6]
        t_deep = pack.split_rule(pack.split_rule(pack.O4, (0, 2, 75, 0)), (1, 1, 500, 1))
        with ExecutionRouter() as rt:
            k = pack.Kernel(rt)
            self.assertTrue(k.audit["facts_passed"])
            # Parity across BF, SAFE, O4, and multi-split tree
            k.run([pack.BF, pack.SAFE, pack.O4, t_deep], insts, diff=True)
            # Counterfactual measurement invariants:
            # 1) Exact prefix & exact ordered suffix shared by T and P branches
            # 2) Shadow 8 trials never affect d, pairs(), rank_pairs(), or synthesize()
            rows = gen.measure(k, pack.O4, insts, ("unit", 251, 0))
            self.assertGreater(len(rows), 0)
            for row in rows:
                costs = row["costs"]
                self.assertEqual(len(costs), 2 * (gen.TRIALS + gen.SHADOW))
                ds = [a - b for a, b in zip(costs[::2], costs[1::2])]
                self.assertEqual(row["d"], sum(ds[: gen.TRIALS]))
                self.assertEqual(row["shadow"], sum(ds[gen.TRIALS :]))

            # Verify exact merge-loss formula min(-d_u, d_v) and separating split correctness
            all_edges, high_edges = gen.rank_pairs(rows)
            self.assertGreater(len(all_edges), 0)
            for loss, u, v in all_edges:
                self.assertLess(rows[u]["d"], 0)
                self.assertGreater(rows[v]["d"], 0)
                self.assertEqual(rows[u]["node"], rows[v]["node"])
                self.assertNotEqual(rows[u]["episode"], rows[v]["episode"])
                self.assertEqual(loss, min(-rows[u]["d"], rows[v]["d"]))
                sp = gen.separating(rows, (loss, u, v), pack.rng("sep-test", u, v))
                self.assertEqual(gen.act(sp, rows[u]), 0)
                self.assertEqual(gen.act(sp, rows[v]), 1)

            # High pool mean merge-loss >= uniform pool mean merge-loss
            self.assertGreaterEqual(
                sum(e[0] for e in high_edges) / len(high_edges),
                sum(e[0] for e in all_edges) / len(all_edges),
            )

            # Mutating shadow values + tail costs beyond TRIALS must leave synthesize() 100% bit-identical for ALL 5 arms
            rows_mut = copy.deepcopy(rows)
            for row in rows_mut:
                row["shadow"] = -999999
                row["costs"] = row["costs"][: 2 * gen.TRIALS] + [999] * (2 * gen.SHADOW)
            for arm in gen.ARMS:
                opts1, info1 = gen.synthesize(rows, arm, ("synth-test", arm))
                opts2, info2 = gen.synthesize(rows_mut, arm, ("synth-test", arm))
                self.assertEqual(len(opts1), gen.WIDTH)
                self.assertEqual(opts1, opts2)
                self.assertEqual(info1, info2)
