"""Screen paired scheduling results before any live experiment. Standard library only."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

if __package__:
    from . import shadow_check, shadow_check_borrow, verify_summary
else:
    import shadow_check
    import shadow_check_borrow
    import verify_summary

ROOT = Path(__file__).resolve().parents[1]
HEADER = ["cluster", "queue", "job_id", "submit_s", "end_s", "start_s"]


@dataclass(frozen=True)
class Limits:
    delayed_bp: int
    over_hour_bp: int
    max_delay_s: int

    def __post_init__(self):
        if not (
            0 <= self.over_hour_bp <= self.delayed_bp <= 10000 and self.max_delay_s >= 0
        ):
            raise ValueError(
                "limits must satisfy 0 <= over-hour <= delayed <= 10000 bp and delay >= 0"
            )


def p99(hist):
    rank = (sum(hist.values()) * 99 + 99) // 100
    for sec, count in sorted(hist.items()):
        rank -= count
        if rank <= 0:
            return sec
    raise ValueError("empty cohort")


@dataclass
class Cohort:
    end: int
    times: tuple = field(default_factory=lambda: (Counter(), Counter()))
    by_queue: Counter = field(default_factory=Counter)
    stopped: list = field(default_factory=lambda: [0, 0])
    delayed: int = 0
    over_hour: int = 0
    longest: int = 0

    def add(self, queue, submit, end, base, new):
        if end != self.end or not (
            0 <= submit < end and submit <= base <= end and submit <= new <= end
        ):
            raise ValueError("inconsistent window or invalid timestamp")
        for i, start in enumerate((base, new)):
            self.stopped[i] += int(start == end)
            self.times[i][start - submit] += 1
        diff = new - base
        self.by_queue[queue] += diff
        self.delayed += int(diff > 0)
        self.over_hour += int(diff > 3600)
        self.longest = max(self.longest, diff)

    def stats(self):
        original, trial = self.times

        def total(hist):
            return sum(t * n for t, n in hist.items())

        return dict(
            jobs=sum(original.values()),
            queues=len(self.by_queue),
            baseline_s=total(original),
            wait_s=total(trial),
            baseline_p99_s=p99(original),
            p99_s=p99(trial),
            baseline_unstarted=self.stopped[0],
            unstarted=self.stopped[1],
            delayed=self.delayed,
            over_hour=self.over_hour,
            max_delay_s=self.longest,
            queues_worse=sum(d > 0 for d in self.by_queue.values()),
        )


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        if next(reader, None) != HEADER:
            raise ValueError("expected CSV columns: " + ",".join(HEADER))
        previous = None
        for row in reader:
            if len(row) != len(HEADER) or any(not x or x.strip() != x for x in row[:3]):
                raise ValueError(f"malformed IDs or columns on line {reader.line_num}")
            # Key does not include the queue. A job moving queues must fail the pairing.
            key = row[0], row[2]
            if previous is not None and key <= previous:
                raise ValueError(f"duplicate or unsorted job on line {reader.line_num}")
            previous = key
            if any(
                not (v.isascii() and v.isdecimal())
                for v in row[3:5] + ([row[5]] if row[5] else [])
            ):
                raise ValueError(f"invalid seconds on line {reader.line_num}")
            submit, end = map(int, row[3:5])
            yield key, row[1], submit, end, int(row[5]) if row[5] else end


def paired_rows(base, new):
    """Yield matching rows without exposing job IDs in errors or reports."""
    from itertools import zip_longest

    for line, (a, b) in enumerate(zip_longest(rows(base), rows(new)), start=2):
        if a is None or b is None or a[:4] != b[:4]:
            raise ValueError(
                f"job cohort, queue, arrival or observation window changed at record {line}"
            )
        (cluster, _), queue, submit, end, start = a
        yield cluster, queue, submit, end, start, b[4]


def pair_csv(base, new):
    cohorts = {}
    for cluster, queue, submit, end, start, candidate in paired_rows(base, new):
        if cluster not in cohorts:
            cohorts[cluster] = Cohort(end)
        cohorts[cluster].add(queue, submit, end, start, candidate)
    if not cohorts:
        raise ValueError("empty cohort")
    return {key: group.stats() for key, group in cohorts.items()}


def from_replay(folder, rule):
    meta, _, jobs = shadow_check.world(folder)
    digests, _, cols = shadow_check_borrow.outputs(folder, len(jobs))
    check = json.loads((folder / "validation.json").read_bytes())
    if check["sha256"] != digests or any(
        check[k] is not True
        for k in ("compiler_outputs_equal", "matches_no_borrowing", "zero_overhang")
    ):
        raise ValueError("replay validation record mismatch")
    agg = Cohort(meta["end"])
    for job, a, b in zip(jobs, cols["fit_0"], cols[rule], strict=True):
        if job.role == 2:
            agg.add(job.pool, job.submit, meta["end"], a, b)
    return agg.stats()


def published(rule, replay_root=None):
    verify_summary.verify()
    data = json.loads((ROOT / "results/summary.json").read_bytes())
    if rule == "fit_0" or rule not in shadow_check_borrow.POLICIES:
        raise ValueError("choose a published alternative to fit_0")
    groups = {}
    for name, group in sorted(data["stable"].items()):
        a, b = (group["policies"][k] for k in ("fit_0", rule))
        groups[name] = dict(
            jobs=group["n"],
            queues=group["vc"],
            baseline_s=a["total_s"],
            wait_s=b["total_s"],
            baseline_p99_s=a["p99_s"],
            p99_s=b["p99_s"],
            baseline_unstarted=a["not_started"],
            unstarted=b["not_started"],
            delayed=b["worse"],
            over_hour=b["harmed_over_1h"],
            max_delay_s=b["max_harm_s"],
            queues_worse=b["pools_worse"],
        )
        if replay_root is not None:
            measured = from_replay(replay_root / ("helios_" + name.lower()), rule)
            if groups[name] != measured:
                raise ValueError(
                    f"paired replay differs from published totals for {name}"
                )
    return groups


def decide(groups, limits):
    if not groups:
        raise ValueError("empty comparison")
    rejected = {}
    for name, row in groups.items():
        n = row["jobs"]
        if (
            any(type(x) is not int or x < 0 for x in row.values())
            or not n
            or not 0 <= row["over_hour"] <= row["delayed"] <= n
            or max(row["baseline_unstarted"], row["unstarted"]) > n
            or row["queues_worse"] > row["queues"]
            or not 1 <= row["queues"] <= n
            or bool(row["max_delay_s"]) != bool(row["delayed"])
            or (row["max_delay_s"] > 3600) != bool(row["over_hour"])
        ):
            raise ValueError("inconsistent cohort counters")
        # Integer arithmetic avoids passing a rounded rate at the threshold.
        failures = dict(
            total_wait=row["wait_s"] > row["baseline_s"],
            p99=row["p99_s"] > row["baseline_p99_s"],
            unstarted=row["unstarted"] > row["baseline_unstarted"],
            queue_regression=row["queues_worse"] > 0,
            delayed=row["delayed"] * 10000 > n * limits.delayed_bp,
            over_hour=row["over_hour"] * 10000 > n * limits.over_hour_bp,
            max_delay=row["max_delay_s"] > limits.max_delay_s,
        )
        if any(failures.values()):
            rejected[name] = [key for key, failed in failures.items() if failed]
    sums = {
        k: sum(g[k] for g in groups.values())
        for k in (
            "jobs",
            "queues",
            "baseline_s",
            "wait_s",
            "baseline_unstarted",
            "unstarted",
            "delayed",
            "over_hour",
            "queues_worse",
        )
    }
    sums["max_delay_s"] = max(g["max_delay_s"] for g in groups.values())
    gain = sums["baseline_s"] - sums["wait_s"]
    return dict(
        schema="wait-gate-1",
        decision="hold" if rejected or gain <= 0 else "review",
        limits=asdict(limits),
        saved_s=gain,
        no_net_gain=gain <= 0,
        totals=sums,
        failed_checks=rejected,
        clusters=groups,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--published", metavar="RULE")
    mode.add_argument("--pair", nargs=2, type=Path, metavar=("BASELINE", "CANDIDATE"))
    parser.add_argument(
        "--replay-root",
        type=Path,
        help="directory containing four stable replay folders",
    )
    parser.add_argument("--max-delayed-bp", type=int, required=True)
    parser.add_argument("--max-over-hour-bp", type=int, required=True)
    parser.add_argument("--max-delay-s", type=int, required=True)
    args = parser.parse_args(argv)
    if args.pair and args.replay_root:
        parser.error("--replay-root requires --published")
    try:
        limits = Limits(args.max_delayed_bp, args.max_over_hour_bp, args.max_delay_s)
        groups = (
            published(args.published, args.replay_root)
            if args.published
            else pair_csv(*args.pair)
        )
        report = decide(groups, limits)
    except (
        OSError,
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        csv.Error,
        ArithmeticError,
    ) as exc:
        print(f"invalid evidence: {exc}", file=sys.stderr)
        return 2
    report["source"] = (
        "paired_csv" if args.pair else "rechecked" if args.replay_root else "published"
    )
    report["comparison"] = args.published or "user_pair"
    print(json.dumps(report, indent=2, sort_keys=True))
    return 1 if report["decision"] == "hold" else 0


if __name__ == "__main__":
    sys.exit(main())
