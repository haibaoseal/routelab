'''Independent interval audit of SHADOW-01. Python 3.10+ and standard library.

Called by tools/replay_public.py on newly generated outputs.
No imports from the replay or its preprocessing pipeline. No compiler invocation.
'''
from __future__ import annotations

import argparse
from array import array
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
import hashlib
import json
from pathlib import Path
from typing import NamedTuple


DATASETS = 'kth sdsc hpc2n helios_earth helios_saturn helios_uranus helios_venus'.split()
POLICIES = 'fit easy sjf k2 guard_sjf guard_k2 coarse_k2'.split()
FIELDS = ('launched multi core_calls differs_sjf age_locks backfills backfill_overruns '
          'overcap_pool_s excess_slot_s capacity_slot_s busy_slot_s peak_queue').split()
RECOUNT = ['launched', 'overcap_pool_s', 'excess_slot_s', 'capacity_slot_s',
           'busy_slot_s', 'peak_queue']


class Job(NamedTuple):
    pool: int
    submit: int
    units: int
    start: int
    run: int
    key: int
    role: int


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def world(folder):
    table = folder / 'input.txt'
    meta = json.loads((folder / 'input.json').read_text('utf8'))
    require(meta['dataset'] == folder.name and sha(table) == meta['input_sha256'],
            f'{folder} input digest or name')
    rows, jobs, keys, counts = [], [], set(), Counter()
    with table.open(encoding='ascii') as f:
        cut, end, pools, days = map(int, f.readline().split())
        require((cut, end, pools) == (meta['cut'], meta['end'], len(meta['pool_ids']))
                and 0 <= cut < end and pools > 0 and days > 0, 'world header')
        for _ in range(days):
            t, total, *caps = map(int, f.readline().split())
            require(len(caps) == pools and min(caps) >= 0 and sum(caps) == total
                    and t < end and (t > rows[-1][0] if rows else t == cut), 'calendar')
            rows.append((t, total, *caps))
        prev = (-1, -1)
        for line in f:
            fields = line.split()
            require(len(fields) == 10, 'world row length')
            p, submit, units, full, width, start, run, key, role = map(int, fields[:-1])
            require(key not in keys and (submit, key) > prev and 0 <= p < pools
                    and 0 <= submit < end and start >= submit and run > 0 and units > 0
                    and 1 <= full <= 10000 and 1 <= width <= 10000, f'bad job {key}')
            require((role == 0 and start < cut < start + run)
                    or (role == 1 and submit <= cut <= start)
                    or (role == 2 and submit >= cut), f'bad role {key}')
            keys.add(key)
            prev = submit, key
            counts[('live', 'pending', 'test')[role]] += 1
            jobs.append(Job(p, submit, units, start, run, key, role))
    require(jobs and counts == Counter(meta['roles']), 'role counts')
    return meta, rows, jobs


def check_sources(folder, meta, rows):
    gpu = folder.name.startswith('helios_')
    src = folder.parent.parent / ('gpu' if gpu else 'hpc')
    for filename, digest in meta['inputs'].items():
        require(sha(src / filename) == digest, f'normalized input digest {filename}')
    manifest = src / (folder.name + '.json')
    info = json.loads(manifest.read_text('utf8'))
    cut, end = meta['cut'], meta['end']
    if gpu:
        calendar = [day for day in info['daily_capacity']
                    if day['start'] < end and day['start'] + 86400 > cut]
        expected = [(max(cut, day['start']), day['capacity'],
                     *(day['vc'][name] for name in meta['pool_ids'])) for day in calendar]
        require(all(set(day['vc']) == set(meta['pool_ids']) for day in calendar)
                and all(b['start'] - a['start'] == 86400 for a, b in zip(calendar, calendar[1:]))
                and calendar and calendar[-1]['start'] + 86400 >= end, 'VC coverage')
    else:
        expected = [(cut, info['capacity'], info['capacity'])]
    require(rows == expected, 'capacity disagrees with normalized source manifest')
    return sha(manifest)


