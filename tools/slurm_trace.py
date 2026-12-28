'''Convert one complete, exclusive Slurm node trace to a local dispatch workload.'''
import argparse
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

ACCOUNTING = ("Cluster|Partition|JobID|JobIDRaw|NodeList|NNodes|Exclusive|Submit|Eligible|"
              "Start|End|ElapsedRaw|State|ExitCode|DerivedExitCode|Suspended|Restarts")
BUSINESS = "Cluster,JobID,Submit,KnownUTC,DeadlineUTC,Weight"
MAX_BYTES = 131072
NAME = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}"
CONTRACT = ("Complete independent workload for one dedicated, nonpreemptive node. "
            "Eligibility and business terms are fixed before dispatch. "
            "No dependencies, reservations or secondary resource constraints.")
LIMITS = ("Local workload replay with fixed historical durations. "
          "No inference of counterfactual outcomes or online runtime estimates. "
          "Completeness, business provenance and queue semantics require external confirmation.")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def records(raw, header, sep, label):
    require(len(raw) <= MAX_BYTES, f"{label} exceeds {MAX_BYTES} bytes")
    text = raw.decode("utf-8-sig").replace("\r\n", "\n")
    lines = text.removesuffix("\n").split("\n")
    require(lines[0] == header, f"{label} requires this exact header\n{header}")
    require(1 <= len(lines) - 1 <= 100, f"{label} requires 1..100 jobs")
    fields = header.split(sep)
    seen = set()
    for line_no, line in enumerate(lines[1:], 2):
        where = f"{label} line {line_no}"
        values = line.split(sep)
        require(len(values) == len(fields), f"{where} wrong column count")
        row = dict(zip(fields, values))
        for key, value in row.items():
            require(re.fullmatch(r"[!-~]+", value), f"{where} invalid {key}")
        job = row["JobID"]
        require(re.fullmatch(r"[1-9][0-9]{0,9}", job),
                f"{where} requires a plain JobID, no step, array or heterogeneous jobs")
        require(job not in seen, f"{where} duplicate JobID")
        seen.add(job)
        yield where, row


def timestamp(value, where):
    require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:Z|\+0000)", value),
            f"{where} requires whole UTC seconds ending in Z or +0000")
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z")
    except ValueError:
        raise ValueError(f"{where} invalid calendar timestamp") from None


def integer(value, high, where):
    require(re.fullmatch(r"[1-9][0-9]{0,4}", value) and int(value) <= high,
            f"{where} requires an integer in 1..{high}")
    return int(value)


def seconds(delta):
    return delta.days * 86400 + delta.seconds


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def convert(accounting, business, *, deadline_source, weight_source, confirm_single_node):
    require(confirm_single_node is True, "confirm the single-node contract first")
    for key, source in (("deadline", deadline_source), ("weight", weight_source)):
        require(isinstance(source, str) and re.fullmatch(NAME, source)
                and source.lower() not in {"unknown", "none", "null", "na", "end", "priority",
                                           "timelimit", "elapsedraw", "start", "completed"},
                f"provide an explicit business {key} source ID")
    terms = {}
    for where, row in records(business, BUSINESS, ",", "business"):
        terms[row["JobID"]] = (row["Cluster"], timestamp(row["Submit"], where + " Submit"),
                               timestamp(row["KnownUTC"], where + " KnownUTC"),
                               timestamp(row["DeadlineUTC"], where + " DeadlineUTC"),
                               integer(row["Weight"], 1000, where + " Weight"))

    checks = {"NNodes": "1", "Exclusive": "NODE", "State": "COMPLETED", "ExitCode": "0:0",
              "DerivedExitCode": "0:0", "Suspended": "00:00:00", "Restarts": "0"}
    machine = None
    intervals, jobs = [], []
    for where, row in records(accounting, ACCOUNTING, "|", "sacct"):
        job = row["JobID"]
        require(job == row["JobIDRaw"], f"{where} JobIDRaw mismatch")
        for key, expected in checks.items():
            require(row[key] == expected, f"{where} requires {key}={expected}")
        resource = tuple(row[key] for key in ("Cluster", "Partition", "NodeList"))
        require(all(re.fullmatch(NAME, x) and x.lower() not in {"none", "unknown", "n/a", "null"}
                    for x in resource), f"{where} invalid Cluster, Partition or NodeList")
        require(machine in (None, resource), f"{where} mixed cluster, partition or node")
        machine = resource
        submit, eligible, start, end = (timestamp(row[key], where + " " + key)
                                        for key in ("Submit", "Eligible", "Start", "End"))
        elapsed = integer(row["ElapsedRaw"], 10000, where + " ElapsedRaw")
        require(submit <= eligible <= start < end and seconds(end - start) == elapsed,
                f"{where} inconsistent timestamps or elapsed seconds")
        require(job in terms, f"{where} missing business row")
        cluster, stamp, known, deadline, weight = terms.pop(job)
        require((cluster, stamp) == (row["Cluster"], submit), f"{where} business key mismatch")
        require(known <= eligible, f"{where} business terms unknown at eligibility")
        intervals.append((start, end, where))
        jobs.append((eligible, int(job), elapsed, deadline, weight))
    require(not terms, "unmatched business rows")
    intervals.sort()
    for (_, end, prev), (start, _, cur) in zip(intervals, intervals[1:]):
        require(end <= start, f"overlapping allocations in {prev} and {cur}")

    # Stable ties cannot use actual dispatch order.
    jobs.sort()
    origin = jobs[0][0]
    lines = ["id,r,p,d,w"]
    for release, job, duration, due, weight in jobs:
        r, d = seconds(release - origin), seconds(due - origin)
        require(0 <= r <= 1000000 and 0 <= d <= 1000000,
                "Eligible and DeadlineUTC must be within 0..1000000 seconds of origin")
        lines.append(f"{job},{r},{duration},{d},{weight}")
    csv = ("\r\n".join(lines) + "\r\n").encode("ascii")
    audit = dict(schema="slurm-dispatch-v1", jobs=len(jobs), unit="seconds", timezone="UTC",
                 origin=origin.strftime("%Y-%m-%dT%H:%M:%SZ"), contract=CONTRACT, limits=LIMITS,
                 ordering=["Eligible", "numeric JobID"], deadline_source=deadline_source,
                 weight_source=weight_source, mapping=dict(id="JobID", r="Eligible - origin",
                 p="ElapsedRaw", d="DeadlineUTC - origin", w="Weight"),
                 sha256=dict(accounting=digest(accounting), business=digest(business), jobs=digest(csv)))
    return csv, audit


