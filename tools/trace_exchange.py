"""Offline, zero-gap, equal-width pair exchanges on public production logs.

Eligibility depends on the realized historical schedule. Once the pair is
fixed, the three non-oracle rules use only the two visible submissions and
a predictor frozen strictly before the first test submission.
"""
import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
from hashlib import sha256
from itertools import groupby
import json
from pathlib import Path
from typing import NamedTuple


POLICIES = ("history", "request", "predicted", "guarded", "oracle")
SUPPORT = 20
HEADER = ["id", "submit", "start", "run", "units", "request", "group"]


class Visible(NamedTuple):
    pool: str
    group: str
    units: int
    request: int | None


@dataclass(frozen=True, slots=True)
class Job:
    id: int
    submit: int
    start: int
    run: int
    units: int
    request: int | None
    group: str
    pool: str | None

    @property
    def end(self):
        return self.start + self.run

    def visible(self):
        if self.pool is None:
            raise ValueError("unknown or mismatched resource class")
        return Visible(self.pool, self.group, self.units, self.request)


def digest(path):
    h = sha256()
    with path.open("rb") as src:
        for part in iter(lambda: src.read(1024*1024), b""):
            h.update(part)
    return h.hexdigest()


def read_jobs(path):
    path = Path(path)
    sides = [(label, path.with_suffix("." + label + ".tsv")) for label in ("requested", "vc")]
    found = [(label, f) for label, f in sides if f.is_file()]
    if len(found) > 1:
        raise ValueError("ambiguous resource sidecars")
    mode = found[0][0] if found else "fixture"
    if ((path.parent.name == "hpc" or path.stem in ("kth", "sdsc", "hpc2n")) and mode != "requested"
            or (path.parent.name == "gpu" or path.stem.startswith("helios_")) and mode != "vc"):
        raise ValueError("missing required width or VC sidecar")
    side, jobs, seen = {}, [], set()
    info = dict(mode=mode, csv_sha256=digest(path))
    if found:
        _, f = found[0]
        info.update(sidecar=f.name, sidecar_sha256=digest(f))
        with f.open("r", newline="", encoding="utf-8-sig") as src:
            rows = csv.reader(src, delimiter="\t")
            if next(rows, None) != ["id", mode]:
                raise ValueError("sidecar columns")
            for ident, value in rows:
                i = int(ident)
                if i in side:
                    raise ValueError("duplicate sidecar id")
                side[i] = value.strip()
    with path.open("r", newline="", encoding="utf-8-sig") as src:
        rows = csv.reader(src)
        if next(rows, None) != HEADER:
            raise ValueError("CSV columns")
        for ident, sub, start, run, units, request, group in rows:
            i, sub, start, run, units = map(int, (ident, sub, start, run, units))
            req = int(request) if request.strip() else None
            if i in seen or start < sub or run <= 0 or units <= 0 or (req is not None and req <= 0):
                raise ValueError(f"invalid row or duplicate id {i}")
            seen.add(i)
            pool = "common"
            if found:
                if i not in side:
                    raise ValueError(f"sidecar missing row {i}")
                value = side.pop(i)
                if mode == "requested":
                    pool = "common" if value and int(value) == units else None
                else:
                    pool = value if value and value.lower() not in {"-1", "na", "null", "unknown"} else None
            jobs.append(Job(i, sub, start, run, units, req, group.strip(), pool))
    if side:
        raise ValueError("extra sidecar rows")
    if len(jobs) < 2:
        raise ValueError("insufficient records")
    return sorted(jobs, key=lambda j: (j.submit, j.id)), info


