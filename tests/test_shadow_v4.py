"""Public SHADOW-04 evidence and deterministic synthetic C++17 replays."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from tools import verify_shadow_v4 as report

ROOT = Path(__file__).resolve().parents[1]


class SummaryTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads((ROOT / "results/shadow_v4.json").read_bytes())

    def test_report_and_published_comparisons(self):
        result = report.verify()
        self.assertEqual(result, {
            "batches": 86, "scenarios": 904, "policy_checks": 964, "files_compared": 774,
            "replayed_job_instances": 130090, "gate_vs_always_dynamic_pct": -11.49,
            "gate_vs_fit_pct": 0.86, "borrow_vs_fit_pct": -31.59, "delayed": 7101,
            "over_hour": [325, 284], "stable_over_hour": [201, 246],
        })
        gcc = self.data["latency"]["gcc"]
        self.assertEqual(sorted(r["p50_ns"] for r in gcc.values()), [45, 189, 207, 722])

    def test_gate_rejects_hindsight(self):
        self.data["traces"]["Saturn"]["selected"] = report.FIT
        with self.assertRaisesRegex(ValueError, "Dev gate"):
            report.audit(self.data)

    def test_thresholds_inclusive(self):
        for seconds, rate, winner in [(98, 5, "dynamic"), (99, 5, report.FIT), (98, 5.01, report.FIT)]:
            self.assertEqual(report.select_backfill({report.FIT: [100, 0], "dynamic": [seconds, rate]}), winner)

    def test_strata_reconcile(self):
        self.data["grid"][0][self.data["columns"].index("drift_wait_s")] += 1
        with self.assertRaisesRegex(ValueError, "strata"):
            report.audit(self.data)

    def test_reject_repeated_scenario(self):
        self.data["parity"][-1] = self.data["parity"][0]
        with self.assertRaisesRegex(ValueError, "action parity"):
            report.audit(self.data)

    def test_no_duplicate_grid_rows(self):
        self.data["grid"][1] = self.data["grid"][0]
        with self.assertRaisesRegex(ValueError, "duplicate policy"):
            report.audit(self.data)


@unittest.skipUnless(shutil.which("g++") and shutil.which("clang++"), "requires GCC and Clang")
class NativeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.work = Path(tmp.name)
        for file in ("routelab_shadow_policy.hpp", "routelab_shadow_cli.cpp"):
            shutil.copyfile(ROOT / "policy" / file, cls.work / file)
        cls.binaries = []
        for compiler in ("g++", "clang++"):
            out = cls.work / compiler
            subprocess.run([compiler, "-std=c++17", "-O3", "-Wall", "-Wextra", "-pedantic", "-Werror",
                            "routelab_shadow_cli.cpp", "-o", str(out)], cwd=cls.work, check=True)
            cls.binaries.append(out)

    def replay(self, source, name, args):
        versions = []
        for binary in self.binaries:
            prefix = self.work / (name + binary.name)
            raw = subprocess.check_output([binary, "replay", source, prefix, *args.split()], timeout=10)
            versions.append([raw] + [Path(str(prefix) + ext).read_bytes()
                                     for ext in (".starts", ".preemptions", ".extensions")])
        self.assertEqual(*versions)
        raw, *files = versions[0]
        return (json.loads(raw), *[f.decode().splitlines()[1:] for f in files])

    def test_borrow_floor_shifts_delay_to_the_lender(self):
        for floor, wait, starts in [(0, 99, [0, 100, 5]), (8, 6, [0, 1, 11])]:
            result, rows, pre, _ = self.replay(ROOT / "examples/shadow_v4.in", f"floor{floor}",
                                               f"kueue fit none 10 50 {floor} 100 0 none 1 lifo")
            self.assertEqual([int(r.split()[0]) for r in rows], starts)
            self.assertEqual(result["test_wait_s"], wait)
            self.assertFalse(pre)

    def test_drain_protection(self):
        snapshot = self.work / "decision.tsv"
        snapshot.write_text(
            "case now cap q busy other_q other_busy need rel_min bc floor lc\n"
            "draining 5000 64 64 32 0 8 8 5 0 0 100\n"
            "normal 5000 64 48 32 16 24 8 5 0 0 100\n", encoding="ascii")
        runs = [subprocess.check_output([b, "decide", snapshot], timeout=10) for b in self.binaries]
        self.assertEqual(*runs)
        self.assertEqual([r.split()[3] for r in runs[0].decode().splitlines()[1:]], ["0", "1"])

    def test_cumulative_and_segment_choices_diverge_after_resume(self):
        source = self.work / "synthetic.in"
        source.write_text(
            "0 3000 2 1\n0 16 4 12\n"
            "0 0 4 10 10 0 2000 1 2 a\n0 0 4 10 10 0 1000 2 2 a\n"
            "0 150 4 10 10 150 1000 3 2 a\n1 200 8 10 10 200 20 4 2 b\n"
            "1 250 8 10 10 250 20 5 2 b\n", encoding="ascii")
        for mode, second in [("lasmax", 2), ("lasmax_cum", 1)]:
            info, _, pre, _ = self.replay(source, mode, "kueue fit none 100 0 0 100 0 10 1 " + mode)
            self.assertEqual(info["all_preempted_unfinished"], 0)
            self.assertEqual([tuple(map(int, line.split()[:2])) for line in pre], [(200, 1), (250, second)])

    def test_benchmark_schema_and_invalid_sample_count(self):
        for binary in self.binaries:
            lines = subprocess.check_output([binary, "bench", "128"], timeout=10).splitlines()
            results = [json.loads(line) for line in lines]
            self.assertEqual({r["primitive"] for r in results}, set(
                json.loads((ROOT / "results/shadow_v4.json").read_bytes())["latency"]["gcc"]))
            for row in results:
                self.assertEqual((row["samples"], row["batch"]), (128, 8))
                self.assertLessEqual(row["p50_ns"], row["p95_ns"])
                self.assertLessEqual(row["p95_ns"], row["p99_ns"])
            self.assertNotEqual(subprocess.run([binary, "bench", "0"], capture_output=True).returncode, 0)