def example():
    base = datetime(2026, 1, 2, 9, tzinfo=timezone.utc)

    def at(n):
        return (base + timedelta(seconds=n)).strftime("%Y-%m-%dT%H:%M:%S%z")

    logs, terms = [ACCOUNTING], [BUSINESS]
    for job, release, start, p, due, w in [(101, 0, 0, 30, 55, 2), (102, 5, 30, 60, 102, 1),
                                          (103, 5, 90, 12, 44, 8), (104, 25, 102, 6, 60, 4)]:
        sub = at(release - 1)
        logs.append(f"demo|cpu|{job}|{job}|demo01|1|NODE|{sub}|{at(release)}|{at(start)}|"
                    f"{at(start+p)}|{p}|COMPLETED|0:0|0:0|00:00:00|0")
        terms.append(f"demo,{job},{sub},{sub},{at(due)},{w}")
    return ("\n".join(logs) + "\n").encode(), ("\n".join(terms) + "\n").encode()


def read_local(path):
    require(path.is_file(), "input must be a regular local file")
    with path.open("rb") as f:
        return f.read(MAX_BYTES + 1)


def main(argv=None):
    parser = argparse.ArgumentParser(description=LIMITS)
    modes = parser.add_subparsers(dest="mode", required=True)
    demo = modes.add_parser("example", help="write and convert four synthetic jobs")
    demo.add_argument("output", type=Path)
    cli = modes.add_parser("convert", description=CONTRACT, allow_abbrev=False)
    cli.add_argument("accounting", type=Path)
    cli.add_argument("business", type=Path)
    cli.add_argument("output", type=Path, help="new directory")
    cli.add_argument("--deadline-source", required=True)
    cli.add_argument("--weight-source", required=True)
    cli.add_argument("--confirm-single-node", action="store_true", required=True, help=CONTRACT)
    args = parser.parse_args(argv)
    try:
        synthetic = args.mode == "example"
        if synthetic:
            a, b = example()
            opts = dict(deadline_source="demo-sla", weight_source="demo-weight", confirm_single_node=True)
        else:
            a, b = read_local(args.accounting), read_local(args.business)
            opts = dict(deadline_source=args.deadline_source, weight_source=args.weight_source,
                        confirm_single_node=args.confirm_single_node)
        csv, report = convert(a, b, **opts)
        report["synthetic_example"] = synthetic
        args.output.mkdir(parents=True, exist_ok=False, mode=0o700)
        files = {"jobs.csv": csv, "import.json": (json.dumps(report, indent=2) + "\n").encode()}
        if synthetic:
            files.update({"sacct.psv": a, "business.csv": b})
        for name, raw in files.items():
            with (args.output / name).open("xb") as out:
                out.write(raw)
        print(f"{report['jobs']} jobs -> {args.output / 'jobs.csv'}")
        print(LIMITS)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