def percentile(values, q):
    """Nearest rank on an already sorted list."""
    return values[(len(values)*q + 99)//100 - 1] if values else None


def stats(values):
    seq = sorted(values)
    return dict(n=len(seq), sum=sum(seq), p50=percentile(seq, 50), p95=percentile(seq, 95),
                p99=percentile(seq, 99), max=seq[-1] if seq else None)


def contexts(x):
    if x.group:
        yield x.pool, x.group, x.units
        yield x.pool, x.group, None
    yield x.pool, None, x.units
    yield x.pool, None, None


def calibrate(train, cutoff):
    samples = defaultdict(list)
    completed = used = 0
    latest = None
    for job in train:
        if job.end >= cutoff:
            continue
        completed += 1
        if job.pool is None:
            continue
        used += 1
        latest = job.end if latest is None else max(latest, job.end)
        for key in contexts(job.visible()):
            samples[key].append(job.run)
    model = {}
    for key, values in samples.items():
        if len(values) >= SUPPORT:
            values.sort()
            model[key] = tuple(percentile(values, q) for q in (25, 50, 75))
    return model, dict(completed=completed, used=used, latest_end=latest, support=SUPPORT, cells=len(model))


def estimate(model, visible):
    return next((model[k] for k in contexts(visible) if k in model), None)


def decide(a: Visible, b: Visible, model):
    """No access to actual starts, durations, end times or evaluation outcomes."""
    request = None if a.request is None or b.request is None else b.request < a.request
    x, y = estimate(model, a), estimate(model, b)
    if x is None or y is None:
        return dict(request=request, predicted=None, guarded=None)
    return dict(request=request, predicted=y[1] < x[1], guarded=y[2] < x[0])


def certify(a, b):
    """Compare all signed changes of the piecewise constant occupancy functions."""
    if (a.pool is None or a.pool != b.pool or a.units != b.units or a.id == b.id
            or a.end != b.start or b.submit > a.start or a.start < a.submit):
        raise ValueError("invalid exchange")
    mid = a.start + b.run
    end = mid + a.run
    if end != b.end:
        raise ValueError("changed endpoint")

    def changes(rows):
        events = Counter()
        for j, start in rows:
            if start < j.submit:
                raise ValueError("starts before release")
            events[j.pool, start] += j.units
            events[j.pool, start+j.run] -= j.units
        return events

    if changes(((a, a.start), (b, b.start))) != changes(((b, a.start), (a, mid))):
        raise ValueError("aggregate occupancy changed")


def match(jobs):
    """Input in (submit, numeric ID) order. Greedy seam matching uses no score."""
    starts = defaultdict(list)
    for i, j in enumerate(jobs):
        if j.pool is not None:
            starts[j.start, j.pool, j.units].append(i)

    def seam(i):
        j = jobs[i]
        return j.end, j.pool, j.units

    left = sorted((i for i, j in enumerate(jobs) if j.pool is not None and seam(i) in starts), key=seam)
    matched, pairs = set(), []
    edges = 0
    for key, group in groupby(left, key=seam):
        right = starts[key]
        submissions = [jobs[i].submit for i in right]
        cursor = 0
        for i in group:
            a = jobs[i]
            limit = bisect_right(submissions, a.start)
            edges += limit
            if i in matched or cursor >= limit:
                continue
            j = right[cursor]
            # A positive-duration job starting here cannot have finished at an earlier seam.
            if j in matched:
                raise ValueError("reused job")
            cursor += 1
            certify(a, jobs[j])
            matched.update((i, j))
            pairs.append((i, j))
    return pairs, edges


def serial_subset(jobs, pairs):
    result, end = [], None
    for i, j in sorted(pairs, key=lambda p: (jobs[p[0]].start, p[0], p[1])):
        if end is None or jobs[i].start >= end:
            result.append((i, j))
            end = jobs[j].end
    return result


def compare(jobs, pairs, model):
    ids = sha256()
    seen = set()
    swaps = {key: [] for key in POLICIES}
    available = Counter()
    for i, j in pairs:
        if i in seen or j in seen or i == j:
            raise ValueError("pair collision")
        seen.update((i, j))
        a, b = jobs[i], jobs[j]
        ids.update(f"{a.id},{b.id}\n".encode("ascii"))
        flags = decide(a.visible(), b.visible(), model)
        flags.update(history=False, oracle=b.run < a.run)
        for key, choice in flags.items():
            available[key] += choice is not None
            if choice:
                swaps[key].append((i, j))

    original = [j.start-j.submit for j in jobs]
    total = sum(original)
    results = {}
    for key, selected in swaps.items():
        waits = original.copy()
        help_s, hurt_s = [], []
        wins = losses = 0
        for i, j in selected:
            a, b = jobs[i], jobs[j]
            waits[i] = a.start+b.run-a.submit
            waits[j] = a.start-b.submit
            if waits[j] < 0 or waits[i]-original[i] != b.run or original[j]-waits[j] != a.run:
                raise ValueError("wait accounting failed")
            help_s.append(a.run)
            hurt_s.append(b.run)
            wins += a.run > b.run
            losses += a.run < b.run
        net = total-sum(waits)
        if net != sum(help_s)-sum(hurt_s):
            raise ValueError("total waiting mismatch")
        results[key] = dict(swaps=len(selected), available=available[key], unavailable=len(pairs)-available[key],
                            pair_wins=wins, pair_losses=losses, pair_ties=len(selected)-wins-losses,
                            saved_s=net, saved_ppm=round(1e6*net/total) if total else None,
                            mean_saved_s=round(net/len(jobs), 6), benefit_s=stats(help_s),
                            harm_s=stats(hurt_s), wait_s=stats(waits))
    if any(row["saved_s"] > results["oracle"]["saved_s"] for row in results.values()):
        raise ValueError("fixed-pair upper bound failed")
    return dict(pairs=dict(count=len(pairs), jobs=len(seen), unmatched=len(jobs)-len(seen),
                           certified=len(pairs), pair_sha256=ids.hexdigest()), policies=results)


def audit(path):
    path = Path(path)
    jobs, info = read_jobs(path)
    cut = len(jobs)//2
    cutoff = jobs[cut].submit
    excluded = set()
    estimates = path.with_suffix(".estimated.tsv")
    if estimates.exists() or path.stem == "hpc2n":
        info.update(estimates=estimates.name, estimates_sha256=digest(estimates))
        with estimates.open("r", encoding="utf-8-sig", newline="") as src:
            rows = csv.reader(src, delimiter="\t")
            if next(rows, None) != ["id"]:
                raise ValueError("estimated id header")
            for ident, in rows:
                if int(ident) in excluded:
                    raise ValueError("duplicate estimated id")
                excluded.add(int(ident))
    calibration = [j for j in jobs[:cut] if j.id not in excluded]
    test = [j for j in jobs[cut:] if j.id not in excluded]
    if len(calibration)+len(test)+len(excluded) != len(jobs) or not test:
        raise ValueError("estimated ID not found or empty test")
    model, train = calibrate(calibration, cutoff)
    split = dict(all=len(jobs), train=len(calibration), test=len(test), cutoff=cutoff,
                 excluded_train=cut-len(calibration), excluded_test=len(jobs)-cut-len(test),
                 eligible_resource=sum(j.pool is not None for j in test), **train)
    del calibration
    del jobs
    pairs, edges = match(test)
    report = compare(test, pairs, model)
    report["pairs"]["eligible_edges"] = edges
    serial = compare(test, serial_subset(test, pairs), model)
    return dict(trace=path.stem, source=info, code_sha256=digest(Path(__file__)), split=split,
                serial=serial, **report)


def overview(dest):
    lines = ["# 同宽、零间隙的历史顺序交换", "",
             "每件测试作业最多入一对。HPC 要求已知请求宽度等于分配宽度，GPU 要求同一已知虚拟集群。"
             "按已记录的运行时长计算，净节省为负表示总等待增加。配对需要事后日志，无法据此承诺线上收益。", "",
             "|轨迹|测试作业|配对数|规则|可判断|交换数|总等待减少秒|全测试节省 ppm|受损 P99 秒|受损最大秒|",
             "|---|---:|---:|---|---:|---:|---:|---:|---:|---:|"]
    labels = dict(history="历史", request="申请时长", predicted="历史中位数", guarded="四分位护栏", oracle="固定配对上界")
    for path in sorted(dest.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf8"))
        if "pairs" not in data:
            continue
        for key, label in labels.items():
            x = data["policies"][key]
            values = (data["trace"], data["split"]["test"], data["pairs"]["count"], label,
                      x["available"], x["swaps"], x["saved_s"], x["saved_ppm"],
                      x["harm_s"]["p99"], x["harm_s"]["max"])
            lines.append("|" + "|".join("—" if v is None else str(v) for v in values) + "|")
    lines.extend(["", "尾部统计只包含实际受损的作业。JSON 另存受益尾部、全测试等待分布和全局时间窗不相交的复算。"])
    (dest/"summary.md").write_text("\n".join(lines)+"\n", encoding="utf8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    output = args.out/(args.csv.stem + ".json")
    if output.exists():
        raise FileExistsError(output)
    result = audit(args.csv)
    with output.open("x", encoding="utf8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)
        f.write("\n")
    overview(args.out)
    print(result["trace"], result["split"], result["pairs"],
          {k: x["saved_s"] for k, x in result["policies"].items()})


if __name__ == "__main__":
    main()
