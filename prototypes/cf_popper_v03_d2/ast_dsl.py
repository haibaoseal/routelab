"""Restricted JSON AST DSL for Guided Local Search (GLS) edge-utility functions.

Target signature in C++ template:
    candidate_gls_utility(duv, rank_sum, saddle_milli, reg_viol, intr_mid, nn1_min, p_cnt)

Design invariants (RouteLab Blueprint & CF-Popper v0.3):
- Strictly bounded tree depth (<= 4, leaf depth = 0) and node count (<= 11).
- Whitelisted pure integer & safe-division operators; no loops, no pointers, no allocations,
  no syscalls, no undefined behavior (overflow-clamped int64_t helpers in C++).
- Algebraic canonicalization + commutative child sorting + SHA-256 rule_id deduplication.
- Exact Python reference interpreter matching C++ truncating-toward-zero integer semantics.
"""
from __future__ import annotations

from hashlib import sha256
import json
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Tuple

VARS: Tuple[str, ...] = (
    "duv",
    "rank_sum",
    "saddle_milli",
    "reg_viol",
    "intr_mid",
    "nn1_min",
    "p_cnt",
)
VAR_SET: FrozenSet[str] = frozenset(VARS)

UNARY_OPS: FrozenSet[str] = frozenset({"abs", "neg", "pos_part"})
BINARY_OPS: FrozenSet[str] = frozenset({"add", "sub", "mul", "safe_div", "min", "max"})
COMMUTATIVE_OPS: FrozenSet[str] = frozenset({"add", "mul", "min", "max"})

MAX_DEPTH: int = 4
MAX_NODES: int = 11
CONST_MIN: int = -10000
CONST_MAX: int = 10000

_CLAMP_MUL: int = 2_000_000_000
_CLAMP_VAL: int = 4_000_000_000_000_000_000


class AstValidationError(ValueError):
    """Raised when a proposed JSON AST violates schema, bounds, or operator whitelist."""


# --- Constructors ---

def var(name: str) -> Dict[str, Any]:
    return {"op": "var", "name": name}


def const(val: int) -> Dict[str, Any]:
    return {"op": "const", "val": int(val)}


def unary(op: str, a: Dict[str, Any]) -> Dict[str, Any]:
    return {"op": op, "a": a}


def binary(op: str, a: Dict[str, Any], b: Dict[str, Any]) -> Dict[str, Any]:
    return {"op": op, "a": a, "b": b}


# Canonical initial seed rule: Classic Voudouris & Tsang (1999) GLS utility
#   (duv * 1000) / (1 + p_cnt)
SEED_AST: Dict[str, Any] = binary(
    "safe_div",
    binary("mul", var("duv"), const(1000)),
    binary("add", const(1), var("p_cnt")),
)


# --- Exact integer arithmetic matching C++ s_* helpers ---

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


def _eval_unary_int(op: str, a: int) -> int:
    a = _clamp_val(a)
    if op == "abs":
        return -a if a < 0 else a
    if op == "neg":
        return -a
    if op == "pos_part":
        return a if a > 0 else 0
    raise AstValidationError(f"unknown unary op: {op}")


def _eval_binary_int(op: str, a: int, b: int) -> int:
    if op == "add":
        return _clamp_val(a) + _clamp_val(b)
    if op == "sub":
        return _clamp_val(a) - _clamp_val(b)
    if op == "mul":
        return _clamp_mul(a) * _clamp_mul(b)
    if op == "safe_div":
        return _c_trunc_div(_clamp_val(a), _clamp_val(b))
    if op == "min":
        return a if a < b else b
    if op == "max":
        return a if a > b else b
    raise AstValidationError(f"unknown binary op: {op}")


# --- Validation & Metrics ---

