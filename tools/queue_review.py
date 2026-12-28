"""Identify queue-level harm in matched scheduling CSVs. Offline, no dependencies."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from html import escape
from pathlib import Path

if __package__:
    from .wait_gate import Cohort, Limits, decide, paired_rows
else:
    from wait_gate import Cohort, Limits, decide, paired_rows


def review(base, trial, limits):
    clusters = {}
    queues = {}
    for cluster, queue, arrival, end, old, new in paired_rows(base, trial):
        for table, name in ((clusters, cluster), (queues, (cluster, queue))):
            if name not in table:
                table[name] = Cohort(end)
            table[name].add(queue, arrival, end, old, new)
    parent = decide({k: v.stats() for k, v in clusters.items()}, limits)
    items = []
    for (cluster, queue), c in queues.items():
        metrics = c.stats()
        # A queue with no change is neutral. Only the full project needs net gain.
        local = decide({"local": metrics}, limits)["failed_checks"].get("local", [])
        items.append(
            {
                "cluster": cluster,
                "queue": queue,
                "saved_s": metrics["baseline_s"] - metrics["wait_s"],
                "checks": local,
                "metrics": metrics,
            }
        )
    items.sort(
        key=lambda x: (
            not x["checks"],
            -x["metrics"]["max_delay_s"],
            x["cluster"],
            x["queue"],
        )
    )
    failures = sum(bool(x["checks"]) for x in items)
    return {
        "schema": "queue-review-1",
        "decision": "hold" if failures else parent["decision"],
        "cluster_gate": parent,
        "failed_queues": failures,
        "queues": items,
    }


def render(result):
    parent = result["cluster_gate"]
    labels = {
        "total_wait": "总等待",
        "p99": "P99",
        "unstarted": "未启动",
        "queue_regression": "队列总量",
        "delayed": "延后率",
        "over_hour": "超一小时",
        "max_delay": "最长延后",
    }

    headings = (
        "集群",
        "队列",
        "作业",
        "节省秒数",
        "P99 秒",
        "延后作业",
        "超一小时",
        "最长延后秒数",
        "未启动",
        "触发项",
    )

    def row(item):
        m = item["metrics"]
        cells = [
            item["cluster"],
            item["queue"],
            str(m["jobs"]),
            f"{item['saved_s']:+,}",
            f"{m['baseline_p99_s']:,} → {m['p99_s']:,}",
            f"{m['delayed']} / {m['jobs']}",
            str(m["over_hour"]),
            str(m["max_delay_s"]),
            f"{m['baseline_unstarted']} → {m['unstarted']}",
            "、".join(labels[k] for k in item["checks"]) or "未触发",
        ]
        style = "hit" if item["checks"] else "clear"
        return (
            f'<tr class="{style}">'
            + "".join(
                f'<td data-field="{label}">{escape(v)}</td>'
                for label, v in zip(headings, cells, strict=True)
            )
            + "</tr>"
        )

    why = []
    if parent["no_net_gain"]:
        why.append("整体没有节省等待")
    for k, v in parent["failed_checks"].items():
        why.append(escape(k) + " 集群触发" + "、".join(labels[t] for t in v))
    limits = parent["limits"]
    replacements = {
        "HEADINGS": "".join(f"<th>{v}</th>" for v in headings),
        "DECISION": "暂缓" if result["decision"] == "hold" else "可进一步复核",
        "PARENT": "暂缓" if parent["decision"] == "hold" else "可进一步复核",
        "REASONS": "。".join(why) or "集群检查未触发",
        "SAVED": f"{parent['saved_s']:+,}",
        "JOBS": f"{parent['totals']['jobs']:,}",
        "HELD": str(result["failed_queues"]),
        "TOTAL": str(len(result["queues"])),
        "BP": str(limits["delayed_bp"]),
        "HOUR": str(limits["over_hour_bp"]),
        "DELAY": str(limits["max_delay_s"]),
        "ROWS": "\n".join(row(i) for i in result["queues"]),
    }
    import re

    template = Path(__file__).with_name("queue_review.html").read_text(encoding="utf-8")
    return re.sub(r"@([A-Z]+)@", lambda m: replacements[m[1]], template)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("baseline", type=Path)
    p.add_argument("candidate", type=Path)
    p.add_argument("--max-delayed-bp", type=int, required=True)
    p.add_argument("--max-over-hour-bp", type=int, required=True)
    p.add_argument("--max-delay-s", type=int, required=True)
    p.add_argument(
        "--html",
        type=Path,
        help="Create a local report. Will never overwrite an existing file.",
    )
    a = p.parse_args(argv)
    try:
        result = review(
            a.baseline,
            a.candidate,
            Limits(a.max_delayed_bp, a.max_over_hour_bp, a.max_delay_s),
        )
        if a.html:
            page = render(result)
            with a.html.open("x", encoding="utf-8", newline="\n") as out:
                out.write(page)
    except FileExistsError:
        print("Report already exists. Choose a new file.", file=sys.stderr)
        return 2
    except (OSError, UnicodeError, csv.Error) as exc:
        print(
            "Cannot read the input or write the report:",
            type(exc).__name__,
            file=sys.stderr,
        )
        return 2
    except ValueError as exc:
        print(f"Invalid comparison: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True, indent=2))
    return int(result["decision"] == "hold")


if __name__ == "__main__":
    sys.exit(main())
