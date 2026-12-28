"""A conservative decision quotient for EXP-022b, not general AST equality.

Admits fixed positive numerator w, positive denominators and identical tie
handling only. Pairs (coefficient, term) denote exact integer products.
The cache key describes an ordering on a *single* ready queue, not a score.
"""
from math import gcd

BOUNDS = {"f0": (1, 1000), "f2": (-250000, 250000), "f3": (1, 100000), "f5": (1, 100)}
ONE = ("one",)


def checked(node, depth=0):
    if depth > 4 or not isinstance(node, dict):
        raise ValueError("denominator depth")
    op = node.get("op")
    if op == "var" and node.get("name") in BOUNDS:
        x = node["name"]
        return BOUNDS[x], int(x != "f5"), 1
    if op == "const" and type(node.get("val")) is int and 1 <= node["val"] <= 12:
        x = node["val"]
        return (x, x), 0, 1
    if op not in {"pos_part", "add", "sub", "mul", "min", "max"}:
        raise ValueError("outside positive scheduling dialect")
    (l,h), d, i = checked(node["a"], depth+1)
    if op == "pos_part":
        return (max(0,l), max(0,h)), d, i+1
    (m,k), e, j = checked(node["b"], depth+1)
    if op == "mul":
        if max(map(abs, (l,h,m,k))) > 2_000_000_000:
            raise ValueError("product clamp risk")
        vals = l*m, l*k, h*m, h*k
        return (min(vals), max(vals)), d+e, i+j+1
    if d != e:
        raise ValueError("different time degrees")
    bounds = {"add": (l+m,h+k), "sub": (l-k,h-m), "min": (min(l,m),min(h,k)),
              "max": (max(l,m),max(h,k))}[op]
    if max(map(abs,bounds)) > 4_000_000_000_000_000_000:
        raise ValueError("sum clamp risk")
    return bounds, d, i+j+1


def product_terms(t):
    if t == ONE:
        return ()
    return t[1] if t[0] == "mul" else (t,)


def normal(z):
    op = z["op"]
    if op == "const":
        return z["val"], ONE
    if op == "var":
        return 1, (z["name"],)
    a, x = normal(z["a"])
    if op == "pos_part":
        return a, (op, x)
    b, y = normal(z["b"])
    if op == "mul":
        terms = tuple(sorted(product_terms(x) + product_terms(y)))
        return a*b, ONE if not terms else terms[0] if len(terms) == 1 else ("mul", terms)
    k = gcd(a,b)
    pair = ((a//k, x), (b//k, y))
    return k, (op, pair if op == "sub" else tuple(sorted(pair)))


def order_class(rule):
    if rule["num"] != {"op": "var", "name": "f1"}:
        raise ValueError("requires weight numerator")
    (lo,_), degree, nodes = checked(rule["den"])
    if lo < 1 or degree not in (1,2) or nodes > 11:
        raise ValueError("unsafe normalization")
    factor, term = normal(rule["den"])
    # f3 = total processing time and f5 = count. Both are shared and
    # strictly positive. Only remove them from a top-level product.
    terms = product_terms(term)
    common = tuple(t for t in terms if t in (("f3",), ("f5",)))
    return tuple(t for t in terms if t not in common), (factor, common)
