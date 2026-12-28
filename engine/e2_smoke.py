"""Offline, bounded H7 wiring check. No model client, blind split or external I/O."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import platform
import os
from time import perf_counter_ns

from engine.execution_router import ExecutionRouter
from engine.falsifier import (Pair, Plan, SequentialTest, Tour, block, lock_direction)
from engine.ftlc_runner import FTLC_DEFAULT_PATH, FTLC_EXPECTED_SHA256, file_sha256
from engine.llm_adapter import (ARMS, SCHEMA, Budget, Gateway, Journal, MockReplayAdapter,
                                ReplayError, digest, encode, parse_ast)
from engine.obfuscated_routing import (ALIASES, ANON, LAMBDA_PERCENT, SPLITS, WEIGHT, Instance, verify)
from prototypes.cf_popper_v03_d2 import ast_dsl as dsl

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Config:
    rounds: int = 4
    n: int = 10
    steps: int = 6
    per_geometry: int = 2
    stream: str = "pilot"
    probe: str = "local"

    def __post_init__(self):
        for x, lo, hi in ((self.rounds, 1, 8), (self.n, 8, 11), (self.steps, 1, 16), (self.per_geometry, 1, 4)):
            if type(x) is not int or not lo <= x <= hi:
                raise ValueError("outside smoke-test bounds")
        if type(self.stream) is not str or not self.stream:
            raise ValueError("missing paired search stream")

        if self.probe not in ("local", "nn"):
            raise ValueError("unrecognized diagnostic tour")

    @property
    def offset(self):
        # Distinct fixed debug panels, including for validation. No adaptive filtering.
        return 100 if self.probe == "nn" else 0

    def panel(self, split):
        return list(SPLITS[split][self.offset:self.offset+2*self.per_geometry])

    def fresh(self, step):
        return tuple(i+self.offset for i in block(step, self.per_geometry))

    def spec(self):
        files = ("engine/obfuscated_routing.py", "engine/falsifier.py", "engine/llm_adapter.py",
                 "engine/execution_router.py", "engine/ftlc_runner.py", "engine/e2_smoke.py",
                 "prototypes/cf_popper_v03_d2/ast_dsl.py", "prototypes/cf_popper_v03_e3/cpp_templates.py",
                 "prototypes/cf_popper_v03_e3/corpus.py", "lab.py")
        if file_sha256(FTLC_DEFAULT_PATH) != FTLC_EXPECTED_SHA256:
            raise RuntimeError("wrong FTLC")
        return {"version": 2, "offline": True, "python": platform.python_version(),
                "ftlc": {"version": "0.4.26", "sha256": FTLC_EXPECTED_SHA256}, "cpu": (2 if 2 in os.sched_getaffinity(0) else min(os.sched_getaffinity(0))),
                "protocol": "equal proposals and steps; validation after freeze; no inference",
                "options": {**asdict(self), "stream": digest(self.stream)},
                "arms": ARMS, "feature_order": ALIASES, "turn": WEIGHT, "lambda_pct": LAMBDA_PERCENT,
                "source": {p: file_sha256(ROOT/p) for p in files},
                "discover": self.panel("train_discover"),
                "falsify": [self.fresh(i) for i in range(self.rounds)],
                "validation": self.panel("validation")}


def _cached(log, key, make):
    if key not in log.records:
        start = perf_counter_ns()
        data = make()
        log.commit(key, dict(data, duration_ns=perf_counter_ns()-start))
    return log.records[key]


def _instance(log, config, split, sid):
    p = Instance(split, sid, n=config.n)

    def baseline():
        info = {"split": split, "seed": sid, "points": p.points, "geometry": p.geometry,
                "initial": p.initial, "initial_cost": p.initial_cost, "lambda": p.lam,
                "gls": asdict(p.solve(steps=config.steps)), "ils": asdict(p.solve("ils", steps=config.steps))}
        if split != "validation":
            info["probe_tour"] = p.diagnostic_tour(config.probe)
            info["opt"], info["regrets"] = p.regrets(config.probe)
        return info

    meta = _cached(log, f"map/{sid}", baseline)
    if meta["split"] != split or digest(meta["points"]) != digest(p.points):
        raise ReplayError("map mismatch")
    for key in ("gls", "ils"):
        verify(p.points, meta[key]["tour"], meta[key]["cost"])
    return p, meta


def _tour(case, column):
    p, meta = case
    return Tour(p.seed, tuple(r[column] for r in p.features(meta["probe_tour"])), tuple(meta["regrets"]))


def _ppm(base, cost):
    return (base - cost) * 1_000_000 // base


def _measure(cases, scorer, steps, *, discovery=False):
    rows, adjustment, signals = [], [], {name: [] for name in ALIASES}
    for p, meta in cases:
        if discovery != (p.split == "train_discover"):
            raise ValueError("wrong measurement split")
        result = p.solve(steps=steps, scorer=scorer)
        rows.append(dict(asdict(result), seed=p.seed))
        adjustment.append(_ppm(meta["gls"]["cost"], result.cost))
        if discovery:
            # Plain feature drift. No forced-edge labels, AUC or intervention in this channel.
            before = list(zip(*p.features(p.initial)))
            after = list(zip(*p.features(result.tour)))
            for k, alias in enumerate(ALIASES):
                signals[alias].append(1000*(sum(after[k])-sum(before[k])) // max(1, sum(before[k])))
    summary = {"rows": rows, "score": sum(adjustment)//len(rows), "audit": scorer.audit,
               "checked_scores": sum(p.n*steps for p, _ in cases)}
    if discovery:
        summary["telemetry"] = {k: sum(v)//len(v) for k, v in signals.items()}
    return summary


def _winner(pool):
    return max((p for p in pool if not p["blocked"]), key=lambda p: p["score"], default=None)


def _prompt(arm, step, pool, stream):
    best, feedback = _winner(pool), {}
    if arm != "Random_AST" and best:
        feedback = {"parent": best["tree"], "score": best["score"]}
        if arm == "Verbal_Reflection":
            feedback["reflection"] = ("diversify the expression after a tie or loss" if pool[-1]["score"] <= 0
                                      else "refine a feature that lowered cost")
        if arm in ("Telemetry_NoFalsif", "BR_CF_Falsified"):
            feedback["last"] = pool[-1]["tree"]
            feedback["telemetry"] = pool[-1]["telemetry"]
    if arm == "BR_CF_Falsified" and pool:
        feedback["test"] = pool[-1]["test"]
        feedback["exclude_exact"] = [x["tree"] for x in pool if x["blocked"]]
    return encode({"schema": SCHEMA, "step": step, "stream": digest(stream)[:12], "feedback": feedback})


def _surgery(p, scorer, column, steps):
    def masked(rows):
        return scorer([r[:column]+(0,)+r[column+1:] for r in rows])
    return {"audit": scorer.audit, "checked_scores": 2*p.n*steps,
            "full": asdict(p.solve(scorer=scorer, steps=steps)),
            "ablated": asdict(p.solve(scorer=masked, steps=steps))}


def _candidate(router, reply):
    return router.scorer(parse_ast(encode(reply["tree"])))


def _training_round(log, router, gateway, config, step, pools, discovery):
    planned = {}
    for index, arm in enumerate(ARMS):
        reply = gateway.request(arm, step, _prompt(arm, step, pools[arm], config.stream))
        if reply["status"] != "ok":
            continue  # rejected / duplicate proposals consume the slot, never replaced
        ast = parse_ast(encode(reply["tree"]))
        used = {ANON[x] for x in dsl.used_vars(ast)}
        # A constant rule has a pre-specified dummy intervention with identically zero effect.
        col = next((i for i, name in enumerate(ALIASES) if name in used), 0)
        _cached(log, f"train/{step}/{arm}",
                lambda: _measure(discovery, _candidate(router, reply), config.steps, discovery=True))
        plan = lock_direction([_tour(case, col) for case in discovery],
                              slot=step*len(ARMS)+index+1, rule=reply["rule"], feature=ALIASES[col],
                              seeds=config.fresh(step), context=digest(log.records["config"]))
        planned[arm] = asdict(plan)
    # Synchronous barrier: all proposals and directions precede access to this block.
    frozen = log.commit(f"lock/{step}", planned)
    held = [_instance(log, config, "train_falsify", sid) for sid in config.fresh(step)]
    for arm, item in frozen.items():
        plan = Plan(**dict(item, seeds=tuple(item["seeds"])))
        reply = log.records[f"response/{arm}/{step}"]
        fit = log.records[f"train/{step}/{arm}"]
        col = ALIASES.index(plan.feature)
        test = SequentialTest(plan)
        for case in held:
            p, _ = case
            pair = _cached(log, f"pair/{step}/{arm}/{p.seed}",
                           lambda: _surgery(p, _candidate(router, reply), col, config.steps))
            for key in ("full", "ablated"):
                verify(p.points, pair[key]["tour"], pair[key]["cost"])
            test.observe(Pair(_tour(case, col), pair["full"]["cost"], pair["ablated"]["cost"]))
        report = log.commit(f"test/{step}/{arm}", test.report())
        pools[arm].append({
            "tree": reply["tree"], "rule": reply["rule"], "score": fit["score"],
            "telemetry": fit["telemetry"], "blocked": bool(report["blacklist"]) and arm == "BR_CF_Falsified",
            "test": {"feature": plan.feature, "rank": report["univariate"],
                     "sign": plan.sign, "surgery": report["surgery"]}})
    log.commit(f"round/{step}", {a: (b["rule"] if (b := _winner(pools[a])) else None) for a in ARMS})


def _finish(log, router, gateway, config, pools):
    selected = {arm: _winner(pool) for arm, pool in pools.items()}
    log.commit("freeze", {arm: None if not b else {"rule": b["rule"], "tree": b["tree"]}
                          for arm, b in selected.items()})
    cases = [_instance(log, config, "validation", sid) for sid in log.records["config"]["validation"]]
    per_arm = {}
    for arm, best in selected.items():
        valid = None
        if best:
            valid = _cached(log, "validation/"+arm,
                            lambda: _measure(cases, _candidate(router, best), config.steps))
            for row, (p, _) in zip(valid["rows"], cases, strict=True):
                verify(p.points, row["tour"], row["cost"])
        stats = gateway.usage(arm)
        costs = [r["cost"] for r in valid["rows"]] if valid else None
        per_arm[arm] = {
            **stats, "usd": str(stats["usd"]), "accepted": len(pools[arm]),
            "statuses": [log.records[f"response/{arm}/{i}"]["status"] for i in range(config.rounds)],
            "timed_work_ns": sum(v.get("duration_ns", 0) for k, v in log.records.items() if arm in k.split("/")),
            "validation": costs, "mean_gain_vs_gls_ppm": valid["score"] if valid else None,
            "selected": best["rule"] if best else None}
    tests = [v for k, v in log.records.items() if k.startswith("test/")]
    maps = [v for k, v in log.records.items() if k.startswith("map/")]
    jobs = [v for k, v in log.records.items() if k.startswith(("train/", "pair/", "validation/"))]
    if not all(v["audit"]["facts_passed"] and v["audit"]["checked_candidates"] == 1 for v in jobs):
        raise ReplayError("missing candidate facts")
    summary = {"purpose": "offline wiring smoke only",
               "audited_sources": len({v["audit"]["source_sha256"] for v in jobs}),
               "verified_feature_scores": sum(v["checked_scores"] for v in jobs), "api_calls": 0, "usd": str(gateway.usage()["usd"]),
               "mock_calls": gateway.usage()["calls"], "mock_tokens": gateway.usage()["tokens"],
               "arms": per_arm, "validation_baselines": {k: [m[k]["cost"] for _, m in cases]
                                                          for k in ("gls", "ils")},
               "maps": len(maps), "exact_training_maps": sum("opt" in m for m in maps),
               "paired_trials": sum(k.startswith("pair/") for k in log.records),
               "tests": len(tests), "surgical_flags_all_arms": sum(bool(t["blacklist"]) for t in tests),
               "univariate_null": sum(t["univariate"] == "Univariate_Null" for t in tests),
               "diagnostic_tour": config.probe,
               "initial_exact": sum(m["initial_cost"] == m.get("opt") for m in maps),
               "informative_maps": sum(0 in m.get("regrets", ()) and any(m["regrets"]) for m in maps),
               "full_vs_ablated_cost": {
                   name: sum((v["full"]["cost"] > v["ablated"]["cost"]) -
                             (v["full"]["cost"] < v["ablated"]["cost"]) == sign
                             for k, v in log.records.items() if k.startswith("pair/"))
                   for sign, name in ((-1, "better"), (0, "tie"), (1, "worse"))},
               "config_hash": digest(log.records["config"])}
    return log.commit("summary", summary)


def run_smoke(out, config=Config(), *, adapter=None, stop_after=None):
    """One zero-USD offline protocol. Resume by passing the same output and config."""
    out = Path(out).resolve()
    if not (out.is_relative_to(ROOT/"runs") or out.is_relative_to("/dev/shm")):
        raise ValueError("use a new run directory under runs/ or ephemeral test space")
    path = out/"history.jsonl"
    if out.exists() and (not path.is_file() and any(out.iterdir())):
        raise ValueError("refusing an unrelated directory")
    if path.is_symlink() or (out/"summary.json").is_symlink():
        raise ValueError("symlink output not allowed")
    if adapter is None:
        adapter = MockReplayAdapter()
    if type(adapter) is not MockReplayAdapter:
        raise TypeError("offline mock only")
    if stop_after is not None and (type(stop_after) is not int or not 0 <= stop_after <= config.rounds):
        raise ValueError("invalid checkpoint")
    limit = config.rounds
    budget = Budget(limit, 8192*limit, 0)
    total = Budget(limit*len(ARMS), 8192*limit*len(ARMS), 0)
    with Journal(path, config.spec()) as log:
        gateway = Gateway(log, adapter, budget, total)
        with ExecutionRouter() as router:
            pools = {a: [] for a in ARMS}
            discovery = [_instance(log, config, "train_discover", s) for s in log.records["config"]["discover"]]
            for step in range(config.rounds):
                if step == stop_after:
                    return {"checkpoint": step, "mock_calls": gateway.usage()["calls"]}
                _training_round(log, router, gateway, config, step, pools, discovery)
            if stop_after == config.rounds:
                return {"checkpoint": stop_after, "mock_calls": gateway.usage()["calls"]}
            summary = _finish(log, router, gateway, config, pools)
        result = out/"summary.json"
        if result.exists():
            if encode(json.loads(result.read_text())) != encode(summary):
                raise ReplayError("mismatched summary")
        else:
            with result.open("x", encoding="utf8") as handle:
                json.dump(summary, handle, sort_keys=True, indent=2)
                handle.write("\n")
        return summary


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", required=True, type=Path)
    cli.add_argument("--stop-after", type=int)
    cli.add_argument("--probe", choices=("nn", "local"), default="local")
    args = cli.parse_args()
    print(json.dumps(run_smoke(args.out, Config(probe=args.probe), stop_after=args.stop_after), indent=2))
