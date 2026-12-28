"""Small real native checks. Never call EXP-010 main() or use its maps."""
from pathlib import Path
from random import Random
import tempfile
import unittest
from engine.ftlc_runner import FTLC_DEFAULT_PATH

from prototypes.cf_popper_v03_e3 import corpus


@unittest.skipUnless(FTLC_DEFAULT_PATH.is_file(), "optional FTLC 0.4.26 native test")
class CacheProbe(unittest.TestCase):
    def test_same_name_cache(self):
        from prototypes.cf_popper_v03_e3.run_exp010_two_timescale_ftlc import audit_ftlc_facts_and_cache
        entries = corpus.generate_corpus_1024(seed=32512, target=64)
        with tempfile.TemporaryDirectory(dir="/dev/shm") as tmp:
            result = audit_ftlc_facts_and_cache(Path(tmp), entries)["per_ast_64_slice"]
            self.assertEqual(result["verified_warm_hits"], 64)
            self.assertIn("64 of 129", " ".join(result["cache_stats"].split()))
        self.assertFalse(Path(tmp).exists())


class RouterTests(unittest.TestCase):
    def test_boundaries(self):
        from engine.execution_router import select_backend, VM, THIN, FAT, PCH
        for n, expected in [(0, VM), (134999, VM), (135000, THIN), (21000000, THIN),
                            (21000001, PCH["clang"])]:
            self.assertEqual(select_backend(n), expected)
            self.assertEqual(select_backend(n, pure_expression=False), FAT)
        for bad in [-1, True, 1.1]:
            with self.assertRaises(ValueError):
                select_backend(bad)

    @unittest.skipUnless(FTLC_DEFAULT_PATH.is_file(), "optional FTLC 0.4.26 native test")
    def test_native_parity(self):
        from engine.execution_router import ExecutionRouter, VM, THIN, FAT, PCH
        cases = []
        for seed in (32501, 32502):
            coords = Random(seed).sample(range(1000000), 64)
            cases.append((seed, [divmod(x, 1000) for x in coords]))
        asts = [corpus.SEED_AST, corpus.var("saddle_milli"),
                corpus.binary("mul", corpus.var("duv"), corpus.var("intr_mid")),
                corpus.const(-7)]
        with ExecutionRouter() as engine:
            root = engine.ram
            for work in ("hotloop", "gls"):
                ref = engine.evaluate(asts, cases, calls_per_ast=800, workload=work)
                self.assertEqual(ref.backend, VM)
                for calls, name, options in [
                        (135000, THIN, {}), (135000, FAT, {"thin": False}),
                        (21000001, PCH["clang"], {}), (21000001, PCH["gcc"], {"champion": "gcc"})]:
                    with self.subTest(work=work, name=name):
                        actual = engine.evaluate(asts, cases, calls_per_ast=calls, workload=work, **options)
                        self.assertEqual(actual.backend, name)
                        self.assertEqual(actual.packed(), ref.packed())
                        self.assertEqual(actual.verified_tours, 8 if work == "gls" else 0)
            self.assertEqual(engine.builds["vm"], 1)
            self.assertEqual(engine.builds["host.o"], 1)
            self.assertEqual(engine.builds["host_gate"], 1)
            self.assertTrue(engine.audits["host_gate"]["facts_passed"])
            again = engine.evaluate(asts, cases, calls_per_ast=21_000_001, champion="gcc")
            self.assertEqual(again.packed(), ref.packed())
            self.assertEqual(engine.builds["pch_gate"], 4)
            self.assertEqual(engine.builds["clang"], 1)
            self.assertEqual(engine.builds["gcc"], 1)
            res = engine.evaluate(asts, cases, calls_per_ast=1, skeleton="skip_penalized")
            self.assertEqual((res.backend, res.verified_tours), (FAT, 8))
            many = engine.evaluate([asts[0]]*65, cases, calls_per_ast=1, rounds=1)
            self.assertEqual(many.verified_tours, 130)
        self.assertFalse(root.exists())

    @unittest.skipUnless(FTLC_DEFAULT_PATH.is_file(), "optional FTLC 0.4.26 native test")
    def test_scorer(self):
        from engine.execution_router import ExecutionRouter
        with ExecutionRouter() as engine:
            fn = engine.scorer(corpus.SEED_AST)
            self.assertEqual(fn([(25, 1, -3, 0, 0, 0, 2)]), [25_000 // 3])
            self.assertTrue(fn.audit["facts_passed"])
            self.assertEqual(fn.audit["checked_candidates"], 1)
            with self.assertRaises(ValueError):
                fn([(True, 0, 0, 0, 0, 0, 0)])
            with self.assertRaises(ValueError):
                engine.scorer({"op": "var", "name": "duv", "cpp_expr": "bogus"})
        with self.assertRaises(RuntimeError):
            fn([(0,)*7])

    @unittest.skipUnless(FTLC_DEFAULT_PATH.is_file(), "optional FTLC 0.4.26 native test")
    def test_cleanup_on_error(self):
        from engine.execution_router import ExecutionRouter
        with self.assertRaises(ValueError):
            with ExecutionRouter() as engine:
                root = engine.ram
                engine.evaluate([corpus.SEED_AST], [], calls_per_ast=20, skeleton="unreviewed")
        self.assertFalse(root.exists())

    @unittest.skipUnless(FTLC_DEFAULT_PATH.is_file(), "optional FTLC 0.4.26 native test")
    def test_real_batches_across_64(self):
        from engine.execution_router import ExecutionRouter
        entries = corpus.generate_corpus_1024(seed=32513, target=65)
        asts = [e["ast"] for e in entries][:65]
        self.assertEqual(len(asts), 65)
        cases = [(32503, [divmod(v, 1000) for v in Random(32503).sample(range(1000000), 64)])]
        with ExecutionRouter() as router:
            ref = router.evaluate(asts, cases, calls_per_ast=100, rounds=3)
            for thin in (True, False):
                actual = router.evaluate(asts, cases, calls_per_ast=135000, thin=thin, rounds=3)
                self.assertEqual(actual.packed(), ref.packed())
                self.assertEqual(actual.verified_tours, 65)
            self.assertEqual(router.builds["batch"], 4)
            self.assertEqual(router.builds["host.o"], 1)
            self.assertEqual(router.builds["vm"], 1)
