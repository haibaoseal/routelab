"""Map-level E2 diagnostics with predictable directions and anytime monitoring.

Prior art: Huang et al., POPPER (ICML 2025), https://proceedings.mlr.press/v267/huang25n.html
Hudson et al. (ICLR 2022), https://openreview.net/forum?id=ar92oEosBIg
Betting argument: Waudby-Smith & Ramdas, https://doi.org/10.1093/jrsssb/qkad009

For a fixed endpoint and geometry the null is E[X_t | past] <= 0, |X_t|<=1
for fresh maps. E_t = product(1 + X_t/2) is a nonnegative supermartingale.
Ville gives p_t = 1/max_{s<=t} E_s, including time zero. This is conditional
on the sampling model. Replaying deterministic debug cases adds no evidence.
"""
from dataclasses import dataclass
from fractions import Fraction as F

from engine.obfuscated_routing import ALIASES, GEOMETRIES, SPLITS, check_seed

NULL = "Univariate_Null"
SUPPORTED = "Univariate_Supported"
FALSIFIED = "Surgically_Falsified"


def within_tour_auc(scores, regrets):
    """Cost-weighted AUC on just one tour. Ties split mass. No class => undefined."""
    if (not scores or len(scores) != len(regrets) or any(type(x) is not int for x in scores)
            or any(type(r) is not int or r < 0 for r in regrets)):
        raise ValueError("expected paired integer scores and nonnegative inclusion regrets")
    negative = [s for s, r in zip(scores, regrets) if r == 0]
    if not negative or not sum(regrets):
        return None
    credit = sum(r * ((s > other)*2 + (s == other)) for s, r in zip(scores, regrets)
                 if r for other in negative)
    return F(credit, 2*len(negative)*sum(regrets))


@dataclass(frozen=True)
class Tour:
    seed: int
    scores: tuple
    regrets: tuple

    def signal(self):
        auc = within_tour_auc(self.scores, self.regrets)
        # Undefined maps contribute an explicit neutral step. Never resample them.
        return F(0) if auc is None else 2*auc-1


@dataclass(frozen=True)
class Pair:
    tour: Tour
    full_cost: int
    ablated_cost: int

    def harm(self):
        # Matched solver with only the specified feature neutralized.
        if any(type(x) is not int or x <= 0 for x in (self.full_cost, self.ablated_cost)):
            raise ValueError("invalid objective pair")
        return (self.full_cost > self.ablated_cost) - (self.full_cost < self.ablated_cost)


def block(round_index, per_geometry):
    if type(round_index) is not int or round_index < 0 or type(per_geometry) is not int or per_geometry < 1:
        raise ValueError("invalid block request")
    pool = SPLITS["train_falsify"]
    size = 2*per_geometry
    if (round_index+1)*size > len(pool):
        raise ValueError("fresh maps exhausted")
    return tuple(pool[round_index*size:(round_index+1)*size])


@dataclass(frozen=True)
class Plan:
    slot: int
    rule: str
    feature: str
    sign: int
    seeds: tuple
    context: str

    @property
    def key(self):
        return (self.rule, self.feature, self.context)


def lock_direction(discovery, *, slot, rule, feature, seeds, context):
    """Call before materializing the held-out training block. Persist the returned plan."""
    if (type(slot) is not int or slot < 1 or feature not in ALIASES or not rule or not context
            or not discovery or not seeds):
        raise ValueError("incomplete plan")
    for group, split in (([t.seed for t in discovery], "train_discover"), (seeds, "train_falsify")):
        if len(set(group)) != len(group) or {check_seed(split, s) for s in group} != set(GEOMETRIES):
            raise ValueError("duplicate seeds or missing geometry")
    sign = -1 if sum(t.signal() for t in discovery) < 0 else 1
    return Plan(slot, rule, feature, sign, tuple(seeds), context)


class EProcess:
    def __init__(self):
        self.value = self.peak = F(1)
        self.n = 0

    def update(self, x):
        if type(x) not in (int, F) or abs(x) > 1:
            raise ValueError("bounded rational statistic required")
        self.n += 1
        self.value *= 1 + F(x)/2
        self.peak = max(self.peak, self.value)
        return self.p

    @property
    def p(self):
        return 1/self.peak


def alpha_for(slot):
    """Count all arms and rounds in a single, one-based, predeclared family."""
    if type(slot) is not int or slot < 1:
        raise ValueError("invalid test slot")
    return F(1, 100*slot*(slot+1))


def _holm(processes, alpha):
    rejected, adjusted, running = set(), {}, F(0)
    for i, (name, process) in enumerate(sorted(processes.items(), key=lambda item: item[1].p)):
        running = max(running, min(F(1), process.p * (len(processes)-i)))
        adjusted[name] = float(running)
        if running <= alpha:
            rejected.add(name)
    return rejected, adjusted


class SequentialTest:
    """Consume one complete pair per fresh map in the locked order, no sign refit."""
    def __init__(self, plan):
        self.plan = plan
        self.tests = {effect+"_"+g: EProcess() for effect in ("rank", "harm") for g in GEOMETRIES}
        self.trace = []

    def observe(self, pair):
        i = len(self.trace)
        tour = pair.tour
        if i >= len(self.plan.seeds) or tour.seed != self.plan.seeds[i]:
            raise ValueError("fresh locked maps required in order")
        g = check_seed("train_falsify", tour.seed)
        rank, harm = self.plan.sign*tour.signal(), pair.harm()
        auc = within_tour_auc(tour.scores, tour.regrets)
        row = {"seed": tour.seed, "geometry": g, "raw_auc": None if auc is None else float(auc),
               "full_cost": pair.full_cost, "ablated_cost": pair.ablated_cost}
        for key, x in (("rank", rank), ("harm", harm)):
            test = self.tests[key+"_"+g]
            test.update(x)
            row[key] = {"x": float(x), "e": float(test.value), "anytime_p": float(test.p)}
        self.trace.append(row)

    def report(self):
        alpha = alpha_for(self.plan.slot)
        rejected, adjusted = _holm(self.tests, alpha)
        supported = all("rank_"+g in rejected for g in GEOMETRIES)
        adverse = all("harm_"+g in rejected for g in GEOMETRIES)
        by_geometry = {}
        for g in GEOMETRIES:
            vals = [row["rank"]["x"] for row in self.trace if row["geometry"] == g
                    and row["raw_auc"] is not None]
            by_geometry[g] = {"informative": len(vals),
                              "mean_locked_auc": (1 + sum(vals)/len(vals))/2 if vals else None}
        return {"alpha": float(alpha), "locked_sign": self.plan.sign, "holm_p": adjusted,
                "by_geometry": by_geometry, "trace": list(self.trace),
                "univariate": SUPPORTED if supported else NULL,
                "surgery": FALSIFIED if adverse else "Inconclusive",
                "blacklist": [list(self.plan.key)] if adverse else []}
