"""Bounded E3 batches for Linux x86-64. Use one context per sequential worker.

Only data crosses this API. No model text is ever interpolated into a program.
The call estimate is a routing hint, not an instruction to repeat work.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import struct
import os
import subprocess

import lab
from engine.ftlc_runner import (FtlcRamSession, HOST_STDIO_SYSCALL_ALLOWLIST,
                                SafetyGateError, SafetyPolicy)
from prototypes.cf_popper_v03_d2 import ast_dsl as dsl
from prototypes.cf_popper_v03_e3 import corpus, cpp_templates as tpl

GCC, CLANG = "/usr/bin/g++", "/usr/bin/clang++"
VM, THIN, FAT = "VM_GCC", "FTLC_ThinLink_B64", "FTLC_FatBatched_B64"
PCH = {"clang": "Clang_FatSO_PCH", "gcc": "GCC_FatSO_PCH"}
BATCH = 64
TIER2_MIN, TIER2_MAX = 135_000, 21_000_000


def select_backend(calls_per_ast: int, *, pure_expression=True, thin=True, champion="clang"):
    if type(calls_per_ast) is not int or calls_per_ast < 0:
        raise ValueError("nonnegative call count required")
    if type(pure_expression) is not bool or type(thin) is not bool or champion not in PCH:
        raise ValueError("invalid routing policy")
    if not pure_expression:
        return FAT
    if calls_per_ast < TIER2_MIN:
        return VM
    if calls_per_ast <= TIER2_MAX:
        return THIN if thin else FAT
    return PCH[champion]


@dataclass(frozen=True)
class BatchResult:
    backend: str
    # (input offset, length or tag, unsigned checksum), in input order.
    outputs: tuple[tuple[int, int, int], ...]
    verified_tours: int

    def packed(self):
        return b"".join(struct.pack("<iqQ", *row) for row in self.outputs)


def _checked_entry(i, ast):
    # Rebuild all derived fields. Never accept stored cpp_expr / rpn / indices.
    dsl.validate_ast(ast)
    return corpus._make_entry(i, ast)


def _replace_required(source, before, after, count=1):
    if source.count(before) != count:
        raise RuntimeError("review upstream E3 template change")
    return source.replace(before, after)


def _with_witnesses(source, end, idx, ds):
    """Capture the executed kernel's own tours without an extra reference solve."""
    tail = end.removesuffix("nullptr);") + r"""tours);
        for (int mi=0;mi<num_maps;++mi) {
            std::printf("TOUR %d %d",INDEX,DATA.maps[mi].seed);
            for(int j=0;j<E3_MAXN;++j) std::printf(" %d",tours[mi*E3_MAXN+j]);
            std::printf("\n");
        }""".replace("INDEX", idx).replace("DATA", ds)
    return _replace_required(source, end, tail)


def _host_with_tours(vm):
    source = tpl.gen_vm_cpp() if vm else tpl.gen_host_ftlc_o_cpp()
    source = _replace_required(source, "static PrecompDataset g_ds;",
                               "static PrecompDataset g_ds;\nstatic int32_t tours[E3_MAXMAPS*E3_MAXN];")
    if vm:
        return _with_witnesses(source, "&g_out_cks[p], nullptr);", "g_idxs[p]", "g_ds")
    return _with_witnesses(source, "&cks[k], nullptr);", "e3_batch_idxs[k]", "g_ds")


def _so_source(batch, workload, clang):
    source = tpl.gen_fat_so_batch_cpp(batch, workload, not clang)
    if workload == "gls":
        source = _replace_required(source, "auto t0 =", "int32_t tours[E3_MAXMAPS*E3_MAXN];\n    auto t0 =")
        for k in range(len(batch)):
            source = _with_witnesses(source, f"&out_cks[{k}], nullptr);", f"idxs[{k}]", "(*ds)")
        source = _replace_required(source, "auto t1 =", "std::fflush(stdout);\n    auto t1 =")
    return source

