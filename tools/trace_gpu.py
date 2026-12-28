'''Normalize the four independent SenseTime Helios SC21 Slurm clusters offline.'''
import argparse
from collections import Counter, defaultdict
import csv
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import urllib.request
import zipfile

REVISION = "159f0caeec16600b9b6017862952a36aae01c43f"
ROOT = "https://github.com/S-Lab-System-Group/HeliosData"
REMOTE = f"https://raw.githubusercontent.com/S-Lab-System-Group/HeliosData/{REVISION}/"
FILES = {
    "data.zip": ("data.zip", "3d22a5f6c0ae669e2fcbfe4200fa9c48664507bc397c677bad8f085222c032ac"),
    "README.source.md": ("README.md", "370b3a365bbe05e81ca44464f6e8776b41b36fc00c355b0e9424bfa74103c4eb"),
    "LICENSE.source.txt": ("LICENSE.txt", "9bbc1ea9fe5c96df01b311a2ac864d5b18fc87b9948bfd14770e4b44db755ee9"),
}
CLUSTERS = ("Venus", "Saturn", "Earth", "Uranus")
EPOCH = datetime(2020, 3, 1)
FIELDS = ("job_id,user,vc,gpu_num,cpu_num,node_num,state,submit_time,"
          "start_time,end_time,duration,queue").split(",")
TERMINAL = {"COMPLETED", "CANCELLED", "FAILED", "NODE_FAIL", "TIMEOUT"}
HEADER = "id,submit,start,run,units,request,group\n"


def sha(path):
    with path.open("rb") as stream:
        h = hashlib.sha256()
        for block in iter(lambda: stream.read(1048576), b""):
            h.update(block)
        return h.hexdigest()


def prepare(folder, fetch):
    for name, (remote, digest) in FILES.items():
        target = folder / name
        if not target.exists() and fetch:
            with urllib.request.urlopen(REMOTE + remote, timeout=120) as response:
                data = response.read(40_000_001)
                if hashlib.sha256(data).hexdigest() != digest:
                    raise ValueError(f"Unexpected download for {name}")
                with target.open("xb") as out:
                    out.write(data)
        if sha(target) != digest:
            raise ValueError(f"Source checksum mismatch for {name}")


def seconds(t):
    dt = t - EPOCH
    return dt.days * 86400 + dt.seconds


def capacity_table(data):
    reader = csv.reader(data.decode("utf8").splitlines(), strict=True)
    keys = next(reader)
    if (keys[0] != "date" or keys[-1] != "total" or len(keys) < 3 or len(set(keys)) != len(keys)
            or not all(re.fullmatch(r"vc[A-Za-z0-9]+", k) for k in keys[1:-1])):
        raise ValueError("capacity columns")
    days = []
    for row in reader:
        if len(row) != len(keys) or not all(x.isdigit() for x in row[1:]):
            raise ValueError("capacity values")
        date = datetime.strptime(row[0], "%Y-%m-%d")
        start = seconds(date)
        vc = dict(zip(keys[1:-1], map(int, row[1:-1])))
        if sum(vc.values()) != int(row[-1]) or (days and days[-1]["start"] + 86400 != start):
            raise ValueError("capacity sum or date continuity")
        days.append(dict(date=row[0], start=start, capacity=int(row[-1]), vc=vc))
    if not days:
        raise ValueError("empty capacity table")
    return days


def normalize(stream, daily):
    # Upstream uses a mixture of CRLF and CRCRLF. Count data records by LF.
    h = hashlib.sha256()

    def lines():
        for raw in stream:
            h.update(raw)
            yield raw.rstrip(b"\r\n").decode("utf8")

    reader = csv.reader(lines(), strict=True)
    if next(reader) != FIELDS:
        raise ValueError("unexpected source columns")
    states, kept, skipped, histogram = Counter(), Counter(), Counter(), Counter()
    missing, issues, cpu, nodes = Counter(), Counter(), Counter(), Counter()
    by_status = defaultdict(Counter)
    seen, seen_gpu, jobs = set(), set(), []
    vcs = daily[0]["vc"]
    first, after = daily[0]["start"], daily[-1]["start"] + 86400

    def drop(reason, state):
        skipped[reason] += 1
        by_status[state][reason] += 1

    for i, row in enumerate(reader, 1):
        if len(row) != len(FIELDS):
            raise ValueError(f"wrong column count at record {i}")
        job, user, vc, g, c, n, state, submit, start, end, duration, queue = row
        if "" in row:
            missing.update(k for k, value in zip(FIELDS, row) if not value)
        states[state] += 1
        if not job.isdigit() or not g.isdigit():
            drop("invalid_id_or_gpu_num", state)
            continue
        source_id, units = int(job), int(g)
        if source_id in seen:
            issues["repeated_job_id_rows"] += 1
        seen.add(source_id)
        if units == 0:
            drop("zero_gpu", state)
            continue
        if source_id in seen_gpu:
            raise ValueError(f"ambiguous repeated GPU job at record {i}")
        seen_gpu.add(source_id)
        if state not in TERMINAL:
            drop("unresolved_" + state, state)
            continue
        if vc not in vcs:
            raise ValueError(f"unknown VC at record {i}")
        try:
            r, t, e = (seconds(datetime.fromisoformat(s)) for s in (submit, start, end))
            run, delay = int(duration), int(queue)
        except (ValueError, TypeError):
            drop("missing_or_invalid_clock", state)
            continue
        if not r <= t < e or e - t != run or t - r != delay:
            drop("nonpositive_run_or_inconsistent_clock", state)
            continue
        if r < first:
            issues["submit_before_calendar"] += 1
        if t < first:
            issues["start_before_calendar"] += 1
        if e > after:
            issues["end_after_calendar"] += 1
        if not delay:
            issues["immediate_start"] += 1
        kept[state] += 1
        histogram[units] += 1
        cpu[c] += 1
        nodes[n] += 1
        jobs.append((r, i, t, run, units, user, vc))
    if not jobs or len(jobs) + sum(skipped.values()) != sum(states.values()):
        raise ValueError("empty output or lost records")
    jobs.sort()
    report = dict(
        records_raw=sum(states.values()), records_kept=len(jobs), excluded=dict(skipped),
        excluded_by_state=dict(by_status), raw_state=dict(states), kept_state=dict(kept),
        fields=FIELDS, missing_by_field={k: missing[k] for k in FIELDS},
        kept_gpu_num=dict(histogram), kept_cpu_num=dict(cpu), kept_node_num=dict(nodes),
        diagnostics=dict(issues), raw_log_sha256=h.hexdigest(),
        first_submit=jobs[0][0], last_submit=jobs[-1][0], last_end=max(t+p for _, _, t, p, *_ in jobs),
        gpu_seconds_requested_during_observed_intervals=sum(j[3]*j[4] for j in jobs),
        request_seconds_present=0, missing_group=sum(not j[5] for j in jobs),
    )
    return jobs, report


