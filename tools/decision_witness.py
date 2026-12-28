"""Exact, self-contained three-job examples for the EXP-023 scheduling rules.

Jobs are [release, duration, due date, weight]. We minimize weighted tardiness
(wt) plus lambda times weighted completion time (wc), for lambda >= 0.
The future job's weight is visible only after release. Buying advance knowledge
of that single bit is a hypothetical comparison outside the controller.
"""
from fractions import Fraction
from itertools import permutations
import json


def _visible(jobs):
    ready = {j: job for j, job in jobs.items() if job[0] == 0}
    n = len(ready)
    weights = [job[3] for job in ready.values()]
    late = [w for _, p, d, w in ready.values() if d <= p]
    soon = sum(d <= 2*p for _, p, d, _ in ready.values())
    features = [n >= 8, bool(late), 4*len(late) >= n, 2*soon >= n,
                max(weights)*n >= 2*sum(weights), 3*sum(late) >= sum(weights)]
    return dict(t=0, jobs=ready, features=features)


def _score(jobs, order):
    """Earliest possible start per job. Include deliberate waiting orders."""
    t = wt = wc = 0
    non_delay = True
    completion = []
    for i, j in enumerate(order):
        r, p, d, w = jobs[j]
        if r > max(t, min(jobs[k][0] for k in order[i:])):
            non_delay = False
        t = max(t, r) + p
        completion.append(t)
        wt += w * max(0, t-d)
        wc += w * t
    return dict(wt=wt, wc=wc, completion=completion, non_delay=non_delay)


def _dispatch(jobs, mode):
    """Recompute the ready set after each action. Ties use WSPT, due, ID."""
    order = ""
    t = 0
    while len(order) < len(jobs):
        left = [j for j in jobs if j not in order]
        t = max(t, min(jobs[j][0] for j in left))
        ready = [j for j in left if jobs[j][0] <= t]
        edit = ((mode == "first" and len(order) == 0)
                or (mode == "second" and len(order) == 1)
                or (mode == "persistent" and len(ready) < 8))
        k = 0 if edit else 2

        def key(j):
            _, p, d, w = jobs[j]
            return (-Fraction(w, p + k*max(0, d-t-p)), -Fraction(w, p), d, j)

        pick = min(ready, key=key)
        order += pick
        t += jobs[pick][1]
    return order


def _case(rows, time, weight, dynamic=False):
    jobs = {j: [r*time, p*time, d*time, w*weight]
            for j, (r, p, d, w) in zip("ABC", rows, strict=True)}
    orders = {"".join(o): _score(jobs, o) for o in permutations(jobs)}
    modes = ["base", "first"] + (["second", "persistent"] if dynamic else [])
    paths = {m: _dispatch(jobs, m) for m in modes}
    return dict(jobs=jobs, visible=_visible(jobs), orders=orders, paths=paths)


def _cases(time=1, weight=1):
    worlds = {str(z): _case([(0, 2, 2, 3), (0, 1, 2, 2), (1, 1, 2, z)], time, weight)
              for z in (1, 5)}
    dynamic = _case([(0, 1, 1, 1), (0, 1, 3, 2), (0, 2, 4, 3)], time, weight, True)
    return worlds, dynamic


def _thresholds(worlds):
    """Check all continuations before using the two first-action cost lines."""
    if worlds["1"]["visible"] != worlds["5"]["visible"]:
        raise ValueError("initial observations differ")
    lines = {}
    for z, world in worlds.items():
        lines[z] = {}
        for action, mode in (("A", "base"), ("B", "first")):
            order = world["paths"][mode]
            row = world["orders"][order]
            if order[0] != action or not row["non_delay"]:
                raise ValueError("incorrect initial action")
            # Simultaneous minima certify these continuations for every lambda >= 0.
            for key in ("wt", "wc"):
                optimum = min(r[key] for o, r in world["orders"].items() if o[0] == action)
                if row[key] != optimum:
                    raise ValueError("baseline continuation fails to minimize " + key)
            lines[z][action] = (row["wt"], row["wc"])

    a1, b1 = lines["1"]["A"], lines["1"]["B"]
    a5, b5 = lines["5"]["A"], lines["5"]["B"]
    # A minus B for lambda=0, in the two worlds.
    low, high = a1[0]-b1[0], a5[0]-b5[0]
    if not (low < 0 < high and a1[1] > b1[1] and a5[1] > b5[1]):
        raise ValueError("missing tradeoff")
    q_star = Fraction(-low, high-low)
    lambda_star = Fraction(-low, a1[1]-b1[1])
    # For q=P(z=5), lambda=0, the fee ceiling is the smaller expected
    # regret of A and B versus knowing z. Paying exactly the ceiling ties.
    fee_half = Fraction(min(high, -low), 2)
    return dict(q_at_lambda0=str(q_star), lambda_at_z1=str(lambda_star),
                fee_at_q_half_lambda0=str(fee_half),
                fee_peak_lambda0=str(high*q_star),
                difference_A_minus_B={z: [a[0]-b[0], a[1]-b[1]]
                                      for z, (a, b) in (("1", (a1, b1)), ("5", (a5, b5)))})


def _check_scaled(case, other, time, weight):
    if case["paths"] != other["paths"] or case["visible"]["features"] != other["visible"]["features"]:
        raise ValueError("units changed a decision")
    for order, row in case["orders"].items():
        expected = dict(wt=row["wt"]*time*weight, wc=row["wc"]*time*weight,
                        non_delay=row["non_delay"], completion=[t*time for t in row["completion"]])
        if expected != other["orders"][order]:
            raise ValueError("units changed a schedule")


def build_witness():
    """Return all permutations, simulated paths and exact breakpoints as JSON data."""
    worlds, dynamic = _cases()
    thresholds = _thresholds(worlds)
    costs = {m: dynamic["orders"][o]["wt"] for m, o in dynamic["paths"].items()}
    gains = {m: costs["base"] - costs[m] for m in ("first", "second", "persistent")}
    dynamic.update(gains=gains, additive_gain=gains["first"] + gains["second"],
                   actual_gain=gains["persistent"])
    if not (gains["first"] > 0 and gains["second"] > 0 and gains["persistent"] < 0):
        raise ValueError("missing dynamic reversal")

    factors = [[2, 1], [1, 2], [3, 5]]
    checked_orders = checked_paths = 0
    for time, weight in factors:
        scaled, edited = _cases(time, weight)
        for case, other in zip([*worlds.values(), dynamic], [*scaled.values(), edited], strict=True):
            _check_scaled(case, other, time, weight)
            checked_orders += len(case["orders"])
            checked_paths += len(case["paths"])
        new = _thresholds(scaled)
        for name in ("q_at_lambda0", "lambda_at_z1", "fee_at_q_half_lambda0", "fee_peak_lambda0"):
            factor = time*weight if name.startswith("fee_") else 1
            if Fraction(new[name]) != factor * Fraction(thresholds[name]):
                raise ValueError("incorrect scaling of " + name)
    checks = dict(same_visible=True, optimal_continuations=True, scale_factors=factors,
                  scaled_orders=checked_orders, scaled_paths=checked_paths)
    return dict(worlds=worlds, dynamic=dynamic, thresholds=thresholds, checks=checks)


if __name__ == "__main__":
    print(json.dumps(build_witness(), sort_keys=True, indent=2))
