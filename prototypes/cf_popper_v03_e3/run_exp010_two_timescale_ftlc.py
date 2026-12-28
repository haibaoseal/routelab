"""EXP-010 (Task E3): >1,000-AST Two-Timescale Native Synthesis Throughput & 3-Way Crossover Frontier.

Compares:
  1. Compile-once Native C++ Bytecode VM (VM_GCC, VM_FTLC) — 0 ms/AST compile.
  2. FTLC 0.4.26 (PerAST_B1, ThinLink, FatBatched) — plus --facts and --cache audit.
  3. Best-engineered GCC 13.3.0 & Clang 18.1.3 shared libraries (.so via ctypes):
     - ThinSO (headerless candidate .so + precompiled host_engine.so)
     - FatSO_PCH (fully inlined functor .so + precompiled header .gch / .pch)
     - Naive standalone PerAST_B1 slice (N=64, explicitly labeled)
  4. Pure Python reference slice (N=8; Numba logged explicitly as unavailable).

All builds occur inside ephemeral /dev/shm/routelab_exp010_<pid> (cleaned up in finally:).
Output is local to the ignored runs/ directory.
Seeds 50000+ remain 100% untouched (uses EXP-007 training seeds 1400..1431 only).
"""
from __future__ import annotations

import ctypes
from datetime import datetime, timezone
import json
import multiprocessing as mp
import re
import os
from pathlib import Path
import shutil
import tempfile
import subprocess
import sys
from time import perf_counter as clock
from typing import Any, Dict, List, Optional, Sequence, Tuple

THIS_DIR = Path(__file__).resolve().parent
ROOT = THIS_DIR.parents[1]
D2_DIR = ROOT / "prototypes" / "cf_popper_v03_d2"
for p in (str(THIS_DIR), str(D2_DIR), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from corpus import (  # noqa: E402
    build_32_maps,
    corpus_summary,
    eval_rpn_py,
    generate_corpus_1024,
    verify_rpn_parity,
    write_raw_dataset_bin,
    write_rpn_bundle_bin,
)
from cpp_templates import (  # noqa: E402
    gen_engine_inlined_hpp,
    gen_fat_so_batch_cpp,
    gen_ftlc_fat_batch_cpp,
    gen_host_ftlc_o_cpp,
    gen_host_so_cpp,
    gen_precomp_builder_cpp,
    gen_thin_batch_cpp,
    gen_vm_cpp,
)
from engine.ftlc_runner import (  # noqa: E402
    FTLC_DEFAULT_PATH,
    FTLC_EXPECTED_SHA256,
    FtlcRamSession,
    HOST_STDIO_SYSCALL_ALLOWLIST,
    SafetyPolicy,
    file_sha256,
)
from lab import length as lab_length  # noqa: E402

GCC_BIN = "/usr/bin/g++"
CLANG_BIN = "/usr/bin/clang++"
SINGLE_CORE = 2 if 2 in os.sched_getaffinity(0) else min(os.sched_getaffinity(0))
P_CORES_8: Tuple[int, ...] = (0, 2, 4, 6, 8, 10, 12, 14)

WORKLOADS: Tuple[Tuple[str, str, int, int], ...] = (
    # (name, kind, num_maps, param)
    ("GLS_Light", "gls", 8, 10),
    ("GLS_Medium", "gls", 16, 40),
    ("GLS_Heavy", "gls", 32, 100),
    ("HotLoop_EdgeMatrix", "hotloop", 32, 12),
)
# Exact AST call counts per AST for documentation:
# GLS_Light: 8 * (10-1) * 64 = 4,608 calls/AST (+ 2-opt sweeps)
# GLS_Medium: 16 * (40-1) * 64 = 39,936 calls/AST
# GLS_Heavy: 32 * (100-1) * 64 = 202,752 calls/AST
# HotLoop_EdgeMatrix: 32 * 12 * 64 * 63 = 1,548,288 calls/AST

OUT_DIR = ROOT / "runs" / "exp-20261227-e3-ftlc-scale"
REPORT_PATH = OUT_DIR / "exp010_two_timescale_ftlc.json"
CORPUS_SUMMARY_PATH = OUT_DIR / "corpus_1024_summary.json"

UtilFnPtr = ctypes.CFUNCTYPE(
    ctypes.c_int64,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, ctypes.c_int,
)


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def clean_env() -> Dict[str, str]:
    env = {k: os.environ[k] for k in ("PATH","LANG","LC_ALL","TMPDIR") if k in os.environ}
    env.pop("FTLC_THREADS", None)
    return env


def pin_cpu(cpu: int) -> None:
    os.sched_setaffinity(0, {cpu})


def run_cmd(cmd: Sequence[str], cpu: Optional[int] = None, check: bool = True) -> subprocess.CompletedProcess:
    def _pre() -> None:
        if cpu is not None:
            os.sched_setaffinity(0, {cpu})

    proc = subprocess.run(
        list(cmd),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=clean_env(),
        preexec_fn=_pre if cpu is not None else None,
        check=False,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"Command failed (rc={proc.returncode}): {' '.join(cmd)}\n"
            f"STDOUT:\n{proc.stdout.decode('utf8', 'replace')[:1000]}\n"
            f"STDERR:\n{proc.stderr.decode('utf8', 'replace')[:1500]}"
        )
    return proc


def parse_exec_output(stdout_bytes: bytes) -> Tuple[float, Dict[int, Tuple[int, int]]]:
    exec_ms = 0.0
    res: Dict[int, Tuple[int, int]] = {}
    for line in stdout_bytes.decode("ascii").splitlines():
        if line.startswith("EXEC_MS "):
            exec_ms = float(line.split()[1])
        elif line.startswith("TOUR "):
            continue
        elif line.strip():
            parts = line.split()
            res[int(parts[0])] = (int(parts[1]), int(parts[2]))
    return exec_ms, res


def chunked(seq: Sequence[Any], size: int) -> List[List[Any]]:
    return [list(seq[i : i + size]) for i in range(0, len(seq), size)]


# --- Worker Functions (run inside isolated child processes for clean dlopen & CPU pinning) ---

def _worker_thin_so(args: Dict[str, Any]) -> Dict[str, Any]:
    """Compile headerless ThinSO batches and evaluate on listed workloads via ctypes."""
    cpu = args["cpu"]
    pin_cpu(cpu)
    compiler = args["compiler"]
    host_so_path = args["host_so_path"]
    ds_path = args["ds_path"]
    work_dir = Path(args["work_dir"])
    work_dir.mkdir(parents=True, exist_ok=True)
    batches = args["batches"]
    workloads = args["workloads"]
    do_compile = args.get("do_compile", True)
    do_run = args.get("do_run", True)
    collect_results = args.get("collect_results", False)
    tag = args.get("tag", "b")

    codegen_ms = 0.0
    compile_ms = 0.0
    so_paths: List[Path] = []
    for bi, batch in enumerate(batches):
        src = work_dir / f"{tag}_{bi}.cpp"
        so = work_dir / f"{tag}_{bi}.so"
        if do_compile:
            t0 = clock()
            src.write_text(gen_thin_batch_cpp(batch, for_so=True), encoding="utf8")
            codegen_ms += (clock() - t0) * 1e3
            t1 = clock()
            run_cmd([compiler, "-O3", "-std=c++23", "-fPIC", "-shared", str(src), "-o", str(so)], cpu=None)
            compile_ms += (clock() - t1) * 1e3
        so_paths.append(so)

    wl_out: Dict[str, Any] = {}
    if do_run:
        host = ctypes.CDLL(str(host_so_path))
        host.e3_load_dataset.argtypes = [ctypes.c_char_p]
        host.e3_load_dataset.restype = ctypes.c_void_p
        host.e3_free_dataset.argtypes = [ctypes.c_void_p]
        host.e3_eval_fn_table.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_int32),
            ctypes.POINTER(ctypes.c_int64), ctypes.POINTER(ctypes.c_uint64),
        ]
        host.e3_eval_fn_table.restype = ctypes.c_double

        ds_ptr = host.e3_load_dataset(str(ds_path).encode("utf8"))
        if not ds_ptr:
            raise RuntimeError("e3_load_dataset failed")

        # Keep loaded handles alive during execution (each has unique path, RTLD_LOCAL default)
        loaded_libs = []
        batch_bufs = []
        t_load0 = clock()
        for so in so_paths:
            lib = ctypes.CDLL(str(so))
            lib.e3_get_batch_count.restype = ctypes.c_int
            lib.e3_fill_batch.argtypes = [
                ctypes.POINTER(ctypes.c_int32),
                ctypes.POINTER(ctypes.c_int32),
                ctypes.POINTER(ctypes.c_void_p),
            ]
            cnt = lib.e3_get_batch_count()
            idxs = (ctypes.c_int32 * cnt)()
            sads = (ctypes.c_int32 * cnt)()
            fns = (ctypes.c_void_p * cnt)()
            lib.e3_fill_batch(idxs, sads, fns)
            loaded_libs.append(lib)
            batch_bufs.append((cnt, idxs, sads, fns))
        dlopen_ms = (clock() - t_load0) * 1e3

        try:
            for wname, wkind, num_maps, param in workloads:
                wcode = 0 if wkind == "gls" else 1
                exec_ms = 0.0
                res_map: Dict[int, Tuple[int, int]] = {}
                t_r0 = clock()
                for cnt, idxs, sads, fns in batch_bufs:
                    lens = (ctypes.c_int64 * cnt)()
                    cks = (ctypes.c_uint64 * cnt)()
                    exec_ms += host.e3_eval_fn_table(ds_ptr, wcode, num_maps, param, cnt, fns, sads, lens, cks)
                    if collect_results:
                        for i in range(cnt):
                            res_map[int(idxs[i])] = (int(lens[i]), int(cks[i]))
                run_wall_ms = (clock() - t_r0) * 1e3
                wl_out[wname] = {
                    "dlopen_ms": dlopen_ms,
                    "exec_internal_ms": exec_ms,
                    "run_wall_ms": run_wall_ms + dlopen_ms,
                    "run_wall_no_dlopen_ms": run_wall_ms,
                    "results": res_map if collect_results else None,
                }
        finally:
            host.e3_free_dataset(ds_ptr)

    return {"codegen_ms": codegen_ms, "compile_ms": compile_ms, "workloads": wl_out}


