"""Public example map generator."""
import math
from random import Random
from typing import List, Tuple
from lab import matrix


def gen_cases(first: int, count: int, n: int, geom: str = "uniform") -> List[Tuple[int, List[Tuple[int, int]], List[List[int]]]]:
    out = []
    for seed in range(first, first + count):
        rng = Random(seed)
        pts: List[Tuple[int, int]] = []
        if geom == "grid":
            side = int(math.ceil(math.sqrt(n)))
            step = 8000 // max(1, side - 1)
            coords = [(1000 + (i % side) * step, 1000 + (i // side) * step) for i in range(side * side)]
            rng.shuffle(coords)
            for bx, by in coords:
                if len(pts) >= n:
                    break
                p = (
                    max(0, min(9999, bx + rng.randint(-300, 300))),
                    max(0, min(9999, by + rng.randint(-300, 300))),
                )
                if p not in pts:
                    pts.append(p)
        while len(pts) < n:
            if geom == "clusters":
                i = rng.randrange(4)
                x, y = 2000 + 6000 * (i % 2), 2000 + 6000 * (i // 2)
                p = (x + rng.randint(-1400, 1400), y + rng.randint(-1400, 1400))
            elif geom == "ring":
                ang = rng.random() * 2.0 * math.pi
                rad = 3200.0 + rng.uniform(-900.0, 900.0)
                p = (int(round(5000 + rad * math.cos(ang))), int(round(5000 + rad * math.sin(ang))))
            else:
                p = (rng.randrange(10000), rng.randrange(10000))
            if p not in pts:
                pts.append(p)
        out.append((seed, pts, matrix(pts)))
    return out
