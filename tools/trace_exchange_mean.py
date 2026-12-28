"""Post-hoc mean-duration exploration on the frozen zero-gap exchange pairs.

This analysis follows inspection of the median results. It reuses every
previous input, split, eligibility filter, fallback level and pairing.
"""
import argparse
from collections import defaultdict
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
from typing import NamedTuple

if __package__:
    from . import trace_exchange as ex
else:
    import trace_exchange as ex


class Moment(NamedTuple):
    n: int
    mean: Fraction
    variance_of_mean: Fraction


def moments(n, total, squares):
    """Sample variance with denominator n-1, divided by n."""
    if n < 2 or n*squares < total*total:
        raise ValueError("invalid moments")
    return Moment(n, Fraction(total, n), Fraction(n*squares-total*total, n*n*(n-1)))


def fit(calibration, cutoff):
    samples = defaultdict(lambda: [0, 0, 0])
    completed = used = 0
    latest = None
    for job in calibration:
        if job.end >= cutoff:
            continue
        completed += 1
        if job.pool is None:
            continue
        used += 1
        latest = job.end if latest is None else max(latest, job.end)
        for key in ex.contexts(job.visible()):
            acc = samples[key]
            acc[0] += 1
            acc[1] += job.run
            acc[2] += job.run*job.run
    model = {key: moments(*values) for key, values in samples.items() if values[0] >= ex.SUPPORT}
    return model, dict(completed=completed, used=used, latest_end=latest, support=ex.SUPPORT, cells=len(model))


def decide(a: ex.Visible, b: ex.Visible, model):
    x, y = ex.estimate(model, a), ex.estimate(model, b)
    if x is None or y is None:
        return None, None
    gap = x.mean - y.mean
    # Exact strict inequality, including when the estimated variance is zero.
    guard = gap > 0 and gap*gap > 4*(x.variance_of_mean + y.variance_of_mean)
    return gap > 0, guard


def score(test, selected, available, count):
    waits = [j.start-j.submit for j in test]
    baseline = sum(waits)
    saved, added = [], []
    for i, j in selected:
        a, b = test[i], test[j]
        waits[i] = a.start+b.run-a.submit
        waits[j] = a.start-b.submit
        saved.append(a.run)
        added.append(b.run)
    net = baseline-sum(waits)
    if min(waits) < 0 or sum(saved)-sum(added) != net:
        raise ValueError("wait accounting")
    wins = sum(x > y for x, y in zip(saved, added))
    losses = sum(x < y for x, y in zip(saved, added))
    return dict(swaps=len(selected), available=available, unavailable=count-available,
                pair_wins=wins, pair_losses=losses, pair_ties=len(selected)-wins-losses,
                saved_s=net, saved_ppm=round(1e6*net/baseline) if baseline else None,
                mean_saved_s=round(net/len(test), 6), benefit_s=ex.stats(saved),
                harm_s=ex.stats(added), wait_s=ex.stats(waits))


def frozen_compare(test, pairs, model, previous):
    signature = sha256()
    plain, guarded = [], []
    available = 0
    for i, j in pairs:
        a, b = test[i], test[j]
        signature.update(f"{a.id},{b.id}\n".encode("ascii"))
        swap, safe = decide(a.visible(), b.visible(), model)
        available += swap is not None
        if swap:
            plain.append((i, j))
        if safe:
            guarded.append((i, j))
    if (signature.hexdigest() != previous["pairs"]["pair_sha256"]
            or len(pairs) != previous["pairs"]["count"]
            or available != previous["policies"]["predicted"]["available"]):
        raise ValueError("pairing or support changed")
    data = {k: score(test, s, available, len(pairs)) for k, s in (("mean", plain), ("mean_guarded", guarded))}
    for row in data.values():
        if (row["saved_s"] > previous["policies"]["oracle"]["saved_s"]
                or row["wait_s"]["sum"] + row["saved_s"] != previous["policies"]["history"]["wait_s"]["sum"]):
            raise ValueError("original wait or oracle bound mismatch")
    return dict(pairs=previous["pairs"], policies=data)


