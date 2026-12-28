'''Check saved GPU borrowing traces without running or importing the policy.

Called by tools/replay_public.py on newly generated outputs.
'''
from __future__ import annotations

import argparse
from array import array
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
import hashlib
import json
from pathlib import Path

if __package__:
    from . import shadow_check as base
else:
    import shadow_check as base


GPUS = [name for name in base.DATASETS if name.startswith('helios_')]
BUDGETS = (0, 1, 2, 5, 10, 20)
STRATEGIES = ('fit', 'sjf', 'k2')
POLICIES = [f'{s}_{b}' for b in BUDGETS for s in STRATEGIES]
FIELDS = 'debt_gpu_s borrowing_starts budget_overhang_gpu_s total_overhang_gpu_s max_debt'.split()
EXACT = [key for key in FIELDS if key != 'borrowing_starts']


def outputs(folder, n):
    digests = {}
    for ext in ('starts', 'stats'):
        raw = (folder / f'borrow.gcc.{ext}').read_bytes()
        base.require(raw == (folder / f'borrow.clang.{ext}').read_bytes(),
                     f'{folder} borrow.{ext} gcc/clang mismatch')
        digests[ext] = hashlib.sha256(raw).hexdigest()
        del raw
    with (folder / 'borrow.gcc.stats').open(encoding='ascii') as f:
        base.require(f.readline().split() == ['policy', *FIELDS], 'borrow stats header')
        stats = {}
        for key, line in zip(POLICIES, f, strict=True):
            name, *vals = line.split()
            base.require(name == key and all(x.isdecimal() for x in vals), 'borrow stats row')
            stats[key] = dict(zip(FIELDS, map(int, vals), strict=True))
    cols = [array('q') for _ in POLICIES]
    with (folder / 'borrow.gcc.starts').open(encoding='ascii') as f:
        base.require(f.readline().split() == POLICIES, 'borrow starts header')
        for line in f:
            for col, value in zip(cols, map(int, line.split()), strict=True):
                col.append(value)
    base.require(len(cols[0]) == n, 'borrow row count')
    return digests, stats, dict(zip(POLICIES, cols))


def bounds(room, widths):
    '''Positive demand means that only an initial prefix can avoid borrowing.

    For tied starts in one VC, smallest-first maximizes that prefix, largest-first
    minimizes it. The log cannot generally identify the true order within a second.
    '''
    if room <= 0 or len(widths) == 1 and widths[0] > room:
        return len(widths), len(widths)

    def borrowers(order):
        left = room
        for i, u in enumerate(order):
            left -= u
            if left < 0:
                return len(widths) - i
        return 0

    ordered = sorted(widths)
    return borrowers(ordered), borrowers(reversed(ordered))


def sweep(cut, end, rows, jobs, starts, percent):
    base.require(len(jobs) == len(starts) and percent in BUDGETS, 'bad starts or budget')
    days = {row[0]: (row[1], row[2:]) for row in rows}
    busy = [0] * len(days[cut][1])
    events = defaultdict(list)
    for t in days:
        events[t]
    events[end]
    launched = censored = test_wait = direct = 0
    for job, t in zip(jobs, starts):
        p, submit, u, historical, run, key, role = job
        if role == 0:
            if t != historical or not submit <= t < cut < t + run:
                raise ValueError(f'live job {key} moved or invalid')
            busy[p] += u
        else:
            if t < max(submit, cut) or t > end:
                raise ValueError(f'job {key} starts outside window or before release')
            if role == 2:
                test_wait += t - submit
            if t == end:
                censored += 1
                continue
            events[t].append((p, u))
            launched += 1
        finish = min(end, t + run)
        events[finish].append((p, -u))
        direct += u * (finish - max(cut, t))

    prev = cut
    cap, quota = days[cut]
    used = sum(busy)
    debt = budget = peak = 0
    area = budget_area = total_area = used_area = 0
    lower = upper = 0
    for t in sorted(events):
        dt = t - prev
        area += debt * dt
        used_area += used * dt
        if debt > budget:
            budget_area += (debt - budget) * dt
        if used > cap:
            total_area += (used - cap) * dt
        # Simultaneous departures are free before the first admissible start.
        additions = {}
        for p, amount in events[t]:
            if amount < 0:
                if busy[p] > quota[p]:
                    debt -= min(-amount, busy[p] - quota[p])
                busy[p] += amount
                used += amount
            else:
                additions.setdefault(p, []).append(amount)
        if t in days:
            cap, quota = days[t]
            budget = cap * percent // 100
            debt = sum(max(0, n - q) for n, q in zip(busy, quota))
        # Any excess before this point can only come from live jobs or a quota change.
        prior = debt
        for p, widths in additions.items():
            if quota[p] == 0:
                raise ValueError(f'zero-quota start in pool {p} at {t}')
            demand = sum(widths)
            room = max(0, quota[p] - busy[p])
            if demand > room:
                debt += demand - room
                lo, hi = bounds(room, widths)
                lower += lo
                upper += hi
            busy[p] += demand
            used += demand
        if additions and used > cap:
            raise ValueError(f'physical limit exceeded by a start at {t}')
        if debt > prior and debt > budget:
            raise ValueError(f'new debt {debt} exceeds budget {budget} at {t}')
        if debt > peak:
            peak = debt
        prev = t
    base.require(used == debt == 0 and not any(busy) and used_area == direct,
                 'GPU interval balance')
    return dict(debt_gpu_s=area, budget_overhang_gpu_s=budget_area,
                total_overhang_gpu_s=total_area, max_debt=peak,
                borrowing_starts_min=lower, borrowing_starts_max=upper,
                launched=launched, unstarted=censored, busy_gpu_s=used_area,
                test_wait_s=test_wait)


