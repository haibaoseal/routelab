"""Small exact fixtures for the standalone scheduling guard lifecycle."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import guard_lifecycle as g

FIT = ((0, 1, 1, 1), (0, 1, 3, 2), (0, 2, 4, 3))
LOW = ((0, 2, 2, 3), (0, 1, 2, 2), (1, 1, 2, 1))
HIGH = ((0, 2, 2, 3), (0, 1, 2, 2), (1, 1, 2, 5))
OTHER = ((0, 1, 1, 2), (3, 1, 4, 2))
GUARD = g.Model(2, ((0, 0, 0),))


class GuardLifecycleTests(unittest.TestCase):
    def test_first_match_no_double_count(self):
        self.assertEqual(g.schedule(FIT, g.Model()), (2, (0, 2, 1), 0, 2))
        both = g.Model(2, ((0, 0, 0), (1, 1, 1)))
        self.assertEqual(g.schedule(FIT, both), (3, (1, 2, 0), 2, 2))
        self.assertEqual(g.schedule(OTHER, both), (0, (0, 1), 0, 0))
        self.assertEqual(g.features([0, 1], LOW, 0), (False, True, True, True, False, True))
        scaled = tuple((r*3, p*3, d*3, w*5) for r, p, d, w in FIT)
        self.assertEqual(g.schedule(scaled, both), (45, (1, 2, 0), 2, 2))

    def test_cap_is_enforced_on_append_and_import(self):
        state = g.Model()
        for i in range(6):
            state = state.append((i, 1, 4))
        self.assertTrue(state.locked)
        with self.assertRaises(ValueError):
            state.append((0, 0, 0))
        with self.assertRaises(ValueError):
            g.Model(2, state.guards + ((0, 0, 0),))
        for rule in ((1, 0, 2), (1, 0, 3), (7, 1, 0), (0, 0, 1), (1, True, 0)):
            with self.assertRaises(ValueError):
                GUARD.append(rule)

    def test_strict_trigger_threshold(self):
        self.assertFalse(g.observe(GUARD, 3, 20).locked)
        self.assertFalse(g.observe(GUARD, 0, 0).locked)
        locked = g.observe(GUARD, 4, 20)
        self.assertTrue(locked.locked)
        self.assertTrue(g.observe(locked, 0, 100).locked)
        with self.assertRaises(ValueError):
            locked.append((1, 0, 1))

    def test_fold_to_unconditional_core(self):
        model, log = g.advance(GUARD, [FIT], [OTHER, LOW])
        self.assertEqual(log["status"], "folded")
        self.assertEqual(model, g.Model(1))
        self.assertIsNone(log["admission"])
        self.assertEqual(log["fold"]["validation"]["improved"], 1)
        self.assertEqual(g.schedule(LOW, model).hits, 0)

    def test_regression_or_old_repair_prevents_folding(self):
        for cases, replay in (([OTHER, HIGH], []), ([OTHER, LOW], [HIGH]), ([LOW, OTHER], [])):
            model, log = g.advance(GUARD, [FIT], cases, protected=replay)
            self.assertEqual(log["status"], "rollback_locked")
            self.assertEqual(model, g.Model(2, GUARD.guards, True))
        with self.assertRaises(ValueError):
            g.advance(GUARD, [FIT], [LOW, FIT])

    def test_restart_and_interrupted_atomic_write(self):
        with tempfile.TemporaryDirectory() as work:
            file = Path(work) / "model.json"
            g.save(file, GUARD)
            old, _ = g.step(file, [FIT], [OTHER, HIGH])
            self.assertEqual(g.load(file), old)
            self.assertTrue(old.locked)
            with patch.object(g.os, "replace", side_effect=OSError("simulated interruption")):
                with self.assertRaises(OSError):
                    g.step(file, [FIT], [OTHER, LOW])
            self.assertEqual(g.load(file), old)
            self.assertEqual(list(Path(work).iterdir()), [file])
            new, log = g.step(file, [FIT], [OTHER, LOW])
            self.assertEqual(log["status"], "folded")
            self.assertEqual(g.load(file), new)
            self.assertEqual(json.loads(file.read_text()), dict(core=1, guards=[], locked=False))

    def test_public_sequence_and_heldout_denominators(self):
        data = g.experiment()
        self.assertEqual(data["distinct_cases"], 16*24 + 2*240)
        self.assertEqual(len(data["rounds"]), 16)
        self.assertLessEqual(max(data["sizes"]), 6)
        self.assertIsNotNone(data["accepted"])
        for row in data["rounds"]:
            if row["before"]["locked"]:
                self.assertIsNone(row["admission"])
            if row["status"] == "rollback_locked":
                self.assertEqual(row["after"], row["fold"]["source"])
        for m in data["metrics"].values():
            self.assertEqual(m["repairable"] + m["old_pass"], m["n"])
            self.assertLessEqual(m["repaired"], m["improved_failed"])
            self.assertEqual(m["nonworse"], sum(a <= b for a, b in zip(m["cost"], m["baseline"])))


if __name__ == "__main__":
    unittest.main()