def write_tables(jobs, csvpath, vcpath):
    users = {}
    with csvpath.open("x", encoding="utf8", newline="") as out, vcpath.open("x", encoding="utf8", newline="") as vc_out:
        out.write(HEADER)
        vc_out.write("id\tvc\n")
        for submit, ident, start, run, units, user, vc in jobs:
            group = users.setdefault(user, len(users) + 1) if user else ""
            out.write(f"{ident},{submit},{start},{run},{units},,{group}\n")
            vc_out.write(f"{ident}\t{vc}\n")
    return len(users)


def export(archive, folder, cluster):
    stem = "helios_" + cluster.lower()
    csvpath, vcpath, meta = [folder / (stem + ext) for ext in (".csv", ".vc.tsv", ".json")]
    if any(p.exists() for p in (csvpath, vcpath, meta)):
        raise FileExistsError(f"Use a fresh destination for {stem}")
    prefix = f"data/{cluster}/"
    data = archive.read(prefix + "cluster_gpu_number.csv")
    daily = capacity_table(data)
    with archive.open(prefix + "cluster_log.csv") as stream:
        jobs, report = normalize(stream, daily)
    users = write_tables(jobs, csvpath, vcpath)
    report.update(
        cluster=cluster, source=ROOT + "/tree/" + REVISION, download=REMOTE + "data.zip",
        source_prefix=prefix, revision=REVISION, license="CC BY 4.0",
        license_url=ROOT + "/blob/" + REVISION + "/LICENSE.txt",
        attribution="SenseTime HeliosData, Hu, Sun, Yan, Wen and Zhang, SC 2021",
        paper="https://doi.org/10.1145/3458817.3476223",
        changes="Retain positive GPU terminal intervals, validate timestamps, sort, replace row and user IDs.",
        capacity=None, daily_capacity=daily, capacity_source=prefix + "cluster_gpu_number.csv",
        capacity_note="Daily cluster total and VC configurations. No extrapolation outside covered dates.",
        units="Whole GPUs required (gpu_num), no reconstruction or measured GPU utilization.",
        request="No requested runtime field. CSV left blank.",
        group="Per-cluster user ordinal in first submission order. VC in aligned TSV.",
        id="One-based cluster_log.csv data row excluding header. Sorting by submit then row.",
        attempts="One observed job interval. No attempt timeline or resizes in this schema.",
        clock_origin=str(EPOCH), time_unit="integer seconds", timezone="unspecified source wall clock",
        users=users, archive_sha256=FILES["data.zip"][1], source_files_sha256={k:v[1] for k,v in FILES.items()},
        capacity_sha256=hashlib.sha256(data).hexdigest(), csv_sha256=sha(csvpath), vc_sha256=sha(vcpath),
    )
    with meta.open("x", encoding="utf8", newline="\n") as out:
        json.dump(report, out, ensure_ascii=False, indent=2)
        out.write("\n")
    print(stem, len(jobs), report["excluded"], report["diagnostics"], flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--fetch", action="store_true", help="Download missing pinned public input files")
    p.add_argument("--clusters", nargs="+", choices=CLUSTERS, default=CLUSTERS)
    args = p.parse_args()
    args.folder.mkdir(parents=True, exist_ok=True)
    prepare(args.folder, args.fetch)
    with zipfile.ZipFile(args.folder / "data.zip") as archive:
        for cluster in args.clusters:
            export(archive, args.folder, cluster)


if __name__ == "__main__":
    main()
