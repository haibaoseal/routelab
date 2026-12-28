'''Strict local Slurm import using synthetic records only.'''
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from tools import slurm_trace as trace


def edit(data, column, value, row=1, sep="|"):
    lines = data.decode().splitlines()
    fields = lines[row].split(sep)
    fields[lines[0].split(sep).index(column)] = value
    lines[row] = sep.join(fields)
    return "\n".join(lines).encode()


class SlurmTraceTests(unittest.TestCase):
    def setUp(self):
        self.logs, self.policy = trace.example()
        self.options = dict(deadline_source="sla-2026", weight_source="cost-1", confirm_single_node=True)

    def convert(self, logs=None, policy=None):
        return trace.convert(self.logs if logs is None else logs,
                             self.policy if policy is None else policy, **self.options)

    def test_mapping(self):
        csv, audit = self.convert()
        self.assertEqual(csv.splitlines(), [b"id,r,p,d,w", b"101,0,30,55,2", b"102,5,60,102,1",
                                            b"103,5,12,44,8", b"104,25,6,60,4"])
        self.assertEqual(audit["origin"], "2026-01-02T09:00:00Z")
        self.assertEqual(audit["sha256"]["jobs"], trace.digest(csv))
        h, *rows = self.logs.splitlines()
        rev = b"\xef\xbb\xbf" + b"\r\n".join([h, *reversed(rows)])
        self.assertEqual(csv, self.convert(logs=rev)[0])
        self.assertNotIn("demo01", json.dumps(audit))

    def test_no_partial_or_duplicate_import(self):
        h, *rows = self.logs.splitlines()
        for logs in (h, b"", self.logs + rows[0], self.logs.replace(b"|State", b"|Start"),
                     self.logs.replace(b"|NODE|", b"|NODE||"), self.logs + b"\n",
                     b"\n".join([h] + [rows[0]] * 101), b"x" * (trace.MAX_BYTES + 1)):
            with self.subTest(size=len(logs)), self.assertRaises(ValueError):
                self.convert(logs=logs)
        for policy in (self.policy.replace(b",Weight", b",Priority"), self.policy.splitlines()[0],
                       b"\n".join(self.policy.splitlines()[:-1]), self.policy + self.policy.splitlines()[1]):
            with self.assertRaises(ValueError):
                self.convert(policy=policy)
        with self.assertRaisesRegex(ValueError, "unmatched"):
            self.convert(logs=b"\n".join([h, *rows[:-1]]))

    def test_semantics(self):
        for col, values in {
            "JobID": ("2.batch", "2.extern", "2.1", "2_1", "2+1", "=2", "001", "0"),
            "JobIDRaw": ("101.batch", "102"), "NNodes": ("2", "0"),
            "NodeList": ("node[1-2]", "node3", "node,host"), "Cluster": ("alt",),
            "Partition": ("other",), "Exclusive": ("NO", "USER", "MCS", ""),
            "State": ("FAILED", "PREEMPTED", "TIMEOUT", "RUNNING", "CANCELLED", "DEADLINE"),
            "ExitCode": ("1:0",), "DerivedExitCode": ("0:9",), "Suspended": ("00:00:01",),
            "Restarts": ("1",), "ElapsedRaw": ("0", "31", "30.0", "10001", "30s"),
            "Eligible": ("Unknown", "2026-01-02T09:00:01+0000", "2026-01-02T09:00:00",
                         "2026-01-02T09:00:00+0800", "2026-02-30T09:00:00Z")
        }.items():
            for value in values:
                with self.subTest(col=col, value=value), self.assertRaises(ValueError):
                    self.convert(logs=edit(self.logs, col, value))

    def test_overlapping_allocations(self):
        logs = edit(self.logs, "Start", "2026-01-02T09:00:29Z", row=2)
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            self.convert(logs=logs)
        with self.assertRaisesRegex(ValueError, "overlapping"):
            self.convert(logs=edit(logs, "ElapsedRaw", "61", row=2))

    def test_business_terms(self):
        for col, values in {
            "Weight": ("", "0", "1.0", "-1", "1001", " 1"),
            "DeadlineUTC": ("", "None", "2026-01-02T08:59:59Z", "2026-01-20T09:00:00Z"),
            "KnownUTC": ("2026-01-02T09:00:01Z",), "Cluster": ("prod",),
            "Submit": ("2025-01-02T09:00:00Z",), "JobID": ("201",)
        }.items():
            for value in values:
                with self.subTest(col=col, value=value), self.assertRaises(ValueError):
                    self.convert(policy=edit(self.policy, col, value, sep=","))
        for field, value in (("confirm_single_node", False), ("deadline_source", "End"),
                             ("weight_source", "Priority"), ("weight_source", "")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                trace.convert(self.logs, self.policy, **{**self.options, field: value})

    def test_boundary(self):
        single = b"\n".join(self.logs.splitlines()[:2])
        single = edit(edit(single, "End", "2026-01-02T11:46:40Z"), "ElapsedRaw", "10000")
        terms = b"\n".join(self.policy.splitlines()[:2])
        terms = edit(edit(terms, "Weight", "1000", sep=","), "DeadlineUTC",
                     "2026-01-13T22:46:40Z", sep=",")
        self.assertEqual(self.convert(single, terms)[0].splitlines()[1], b"101,0,10000,1000000,1000")

    def test_cli(self):
        base = Path(__file__).resolve().parents[1] / ".tmp"
        base.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as tmp, contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            src, out = Path(tmp) / "input", Path(tmp) / "output"
            trace.main(["example", str(src)])
            args = ["convert", str(src / "sacct.psv"), str(src / "business.csv"), str(out),
                    "--deadline-source", "sla", "--weight-source", "cost", "--confirm-single-node"]
            with self.assertRaises(SystemExit):
                trace.main(args[:-1])
            self.assertFalse(out.exists())
            trace.main(args)
            with self.assertRaises(SystemExit):
                trace.main(args)
            self.assertEqual((out / "jobs.csv").read_bytes(), self.convert()[0])
            self.assertFalse(json.loads((out / "import.json").read_text(encoding="utf8"))["synthetic_example"])
