"""FTLC RAM Compilation Engine, --facts Static Safety Gate, and Cross-Compiler Verifier.

Key design invariants (CF-Popper v0.2):
1. Stages reviewed C++ source and FTLC binary into /dev/shm (verifying SHA-256) to avoid
   network filesystem overhead. Only use a reviewed local binary.
2. Enforces a strict compile-time --facts static safety gate BEFORE any binary execution:
   - Zero heap allocations (allocates == null) across all user functions (or candidate funcs)
   - Zero exceptions (may_throw == null)
   - Zero unauthorized syscalls: candidate functions (marked candidate_*) must have syscall == null;
     host main() may only use whitelisted stdio flushing/reading/writing runtime callees.
   - Bounded post-optimization IR complexity (ir_after <= max_ir_after) to prevent code bloat.
3. Supports true FTLC result caching (--cache) by omitting FTLC_THREADS (using -j 1 instead)
   and verifying cache hits via `ftlc --cache=stats`.
4. Supports differential UB verification (`ftlc --diff-opt`) and `g++` cross-compiler parity.
"""
from dataclasses import dataclass, field
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from time import perf_counter as clock
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

FTLC_DEFAULT_PATH = Path(os.environ.get("FTLC_BIN") or shutil.which("ftlc") or "/usr/local/bin/ftlc")
FTLC_EXPECTED_SHA256 = "35bc9b7788f7ef1c1d06a6cd2fb5c19b9ebf605885cfb7be2b5abb9445e9a61c"

# Whitelisted stdio runtime helpers allowed ONLY inside trusted host main() I/O.
HOST_STDIO_SYSCALL_ALLOWLIST = frozenset({
    "__ftl_flush_raw",
    "__ftl_put_str",
    "__ftl_put_char",
    "__ftl_put_i32",
    "__ftl_put_i64",
    "__ftl_obuf_line",
    "__ftl_read_raw",
    "__ftl_refill",
    "__ftl_fill",
    "read",
    "write",
    "scanf",
    "printf",
    "puts",
    "putchar",
    "getchar",
    "fread",
    "fwrite",
    "fflush",
    "stdin",
    "stdout",
})


class SafetyGateError(RuntimeError):
    """Raised when a compiled kernel violates --facts safety or complexity policies."""


@dataclass
class SafetyPolicy:
    forbid_allocates: bool = True
    forbid_may_throw: bool = True
    forbid_candidate_syscalls: bool = True
    candidate_func_prefixes: Tuple[str, ...] = ("candidate_",)
    require_candidate_symbol: bool = False
    max_total_ir_after: Optional[int] = None
    max_candidate_ir_after: Optional[int] = None
    allowed_host_syscalls: frozenset = HOST_STDIO_SYSCALL_ALLOWLIST


@dataclass
class FactsAudit:
    passed: bool
    user_function_count: int
    total_ir_after: int
    total_code_bytes: int
    any_allocates: bool
    any_may_throw: bool
    syscalls_seen: List[Dict[str, str]]
    violations: List[str] = field(default_factory=list)
    functions: List[Dict] = field(default_factory=list)


@dataclass
class CompileResult:
    binary_path: Path
    build_ms: float
    elf_bytes: int
    source_sha256: str
    binary_sha256: str
    audit: Optional[FactsAudit]
    compiler: str
    cached: bool


