"""Bounded, ordered guards for online weighted tardiness. Pure Python, no network."""
from dataclasses import dataclass
from hashlib import sha256
from itertools import product
from pathlib import Path
from typing import NamedTuple
import json
import os
import random
import tempfile

KMAX = 6
CORES = (0, 1, 2, 4)
NS = "RouteLab-GuardLifecycle-public-dev-v1"


@dataclass(frozen=True)
class Model:
    core: int = 2
    guards: tuple = ()
    locked: bool = False

    def __post_init__(self):
        if type(self.core) is not int or self.core not in CORES or type(self.locked) is not bool:
            raise ValueError("bad core or lock")
        if type(self.guards) is not tuple or len(self.guards) > KMAX:
            raise ValueError("guard capacity exceeded")
        used = set()
        for row in self.guards:
            if type(row) is not tuple or len(row) != 3 or any(type(x) is not int for x in row):
                raise ValueError("bad guard")
            g, side, k = row
            if g not in range(6) or side not in (0, 1) or k not in CORES or k == self.core or (g, side) in used:
                raise ValueError("invalid or shadowed guard")
            used.add((g, side))
        if len(self.guards) == KMAX:
            object.__setattr__(self, "locked", True)

    def as_dict(self):
        return dict(core=self.core, guards=[list(r) for r in self.guards], locked=self.locked)

    def append(self, rule):
        if self.locked:
            raise ValueError("locked for consolidation")
        return Model(self.core, self.guards + (tuple(rule),))


class Run(NamedTuple):
    cost: int
    order: tuple
    hits: int
    choices: int


def features(ready, jobs, t):
    n = len(ready)
    behind = soon = mass = late_mass = high = 0
    for j in ready:
        _, p, d, w = jobs[j]
        gap = d - t - p
        behind += gap <= 0
        soon += gap <= p
        mass += w
        late_mass += w if gap <= 0 else 0
        high = max(high, w)
    return n >= 8, behind > 0, 4*behind >= n, 2*soon >= n, high*n >= 2*mass, 3*late_mass >= mass


def schedule(jobs, model):
    """First matching guard wins. Count a hit even if the chosen job stays unchanged."""
    if not jobs or any(len(x) != 4 or any(type(v) is not int for v in x)
                       or x[0] < 0 or x[1] < 1 or x[2] < 0 or x[3] < 1 for x in jobs):
        raise ValueError("invalid jobs")
    left = list(range(len(jobs)))
    t = cost = hits = choices = 0
    order = []
    while left:
        t = max(t, min(jobs[j][0] for j in left))
        ready = [j for j in left if jobs[j][0] <= t]
        k = model.core
        if len(ready) > 1:
            choices += 1
            if model.guards:
                flags = features(ready, jobs, t)
                for g, side, alt in model.guards:
                    if flags[g] == side:
                        k = alt
                        hits += 1
                        break
        pick = None
        for j in ready:
            _, p, d, w = jobs[j]
            den = p + k*max(0, d-t-p)
            if pick is not None:
                delta = w*old_den - old_w*den or w*old_p - old_w*p
                if delta < 0 or (delta == 0 and (d, j) >= (old_d, pick)):
                    continue
            pick, old_p, old_w, old_d, old_den = j, p, w, d, den
        t += old_p
        cost += old_w*max(0, t-old_d)
        order.append(pick)
        left.remove(pick)
    return Run(cost, tuple(order), hits, choices)


def observe(model, hits, choices):
    if type(hits) is not int or type(choices) is not int or not 0 <= hits <= choices:
        raise ValueError("invalid trigger counts")
    if hits*20 > 3*choices:
        return Model(model.core, model.guards, True)
    return model


def _batch(model, panel):
    runs = [schedule(jobs, model) for jobs in panel]
    return dict(cost=[r.cost for r in runs], hits=sum(r.hits for r in runs),
                choices=sum(r.choices for r in runs))


