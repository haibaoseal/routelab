'''Small Helios-format fixtures. No network, cluster access or disk inputs.'''
import contextlib
import io
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from tools import trace_gpu as gpu


CAPACITY = b"date,vcA,vcB,total\n2020-04-01,8,8,16\n2020-04-02,12,0,12\n"


def record(job=10, user="uA", vc="vcA", gpus=2, state="COMPLETED", queue=10, run=30):
    return (f"{job},{user},{vc},{gpus},8,1,{state},2020-04-01 12:00:00,"
            f"2020-04-01 12:00:10,2020-04-01 12:00:40,{run},{queue}")


def normalized(*records):
    lines = [",".join(gpu.FIELDS), *records]
    return gpu.normalize(io.BytesIO("\r\r\n".join(lines).encode()), gpu.capacity_table(CAPACITY))


class HeliosTests(TestCase):
    def test_capacity_and_limits(self):
        days = gpu.capacity_table(CAPACITY)
        self.assertEqual(days[0]["start"], 31 * 86400)
        self.assertEqual(days[1]["capacity"], 12)
        self.assertEqual(days[1]["vc"], {"vcA": 12, "vcB": 0})
        for bad in (CAPACITY.replace(b"vcA", b"vcB"), CAPACITY.replace(b"16", b"18"),
                    CAPACITY.replace(b"04-02", b"04-03"), CAPACITY.replace(b"12,0", b"-2,14")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                gpu.capacity_table(bad)

    def test_all_terminal_states_and_censoring(self):
        instances = [record(i, state=s) for i, s in enumerate(sorted(gpu.TERMINAL), 1)]
        jobs, m = normalized(*instances, record(6, gpus=0), record(7, state="SUSPENDED"),
                             record(8, state="RUNNING"))
        self.assertEqual(set(m["kept_state"]), gpu.TERMINAL)
        self.assertEqual(m["records_raw"], 8)
        self.assertEqual(len(jobs), 5)
        self.assertEqual(m["excluded"], {"zero_gpu": 1, "unresolved_SUSPENDED": 1,
                                         "unresolved_RUNNING": 1})
        self.assertEqual(m["gpu_seconds_requested_during_observed_intervals"], 300)

    def test_original_row_number_ties_and_redaction(self):
        jobs, m = normalized(record(1, gpus=0), record(2, user="uExample"), record(3, user="uExample"),
                             record(4, "uOther", "vcB"), record(5, user=""))
        self.assertEqual([r[1] for r in jobs], [2, 3, 4, 5])
        self.assertEqual(m["missing_group"], 1)
        main, aux = io.StringIO(), io.StringIO()
        with patch.object(Path, "open", side_effect=[contextlib.nullcontext(main),
                                                    contextlib.nullcontext(aux)]):
            self.assertEqual(gpu.write_tables(jobs, Path("main"), Path("aux")), 2)
        lines = main.getvalue().splitlines()
        self.assertEqual(lines[0], "id,submit,start,run,units,request,group")
        self.assertEqual(lines[1], "2,2721600,2721610,30,2,,1")
        self.assertEqual([x.split(",")[-1] for x in lines[1:]], ["1", "1", "2", ""])
        self.assertNotIn("uExample", main.getvalue())
        self.assertEqual(aux.getvalue(), "id\tvc\n2\tvcA\n3\tvcA\n4\tvcB\n5\tvcA\n")

    def test_conflicting_intervals_and_schema(self):
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            normalized(record(), record(state="FAILED"))
        with self.assertRaisesRegex(ValueError, "unknown VC"):
            normalized(record(vc="vcX"))
        with self.assertRaisesRegex(ValueError, "column"):
            normalized(record() + ",extra")
        _, m = normalized(record(), record(11, queue=0), record(12, run=31),
                          record(13, run=0), record(14).replace("12:00:10", "unknown"))
        self.assertEqual(m["excluded"]["nonpositive_run_or_inconsistent_clock"], 3)
        self.assertEqual(m["excluded"]["missing_or_invalid_clock"], 1)
        self.assertEqual(m["records_kept"], 1)

    def test_repeat_cpu_id_does_not_duplicate_gpu_work(self):
        _, m = normalized(record(), record(2, gpus=0), record(2, gpus=0, state="NODE_FAIL"))
        self.assertEqual(m["diagnostics"]["repeated_job_id_rows"], 1)
        self.assertEqual(m["records_kept"], 1)

    def test_offline_input_verification_fails_closed(self):
        with patch.object(gpu, "sha", return_value="broken"), patch.object(gpu.urllib.request, "urlopen") as net:
            with self.assertRaisesRegex(ValueError, "checksum"):
                gpu.prepare(Path("not-used"), False)
            net.assert_not_called()
