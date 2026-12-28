"""Normalize production input for the bounded RouteLab replay. Python 3.10+, stdlib."""
from __future__ import annotations
import argparse, csv, hashlib, json
from collections import Counter, defaultdict
from pathlib import Path
from typing import NamedTuple


class Job(NamedTuple):
    submit: int
    key: int
    start: int
    run: int
    units: int
    user: str
    pool: str
    exclude: str = ""


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inputs(path):
    meta = json.loads(path.with_suffix(".json").read_text("utf8"))
    if sha(path) != meta["csv_sha256"]:
        raise ValueError("CSV failed integrity check")
    gpu = "daily_capacity" in meta
    extra = path.with_suffix(".vc.tsv" if gpu else ".requested.tsv")
    sources = {p.name: sha(p) for p in (path, extra)}
    if gpu and sha(extra) != meta["vc_sha256"]:
        raise ValueError("VC mapping hash mismatch")
    if not gpu and sha(extra) != meta["requested_sha256"]:
        raise ValueError("HPC mapping hash mismatch")
    estimated = set()
    if path.stem == "hpc2n":
        ids = path.with_suffix(".estimated.tsv")
        sources[ids.name] = sha(ids)
        with ids.open(encoding="utf8") as f:
            estimated = {int(x["id"]) for x in csv.DictReader(f, delimiter="\t")}
        if sha(ids) != meta["upstream_audit"]["estimated_sha256"] or len(estimated) != 77:
            raise ValueError("missing HPC2N exclusion IDs")
    calendar = meta.get("daily_capacity", [])
    if gpu:
        keys = set(calendar[0]["vc"])
        for i, day in enumerate(calendar):
            if (set(day["vc"]) != keys or min(day["vc"].values()) < 0
                    or sum(day["vc"].values()) != day["capacity"]
                    or day["start"] != calendar[0]["start"] + i * 86400):
                raise ValueError("inconsistent calendar")
    rows, seen = [], set()
    with path.open(encoding="utf8", newline="") as a, extra.open(encoding="utf8") as b:
        reader = csv.reader(a)
        aux = csv.reader(b, delimiter="\t")
        if next(reader) != "id submit start run units request group".split():
            raise ValueError("schema")
        if next(aux) != ["id", "vc" if gpu else "requested"]:
            raise ValueError("mapping schema")
        for row, (code, value) in zip(reader, aux, strict=True):
            key, submit, start, run, units = map(int, row[:5])
            if (key in seen or int(code) != key or not 0 <= submit <= start
                    or min(run, units) <= 0 or len(row) != 7):
                raise ValueError(f"invalid row {key}")
            seen.add(key)
            reason = ""
            if key in estimated:
                reason = "estimated_duration"
            elif gpu:
                if value not in keys:
                    reason = "unknown_vc"
            elif not value or int(value) != units:
                reason = "allocation_mismatch_or_missing"
            rows.append(Job(submit, key, start, run, units, row[6], value if gpu else "hpc", reason))
    if not estimated <= seen:
        raise ValueError("unmatched estimated jobs")
    return sorted(rows), meta, sources


def med_minutes(values):
    """Ceil exact sample median to minutes, respecting the audited core's range."""
    values.sort()
    n = len(values)
    return (values[(n - 1)//2] + values[n//2] + 119)//120


def fit(rows, cut):
    bins = defaultdict(list)
    for j in rows:
        if j.exclude or j.start + j.run >= cut:
            continue
        bins[()].append(j.run)
        bins[(j.units,)].append(j.run)
        if j.user:
            bins[(j.user,)].append(j.run)
            bins[(j.user, j.units)].append(j.run)
    if () not in bins:
        raise ValueError("no fully observed training jobs")
    return {k: med_minutes(v) for k,v in bins.items() if len(v) >= 20 or k == ()}, len(bins[()])


def forecast(j, model):
    width = model.get((j.units,), model[()])
    for label, key in (("user_width", (j.user, j.units)), ("user", (j.user,)),
                       ("width", (j.units,)), ("global", ())):
        if key in model:
            return min(model[key], 10000), min(width, 10000), label, model[key] > 10000
    raise AssertionError("no fallback")


def prepare(path, out):
    jobs, meta, sources = inputs(path)
    n = len(jobs)
    half = n // 2
    cut = jobs[half].submit
    end = max(j.submit for j in jobs if not j.exclude) + 1
    calendar = meta.get("daily_capacity", [])
    if calendar:
        if not calendar[0]["start"] <= cut < calendar[-1]["start"] + 86400:
            raise ValueError("split outside capacity coverage")
        end = min(end, calendar[-1]["start"] + 86400)
        at_cut = max(i for i, row in enumerate(calendar) if row["start"] <= cut)
        calendar = [r for r in calendar[at_cut:] if r["start"] < end]
        pools = sorted(calendar[0]["vc"])
    else:
        pools = ["hpc"]
        calendar = [dict(start=cut, vc={"hpc": meta["capacity"]}, capacity=meta["capacity"])]
    codes = {p:i for i,p in enumerate(pools)}
    maxcap = {p:max(day["vc"][p] for day in calendar) for p in pools}
    model, trained = fit(jobs[:half], cut)
    dropped, dropped_test, roles, levels = Counter(), Counter(), Counter(), Counter()
    clamped = oversized = 0
    folder = out / path.stem
    folder.mkdir(parents=True, exist_ok=True)
    with (folder/"input.txt").open("w", encoding="ascii", newline="\n") as f:
        print(cut, end, len(pools), len(calendar), file=f)
        for row in calendar:
            print(max(cut,row["start"]), row["capacity"], *(row["vc"][p] for p in pools), file=f)
        for i,j in enumerate(jobs):
            reason = j.exclude or ("beyond_calendar" if j.submit >= end else "")
            if reason:
                dropped[reason] += 1
                if i >= half:
                    dropped_test[reason] += 1
                continue
            if i >= half:
                role = "test"
            elif j.start >= cut:
                role = "pending"
            elif j.start + j.run > cut:
                role = "live"
            else:
                continue
            p, w, layer, clipped = forecast(j, model)
            roles[role] += 1
            if role == "test":
                levels[layer] += 1
                clamped += clipped
                oversized += j.units > maxcap[j.pool]
            # World file. Only release, units and forecasts enter the decision function.
            print(codes[j.pool], j.submit, j.units, p, w, j.start, j.run, j.key,
                  {"live":0, "pending":1, "test":2}[role], j.user or "-", file=f)
    info = dict(dataset=path.stem, inputs=sources, valid_rows=n, split_index=half,
                cut=cut, end=end, excluded=dict(dropped), test_excluded=dict(dropped_test),
                train_completed=trained, roles=dict(roles), prediction_tiers=dict(levels),
                forecast_clipped=clamped, max_width_exceeded=oversized, pool_ids=pools,
                capacity_min=min(row["capacity"] for row in calendar),
                capacity_max=max(row["capacity"] for row in calendar),
                input_sha256=sha(folder/"input.txt"))
    (folder/"input.json").write_text(json.dumps(info, indent=2, sort_keys=True)+"\n", encoding="utf8")
    print(path.stem, info["roles"], info["test_excluded"], "oversized", oversized, flush=True)
    return info


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("files", type=Path, nargs="+")
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    for path in args.files:
        prepare(path, args.out)