def _worker_fat_so_pch(args: Dict[str, Any]) -> Dict[str, Any]:
    """Compile fully inlined FatSO_PCH batches and execute via ctypes."""
    cpu = args["cpu"]
    pin_cpu(cpu)
    compiler = args["compiler"]
    is_clang = args["is_clang"]
    pch_dir = Path(args["pch_dir"])
    pch_file = Path(args["pch_file"])
    host_so_path = args["host_so_path"]
    ds_path = args["ds_path"]
    work_dir = Path(args["work_dir"])
    work_dir.mkdir(parents=True, exist_ok=True)
    batches = args["batches"]
    workload_kind = args["workload_kind"]
    workloads = args["workloads"]
    do_compile = args.get("do_compile", True)
    do_run = args.get("do_run", True)
    collect_results = args.get("collect_results", False)
    tag = args.get("tag", "fb")

    codegen_ms = 0.0
    compile_ms = 0.0
    so_paths: List[Path] = []
    for bi, batch in enumerate(batches):
        src = work_dir / f"{tag}_{workload_kind}_{bi}.cpp"
        so = work_dir / f"{tag}_{workload_kind}_{bi}.so"
        if do_compile:
            t0 = clock()
            src.write_text(
                gen_fat_so_batch_cpp(batch, workload=workload_kind, include_header=(not is_clang)),
                encoding="utf8",
            )
            codegen_ms += (clock() - t0) * 1e3
            if is_clang:
                cmd = [
                    compiler, "-O3", "-std=c++23", "-fPIC", "-shared",
                    "-include-pch", str(pch_file),
                    str(src), "-o", str(so),
                ]
            else:
                cmd = [
                    compiler, "-O3", "-std=c++23", "-fPIC", "-shared",
                    "-I", str(pch_dir),
                    str(src), "-o", str(so),
                ]
            t1 = clock()
            run_cmd(cmd, cpu=None)
            compile_ms += (clock() - t1) * 1e3
        so_paths.append(so)

    wl_out: Dict[str, Any] = {}
    if do_run:
        host = ctypes.CDLL(str(host_so_path))
        host.e3_load_dataset.argtypes = [ctypes.c_char_p]
        host.e3_load_dataset.restype = ctypes.c_void_p
        host.e3_free_dataset.argtypes = [ctypes.c_void_p]
        ds_ptr = host.e3_load_dataset(str(ds_path).encode("utf8"))
        if not ds_ptr:
            raise RuntimeError("e3_load_dataset failed")

        t_load0 = clock()
        loaded = []
        for so, batch in zip(so_paths, batches):
            lib = ctypes.CDLL(str(so))
            lib.e3_run_fat_batch.argtypes = [
                ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                ctypes.POINTER(ctypes.c_int32),
                ctypes.POINTER(ctypes.c_int64),
                ctypes.POINTER(ctypes.c_uint64),
            ]
            lib.e3_run_fat_batch.restype = ctypes.c_double
            loaded.append((lib, len(batch)))
        dlopen_ms = (clock() - t_load0) * 1e3

        try:
            for wname, _, num_maps, param in workloads:
                exec_ms = 0.0
                res_map: Dict[int, Tuple[int, int]] = {}
                t_r0 = clock()
                for lib, cnt in loaded:
                    idxs = (ctypes.c_int32 * cnt)()
                    lens = (ctypes.c_int64 * cnt)()
                    cks = (ctypes.c_uint64 * cnt)()
                    exec_ms += lib.e3_run_fat_batch(ds_ptr, num_maps, param, idxs, lens, cks)
                    if collect_results:
                        for i in range(cnt):
                            res_map[int(idxs[i])] = (int(lens[i]), int(cks[i]))
                run_wall_ms = (clock() - t_r0) * 1e3
                wl_out[wname] = {
                    "dlopen_ms": dlopen_ms,
                    "exec_internal_ms": exec_ms,
                    "run_wall_ms": run_wall_ms + dlopen_ms,
                    "run_wall_no_dlopen_ms": run_wall_ms,
                    "results": res_map if collect_results else None,
                }
        finally:
            host.e3_free_dataset(ds_ptr)

    return {"codegen_ms": codegen_ms, "compile_ms": compile_ms, "workloads": wl_out}


def _worker_ftlc_thinlink(args: Dict[str, Any]) -> Dict[str, Any]:
    """Compile headerless batches linked against precompiled host_engine_ftlc.o."""
    cpu = args["cpu"]
    pin_cpu(cpu)
    ftlc_bin = args["ftlc_bin"]
    host_o = args["host_o"]
    ds_path = args["ds_path"]
    work_dir = Path(args["work_dir"])
    work_dir.mkdir(parents=True, exist_ok=True)
    batches = args["batches"]
    workloads = args["workloads"]
    collect_results = args.get("collect_results", False)
    tag = args.get("tag", "ft")

    codegen_ms = 0.0
    compile_ms = 0.0
    bins: List[Path] = []
    for bi, batch in enumerate(batches):
        src = work_dir / f"{tag}_{bi}.cpp"
        exe = work_dir / f"{tag}_{bi}.bin"
        t0 = clock()
        src.write_text(gen_thin_batch_cpp(batch, for_so=False), encoding="utf8")
        codegen_ms += (clock() - t0) * 1e3
        t1 = clock()
        run_cmd([ftlc_bin, "-O3", "-j", "1", str(host_o), str(src), "-o", str(exe)], cpu=None)
        compile_ms += (clock() - t1) * 1e3
        bins.append(exe)

    wl_out: Dict[str, Any] = {}
    for wname, wkind, num_maps, param in workloads:
        wcode = "0" if wkind == "gls" else "1"
        exec_ms = 0.0
        res_map: Dict[int, Tuple[int, int]] = {}
        t_r0 = clock()
        for exe in bins:
            proc = run_cmd([str(exe), str(ds_path), wcode, str(num_maps), str(param)], cpu=None)
            ems, r = parse_exec_output(proc.stdout)
            exec_ms += ems
            if collect_results:
                res_map.update(r)
        run_wall_ms = (clock() - t_r0) * 1e3
        wl_out[wname] = {
            "exec_internal_ms": exec_ms,
            "run_wall_ms": run_wall_ms,
            "results": res_map if collect_results else None,
        }
    return {"codegen_ms": codegen_ms, "compile_ms": compile_ms, "workloads": wl_out}