def compare(actual, reported):
    for key in EXACT:
        base.require(actual[key] == reported[key],
                     f'{key} integrated {actual[key]}, reported {reported[key]}')
    base.require(actual['borrowing_starts_min'] <= reported['borrowing_starts']
                 <= actual['borrowing_starts_max'], 'borrowing_starts outside bounds')


def dataset(folder):
    meta, rows, jobs = base.world(folder)
    source = base.check_sources(folder, meta, rows)
    digests, stats, columns = outputs(folder, len(jobs))
    partition_hashes, _, baseline = base.outputs(folder, 'partition', len(jobs))
    differences = {
        s: sum(a != b for a, b in zip(columns[s + '_0'], baseline[s], strict=True))
        for s in STRATEGIES
    }
    del baseline
    policies = {}
    for name, starts in columns.items():
        pct = int(name.split('_')[-1])
        try:
            report = sweep(meta['cut'], meta['end'], rows, jobs, starts, pct)
            compare(report, stats[name])
        except ValueError as exc:
            raise ValueError(f'{folder.name}/{name} {exc}') from exc
        report['reported_borrowing_starts'] = stats[name]['borrowing_starts']
        policies[name] = report
    print(folder.name, 'OK', flush=True)
    return dict(rows=len(jobs), input_sha256=meta['input_sha256'], source_manifest_sha256=source,
                sha256=digests, gcc_clang_byte_identical=True, partition_sha256=partition_hashes,
                zero_budget_vs_partition_start_differences=differences, policies=policies)


def audit(root, workers):
    folders = [root / name for name in GPUS]
    if workers == 1:
        data = list(map(dataset, folders))
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            data = list(pool.map(dataset, folders))
    return dict(ok=True, datasets_checked=len(data), policies_checked=len(data) * len(POLICIES),
                policy_rows_checked=sum(d['rows'] for d in data) * len(POLICIES),
                byte_identical_gcc_clang_pairs=2 * len(data), stats_recomputed=EXACT,
                checker_sha256=base.sha(Path(__file__)), shared_reader_sha256=base.sha(Path(base.__file__)),
                scope=[
                    'Pinned jobs and non-preemptive runs over [cut,end). End denotes unstarted.',
                    'Departures and new quotas precede the same-second launch batch.',
                    'Positive VC quota and aggregate physical capacity required for every new start.',
                    'Increased positive VC debt must fit floor(total capacity * percent / 100).',
                    'Existing overhang can persist until releases or another quota change.',
                    'borrowing_starts checked against order bounds within tied VC start batches.',
                    'Byte checks cover saved output pairs. Policy ranking and compilation unchecked.',
                    'Zero budget also enforces physical capacity. Partition comparison is descriptive.'
                ], datasets=dict(zip(GPUS, data)))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('results', type=Path)
    cli.add_argument('--workers', type=int, default=3)
    cli.add_argument('--out', type=Path)
    args = cli.parse_args()
    report = audit(args.results, args.workers)
    dest = args.out or args.results / 'validation' / 'borrow.json'
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open('x', encoding='utf8', newline='\n') as f:
        json.dump(report, f, indent=2)
        f.write('\n')
    print(report['policies_checked'], 'borrowing runs checked, saved', dest)


if __name__ == '__main__':
    main()