def _verify(witnesses, rows, maps):
    if len(witnesses) != len(rows) * len(maps):
        raise ValueError("incomplete GLS witness")
    stream = iter(witnesses)
    for idx, total, checksum in rows:
        h, length = 0xcbf29ce484222325, 0
        for seed, _, dist in maps:
            k, s, *tour = next(stream)
            if (k, s) != (idx, seed) or sorted(tour) != list(range(64)) or tour[0] != 0:
                raise ValueError("invalid tour")
            cost = lab.length(tour, dist)
            length += cost
            for value in (seed, cost, *tour):
                h ^= (value + 0x9e3779b97f4a7c15 + (h << 6) + (h >> 2)) & ((1 << 64) - 1)
        if (length, h) != (total, checksum):
            raise ValueError("length or tour digest mismatch")


def _parse(output):
    rows, tours = [], []
    for line in output.splitlines():
        if line.startswith("TOUR "):
            tours.append(tuple(map(int, line.split()[1:])))
        elif not line.startswith("EXEC_MS "):
            i, cost, checksum = map(int, line.split())
            rows.append((i, cost, checksum))
    return rows, tours


class ExecutionRouter:
    """Session-local tools, PCH and objects. No executable persists on disk."""

    def __init__(self, cpu=None):
        if cpu is None:
            allowed = os.sched_getaffinity(0)
            cpu = 2 if 2 in allowed else min(allowed)
        self.cpu = cpu
        self.session = None

    def __enter__(self):
        if self.session is not None:
            raise RuntimeError("already active")
        self.session = FtlcRamSession(jobs=1, cpu_affinity={self.cpu})
        try:
            self.session.__enter__()
            self.ram = self.session.ram
            self.builds = {}
            self._dataset = None
            self._scores = {}
            self.audits = {}
            self._so_keys = {}
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *exc):
        session, self.session = self.session, None
        session.__exit__(*exc)

    def _run(self, *args, data=None):
        if self.session is None:
            raise RuntimeError("use a live ExecutionRouter context")
        p = subprocess.run(args, cwd=self.ram, env=self.session.env, input=data,
                           capture_output=True, text=True, timeout=90)
        if p.returncode:
            raise RuntimeError(f"{args[0]} failed ({p.returncode}): {p.stderr[-1500:]}")
        return p

    def _fixed(self, name, source, compiler=GCC, flags=("-std=c++23",)):
        out = self.ram / name
        if name not in self.builds:
            src = self.ram / (name + ".cpp")
            src.write_text(source(), encoding="utf8")
            self._run(compiler, "-O3", *flags, src, "-o", out)
            self.builds[name] = 1
        return out

    def _prepare(self, cases):
        if not 1 <= len(cases) <= 32:
            raise ValueError("expected 1..32 maps")
        checked = []
        for seed, pts in cases:
            if type(seed) is not int or not 32000 <= seed < 35000:
                raise ValueError("use debug maps only")
            if len(pts) != 64 or any(len(p) != 2 or any(type(x) is not int or
                    not 0 <= x <= 10000 for x in p) for p in pts):
                raise ValueError("expected 64 bounded integer points")
            pts = tuple(map(tuple, pts))
            if len(set(pts)) != 64:
                raise ValueError("repeated point")
            checked.append((seed, pts))
        if self._dataset != checked:
            maps = [(s, p, lab.matrix(p)) for s, p in checked]
            # Original binary format has exactly 32 slots. Unused tail is never read by kernels.
            raw = self.ram / "maps.raw"
            corpus.write_raw_dataset_bin(maps + [maps[-1]] * (32 - len(maps)), raw)
            self.ds = self.ram / "maps.bin"
            self._dataset = None
            self._run(self._fixed("prepare", tpl.gen_precomp_builder_cpp), raw, self.ds)
            self.maps, self._dataset = maps, checked

    def _vm(self, batch, workload, rounds):
        vm = self._fixed("vm", lambda: _host_with_tours(True))
        bundle = self.ram / "programs.bin"
        corpus.write_rpn_bundle_bin(batch, bundle)
        return _parse(self._run(vm, self.ds, bundle, str(int(workload == "hotloop")),
                                str(len(self.maps)), str(rounds)).stdout)

    def _audit(self, source, count, *, name="batch", flags=()):
        policy = SafetyPolicy(forbid_allocates=False, require_candidate_symbol=count > 0,
                              max_candidate_ir_after=150, allowed_host_syscalls=(
                                  HOST_STDIO_SYSCALL_ALLOWLIST | {"__ftl_clock_gettime", "fopen", "fread"}))
        res = self.session.compile_cpp(source, name=name, opt="-O3", policy=policy,
                                       extra_flags=flags, audit_facts=True, use_cache=False)
        if not res.audit or not res.audit.passed or not res.audit.functions:
            raise SafetyGateError("missing FTLC audit")
        expected = {f"candidate_ast_{i}" for i in range(count)} if count else {"main"}
        for f in res.audit.functions:
            symbol = f["name"].split("(")[0]
            expected.discard(symbol)
            if symbol != "main" and any(f.get(x) for x in ("allocates", "may_throw", "syscall")):
                raise SafetyGateError(f"unsafe non-main symbol {symbol}")
        if expected:
            raise SafetyGateError(f"missing candidate symbols {sorted(expected)}")
        self.audits[name] = {"source_sha256": res.source_sha256, "elf_sha256": res.binary_sha256,
                             "facts_passed": True, "checked_candidates": count,
                             "functions": res.audit.user_function_count, "ir_after": res.audit.total_ir_after}
        self.builds[name] = self.builds.get(name, 0) + 1
        return res.binary_path

    def _ftlc(self, batch, workload, rounds, backend, branch):
        n, it = str(len(self.maps)), str(rounds)
        if backend == THIN:
            host = self.ram / "host.o"
            if "host.o" not in self.builds:
                # 0.4.26 emits facts only at link time. Link the identical host
                # source to a fixed dummy object for its once-per-session audit.
                flags = ("-j", "1", "-c")
                stub = self._fixed("stub.o", lambda: tpl.gen_thin_batch_cpp(
                    [_checked_entry(0, dsl.SEED_AST)], for_so=False), self.session.ftlc_ram, flags)
                source = _host_with_tours(False)
                self._audit(source, 0, name="host_gate", flags=(str(stub),))
                self._fixed("host.o", lambda: source, self.session.ftlc_ram, flags)
            source = tpl.gen_thin_batch_cpp(batch, for_so=False).replace("ast_", "candidate_ast_")
            source = _replace_required(source, "static i64 candidate_ast_",
                                       "static __attribute__((noinline)) i64 candidate_ast_", len(batch))
            exe = self._audit(source, len(batch), flags=(str(host),))
            return _parse(self._run(exe, self.ds, str(int(workload == "hotloop")), n, it).stdout)
        source = tpl.gen_ftlc_fat_batch_cpp(batch, workload, noinline_candidates=True, allow_tour_dump=True)
        if branch:
            # The only custom control flow exposed. No user-defined C++ strings.
            source = _replace_required(source, "(void)p_cnt;\n    return (",
                                       "(void)p_cnt;\n    if(p_cnt>0) return 0;\n    return (", len(batch))
        exe = self._audit(source, len(batch))
        return _parse(self._run(exe, self.ds, n, it, "1").stdout)

    def _pch(self, batch, workload, rounds, tool):
        import sys
        clang = tool == "clang"
        compiler = CLANG if clang else GCC
        folder = self.ram / tool
        folder.mkdir(exist_ok=True)
        header = folder / "engine_inlined.hpp"
        pch = folder / (header.name + (".pch" if clang else ".gch"))
        flags = ("-O3", "-std=c++23", "-fPIC")
        if tool not in self.builds:
            header.write_text(tpl.gen_engine_inlined_hpp(), encoding="utf8")
            self._run(compiler, *flags, "-x", "c++-header", header, "-o", pch)
            self.builds[tool] = 1
        src, so = folder / "batch.cpp", folder / "batch.so"
        source = _so_source(batch, workload, clang)
        key = sha256(source.encode()).digest()
        if self._so_keys.get(tool) != key:
            self._so_keys.pop(tool, None)
            # Enforce the same non-inlined candidate gate before inlining in a PCH build.
            self._audit(tpl.gen_ftlc_fat_batch_cpp(batch, workload, noinline_candidates=True),
                        len(batch), name="pch_gate")
            src.write_text(source, encoding="utf8")
            include = ("-include-pch", pch) if clang else ("-I", folder, "-Werror=invalid-pch")
            p = self._run(compiler, *flags, "-shared", "-H", *include, src, "-o", so)
            if not clang and not any(line.startswith("!") and header.name + ".gch" in line
                                     for line in p.stderr.splitlines()):
                raise RuntimeError("GCC did not use precompiled header")
            self._so_keys[tool] = key
        # Fresh address space per .so; no stale dlopen handle when reusing the path.
        worker = Path(__file__).resolve().with_name("_pch_worker.py")
        return _parse(self._run(sys.executable, "-I", "-B", worker, so, self.ds,
                                str(len(batch)), str(len(self.maps)), str(rounds)).stdout)

    def evaluate(self, asts, cases, *, calls_per_ast, workload="gls", rounds=8,
                 skeleton="expression", thin=True, champion="clang"):
        """Cases are (debug_seed, points) pairs. Rounds is a bounded actual work budget."""
        if self.session is None:
            raise RuntimeError("router not active")
        if skeleton not in ("expression", "skip_penalized") or workload not in ("gls", "hotloop"):
            raise ValueError("unreviewed skeleton or workload")
        if not 1 <= len(asts) <= 2048 or type(rounds) is not int or not 1 <= rounds <= 32768:
            raise ValueError("invalid batch or round count")
        branch = skeleton == "skip_penalized"
        backend = select_backend(calls_per_ast, pure_expression=not branch, thin=thin, champion=champion)
        entries = [_checked_entry(i, a) for i, a in enumerate(asts)]
        self._prepare(cases)
        result, verified = [], 0
        for start in range(0, len(entries), BATCH):
            batch = entries[start:start+BATCH]
            if backend == VM:
                rows, tours = self._vm(batch, workload, rounds)
            elif backend in (THIN, FAT):
                rows, tours = self._ftlc(batch, workload, rounds, backend, branch)
            else:
                rows, tours = self._pch(batch, workload, rounds, champion)
            if [r[0] for r in rows] != [e["idx"] for e in batch]:
                raise ValueError("incomplete or reordered result")
            if workload == "gls":
                _verify(tours, rows, self.maps)
                verified += len(tours)
            result.extend(rows)
        return BatchResult(backend, tuple(result), verified)

    def scorer(self, ast):
        """FTLC-gated evaluator for the separate E2 objective; exact Python check per row."""
        if self.session is None:
            raise RuntimeError("router not active")
        entry = _checked_entry(0, ast)
        source = "#include <cstdio>\n" + tpl._HEADERLESS_HELPERS + """
static __attribute__((noinline)) i64 candidate_ast_0(int duv, int rank_sum,
        int saddle_milli, int reg_viol, int intr_mid, int nn1_min, int p_cnt) {
    return (""" + entry["cpp_expr"] + r""");
}
int main() {
    int a,b,c,d,e,f,g;
    while (std::scanf("%d%d%d%d%d%d%d",&a,&b,&c,&d,&e,&f,&g)==7) {
        std::printf("%lld\n",(long long)candidate_ast_0(a,b,c,d,e,f,g));
    }
    return 0;
}
"""
        key = "score_" + sha256(source.encode()).hexdigest()
        if key not in self._scores:
            self._scores[key] = self._audit(source, 1, name=key)
        path = self._scores[key]

        def checked(rows):
            if not 1 <= len(rows) <= 4096 or any(
                    len(r) != 7 or any(type(x) is not int or not -10**9 <= x <= 10**9 for x in r)
                    for r in rows):
                raise ValueError("invalid feature batch")
            data = "".join(" ".join(map(str, r)) + "\n" for r in rows)
            native = list(map(int, self._run(path, data=data).stdout.split()))
            expected = [dsl.eval_py(entry["ast"], dict(zip(dsl.VARS, r))) for r in rows]
            if native != expected:
                raise ValueError("FTLC / Python score mismatch")
            return native
        checked.audit = dict(self.audits[key])
        return checked
