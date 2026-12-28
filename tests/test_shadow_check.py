'''Deterministic checks for the independent replay verifier. No trace or disk writes.'''
from io import StringIO
import unittest

from tools import shadow_check_borrow as borrow
from tools.shadow_check import FIELDS, POLICIES, RECOUNT, Job, compare, outputs, sweep


class IntervalTests(unittest.TestCase):
    def setUp(self):
        self.calendar = [(10, 3, 3), (15, 2, 2), (17, 1, 1), (18, 2, 2)]
        self.jobs = [
            Job(0, 6, 4, 8, 5, 1, 0),
            Job(0, 7, 3, 13, 5, 2, 1),
            Job(0, 10, 6, 27, 5, 3, 2),
            Job(0, 16, 2, 18, 10, 4, 2),
        ]

    def test_live_pending_oversized_shrink_same_second_release_and_end(self):
        actual = sweep(10, 20, self.calendar, self.jobs, [8, 13, 20, 18])
        self.assertEqual(actual, sweep(10, 20, self.calendar, self.jobs))
        self.assertEqual(actual, dict(
            launched=2, busy_slot_s=31, capacity_slot_s=24, excess_slot_s=7,
            overcap_pool_s=6, peak_queue=2, initial_excess_slots=1,
            quota_drops_with_excess=2, over_budget_start_batches=0, jobs_in_those_batches=0,
            test_wait_s=12, test_unstarted=1,
            test_and_pending_wait_s=18, test_and_pending_unstarted=1))

    def test_moved_live_early_late_missing_or_infeasible_start(self):
        for bad in ([7, 13, 20, 18], [8, 9, 20, 18], [8, 13, 20, 15], [8, 13, 21, 18],
                    [8, 13, 20], [8, 10, 20, 18], [8, 13, 20, 17]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                sweep(10, 20, self.calendar, self.jobs, bad)

    def test_same_second_batch_only_fits_in_total_pool(self):
        calendar = [(10, 4, 2, 2)]
        jobs = [Job(0, 10, 2, 10, 2, 1, 2), Job(0, 10, 2, 10, 2, 2, 2)]
        with self.assertRaisesRegex(ValueError, 'exceeds'):
            sweep(10, 20, calendar, jobs, [10, 10])
        hist = sweep(10, 20, calendar, jobs)
        self.assertEqual(hist['excess_slot_s'], 4)
        self.assertEqual(hist['overcap_pool_s'], 2)
        self.assertEqual(hist['over_budget_start_batches'], 1)
        self.assertEqual(hist['jobs_in_those_batches'], 2)
        pooled = sweep(10, 20, calendar, jobs, [10, 10], pooled=True)
        self.assertEqual(pooled['excess_slot_s'], 0)
        self.assertEqual(hist['capacity_slot_s'], pooled['capacity_slot_s'])
        self.assertEqual(hist['busy_slot_s'], pooled['busy_slot_s'])

    def test_cannot_start_at_zero_quota_or_before_reopen(self):
        calendar = [(10, 0, 0), (14, 1, 1)]
        jobs = [Job(0, 10, 1, 10, 2, 1, 2)]
        with self.assertRaisesRegex(ValueError, 'exceeds'):
            sweep(10, 20, calendar, jobs, [13])
        self.assertEqual(sweep(10, 20, calendar, jobs, [14])['busy_slot_s'], 2)

    def test_history_start_at_end_is_never_counted_as_launched(self):
        job = Job(0, 19, 20, 20, 20, 1, 2)
        h = sweep(10, 20, self.calendar, [job])
        self.assertEqual((h['launched'], h['busy_slot_s'], h['test_wait_s']), (0, 0, 1))
        self.assertEqual(h['test_unstarted'], 1)

    def test_each_recount_rejects_off_by_one(self):
        actual = sweep(10, 20, self.calendar, self.jobs)
        for key in RECOUNT:
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                compare(actual, {**actual, key: actual[key] + 1})


class TextFile:
    def __init__(self, text):
        self.text = text

    def read_bytes(self):
        return self.text.encode('ascii')

    def open(self, encoding):
        return StringIO(self.text)


class Archive(dict):
    def __truediv__(self, name):
        return TextFile(self[name])


class OutputTests(unittest.TestCase):
    def setUp(self):
        self.files = Archive()
        for prefix in ('partition.', 'partition.clang.'):
            self.files[prefix + 'starts'] = ' '.join(POLICIES) + '\n' + '10 ' * len(POLICIES) + '\n'
            self.files[prefix + 'stats'] = 'policy ' + ' '.join(FIELDS) + '\n' + ''.join(
                policy + ' 0' * len(FIELDS) + '\n' for policy in POLICIES)

    def test_compilers_must_agree_byte_for_byte(self):
        _, stats, cols = outputs(self.files, 'partition', 1)
        self.assertEqual(list(stats), POLICIES)
        self.assertEqual(list(cols['easy']), [10])
        for suffix in ('starts', 'stats'):
            changed = self.files.copy()
            changed['partition.clang.' + suffix] += ' '
            with self.subTest(suffix=suffix), self.assertRaisesRegex(ValueError, 'mismatch'):
                outputs(Archive(changed), 'partition', 1)

    def test_identically_malformed_outputs_still_fail(self):
        with self.assertRaisesRegex(ValueError, 'row count'):
            outputs(self.files, 'partition', 2)
        for suffix in ('starts', 'stats'):
            for change in ('header', 'columns'):
                changed = Archive(self.files)
                for prefix in ('partition.', 'partition.clang.'):
                    key = prefix + suffix
                    value = changed[key]
                    changed[key] = 'x' + value if change == 'header' else value.rstrip() + ' 0\n'
                with self.subTest(suffix=suffix, change=change), self.assertRaises(ValueError):
                    outputs(changed, 'partition', 1)


class BorrowingTests(unittest.TestCase):
    def setUp(self):
        self.calendar = [(10, 10, 4, 6), (12, 5, 2, 3), (14, 10, 2, 8)]
        self.jobs = [Job(0, 10, 6, 10, 6, 1, 2),
                     Job(1, 10, 1, 14, 4, 2, 2),
                     Job(0, 16, 4, 16, 6, 3, 2)]

    def test_shrink_allows_only_existing_overhang_and_unrelated_local_starts(self):
        a = borrow.sweep(10, 20, self.calendar, self.jobs, [10, 14, 16], 20)
        self.assertEqual(a, dict(debt_gpu_s=28, budget_overhang_gpu_s=10,
                                 total_overhang_gpu_s=2, max_debt=4,
                                 borrowing_starts_min=2, borrowing_starts_max=2,
                                 launched=3, unstarted=0, busy_gpu_s=56, test_wait_s=4))
        borrow.compare(a, {**a, 'borrowing_starts': 2})
        with self.assertRaisesRegex(ValueError, 'physical'):
            borrow.sweep(10, 20, self.calendar, self.jobs, [10, 13, 16], 20)
        with self.assertRaisesRegex(ValueError, 'new debt'):
            borrow.sweep(10, 20, self.calendar, [self.jobs[0], self.jobs[1]._replace(pool=0)],
                         [10, 14], 20)

    def test_global_budget_applies_to_all_pools_at_once_and_rounds_down(self):
        jobs = [Job(p, 10, 3, 10, 5, p + 1, 2) for p in (0, 1)]
        with self.assertRaisesRegex(ValueError, 'new debt'):
            borrow.sweep(10, 20, [(10, 9, 2, 2, 5)], jobs, [10, 10], 20)
        a = borrow.sweep(10, 20, [(10, 10, 2, 2, 6)], jobs, [10, 10], 20)
        self.assertEqual(a['debt_gpu_s'], 10)
        self.assertEqual(a['borrowing_starts_min'], 2)

    def test_zero_quota_is_closed_even_with_spare_budget(self):
        with self.assertRaisesRegex(ValueError, 'zero-quota'):
            borrow.sweep(10, 20, [(10, 10, 10, 0)], [self.jobs[1]], [10], 20)

    def test_pinned_overhang_and_end_sentinel(self):
        live = Job(0, 2, 12, 8, 5, 1, 0)
        jobs = [live, self.jobs[1]]
        a = borrow.sweep(10, 20, [(10, 10, 4, 6)], jobs, [8, 20], 20)
        self.assertEqual((a['debt_gpu_s'], a['budget_overhang_gpu_s'],
                          a['total_overhang_gpu_s'], a['test_wait_s']), (24, 18, 6, 10))
        for starts in ([9, 20], [8, 9], [8, 21]):
            with self.subTest(starts=starts), self.assertRaises(ValueError):
                borrow.sweep(10, 20, [(10, 10, 4, 6)], jobs, starts, 20)

    def test_tied_start_order_and_stats_validation(self):
        jobs = [Job(0, 10, w, 10, 1, i, 2) for i, w in enumerate((3, 2, 1))]
        a = borrow.sweep(10, 20, [(10, 20, 3, 17)], jobs, [10, 10, 10], 20)
        self.assertEqual((a['borrowing_starts_min'], a['borrowing_starts_max']), (1, 2))
        for k in (1, 2):
            borrow.compare(a, {**a, 'borrowing_starts': k})
        for key in borrow.EXACT + ['borrowing_starts']:
            values = {**a, 'borrowing_starts': 2}
            values[key] += 1
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                borrow.compare(a, values)


if __name__ == '__main__':
    unittest.main()