def audit(path, original):
    path, original = Path(path), Path(original)
    previous = json.loads(original.read_text(encoding="utf8"))
    if previous["trace"] != path.stem or previous["code_sha256"] != ex.digest(Path(ex.__file__)):
        raise ValueError("different original code or trace")
    jobs, info = ex.read_jobs(path)
    cut = len(jobs)//2
    cutoff = jobs[cut].submit
    estimates = path.with_suffix(".estimated.tsv")
    excluded = set()
    if estimates.is_file():
        info.update(estimates=estimates.name, estimates_sha256=ex.digest(estimates))
        excluded = set(map(int, estimates.read_text(encoding="utf-8-sig").splitlines()[1:]))
    if info != previous["source"]:
        raise ValueError("different source data")
    calibration = [j for j in jobs[:cut] if j.id not in excluded]
    test = [j for j in jobs[cut:] if j.id not in excluded]
    model, train = fit(calibration, cutoff)
    split = dict(all=len(jobs), train=len(calibration), test=len(test), cutoff=cutoff,
                 excluded_train=cut-len(calibration), excluded_test=len(jobs)-cut-len(test),
                 eligible_resource=sum(j.pool is not None for j in test), **train)
    if split != previous["split"]:
        raise ValueError("different calibration cohort")
    del jobs, calibration
    pairs, edges = ex.match(test)
    if edges != previous["pairs"]["eligible_edges"]:
        raise ValueError("different eligibility")
    main = frozen_compare(test, pairs, model, previous)
    serial = frozen_compare(test, ex.serial_subset(test, pairs), model, previous["serial"])
    return dict(trace=path.stem, post_hoc=True, original_sha256=ex.digest(original),
                code_sha256=ex.digest(Path(__file__)), split=split, serial=serial, **main)


def overview(dest):
    lines = ["# 均值对照，事后探索", "",
             "已查看中位数结果。重新核对输入、分组回退、可判断数及配对摘要。"
             "护栏要求预测时长差为正且严格超过两倍合并标准误。该门槛仅作启发式筛选。", "",
             "|轨迹|测试作业|配对数|方法|交换数|受益总秒|受损总秒|净节省秒|最长受损秒|",
             "|---|---:|---:|---|---:|---:|---:|---:|---:|"]
    sums = defaultdict(lambda: [0]*7)
    labels = {"mean": "历史均值", "mean_guarded": "均值护栏"}
    for path in sorted(dest.glob("*.json")):
        d = json.loads(path.read_text(encoding="utf8"))
        if not d.get("post_hoc"):
            continue
        for k, label in labels.items():
            row = d["policies"][k]
            nums = [d["split"]["test"], d["pairs"]["count"], row["swaps"], row["benefit_s"]["sum"],
                    row["harm_s"]["sum"], row["saved_s"], row["harm_s"]["max"]]
            for i, value in enumerate(nums[:-1]):
                sums[k][i] += value
            sums[k][-1] = max(sums[k][-1], nums[-1] or 0)
            fields = [d["trace"], *nums[:2], label, *nums[2:]]
            lines.append("|" + "|".join("—" if v is None else str(v) for v in fields) + "|")
    for k, nums in sums.items():
        fields = ["合计", *nums[:2], labels[k], *nums[2:]]
        lines.append("|" + "|".join(map(str, fields)) + "|")
    (dest/"summary.md").write_text("\n".join(lines)+"\n", encoding="utf8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--original", type=Path, help="original exchange JSON directory")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    name = args.csv.stem+".json"
    target = args.out/name
    if target.exists():
        raise FileExistsError(target)
    source = (args.original or args.out.parent/"exchange")/name
    result = audit(args.csv, source)
    with target.open("x", encoding="utf8") as out:
        json.dump(result, out, ensure_ascii=False, indent=2)
        out.write("\n")
    overview(args.out)
    print(result["trace"], {key: (r["swaps"], r["saved_s"], r["harm_s"]["max"])
                             for key, r in result["policies"].items()})


if __name__ == "__main__":
    main()