def ast_metrics(node: Any) -> Tuple[int, int]:
    """Validate structure and return (node_count, max_depth). Raises AstValidationError."""
    if type(node) is not dict:
        raise AstValidationError("AST node must be a dict")
    op = node.get("op")
    if type(op) is not str:
        raise AstValidationError("AST node missing string 'op'")

    if op == "var":
        if set(node.keys()) != {"op", "name"}:
            raise AstValidationError(f"extra/missing keys in var node: {sorted(node.keys())}")
        name = node["name"]
        if type(name) is not str or name not in VAR_SET:
            raise AstValidationError(f"disallowed var: {name!r}")
        return 1, 0

    if op == "const":
        if set(node.keys()) != {"op", "val"}:
            raise AstValidationError(f"extra/missing keys in const node: {sorted(node.keys())}")
        val = node["val"]
        if type(val) is not int or not (CONST_MIN <= val <= CONST_MAX):
            raise AstValidationError(f"const out of bounds [{CONST_MIN}, {CONST_MAX}]: {val!r}")
        return 1, 0

    if op in UNARY_OPS:
        if set(node.keys()) != {"op", "a"}:
            raise AstValidationError(f"extra/missing keys in unary {op}: {sorted(node.keys())}")
        cnt, dep = ast_metrics(node["a"])
        return 1 + cnt, 1 + dep

    if op in BINARY_OPS:
        if set(node.keys()) != {"op", "a", "b"}:
            raise AstValidationError(f"extra/missing keys in binary {op}: {sorted(node.keys())}")
        ca, da = ast_metrics(node["a"])
        cb, db = ast_metrics(node["b"])
        return 1 + ca + cb, 1 + (da if da > db else db)

    raise AstValidationError(f"disallowed op: {op!r}")


def validate_ast(node: Any) -> Tuple[int, int]:
    """Validate schema, whitelist, depth <= MAX_DEPTH, nodes <= MAX_NODES."""
    nodes, depth = ast_metrics(node)
    if depth > MAX_DEPTH:
        raise AstValidationError(f"AST depth {depth} exceeds MAX_DEPTH={MAX_DEPTH}")
    if nodes > MAX_NODES:
        raise AstValidationError(f"AST nodes {nodes} exceeds MAX_NODES={MAX_NODES}")
    return nodes, depth


def used_vars(node: Dict[str, Any]) -> FrozenSet[str]:
    op = node["op"]
    if op == "var":
        return frozenset((node["name"],))
    if op == "const":
        return frozenset()
    if op in UNARY_OPS:
        return used_vars(node["a"])
    return used_vars(node["a"]) | used_vars(node["b"])


# --- Canonicalization & Hashing ---

def _compact_json(node: Dict[str, Any]) -> str:
    return json.dumps(node, sort_keys=True, separators=(",", ":"))


def _canon_inner(node: Dict[str, Any]) -> Dict[str, Any]:
    op = node["op"]
    if op == "var":
        return {"op": "var", "name": node["name"]}
    if op == "const":
        return {"op": "const", "val": int(node["val"])}

    if op in UNARY_OPS:
        a = _canon_inner(node["a"])
        if a["op"] == "const":
            v = _eval_unary_int(op, a["val"])
            if CONST_MIN <= v <= CONST_MAX:
                return const(v)
        if op == "neg" and a["op"] == "neg":
            return a["a"]
        if op == "abs" and a["op"] in ("abs", "neg"):
            return _canon_inner(unary("abs", a["a"]))
        if op == "pos_part" and a["op"] == "pos_part":
            return a
        return {"op": op, "a": a}

    # Binary op
    a = _canon_inner(node["a"])
    b = _canon_inner(node["b"])

    # Constant folding when result stays inside valid constant range
    if a["op"] == "const" and b["op"] == "const":
        v = _eval_binary_int(op, a["val"], b["val"])
        if CONST_MIN <= v <= CONST_MAX:
            return const(v)

    # Commutative canonical ordering
    if op in COMMUTATIVE_OPS:
        if _compact_json(a) > _compact_json(b):
            a, b = b, a

    if op == "add":
        if a["op"] == "const" and a["val"] == 0:
            return b
        if b["op"] == "const" and b["val"] == 0:
            return a
    elif op == "sub":
        if b["op"] == "const" and b["val"] == 0:
            return a
        if a["op"] == "const" and a["val"] == 0:
            return _canon_inner(unary("neg", b))
        if _compact_json(a) == _compact_json(b):
            return const(0)
    elif op == "mul":
        if (a["op"] == "const" and a["val"] == 0) or (b["op"] == "const" and b["val"] == 0):
            return const(0)
        if a["op"] == "const" and a["val"] == 1:
            return b
        if b["op"] == "const" and b["val"] == 1:
            return a
        if a["op"] == "const" and a["val"] == -1:
            return _canon_inner(unary("neg", b))
        if b["op"] == "const" and b["val"] == -1:
            return _canon_inner(unary("neg", a))
    elif op == "safe_div":
        if a["op"] == "const" and a["val"] == 0:
            return const(0)
        if b["op"] == "const" and b["val"] <= 1:
            return a
    elif op == "min":
        if _compact_json(a) == _compact_json(b):
            return a
    elif op == "max":
        if _compact_json(a) == _compact_json(b):
            return a
        if a["op"] == "const" and a["val"] == 0:
            return _canon_inner(unary("pos_part", b))
        if b["op"] == "const" and b["val"] == 0:
            return _canon_inner(unary("pos_part", a))

    return {"op": op, "a": a, "b": b}