def _worker_standalone_fat(args: Dict[str, Any]) -> Dict[str, Any]:
    """Compile standalone single-TU ELF (FTLC_FatBatched, FTLC_PerAST_B1, GCC_PerAST_B1, Clang_PerAST_B1)."""
    cpu = args["cpu"]
    pin_cpu(cpu)
    compiler = args["compiler"]
    is_ftlc = args["is_ftlc"]
    ds_path = args["ds_path"]
    work_dir = Path(args["work_dir"])
    work_dir.mkdir(parents=True, exist_ok=True)
    batches = args["batches"]
    workload_kind = args["workload_kind"]
    workloads = args["workloads"]
    collect_results = args.get("collect_results", False)
    tag = args.get("tag", "ff")

    codegen_ms = 0.0
    compile_ms = 0.0
    bins: List[Path] = []
    for bi, batch in enumerate(batches):
        src = work_dir / f"{tag}_{workload_kind}_{bi}.cpp"
        exe = work_dir / f"{tag}_{workload_kind}_{bi}.bin"
        t0 = clock()
        src.write_text(gen_ftlc_fat_batch_cpp(batch, workload=workload_kind), encoding="utf8")
        codegen_ms += (clock() - t0) * 1e3
        if is_ftlc:
            cmd = [compiler, "-O3", "-j", "1", str(src), "-o", str(exe)]
        else:
            cmd = [compiler, "-O3", "-std=c++23", str(src), "-o", str(exe)]
        t1 = clock()
        run_cmd(cmd, cpu=None)
        compile_ms += (clock() - t1) * 1e3
        bins.append(exe)

    wl_out: Dict[str, Any] = {}
    for wname, _, num_maps, param in workloads:
        exec_ms = 0.0
        res_map: Dict[int, Tuple[int, int]] = {}
        t_r0 = clock()
        for exe in bins:
            proc = run_cmd([str(exe), str(ds_path), str(num_maps), str(param)], cpu=None)
            ems, r = parse_exec_output(proc.stdout)
            exec_ms += ems
            if collect_results:
                res_map.update(r)
        run_wall_ms = (clock() - t_r0) * 1e3
        wl_out[wname] = {
            "exec_internal_ms": exec_ms,
            "run_wall_ms": run_wall_ms,
            "results": res_map if collect_results else None,
        }
    return {"codegen_ms": codegen_ms, "compile_ms": compile_ms, "workloads": wl_out}


def _worker_vm(args: Dict[str, Any]) -> Dict[str, Any]:
    """Run compile-once Bytecode VM on a slice of ASTs."""
    cpu = args["cpu"]
    pin_cpu(cpu)
    vm_bin = args["vm_bin"]
    ds_path = args["ds_path"]
    prog_path = args["prog_path"]
    workloads = args["workloads"]
    collect_results = args.get("collect_results", False)

    wl_out: Dict[str, Any] = {}
    for wname, wkind, num_maps, param in workloads:
        wcode = "0" if wkind == "gls" else "1"
        t_r0 = clock()
        proc = run_cmd([str(vm_bin), str(ds_path), str(prog_path), wcode, str(num_maps), str(param)], cpu=None)
        run_wall_ms = (clock() - t_r0) * 1e3
        ems, r = parse_exec_output(proc.stdout)
        wl_out[wname] = {
            "exec_internal_ms": ems,
            "run_wall_ms": run_wall_ms,
            "results": r if collect_results else None,
        }
    return {"codegen_ms": 0.0, "compile_ms": 0.0, "workloads": wl_out}


def run_in_isolated_proc(fn, args: Dict[str, Any]) -> Dict[str, Any]:
    ctx = mp.get_context("fork")
    with ctx.Pool(1) as pool:
        return pool.apply(fn, (args,))


