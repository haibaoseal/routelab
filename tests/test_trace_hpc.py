"""Small synthetic SWF cases, no network or production files required."""
from io import StringIO
import unittest

from tools.trace_hpc import audit_overlap, convert


def record(t=0, wait=1, run=7, units=2, asks=3, request=9, status=1, user=98):
    return f"999 {t} {wait} {run} {units} -1 -1 {asks} {request} -1 {status} {user} -1 -1 -1 -1 -1 -1\n"


def read(lines):
    out, widths = StringIO(), StringIO()
    stats = convert(lines, out, 4, widths)
    return stats, out.getvalue(), widths.getvalue()


class TraceTest(unittest.TestCase):
    def test_status_and_order(self):
        m, text, tsv = read(["; MaxProcs: 4\n", record(status=0), record(run=0),
                             record(status=5, user=24, asks=1), record(t=1, status=-1)])
        self.assertEqual(text, "id,submit,start,run,units,request,group\n"
                         "1,0,1,7,2,9,1\n3,0,1,7,2,9,2\n4,1,2,7,2,9,1\n")
        self.assertEqual(tsv, "id\trequested\n1\t3\n3\t1\n4\t3\n")
        self.assertEqual(m["kept_status"], {0:1, 5:1, -1:1})
        self.assertEqual(m["kept_processors"], {"allocated_more":1, "allocated_less":2})
        self.assertEqual(m["header"]["MaxProcs"], "4")

    def test_missing_not_filled(self):
        m, text, tsv = read([record(asks=-1, request=-1, user=-1), record(request=1)])
        self.assertIn("1,0,1,7,2,,\n", text)
        self.assertEqual(tsv, "id\trequested\n1\t\n2\t3\n")
        self.assertEqual(m["requested_missing"], 1)
        self.assertEqual(m["kept_request_vs_run"], {"unknown":1, "overrun":1})

    def test_exclusions_are_not_double_counted(self):
        m, _, _ = read([record(run=-1, units=-1), record(wait=-1), record(units=5),
                        record(t=-1), record(run=0), record(units=0), record()])
        self.assertEqual((m["raw_rows"], m["rows"], m["dropped"]), (7, 1, 6))
        self.assertEqual(m["first_exclusion"]["allocation_nonpositive"], 1)
        self.assertEqual(m["all_exclusion_flags"]["allocation_nonpositive"], 2)
        self.assertEqual(m["first_exclusion"]["over_capacity"], 1)

    def test_tie_and_overcommit(self):
        m, _, _ = read([record(wait=0, run=1, units=4), record(t=1, wait=0, units=4)])
        self.assertEqual(m["historical_overlap"]["peak_units"], 4)
        self.assertEqual(audit_overlap({0:4, 2:2, 6:-2, 9:-4}, 4),
                         dict(peak_units=6, seconds_above_capacity=4, excess_unit_seconds=8))

    def test_damaged_or_unsorted_input_stops(self):
        for lines in (["1 2 3"], [record(t=5), record(t=4)]):
            with self.assertRaises(ValueError):
                read(lines)


if __name__ == "__main__":
    unittest.main()
