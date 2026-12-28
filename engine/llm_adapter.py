"""Offline-only implementation of a budgeted, replayable JSON-AST boundary.

Provider contract: quote() must be a local upper bound including all input,
output, reasoning and fees. complete() must enforce that provider-side limit
without retries. An unbounded provider cannot participate. No credentials here.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
from random import Random
from time import perf_counter_ns
from typing import Protocol

from engine.obfuscated_routing import ALIASES, ANON
from prototypes.cf_popper_v03_d2 import ast_dsl as dsl

ARMS = ("Random_AST", "Scalar_Evo", "Verbal_Reflection", "Telemetry_NoFalsif", "BR_CF_Falsified")
SCHEMA = {
    "task": "Return a single integer expression tree. Larger output gives higher priority. Minimize final cost.",
    "nodes": [{"op": "var", "name": "one listed field"}, {"op": "const", "val": "integer -10000..10000"},
              {"op": "unary", "a": "tree"}, {"op": "binary", "a": "tree", "b": "tree"}],
    "fields": ALIASES, "unary": sorted(dsl.UNARY_OPS), "binary": sorted(dsl.BINARY_OPS),
    "safe_div": "truncate toward zero with divisor at least 1",
    "max_nodes": dsl.MAX_NODES, "max_depth": dsl.MAX_DEPTH, "output": "JSON only, no extra fields"
}
DECODE = {v: k for k, v in ANON.items()}


def encode(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return sha256(encode(value).encode()).hexdigest()


def _strict(text):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate field")
        return obj

    def reject(_):
        raise ValueError("non-integer number")
    return json.loads(text, object_pairs_hook=unique, parse_constant=reject, parse_float=reject)


def _translate(node, names, depth=0):
    if type(node) is not dict or depth > dsl.MAX_DEPTH or type(node.get("op")) is not str:
        raise ValueError("invalid tree")
    out = node.copy()
    if node["op"] == "var":
        name = node.get("name")
        if type(name) is not str or name not in names:
            raise ValueError("unlisted field")
        out["name"] = names[name]
    for k in ("a", "b"):
        if k in node:
            out[k] = _translate(node[k], names, depth+1)
    return out


def parse_ast(text):
    if type(text) is not str or not 1 <= len(text.encode("utf8")) <= 4096:
        raise ValueError("invalid response size")
    try:
        return dsl.canonicalize(_translate(_strict(text), DECODE))
    except RecursionError as exc:
        raise ValueError("tree too deep") from exc


def anonymous(ast):
    return _translate(dsl.canonicalize(ast), ANON)


class BudgetExceeded(RuntimeError):
    pass


class ReplayError(RuntimeError):
    pass


def _usd(value):
    if type(value) not in (int, str, Decimal):
        raise ValueError("use exact USD, not binary floats")
    try:
        amount = Decimal(value)
        if not amount.is_finite() or not 0 <= amount <= 10**9 or amount.as_tuple().exponent < -9:
            raise ValueError("invalid USD")
        return amount
    except InvalidOperation as exc:
        raise ValueError("invalid USD") from exc


@dataclass(frozen=True)
class Charge:
    tokens: int
    usd: Decimal

    def __post_init__(self):
        if type(self.tokens) is not int or self.tokens < 0:
            raise ValueError("invalid token count")
        object.__setattr__(self, "usd", _usd(self.usd))

    def data(self):
        return {"tokens": self.tokens, "usd": str(self.usd)}


@dataclass(frozen=True)
class Budget:
    max_calls: int
    max_tokens: int
    max_usd: Decimal

    def __post_init__(self):
        if any(type(x) is not int or x < 0 for x in (self.max_calls, self.max_tokens)):
            raise ValueError("invalid limits")
        object.__setattr__(self, "max_usd", _usd(self.max_usd))

    def data(self):
        return {"max_calls": self.max_calls, "max_tokens": self.max_tokens, "max_usd": str(self.max_usd)}

    def check(self, calls, tokens, usd):
        if calls > self.max_calls or tokens > self.max_tokens or usd > self.max_usd:
            raise BudgetExceeded("call, token or USD cap would be exceeded")


@dataclass(frozen=True)
class Reply:
    text: str
    usage: Charge


class Adapter(Protocol):
    identity: str

    def quote(self, prompt: str, output_limit: int) -> Charge: ...
    def complete(self, prompt: str, output_limit: int) -> Reply: ...


class MockReplayAdapter:
    """Pure deterministic proposals or supplied fixtures. One UTF-8 byte per mock token."""
    def __init__(self, fixtures=None):
        self.fixtures = None if fixtures is None else tuple(fixtures)
        self.identity = "offline-v1-" + digest(self.fixtures)
        self.calls = 0

    def quote(self, prompt, output_limit):
        return Charge(len(prompt.encode()) + output_limit, 0)

    def complete(self, prompt, output_limit):
        self.calls += 1
        request = json.loads(prompt)
        i = request["step"]
        text = self.fixtures[i] if self.fixtures is not None else encode(self._propose(request))
        if len(text.encode()) > output_limit:
            raise ValueError("mock output too long")
        return Reply(text, Charge(len(prompt.encode()) + len(text.encode()), 0))

    @staticmethod
    def _propose(request):
        # Same generator in all arms. Only the supplied observations differ.
        # No map, solution, internal feature name, hidden label or arm ID.
        i = request["step"]
        rng = Random(request["stream"] + "/" + str(i))
        info = request["feedback"]
        field = rng.choice(ALIASES)
        parent = info.get("parent")
        if parent:
            used = [x for x in ALIASES if x in encode(parent)]
            if used and info["score"] <= 0:
                field = rng.choice(used)
        if "reflection" in info:
            field = ALIASES[(ALIASES.index(field) + (1 if "diversify" in info["reflection"] else 2)) % 7]
        if "telemetry" in info:
            field = max(info["telemetry"], key=lambda k: (abs(info["telemetry"][k]), k))
        if "test" in info and info["test"]["rank"] == "Univariate_Null":
            field = rng.choice([x for x in ALIASES if x != field])
        var = lambda name: {"op": "var", "name": name}
        term = var(field)
        if parent and parent["op"] == "var":
            term = {"op": "add", "a": term, "b": parent}
        elif parent and "a" in parent:
            term = {"op": "add", "a": term, "b": var(rng.choice([x for x in ALIASES if x in encode(parent)] or ALIASES))}
        if i == 0:
            return term
        op = ("add", "sub", "mul", "safe_div")[i % 4]
        return {"op": op, "a": term,
                "b": {"op": "add", "a": var(rng.choice(ALIASES)),
                      "b": {"op": "const", "val": 1 + i}}}


class Journal:
    """Single writer, append + fsync. Torn lines, changed config and edits fail closed."""
    def __init__(self, path, config):
        self.path, self.config = Path(path), config

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = self.path.open("a+b")
        self.records, self.head = {}, "0"*64
        try:
            fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.file.seek(0)
            for line in self.file:
                if not line.endswith(b"\n"):
                    raise ReplayError("partial history record")
                row = json.loads(line)
                if row["key"] in self.records or row["prev"] != self.head:
                    raise ReplayError("history ordering mismatch")
                h = row.pop("hash")
                if h != digest(row) or line != (encode(dict(row, hash=h))+"\n").encode():
                    raise ReplayError("history checksum mismatch")
                self.head, self.records[row["key"]] = h, row["data"]
            if self.records and next(iter(self.records)) != "config":
                raise ReplayError("missing config")
            self.commit("config", self.config)
            return self
        except BaseException:
            self.file.close()
            raise

    def commit(self, key, data):
        data = json.loads(encode(data))
        if key in self.records:
            if encode(self.records[key]) != encode(data):
                raise ReplayError("replay or configuration mismatch: " + key)
            return self.records[key]
        row = {"key": key, "prev": self.head, "data": data}
        h = digest(row)
        self.file.write((encode(dict(row, hash=h))+"\n").encode())
        self.file.flush()
        os.fsync(self.file.fileno())
        self.head, self.records[key] = h, data
        return data

    def __exit__(self, *exc):
        self.file.close()


class Gateway:
    """Reserve worst case before dispatch. An unanswered reservation blocks replay."""
    def __init__(self, journal, adapter, budget, global_budget, output_limit=1024):
        if type(output_limit) is not int or not 1 <= output_limit <= 4096:
            raise ValueError("invalid output limit")
        self.journal, self.adapter = journal, adapter
        self.budget, self.global_budget, self.limit = budget, global_budget, output_limit
        journal.commit("limits", {"arm": budget.data(), "total": global_budget.data(),
                                  "adapter": adapter.identity, "output_limit": output_limit})
        for key in journal.records:
            if key.startswith("reserve/"):
                reply = journal.records.get(key.replace("reserve/", "response/", 1))
                if not reply or reply["status"] == "overrun":
                    raise ReplayError("unsettled or out-of-contract call, reconcile before continuing")

    def usage(self, arm=None):
        total = {"calls": 0, "tokens": 0, "usd": Decimal(0)}
        for key, row in self.journal.records.items():
            if not key.startswith("reserve/") or (arm and row["arm"] != arm):
                continue
            settled = self.journal.records.get(key.replace("reserve/", "response/", 1))
            cost = row["quote"] if not settled else settled["usage"]
            total["calls"] += 1
            total["tokens"] += cost["tokens"]
            total["usd"] += _usd(cost["usd"])
        return total

    def request(self, arm, step, prompt):
        if arm not in ARMS or type(step) is not int or step < 0:
            raise ValueError("invalid arm or step")
        records = self.journal.records
        ref = f"{arm}/{step}"
        reserve, response = "reserve/"+ref, "response/"+ref
        if reserve in records:
            if prompt != records[reserve]["prompt"] or response not in records:
                raise ReplayError("different prompt or unresolved reservation")
            if records[response]["status"] == "overrun":
                raise ReplayError("adapter exceeded reservation")
            return records[response]
        settled = {k.removeprefix("response/") for k, v in records.items()
                   if k.startswith("response/") and v["status"] != "overrun"}
        if any(k.startswith("reserve/") and k.removeprefix("reserve/") not in settled for k in records):
            raise ReplayError("pending charge")
        quote = self.adapter.quote(prompt, self.limit)
        if not isinstance(quote, Charge) or quote.tokens < self.limit:
            raise ValueError("upper bound must include output limit")
        for group, cap in ((arm, self.budget), (None, self.global_budget)):
            used = self.usage(group)
            cap.check(used["calls"]+1, used["tokens"]+quote.tokens, used["usd"]+quote.usd)
        self.journal.commit(reserve, {"arm": arm, "quote": quote.data(), "prompt": prompt})
        started = perf_counter_ns()
        try:
            reply = self.adapter.complete(prompt, self.limit)
            if type(reply) is not Reply or not isinstance(reply.usage, Charge):
                raise ValueError("invalid response accounting")
        except Exception:
            # Unknown consumption is charged in full. Do not persist provider exception text.
            return self.journal.commit(response, {"status": "error", "usage": quote.data(),
                                                  "duration_ns": perf_counter_ns()-started})
        row = {"duration_ns": perf_counter_ns()-started, "usage": reply.usage.data()}
        if reply.usage.tokens > quote.tokens or reply.usage.usd > quote.usd:
            self.journal.commit(response, dict(row, status="overrun"))
            raise BudgetExceeded("provider violated upper bound, halted")
        try:
            ast = parse_ast(reply.text)
        except (ValueError, TypeError):
            return self.journal.commit(response, dict(row, status="invalid"))
        tree = anonymous(ast)
        rule = digest(tree)
        duplicate = any(k.startswith("response/"+arm+"/") and v.get("rule") == rule
                        for k, v in records.items())
        return self.journal.commit(response, dict(row, status="duplicate" if duplicate else "ok",
                                                  tree=tree, rule=rule))
