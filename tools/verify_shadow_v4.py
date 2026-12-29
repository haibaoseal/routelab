"""Recompute public SHADOW-04 aggregates and compare the self-contained report."""
import argparse
import base64
import hashlib
import itertools
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIT = "fit__baseline"
DYNAMIC = "guard_k2__init_med_ext_cond_p90"


def require(ok, label):
    if not ok:
        raise ValueError(label)


def change(value, reference):
    return 100 * (value - reference) / reference


def select_backfill(dev):
    """Only the development window participates in selection."""
    baseline = dev[FIT][0]
    eligible = [(wait, name) for name, (wait, overruns) in dev.items()
                if name != FIT and wait * 100 <= baseline * 98 and overruns <= 5]
    return min(eligible)[1] if eligible else FIT


def check_traces(traces):
    require(set(traces) == {"SDSC", "KTH", "HPC2N", "Earth", "Saturn", "Uranus", "Venus"}, "trace set")
    total_fit = total_dyn = total_selected = 0
    display = []
    for name, r in traces.items():
        dev = r["dev"]
        choice = select_backfill(dev)
        require(len(dev) == 9 and choice == r["selected"] and choice in (DYNAMIC, FIT), f"Dev gate: {name}")
        fit, dyn = r["oot_fit_s"], r["oot_dynamic_s"]
        selected = dyn if choice == DYNAMIC else fit
        total_fit += fit
        total_dyn += dyn
        total_selected += selected
        parts = r.get("breakdown_s", {})
        if parts:
            require(len(parts) == 3 and sum(parts.values()) == dyn - fit, f"wait decomposition: {name}")
        display.append(dict(label=name, gated=choice == DYNAMIC, fit=round(fit/3600, 2), fixed=round(dyn/3600, 2),
                            gate=round(selected/3600, 2), dev=change(dev[DYNAMIC][0], dev[FIT][0]),
                            oot=change(dyn, fit), delta=change(selected, fit),
                            missed=r["oot_selected_unstarted"], p99=r["oot_selected_p99_s"],
                            parts={k[:-2]+"_h": v/3600 for k, v in parts.items()} or None))
    totals = dict(aggregate_oot_wait_h=total_selected/3600,
                  aggregate_oot_fit_wait_h=total_fit/3600,
                  aggregate_oot_dyn_bf_only_wait_h=total_dyn/3600,
                  aggregate_oot_vs_fit_pct=change(total_selected, total_fit),
                  aggregate_oot_vs_dyn_bf_only_pct=change(total_selected, total_dyn))
    return display, totals


def select_gpu(rows):
    """Recompute all five selections without reading OOT metrics."""
    selected = {}
    for mode in ("fit", "gk2_dynbf"):
        limit = rows[mode+"_unlim_b10"]["dev_wait_s"]
        candidates = [r for r in rows.values() if r["mode"] == mode and r["floor"] > 0]
        near = [r for r in candidates if r["dev_wait_s"] * 100 <= limit * 103]
        best = min(near or candidates, key=lambda r: (r["dev_harm"], r["dev_wait_s"]))
        selected[mode+"_floor_champion"] = best["name"]
    for mode in ("joint_kai", "joint_unlim", "fit_unlim"):
        ref = rows[f"h2_{mode}_lifo_p300"]["dev_interrupted_gpu_h"]
        capped = [r for r in rows.values() if r["mode"] == mode and r["cap"] > 0
                  and r["victim"] == "tiresias_2dlas_cum"]
        feasible = [r for r in capped if r["dev_interrupted_gpu_h"] <= max(500, 5*ref)]
        best = min(feasible or capped, key=lambda r: (r["dev_harm"], r["dev_wait_s"], r["dev_interrupted_gpu_h"]))
        selected[mode] = best["name"]
    return selected


def check_gpu(data):
    jobs = data["jobs"]
    require(jobs["all"] == jobs["stable"] + jobs["drift"] == 265847 and jobs["dev"] == 280823, "job counts")
    columns = data["columns"]
    require(len(set(columns)) == len(columns), "duplicate field")
    rows = {}
    for values in data["grid"]:
        r = dict(zip(columns, values, strict=True))
        name = r["name"]
        require(name not in rows, "duplicate policy")
        for field in ("wait_s", "over_hour"):
            require(r["all_"+field] == r["stable_"+field] + r["drift_"+field], f"strata: {name}")
        require(0 <= r["all_over_hour"] <= r["all_delayed"] <= jobs["all"], f"harm: {name}")
        require(r["all_orphans"] == int(name == "h2_joint_unlim_ds0_lifo_ctrl"), f"recovery: {name}")
        rows[name] = r
    require(len(rows) == 175 and len(rows)*4*3 == data["adaptive"], "grid size")
    floors = {(r["mode"], r["bc"], r["lc"], r["floor"]) for r in rows.values() if r["name"].startswith("h1_")}
    require(floors == set(itertools.product(("fit", "k2", "easy_dynbf", "gk2_dynbf"),
                                            (25, 50, 100), (75, 100), (0, 8, 16, 32, 64))), "borrowing grid")
    require(len([k for k in rows if k.startswith("h2_")]) == 45, "reclaim grid")
    require(select_gpu(rows) == data["selected"], "Dev selection")
    return rows


