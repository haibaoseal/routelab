import json
from pathlib import Path
import tempfile
import unittest
from engine.ftlc_runner import FTLC_DEFAULT_PATH
from unittest.mock import patch

from engine.e2_smoke import Config, run_smoke
from engine.llm_adapter import ARMS, MockReplayAdapter, ReplayError, encode
from engine.obfuscated_routing import ALIASES


@unittest.skipUnless(FTLC_DEFAULT_PATH.is_file(), "optional FTLC 0.4.26 native test")
class OfflineExperiment(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir="/dev/shm")
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.history = self.out / "history.jsonl"
        self.cfg = Config(rounds=2, n=8, steps=2, per_geometry=1, stream="hidden-stream")

    def records(self):
        return {r["key"]: r["data"] for r in map(json.loads, self.history.read_text().splitlines())}

    def test_real_checkpoint_resume_and_replay(self):
        with patch("socket.socket", side_effect=AssertionError("network")):
            one = run_smoke(self.out, self.cfg, stop_after=1)
            self.assertEqual(one, {"checkpoint": 1, "mock_calls": 5})
            prefix = self.history.read_bytes()
            self.assertNotIn("freeze", self.records())
            self.assertFalse(any(k.startswith("map/34") for k in self.records()))
            adapter = MockReplayAdapter()
            end = run_smoke(self.out, self.cfg, adapter=adapter)
            self.assertEqual((adapter.calls, end["mock_calls"], end["api_calls"], end["usd"]), (5, 10, 0, "0"))
            self.assertTrue(self.history.read_bytes().startswith(prefix))
            data = self.history.read_bytes()
            self.assertEqual(run_smoke(self.out, self.cfg, adapter=adapter), end)
            self.assertEqual(adapter.calls, 5)
            self.assertEqual(self.history.read_bytes(), data)
        with self.assertRaises(ReplayError):
            run_smoke(self.out, Config(rounds=1))
        self.assertEqual(end["paired_trials"], 20)
        self.assertGreaterEqual(end["audited_sources"], 1)
        self.assertEqual(end["verified_feature_scores"], (20*2 + 10*2 + 5*2)*8*2)
        self.assertEqual(end["exact_training_maps"], 6)
        for arm, values in end["arms"].items():
            self.assertEqual(values["calls"], 2)
            self.assertEqual(len(values["validation"]), 2)
        rows = self.records()
        keys = list(rows)
        self.assertLess(keys.index("freeze"), keys.index("map/34000"))
        for i in range(2):
            self.assertLess(keys.index(f"lock/{i}"), keys.index(f"map/{33000+2*i}"))
            self.assertEqual(len(rows[f"lock/{i}"]), 5)
        self.assertNotIn("regrets", rows["map/34000"])
        self.assertEqual(len({rows[f"reserve/{a}/0"]["prompt"] for a in ARMS}), 1)
        for arm, fields in zip(ARMS, [set(), {"parent","score"}, {"parent","score","reflection"},
                                     {"parent","score","last","telemetry"},
                                     {"parent","score","last","telemetry","test","exclude_exact"}], strict=True):
            text = rows[f"reserve/{arm}/1"]["prompt"]
            for bad in ("gls", "seed", "validation", "33000", "hidden-stream", "tsp", "saddle_milli",
                        "duv", "rank_sum", "p_cnt", "train", "points", "regrets", "voudouris", "hudson"):
                self.assertNotIn(bad, text.lower())
            self.assertEqual(set(json.loads(text)["feedback"]), fields)
            self.assertTrue(all(x in text for x in ALIASES))

    def test_invalid_proposals_do_not_get_extra_slots(self):
        bad = MockReplayAdapter(["bad", "bad"])
        end = run_smoke(self.out, self.cfg, adapter=bad)
        self.assertEqual(end["mock_calls"], 10)
        self.assertEqual(end["paired_trials"], 0)
        self.assertTrue(all(v["selected"] is None and v["validation"] is None
                            for v in end["arms"].values()))
        with self.assertRaises(TypeError):
            run_smoke(self.out, self.cfg, adapter=object())

    def test_two_replays_same_science(self):
        # Durations are observational, not proposal inputs.
        cfg = Config(rounds=2, steps=1, per_geometry=1, n=8)
        a, b = [run_smoke(self.out / name, cfg) for name in ("first", "second")]
        for summary in (a, b):
            for row in summary["arms"].values():
                row.pop("timed_work_ns")
        self.assertEqual(encode(a), encode(b))

    def test_secondary_panel_is_disjoint(self):
        cfg = Config(rounds=2, n=8, steps=1, per_geometry=1, probe="nn")
        for split in ("train_discover", "validation"):
            self.assertTrue(set(cfg.panel(split)).isdisjoint(self.cfg.panel(split)))
        self.assertTrue(set(cfg.fresh(0)).isdisjoint(self.cfg.fresh(0)))
        result = run_smoke(self.out, cfg)
        self.assertEqual(result["diagnostic_tour"], "nn")
        self.assertEqual(sum(result["full_vs_ablated_cost"].values()), 20)
        self.assertEqual(result["verified_feature_scores"], 70*8)
        self.assertNotIn("probe_tour", self.records()["map/34100"])
