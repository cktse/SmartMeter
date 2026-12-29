"""history.py: the history cache, driven by a fake meter and the test clock."""
import datetime
import os
import shutil
import tempfile
import unittest

import utime

import baseline
import history


def days_before(date, count):
    d = datetime.date(*date) - datetime.timedelta(days=count)
    return (d.year, d.month, d.day)


def counter(date, slot):
    """What the fake meter's counter reads at a given half hour: it rises by 3 every slot."""
    days = (datetime.date(*date) - datetime.date(2026, 1, 1)).days
    return (days * 48 + slot) * 3


def whole_day(date):
    return [counter(date, slot) for slot in range(48)]


class FakeMeter:
    """Stands in for the driver's history_power(day). Its data depends only on the date, as a real meter's does."""

    def __init__(self):
        self.calls = []          # (device time, day offset) of every request
        self.duration = 6        # seconds a request takes
        self.fail = 0            # this many requests raise, as a failed send or a timeout would
        self.shift = 0           # the meter's date minus the device's date, in days
        self.echo = None         # day offset to echo back, when not the one asked for
        self.gaps = {}           # date -> slots the meter has no reading for
        self.installed = None    # dates before this have no readings at all
        self.decreasing = set()  # dates returned with their values in the wrong order

    def history_power(self, day):
        self.calls.append(('%04d-%02d-%02d %02d:%02d:%02d' % utime.localtime()[:6], day))
        utime.advance(self.duration)
        if self.fail:
            self.fail -= 1
            raise Exception('BP35A1 send failed (EVENT 21 01).')
        date = days_before(tuple(utime.localtime()[:3]), day - self.shift)
        slots = []
        for slot in range(48):
            missing = (self.installed is not None and date < self.installed) or slot in self.gaps.get(date, ())
            slots.append(None if missing else counter(date, slot))
        if date in self.decreasing:
            slots.reverse()
        return (day if self.echo is None else self.echo), slots

    def dates_requested(self):
        """The date each request was for, worked out from when it was made."""
        return [days_before(tuple(int(x) for x in stamp[:10].split('-')), day) for stamp, day in self.calls]


