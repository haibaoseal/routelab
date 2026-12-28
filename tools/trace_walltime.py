"""Post-hoc HPC sensitivity. Reuse the frozen binary and change only full minutes."""
from __future__ import annotations
import csv
import hashlib
import json
from pathlib import Path
import subprocess

POLICIES = "fit easy sjf k2 guard_sjf guard_k2 coarse_k2".split()
DATASETS = ("kth", "sdsc", "hpc2n")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check(valid, message):
    if not valid:
        raise ValueError(message)


def new_minutes(request, original):
    if not request:
        return original
    sec = int(request)
    check(sec > 0, "nonpositive submission-time limit")
    return min((sec + 59)//60, 10000)


def rewrite(source, table, target):
    """One join per warm-start or test job, never substitute an observed duration."""
    requested = {}
    for row in csv.DictReader(table):
        key = int(row["id"])
        check(key not in requested, "duplicate local CSV id")
        requested[key] = row["request"]
    header = source.readline()
    cut, end, pools, days = map(int, header.split())
    check(pools == days == 1 and cut < end, "expected single HPC calendar")
    capacity = source.readline()
    target.write(header + capacity)
    roles = {role:dict(n=0, fallback=0, clipped=0, changed=0, old_overruns=0,
                       new_overruns=0, old_excess_units_s=0, new_excess_units_s=0)
             for role in ("live", "pending", "test")}
    for line in source:
        parts = line.rstrip("\n").split(" ")
        check(len(parts) == 10 and parts[8] in ("0","1","2"), "malformed world row")
        key = int(parts[7])
        check(key in requested, "unknown or duplicate world id")
        request = requested.pop(key)
        old = int(parts[3])
        new = new_minutes(request, old)
        target.write(" ".join(parts[:3] + [str(new)] + parts[4:]) + "\n")
        # The assigned width and run seconds below are used only for retrospective errors.
        d = roles[("live","pending","test")[int(parts[8])]]
        d["n"] += 1
        d["fallback"] += int(not request)
        d["clipped"] += int(bool(request) and int(request) > 600000)
        d["changed"] += int(old != new)
        for which, minutes in (("old", old), ("new", new)):
            excess = max(0, int(parts[6]) - 60*minutes)
            d[which+"_overruns"] += int(excess > 0)
            d[which+"_excess_units_s"] += int(parts[2])*excess
    return roles


def summarize(waits, unstarted):
    n = len(waits)
    check(n > 0 and 0 <= unstarted <= n, "empty or invalid test set")
    waits.sort()
    return dict(n=n, total_wait_s=sum(waits), unstarted=unstarted,
                p99_s=waits[(99*n-1)//100])


def diff(row, reference):
    return {k:row[k]-reference[k] for k in ("total_wait_s", "unstarted", "p99_s")}


def paired(world, changed, before, after):
    """Compare starts on the exact same role-2 rows. Test invariance of both controls."""
    old_header = world.readline()
    cut, end, _, _ = map(int, old_header.split())
    check(changed.readline() == old_header and changed.readline() == world.readline(),
          "world calendar changed")
    check(before.readline().split() == after.readline().split() == POLICIES, "policy order")
    values = {"history":[]}
    values.update({(model,p):[] for model in ("median", "walltime") for p in POLICIES})
    missed = dict.fromkeys(values, 0)
    for src, dest, prev, cur in zip(world, changed, before, after, strict=True):
        a, b = src.split(), dest.split()
        check(len(a) == 10 and a[:3]+a[4:] == b[:3]+b[4:], "unintended world change")
        x, y = tuple(map(int, prev.split())), tuple(map(int, cur.split()))
        check(len(x) == len(y) == len(POLICIES) and x[0] == y[0] and x[-1] == y[-1],
              "fit/coarse_k2 control changed")
        if a[8] != "2":
            continue
        submit, history = int(a[1]), int(a[5])
        check(cut <= submit < end and submit <= history, "test bounds")
        values["history"].append(min(history, end)-submit)
        missed["history"] += int(history >= end)
        for model, starts in (("median",x), ("walltime",y)):
            for p, start in zip(POLICIES, starts, strict=True):
                check(submit <= start <= end, "invalid start")
                values[model,p].append(start-submit)
                missed[model,p] += int(start == end)
    out = {"history":summarize(values["history"], missed["history"])}
    for model in ("median","walltime"):
        out[model] = {p:summarize(values[model,p], missed[model,p]) for p in POLICIES}
    return out


def counters(path):
    with path.open(encoding="ascii") as f:
        rows = list(csv.DictReader(f, delimiter=" "))
    check([r["policy"] for r in rows] == POLICIES, "missing counter data")
    return {r["policy"]:{k:int(r[k]) for k in ("backfills","backfill_overruns","overcap_pool_s")}
            for r in rows}


def evaluate(name, out, *, base, binary):
    old = base / "results" / name
    dest = out / name
    dest.mkdir()
    table = base / "hpc" / (name+".csv")
    info = json.loads((old/"input.json").read_text(encoding="utf-8"))
    check(sha(table) == info["inputs"][table.name]
          and sha(old/"input.txt") == info["input_sha256"], "master input checksum")
    with ((old/"input.txt").open(encoding="ascii") as src, table.open(encoding="utf-8") as t,
          (dest/"input.txt").open("x", encoding="ascii", newline="\n") as target):
        roles = rewrite(src, t, target)
    check({k:v["n"] for k,v in roles.items() if v["n"]} == info["roles"], "role count mismatch")
    subprocess.run([str(binary), "input.txt", "partition", "partition"], check=True, cwd=dest,
                   env={"PATH":"/usr/bin:/bin","TMPDIR":str(dest)})
    with ((old/"input.txt").open(encoding="ascii") as original,
          (dest/"input.txt").open(encoding="ascii") as variant,
          (old/"partition.starts").open(encoding="ascii") as before,
          (dest/"partition.starts").open(encoding="ascii") as after):
        metrics = paired(original, variant, before, after)
    check(metrics["history"]["n"] == roles["test"]["n"], "test count mismatch")
    for model, path in (("median",old), ("walltime",dest)):
        counts = counters(path/"partition.stats")
        for p in POLICIES:
            metrics[model][p].update(counts[p])
    for p in ("fit", "coarse_k2"):
        check(metrics["median"][p] == metrics["walltime"][p], "control statistic mismatch")
    deltas = {p:dict(vs_fit=diff(m, metrics["walltime"]["fit"]),
                     vs_median=diff(m, metrics["median"][p]),
                     vs_history=diff(m, metrics["history"]))
              for p,m in metrics["walltime"].items()}
    hashes = {title:{key:sha(path/key) for key in ("input.txt","partition.starts","partition.stats")}
              for title,path in (("original",old), ("variant",dest))}
    return dict(cut=info["cut"], end=info["end"], capacity=info["capacity_max"],
                csv_sha256=info["inputs"][table.name], hashes=hashes, roles=roles,
                metrics=metrics, walltime_minus=deltas)
