"""Convert pinned Parallel Workloads Archive SWF 2.2 logs, without network access."""
import argparse
import csv
import gzip
import hashlib
import json
import platform
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "runs/shadow-20261228/hpc"
BASE = "https://www.cs.huji.ac.il/labs/parallel/workload/"
PAPER = "https://doi.org/10.1016/j.jpdc.2014.06.013"
FIELDS = ("id", "submit", "start", "run", "units", "request", "group")
SOURCES = {
    "kth": ("l_kth_sp2", "KTH-SP2-1996-2.swf.gz", 100, 28489,
            "6c1de373d7e40cd17ed07ecf01b47d64a78d7503a120b5f31fcf91e165dd7645"),
    "sdsc": ("l_sdsc_sp2", "SDSC-SP2-1998-4.swf.gz", 128, 73496,
             "655ec85d48816945a308801db453230b3e76fc53bf99861f440a694dbb098787"),
    "hpc2n": ("l_hpc2n", "HPC2N-2002-2.swf.gz", 240, 527371,
              "8601894594724ccecff9a17f4c4ccdbbdb30765f07f9ff7bf9c3bcf7b0f6a9a9"),
}
CONVERSION = {
    "kth": ("Lars Malinowsky (KTH)", "EASY requested wall time",
            "PWA reconstructed submission from wait and job ID, adjusted 46, removed remote "
            "U nodes and one remote-only job. Whole-job allocation can mask early releases."),
    "sdsc": ("Victor Hazlewood (SDSC)", "Requested time in seconds",
             "PWA adjusted 183 negative waits, one negative runtime and describes two "
             "missing starts approximable from CPU time. Status 5 mixes outcomes."),
    "hpc2n": ("Ake Sandgren (HPC2N), Michael Jack (archive transfer)", "Wall-clock limit",
              "PWA approximated 77 runtimes from CPU time, adjusted negative times, mapped "
              "1048 Running statuses to unknown. Processors are tasks times dedicated CPUs "
              "per task. 120 physical nodes, 2 processors each. One user dominates arrivals."),
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def audit_overlap(events, capacity):
    """Historical demand only. At a tie release and claim simultaneously."""
    active = peak = above = excess = last = 0
    for when, delta in sorted(events.items()):
        if active > capacity:
            above += when - last
            excess += (when - last) * (active - capacity)
        active += delta
        peak = max(peak, active)
        last = when
    if active:
        raise ValueError("unbalanced allocation events")
    return dict(peak_units=peak, seconds_above_capacity=above, excess_unit_seconds=excess)


def convert(lines, output, capacity, widths):
    """Keep SWF arrival order. IDs are 1-based local data-row ordinals before filtering."""
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(FIELDS)
    requested = csv.writer(widths, delimiter="\t", lineterminator="\n")
    requested.writerow(("id", "requested"))
    width_count = 0
    groups, header = {}, {}
    events, dropped, flags = Counter(), Counter(), Counter()
    stats = {k: Counter() for k in ("raw_status", "kept_status", "dropped_status",
                                     "raw_processors", "kept_processors", "raw_request",
                                     "kept_request", "kept_request_vs_run")}
    rows = kept = previous = 0
    for line in lines:
        if line.startswith(";"):
            key, _, value = line[1:].partition(":")
            if key.strip() in ("Version", "MaxRecords", "MaxProcs", "StartTime", "EndTime",
                               "UnixStartTime", "Preemption", "TimeZoneString"):
                header[key.strip()] = value.strip()
            continue
        if not line.strip():
            continue
        rows += 1
        f = line.split()
        if len(f) != 18:
            raise ValueError(f"invalid SWF width at data row {rows}")
        submit, wait, run, units, asks, request, status, user = (
            int(f[j]) for j in (1, 2, 3, 4, 7, 8, 10, 11))
        relation = ("missing_allocation" if units <= 0 else "missing_request" if asks <= 0
                    else "allocated_more" if units > asks else "allocated_less" if units < asks
                    else "equal")
        rq = "positive" if request > 0 else "zero" if request == 0 else "unknown"
        stats["raw_processors"][relation] += 1
        stats["raw_status"][status] += 1
        stats["raw_request"][rq] += 1
        bad = [reason for reason, yes in (
            ("submit_negative", submit < 0), ("wait_negative", wait < 0),
            ("run_negative", run < 0), ("run_zero", run == 0),
            ("allocation_nonpositive", units <= 0), ("over_capacity", units > capacity))
               if yes]
        if bad:
            dropped[bad[0]] += 1
            flags.update(bad)
            stats["dropped_status"][status] += 1
            continue
        if submit < previous:
            raise ValueError(f"out-of-order SWF at data row {rows}")
        previous = submit
        kept += 1
        stats["kept_processors"][relation] += 1
        stats["kept_status"][status] += 1
        stats["kept_request"][rq] += 1
        stats["kept_request_vs_run"]["unknown" if request <= 0 else
                                     "overrun" if run > request else "within"] += 1
        start = submit + wait
        group = groups.setdefault(user, len(groups) + 1) if user > 0 else ""
        writer.writerow((rows, submit, start, run, units, request if request > 0 else "", group))
        requested.writerow((rows, asks if asks > 0 else ""))
        width_count += int(asks > 0)
        events[start] += units
        events[start + run] -= units
    return dict(rows=kept, requested_present=width_count, requested_missing=kept-width_count,
                raw_rows=rows, dropped=rows-kept, first_exclusion=dropped,
                all_exclusion_flags=flags, groups=len(groups), header=header,
                historical_overlap=audit_overlap(events, capacity), **stats)


def identify_maui(folder):
    """Audit original Maui v310 -> SWF requests, uniquely match missing ends."""
    filename = "HPC2N-2002-0.gz"
    src = folder/filename
    sha = digest(src)
    if sha != "2e31ed3eafdd319ce009c8414cbb9ad188877a8bc89d043eb480178e50c641d5":
        raise ValueError("wrong Maui original")
    raw, missing = Counter(), Counter()
    with gzip.open(src, "rt", encoding="latin-1") as h:
        for line in h:
            f = line.split()
            if len(f) != 44:
                raise ValueError("wrong Maui width")
            sub, start, tasks, seconds, assigned, cpus = (
                int(f[i]) for i in (8, 10, 2, 5, 21, 31))
            key = (sub-1027839845, start-sub, tasks*cpus, seconds, assigned*cpus)
            raw[key] += 1
            if f[11] == "0":
                missing[key] += 1
    if len(missing) != 77 or any(raw[k] != 1 for k in missing):
        raise ValueError("ambiguous missing completion in Maui")
    swf_hits = Counter()
    ids = []
    with gzip.open(folder/SOURCES["hpc2n"][1], "rt", encoding="ascii") as h:
        records = (s.split() for s in h if s.strip() and not s.startswith(";"))
        for i, f in enumerate(records, 1):
            key = tuple(int(f[j]) for j in (1, 2, 7, 8, 4))
            raw[key] -= 1
            if key in missing:
                swf_hits[key] += 1
                if int(f[3]) <= 0 or key[1] < 0 or not 0 < key[-1] <= 240:
                    raise ValueError("missing completion not retained")
                ids.append(i)
    # Wait can be corrected by PWA. Compare all requests without this component.
    delta = Counter()
    for k, n in raw.items():
        if n:
            delta[k[:1]+k[2:]] += n
    if any(delta.values()) or swf_hits != missing:
        raise ValueError("unexplained Maui / SWF differences")
    path = folder/"hpc2n.estimated.tsv"
    path.write_text("id\n"+"".join(f"{i}\n" for i in ids), encoding="utf-8", newline="\n")
    return dict(source=BASE+"l_hpc2n/"+filename, sha256=sha,
                format="https://docs.adaptivecomputing.com/maui/16.3workloadtrace.php",
                matched_request_tuples=527371, estimated_rows=len(ids), estimated_file=path.name,
                estimated_sha256=digest(path),
                method="Exact multiset of submit, tasks_requested*cpus, limit, tasks_allocated*cpus. "
                       "For missing ends also matched wait. All 77 unique on both sides.")


def audit_kth(folder):
    """Check a request-only decoding against SWF tuples, without using job identifiers."""
    src = folder/"KTH-SP2-1996-0.gz"
    sha = digest(src)
    if sha != "3f0c8e3d89e0b4ae3bf97432d5b554d1845c1d0ee0693f47a9adc4dbe82376cd":
        raise ValueError("wrong KTH original")
    raw = Counter()
    with gzip.open(src, "rt", encoding="latin-1") as h:
        for line in h:
            f = line.split()
            if not f or f[0] == "usr":
                continue
            hours, minutes = f[9].split("h")
            seconds = int(hours)*3600 + int(minutes or 0)*60
            # Empirical decoding of the converted widths, NOT a claim about user intent.
            asked = sum(int(m[1]) for t in ("T", "W", "Z", "$")
                        if (m := re.search(r"(\d+)"+t, f[3])))
            allocated = int(f[8]) - sum(map(int, re.findall(r"(\d+)U", f[3])))
            raw[seconds, asked, allocated] += 1
    with gzip.open(folder/SOURCES["kth"][1], "rt", encoding="ascii") as h:
        for line in h:
            if not line.startswith(";") and line.strip():
                f = line.split()
                raw[int(f[8]), int(f[7]), int(f[4])] -= 1
    if {k:v for k,v in raw.items() if v} != {(600, 0, 0):1}:
        raise ValueError("unexplained KTH request difference")
    return dict(source=BASE+"l_kth_sp2/"+src.name, sha256=sha, matched_request_tuples=28489,
                method="Multiset of treq seconds, req (first per T/W/Z plus trailing number), "
                       "npe less remote U. One remote-only job absent from SWF. "
                       "Empirical decoding, not a row-level proof of original intent.")


def provenance(name, folder, metadata):
    if name == "hpc2n":
        metadata["upstream_audit"] = identify_maui(folder)
    elif name == "kth":
        metadata["upstream_audit"] = audit_kth(folder)
    else:
        metadata["upstream_audit"] = dict(
            source=BASE+"l_sdsc_sp2/format.txt", sha256=digest(folder/"sdsc-format.txt"),
            method="JOBLOG specification identifies submission-time REQUESTED_TIME and "
                   "REQUESTED_PROCS. Original rows unavailable for independent verification.")
    metadata["converter_sha256"] = digest(Path(__file__))
    target = folder/(name+".json")
    target.write_text(json.dumps(metadata, indent=2, sort_keys=True)+"\n",
                      encoding="utf-8", newline="\n")


def process(name, folder=OUT):
    site, filename, cap, n, sha = SOURCES[name]
    source = folder / filename
    if digest(source) != sha:
        raise ValueError(f"unexpected compressed input {filename}")
    author, meaning, caveat = CONVERSION[name]
    target = folder / (name + ".csv")
    notice = ("Research use per PWA. Credit the source and contributors. "
              "No separate blanket redistribution license identified.")
    if name == "sdsc":
        # Preserve the JOBLOG notice with the derived file and in its metadata.
        with gzip.open(source, "rt", encoding="ascii") as data:
            notice = ""
            for line in data:
                if line.startswith("; Information:") or not line.startswith(";"):
                    break
                if notice or line.startswith("; Copyright:"):
                    notice += line
        if "Copyright 2000" not in notice or "publication." not in notice:
            raise ValueError("missing JOBLOG notice")
        target.with_suffix(".NOTICE.txt").write_text(notice, encoding="utf-8", newline="\n")
    tsv = target.with_suffix(".requested.tsv")
    with (gzip.open(source, "rt", encoding="ascii") as data,
          target.open("w", encoding="utf-8", newline="") as out,
          tsv.open("w", encoding="utf-8", newline="") as widths):
        m = convert(data, out, cap, widths)
    if m["raw_rows"] != n or int(m["header"]["MaxProcs"]) != cap or not m["rows"]:
        raise ValueError(f"source count or capacity mismatch for {name}")
    m.update(name=name, source=BASE+site+"/"+filename, source_page=BASE+site+"/index.html",
             archive=BASE, format=BASE+"swf.html", paper=PAPER, credit=author,
             license=notice, capacity=cap, capacity_source="SWF MaxProcs, PWA Table 1",
             group_source="local first-occurrence remap of SWF user (column 12)",
             units_source="SWF allocated processors (column 5), not a submission-time feature",
             request_source="SWF column 9. " + meaning, conversion_notes=caveat,
             requested_source="SWF column 8", requested_file=tsv.name, requested_sha256=digest(tsv),
             raw_sha256=sha, csv_sha256=digest(target), python=platform.python_version(),
             source_page_sha256=digest(folder/(site+".html")))
    provenance(name, folder, m)
    print(name, m["rows"], cap, m["historical_overlap"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("names", nargs="*", help="kth, sdsc or hpc2n. Default all three.")
    parser.add_argument("--folder",type=Path,default=OUT)
    args=parser.parse_args()
    for key in args.names or SOURCES:
        process(key,args.folder)
