"""Instance type and independent feasibility verifier for development streams."""
from dataclasses import dataclass
from typing import Dict, Optional, Sequence, Tuple


@dataclass(frozen=True)
class BinPackInstance:
    seed: int
    dist: str
    capacity: int
    weights: Tuple[int, ...]
    l1_bound: int
    l2_bound: int
    exact_opt: Optional[int]  # Mathematically guaranteed OPT (e.g., N/3 on triplet_hard)


def verify_packing(
    inst: BinPackInstance,
    item_to_bin: Sequence[int],
    reported_bins: int,
) -> Dict[str, int]:
    """Independent Python verifier checking 100% bin-packing validity.

    Checks:
      1. Exact item count: len(item_to_bin) == len(inst.weights) (every item placed exactly once).
      2. Every bin index is a valid integer in [0, reported_bins - 1].
      3. No bin exceeds capacity C.
      4. Every bin in 0..reported_bins-1 is non-empty (exact bin count == reported_bins).
      5. Bin count >= L1 lower bound (sanity check against impossible/corrupt packings).
    Returns exact bin statistics (bins, excess_l1, excess_l2, phi_sq).
    """
    n = len(inst.weights)
    if len(item_to_bin) != n:
        raise ValueError(f"seed={inst.seed}: item count mismatch {len(item_to_bin)} != {n}")
    if reported_bins < inst.l1_bound or reported_bins > n:
        raise ValueError(
            f"seed={inst.seed}: impossible bin count {reported_bins} (L1={inst.l1_bound}, n={n})"
        )

    loads = [0] * reported_bins
    counts = [0] * reported_bins
    for idx, b in enumerate(item_to_bin):
        if type(b) is not int or b < 0 or b >= reported_bins:
            raise ValueError(f"seed={inst.seed}: item {idx} assigned to invalid bin {b} (K={reported_bins})")
        loads[b] += inst.weights[idx]
        counts[b] += 1

    for b, (ld, cnt) in enumerate(zip(loads, counts)):
        if cnt <= 0:
            raise ValueError(f"seed={inst.seed}: bin {b} is empty (reported K={reported_bins})")
        if ld > inst.capacity:
            raise ValueError(f"seed={inst.seed}: bin {b} overflows capacity ({ld} > {inst.capacity})")

    if sum(loads) != sum(inst.weights):
        raise ValueError(f"seed={inst.seed}: weight conservation violated")

    exact_full = sum(1 for ld in loads if ld == inst.capacity)
    phi_sq = sum(ld * ld for ld in loads)
    return {
        "bins": reported_bins,
        "excess_l1": reported_bins - inst.l1_bound,
        "excess_l2": reported_bins - inst.l2_bound,
        "exact_opt_gap": (reported_bins - inst.exact_opt) if inst.exact_opt is not None else -1,
        "exact_full_bins": exact_full,
        "phi_sq": phi_sq,
        "min_bin_load": min(loads),
    }