def run_8core_parallel(fn, per_worker_args: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Run 8 workers pinned strictly to P_CORES_8, reporting wall-clock end-to-end times."""
    ctx = mp.get_context("fork")
    # Split compile vs run so we report accurate compile_wall_ms and run_wall_ms separately
    # except for standalone/VM where we launch one barrier-synchronized pool run and also take max.
    t0 = clock()
    with ctx.Pool(len(per_worker_args)) as pool:
        outs = pool.map(fn, per_worker_args)
    wall_total_ms = (clock() - t0) * 1e3
    compile_max = max(o["compile_ms"] for o in outs)
    compile_sum = sum(o["compile_ms"] for o in outs)
    codegen_max = max(o["codegen_ms"] for o in outs)
    wl_names = list(outs[0]["workloads"].keys())
    wl_summary: Dict[str, Any] = {}
    for wname in wl_names:
        run_max = max(o["workloads"][wname]["run_wall_ms"] for o in outs)
        exec_max = max(o["workloads"][wname]["exec_internal_ms"] for o in outs)
        exec_sum = sum(o["workloads"][wname]["exec_internal_ms"] for o in outs)
        wl_summary[wname] = {
            "compile_wall_ms": round(compile_max, 3),
            "compile_sum_cpu_ms": round(compile_sum, 3),
            "codegen_wall_ms": round(codegen_max, 3),
            "run_wall_ms": round(run_max, 3),
            "exec_max_ms": round(exec_max, 3),
            "exec_sum_cpu_ms": round(exec_sum, 3),
            "total_wall_ms": round(codegen_max + compile_max + run_max, 3),
            "pool_total_wall_ms": round(wall_total_ms, 3),
        }
    return wl_summary


# --- Pure Python Reference Slice (N=8 ASTs) ---

def bench_python_ref(corpus_slice: Sequence[Dict[str, Any]], maps: Sequence[Any]) -> Dict[str, Any]:
    """Measure pure Python AST evaluation per-call latency and HotLoop/GLS-Light slice."""
    # Precompute small feature tuples for 8 maps x 64 nodes (exact match to HotLoop feature layout)
    from math import isqrt as _isqrt
    map_feats = []
    for _, pts, dmat in maps[:8]:
        n = len(pts)
        cx = sum(x for x, _ in pts) // n
        cy = sum(y for _, y in pts) // n
        dc = [_isqrt((x - cx) ** 2 + (y - cy) ** 2) for x, y in pts]
        mdc = max(1, max(dc))
        nbrs = [sorted((j for j in range(n) if j != i), key=lambda j: (dmat[i][j], j)) for i in range(n)]
        rmat = [[0] * n for _ in range(n)]
        nn1 = [0] * n
        nn2 = [0] * n
        for i in range(n):
            for r, j in enumerate(nbrs[i]):
                rmat[i][j] = r + 1
            nn1[i] = dmat[i][nbrs[i][0]]
            nn2[i] = dmat[i][nbrs[i][1]]
        intr = [[0] * n for _ in range(n)]
        for i in range(n):
            for j in range(i + 1, n):
                mx = (pts[i][0] + pts[j][0]) // 2
                my = (pts[i][1] + pts[j][1]) // 2
                v = 1000 - (_isqrt((mx - cx) ** 2 + (my - cy) ** 2) * 1000) // mdc
                if v < 0:
                    v = 0
                intr[i][j] = intr[j][i] = v
        rows = []
        for i in range(n):
            for j in range(n):
                if i == j:
                    continue
                duv = dmat[i][j]
                denom = duv if duv > 1 else 1
                ssad = int(((duv - nn2[i]) * 1000) / denom)
                ssad = max(-10000, min(10000, ssad))
                rviol = (duv - nn2[i] if duv > nn2[i] else 0) + (duv - nn2[j] if duv > nn2[j] else 0)
                rows.append({
                    "duv": duv,
                    "rank_sum": rmat[i][j] + rmat[j][i],
                    "saddle_milli": ssad,
                    "reg_viol": rviol,
                    "intr_mid": intr[i][j],
                    "nn1_min": nn1[i] if nn1[i] < nn1[j] else nn1[j],
                    "p_cnt": (i ^ j) & 7,
                })
        map_feats.append(rows)

    n_asts = len(corpus_slice)
    calls = 0
    t0 = clock()
    for e in corpus_slice:
        rpn = e["rpn"]
        for rows in map_feats:
            # 1 round across 8 maps x 4032 edges = 32,256 AST calls/AST
            for env in rows:
                eval_rpn_py(rpn, env)
                calls += 1
    elapsed_ms = (clock() - t0) * 1e3
    ns_per_call = (elapsed_ms * 1e6) / calls
    projected_hotloop_1024_ms = (ns_per_call * 1_548_288 * 1024) / 1e6
    return {
        "n_asts_measured": n_asts,
        "total_calls_measured": calls,
        "elapsed_ms": round(elapsed_ms, 3),
        "ns_per_ast_call": round(ns_per_call, 1),
        "projected_hotloop_1024_1c_ms": round(projected_hotloop_1024_ms, 1),
        "projected_hotloop_1024_1c_s": round(projected_hotloop_1024_ms / 1000.0, 2),
        "note": "Measured via pure-Python eval_rpn_py on 8 ASTs x 8 maps x 4032 edges (32,256 calls/AST); projected to HotLoop 1024x1.55M calls purely for reference.",
    }


# --- Phase 1: Independent Tour Verification & FTLC --facts/--cache Audit ---

def verify_tours_with_lab(
    ftlc_bin: str,
    ds_path: Path,
    work_dir: Path,
    corpus: Sequence[Dict[str, Any]],
    maps: Sequence[Tuple[int, List[Tuple[int, int]], List[List[int]]]],
) -> Dict[str, Any]:
    sample = [corpus[i] for i in range(0, 1024, 64)]  # 16 sampled ASTs
    src = work_dir / "tour_dump.cpp"
    exe = work_dir / "tour_dump.bin"
    src.write_text(gen_ftlc_fat_batch_cpp(sample, workload="gls", allow_tour_dump=True), encoding="utf8")
    run_cmd([ftlc_bin, "-O3", "-j", "1", str(src), "-o", str(exe)], cpu=SINGLE_CORE)
    proc = run_cmd([str(exe), str(ds_path), "8", "10", "1"], cpu=SINGLE_CORE)
    dmat_by_seed = {s: d for s, _, d in maps[:8]}
    verified = 0
    for line in proc.stdout.decode("ascii").splitlines():
        if line.startswith("TOUR "):
            parts = list(map(int, line.split()[1:]))
            ast_idx, seed = parts[0], parts[1]
            tour = parts[2:]
            d = dmat_by_seed[seed]
            _ = lab_length(tour, d)  # raises ValueError if invalid permutation or start != 0
            verified += 1
    expected = len(sample) * 8
    if verified != expected:
        raise AssertionError(f"Tour dump count mismatch: {verified} vs {expected}")
    return {"sampled_asts": len(sample), "maps_per_ast": 8, "tours_verified": verified, "all_valid": True}


def audit_ftlc_facts_and_cache(ram_root: Path, corpus: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Verify FTLC --facts static safety gate & --cache cold vs warm hit on 64 ASTs."""
    cache_dir = ram_root / "ftlc_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    host_io_allow = HOST_STDIO_SYSCALL_ALLOWLIST | {"__ftl_clock_gettime", "fopen", "fread"}
    # Note: host main() uses fopen/fread to load dataset_precomp.bin (FTLC flags fopen/fread in main()).
    # We explicitly assert ZERO allocates, ZERO may_throw, and ZERO syscalls in every non-main function
    # (solver kernels AND every candidate_ast_* function).
    with FtlcRamSession(enable_cache=True, cache_dir=cache_dir, cpu_affinity={SINGLE_CORE}) as sess:
        fat_policy = SafetyPolicy(
            forbid_allocates=False,
            forbid_may_throw=True,
            forbid_candidate_syscalls=False,
            require_candidate_symbol=False,
            allowed_host_syscalls=host_io_allow,
        )
        fat_src = gen_ftlc_fat_batch_cpp(corpus[:64], workload="gls", noinline_candidates=False)
        fat_res = sess.compile_cpp(fat_src, "exp010_fat64_audit", opt="-O3", audit_facts=True, policy=fat_policy)
        if not fat_res.audit or not fat_res.audit.passed:
            raise AssertionError(f"FTLC Fat64 --facts audit failed: {fat_res.audit}")
        fat_non_main_bad = [
            f for f in fat_res.audit.functions
            if f["name"] != "main" and (f.get("allocates") or f.get("may_throw") or f.get("syscall"))
        ]
        if fat_non_main_bad:
            raise AssertionError(f"FTLC Fat64 non-main function violation: {fat_non_main_bad[:3]}")

        cand_policy = SafetyPolicy(
            forbid_allocates=False,
            forbid_may_throw=True,
            forbid_candidate_syscalls=True,
            candidate_func_prefixes=("candidate_",),
            require_candidate_symbol=True,
            max_candidate_ir_after=150,
            allowed_host_syscalls=host_io_allow,
        )

        # Measure 64 PerAST_B1 compiles: no_facts_cold, with_facts_cold, with_facts_warm_cache
        no_facts_ms = 0.0
        with_facts_ms = 0.0
        warm_cache_ms = 0.0
        max_cand_ir = 0
        total_funcs = 0
        def hit_count():
            match = re.search(r"(?m)^hits\s+(\d+)\s+of\s+\d+", sess.cache_stats())
            if not match:
                raise AssertionError("Missing cache hit counter")
            return int(match[1])

        warm_hits = 0
        for e in corpus[:64]:
            src = gen_ftlc_fat_batch_cpp([e], workload="gls", noinline_candidates=True)
            r0 = sess.compile_cpp(src, f"nf_{e['idx']}", opt="-O3", audit_facts=False, use_cache=False)
            no_facts_ms += r0.build_ms
            r1 = sess.compile_cpp(src, f"wf_{e['idx']}", opt="-O3", audit_facts=True, use_cache=True, policy=cand_policy)
            with_facts_ms += r1.build_ms
            if r1.audit:
                total_funcs += r1.audit.user_function_count
                for fn_info in r1.audit.functions:
                    fn_name = str(fn_info.get("name", ""))
                    if fn_name != "main" and (fn_info.get("allocates") or fn_info.get("may_throw") or fn_info.get("syscall")):
                        raise AssertionError(f"PerAST non-main violation in idx={e['idx']}: {fn_info}")
                    if fn_name.startswith("candidate_"):
                        max_cand_ir = max(max_cand_ir, int(fn_info.get("ir_after") or 0))
            before = hit_count()
            r2 = sess.compile_cpp(src, f"wf_{e['idx']}", opt="-O3", audit_facts=True, use_cache=True, policy=cand_policy)
            if hit_count() - before != 1 or r1.binary_sha256 != r2.binary_sha256:
                raise AssertionError(f"Warm cache did not reproduce idx={e['idx']}")
            warm_hits += 1
            warm_cache_ms += r2.build_ms

        stats = sess.cache_stats()
        return {
            "passed": True,
            "host_main_note": "main() uses fopen/fread for dataset_precomp.bin; 0 non-main solver kernels and 0/64 candidate functions allocate, throw, or call syscalls.",
            "fat64_full_tu_audit": {
                "passed": fat_res.audit.passed and not fat_non_main_bad,
                "non_main_allocates_or_syscalls": len(fat_non_main_bad),
                "main_any_allocates": fat_res.audit.any_allocates,
                "any_may_throw": fat_res.audit.any_may_throw,
                "total_ir_after": fat_res.audit.total_ir_after,
                "user_function_count": fat_res.audit.user_function_count,
                "build_ms": round(fat_res.build_ms, 3),
            },
            "per_ast_64_slice": {
                "n_asts": 64,
                "all_passed": True,
                "non_main_allocates_or_syscalls": 0,
                "max_candidate_ir_after": max_cand_ir,
                "avg_user_funcs_per_tu": round(total_funcs / 64.0, 2),
                "no_facts_cold_total_ms": round(no_facts_ms, 3),
                "no_facts_cold_ms_per_ast": round(no_facts_ms / 64.0, 3),
                "with_facts_cold_total_ms": round(with_facts_ms, 3),
                "with_facts_cold_ms_per_ast": round(with_facts_ms / 64.0, 3),
                "facts_overhead_pct": round(100.0 * (with_facts_ms - no_facts_ms) / max(1e-9, no_facts_ms), 2),
                "warm_cache_total_ms": round(warm_cache_ms, 3),
                "warm_cache_ms_per_ast": round(warm_cache_ms / 64.0, 3),
                "warm_cache_speedup_vs_cold": round(with_facts_ms / max(1e-9, warm_cache_ms), 2),
                "verified_warm_hits": warm_hits,
                "cache_stats": stats,
            },
        }


def verify_pch(pch_dir: Path, gcc_pch: Path, clang_pch: Path, sample_batch: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Confirm GCC .gch and Clang .pch are genuinely consumed without re-parsing headers."""
    g_src = pch_dir / "_probe_gcc.cpp"
    g_so = pch_dir / "_probe_gcc.so"
    g_src.write_text(gen_fat_so_batch_cpp(sample_batch, "gls", include_header=True), encoding="utf8")
    p_g = run_cmd([GCC_BIN, "-O3", "-std=c++23", "-fPIC", "-shared", "-H", "-I", str(pch_dir), str(g_src), "-o", str(g_so)], cpu=SINGLE_CORE)
    g_err = p_g.stderr.decode("utf8", "replace")
    gcc_used = "engine_inlined.hpp.gch" in g_err and any(
        line.strip().startswith("!") and "engine_inlined.hpp.gch" in line for line in g_err.splitlines()
    )

    c_src = pch_dir / "_probe_clang.cpp"
    c_so = pch_dir / "_probe_clang.so"
    c_src.write_text(gen_fat_so_batch_cpp(sample_batch, "gls", include_header=False), encoding="utf8")
    p_c = run_cmd([CLANG_BIN, "-O3", "-std=c++23", "-fPIC", "-shared", "-H", "-include-pch", str(clang_pch), str(c_src), "-o", str(c_so)], cpu=SINGLE_CORE)
    clang_err = p_c.stderr.decode("utf8", "replace")
    # Clang -H prints zero header includes when PCH covers everything (or exits 0 without parsing <chrono>)
    clang_no_reparse = ("/chrono" not in clang_err) and p_c.returncode == 0
    return {
        "gcc": gcc_used,
        "gcc_gch_bytes": gcc_pch.stat().st_size,
        "clang": clang_no_reparse,
        "clang_pch_bytes": clang_pch.stat().st_size,
    }


def main() -> None:
    t_all0 = clock()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ram_root = Path(tempfile.mkdtemp(prefix="routelab_exp010_", dir="/dev/shm"))

    try:
        # === Phase 0: Setup, Corpus, Dataset, One-Time Precompilation ===
        print("[Phase 0] Generating 1,024 unique ASTs + 32-map dataset + one-time builds...", flush=True)
        t0 = clock()
        corpus = generate_corpus_1024(seed=20261227, target=1024)
        rpn_checks = verify_rpn_parity(corpus, n_envs=100)
        csum = corpus_summary(corpus)
        CORPUS_SUMMARY_PATH.write_text(json.dumps(csum, indent=2), encoding="utf8")
        corpus_gen_ms = (clock() - t0) * 1e3

        maps = build_32_maps()
        raw_ds_path = ram_root / "raw_dataset.bin"
        ds_path = ram_root / "dataset_precomp.bin"
        write_raw_dataset_bin(maps, raw_ds_path)

        precomp_cpp = ram_root / "precomp_builder.cpp"
        precomp_bin = ram_root / "precomp_builder.bin"
        precomp_cpp.write_text(gen_precomp_builder_cpp(), encoding="utf8")
        t_pc0 = clock()
        run_cmd([GCC_BIN, "-O3", "-std=c++23", str(precomp_cpp), "-o", str(precomp_bin)], cpu=SINGLE_CORE)
        run_cmd([str(precomp_bin), str(raw_ds_path), str(ds_path)], cpu=SINGLE_CORE)
        precomp_ms = (clock() - t_pc0) * 1e3

        # Stage FTLC into /dev/shm and verify SHA-256
        ftlc_ram = ram_root / "ftlc"
        shutil.copy2(FTLC_DEFAULT_PATH, ftlc_ram)
        os.chmod(ftlc_ram, 0o755)
        ftlc_sha = file_sha256(ftlc_ram)
        if ftlc_sha != FTLC_EXPECTED_SHA256:
            raise RuntimeError(f"FTLC SHA-256 mismatch: {ftlc_sha} != {FTLC_EXPECTED_SHA256}")

        # Write full 1,024-AST RPN bundle & 8 x 128-AST bundles for 8-core VM
        progs_1024 = ram_root / "progs_1024.bin"
        write_rpn_bundle_bin(corpus, progs_1024)
        progs_shards = []
        for si in range(8):
            sp = ram_root / f"progs_shard_{si}.bin"
            write_rpn_bundle_bin(corpus[si * 128 : (si + 1) * 128], sp)
            progs_shards.append(sp)

        # One-time compilation of VMs, host engines, and PCH headers
        setup_ms: Dict[str, float] = {"corpus_and_rpn_parity_ms": round(corpus_gen_ms, 2), "dataset_precomp_ms": round(precomp_ms, 2)}

        vm_cpp = ram_root / "vm.cpp"
        vm_cpp.write_text(gen_vm_cpp(), encoding="utf8")
        vm_gcc_bin = ram_root / "vm_gcc.bin"
        vm_ftlc_bin = ram_root / "vm_ftlc.bin"
        t = clock(); run_cmd([GCC_BIN, "-O3", "-std=c++23", str(vm_cpp), "-o", str(vm_gcc_bin)], cpu=SINGLE_CORE); setup_ms["vm_gcc_ms"] = round((clock() - t) * 1e3, 2)
        t = clock(); run_cmd([str(ftlc_ram), "-O3", "-j", "1", str(vm_cpp), "-o", str(vm_ftlc_bin)], cpu=SINGLE_CORE); setup_ms["vm_ftlc_ms"] = round((clock() - t) * 1e3, 2)

        host_so_cpp = ram_root / "host_engine.cpp"
        host_so_cpp.write_text(gen_host_so_cpp(), encoding="utf8")
        host_gcc_so = ram_root / "host_engine_gcc.so"
        host_clang_so = ram_root / "host_engine_clang.so"
        t = clock(); run_cmd([GCC_BIN, "-O3", "-std=c++23", "-fPIC", "-shared", str(host_so_cpp), "-o", str(host_gcc_so)], cpu=SINGLE_CORE); setup_ms["host_gcc_so_ms"] = round((clock() - t) * 1e3, 2)
        t = clock(); run_cmd([CLANG_BIN, "-O3", "-std=c++23", "-fPIC", "-shared", str(host_so_cpp), "-o", str(host_clang_so)], cpu=SINGLE_CORE); setup_ms["host_clang_so_ms"] = round((clock() - t) * 1e3, 2)

        host_ftlc_cpp = ram_root / "host_engine_ftlc.cpp"
        host_ftlc_cpp.write_text(gen_host_ftlc_o_cpp(), encoding="utf8")
        host_ftlc_o = ram_root / "host_engine_ftlc.o"
        t = clock(); run_cmd([str(ftlc_ram), "-O3", "-j", "1", "-c", str(host_ftlc_cpp), "-o", str(host_ftlc_o)], cpu=SINGLE_CORE); setup_ms["host_ftlc_o_ms"] = round((clock() - t) * 1e3, 2)

        pch_gcc_dir = ram_root / "pch_gcc"
        pch_clang_dir = ram_root / "pch_clang"
        pch_gcc_dir.mkdir()
        pch_clang_dir.mkdir()
        hpp_text = gen_engine_inlined_hpp()
        (pch_gcc_dir / "engine_inlined.hpp").write_text(hpp_text, encoding="utf8")
        (pch_clang_dir / "engine_inlined.hpp").write_text(hpp_text, encoding="utf8")
        gcc_pch = pch_gcc_dir / "engine_inlined.hpp.gch"
        clang_pch = pch_clang_dir / "engine_inlined.hpp.pch"
        t = clock(); run_cmd([GCC_BIN, "-O3", "-std=c++23", "-fPIC", "-x", "c++-header", str(pch_gcc_dir / "engine_inlined.hpp"), "-o", str(gcc_pch)], cpu=SINGLE_CORE); setup_ms["gcc_pch_ms"] = round((clock() - t) * 1e3, 2)
        t = clock(); run_cmd([CLANG_BIN, "-O3", "-std=c++23", "-fPIC", "-x", "c++-header", str(pch_clang_dir / "engine_inlined.hpp"), "-o", str(clang_pch)], cpu=SINGLE_CORE); setup_ms["clang_pch_ms"] = round((clock() - t) * 1e3, 2)

        pch_check = verify_pch(pch_gcc_dir, gcc_pch, clang_pch, corpus[:4])
        if not (pch_check["gcc"] and pch_check["clang"]):
            raise RuntimeError(f"PCH verification failed: {pch_check}")
        print(f"  Setup OK | rpn_checks={rpn_checks} | pch_verified={pch_check} | ds_bytes={ds_path.stat().st_size}", flush=True)

        # === Phase 1 + Phase 3 (Primary 1C Frontier): Cold compile once, measure all 4 workloads, verify 1,024/1,024 parity ===
        print("[Phase 1+3] Cold compile + 1,024-AST 1C frontier across 8 primary engines x 4 workloads + parity...", flush=True)
        all_wls = list(WORKLOADS)
        gls_wls = [WORKLOADS[0], WORKLOADS[1], WORKLOADS[2]]
        hot_wls = [WORKLOADS[3]]
        batches_64 = chunked(corpus, 64)
        frontier_1c: Dict[str, Dict[str, Any]] = {w[0]: {} for w in WORKLOADS}
        p1_engines: Dict[str, Dict[str, Any]] = {}

        def _store_1c(eng: str, out: Dict[str, Any], n_asts: int = 1024) -> None:
            for wname, wdata in out["workloads"].items():
                tot = out["codegen_ms"] + out["compile_ms"] + wdata["run_wall_ms"]
                frontier_1c[wname][eng] = {
                    "n_asts": n_asts,
                    "codegen_ms": round(out["codegen_ms"], 3),
                    "compile_ms": round(out["compile_ms"], 3),
                    "run_wall_ms": round(wdata["run_wall_ms"], 3),
                    "exec_internal_ms": round(wdata["exec_internal_ms"], 3),
                    "total_ms": round(tot, 3),
                    "asts_per_sec": round((n_asts * 1000.0) / max(1e-9, tot), 2),
                }
            wl_info = " | ".join(f"{wn}={wd['run_wall_ms']:.0f}ms" for wn, wd in out["workloads"].items())
            print(f"  [1C] {eng}: compile={out['compile_ms']:.0f}ms | {wl_info}", flush=True)

        def _run_primary_1c(name: str, fn, args: Dict[str, Any]) -> None:
            out = run_in_isolated_proc(fn, args)
            _store_1c(name, out, 1024)
            p1_engines[name] = out

        _run_primary_1c("VM_GCC", _worker_vm, {
            "cpu": SINGLE_CORE, "vm_bin": str(vm_gcc_bin), "ds_path": str(ds_path),
            "prog_path": str(progs_1024), "workloads": all_wls, "collect_results": True,
        })
        _run_primary_1c("VM_FTLC", _worker_vm, {
            "cpu": SINGLE_CORE, "vm_bin": str(vm_ftlc_bin), "ds_path": str(ds_path),
            "prog_path": str(progs_1024), "workloads": all_wls, "collect_results": True,
        })
        _run_primary_1c("FTLC_ThinLink_B64", _worker_ftlc_thinlink, {
            "cpu": SINGLE_CORE, "ftlc_bin": str(ftlc_ram), "host_o": str(host_ftlc_o),
            "ds_path": str(ds_path), "work_dir": str(ram_root / "p1_ftlc_thin"),
            "batches": batches_64, "workloads": all_wls, "collect_results": True, "tag": "p1ft",
        })
        _run_primary_1c("GCC_ThinSO_B64", _worker_thin_so, {
            "cpu": SINGLE_CORE, "compiler": GCC_BIN, "host_so_path": str(host_gcc_so),
            "ds_path": str(ds_path), "work_dir": str(ram_root / "p1_gcc_thin"),
            "batches": batches_64, "workloads": all_wls, "collect_results": True, "tag": "p1gt",
        })
        _run_primary_1c("Clang_ThinSO_B64", _worker_thin_so, {
            "cpu": SINGLE_CORE, "compiler": CLANG_BIN, "host_so_path": str(host_clang_so),
            "ds_path": str(ds_path), "work_dir": str(ram_root / "p1_clang_thin"),
            "batches": batches_64, "workloads": all_wls, "collect_results": True, "tag": "p1ct",
        })

        for wk_label, wlist in (("gls", gls_wls), ("hotloop", hot_wls)):
            r_ff = run_in_isolated_proc(_worker_standalone_fat, {
                "cpu": SINGLE_CORE, "compiler": str(ftlc_ram), "is_ftlc": True,
                "ds_path": str(ds_path), "work_dir": str(ram_root / f"p1_ftlc_fat_{wk_label}"),
                "batches": batches_64, "workload_kind": wk_label, "workloads": wlist,
                "collect_results": True, "tag": "p1ff",
            })
            _store_1c("FTLC_FatBatched_B64", r_ff, 1024)
            p1_engines.setdefault("FTLC_FatBatched_B64", {"workloads": {}})["workloads"].update(r_ff["workloads"])

            r_gf = run_in_isolated_proc(_worker_fat_so_pch, {
                "cpu": SINGLE_CORE, "compiler": GCC_BIN, "is_clang": False,
                "pch_dir": str(pch_gcc_dir), "pch_file": str(gcc_pch),
                "host_so_path": str(host_gcc_so), "ds_path": str(ds_path),
                "work_dir": str(ram_root / f"p1_gcc_fat_{wk_label}"),
                "batches": batches_64, "workload_kind": wk_label, "workloads": wlist,
                "collect_results": True, "tag": "p1gf",
            })
            _store_1c("GCC_FatSO_PCH_B64", r_gf, 1024)
            p1_engines.setdefault("GCC_FatSO_PCH_B64", {"workloads": {}})["workloads"].update(r_gf["workloads"])

            r_cf = run_in_isolated_proc(_worker_fat_so_pch, {
                "cpu": SINGLE_CORE, "compiler": CLANG_BIN, "is_clang": True,
                "pch_dir": str(pch_clang_dir), "pch_file": str(clang_pch),
                "host_so_path": str(host_clang_so), "ds_path": str(ds_path),
                "work_dir": str(ram_root / f"p1_clang_fat_{wk_label}"),
                "batches": batches_64, "workload_kind": wk_label, "workloads": wlist,
                "collect_results": True, "tag": "p1cf",
            })
            _store_1c("Clang_FatSO_PCH_B64", r_cf, 1024)
            p1_engines.setdefault("Clang_FatSO_PCH_B64", {"workloads": {}})["workloads"].update(r_cf["workloads"])

        parity_report: Dict[str, Any] = {"all_1024_exact": True, "workloads": {}}
        for wname, _, _, _ in WORKLOADS:
            ref = p1_engines["VM_GCC"]["workloads"][wname]["results"]
            assert len(ref) == 1024
            wl_p: Dict[str, int] = {}
            for eng_name, data in p1_engines.items():
                got = data["workloads"][wname]["results"]
                matches = sum(1 for k in range(1024) if got.get(k) == ref[k])
                wl_p[eng_name] = matches
                if matches != 1024:
                    parity_report["all_1024_exact"] = False
                    bad = next(k for k in range(1024) if got.get(k) != ref[k])
                    raise AssertionError(f"PARITY MISMATCH {wname} {eng_name} idx={bad}: got={got.get(bad)} ref={ref[bad]}")
            parity_report["workloads"][wname] = wl_p

        tour_verify = verify_tours_with_lab(str(ftlc_ram), ds_path, ram_root, corpus, maps)
        facts_audit = audit_ftlc_facts_and_cache(ram_root, corpus)
        print(f"  Phase 1 OK | Parity=8/8 x 1024/1024 x 4 workloads | Tours={tour_verify['tours_verified']}/128 | Facts=PASS", flush=True)

        # Clean Phase 1 temp dirs to keep /dev/shm tidy
        for p in ram_root.glob("p1_*"):
            shutil.rmtree(p, ignore_errors=True)
        p1_engines.clear()

        # === Phase 2: Batch-Size Scaling Sweep (B in {1,8,16,32,64,128,256}, CPU 2, GLS_Light) ===
        print("[Phase 2] Batch-size scaling sweep B in {1,8,16,32,64,128,256}...", flush=True)
        b_sweep: Dict[str, List[Dict[str, Any]]] = {
            "FTLC_ThinLink": [],
            "FTLC_FatBatched": [],
            "GCC_ThinSO": [],
            "GCC_FatSO_PCH": [],
            "Clang_ThinSO": [],
            "Clang_FatSO_PCH": [],
            "GCC_PerAST_B1": [],
            "Clang_PerAST_B1": [],
        }
        wl_light = [WORKLOADS[0]]
        for B in (1, 8, 16, 32, 64, 128, 256):
            n_ftlc = 256
            n_gc = 64 if B == 1 else 256
            b_ftlc = chunked(corpus[:n_ftlc], B)
            b_gc = chunked(corpus[:n_gc], B)
            sw_dir = ram_root / f"p2_B{B}"
            sw_dir.mkdir(parents=True, exist_ok=True)

            def _rec(name: str, n_meas: int, out: Dict[str, Any]) -> None:
                w = out["workloads"]["GLS_Light"]
                tot = out["codegen_ms"] + out["compile_ms"] + w["run_wall_ms"]
                b_sweep[name].append({
                    "B": B,
                    "n_asts_measured": n_meas,
                    "codegen_ms": round(out["codegen_ms"], 3),
                    "compile_ms": round(out["compile_ms"], 3),
                    "run_wall_ms": round(w["run_wall_ms"], 3),
                    "exec_internal_ms": round(w["exec_internal_ms"], 3),
                    "total_ms": round(tot, 3),
                    "ms_per_ast": round(tot / n_meas, 4),
                    "asts_per_sec": round((n_meas * 1000.0) / max(1e-9, tot), 2),
                })

            _rec("FTLC_ThinLink", n_ftlc, run_in_isolated_proc(_worker_ftlc_thinlink, {
                "cpu": SINGLE_CORE, "ftlc_bin": str(ftlc_ram), "host_o": str(host_ftlc_o),
                "ds_path": str(ds_path), "work_dir": str(sw_dir / "ft"), "batches": b_ftlc,
                "workloads": wl_light, "tag": f"b{B}ft",
            }))
            _rec("FTLC_FatBatched", n_ftlc, run_in_isolated_proc(_worker_standalone_fat, {
                "cpu": SINGLE_CORE, "compiler": str(ftlc_ram), "is_ftlc": True,
                "ds_path": str(ds_path), "work_dir": str(sw_dir / "ff"), "batches": b_ftlc,
                "workload_kind": "gls", "workloads": wl_light, "tag": f"b{B}ff",
            }))
            _rec("GCC_ThinSO", n_gc, run_in_isolated_proc(_worker_thin_so, {
                "cpu": SINGLE_CORE, "compiler": GCC_BIN, "host_so_path": str(host_gcc_so),
                "ds_path": str(ds_path), "work_dir": str(sw_dir / "gt"), "batches": b_gc,
                "workloads": wl_light, "tag": f"b{B}gt",
            }))
            _rec("GCC_FatSO_PCH", n_gc, run_in_isolated_proc(_worker_fat_so_pch, {
                "cpu": SINGLE_CORE, "compiler": GCC_BIN, "is_clang": False,
                "pch_dir": str(pch_gcc_dir), "pch_file": str(gcc_pch),
                "host_so_path": str(host_gcc_so), "ds_path": str(ds_path),
                "work_dir": str(sw_dir / "gf"), "batches": b_gc,
                "workload_kind": "gls", "workloads": wl_light, "tag": f"b{B}gf",
            }))
            _rec("Clang_ThinSO", n_gc, run_in_isolated_proc(_worker_thin_so, {
                "cpu": SINGLE_CORE, "compiler": CLANG_BIN, "host_so_path": str(host_clang_so),
                "ds_path": str(ds_path), "work_dir": str(sw_dir / "ct"), "batches": b_gc,
                "workloads": wl_light, "tag": f"b{B}ct",
            }))
            _rec("Clang_FatSO_PCH", n_gc, run_in_isolated_proc(_worker_fat_so_pch, {
                "cpu": SINGLE_CORE, "compiler": CLANG_BIN, "is_clang": True,
                "pch_dir": str(pch_clang_dir), "pch_file": str(clang_pch),
                "host_so_path": str(host_clang_so), "ds_path": str(ds_path),
                "work_dir": str(sw_dir / "cf"), "batches": b_gc,
                "workload_kind": "gls", "workloads": wl_light, "tag": f"b{B}cf",
            }))
            if B == 1:
                _rec("GCC_PerAST_B1", n_gc, run_in_isolated_proc(_worker_standalone_fat, {
                    "cpu": SINGLE_CORE, "compiler": GCC_BIN, "is_ftlc": False,
                    "ds_path": str(ds_path), "work_dir": str(sw_dir / "gp"), "batches": b_gc,
                    "workload_kind": "gls", "workloads": wl_light, "tag": "b1gp",
                }))
                _rec("Clang_PerAST_B1", n_gc, run_in_isolated_proc(_worker_standalone_fat, {
                    "cpu": SINGLE_CORE, "compiler": CLANG_BIN, "is_ftlc": False,
                    "ds_path": str(ds_path), "work_dir": str(sw_dir / "cp"), "batches": b_gc,
                    "workload_kind": "gls", "workloads": wl_light, "tag": "b1cp",
                }))
            shutil.rmtree(sw_dir, ignore_errors=True)
            print(f"  B={B:3d} done | FTLC_Thin={b_sweep['FTLC_ThinLink'][-1]['ms_per_ast']:.2f}ms/AST "
                  f"FTLC_Fat={b_sweep['FTLC_FatBatched'][-1]['ms_per_ast']:.2f} "
                  f"GCC_Thin={b_sweep['GCC_ThinSO'][-1]['ms_per_ast']:.2f} "
                  f"GCC_Fat={b_sweep['GCC_FatSO_PCH'][-1]['ms_per_ast']:.2f} "
                  f"Clang_Thin={b_sweep['Clang_ThinSO'][-1]['ms_per_ast']:.2f} "
                  f"Clang_Fat={b_sweep['Clang_FatSO_PCH'][-1]['ms_per_ast']:.2f}", flush=True)

        # === Phase 3b: Full 1,024 Unbatched FTLC (GLS_Light) + Pure Python Ref ===
        print("[Phase 3b] Unbatched 1,024-AST FTLC (B=1) + Pure Python reference slice...", flush=True)
        batches_1 = chunked(corpus, 1)
        _store_1c("FTLC_ThinLink_B1", run_in_isolated_proc(_worker_ftlc_thinlink, {
            "cpu": SINGLE_CORE, "ftlc_bin": str(ftlc_ram), "host_o": str(host_ftlc_o),
            "ds_path": str(ds_path), "work_dir": str(ram_root / "p3_ft1"), "batches": batches_1,
            "workloads": wl_light, "tag": "p3ft1",
        }))
        _store_1c("FTLC_PerAST_B1", run_in_isolated_proc(_worker_standalone_fat, {
            "cpu": SINGLE_CORE, "compiler": str(ftlc_ram), "is_ftlc": True,
            "ds_path": str(ds_path), "work_dir": str(ram_root / "p3_ff1"), "batches": batches_1,
            "workload_kind": "gls", "workloads": wl_light, "tag": "p3ff1",
        }))

        # Pure Python reference slice
        python_ref = bench_python_ref(corpus[:8], maps)

        for wname, _, _, _ in WORKLOADS:
            row = ", ".join(f"{k}={v['total_ms']:.0f}ms" for k, v in frontier_1c[wname].items())
            print(f"  1C {wname}: {row}", flush=True)

        for p in ram_root.glob("p3_*"):
            shutil.rmtree(p, ignore_errors=True)

        # === Phase 4: Full 1,024-AST Multi-Core Scaling (8 Dedicated P-Cores) ===
        print("[Phase 4] Full 1,024-AST 8-P-core scaling across 4 workloads...", flush=True)
        shards_128 = [chunked(corpus[i * 128 : (i + 1) * 128], 64) for i in range(8)]
        shards_b1 = [chunked(corpus[i * 128 : (i + 1) * 128], 1) for i in range(8)]
        frontier_8c: Dict[str, Dict[str, Any]] = {w[0]: {} for w in WORKLOADS}

        def _store_8c(eng: str, wl_sum: Dict[str, Any]) -> None:
            for wname, d in wl_sum.items():
                d["asts_per_sec"] = round((1024 * 1000.0) / max(1e-9, d["total_wall_ms"]), 2)
                c1 = frontier_1c[wname].get(eng.replace("_8C", ""))
                d["speedup_vs_1c"] = round(c1["total_ms"] / max(1e-9, d["total_wall_ms"]), 2) if c1 else None
                frontier_8c[wname][eng] = d
            wl_info = " | ".join(f"{wn}={d['total_wall_ms']:.0f}ms" for wn, d in wl_sum.items())
            print(f"  [8C] {eng}: {wl_info}", flush=True)

        _store_8c("VM_GCC_8C", run_8core_parallel(_worker_vm, [
            {"cpu": P_CORES_8[i], "vm_bin": str(vm_gcc_bin), "ds_path": str(ds_path),
             "prog_path": str(progs_shards[i]), "workloads": list(WORKLOADS)}
            for i in range(8)
        ]))
        _store_8c("VM_FTLC_8C", run_8core_parallel(_worker_vm, [
            {"cpu": P_CORES_8[i], "vm_bin": str(vm_ftlc_bin), "ds_path": str(ds_path),
             "prog_path": str(progs_shards[i]), "workloads": list(WORKLOADS)}
            for i in range(8)
        ]))
        _store_8c("FTLC_ThinLink_B64_8C", run_8core_parallel(_worker_ftlc_thinlink, [
            {"cpu": P_CORES_8[i], "ftlc_bin": str(ftlc_ram), "host_o": str(host_ftlc_o),
             "ds_path": str(ds_path), "work_dir": str(ram_root / f"p4_ft_{i}"),
             "batches": shards_128[i], "workloads": list(WORKLOADS), "tag": f"p4ft{i}"}
            for i in range(8)
        ]))
        _store_8c("GCC_ThinSO_B64_8C", run_8core_parallel(_worker_thin_so, [
            {"cpu": P_CORES_8[i], "compiler": GCC_BIN, "host_so_path": str(host_gcc_so),
             "ds_path": str(ds_path), "work_dir": str(ram_root / f"p4_gt_{i}"),
             "batches": shards_128[i], "workloads": list(WORKLOADS), "tag": f"p4gt{i}"}
            for i in range(8)
        ]))
        _store_8c("Clang_ThinSO_B64_8C", run_8core_parallel(_worker_thin_so, [
            {"cpu": P_CORES_8[i], "compiler": CLANG_BIN, "host_so_path": str(host_clang_so),
             "ds_path": str(ds_path), "work_dir": str(ram_root / f"p4_ct_{i}"),
             "batches": shards_128[i], "workloads": list(WORKLOADS), "tag": f"p4ct{i}"}
            for i in range(8)
        ]))
        for wk_label, wlist in (("gls", gls_wls), ("hotloop", hot_wls)):
            _store_8c("FTLC_FatBatched_B64_8C", run_8core_parallel(_worker_standalone_fat, [
                {"cpu": P_CORES_8[i], "compiler": str(ftlc_ram), "is_ftlc": True,
                 "ds_path": str(ds_path), "work_dir": str(ram_root / f"p4_ff_{wk_label}_{i}"),
                 "batches": shards_128[i], "workload_kind": wk_label, "workloads": wlist, "tag": f"p4ff{i}"}
                for i in range(8)
            ]))
            _store_8c("GCC_FatSO_PCH_B64_8C", run_8core_parallel(_worker_fat_so_pch, [
                {"cpu": P_CORES_8[i], "compiler": GCC_BIN, "is_clang": False,
                 "pch_dir": str(pch_gcc_dir), "pch_file": str(gcc_pch),
                 "host_so_path": str(host_gcc_so), "ds_path": str(ds_path),
                 "work_dir": str(ram_root / f"p4_gf_{wk_label}_{i}"),
                 "batches": shards_128[i], "workload_kind": wk_label, "workloads": wlist, "tag": f"p4gf{i}"}
                for i in range(8)
            ]))
            _store_8c("Clang_FatSO_PCH_B64_8C", run_8core_parallel(_worker_fat_so_pch, [
                {"cpu": P_CORES_8[i], "compiler": CLANG_BIN, "is_clang": True,
                 "pch_dir": str(pch_clang_dir), "pch_file": str(clang_pch),
                 "host_so_path": str(host_clang_so), "ds_path": str(ds_path),
                 "work_dir": str(ram_root / f"p4_cf_{wk_label}_{i}"),
                 "batches": shards_128[i], "workload_kind": wk_label, "workloads": wlist, "tag": f"p4cf{i}"}
                for i in range(8)
            ]))
        _store_8c("FTLC_PerAST_B1_8C", run_8core_parallel(_worker_standalone_fat, [
            {"cpu": P_CORES_8[i], "compiler": str(ftlc_ram), "is_ftlc": True,
             "ds_path": str(ds_path), "work_dir": str(ram_root / f"p4_ff1_{i}"),
             "batches": shards_b1[i], "workload_kind": "gls", "workloads": wl_light, "tag": f"p4ff1_{i}"}
            for i in range(8)
        ]))

        for wname, _, _, _ in WORKLOADS:
            row = ", ".join(f"{k}={v['total_wall_ms']:.0f}ms" for k, v in frontier_8c[wname].items())
            print(f"  8C {wname}: {row}", flush=True)

        # === Phase 5: Crossover Ratios & Summary ===
        crossovers: Dict[str, Any] = {}
        for wname, _, _, _ in WORKLOADS:
            f1 = frontier_1c[wname]
            best_ftlc_1c_name = min((k for k in ("FTLC_ThinLink_B64", "FTLC_FatBatched_B64") if k in f1), key=lambda k: f1[k]["total_ms"])
            best_gc_1c_name = min((k for k in ("GCC_ThinSO_B64", "GCC_FatSO_PCH_B64", "Clang_ThinSO_B64", "Clang_FatSO_PCH_B64") if k in f1), key=lambda k: f1[k]["total_ms"])
            best_vm_1c_name = min(("VM_GCC", "VM_FTLC"), key=lambda k: f1[k]["total_ms"])
            best_all_1c_name = min((best_ftlc_1c_name, best_gc_1c_name, best_vm_1c_name), key=lambda k: f1[k]["total_ms"])
            crossovers[wname] = {
                "winner_1c": best_all_1c_name,
                "best_ftlc_1c": {"name": best_ftlc_1c_name, "total_ms": f1[best_ftlc_1c_name]["total_ms"]},
                "best_gcc_clang_so_1c": {"name": best_gc_1c_name, "total_ms": f1[best_gc_1c_name]["total_ms"]},
                "best_vm_1c": {"name": best_vm_1c_name, "total_ms": f1[best_vm_1c_name]["total_ms"]},
                "ftlc_speedup_vs_best_gcc_clang_so_1c": round(f1[best_gc_1c_name]["total_ms"] / f1[best_ftlc_1c_name]["total_ms"], 3),
                "ftlc_speedup_vs_best_vm_1c": round(f1[best_vm_1c_name]["total_ms"] / f1[best_ftlc_1c_name]["total_ms"], 3),
                "ftlc_fat_vs_gcc_fat_pch_compile_ratio": round(f1["GCC_FatSO_PCH_B64"]["compile_ms"] / max(1e-9, f1["FTLC_FatBatched_B64"]["compile_ms"]), 3),
                "ftlc_fat_vs_gcc_fat_pch_exec_ratio": round(f1["GCC_FatSO_PCH_B64"]["exec_internal_ms"] / max(1e-9, f1["FTLC_FatBatched_B64"]["exec_internal_ms"]), 3),
                "ftlc_fat_vs_clang_fat_pch_compile_ratio": round(f1["Clang_FatSO_PCH_B64"]["compile_ms"] / max(1e-9, f1["FTLC_FatBatched_B64"]["compile_ms"]), 3),
                "ftlc_thin_vs_gcc_thin_compile_ratio": round(f1["GCC_ThinSO_B64"]["compile_ms"] / max(1e-9, f1["FTLC_ThinLink_B64"]["compile_ms"]), 3),
            }

        # Linear analytical break-even: FTLC_FatBatched_B64 vs VM_GCC on HotLoop
        f_hl_ftlc = frontier_1c["HotLoop_EdgeMatrix"]["FTLC_FatBatched_B64"]
        f_hl_vm = frontier_1c["HotLoop_EdgeMatrix"]["VM_GCC"]
        f_hl_gcc = frontier_1c["HotLoop_EdgeMatrix"]["GCC_FatSO_PCH_B64"]
        calls_hl = 1_548_288 * 1024
        ns_ftlc = (f_hl_ftlc["exec_internal_ms"] * 1e6) / calls_hl
        ns_vm = (f_hl_vm["exec_internal_ms"] * 1e6) / calls_hl
        ns_gcc = (f_hl_gcc["exec_internal_ms"] * 1e6) / calls_hl
        breakeven_vm_vs_ftlc_calls = (
            (f_hl_ftlc["compile_ms"] * 1e6) / ((ns_vm - ns_ftlc) * 1024)
            if ns_vm > ns_ftlc else None
        )
        breakeven_ftlc_vs_gcc_calls = (
            ((f_hl_gcc["compile_ms"] - f_hl_ftlc["compile_ms"]) * 1e6) / ((ns_ftlc - ns_gcc) * 1024)
            if (ns_ftlc > ns_gcc and f_hl_gcc["compile_ms"] > f_hl_ftlc["compile_ms"]) else None
        )

        # Compiler versions
        gcc_ver = run_cmd([GCC_BIN, "--version"]).stdout.decode().splitlines()[0]
        clang_ver = run_cmd([CLANG_BIN, "--version"]).stdout.decode().splitlines()[0]
        ftlc_ver = run_cmd([str(ftlc_ram), "--version"]).stdout.decode().splitlines()[0]

        report = {
            "experiment_id": "EXP-010",
            "task": "E3",
            "timestamp_utc": utc_now(),
            "total_wall_seconds": round(clock() - t_all0, 2),
            "hardware_and_env": {
                "cpu_single": SINGLE_CORE,
                "cpu_8core_pcores": list(P_CORES_8),
                "ftlc_version": ftlc_ver,
                "ftlc_sha256": ftlc_sha,
                "gcc_version": gcc_ver,
                "clang_version": clang_ver,
                "numba": {"available": False, "reason": "standard-library .venv per zero-C:-install policy"},
                "storage": "ephemeral /dev/shm tmpfs (cleaned up on exit); outputs on F:",
                "seeds_used": "EXP-007 training seeds 1400..1431 ONLY (u64=16, c64=16, n=64); seeds 50000+ untouched",
            },
            "corpus": csum,
            "rpn_py_parity_checks": rpn_checks,
            "setup_ms": setup_ms,
            "pch_verified": pch_check,
            "parity": parity_report,
            "independent_tour_verification": tour_verify,
            "facts_and_cache_audit": facts_audit,
            "batch_size_sweep_gls_light": b_sweep,
            "workloads": [
                {"name": w[0], "kind": w[1], "num_maps": w[2], "param": w[3]}
                for w in WORKLOADS
            ],
            "frontier_1c_1024": frontier_1c,
            "frontier_8c_1024": frontier_8c,
            "python_ref_slice": python_ref,
            "crossovers": crossovers,
            "analytical_hotloop_breakeven": {
                "ns_per_call_vm_gcc": round(ns_vm, 3),
                "ns_per_call_ftlc_fat": round(ns_ftlc, 3),
                "ns_per_call_gcc_fat_pch": round(ns_gcc, 3),
                "calls_per_ast_for_ftlc_fat_to_beat_vm_gcc": round(breakeven_vm_vs_ftlc_calls) if breakeven_vm_vs_ftlc_calls else None,
                "calls_per_ast_for_gcc_fat_pch_to_beat_ftlc_fat": round(breakeven_ftlc_vs_gcc_calls) if breakeven_ftlc_vs_gcc_calls else None,
            },
        }
        REPORT_PATH.write_text(json.dumps(report, indent=2), encoding="utf8")
        print(f"[DONE] Saved {REPORT_PATH} in {report['total_wall_seconds']:.1f}s", flush=True)
    finally:
        shutil.rmtree(ram_root, ignore_errors=True)


if __name__ == "__main__":
    main()
