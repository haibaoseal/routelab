"""E2 debug-only benchmark. Integer closed-cycle edges plus quantized turns.

All solver paths use a common descent and a deterministic outer-step budget.
The independent checker works from coordinates, never the solver's tables.
"""
from dataclasses import dataclass
from functools import lru_cache
from math import isqrt
from random import Random

from prototypes.cf_popper_v03_d2 import ast_dsl as dsl

SPLITS = {"train_discover": range(32000, 33000), "train_falsify": range(33000, 34000),
          "validation": range(34000, 35000)}
GEOMETRIES = ("uniform", "clustered")
ALIASES = ("cost_a", "metric_b", "turn_pen", "local_slack", "offset_c", "base_d", "load_e")
ANON = dict(zip(dsl.VARS, ALIASES))
WEIGHT = 65
LAMBDA_PERCENT = 30


def check_seed(split, seed):
    if split not in SPLITS or type(seed) is not int or seed not in SPLITS[split]:
        raise ValueError("outside permitted debug split")
    return GEOMETRIES[seed % 2]


def _points_ok(points):
    if not 8 <= len(points) <= 16 or any(
            len(p) != 2 or any(type(x) is not int or not 0 <= x <= 1000 for x in p) for p in points
    ) or len(set(map(tuple, points))) != len(points):
        raise ValueError("8..16 distinct integer points required")


def verify(points, tour, claimed):
    """Independent integer reference. Include both the last and the first turn."""
    _points_ok(points)
    n = len(points)
    if (type(claimed) is not int or len(tour) != n or any(type(x) is not int for x in tour)
            or tour[0] != 0 or sorted(tour) != list(range(n))):
        raise ValueError("invalid claim or tour")
    result = 0
    for i in range(n):
        ax, ay = points[tour[i-1]]
        x, y = points[tour[i]]
        bx, by = points[tour[(i+1) % n]]
        incoming = (x-ax)**2 + (y-ay)**2
        outgoing = (x-bx)**2 + (y-by)**2
        edge = isqrt(outgoing)
        result += edge + int(outgoing - edge*edge > edge)
        # Law of cosines for the exterior change of direction. This is twice the dot.
        projection = (ax-bx)**2 + (ay-by)**2 - incoming - outgoing
        sharp = projection**2 >= incoming * outgoing
        if projection >= 0:
            units = 0 if sharp else 1
        else:
            units = 4 if sharp else 2
        result += WEIGHT * units
    if claimed != result:
        raise ValueError(f"objective mismatch {claimed} vs {result}")
    return result


def _bend(a, b, c):
    dx, dy = b[0]-a[0], b[1]-a[1]
    ex, ey = c[0]-b[0], c[1]-b[1]
    dot = dx*ex + dy*ey
    wide = 4*dot*dot >= (dx*dx + dy*dy)*(ex*ex + ey*ey)
    return WEIGHT * ((4 if wide else 2) if dot < 0 else (0 if wide else 1))


def _canonical(t):
    i = t.index(0)
    return t[i:] + t[:i]


def double_bridge(tour, rng):
    """Exchange two segments without reversal. Four disjoint cuts, all gaps >= 2."""
    if len(tour) < 8:
        raise ValueError("a nondegenerate bridge needs eight vertices")
    sizes = [2]*4
    for _ in range(len(tour)-8):
        sizes[rng.randrange(4)] += 1
    start = rng.randrange(len(tour))
    t = tour[start:] + tour[:start]
    a, b, c = sizes[0], sum(sizes[:2]), sum(sizes[:3])
    return _canonical(t[:a] + t[c:] + t[b:c] + t[a:b])


def _moves(t, i):
    # Cyclic generation includes Or-opt transfers crossing the depot.
    n = len(t)
    s = t[i:] + t[:i]
    for cut in range(2, n-1):
        yield _canonical(s[:1] + s[1:cut+1][::-1] + s[cut+1:])
    for k in (1, 2):
        for pos in range(k+1, n):
            yield _canonical(s[k:pos] + s[:k] + s[pos:])