def outputs(folder, mode, n):
    digests = {}
    for ext in ('starts', 'stats'):
        raw = (folder / f'{mode}.{ext}').read_bytes()
        require(raw == (folder / f'{mode}.clang.{ext}').read_bytes(),
                f'{folder}/{mode}.{ext} gcc/clang mismatch')
        digests[ext] = hashlib.sha256(raw).hexdigest()
        del raw
    with (folder / f'{mode}.stats').open(encoding='ascii') as f:
        require(f.readline().split() == ['policy', *FIELDS], 'stats header')
        stats = {}
        for name, line in zip(POLICIES, f, strict=True):
            label, *numbers = line.split()
            require(label == name and all(v.isdecimal() for v in numbers), 'stats row')
            stats[name] = dict(zip(FIELDS, map(int, numbers), strict=True))
    columns = [array('q') for _ in POLICIES]
    with (folder / f'{mode}.starts').open(encoding='ascii') as f:
        require(f.readline().split() == POLICIES, 'starts header')
        for line in f:
            for col, t in zip(columns, map(int, line.split()), strict=True):
                col.append(t)
    require(len(columns[0]) == n, 'starts row count')
    return digests, stats, dict(zip(POLICIES, columns))


def sweep(cut, end, rows, jobs, starts=None, pooled=False):
    '''Integrate clipped job intervals by pool. None selects observed starts.

    For each second with an event, first account for the preceding interval.
    Finish jobs, apply that second's capacity and admit the entire start batch.
    All demands are positive. A feasible batch implies every prefix fits.
    '''
    history = starts is None
    require(history or len(starts) == len(jobs), 'row count')
    by_pool = [[] for _ in range(1 if pooled else len(rows[0]) - 2)]
    for i, job in enumerate(jobs):
        by_pool[0 if pooled else job.pool].append(i)
    busy_area = direct = excess = capacity_area = over = launched = peak = 0
    initial_excess = drops = bad_batches = bad_jobs = 0
    wait = test_wait = censored = test_censored = 0
    for p, indices in enumerate(by_pool):
        caps = {row[0]: row[1 if pooled else p + 2] for row in rows}
        # Each event records units departing, units starting, jobs starting, jobs released.
        events = defaultdict(lambda: [0, 0, 0, 0])
        for t in caps:
            events[t]
        events[end]
        busy = 0
        for i in indices:
            _, submit, units, observed, run, key, role = jobs[i]
            t = min(end, observed) if history else starts[i]
            if role == 0:
                if t != observed or not submit <= t < cut < t + run:
                    raise ValueError(f'live job {key} moved or invalid')
                busy += units
            else:
                release = max(cut, submit)
                if t < release or t > end:
                    raise ValueError(f'job {key} start {t} outside [{release}, {end}]')
                events[release][3] += 1
                wait += t - submit
                if role == 2:
                    test_wait += t - submit
                if t == end:
                    censored += 1
                    test_censored += role == 2
                    continue
                launched += 1
                events[t][1] += units
                events[t][2] += 1
            finish = min(t + run, end)
            events[finish][0] += units
            direct += units * (finish - max(t, cut))
        prev, cap, waiting = cut, caps[cut], 0
        initial_excess += max(0, busy - cap)
        for t in sorted(events):
            dt = t - prev
            busy_area += dt * busy
            capacity_area += dt * cap
            if busy > cap:
                over += dt
                excess += dt * (busy - cap)
            out, demand, batch, released = events[t]
            busy -= out
            old_cap = cap
            cap = caps.get(t, cap)
            if cap < old_cap and busy > cap:
                drops += 1
            waiting += released
            if waiting > peak:
                peak = waiting
            waiting -= batch
            if demand and busy + demand > cap:
                if not history:
                    raise ValueError(f'pool {p} at {t} demand {demand} plus {busy} exceeds {cap}')
                bad_batches += 1
                bad_jobs += batch
            busy += demand
            prev = t
        require(busy == 0 and waiting >= 0, 'interval balance')
    require(busy_area == direct, 'interval integration disagrees with job overlap')
    return dict(launched=launched, busy_slot_s=busy_area, capacity_slot_s=capacity_area,
                excess_slot_s=excess, overcap_pool_s=over, peak_queue=peak,
                initial_excess_slots=initial_excess, quota_drops_with_excess=drops,
                over_budget_start_batches=bad_batches, jobs_in_those_batches=bad_jobs,
                test_wait_s=test_wait, test_unstarted=test_censored,
                test_and_pending_wait_s=wait, test_and_pending_unstarted=censored)


