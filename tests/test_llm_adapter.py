from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from engine.llm_adapter import (ARMS, Budget, BudgetExceeded, Charge, Gateway, Journal, MockReplayAdapter,
                                ReplayError, Reply, anonymous, encode, parse_ast)

FIELD = '{"op":"var","name":"cost_a"}'
ALT = '{"op":"add","a":{"op":"const","val":0},"b":'+FIELD+'}'
ARM = ARMS[0]


def prompt(i):
    return encode({"step": i, "stream": "test", "feedback": {}})


class Local:
    identity = "unit-only"
    calls = 0

    def quote(self, text, limit):
        return Charge(limit + 3, "0.001")

    def complete(self, text, limit):
        self.calls += 1
        return Reply(FIELD, Charge(limit + 2, "0.0009"))


class AdapterTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(dir="/dev/shm")
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "history.jsonl"
        self.cap = Budget(4, 8000, 0)

    def test_schema(self):
        self.assertEqual(anonymous(parse_ast(ALT)), anonymous(parse_ast(FIELD)))
        bad = [FIELD.replace("cost_a", "duv"), '{"op":"var","op":"var","name":"cost_a"}',
               FIELD[:-1]+',"cpp_expr":"a"}', '{"op":"eval"}', "null", "[1]", "[[[[1]]]]",
               '{"op":"const","val":1.0}', '{"op":"const","val":true}', FIELD+"x",
               '{"op":"const","val":-10001}', '{"op":"const","val":NaN}', "a"*4097,
               '{"op":"neg","a":'*5 + FIELD + "}"*5]
        for invalid in bad:
            with self.subTest(invalid=invalid[:50]), self.assertRaises(ValueError):
                parse_ast(invalid)

    def test_canonical_duplicates_charged_and_resume(self):
        fixtures = [FIELD, ALT, "not json"]
        with Journal(self.path, {"n": 3}) as history:
            g = Gateway(history, MockReplayAdapter(fixtures), self.cap, self.cap)
            for i, status in enumerate(["ok", "duplicate", "invalid"]):
                self.assertEqual(g.request(ARM, i, prompt(i))["status"], status)
            self.assertEqual(g.request(ARMS[1], 0, prompt(0))["status"], "ok")
            self.assertEqual(g.usage()["calls"], 4)
            with self.assertRaises(BudgetExceeded):
                g.request(ARM, 3, prompt(3))
        original = self.path.read_bytes()
        with Journal(self.path, {"n": 3}) as history:
            offline = MockReplayAdapter(fixtures)
            g = Gateway(history, offline, self.cap, self.cap)
            self.assertEqual(g.request(ARM, 0, prompt(0))["status"], "ok")
            self.assertEqual(offline.calls, 0)
            with self.assertRaises(ReplayError):
                g.request(ARM, 0, prompt(1))
        self.assertEqual(original, self.path.read_bytes())
        with self.assertRaises(ReplayError), Journal(self.path, {"n": 4}):
            pass

    def test_each_limit_blocks_before_call(self):
        for i, cap in enumerate([Budget(0, 5000, 1), Budget(2, 1026, 1), Budget(2, 5000, "0.000999")]):
            with Journal(self.path.with_name(str(i)), {}) as history:
                adapter = Local()
                g = Gateway(history, adapter, cap, Budget(5, 9999, 5))
                with self.assertRaises(BudgetExceeded):
                    g.request(ARM, 0, prompt(0))
                self.assertEqual(adapter.calls, 0)
        for usd in ("NaN", "Infinity", "-1", 0.1, "0.0000000001"):
            with self.assertRaises(ValueError):
                Budget(1, 2, usd)

    def test_settlement_and_overrun_halt(self):
        with Journal(self.path, {}) as history:
            local, cap = Local(), Budget(3, 10000, "0.002")
            g = Gateway(history, local, cap, cap)
            g.request(ARM, 0, prompt(0))
            self.assertEqual(g.usage()["usd"], Decimal("0.0009"))
            local.complete = lambda *args: Reply(FIELD, Charge(1, "0.0011"))
            with self.assertRaises(BudgetExceeded):
                g.request(ARM, 1, prompt(1))
            with self.assertRaises(ReplayError):
                g.request(ARM, 2, prompt(2))
        with Journal(self.path, {}) as history, self.assertRaises(ReplayError):
            Gateway(history, Local(), cap, cap)

    def test_crash_and_torn_history(self):
        def interruption(*args):
            raise KeyboardInterrupt()
        with Journal(self.path, {}) as history:
            adapter = MockReplayAdapter()
            adapter.complete = interruption
            g = Gateway(history, adapter, self.cap, self.cap)
            with self.assertRaises(KeyboardInterrupt):
                g.request(ARM, 0, prompt(0))
            self.assertEqual(g.usage()["calls"], 1)
        with Journal(self.path, {}) as history, self.assertRaises(ReplayError):
            Gateway(history, MockReplayAdapter(), self.cap, self.cap)
        with self.path.open("ab") as f:
            f.write(b"{")
        with self.assertRaises(ReplayError), Journal(self.path, {}):
            pass

    def test_writer_lock_and_tamper(self):
        with Journal(self.path, {"plan": 2}):
            with self.assertRaises(BlockingIOError), Journal(self.path, {"plan": 2}):
                pass
        self.path.write_bytes(self.path.read_bytes().replace(b'"plan":2', b'"plan":1'))
        with self.assertRaises(ReplayError), Journal(self.path, {"plan": 1}):
            pass
