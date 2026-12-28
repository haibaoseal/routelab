"""Deterministic tiny exchange tests. No real logs or network needed."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tools import trace_exchange as ex


def job(i, sub, start, duration, width=2, req=None, group="g", pool="p"):
    return ex.Job(i, sub, start, duration, width, req, group, pool)


def occupancy(jobs, swaps):
    starts = [j.start for j in jobs]
    for i, j in swaps:
        starts[j] = jobs[i].start
        starts[i] += jobs[j].run
    return [sum(j.units for start, j in zip(starts, jobs) if start <= t < start+j.run)
            for t in range(max(j.end for j in jobs)+1)]


class ExchangeTests(unittest.TestCase):
    def test_greedy_pairs_no_reuse_and_parallel_curves(self):
        jobs = [job(1, 0, 2, 4), job(2, 1, 4, 2), job(3, 2, 6, 4),
                job(4, 4, 6, 2), job(5, 6, 10, 2)]
        pairs, edges = ex.match(jobs)
        self.assertEqual(edges, 4)
        self.assertEqual(pairs, [(0, 2), (1, 3)])
        self.assertEqual(ex.serial_subset(jobs, pairs), [(0, 2)])
        self.assertEqual(occupancy(jobs, []), occupancy(jobs, pairs))
        with self.assertRaises(ValueError):
            ex.compare(jobs, pairs + [(2, 4)], {})

    def test_no_outcome_optimization(self):
        a = job(1, 0, 3, 8)
        for long, short in ((50, 1), (1, 50)):
            b, c = job(2, 1, 11, long), job(3, 2, 11, short)
            self.assertEqual(ex.match([a, b, c]), ([(0, 1)], 2))

    def test_width_vc_zero_gap_and_submission_are_required(self):
        a = job(1, 0, 2, 5)
        for other in (job(2, 2, 8, 1), job(2, 2, 6, 1), job(2, 3, 7, 1),
                      job(2, 2, 7, 1, width=3), job(2, 2, 7, 1, pool="x"),
                      job(2, 2, 7, 1, pool=None)):
            self.assertEqual(ex.match([a, other]), ([], 0))
            with self.assertRaises(ValueError):
                ex.certify(a, other)

    def test_strict_cutoff_and_group_support(self):
        jobs = [job(i, 0, 0, 10, group="a") for i in range(20)]
        jobs += [job(i+20, 0, 0, 2, group="b") for i in range(20)]
        jobs.extend((job(41, 0, 80, 20), job(42, 0, 99, 20), job(43, 0, 0, 5, pool=None)))
        model, train = ex.calibrate(jobs, 100)
        self.assertEqual((train["completed"], train["used"], train["latest_end"]), (41, 40, 10))
        a, b = jobs[0].visible(), jobs[20].visible()
        self.assertEqual(ex.decide(a, b, model), dict(request=None, predicted=True, guarded=True))
        self.assertIsNone(ex.estimate(model, b._replace(pool="unseen")))
        self.assertFalse(hasattr(a, "run"))
        self.assertFalse(hasattr(b, "start"))

    def test_guard_abstains_on_overlap_or_equal_boundary(self):
        a = ex.Visible("p", "a", 2, 100)
        b = ex.Visible("p", "b", 2, 150)
        model = {("p", "a", 2): (4, 9, 12), ("p", "b", 2): (2, 3, 4)}
        self.assertEqual(ex.decide(a, b, model), dict(request=False, predicted=True, guarded=False))

    def test_wait_accounting_can_lose_even_when_request_is_shorter(self):
        jobs = [job(1, 0, 2, 5, req=10), job(2, 2, 7, 20, req=2),
                job(3, 2, 10, 3, req=5), job(4, 5, 13, 1)]
        pairs, _ = ex.match(jobs)
        p = ex.compare(jobs, pairs, {})["policies"]
        self.assertEqual((p["request"]["saved_s"], p["request"]["unavailable"]), (-15, 1))
        self.assertEqual(p["request"]["benefit_s"]["sum"], 5)
        self.assertEqual(p["request"]["harm_s"]["p99"], 20)
        self.assertEqual(p["request"]["wait_s"]["n"], 4)
        self.assertEqual(p["oracle"]["saved_s"], 2)
        self.assertEqual(p["history"]["saved_s"], 0)
        self.assertIsNone(p["guarded"]["harm_s"]["p99"])

    def test_cli_sorted_split_width_filter_and_estimates(self):
        root = Path(__file__).resolve().parents[1] / ".tmp"
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as work:
            folder = Path(work)
            path = folder/"fixture.csv"
            rows = ["10,2,8,2,1,1,a", "2,2,4,4,1,8,a", "3,2,8,1,1,1,a",
                    "1,2,8,8,1,4,b", "4,0,0,1,1,1,g", "5,0,0,1,1,1,g",
                    "6,0,0,1,1,1,g", "7,3,8,1,1,1,a"]
            path.write_text(",".join(ex.HEADER)+"\n"+"\n".join(rows)+"\n")
            path.with_suffix(".requested.tsv").write_text("id\trequested\n"+"".join(
                f"{i}\t{2 if i == 3 else 1}\n" for i in (1, 2, 3, 4, 5, 6, 7, 10)))
            path.with_suffix(".estimated.tsv").write_text("id\n5\n7\n")
            subprocess.check_output([sys.executable, "-B", ex.__file__, str(path), "--out", work])
            data = json.loads((folder/"fixture.json").read_text())
            self.assertEqual(data["split"]["cutoff"], 2)
            self.assertEqual(data["split"]["train"], 3)
            self.assertEqual(data["split"]["test"], 3)
            self.assertEqual(data["split"]["eligible_resource"], 2)
            self.assertEqual(data["policies"]["request"]["saved_s"], 2)
            self.assertTrue((folder/"summary.md").exists())

    def test_distribution_tail_uses_nearest_rank(self):
        self.assertEqual(ex.stats(range(1, 101)), dict(n=100, sum=5050, p50=50, p95=95, p99=99, max=100))