def _gate(old, new, panel, protected):
    before = _batch(old, panel)
    after = _batch(new, panel)
    gain = [a-b for a, b in zip(before["cost"], after["cost"], strict=True)]
    prior = [schedule(j, old).cost - schedule(j, new).cost for j in protected]
    return dict(before=before, after=after, improved=sum(x > 0 for x in gain),
                replay_total=len(prior), replay_worse=sum(x < 0 for x in prior),
                worse=sum(x < 0 for x in gain), total=len(gain),
                accepted=min(gain + prior) >= 0 and max(gain) > 0)


def _monitored(model, batch):
    return observe(model, batch["hits"], batch["choices"])


def advance(model, fit, validation, observed=(0, 0), protected=()):
    """One offline update. Validation has disjoint admission and folding halves."""
    if not fit or len(validation) < 2:
        raise ValueError("missing independent panels")
    all_cases = (*fit, *validation, *protected)
    if len({tuple(map(tuple, x)) for x in all_cases}) != len(all_cases):
        raise ValueError("repeated case")
    cut = len(validation)//2
    train = _batch(model, fit)
    current = _monitored(observe(model, *observed), train)
    audit = dict(before=model.as_dict(), fit=train, observed=list(observed), admission=None,
                 fold=None, status="locked" if current.locked else "no_improvement")
    if not current.locked:
        used = {(g, b) for g, b, _ in current.guards}
        contenders = []
        for g, b, k in product(range(6), (0, 1), CORES):
            if (g, b) in used or k == current.core:
                continue
            trial = current.append((g, b, k))
            batch = _batch(trial, fit)
            saving = sum(train["cost"]) - sum(batch["cost"])
            if saving > 0:
                # Prefer sparse edits. The highest gain breaks ties within each group.
                dense = 20*batch["hits"] > 3*batch["choices"]
                contenders.append(((dense, -saving, g, b, k), trial, batch))
        if contenders:
            _, candidate, batch = min(contenders, key=lambda x: x[0])
            check = _gate(current, candidate, validation[:cut], protected)
            audit["admission"] = dict(rule=list(candidate.guards[-1]), fit=batch, validation=check)
            if check["accepted"]:
                protected = (*protected, *validation[:cut])
                current = _monitored(_monitored(candidate, batch), check["after"])
                audit["status"] = "added"
            else:
                current = _monitored(current, check["before"])
                audit["status"] = "rejected"
    if current.locked:
        # No hidden predicates or learned routing. Only four unconditional cores.
        costs = {str(k): sum(_batch(Model(k), fit)["cost"]) for k in CORES}
        k = min((i for i in CORES if i != current.core), key=lambda i: (costs[str(i)], i))
        target = Model(k)
        check = _gate(current, target, validation[cut:], protected)
        audit["fold"] = dict(source=current.as_dict(), fit_costs=costs, target=k, validation=check)
        if check["accepted"]:
            current = target
            audit["status"] = "folded"
        else:
            audit["status"] = "rollback_locked"
    audit.update(after=current.as_dict(), size=len(current.guards))
    return current, audit


def load(path):
    data = json.loads(Path(path).read_text(encoding="utf8"))
    if not isinstance(data, dict) or set(data) != {"core", "guards", "locked"}:
        raise ValueError("bad model schema")
    if not isinstance(data["guards"], list) or any(type(r) is not list for r in data["guards"]):
        raise ValueError("bad guards")
    return Model(data["core"], tuple(map(tuple, data["guards"])), data["locked"])