def canonicalize(node: Dict[str, Any]) -> Dict[str, Any]:
    """Validate raw AST, then apply canonical simplification and re-validate."""
    validate_ast(node)
    canon = _canon_inner(node)
    validate_ast(canon)
    return canon


def canonical_json(node: Dict[str, Any]) -> str:
    return _compact_json(canonicalize(node))


def rule_id(node: Dict[str, Any]) -> str:
    """16-hex deterministic SHA-256 prefix of the canonicalized AST."""
    return sha256(canonical_json(node).encode("utf8")).hexdigest()[:16]


def rule_sha256(node: Dict[str, Any]) -> str:
    return sha256(canonical_json(node).encode("utf8")).hexdigest()


# --- Codegen & Pretty-Printing ---

_CPP_UNARY = {"abs": "s_abs", "neg": "s_neg", "pos_part": "s_pos"}
_CPP_BINARY = {
    "add": "s_add",
    "sub": "s_sub",
    "mul": "s_mul",
    "safe_div": "s_div",
    "min": "s_min",
    "max": "s_max",
}


def to_cpp(node: Dict[str, Any]) -> str:
    """Emit UB-free C++ int64_t expression for a validated AST."""
    op = node["op"]
    if op == "var":
        return f"int64_t({node['name']})"
    if op == "const":
        return f"int64_t({int(node['val'])}LL)"
    if op in UNARY_OPS:
        return f"{_CPP_UNARY[op]}({to_cpp(node['a'])})"
    if op in BINARY_OPS:
        return f"{_CPP_BINARY[op]}({to_cpp(node['a'])}, {to_cpp(node['b'])})"
    raise AstValidationError(f"cannot emit C++ for op {op!r}")


def to_expr_str(node: Dict[str, Any]) -> str:
    op = node["op"]
    if op == "var":
        return node["name"]
    if op == "const":
        return str(int(node["val"]))
    if op == "abs":
        return f"abs({to_expr_str(node['a'])})"
    if op == "neg":
        return f"(-{to_expr_str(node['a'])})"
    if op == "pos_part":
        return f"pos({to_expr_str(node['a'])})"
    a_s, b_s = to_expr_str(node["a"]), to_expr_str(node["b"])
    sym = {"add": "+", "sub": "-", "mul": "*", "safe_div": "/"}
    if op in sym:
        return f"({a_s} {sym[op]} {b_s})"
    return f"{op}({a_s}, {b_s})"


def eval_py(node: Dict[str, Any], env: Mapping[str, int]) -> int:
    op = node["op"]
    if op == "var":
        return int(env[node["name"]])
    if op == "const":
        return int(node["val"])
    if op in UNARY_OPS:
        return _eval_unary_int(op, eval_py(node["a"], env))
    if op in BINARY_OPS:
        return _eval_binary_int(op, eval_py(node["a"], env), eval_py(node["b"], env))
    raise AstValidationError(f"unknown op: {op}")


# --- Tree Navigation Helpers (shared by all proposer arms) ---

def iter_paths(node: Dict[str, Any], path: Tuple[str, ...] = ()) -> List[Tuple[Tuple[str, ...], Dict[str, Any], int]]:
    """Return list of (path, subnode, depth_from_root) for every node in the tree."""
    out = [(path, node, len(path))]
    op = node["op"]
    if op in UNARY_OPS:
        out.extend(iter_paths(node["a"], path + ("a",)))
    elif op in BINARY_OPS:
        out.extend(iter_paths(node["a"], path + ("a",)))
        out.extend(iter_paths(node["b"], path + ("b",)))
    return out


def replace_at(node: Dict[str, Any], path: Tuple[str, ...], replacement: Dict[str, Any]) -> Dict[str, Any]:
    """Immutably replace the subtree at `path` with `replacement`."""
    if not path:
        return replacement
    head, tail = path[0], path[1:]
    out = dict(node)
    out[head] = replace_at(node[head], tail, replacement)
    return out


def clone_ast(node: Dict[str, Any]) -> Dict[str, Any]:
    op = node["op"]
    if op == "var":
        return {"op": "var", "name": node["name"]}
    if op == "const":
        return {"op": "const", "val": int(node["val"])}
    if op in UNARY_OPS:
        return {"op": op, "a": clone_ast(node["a"])}
    return {"op": op, "a": clone_ast(node["a"]), "b": clone_ast(node["b"])}
