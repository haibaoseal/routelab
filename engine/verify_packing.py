"""Recompute development scores and the three fixed gates from a completed five-arm run."""
import gzip
import hashlib
import json
from math import comb, isclose
from statistics import fmean

from engine import h11_trial as trial


def compare(scores, arm):
    diffs = [a-b for a, b in zip(scores["Pair_high"], scores[arm], strict=True)]
    wins = sum(x > 0 for x in diffs)
    n = len(diffs)
    # Predefined strict-win test: ties are non-wins.
    p = sum(comb(n, i) for i in range(wins, n+1)) / 2**n
    return dict(n_streams=n, wins=wins, ties=diffs.count(0), losses=sum(x < 0 for x in diffs),
                mean_diff_ppm=round(fmean(diffs), 2), p=p)


def verify():
    trial.check_plan()
    folder = trial.TRIAL
    frozen = trial.seal()
    if trial.sha(frozen) != trial.read(folder / "seal.json") or frozen != trial.read(folder / "frozen.json"):
        raise ValueError("search seal changed")
    by_arm = {a: [] for a in trial.ARMS}
    by_o4 = {a: [] for a in trial.ARMS}
    digests = trial.read(folder / "evaluation.json")
    if len(digests) != trial.STREAMS:
        raise ValueError("incomplete evaluation")
    for i, digest in enumerate(digests):
        raw = (folder / f"e{i:03d}.json.gz").read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("evaluation digest changed")
        row = json.loads(gzip.decompress(raw))
        if row["stream"] != i or len(row["bf"]) != 128:
            raise ValueError("wrong evaluation block")
        for arm, bins in zip(trial.ARMS, row["scores"], strict=True):
            by_arm[arm].append(trial.costs(bins, row["bf"]))
            by_o4[arm].append(trial.costs(bins, row["o4"]))
    reference = trial.read(trial.ROOT / "results/experiments.json")["packing_dev"]
    for arm in trial.ARMS:
        for label, values in (("mean_g_bf_ppm", by_arm), ("mean_g_o4_ppm", by_o4)):
            if round(fmean(values[arm]), 2) != reference["arms"][arm][label]:
                raise ValueError(f"score drift for {arm} vs {label}")
    rows = {"Pair_high_minus_" + a: compare(by_arm, a) for a in ("BR_single", "Pair_uniform", "Telemetry")}
    high = 0
    for rank, (name, result) in enumerate(sorted(rows.items(), key=lambda pair: pair[1]["p"])):
        high = min(1.0, max(high, (len(rows)-rank)*result.pop("p")))
        expected = reference["contrasts"][name]
        if not isclose(expected["holm_p_one_sided"], high, abs_tol=1e-12):
            raise ValueError(f"Holm p drift for {name}")
        result["passes_both_gates"] = high <= .05 and result["mean_diff_ppm"] > 500
        if any(expected[k] != v for k, v in result.items()):
            raise ValueError(f"contrast drift for {name}")
        result["holm_p_one_sided"] = high
    return rows


if __name__ == "__main__":
    print(json.dumps(verify(), indent=2))