class HistoryTestCase(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.meter = FakeMeter()
        utime.set_clock(2026, 12, 22, 9, 0)

    def history(self, **kwargs):
        return history.History(self.meter.history_power, 'TESTMETER', dir=self.dir, **kwargs)

    def run_for(self, h, seconds):
        """The main loop: one step a second."""
        events = []
        for _ in range(seconds):
            event = h.step()
            if event:
                events.append(event)
            utime.advance(1)
        return events

    def backfilled(self):
        h = self.history()
        self.run_for(h, 4 * 3600)
        self.assertEqual(h.status()['stored'], 45)
        return h


class DateTest(unittest.TestCase):

    def test_test_clock_behaves_like_the_device(self):
        # the three figures printed by timetest.py on the device
        utime.set_clock(2026, 12, 29, 1, 36, 2)
        self.assertEqual(utime.mktime(utime.localtime()) - utime.mktime(utime.gmtime()), 32400)
        self.assertEqual(utime.mktime(utime.localtime()) - utime.time(), 32400)
        self.assertEqual(utime.mktime(utime.gmtime()) - utime.time(), 0)
        self.assertEqual(utime.gmtime()[:5], (2026, 12, 28, 16, 36))

    def test_days_before_just_after_midnight(self):
        # 01:36 local time is still the previous day in UTC, as when the device was measured
        utime.set_clock(2026, 12, 29, 1, 36, 2)
        today = tuple(utime.localtime()[:3])
        self.assertEqual(today, (2026, 12, 29))
        self.assertEqual(history.days_before(today, 1), (2026, 12, 28))
        self.assertEqual(history.days_before(today, 99), (2026, 9, 21))

    def test_days_before_matches_the_calendar(self):
        day = datetime.date(2027, 12, 20)
        while day <= datetime.date(2028, 3, 5):              # a year end and a leap day
            date = (day.year, day.month, day.day)
            for count in (-1, 1, 99):
                self.assertEqual(history.days_before(date, count), days_before(date, count))
            day += datetime.timedelta(days=1)


class BackfillTest(HistoryTestCase):

    def test_backfill_fills_the_window_then_stops(self):
        h = self.history()
        self.run_for(h, 4 * 3600)
        self.assertEqual([day for _, day in self.meter.calls], list(range(45, 0, -1)))      # oldest first
        self.assertEqual(h.status()['stored'], 45)
        self.assertEqual(h.status()['missing'], 0)
        self.run_for(h, 3600)
        self.assertEqual(len(self.meter.calls), 45)                                         # nothing further
        baseline.check(self, 'history_backfill_requests', self.meter.calls)

    def test_requests_are_spaced_by_the_interval(self):
        h = self.history()
        self.run_for(h, 3600)
        times = [datetime.datetime.strptime(stamp, '%Y-%m-%d %H:%M:%S') for stamp, _ in self.meter.calls]
        self.assertEqual(set((b - a).seconds for a, b in zip(times, times[1:])), {30})

    def test_files_on_flash(self):
        self.backfilled()
        folder = os.path.join(self.dir, 'TESTMETER')
        self.assertEqual(sorted(os.listdir(folder)), ['2026-11.bin', '2026-12.bin'])
        for name in os.listdir(folder):
            self.assertEqual(os.path.getsize(os.path.join(folder, name)), 31 * 196)
        with open(os.path.join(folder, '2026-12.bin'), 'rb') as f:
            f.seek(2 * 196)                 # 3 December is the third record
            record = f.read(196)
        baseline.check(self, 'history_record', record.hex())

    def test_values_come_back_as_stored(self):
        h = self.backfilled()
        self.assertEqual(h.get((2026, 12, 3))[0], counter((2026, 12, 3), 0))
        self.assertEqual(h.get((2026, 12, 21)), whole_day((2026, 12, 21)))
        self.assertEqual(len(self.meter.calls), 45)          # reading back makes no request

    def test_get_takes_a_time_tuple(self):
        # a full time tuple, as utime.localtime() returns, names its day: the time of day is ignored
        h = self.backfilled()
        afternoon = (2026, 12, 3, 14, 30, 0, 3, 337)
        self.assertEqual(h.get(afternoon), h.get((2026, 12, 3)))
        self.assertEqual(h.get(afternoon), whole_day((2026, 12, 3)))

    def test_missing_day_named_by_a_time_tuple_is_fetched_first(self):
        h = self.history()
        self.assertIsNone(h.get((2026, 12, 3, 14, 30, 0, 3, 337)))
        self.run_for(h, 10)
        self.assertEqual(self.meter.dates_requested(), [(2026, 12, 3)])

    def test_restart_requests_nothing_already_stored(self):
        self.backfilled()
        self.meter.calls.clear()
        with open(os.path.join(self.dir, 'TESTMETER', 'notes.txt'), 'w') as f:
            f.write('not a month file')
        h = self.history()                                   # a restart: a new cache over the same flash
        self.assertEqual(len(h.days), 45)
        self.assertEqual((min(h.days), max(h.days)), ((2026, 11, 7), (2026, 12, 21)))
        self.run_for(h, 3600)
        self.assertEqual(self.meter.calls, [])
        self.assertEqual(h.get((2026, 12, 3))[0], counter((2026, 12, 3), 0))

    def test_day_with_gaps_is_stored_once(self):
        self.meter.gaps[(2026, 12, 10)] = (28, 29)           # a power cut from 14:00 to 15:00
        h = self.backfilled()
        day = h.get((2026, 12, 10))
        self.assertEqual(day[28:30], [None, None])
        self.assertEqual(day[27], counter((2026, 12, 10), 27))
        self.assertEqual(self.meter.dates_requested().count((2026, 12, 10)), 1)

    def test_days_before_installation_are_stored_once(self):
        self.meter.installed = (2026, 11, 20)
        h = self.backfilled()
        self.assertEqual(h.get((2026, 11, 15)), [None] * 48)
        self.assertEqual(len(self.meter.calls), 45)

    def test_meter_id_separates_stores(self):
        self.backfilled()
        other = history.History(self.meter.history_power, 'OTHERMETER', dir=self.dir)
        self.assertEqual(other.status()['stored'], 0)

    def test_yesterday_is_fetched_after_midnight(self):
        h = self.backfilled()
        utime.set_clock(2026, 12, 23, 0, 0)
        self.run_for(h, 600)
        stamp, day = self.meter.calls[-1]
        self.assertEqual(day, 1)
        self.assertGreaterEqual(stamp, '2026-12-23 00:02:00')
        self.assertEqual(h.get((2026, 12, 22)), whole_day((2026, 12, 22)))
        self.assertEqual(h.status()['stored'], 45)           # the window moved on by one day
        self.assertEqual(len(self.meter.calls), 46)

    # -- negative -------------------------------------------------------------

    def test_corrupted_record_is_fetched_again(self):
        self.backfilled()
        path = os.path.join(self.dir, 'TESTMETER', '2026-12.bin')
        with open(path, 'r+b') as f:
            f.seek(9 * 196 + 23)            # the last byte of one counter in the record for 10 December
            byte = f.read(1)
            f.seek(9 * 196 + 23)
            f.write(bytes([byte[0] ^ 0x01]))  # one flipped bit
        self.meter.calls.clear()
        h = self.history()
        self.assertEqual(h.status()['stored'], 44)
        self.run_for(h, 600)
        self.assertEqual(self.meter.dates_requested(), [(2026, 12, 10)])
        self.assertEqual(h.get((2026, 12, 10))[5], counter((2026, 12, 10), 5))

    def test_truncated_file_is_fetched_again(self):
        self.backfilled()
        path = os.path.join(self.dir, 'TESTMETER', '2026-12.bin')
        with open(path, 'r+b') as f:
            f.truncate(19 * 196 + 100)      # torn in the middle of the record for 20 December
        self.meter.calls.clear()
        h = self.history()
        self.assertEqual(h.status()['stored'], 43)
        self.run_for(h, 600)
        self.assertEqual(self.meter.dates_requested(), [(2026, 12, 20), (2026, 12, 21)])
        self.assertEqual(h.status()['stored'], 45)

    def test_month_file_that_disappears_is_not_an_error(self):
        h = self.backfilled()
        os.remove(os.path.join(self.dir, 'TESTMETER', '2026-12.bin'))
        self.assertIsNone(h.get((2026, 12, 3)))              # no exception: the day is simply not there any more
        self.meter.calls.clear()
        self.run_for(h, 300)
        self.assertEqual(self.meter.dates_requested()[0], (2026, 12, 3))     # and it is fetched again
        self.assertEqual(h.get((2026, 12, 3))[0], counter((2026, 12, 3), 0))

    def test_flash_below_reserve_stops_the_cache(self):
        h = self.history(reserve_kb=10 ** 9)                 # more than any disk has free
        events = self.run_for(h, 3600)
        self.assertEqual(events, [('failed', (2026, 11, 7), 'no room on flash')])
        self.assertEqual(len(self.meter.calls), 1)           # nothing more is asked for
        self.assertTrue(h.status()['full'])
        self.assertEqual(h.status()['stored'], 0)
        self.assertEqual(os.listdir(os.path.join(self.dir, 'TESTMETER')), [])

    def test_failed_request_is_tried_again_after_the_interval(self):
        self.meter.fail = 2
        h = self.history()
        events = self.run_for(h, 80)
        self.assertEqual([event[0] for event in events], ['failed', 'failed', 'stored', 'stored'])
        self.assertEqual([day for _, day in self.meter.calls], [45, 45, 45, 44])
        self.assertEqual(h.status()['failed'], 2)


class WantedTest(HistoryTestCase):

    def test_wanted_date_is_fetched_first(self):
        h = self.history()
        self.assertIsNone(h.get((2026, 12, 3)))              # the billing baseline, not in the cache yet
        self.assertEqual(h.wanted, (2026, 12, 3))
        self.run_for(h, 400)
        self.assertEqual([day for _, day in self.meter.calls][:3], [19, 45, 44])
        self.assertIsNone(h.wanted)                          # taken once, not kept
        self.assertEqual(h.get((2026, 12, 3))[0], counter((2026, 12, 3), 0))

    def test_wanted_date_is_asked_for_once(self):
        # if its request fails, backfill carries on; the caller's next get() puts it first again
        self.meter.fail = 1
        h = self.history()
        h.get((2026, 12, 3))
        self.run_for(h, 40)
        self.assertEqual([day for _, day in self.meter.calls], [19, 45])
        h.get((2026, 12, 3))
        self.run_for(h, 40)
        self.assertEqual([day for _, day in self.meter.calls][2], 19)

    def test_choosing_stops_at_the_first_missing_day(self):
        h = self.history()
        asked = []
        original = history.days_before
        history.days_before = lambda date, count: asked.append(count) or original(date, count)
        self.addCleanup(setattr, history, 'days_before', original)
        h.step()
        self.assertEqual(len(asked), 3)                      # the oldest day, and the two neighbours for validation

    def test_today_is_never_fetched(self):
        h = self.backfilled()
        self.assertIsNone(h.get((2026, 12, 22)))             # today is not over, so it is not in the cache
        self.run_for(h, 600)
        self.assertEqual(len(self.meter.calls), 45)

    def test_dates_the_meter_does_not_have_are_not_fetched(self):
        h = self.backfilled()
        self.assertIsNone(h.get((2026, 1, 1)))               # older than the meter keeps
        self.assertIsNone(h.get((2027, 6, 1)))               # in the future
        self.run_for(h, 600)
        self.assertEqual(len(self.meter.calls), 45)


class MidnightTest(HistoryTestCase):

    def test_nothing_starts_in_the_guard(self):
        utime.set_clock(2026, 12, 22, 23, 58)                # the guard begins
        h = self.history()
        self.run_for(h, 15 * 60)
        self.assertGreaterEqual(self.meter.calls[0][0], '2026-12-23 00:02:00')

    def test_request_just_before_the_guard_is_allowed(self):
        utime.set_clock(2026, 12, 22, 23, 57, 50)            # ends at 23:57:56, still outside the guard
        h = self.history()
        events = self.run_for(h, 2)
        self.assertEqual(events[0][0], 'stored')

    def test_request_that_ends_inside_the_guard_is_discarded(self):
        utime.set_clock(2026, 12, 22, 23, 57, 57)            # starts 3 s before the guard, takes 6 s
        h = self.history()
        events = self.run_for(h, 10)
        self.assertEqual(events[0][:2], ('discarded', (2026, 11, 7)))
        self.assertEqual(h.status()['stored'], 0)
        # after the guard the cache carries on with the oldest day still in reach: 14 September left the
        # meter's window at midnight, so it is 15 September now
        self.run_for(h, 10 * 60)
        self.assertGreaterEqual(self.meter.calls[1][0], '2026-12-23 00:02:00')
        self.assertEqual(self.meter.dates_requested()[1], (2026, 11, 8))
        self.assertEqual(h.status()['discarded'], 1)

    def test_request_that_crosses_midnight_is_discarded(self):
        utime.set_clock(2026, 12, 22, 23, 55, 20)
        self.meter.duration = 600                            # far too slow
        h = self.history()
        events = self.run_for(h, 1)
        self.assertEqual(events, [('discarded', (2026, 11, 7), 'ran into midnight')])
        self.assertEqual(h.status()['stored'], 0)

    def test_backfill_across_midnight(self):
        utime.set_clock(2026, 12, 22, 23, 45)
        h = self.history()
        self.run_for(h, 2 * 3600)
        self.assertTrue(any(stamp < '2026-12-23' for stamp, _ in self.meter.calls))      # some before midnight
        self.assertTrue(any(stamp > '2026-12-23' for stamp, _ in self.meter.calls))      # and the rest after
        for stamp, _ in self.meter.calls:
            self.assertFalse('23:58:00' <= stamp[11:] or stamp[11:] < '00:02:00', stamp)
        dates = self.meter.dates_requested()
        self.assertEqual(len(dates), len(set(dates)))        # no date asked for twice
        self.assertEqual(h.status()['stored'], 45)
        self.assertEqual(h.get((2026, 12, 22))[47], counter((2026, 12, 22), 47))


class ValidationTest(HistoryTestCase):

    def test_clean_days_are_accepted(self):
        h = self.backfilled()
        self.assertEqual(h.status()['rejected'], 0)

    def test_wrong_offset_echoed(self):
        self.meter.echo = 7
        h = self.history()
        events = self.run_for(h, 10)
        self.assertEqual(events[0][0], 'rejected')
        self.assertEqual(h.status()['stored'], 0)
        self.meter.echo = None
        self.run_for(h, 4 * 3600)
        self.assertEqual(h.status()['stored'], 45)

    def test_decreasing_values(self):
        self.meter.decreasing.add((2026, 11, 7))             # the oldest day in the window
        h = self.history()
        events = self.run_for(h, 10)
        self.assertEqual(events[0][:2], ('rejected', (2026, 11, 7)))
        self.assertEqual(h.status()['rejected'], 1)

    def test_day_returned_for_the_wrong_date(self):
        # yesterday's request is answered with the day before, as if the meter's date were one day behind
        h = self.backfilled()
        utime.set_clock(2026, 12, 23, 0, 1, 50)
        self.meter.shift = -1
        events = self.run_for(h, 30)
        self.assertEqual(events[0][:2], ('rejected', (2026, 12, 22)))
        self.assertEqual(h.status()['stored'], 44)           # only the new answer is turned away
        self.assertEqual(h.get((2026, 12, 21)), whole_day((2026, 12, 21)))     # what was stored stays

        self.meter.shift = 0                                 # the disagreement ends
        self.run_for(h, 300)
        self.assertEqual(h.status()['stored'], 45)
        self.assertEqual(h.get((2026, 12, 22)), whole_day((2026, 12, 22)))
        self.assertEqual(len(self.meter.calls), 47)         # 45, the rejected one, and the good one

    def test_clash_that_lasts_is_retried_and_nothing_is_erased(self):
        h = self.backfilled()
        utime.set_clock(2026, 12, 23, 0, 1, 50)
        self.meter.shift = -1                                # and it stays that way
        events = self.run_for(h, 1300)
        self.assertEqual(set(event[:2] for event in events), {('rejected', (2026, 12, 22))})
        self.assertGreater(len(events), 40)                  # once per interval, for as long as it lasts
        self.assertEqual(h.status()['stored'], 44)
        self.assertEqual(h.status()['rejected'], len(events))


class StatusTest(HistoryTestCase):

    def test_status_after_backfill(self):
        baseline.check(self, 'history_status', self.backfilled().status())

    def test_status_of_an_empty_store(self):
        status = self.history().status()
        self.assertEqual((status['stored'], status['missing'], status['full']), (0, 45, False))


if __name__ == '__main__':
    unittest.main()
