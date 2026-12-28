"""Run the shipped offline decision code against the CLI implementation."""

from dataclasses import asdict
import json
from pathlib import Path
import shutil
import subprocess
import unittest

from tools import wait_gate

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("node"), "optional Node.js not installed")
class BrowserGateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        html = (ROOT / "RouteLab-Shadow.html").read_text(encoding="utf-8")
        cls.code = html.split("// BEGIN WAIT GATE")[1].split("// END WAIT GATE")[0]
        cls.stable = json.loads((ROOT / "results/summary.json").read_bytes())["stable"]

    def run_browser(self, cases):
        result = subprocess.run(
            ["node", "-e", self.code + """
              const [stable,cases]=JSON.parse(require('fs').readFileSync(0,'utf8'));
              process.stdout.write(JSON.stringify(cases.map(([names,key,limits])=>{
                try { return evaluateWait(stable,names,key,limits) }
                catch(e) { return 'invalid' }
              })));
            """],
            input=json.dumps([self.stable, cases]).encode(),
            capture_output=True, timeout=25, check=True,
        )
        return json.loads(result.stdout)

    def test_decision_parity(self):
        cases, expected = [], []
        for key in sorted(self.stable["Earth"]["policies"]):
            if key == "fit_0":
                continue
            groups = wait_gate.published(key)
            scopes = [list(groups), ["Venus"], ["Earth", "Uranus", "Venus"]]
            for names in scopes:
                subset = {n: groups[n] for n in names}
                max_lag = max(v["max_delay_s"] for v in subset.values())
                for limits in (wait_gate.Limits(200, 50, 86400),
                               wait_gate.Limits(10000, 10000, max_lag)):
                    cases.append([names, key, asdict(limits)])
                    expected.append(wait_gate.decide(subset, limits))
        self.assertEqual(len(cases), 102)
        self.assertEqual(self.run_browser(cases), expected)

    def test_no_export_on_bad_caps_or_self_comparison(self):
        normal = dict(delayed_bp=10, over_hour_bp=1, max_delay_s=0)
        cases = [[["Earth"], "fit_0", normal]]
        for update in [dict(delayed_bp=0), dict(delayed_bp=10001),
                       dict(over_hour_bp=0.1), dict(max_delay_s=None)]:
            cases.append([["Earth"], "fit_5", {**normal, **update}])
        self.assertEqual(self.run_browser(cases), ["invalid"] * len(cases))
