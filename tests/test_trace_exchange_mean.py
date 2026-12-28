"""Post-hoc comparison on deterministic fixtures. No production logs required."""
from fractions import Fraction
import json
from pathlib import Path
import tempfile
import unittest

from tools import trace_exchange as ex
from tools import trace_exchange_mean as mean


class MeanExchangeTests(unittest.TestCase):
    def test_sample_variance_and_strict_boundary(self):
        a, b = ex.Visible("p", "a", 2, None), ex.Visible("p", "b", 2, None)
        model = {("p", "a", 2): mean.moments(2, 8, 34), ("p", "b", 2): mean.moments(2, 4, 8)}
        self.assertEqual(ex.estimate(model, a).variance_of_mean, Fraction(1))
        self.assertEqual(mean.decide(a, b, model), (True, False))
        model["p", "b", 2] = mean.moments(2, 2, 2)
        self.assertEqual(mean.decide(a, b, model), (True, True))
        self.assertEqual(mean.decide(b, a, model), (False, False))
        self.assertEqual(mean.decide(a, b, {}), (None, None))

    def test_outlier_and_frozen_cutoff(self):
        jobs = [ex.Job(i, 0, 0, t, 1, None, "a", "p") for i, t in enumerate([1]*19 + [81, 100, 200])]
        models, info = mean.fit(jobs, 100)
        medians, original = ex.calibrate(jobs, 100)
        self.assertEqual(info, original)
        self.assertEqual(info["used"], 20)
        visible = jobs[0].visible()
        self.assertEqual(ex.estimate(models, visible).mean, 5)
        self.assertEqual(ex.estimate(medians, visible)[1], 1)
        self.assertIsNone(ex.estimate(models, visible._replace(pool="other")))

    def test_refuses_changed_pairing_or_source(self):
        root = Path(__file__).resolve().parents[1] / ".tmp"
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as work:
            folder = Path(work)
            csv, original = folder/"sample.csv", folder/"sample.json"
            rows = [f"{i},0,0,{10 if i < 20 else 2},1,,{'a' if i < 20 else 'b'}" for i in range(40)]
            rows += ["40,20,22,10,1,,a", "41,21,32,3,1,,b"]
            rows += [f"{i},40,40,1,1,,b" for i in range(42, 80)]
            csv.write_text(",".join(ex.HEADER)+"\n"+"\n".join(rows)+"\n")
            data = ex.audit(csv)
            original.write_text(json.dumps(data))
            result = mean.audit(csv, original)
            self.assertTrue(result["post_hoc"])
            self.assertEqual(result["policies"]["mean"]["saved_s"], 7)
            self.assertEqual(result["policies"]["mean_guarded"]["harm_s"]["max"], 3)
            data["pairs"]["pair_sha256"] = "corrupted"
            original.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "pairing"):
                mean.audit(csv, original)
            csv.write_text(csv.read_text()+"81,51,51,3,1,,b\n")
            with self.assertRaisesRegex(ValueError, "source"):
                mean.audit(csv, original)
