"""RouteLab v0.1 — deterministic teaching experiment. Python 3.10+, no pip installs."""
import argparse
from functools import lru_cache
from itertools import product
import json
from math import isqrt
from pathlib import Path
from random import Random
from statistics import fmean

NN = (0, 0, 0)
GRID = list(product((-4, -2, -1, 0), (-8, 0, 8), (-4, 0)))
# All seeds are PUBLIC for replay. Never claim these are private test data.
SPLITS = {"train": (1000, 32, 32, False), "validation": (2000, 16, 32, False),
          "uniform32": (3000, 64, 32, False), "clusters64": (4000, 64, 64, True)}


def rules_from(path=None):
    if path is None:
        return GRID[:]
    if Path(path).stat().st_size > 8192:
        raise ValueError("candidate file too large")
    items = json.loads(Path(path).read_text(encoding="utf8"))
    if type(items) is not list or not 1 <= len(items) <= 64:
        raise ValueError("expected 1..64 rules")
    for row in items:
        if (type(row) is not list or len(row) != 3 or
                not all(type(x) is int and -16 <= x <= 16 for x in row)):
            raise ValueError("rule must be [a,b,c], each an integer in [-16,16]")
    return list(dict.fromkeys(map(tuple, items)))


def matrix(points):
    # Nearest integer Euclidean distance, computed without floating point.
    return [[(isqrt(4*((x-u)**2+(y-v)**2))+1)//2 for u, v in points] for x, y in points]


@lru_cache(maxsize=4)
def cases(split):
    first, count, n, clustered = SPLITS[split]
    result = []
    for seed in range(first, first+count):
        rng = Random(seed)
        pts = []
        while len(pts) < n:
            if clustered:
                i = rng.randrange(4)
                x, y = 2000+6000*(i%2), 2000+6000*(i//2)
                p = (x+rng.randint(-1400,1400), y+rng.randint(-1400,1400))
            else:
                p = (rng.randrange(10000), rng.randrange(10000))
            if p not in pts:
                pts.append(p)
        dist = matrix(pts)
        neighbors = [sorted((k for k in range(n) if k != j), key=row.__getitem__)
                     for j, row in enumerate(dist)]
        result.append((seed, pts, dist, neighbors))
    return result


def construct(case, rule):
    _, _, d, neighbors = case
    a, b, c = rule
    n = len(d)
    todo = list(range(1, n))
    used = [False]*n
    used[0] = True
    route = [0]
    cursor = [0]*n
    while len(todo) > 1:
        row = d[route[-1]]
        best = 10**20
        for j in todo:
            adj = neighbors[j]
            while used[adj[cursor[j]]]:
                cursor[j] += 1
            e = d[j][adj[cursor[j]]]
            v = 16*row[j] + a*d[j][0] + b*e + c*min(e, row[j])
            if v < best:  # equal score -> lower index
                best, chosen = v, j
        used[chosen] = True
        todo.remove(chosen)
        route.append(chosen)
    return route + todo


def length(t, d):
    if (not t or t[0] != 0 or len(t) != len(d) or any(type(k) is not int for k in t)
            or sorted(t) != list(range(len(d)))):
        raise ValueError("invalid tour")
    return sum(d[u][v] for u, v in zip(t, t[1:]+t[:1]))


def polish(t, d, rounds=8):
    """Up to 8 best-improvement 2-opt moves. Preserve the starting city."""
    r = t[:]
    n = len(r)
    for _ in range(rounds):
        gain = 0
        for i in range(1,n-1):
            x, y = r[i-1], r[i]
            for j in range(i+1,n):
                z, w = r[j], r[(j+1)%n]
                delta = d[x][y]+d[z][w]-d[x][z]-d[y][w]
                if delta > gain:
                    gain, left, right = delta, i, j
        if gain <= 0:
            break
        r[left:right+1] = reversed(r[left:right+1])
    return r


def gain_pct(base, new):
    return 100*(base-new)/base


def rank(split, rules):
    data = cases(split)
    ref = [length(construct(x, NN), x[2]) for x in data]
    def objective(r):
        return fmean(gain_pct(y, length(construct(x,r),x[2])) for x,y in zip(data,ref))
    table = [{"rule": list(r), "gain_pct":objective(r)} for r in rules]
    return sorted(table, key=lambda x:(-x["gain_pct"], x["rule"]))


def summary(vals):
    rng = Random(1729)
    boot = sorted(fmean(rng.choices(vals,k=len(vals))) for _ in range(2000))
    return dict(mean_pct=fmean(vals), ci95_pct=[boot[49],boot[1949]],
                wins=sum(x>0 for x in vals), ties=vals.count(0), n=len(vals),
                worst_pct=min(vals), best_pct=max(vals))


def evaluate(name, rule):
    rows = []
    for case in cases(name):
        seed, points, d, _ = case
        nn, new = construct(case,NN), construct(case,rule)
        raw = [length(t,d) for t in (nn,new)]
        opt = [length(polish(t,d),d) for t in (nn,new)]
        rows.append(dict(seed=seed, points=points, nn=nn, candidate=new, lengths=raw,
                         after_2opt=opt, gain_pct=gain_pct(*raw), post_pct=gain_pct(*opt)))
    return dict(raw=summary([x["gain_pct"] for x in rows]),
                post=summary([x["post_pct"] for x in rows]), rows=rows)


def run(rules, train_only=False):
    train = rank("train", rules)
    result = dict(version="0.1", kind="public_demo", train=train)
    if not train_only:
        val = rank("validation", [x["rule"] for x in train[:3]])
        chosen = val[0]["rule"]
        result.update(validation=val, chosen=chosen)
        for name in ("uniform32","clusters64"):
            result[name] = evaluate(name,chosen)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--rules", help="JSON array of coefficient triples")
    p.add_argument("--train-only",action="store_true")
    p.add_argument("--out",default="run.json")
    a = p.parse_args()
    result = run(rules_from(a.rules),a.train_only)
    Path(a.out).write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    print("Train top 3:",result["train"][:3])
    if not a.train_only:
        print("Validation selected",result["chosen"])
        for name in ("uniform32","clusters64"):
            for metric in ("raw","post"):
                s = result[name][metric]
                print(f"{name:12} {metric}: {s['mean_pct']:+.3f}%  "
                      f"CI95 [{s['ci95_pct'][0]:+.3f}, {s['ci95_pct'][1]:+.3f}]  "
                      f"wins {s['wins']}/{s['n']}")
    print("Saved",a.out)


if __name__ == "__main__":
    main()
