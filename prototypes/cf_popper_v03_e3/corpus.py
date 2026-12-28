"""Deterministic 1,024-AST corpus, RPN bytecode compiler, and 32-map dataset builder for EXP-010 (Task E3).

Constraints enforced:
- Reuses EXP-007's restricted JSON AST DSL (ast_dsl.py: depth <= 4, nodes <= 11, 7 GLS vars, 9 ops).
- Uses ONLY existing EXP-007 training maps (u64 seeds 1400..1415 + c64 seeds 1416..1431 = 32 maps).
- Keeps seeds 50000+ 100% untouched.
"""
from __future__ import annotations

from pathlib import Path
from random import Random
import struct
import sys
from typing import Any, Dict, List, Mapping, Sequence, Tuple

THIS_DIR = Path(__file__).resolve().parent
ROOT = THIS_DIR.parents[1]
D2_DIR = ROOT / "prototypes" / "cf_popper_v03_d2"
for p in (str(D2_DIR), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from ast_dsl import (  # noqa: E402
    BINARY_OPS,
    MAX_DEPTH,
    MAX_NODES,
    SEED_AST,
    UNARY_OPS,
    VARS,
    _CLAMP_MUL,
    _CLAMP_VAL,
    ast_metrics,
    binary,
    canonicalize,
    const,
    eval_py,
    rule_id,
    to_cpp,
    to_expr_str,
    unary,
    used_vars,
    var,
)
from gls_eval import gen_cases  # noqa: E402

VAR_INDEX: Dict[str, int] = {name: i for i, name in enumerate(VARS)}

# RPN bytecode opcodes (0..10), matching cpp_templates.py VM exactly.
OP_LOAD_VAR = 0
OP_PUSH_CONST = 1
OP_ABS = 2
OP_NEG = 3
OP_POS = 4
OP_ADD = 5
OP_SUB = 6
OP_MUL = 7
OP_DIV = 8
OP_MIN = 9
OP_MAX = 10

_UNARY_TO_OP = {"abs": OP_ABS, "neg": OP_NEG, "pos_part": OP_POS}
_BINARY_TO_OP = {
    "add": OP_ADD,
    "sub": OP_SUB,
    "mul": OP_MUL,
    "safe_div": OP_DIV,
    "min": OP_MIN,
    "max": OP_MAX,
}

_UNARY_LIST = ("abs", "neg", "pos_part")
_BINARY_LIST = ("add", "sub", "mul", "safe_div", "min", "max")
_INTERESTING_CONSTS = (
    -1000, -100, -10, -2, -1, 0, 1, 2, 3, 4, 5, 7, 8, 10, 12, 16, 25,
    50, 100, 128, 250, 500, 1000, 2000, 5000, 10000,
)


def compile_ast_to_rpn(node: Dict[str, Any]) -> List[Tuple[int, int]]:
    """Compile a validated JSON AST into compact RPN bytecode [(opcode, imm), ...]."""
    out: List[Tuple[int, int]] = []

    def emit(n: Dict[str, Any]) -> None:
        op = n["op"]
        if op == "var":
            out.append((OP_LOAD_VAR, VAR_INDEX[n["name"]]))
        elif op == "const":
            out.append((OP_PUSH_CONST, int(n["val"])))
        elif op in UNARY_OPS:
            emit(n["a"])
            out.append((_UNARY_TO_OP[op], 0))
        elif op in BINARY_OPS:
            emit(n["a"])
            emit(n["b"])
            out.append((_BINARY_TO_OP[op], 0))
        else:
            raise ValueError(f"Unsupported AST op: {op!r}")

    emit(node)
    return out


def _clamp_val(x: int) -> int:
    if x > _CLAMP_VAL:
        return _CLAMP_VAL
    if x < -_CLAMP_VAL:
        return -_CLAMP_VAL
    return x


def _clamp_mul(x: int) -> int:
    if x > _CLAMP_MUL:
        return _CLAMP_MUL
    if x < -_CLAMP_MUL:
        return -_CLAMP_MUL
    return x


def _c_trunc_div(a: int, b: int) -> int:
    d = 1 if b <= 0 else b
    q = abs(a) // d
    return -q if a < 0 else q


def eval_rpn_py(rpn: Sequence[Tuple[int, int]], env: Mapping[str, int]) -> int:
    """Reference RPN stack interpreter matching C++ VM and ast_dsl.eval_py() bit-for-bit."""
    vals = [int(env[name]) for name in VARS]
    stack: List[int] = []
    for op, imm in rpn:
        if op == OP_LOAD_VAR:
            stack.append(vals[imm])
        elif op == OP_PUSH_CONST:
            stack.append(int(imm))
        elif op == OP_ABS:
            a = _clamp_val(stack.pop())
            stack.append(-a if a < 0 else a)
        elif op == OP_NEG:
            stack.append(-_clamp_val(stack.pop()))
        elif op == OP_POS:
            a = _clamp_val(stack.pop())
            stack.append(a if a > 0 else 0)
        else:
            b = stack.pop()
            a = stack.pop()
            if op == OP_ADD:
                stack.append(_clamp_val(a) + _clamp_val(b))
            elif op == OP_SUB:
                stack.append(_clamp_val(a) - _clamp_val(b))
            elif op == OP_MUL:
                stack.append(_clamp_mul(a) * _clamp_mul(b))
            elif op == OP_DIV:
                stack.append(_c_trunc_div(_clamp_val(a), _clamp_val(b)))
            elif op == OP_MIN:
                stack.append(a if a < b else b)
            elif op == OP_MAX:
                stack.append(a if a > b else b)
            else:
                raise ValueError(f"Unknown RPN opcode: {op}")
    if len(stack) != 1:
        raise ValueError(f"Malformed RPN stack height: {len(stack)}")
    return stack[0]


def _make_entry(idx: int, node: Dict[str, Any]) -> Dict[str, Any]:
    canon = canonicalize(node)
    nodes, depth = ast_metrics(canon)
    uv = sorted(used_vars(canon))
    rpn = compile_ast_to_rpn(canon)
    return {
        "idx": idx,
        "rule_id": rule_id(canon),
        "ast": canon,
        "cpp_expr": to_cpp(canon),
        "expr_str": to_expr_str(canon),
        "nodes": nodes,
        "depth": depth,
        "used_vars": uv,
        "need_saddle": "saddle_milli" in uv,
        "need_intr": "intr_mid" in uv,
        "rpn": rpn,
        "rpn_len": len(rpn),
    }


def _structured_anchors() -> List[Dict[str, Any]]:
    """Curated valid AST anchors spanning all 7 variables and all 9 operators."""
    return [
        # Classic Voudouris & Tsang (1999) GLS utility
        SEED_AST,
        # Interior-weighted GLS
        binary("safe_div", binary("mul", var("duv"), binary("add", const(500), var("intr_mid"))), binary("add", const(1), var("p_cnt"))),
        # Rank-weighted GLS
        binary("safe_div", binary("mul", var("duv"), binary("add", const(10), var("rank_sum"))), binary("add", const(1), var("p_cnt"))),
        # Saddle-protected GLS
        binary("safe_div", binary("mul", var("duv"), unary("pos_part", binary("add", const(500), var("saddle_milli")))), binary("add", const(1), var("p_cnt"))),
        # Regret-violation + abs/neg/min/max coverage
        binary("safe_div", binary("add", var("duv"), binary("mul", var("reg_viol"), const(2))), binary("add", const(1), var("p_cnt"))),
        binary("sub", binary("min", var("duv"), var("nn1_min")), binary("mul", var("p_cnt"), const(100))),
        binary("max", unary("abs", var("saddle_milli")), unary("neg", binary("sub", var("nn1_min"), var("duv")))),
    ]


def _random_tree(rng: Random, max_depth: int, budget: List[int]) -> Dict[str, Any]:
    """Generate a bounded random AST consuming from budget[0] remaining nodes."""
    if max_depth <= 0 or budget[0] <= 1:
        budget[0] -= 1
        if rng.random() < 0.72:
            return var(rng.choice(VARS))
        if rng.random() < 0.85:
            return const(rng.choice(_INTERESTING_CONSTS))
        return const(rng.randint(-10000, 10000))

    roll = rng.random()
    if budget[0] >= 3 and roll < 0.62:
        budget[0] -= 1
        op = rng.choice(_BINARY_LIST)
        # Split node budget roughly evenly so trees vary across depths 1..4
        rem = budget[0]
        left_cap = rng.randint(1, max(1, rem - 1))
        left_b = [left_cap]
        a = _random_tree(rng, max_depth - 1, left_b)
        used_left = left_cap - left_b[0]
        budget[0] -= used_left
        b = _random_tree(rng, max_depth - 1, budget)
        return binary(op, a, b)
    if budget[0] >= 2 and roll < 0.82:
        budget[0] -= 1
        op = rng.choice(_UNARY_LIST)
        return unary(op, _random_tree(rng, max_depth - 1, budget))

    budget[0] -= 1
    if rng.random() < 0.78:
        return var(rng.choice(VARS))
    return const(rng.choice(_INTERESTING_CONSTS))


def generate_corpus_1024(seed: int = 20261227, target: int = 1024) -> List[Dict[str, Any]]:
    """Deterministically generate `target` unique canonical valid GLS ASTs."""
    rng = Random(seed)
    seen: set[str] = set()
    corpus: List[Dict[str, Any]] = []

    def try_add(raw: Dict[str, Any]) -> bool:
        try:
            canon = canonicalize(raw)
        except Exception:
            return False
        nodes, depth = ast_metrics(canon)
        if not (2 <= nodes <= MAX_NODES and 1 <= depth <= MAX_DEPTH):
            return False
        uv = used_vars(canon)
        if not uv:
            return False
        rid = rule_id(canon)
        if rid in seen:
            return False
        seen.add(rid)
        corpus.append(_make_entry(len(corpus), canon))
        return True

    for anchor in _structured_anchors():
        if len(corpus) >= target:
            break
        try_add(anchor)

    attempts = 0
    max_attempts = target * 200
    while len(corpus) < target and attempts < max_attempts:
        attempts += 1
        depth_cap = rng.choice((2, 3, 3, 4, 4, 4))
        node_cap = rng.randint(3, MAX_NODES)
        raw = _random_tree(rng, depth_cap, [node_cap])
        try_add(raw)

    if len(corpus) != target:
        raise RuntimeError(f"Only synthesized {len(corpus)}/{target} unique ASTs in {attempts} attempts")

    # Sanity checks on full corpus diversity
    all_vars = set()
    all_ops = set()
    for e in corpus:
        all_vars.update(e["used_vars"])
        for op, _ in e["rpn"]:
            all_ops.add(op)
    assert all_vars == set(VARS), f"Missing vars: {set(VARS) - all_vars}"
    assert set(range(11)).issubset(all_ops), f"Missing RPN ops: {set(range(11)) - all_ops}"
    return corpus


def build_test_envs(n_envs: int = 100, seed: int = 99173) -> List[Dict[str, int]]:
    """Deterministic edge-case + random environments exercising clamping, zero-div, and negatives."""
    envs: List[Dict[str, int]] = [
        {"duv": 0, "rank_sum": 0, "saddle_milli": 0, "reg_viol": 0, "intr_mid": 0, "nn1_min": 0, "p_cnt": 0},
        {"duv": 1, "rank_sum": 2, "saddle_milli": -10000, "reg_viol": 1, "intr_mid": 1000, "nn1_min": 1, "p_cnt": 0},
        {"duv": 14142, "rank_sum": 126, "saddle_milli": 10000, "reg_viol": 28000, "intr_mid": 500, "nn1_min": 5000, "p_cnt": 50},
        {"duv": 999999999, "rank_sum": 128, "saddle_milli": -9999, "reg_viol": 999999999, "intr_mid": 999, "nn1_min": 50000, "p_cnt": 100},
        {"duv": 5000, "rank_sum": 64, "saddle_milli": -1, "reg_viol": 0, "intr_mid": 0, "nn1_min": 2500, "p_cnt": 1},
        {"duv": 2500000000, "rank_sum": 2, "saddle_milli": 2500000000, "reg_viol": 0, "intr_mid": 1000, "nn1_min": 2500000000, "p_cnt": 0},
    ]
    rng = Random(seed)
    while len(envs) < n_envs:
        if rng.random() < 0.2:
            envs.append({
                "duv": rng.choice((-10000, -1, 0, 1, 500, 100000, 3_000_000_000)),
                "rank_sum": rng.choice((-5, 0, 2, 10, 64, 128)),
                "saddle_milli": rng.randint(-10000, 10000),
                "reg_viol": rng.choice((-10, 0, 50, 2000, 20000)),
                "intr_mid": rng.randint(0, 1000),
                "nn1_min": rng.choice((0, 1, 200, 5000, 20000)),
                "p_cnt": rng.choice((-2, 0, 1, 3, 10, 200)),
            })
        else:
            envs.append({
                "duv": rng.randint(1, 14000),
                "rank_sum": rng.randint(2, 126),
                "saddle_milli": rng.randint(-10000, 10000),
                "reg_viol": rng.randint(0, 12000),
                "intr_mid": rng.randint(0, 1000),
                "nn1_min": rng.randint(1, 3000),
                "p_cnt": rng.randint(0, 25),
            })
    return envs[:n_envs]


def verify_rpn_parity(corpus: Sequence[Dict[str, Any]], n_envs: int = 100) -> int:
    """Verify eval_rpn_py(rpn, env) == eval_py(ast, env) across all ASTs and n_envs."""
    envs = build_test_envs(n_envs=n_envs)
    checks = 0
    for entry in corpus:
        ast_node = entry["ast"]
        rpn = entry["rpn"]
        for env in envs:
            a = eval_py(ast_node, env)
            b = eval_rpn_py(rpn, env)
            if a != b:
                raise AssertionError(
                    f"RPN mismatch on idx={entry['idx']} ({entry['expr_str']}): "
                    f"eval_py={a}, eval_rpn_py={b}, env={env}"
                )
            checks += 1
    return checks


def build_32_maps() -> List[Tuple[int, List[Tuple[int, int]], List[List[int]]]]:
    """Reuse EXP-007 training maps only (u64: 1400..1415, c64: 1416..1431; n=64)."""
    u_maps = gen_cases(1400, 16, 64, "uniform")
    c_maps = gen_cases(1416, 16, 64, "clusters")
    return u_maps + c_maps


def write_raw_dataset_bin(maps: Sequence[Tuple[int, List[Tuple[int, int]], List[List[int]]]], path: Path) -> None:
    """Write compact little-endian int32 raw dataset: count, then [seed, n, px[64], py[64], dmat[64][64]]."""
    buf = bytearray()
    buf.extend(struct.pack("<i", len(maps)))
    for seed, pts, dist in maps:
        n = len(pts)
        if n != 64:
            raise ValueError(f"EXP-010 expects n=64 maps, got n={n}")
        buf.extend(struct.pack("<ii", seed, n))
        buf.extend(struct.pack("<64i", *(x for x, _ in pts)))
        buf.extend(struct.pack("<64i", *(y for _, y in pts)))
        for row in dist:
            buf.extend(struct.pack("<64i", *row))
    path.write_bytes(bytes(buf))


def write_rpn_bundle_bin(entries: Sequence[Dict[str, Any]], path: Path) -> None:
    """Write binary RPN bytecode bundle for native C++ VM:
    int32 count; for each prog: int32 idx, int32 need_saddle, int32 len, int32 pad;
    then len * (int32 op, int32 pad, int64 imm).
    """
    buf = bytearray()
    buf.extend(struct.pack("<i", len(entries)))
    for e in entries:
        rpn = e["rpn"]
        buf.extend(struct.pack("<iiii", int(e["idx"]), 1 if e["need_saddle"] else 0, len(rpn), 0))
        for op, imm in rpn:
            buf.extend(struct.pack("<iiq", int(op), 0, int(imm)))
    path.write_bytes(bytes(buf))


def corpus_summary(corpus: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    depth_hist: Dict[int, int] = {}
    node_hist: Dict[int, int] = {}
    var_freq: Dict[str, int] = {v: 0 for v in VARS}
    n_saddle = 0
    n_intr = 0
    rpn_lens: List[int] = []
    for e in corpus:
        depth_hist[e["depth"]] = depth_hist.get(e["depth"], 0) + 1
        node_hist[e["nodes"]] = node_hist.get(e["nodes"], 0) + 1
        for v in e["used_vars"]:
            var_freq[v] += 1
        if e["need_saddle"]:
            n_saddle += 1
        if e["need_intr"]:
            n_intr += 1
        rpn_lens.append(e["rpn_len"])
    return {
        "count": len(corpus),
        "unique_rule_ids": len({e["rule_id"] for e in corpus}),
        "need_saddle_count": n_saddle,
        "need_intr_count": n_intr,
        "depth_hist": {str(k): depth_hist[k] for k in sorted(depth_hist)},
        "node_hist": {str(k): node_hist[k] for k in sorted(node_hist)},
        "var_freq": var_freq,
        "rpn_len_min": min(rpn_lens),
        "rpn_len_max": max(rpn_lens),
        "rpn_len_mean": round(sum(rpn_lens) / len(rpn_lens), 2),
        "sample_exprs": [
            {"idx": e["idx"], "rule_id": e["rule_id"], "expr": e["expr_str"], "need_saddle": e["need_saddle"]}
            for e in corpus[:12]
        ],
    }