def file_sha256(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _extract_callee_name(entry) -> str:
    if isinstance(entry, dict):
        return str(entry.get("callee") or entry.get("op") or entry.get("kind") or entry)
    return str(entry)


def audit_facts_json(facts: dict, policy: SafetyPolicy) -> FactsAudit:
    """Audit FTLC --facts JSON against SafetyPolicy before executing any compiled binary."""
    user_funcs = [f for f in facts.get("functions", []) if not f.get("runtime")]
    violations: List[str] = []
    syscalls_seen: List[Dict[str, str]] = []
    any_alloc = False
    any_throw = False
    total_ir = 0
    total_code = 0
    matched_candidates = 0

    for fn in user_funcs:
        fname = str(fn.get("shown") or fn.get("name") or "")
        ir_after = int(fn.get("ir_after", 0))
        code_bytes = int(fn.get("code_bytes", 0))
        total_ir += ir_after
        total_code += code_bytes
        is_candidate = any(fname.startswith(p) or f"::{p}" in fname for p in policy.candidate_func_prefixes)
        if is_candidate:
            matched_candidates += 1

        alloc = fn.get("allocates")
        if alloc:
            any_alloc = True
            if policy.forbid_allocates:
                violations.append(f"allocates forbidden in {fname}: {_extract_callee_name(alloc)}")

        mthrow = fn.get("may_throw")
        if mthrow:
            any_throw = True
            if policy.forbid_may_throw:
                violations.append(f"may_throw forbidden in {fname}: {_extract_callee_name(mthrow)}")

        sc = fn.get("syscall")
        if sc:
            callee = _extract_callee_name(sc)
            syscalls_seen.append({"function": fname, "callee": callee})
            if is_candidate and policy.forbid_candidate_syscalls:
                violations.append(f"candidate function {fname} performs syscall: {callee}")
            elif not is_candidate:
                # Allow whitelisted host stdio or helper calls within host code that only invoke stdio.
                # Note: FTLC propagates syscall upward from user callees; check raw callee name.
                if callee not in policy.allowed_host_syscalls and not any(
                    u.get("name") == callee or u.get("shown") == callee for u in user_funcs
                ):
                    violations.append(f"non-whitelisted syscall in {fname}: {callee}")

        if is_candidate and policy.max_candidate_ir_after is not None:
            if ir_after > policy.max_candidate_ir_after:
                violations.append(
                    f"candidate {fname} ir_after={ir_after} exceeds budget {policy.max_candidate_ir_after}"
                )

    if policy.require_candidate_symbol and policy.candidate_func_prefixes and matched_candidates == 0:
        violations.append(
            f"required candidate symbol ({policy.candidate_func_prefixes}) missing or inlined away in --facts"
        )

    if policy.max_total_ir_after is not None and total_ir > policy.max_total_ir_after:
        violations.append(f"total_ir_after={total_ir} exceeds budget {policy.max_total_ir_after}")

    return FactsAudit(
        passed=(len(violations) == 0),
        user_function_count=len(user_funcs),
        total_ir_after=total_ir,
        total_code_bytes=total_code,
        any_allocates=any_alloc,
        any_may_throw=any_throw,
        syscalls_seen=syscalls_seen,
        violations=violations,
        functions=[
            {
                "name": f.get("shown") or f.get("name"),
                "ir_before": f.get("ir_before"),
                "ir_after": f.get("ir_after"),
                "code_bytes": f.get("code_bytes"),
                "allocates": f.get("allocates"),
                "may_throw": f.get("may_throw"),
                "syscall": f.get("syscall"),
            }
            for f in user_funcs
        ],
    )


class FtlcRamSession:
    """Context manager staging FTLC and builds in /dev/shm with optional cache and --facts gate."""

    def __init__(
        self,
        ftlc_path: Path = FTLC_DEFAULT_PATH,
        verify_sha256: Optional[str] = FTLC_EXPECTED_SHA256,
        enable_cache: bool = False,
        cache_dir: Optional[Path] = None,
        jobs: int = 1,
        cpu_affinity: Optional[Iterable[int]] = None,
    ):
        self.ftlc_path = Path(ftlc_path)
        self.verify_sha256 = verify_sha256
        self.enable_cache = enable_cache
        self.external_cache_dir = Path(cache_dir) if cache_dir else None
        self.jobs = jobs
        self.cpu_affinity = set(cpu_affinity) if cpu_affinity is not None else None
        self._prev_affinity = None
        self._tmp = None
        self.ram: Optional[Path] = None
        self.ftlc_ram: Optional[Path] = None
        self.cache_dir: Optional[Path] = None
        self.env: Dict[str, str] = {}

    def __enter__(self) -> "FtlcRamSession":
        if not self.ftlc_path.is_file():
            raise FileNotFoundError(f"FTLC binary not found: {self.ftlc_path}")
        actual_sha = file_sha256(self.ftlc_path)
        if self.verify_sha256 and actual_sha != self.verify_sha256:
            raise RuntimeError(f"FTLC SHA-256 mismatch: {actual_sha} != {self.verify_sha256}")

        if self.cpu_affinity is not None and hasattr(os, "sched_setaffinity"):
            self._prev_affinity = os.sched_getaffinity(0)
            os.sched_setaffinity(0, self.cpu_affinity)

        self._tmp = tempfile.TemporaryDirectory(dir="/dev/shm", prefix="routelab-ftlc-")
        self.ram = Path(self._tmp.name)
        self.ftlc_ram = self.ram / "ftlc"
        shutil.copyfile(self.ftlc_path, self.ftlc_ram)
        self.ftlc_ram.chmod(0o700)
        if file_sha256(self.ftlc_ram) != actual_sha:
            raise RuntimeError("Staged FTLC binary verification failed")

        if self.external_cache_dir is not None:
            self.external_cache_dir.mkdir(parents=True, exist_ok=True)
            self.cache_dir = self.external_cache_dir
        else:
            self.cache_dir = self.ram / "ftlc_cache"
            self.cache_dir.mkdir(parents=True, exist_ok=True)

        # IMPORTANT: Do NOT set FTLC_THREADS when caching is enabled; FTLC disables cache if FTLC_THREADS is set!
        self.env = {
            "PATH": f"{self.ram}:/usr/bin:/bin",
            "HOME": str(self.ram),
            "TMPDIR": str(self.ram),
            "LC_ALL": "C",
            "OMP_NUM_THREADS": "1",
            "FTLC_CACHE_DIR": str(self.cache_dir),
        }
        if not self.enable_cache:
            self.env["FTLC_NOCACHE"] = "1"
        return self

    def __exit__(self, exc_type, exc, tb):
        if self._tmp is not None:
            self._tmp.cleanup()
            self._tmp = None
        if self._prev_affinity is not None and hasattr(os, "sched_setaffinity"):
            os.sched_setaffinity(0, self._prev_affinity)
            self._prev_affinity = None

    def cache_stats(self) -> str:
        p = subprocess.run(
            [str(self.ftlc_ram), "--cache=stats"],
            env=self.env, capture_output=True, text=True, timeout=10, check=True
        )
        return p.stdout

    def compile_cpp(
        self,
        source_code: str,
        name: str = "kernel",
        opt: str = "-O3",
        policy: Optional[SafetyPolicy] = SafetyPolicy(),
        extra_flags: Sequence[str] = (),
        use_cache: Optional[bool] = None,
        audit_facts: bool = True,
    ) -> CompileResult:
        """Compile C++ source in /dev/shm with FTLC and enforce --facts SafetyPolicy before returning."""
        assert self.ram is not None and self.ftlc_ram is not None
        src_path = self.ram / f"{name}.cpp"
        src_path.write_text(source_code, encoding="utf8")
        src_hash = file_sha256(src_path)
        out_path = self.ram / f"{name}.out"
        if out_path.exists():
            out_path.unlink()

        want_cache = self.enable_cache if use_cache is None else use_cache
        facts_key = sha256(f"{src_hash}|{opt}|{' '.join(extra_flags)}".encode("utf8")).hexdigest()[:24]
        cached_facts_path = (self.cache_dir / f"facts_{facts_key}.json") if self.cache_dir else None
        have_cached_facts = bool(want_cache and audit_facts and cached_facts_path and cached_facts_path.is_file())

        facts_path = self.ram / f"{name}.facts.json"
        if facts_path.exists():
            facts_path.unlink()

        cmd = [str(self.ftlc_ram), opt, "-j", str(self.jobs), "--diagnostics-format=json"]
        if want_cache:
            cmd.append("--cache")
        # Only pass --facts directly on uncached builds; passing --facts alongside --cache
        # prevents FTLC from populating the binary cache on the first compile.
        if audit_facts and not want_cache:
            cmd.append(f"--facts={facts_path}")
        cmd.extend(extra_flags)
        cmd.extend([str(src_path), "-o", str(out_path)])

        t0 = clock()
        p = subprocess.run(cmd, env=self.env, capture_output=True, timeout=45)
        build_ms = (clock() - t0) * 1000.0
        if p.returncode != 0:
            err = p.stderr.decode(errors="replace")[-2000:]
            raise RuntimeError(f"FTLC compile failed (rc={p.returncode}): {err}")

        audit_res: Optional[FactsAudit] = None
        if audit_facts:
            if have_cached_facts:
                facts_data = json.loads(cached_facts_path.read_text(encoding="utf8"))
            else:
                if not facts_path.is_file():
                    if want_cache:
                        env_nc = dict(self.env, FTLC_NOCACHE="1")
                        audit_out = self.ram / f"{name}.audit.out"
                        try:
                            subprocess.run(
                                [str(self.ftlc_ram), opt, "-j", str(self.jobs), f"--facts={facts_path}",
                                 *extra_flags, str(src_path), "-o", str(audit_out)],
                                env=env_nc, capture_output=True, timeout=45, check=True
                            )
                        finally:
                            audit_out.unlink(missing_ok=True)
                    else:
                        raise RuntimeError("FTLC did not produce expected --facts file")
                raw_facts_text = facts_path.read_text(encoding="utf8")
                facts_data = json.loads(raw_facts_text)
                if want_cache and cached_facts_path is not None:
                    cached_facts_path.write_text(raw_facts_text, encoding="utf8")
            if policy is not None:
                audit_res = audit_facts_json(facts_data, policy)
                if not audit_res.passed:
                    out_path.unlink(missing_ok=True)
                    raise SafetyGateError("; ".join(audit_res.violations))

        return CompileResult(
            binary_path=out_path,
            build_ms=build_ms,
            elf_bytes=out_path.stat().st_size,
            source_sha256=src_hash,
            binary_sha256=file_sha256(out_path),
            audit=audit_res,
            compiler="ftlc",
            cached=want_cache,
        )

    def run_binary(
        self,
        binary_path: Path,
        args: Sequence[str] = (),
        stdin_bytes: Optional[bytes] = None,
        timeout_s: float = 30.0,
    ) -> Tuple[bytes, float]:
        t0 = clock()
        p = subprocess.run(
            [str(binary_path), *args],
            input=stdin_bytes,
            env=self.env,
            capture_output=True,
            timeout=timeout_s,
        )
        run_ms = (clock() - t0) * 1000.0
        if p.returncode != 0:
            err = p.stderr.decode(errors="replace")[-1000:]
            raise RuntimeError(f"Binary failed (rc={p.returncode}): {err}")
        return p.stdout, run_ms

    def verify_diff_opt_and_gcc(
        self,
        source_code: str,
        name: str = "verify",
        args: Sequence[str] = (),
        stdin_bytes: Optional[bytes] = None,
        check_ubsan: bool = True,
        check_gcc: bool = True,
    ) -> Dict[str, object]:
        """Differential verification: FTLC -O3 vs FTLC -O0 vs FTLC UBSan vs g++ -O3."""
        assert self.ram is not None and self.ftlc_ram is not None
        src_path = self.ram / f"{name}.cpp"
        src_path.write_text(source_code, encoding="utf8")
        env_nc = dict(self.env, FTLC_NOCACHE="1")

        outputs = {}
        for tag, cmd_prefix in (
            ("ftlc_O3", [str(self.ftlc_ram), "-O3", "-j", str(self.jobs)]),
            ("ftlc_O0", [str(self.ftlc_ram), "-O0", "-j", str(self.jobs)]),
        ):
            out_b = self.ram / f"{name}_{tag}.out"
            subprocess.run([*cmd_prefix, str(src_path), "-o", str(out_b)],
                           env=env_nc, capture_output=True, timeout=45, check=True)
            out_bytes, _ = self.run_binary(out_b, args=args, stdin_bytes=stdin_bytes)
            outputs[tag] = out_bytes

        if check_ubsan:
            out_b = self.ram / f"{name}_ubsan.out"
            subprocess.run([str(self.ftlc_ram), "-O1", "-fsanitize=undefined", "-j", str(self.jobs),
                            str(src_path), "-o", str(out_b)],
                           env=env_nc, capture_output=True, timeout=45, check=True)
            out_bytes, _ = self.run_binary(out_b, args=args, stdin_bytes=stdin_bytes)
            outputs["ftlc_ubsan"] = out_bytes

        if check_gcc and shutil.which("g++"):
            out_b = self.ram / f"{name}_gcc.out"
            subprocess.run(["/usr/bin/g++", "-O3", "-std=c++23", str(src_path), "-o", str(out_b)],
                           env=env_nc, capture_output=True, timeout=45, check=True)
            out_bytes, _ = self.run_binary(out_b, args=args, stdin_bytes=stdin_bytes)
            outputs["g++_O3"] = out_bytes

        unique = set(outputs.values())
        return {
            "all_matched": len(unique) == 1,
            "arms_checked": list(outputs.keys()),
            "output_bytes": len(next(iter(unique))),
        }
