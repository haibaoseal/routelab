import json
import tempfile
import unittest
from pathlib import Path
import shutil
from lab import NN, GRID, construct, length, matrix, cases, polish, rank, run, rules_from, summary
from bench import make_input, measure
from diagnose import fork


class LabTests(unittest.TestCase):
    def test_tiny(self):
        q=[(0,0),(0,3),(4,3),(4,0)]
        d=matrix(q)
        self.assertEqual(d[0][2],5)
        self.assertEqual(length([0,1,2,3],d),14)
        self.assertEqual(length(polish([0,2,1,3],d),d),14)

    def test_tie(self):
        pts=[(0,0),(3,0),(0,3)]
        self.assertEqual(construct((0,pts,matrix(pts),[[1,2],[0,2],[0,1]]),NN),[0,1,2])

    def test_bad_tours(self):
        d=matrix([(0,0),(0,5),(5,5)])
        for t in [[], [0,1], [0,0,2], [0,1,3], [1,2,0],[0,True,2]]:
            with self.assertRaises(ValueError):
                length(t,d)

    def test_inputs(self):
        with tempfile.TemporaryDirectory() as td:
            f=Path(td)/"x"
            for bad in [[], [[1,2]], [[-17,0,1]], [[True,0,0]], [["16",0,1]], [[0,1,2]]*65]:
                f.write_text(json.dumps(bad))
                with self.assertRaises(ValueError):
                    rules_from(f)
            f.write_text("[[0,1,2],[0,1,2]]")
            self.assertEqual(rules_from(f),[(0,1,2)])

    def test_non_increasing(self):
        for name in ("train","clusters64"):
            for x in cases(name)[:3]:
                for rule in (NN,(-16,16,16),(-4,-8,0)):
                    t=construct(x,rule)
                    self.assertLessEqual(length(polish(t,x[2]),x[2]),length(t,x[2]))

    def test_replay(self):
        r=run(GRID)
        self.assertEqual(r["chosen"],[-4,-8,0])
        for key,target in (("uniform32",2.921),("clusters64",3.161)):
            self.assertAlmostEqual(r[key]["raw"]["mean_pct"],target,places=3)
        self.assertEqual(summary([0]*5)["ci95_pct"],[0,0])

    def test_intervention(self):
        self.assertIsNone(fork(cases("train")[0],NN)["best"])
        event=fork(cases("train")[26],(-4,-8,0))
        self.assertEqual(event["best"]["step"],11)
        self.assertEqual(event["best"]["saved"],12533)
        self.assertEqual(event["first"]["saved"],5245)

    def test_train(self):
        self.assertEqual(set(run(GRID,True)),{"version","kind","train"})
        self.assertEqual(rank("train",[NN])[0]["gain_pct"],0)

    @unittest.skipUnless(shutil.which("g++"),"optional g++ not installed")
    def test_backends(self):
        rs=[NN,(-4,-8,0)]
        data=cases("train")[:2]+cases("clusters64")[:2]
        ref={r:[construct(x,r) for x in data] for r in rs}
        for mode in ("once","per_rule"):
            m=measure(shutil.which("g++"),mode,rs,data,make_input(data),ref)
            self.assertEqual(m["status"],"ok",m)
            self.assertEqual(m["matched"],8)
