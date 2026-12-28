"""Small artificial fixtures for control logic only. Never production evidence."""
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from tools import shadow_prepare as prep
from tools import shadow_metrics, shadow_support

ROOT=Path(__file__).resolve().parents[1]
CORE=ROOT/"policy"


class InformationTests(unittest.TestCase):
    def test_strict_history_excludes_live_boundary_estimates(self):
        rows=[prep.Job(0,i,1,61,1,"u","a") for i in range(20)]
        rows += [prep.Job(0,30,30,70,1,"u","a"),prep.Job(1,31,13,900,1,"u","a"),
                 prep.Job(0,32,0,1,1,"u","a","estimated")]
        model,n=prep.fit(rows,100)
        self.assertEqual(n,20)
        self.assertEqual(prep.forecast(rows[0],model),(2,2,"user_width",False))
        self.assertEqual(prep.forecast(rows[0]._replace(run=99,start=240),model),
                         prep.forecast(rows[0],model))

    def test_integer_median_and_unsupported_groups(self):
        self.assertEqual(prep.med_minutes([60,61]),2)
        self.assertEqual(prep.med_minutes([119,121]),2)
        j=prep.Job(0,2,0,12,4,"u","a")
        self.assertEqual(prep.forecast(j,{():11000}),(10000,10000,"global",True))
        with self.assertRaises(ValueError):
            prep.fit([j],10)

    def test_floor_ignores_contention(self):
        self.assertEqual(shadow_support.earliest(10,3,[0,10,20],[2,0,4],30),20)
        self.assertEqual(shadow_support.earliest(9,5,[0,10,20],[2,0,4],30),30)
        self.assertEqual(shadow_support.earliest(3,1,[0],[2],10),3)

    def test_harm_counts_all_tests(self):
        v=shadow_metrics.compare([5,10,0],[5,0,3601],dict(week=[0,1,1],vc=[0,0,1]))
        self.assertEqual((v["same"],v["better"],v["worse"],v["saved_s"]),(1,1,1,-3591))
        self.assertEqual(v["harmed_over_1h"],1)
        self.assertEqual(v["pools_worse"],1)
        self.assertIsNone(shadow_metrics.frac(0,0))


@unittest.skipUnless(shutil.which("g++") and (CORE/"rl_policy.cpp").exists(),"needs GCC and audited core")
class ReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        parent=ROOT/".tmp"
        parent.mkdir(exist_ok=True)
        cls.tmp=TemporaryDirectory(dir=parent)
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.folder=Path(cls.tmp.name)
        for prog in ("borrow","replay"):
            subprocess.run(["g++","-std=c++17","-O1","-I",str(CORE),
                            str(ROOT/"tools"/f"shadow_{prog}.cpp"),str(CORE/"rl_policy.cpp"),
                            "-o",str(cls.folder/prog)],check=True)

    def replay(self,raw,mode="partition",fail=False):
        p=self.folder
        (p/"data").write_text(raw,encoding="ascii")
        args=[str(p/("borrow" if mode=="borrow" else "replay")),str(p/"data"),str(p/"out")]
        if mode!="borrow":
            args.append(mode)
        r=subprocess.run(args,capture_output=True)
        if fail:
            self.assertNotEqual(r.returncode,0)
            return
        self.assertEqual(r.returncode,0,r.stderr)
        lines=(p/"out.starts").read_text().splitlines()
        return dict(zip(lines[0].split(),zip(*(list(map(int,x.split())) for x in lines[1:]))))

    def test_ready_ranking_no_unseen_job_or_runtime(self):
        s="0 2000 1 1\n0 1 1\n0 0 1 9 6 1 200 1 2 A\n0 0 1 1 6 2 100 2 2 B\n"
        x=self.replay(s)
        self.assertEqual(x["fit"],(0,200))
        self.assertEqual(x["k2"],(100,0))
        y=self.replay(s.replace("2 100 2","2 999 2")+"0 3 1 1 2 3 50 3 2 C\n")
        self.assertEqual(y["k2"][1],0)
        self.assertEqual(y["fit"][0],0)

    def test_age_lock_is_distinct(self):
        s="0 8000 1 1\n0 1 1\n0 0 1 65 2 4 4000 1 2 u\n0 1 1 400 2 3 30 2 2 u\n0 3900 1 1 2 3900 1 3 2 u\n"
        a=self.replay(s)
        self.assertEqual(a["k2"],(0,4001,4000))
        self.assertEqual(a["guard_k2"],(0,4000,4030))

    def test_overrun_cannot_free_a_slot(self):
        a=self.replay("10 300 1 1\n10 2 2\n0 0 1 1 1 0 200 1 0 a\n0 7 2 2 2 301 15 2 1 u\n0 80 1 1 1 80 2 3 2 v\n")
        self.assertEqual(a["fit"],(0,200,80))
        self.assertEqual(a["easy"],(0,200,215))

    def test_declining_quota_preserves_running_execution(self):
        x=self.replay("10 80 1 3\n10 3 3\n20 1 1\n60 2 2\n0 0 3 1 1 0 45 1 0 a\n0 22 2 1 1 25 30 2 2 v\n0 23 1 1 1 25 9 3 2 v\n")
        self.assertEqual(x["fit"],(0,60,45))

    def test_borrowing_budget_cannot_create_capacity(self):
        s="0 200 2 1\n0 20 10 10\n0 0 11 1 1 0 100 1 2 u\n1 5 10 1 1 10 30 2 2 v\n"
        x=self.replay(s,"borrow")
        self.assertEqual(x["fit_0"],(200,5))
        self.assertEqual(x["fit_2"],(200,5))
        self.assertEqual(x["fit_5"],(0,100))
        self.assertEqual(x["fit_20"],(0,100))

    def test_no_borrowing_with_zero_quota_or_bad_sum(self):
        s="0 40 2 1\n0 10 0 10\n0 0 1 1 1 2 1 1 2 u\n"
        self.assertEqual(self.replay(s,"borrow")["k2_20"],(40,))
        self.replay(s.replace("10 0 10","10 1 10"),"partition",True)
        self.replay(s.replace("10 0 10","10 1 10"),"borrow",True)
