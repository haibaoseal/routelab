"""Synthetic fixtures for the single-predictor HPC sensitivity."""
from io import StringIO
import unittest

from tools.trace_walltime import POLICIES, new_minutes, paired, rewrite, summarize


HEADER = "100 200 1 1\n100 4 4\n"
WORLD = HEADER + ("0 20 2 1 1 80 190 6 0 2\n"
                  "0 30 2 2 3 110 70 4 1 2\n"
                  "0 100 2 1 2 120 30 8 2 2\n"
                  "0 120 2 5 2 290 40 9 2 2\n")
CSV = ("id,submit,start,run,units,request,group\n"
       "9,120,290,40,2,600001,2\n"
       "6,20,80,190,2,61,2\n"
       "4,30,110,70,2,,2\n"
       "8,100,120,30,2,120,2\n")


def starts(late=200, control=120):
    return StringIO(" ".join(POLICIES)+"\n"+"80 "*6+"80\n"+"110 "*6+"110\n"
                    + f"{control} 120 120 120 120 120 120\n"
                    + f"190 {late} 190 190 190 190 190\n")


class TestWalltime(unittest.TestCase):
    def test_rounding_and_missing(self):
        self.assertEqual([new_minutes(v, 13) for v in
                          ("", "1", "60", "61", "600000", "600001")],
                         [13, 1, 1, 2, 10000, 10000])
        with self.assertRaises(ValueError):
            new_minutes("-1", 13)

    def test_id_join_and_warm_start(self):
        out = StringIO()
        roles = rewrite(StringIO(WORLD), StringIO(CSV), out)
        updated = out.getvalue().splitlines()[2:]
        self.assertEqual([int(r.split()[3]) for r in updated], [2,2,2,10000])
        self.assertEqual([int(r.split()[4]) for r in updated], [1,3,2,2])
        self.assertEqual(roles["live"]["new_excess_units_s"], 140)
        self.assertEqual(roles["pending"]["fallback"], 1)
        self.assertEqual(roles["test"]["clipped"], 1)

    def test_id_checks(self):
        for bad in (CSV+"8,100,120,30,2,120,2\n", CSV.replace("8,100", "12,100")):
            with self.assertRaises(ValueError):
                rewrite(StringIO(WORLD), StringIO(bad), StringIO())

    def test_censored_test_rows_only(self):
        rows = paired(StringIO(WORLD), StringIO(WORLD), starts(), starts(150))
        self.assertEqual(rows["history"], dict(n=2, total_wait_s=100, unstarted=1, p99_s=80))
        self.assertEqual(rows["median"]["easy"], rows["history"])
        self.assertEqual(rows["walltime"]["easy"], dict(n=2, total_wait_s=50, unstarted=0, p99_s=30))
        self.assertEqual(summarize(list(range(100)), 0)["p99_s"], 98)

    def test_control_or_other_field_changed(self):
        with self.assertRaises(ValueError):
            paired(StringIO(WORLD), StringIO(WORLD), starts(), starts(control=121))
        with self.assertRaises(ValueError):
            paired(StringIO(WORLD), StringIO(WORLD.replace("190 6", "195 6")), starts(), starts())


if __name__ == "__main__":
    unittest.main()