def audit(data):
    require(data["schema"] == "RouteLab-public-shadow-4", "schema")
    traces, totals = check_traces(data["traces"])
    rows = check_gpu(data)
    matrix = data["matrix"]
    counts = {k: sum(r[k] for r in matrix.values()) for k in ("batches", "scenarios", "policy_checks", "files_compared")}
    require(counts == dict(batches=86, scenarios=904, policy_checks=964, files_compared=774), "matrix totals")
    require(data["safety"]["ds1_permanent_orphans"] == 0 and data["dev_audits"] == 343, "safety")
    scenarios = data["parity"]
    require(len(scenarios) == len({r["scenario"] for r in scenarios}) == 7 and
            all(r["exact_action_parity_vs_joint_gcc"] and r["gcc_clang_byte_identical"] for r in scenarios),
            "action parity")
    parity = {"scenarios": scenarios}
    for field, expected in (("jobs_verified", 130090), ("preemptions_verified", 996), ("extensions_verified", 23339)):
        parity["total_"+field] = sum(r[field] for r in scenarios)
        require(parity["total_"+field] == expected, field)
    for compiler in ("gcc", "clang"):
        times = data["latency"][compiler]
        require(len(times) == 4 and all(0 < v["p50_ns"] <= v["p95_ns"] <= v["p99_ns"]
                                        and v["samples"] == 20000 and v["batch"] == 8
                                        for v in times.values()), "microbenchmark")
    fit_wait = rows["fifo_baseline"]["all_wait_s"]
    payload = dict(traces=traces, totals=totals, columns=data["columns"], grid=data["grid"], fitWait=fit_wait,
                   jobs=data["jobs"], selected=data["selected"], latency=data["latency"], parity=parity,
                   checks=dict(batches_all_invariants_passed=counts["batches"], batches_total=counts["batches"],
                               unique_cluster_policy_scenarios=counts["scenarios"], batch_policy_checks_total=counts["policy_checks"],
                               live_gcc_clang_files_verified=counts["files_compared"]),
                   safety=data["safety"], adaptive=data["adaptive"])
    borrow, limited = rows["fit_unlim_b10"], rows["h1_fit_bc50_lc100_fl0"]
    result = dict(**counts, replayed_job_instances=parity["total_jobs_verified"],
                  gate_vs_always_dynamic_pct=round(totals["aggregate_oot_vs_dyn_bf_only_pct"], 2),
                  gate_vs_fit_pct=round(totals["aggregate_oot_vs_fit_pct"], 2),
                  borrow_vs_fit_pct=round(change(borrow["all_wait_s"], fit_wait), 2),
                  delayed=borrow["all_delayed"], over_hour=[borrow["all_over_hour"], limited["all_over_hour"]],
                  stable_over_hour=[borrow["stable_over_hour"], limited["stable_over_hour"]])
    return result, payload


def render(template, payload):
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    html = template.replace("%%DATA%%", data.replace("<", r"\u003c"))
    for tag in ("style", "script"):
        block, = re.findall(f"<{tag}>(.*?)</{tag}>", html, re.S)
        token = base64.b64encode(hashlib.sha256(block.encode()).digest()).decode("ascii")
        html = html.replace(f"%%{tag.upper()}_HASH%%", token)
    require("default-src 'none'" in html and "unsafe-inline" not in html and
            not re.search(r"https?://|<script[^>]*\bsrc=|@import", html, re.I), "offline policy")
    return html.encode("utf8")


def verify(root=ROOT, *, build=False):
    data = json.loads((root / "results/shadow_v4.json").read_bytes())
    policy = (root / "policy/routelab_shadow_policy.hpp").read_bytes()
    require(hashlib.sha256(policy).hexdigest() == data["header_sha256"], "header differs from measured version")
    result, payload = audit(data)
    page = root / "RouteLab-Shadow-v4.html"
    expected = render((root / "tools/shadow_v4.template.html").read_text("utf8"), payload)
    if build:
        page.write_bytes(expected)
    require(page.read_bytes() == expected, "report drift")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", action="store_true", help="rebuild the standalone HTML before comparing")
    print(json.dumps(verify(build=parser.parse_args().build), indent=2))