def save(path, model):
    """Single-writer atomic replacement. Stage on the same filesystem."""
    path = Path(path)
    with tempfile.NamedTemporaryFile("w", encoding="utf8", dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            json.dump(model.as_dict(), f, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def step(path, fit, validation, observed=(0, 0), protected=()):
    old = load(path) if Path(path).exists() else Model()
    new, audit = advance(old, fit, validation, observed, protected)
    save(path, new)
    return new, audit


def _panel(split, epoch, count):
    drift = split == "ood"
    cases = []
    for i in range(count):
        rng = random.Random(f"{NS}/{split}/{epoch}/{i}")
        ps = [rng.randint(10, 100) for _ in range(20)]
        mass = sum(ps)
        jobs = []
        for p in ps:
            r = rng.randrange(mass//(2 if drift else 4))
            d = r+p+rng.randrange(mass*(35 if drift else 65)//100)
            w = rng.randint(1, 45 if drift else 20)
            jobs.append((r, p, d, w))
        cases.append(tuple(jobs))
    return cases


def _metrics(model, panel):
    static = {k: _batch(Model(k), panel)["cost"] for k in CORES}
    result = _batch(model, panel)
    ref = static[2]
    best = list(map(min, zip(*static.values())))
    triples = list(zip(ref, result["cost"], best, strict=True))
    failed = [(a, b, c) for a, b, c in triples if a > c]
    passed = [(a, b) for a, b, c in triples if a == c]
    return dict(n=len(panel), repairable=len(failed), repaired=sum(b <= c for a, b, c in failed),
                improved_failed=sum(b < a for a, b, c in failed), old_pass=len(passed),
                preserved=sum(b <= a for a, b in passed),
                nonworse=sum(b <= a for a, b, c in triples), base_cost=sum(ref),
                model_cost=sum(result["cost"]), baseline=ref, static_best=best, **result)


def experiment(directory=None):
    history = []
    used_fit, used_validation = [], []
    seen = set()
    first = None
    model = Model()
    protected = []
    if directory is not None and any((directory/f"guard-{n}.json").exists() for n in ("history", "final", "accepted")):
        raise FileExistsError("use a fresh directory")

    def panel(split, epoch, n):
        cases = _panel(split, epoch, n)
        for jobs in cases:
            if jobs in seen:
                raise ValueError("public case repeated")
            seen.add(jobs)
        return cases

    for epoch in range(1, 17):
        fit = panel("fit", epoch, 12)
        validation = panel("validation", epoch, 12)
        used_fit.extend(fit)
        used_validation.extend(validation)
        if directory is None:
            model, audit = advance(model, fit, validation, protected=protected)
        else:
            model, audit = step(directory/"guard-final.json", fit, validation, protected=protected)
        if audit["admission"] and audit["admission"]["validation"]["accepted"]:
            protected.extend(validation[:len(validation)//2])
            if first is None:
                first = audit["fold"]["source"] if audit["fold"] else model.as_dict()
        if audit["status"] == "folded":
            protected.clear()
        history.append(dict(epoch=epoch, **audit))
    if directory is not None and first is not None:
        save(directory/"guard-accepted.json", Model(first["core"], tuple(map(tuple, first["guards"])), first["locked"]))
    # Freeze the deployed model first. Held-out scores have no input to advance().
    panels = dict(fit=used_fit, validation=used_validation, id=panel("id", 0, 240), ood=panel("ood", 0, 240))
    metrics = {s: _metrics(model, cs) for s, cs in panels.items()}
    return dict(namespace=NS, rounds=history, sizes=[r["size"] for r in history],
                guard_cap=KMAX, trigger_limit="3/20", static_cores=list(CORES),
                gate_replay_cases=len(protected),
                accepted=first, final=model.as_dict(), metrics=metrics, distinct_cases=len(seen),
                source_sha256=sha256(Path(__file__).read_bytes()).hexdigest())


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 2:
        raise SystemExit("python -B tools/guard_lifecycle.py [NEW_OUTPUT_DIRECTORY]")
    root = Path(sys.argv[1]) if len(sys.argv) == 2 else Path(__file__).resolve().parents[1] / "runs" / "guards"
    root.mkdir(exist_ok=True, parents=True)
    data = experiment(root)
    with (root/"guard-history.json").open("x", encoding="utf8") as out:
        json.dump(data, out, indent=2)
    print(data["sizes"], data["final"])
