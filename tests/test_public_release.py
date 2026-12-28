"""Public checks require no archived traces, online models or account configuration."""
import csv
import ctypes
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from engine.verify_packing import compare
from tools import compile_policy as policy, verify_summary as replay

ROOT = Path(__file__).resolve().parents[1]


class Metrics(unittest.TestCase):
    def test_html_table_and_research_headlines(self):
        self.assertEqual(replay.verify(), dict(normalized=2203911, evaluated=1100973, wins=5,
            k2_wait_change_pct=7.9, quota_conflicts=3105, pairs=56016, selected_vcs=44,
            selected_jobs=460477, fit_borrow5_change_pct=-65.12, delayed=6772,
            delayed_over_1h=1572, k2_minus_sjf_job_hours_at_5pct=183.2))

    def test_reject_missing_duplicate_and_changed_rows(self):
        d = json.loads((ROOT / "results/summary.json").read_bytes())
        with (ROOT / "results/stable.csv").open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        for bad in (rows[1:], rows + [rows[0]], [dict(rows[0], worse="42"), *rows[1:]]):
            with self.assertRaises(ValueError):
                replay.audit(d, bad)

    def test_packing_tie_is_not_a_success(self):
        result = compare({"Pair_high": [21, 2, 3], "control": [20, 2, 4]}, "control")
        self.assertEqual((result["wins"], result["ties"], result["losses"]), (1, 1, 1))
        self.assertEqual(result["p"], 7/8)


class Policy(unittest.TestCase):
    def test_regeneration(self):
        model = json.loads((ROOT / "policy/model.json").read_bytes())
        self.assertEqual(model, policy.DEFAULT)
        self.assertEqual(policy.source(model), (ROOT / "policy/rl_policy.cpp").read_text("utf8"))
        self.assertEqual((policy.TEMPLATE / "rl_policy.h").read_bytes(),
                         (ROOT / "policy/rl_policy.h").read_bytes())

    def test_no_untrusted_source_fragments_or_locked_rules(self):
        for change in ({"locked": True}, {"core": True}, {"core": "2;"},
                       {"guards": [[9, 0, 1]]}, {"guards": [[1, 1, 1]] * 2},
                       {"guards": [[0, 1, 2]]}, {"guards": [[i, 1, 0] for i in range(6)]},
                       {"command": "invalid"}):
            with self.assertRaises(ValueError):
                policy.source({**policy.DEFAULT, **change})

    @unittest.skipUnless(sys.platform == "linux" and shutil.which("g++") and shutil.which("clang++"),
                         "Linux with GCC and Clang")
    def test_cross_compiler_guarded_pick(self):
        model = dict(core=2, guards=[[1, 1, 0]], locked=False)
        cases = [{"jobs": [["A", 0, 3, 2, 2], ["B", 0, 1, 8, 1], ["C", 3, 4, 8, 2]]}]
        with tempfile.TemporaryDirectory() as td:
            output = Path(td) / "kernel"
            policy.emit(output, model)
            for compiler in ("g++", "clang++"):
                library = output / f"{compiler}.so"
                subprocess.run([compiler, "-std=c++17", "-O3", "-shared", "-fPIC",
                                output / "rl_policy.cpp", "-o", library], check=True)
                result = policy.verify(ctypes.CDLL(str(library)), model, cases)
                self.assertEqual(result["actions"], 3)
                self.assertGreater(result["hits"], 0)