def classic(rows):
    return [1000 * r[0] // (1 + r[-1]) for r in rows]


@dataclass(frozen=True)
class Solution:
    tour: tuple
    cost: int
    steps: int
    evaluations: int


class Instance:
    def __init__(self, split, seed, n=10):
        self.geometry = check_seed(split, seed)
        if type(n) is not int or not 8 <= n <= 16:
            raise ValueError("unsupported size")
        self.seed, self.split, self.n = seed, split, n
        rng, pts = Random(seed), []
        while len(pts) < n:
            if self.geometry == "uniform":
                p = (rng.randrange(1001), rng.randrange(1001))
            else:
                k = len(pts) % 3
                cx, cy = ((170, 190), (820, 210), (500, 820))[k]
                p = (cx + rng.randint(-140, 140), cy + rng.randint(-140, 140))
            if p not in pts:
                pts.append(p)
        _points_ok(pts)
        self.points = tuple(pts)
        self.dist = [[(isqrt(4*((x-u)**2+(y-v)**2))+1)//2 for u, v in pts] for x, y in pts]
        self.turn = [[[_bend(a, b, c) for c in pts] for b in pts] for a in pts]
        self.nn = [sorted(r)[1] for r in self.dist]
        self.ranks = [[sum(x < d for x in r) for d in r] for r in self.dist]
        path, unseen = [0], set(range(1, n))
        while unseen:
            j = min(unseen, key=lambda u: (self.dist[path[-1]][u], u))
            unseen.remove(j)
            path.append(j)
        self.nearest = tuple(path)
        verify(self.points, self.nearest, self.cost(self.nearest))
        self.initial, self.initial_evals = self.descend(self.nearest, self.dist, set())
        self.initial_cost = self.cost(self.initial)
        verify(self.points, self.initial, self.initial_cost)
        self.lam = max(1, self.initial_cost * LAMBDA_PERCENT // (100*n))

    def cost(self, tour, weights=None):
        edges = self.dist if weights is None else weights
        turns = self.turn
        return sum(edges[tour[i-1]][c] + turns[tour[i-2]][tour[i-1]][c]
                   for i, c in enumerate(tour))

    def descend(self, t, weights, dlb):
        """First improvement, DLB fast pass followed by an unconditional exact sweep."""
        val, probes = self.cost(t, weights), 1
        while True:
            for i, anchor in enumerate(t):
                if anchor in dlb:
                    continue
                for alt in _moves(t, i):
                    score = self.cost(alt, weights)
                    probes += 1
                    if score < val:
                        for k, v in enumerate(t):
                            j = alt.index(v)
                            if (t[k-1], t[(k+1) % self.n]) != (alt[j-1], alt[(j+1) % self.n]):
                                dlb.discard(v)
                        t, val = alt, score
                        break
                else:
                    dlb.add(anchor)
                    continue
                break
            else:
                # Search skipped anchors as well, regardless of the strategy.
                for i in range(self.n):
                    for alt in _moves(t, i):
                        score = self.cost(alt, weights)
                        probes += 1
                        if score < val:
                            t, val = alt, score
                            dlb.clear()
                            break
                    else:
                        continue
                    break
                else:
                    return t, probes

    def features(self, t, penalties=None):
        # Edge allocations sum to twice the complete objective, including every corner.
        rows = []
        for i, u in enumerate(t):
            v, w = t[(i+1) % self.n], t[(i+2) % self.n]
            bends = self.turn[t[i-1]][u][v] + self.turn[u][v][w]
            d = self.dist[u][v]
            rows.append((2*d + bends, self.ranks[u][v] + self.ranks[v][u], bends,
                         2*d - self.nn[u] - self.nn[v], d, min(self.nn[u], self.nn[v]),
                         0 if penalties is None else penalties[u][v]))
        return rows

    def solve(self, strategy="gls", *, steps=6, scorer=None):
        if strategy not in ("gls", "ils") or (strategy == "ils" and scorer is not None):
            raise ValueError("unsupported baseline")
        if type(steps) is not int or not 0 <= steps <= 256:
            raise ValueError("invalid steps")
        rng, dlb = Random(self.seed), set(range(self.n))
        cur = best = self.initial
        val, probes = self.initial_cost, self.initial_evals
        aug = [row[:] for row in self.dist]
        pen = [[0]*self.n for _ in range(self.n)]
        for _ in range(steps):
            if strategy == "gls":
                scores = (scorer or classic)(self.features(cur, pen))
                if len(scores) != self.n or any(type(x) is not int for x in scores):
                    raise ValueError("invalid scores")
                i = max(range(self.n), key=scores.__getitem__)
                u, v = cur[i], cur[(i+1) % self.n]
                pen[u][v] += 1
                pen[v][u] += 1
                aug[u][v] += self.lam
                aug[v][u] += self.lam
                dlb.difference_update((u, v))
            else:
                cur = double_bridge(best, rng)
                dlb.clear()
            cur, checks = self.descend(cur, aug, dlb)
            probes += checks
            cost = self.cost(cur)
            if cost < val:
                best, val = cur, cost
        best, checks = self.descend(best, self.dist, set())
        val = verify(self.points, best, self.cost(best))
        return Solution(best, val, steps, probes + checks)

    def forced_opt(self, u, v):
        """Exact minimum including undirected edge {u,v}. Reversal preserves turns."""
        if not (type(u) is type(v) is int and 0 <= u < self.n and 0 <= v < self.n and u != v):
            raise ValueError("invalid edge")
        if self.n > 11:
            raise ValueError("exact diagnostics limited to n <= 11")
        d, b = self.dist, self.turn

        @lru_cache(None)
        def visit(prev, cur, remaining):
            if not remaining:
                return d[cur][u] + b[prev][cur][u] + b[cur][u][v], ()
            options = []
            while_mask = remaining
            while while_mask:
                bit = while_mask & -while_mask
                while_mask ^= bit
                nxt = bit.bit_length()-1
                tail, path = visit(cur, nxt, remaining ^ bit)
                options.append((d[cur][nxt]+b[prev][cur][nxt]+tail, nxt, path))
            value, nxt, path = min(options)
            return value, (nxt,) + path

        try:
            extra, tail = visit(u, v, ((1 << self.n)-1) ^ (1 << u) ^ (1 << v))
            tour = _canonical((u, v) + tail)
            return verify(self.points, tour, d[u][v] + extra)
        finally:
            visit.cache_clear()

    def diagnostic_tour(self, probe):
        if self.split == "validation" or probe not in ("local", "nn"):
            raise ValueError("training diagnostics only")
        return self.nearest if probe == "nn" else self.initial

    def regrets(self, probe="local"):
        """Exact inclusion regret on the predeclared training tour only."""
        t = self.diagnostic_tour(probe)

        @lru_cache(None)
        def forced(a, b):
            return self.forced_opt(a, b)
        opt = min(forced(0, v) for v in range(1, self.n))
        values = [forced(*sorted((u, t[(i+1) % self.n]))) - opt for i, u in enumerate(t)]
        if min(values) < 0 or max(values) > self.cost(t) - opt:
            raise ValueError("impossible inclusion regret")
        return opt, tuple(values)
