"""Replay one or all normalized public datasets, without network or original run files."""
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import argparse
import json
import subprocess

import shadow_check
import shadow_check_borrow
import shadow_metrics
import shadow_prepare
import shadow_report
import shadow_stable
import shadow_support
import trace_exchange
import trace_exchange_mean
import trace_walltime

ROOT = Path(__file__).resolve().parents[1]
REFERENCE = ROOT / "results" / "summary.json"


def save(path, data):
    with path.open("x", encoding="utf8") as out:
        json.dump(data, out, indent=2, allow_nan=False)
        out.write("\n")


def build(apps):
    apps.mkdir()
    for compiler, tag in (("g++", "gcc"), ("clang++", "clang")):
        for engine in ("replay", "borrow"):
            subprocess.run([compiler, "-std=c++17", "-O3", "-Wall", "-Wextra", "-pedantic", "-Werror",
                            "-I", ROOT / "policy", ROOT / "tools" / f"shadow_{engine}.cpp",
                            ROOT / "policy" / "rl_policy.cpp", "-o", apps / f"{engine}-{tag}"],
                           check=True)


def replay(item):
    base, name = item
    gpu = name.startswith("helios_")
    src = base / ("gpu" if gpu else "hpc") / (name + ".csv")
    out = base / "results"
    apps = out / "apps"
    case = out / name
    shadow_prepare.prepare(src, out)
    for mode in (("partition", "pooled", "borrow") if gpu else ("partition",)):
        for tag in ("gcc", "clang"):
            engine = "borrow" if mode == "borrow" else "replay"
            suffix = "." + tag if tag == "clang" or mode == "borrow" else ""
            args = [apps / f"{engine}-{tag}", case / "input.txt", case / (mode + suffix)]
            if mode != "borrow":
                args.append(mode)
            subprocess.run(args, check=True)
        shadow_metrics.summary(case, mode)
    primary = shadow_check.dataset(case)
    shadow_support.analyze(case)
    borrow, wall = None, None
    if gpu:
        borrow = shadow_check_borrow.dataset(case)
        if any(borrow["zero_budget_vs_partition_start_differences"].values()):
            raise ValueError(f"zero-budget mismatch for {name}")
        shadow_stable.run(case, out / "stable" / name, apps)
    else:
        wall = trace_walltime.evaluate(name, out / "walltime", base=base, binary=apps / "replay-gcc")
    paired = out / "exchange" / f"{name}.json"
    save(paired, trace_exchange.audit(src))
    save(out / "exchange_mean" / paired.name, trace_exchange_mean.audit(src, paired))

    expected = shadow_report.read(REFERENCE)["primary"][shadow_report.NAMES[name]]
    measured = shadow_report.read(case / "partition.json")
    actual = {k: shadow_report.row(v) for k, v in measured["policies"].items()}
    if measured["n"] != expected["n"] or actual != expected["policies"]:
        raise ValueError(f"primary metrics differ for {name}")
    print(f"{name}: {measured['n']} test jobs, primary metrics match", flush=True)
    return name, primary, borrow, wall


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("work", type=Path, help="contains hpc/ and/or gpu/ and no results/ yet")
    cli.add_argument("--case", choices=["all", *shadow_report.NAMES], default="all")
    cli.add_argument("--workers", type=int, choices=(1, 2, 3, 4), default=1)
    args = cli.parse_args()
    base = args.work.resolve(strict=True)
    names = list(shadow_report.NAMES) if args.case == "all" else [args.case]
    for name in names:
        src = base / ("gpu" if name.startswith("helios_") else "hpc") / (name + ".csv")
        if not src.is_file():
            cli.error(f"missing normalized input {src}")
    output = base / "results"
    output.mkdir()
    for name in ("exchange", "exchange_mean", "walltime", "validation"):
        (output / name).mkdir()
    build(output / "apps")
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        rows = list(pool.map(replay, [(base, n) for n in names]))
    for slot, filename in enumerate(("validation/audit", "validation/borrow", "walltime/summary"), 1):
        datasets = {row[0]: row[slot] for row in rows if row[slot] is not None}
        save(output / (filename + ".json"), dict(ok=True, datasets=datasets))
    if args.case == "all":
        report = shadow_report.collect(base)
        save(output / "summary.json", report)
        if shadow_report.read(output / "summary.json") != shadow_report.read(REFERENCE):
            raise ValueError("aggregate drift: inspect the generated summary")
        print("All seven traces match results/summary.json, including post-hoc diagnostics.")


if __name__ == "__main__":
    main()
