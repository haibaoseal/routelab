"""Check the published aggregate tables and recompute decision-relevant numbers offline."""
import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLUSTERS = {"Earth", "Saturn", "Uranus", "Venus"}
HPC = {"KTH", "SDSC", "HPC2N"}


def require(ok, label):
    if not ok:
        raise ValueError(label)


def audit(data, csv_rows):
    require(data["schema"] == "RouteLab-public-shadow-1", "unknown schema")
    primary, stable = data["primary"], data["stable"]
    require(set(primary) == set(data["exchange"]) == CLUSTERS | HPC, "primary cohort")
    require(set(stable) == CLUSTERS and set(data["walltime"]) == HPC, "secondary cohorts")
    require(data["budgets"] == [0, 1, 2, 5, 10, 20], "budget grid")
    for name, group in primary.items():
        p = group["policies"]
        for pair, v in group["contrasts"].items():
            a, b = pair.split("_vs_")
            require(p[b]["total_s"] - p[a]["total_s"] == v["saved_s"], "primary delta")
            require(sum(v[k] for k in ("better", "same", "worse")) == group["n"], "paired jobs")
        if name in stable:
            require(group["n"] >= stable[name]["n"], "cohort mismatch")
    # Check every CSV cell against the JSON, including per-job harm aggregates.
    pending = {(name, rule, budget) for name in CLUSTERS
               for rule in ("fit", "sjf", "k2") for budget in data["budgets"]}
    for row in csv_rows:
        name, rule, budget = row["dataset"], row["rule"], int(row["budget_pct"])
        key = (name, rule, budget)
        require(key in pending, "duplicate or unknown scenario")
        pending.remove(key)
        g = stable[name]
        v = g["policies"][f"{rule}_{budget}"]
        expected = dict(jobs=g["n"], vcs=g["vc"], gpu=g["capacity"], wait_s=v["total_s"],
                        saved_s_vs_fit0=v["saved_s"], vcs_worse=v["pools_worse"])
        for field in ("not_started", "p99_s", "better", "worse", "harmed_over_1h",
                      "max_harm_s", "debt_gpu_s"):
            expected[field] = v[field]
        require(set(row) == set(expected) | {"dataset", "rule", "budget_pct"}, "CSV columns")
        for field, value in expected.items():
            require(row[field] == (str(value) if value is not None else ""), f"{key} {field}")
        require(v["better"] + v["worse"] + v["same"] == g["n"], "stable paired jobs")
        require(v["harmed_over_1h"] <= v["worse"], "harm count")
        require(g["policies"]["fit_0"]["total_s"] - v["total_s"] == v["saved_s"], "borrow delta")
    require(not pending, "missing rows")
    groups = list(primary.values())

    def total(rule, subset=groups, metric="total_s"):
        return sum(g["policies"][rule][metric] for g in subset)

    fixed = list(stable.values())
    return dict(normalized=sum(g["rows"] for g in groups), evaluated=sum(g["n"] for g in groups),
                wins=sum(g["policies"]["k2"]["total_s"] < g["policies"]["fit"]["total_s"] for g in groups),
                k2_wait_change_pct=round(100 * (total("k2") / total("fit") - 1), 2),
                quota_conflicts=sum(g["never_fits"] for g in groups),
                pairs=sum(g["pairs"] for g in data["exchange"].values()),
                selected_vcs=sum(g["vc"] for g in fixed), selected_jobs=sum(g["n"] for g in fixed),
                fit_borrow5_change_pct=round(100 * (total("fit_5", fixed) / total("fit_0", fixed) - 1), 2),
                delayed=total("fit_5", fixed, "worse"),
                delayed_over_1h=total("fit_5", fixed, "harmed_over_1h"),
                k2_minus_sjf_job_hours_at_5pct=round((total("k2_5", fixed)-total("sjf_5", fixed))/3600, 1))


def verify(root=ROOT):
    data = json.loads((root / "results/summary.json").read_bytes())
    with (root / "results/stable.csv").open(encoding="utf-8-sig", newline="") as f:
        result = audit(data, csv.DictReader(f))
    template = (root / "tools/shadow_view.html").read_text(encoding="utf8")
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
    require(template.count("%%DATA%%") == 1 and template.replace("%%DATA%%", payload) ==
            (root / "RouteLab-Shadow.html").read_text(encoding="utf8"), "HTML drift")
    return result


if __name__ == "__main__":
    print(json.dumps(verify(), indent=2))