def compare(actual, reported):
    for field in RECOUNT:
        require(actual[field] == reported[field],
                f"{field} integrated {actual[field]}, reported {reported[field]}")


def dataset(folder):
    meta, rows, jobs = world(folder)
    manifest_sha = check_sources(folder, meta, rows)
    cut, end = meta['cut'], meta['end']
    result = dict(cut=cut, end=end, roles=meta['roles'], input_sha256=meta['input_sha256'],
                  source_manifest_sha256=manifest_sha)
    for mode in (['partition', 'pooled'] if folder.name.startswith('helios_') else ['partition']):
        pooled = mode == 'pooled'
        digests, stats, columns = outputs(folder, mode, len(jobs))
        history = sweep(cut, end, rows, jobs, pooled=pooled)
        policies = {}
        for name in POLICIES:
            try:
                report = sweep(cut, end, rows, jobs, columns[name], pooled)
                compare(report, stats[name])
                policies[name] = report
            except ValueError as exc:
                raise ValueError(f'{folder.name}/{mode}/{name} {exc}') from exc
        result[mode] = dict(gcc_clang_byte_identical=True, sha256=digests,
                            history=history, policies=policies)
        del columns
    print(folder.name, 'OK', flush=True)
    return result


def audit(root, workers):
    protocol = Path(__file__).resolve().parents[1] / 'results/plan.json'
    plan = json.loads(protocol.read_text('utf8'))
    require(plan['scope'] == DATASETS and plan['policies'] == POLICIES, 'plan scope')
    folders = [root / name for name in DATASETS]
    if workers == 1:
        results = list(map(dataset, folders))
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(dataset, folders))
    modes = [data[mode] for data in results for mode in ('partition', 'pooled') if mode in data]
    return dict(ok=True, dataset_count=len(results), mode_count=len(modes),
                policies_checked=sum(len(m['policies']) for m in modes),
                byte_identical_gcc_clang_pairs=2 * len(modes), stats_recomputed=RECOUNT,
                policy_rows_checked=sum(sum(d['roles'].values()) * len(POLICIES)
                                        * (1 + int('pooled' in d)) for d in results),
                plan_sha256=sha(protocol), checker_sha256=sha(Path(__file__)),
                scope=[
                    'Only eligible input rows. Slot areas include pinned live jobs over [cut,end).',
                    'Launched excludes live jobs. A start at end is unstarted. History is clipped at end.',
                    'test_wait_s sums min(start,end) minus submit for test jobs. Pending is separate.',
                    'peak_queue includes oversized jobs. overcap_pool_s sums durations across pools.',
                    'Historical above-budget batches are diagnostic. Intra-second order is unknown.',
                    'All new policy starts must fit. Existing excess can persist across quota changes.',
                    'Byte checks cover archived starts and stats. No recompilation or rank validation.',
                    'Source digests and calendar checked. No independent forecast or eligibility fit.'
                ], datasets=dict(zip(DATASETS, results)))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('results', type=Path)
    cli.add_argument('--workers', type=int, default=3)
    cli.add_argument('--out', type=Path)
    args = cli.parse_args()
    result = audit(args.results, args.workers)
    dest = args.out or args.results / 'validation' / 'audit.json'
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open('x', encoding='utf8', newline='\n') as f:
        json.dump(result, f, indent=2)
        f.write('\n')
    print(result['policies_checked'], 'policy runs checked, saved', dest)


if __name__ == '__main__':
    main()
