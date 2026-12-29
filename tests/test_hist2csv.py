"""utils/hist2csv.py: month files written by history.py, decoded to CSV."""
import contextlib
import csv
import datetime
import io
import os
import shutil
import tempfile
import unittest

import utime

import baseline
import hist2csv
import history

TODAY = (2026, 12, 22)
INSTALLED = (2026, 11, 29)          # the fake meter has no readings before this day
GAP = ((2026, 12, 10), (28, 29))    # a power cut from 14:00 to 15:00
RECORD = 196
MONTH = 31 * RECORD


def counter(date, slot):
    """What the fake meter's counter reads at a given half hour: it rises by 3 every slot."""
    days = (datetime.date(*date) - datetime.date(2026, 1, 1)).days
    return (days * 48 + slot) * 3


def fetch(days_ago):
    date = history.days_before(tuple(utime.localtime()[:3]), days_ago)
    slots = []
    for slot in range(48):
        missing = date < INSTALLED or (date == GAP[0] and slot in GAP[1])
        slots.append(None if missing else counter(date, slot))
    return days_ago, slots


class Hist2CsvTest(unittest.TestCase):

    def setUp(self):
        # the files are written by the cache itself, so the decoder is tested against the real layout
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        utime.set_clock(*TODAY, 9, 0)
        cache = history.History(fetch, 'TESTMETER', dir=self.dir)
        while cache.status()['missing']:
            cache.step()
            utime.advance(1)
        self.folder = os.path.join(self.dir, 'TESTMETER')
        self.november = os.path.join(self.folder, '2026-11.bin')
        self.december = os.path.join(self.folder, '2026-12.bin')

    def run_tool(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = hist2csv.main(list(argv))
        rows = list(csv.reader(io.StringIO(out.getvalue())))
        return code, rows[0] if rows else [], {row[0]: row[1:] for row in rows[1:]}, err.getvalue()

    # -- positive -------------------------------------------------------------

    def test_decodes_what_the_cache_wrote(self):
        code, header, rows, err = self.run_tool(self.november, self.december)
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(header, ['time', 'counter', 'kwh', 'usage_kwh'])
        self.assertEqual(len(rows), 23 * 48)                         # 29 November to 21 December
        self.assertEqual((min(rows), max(rows)), ('2026-11-29 00:00', '2026-12-21 23:30'))
        chosen = ['2026-11-29 00:00', '2026-11-30 23:30', '2026-12-01 00:00', '2026-12-10 13:30',
                  '2026-12-10 14:00', '2026-12-10 14:30', '2026-12-10 15:00', '2026-12-21 23:00', '2026-12-21 23:30']
        baseline.check(self, 'hist2csv_rows', {time: rows[time] for time in chosen})

    def test_values_are_the_counters_the_meter_gave(self):
        code, header, rows, err = self.run_tool(self.december)
        for time, slot in (('2026-12-03 00:00', 0), ('2026-12-03 12:30', 25), ('2026-12-03 23:30', 47)):
            self.assertEqual(rows[time][0], str(counter((2026, 12, 3), slot)))

    def test_usage_is_exact(self):
        # 3 counts of 0.1 kWh is 0.3 kWh, with no float noise
        code, header, rows, err = self.run_tool(self.november, self.december)
        usage = set(row[2] for row in rows.values())
        self.assertEqual(usage, {'0.3', ''})
        self.assertEqual(rows['2026-12-03 00:00'][1], '%.1f' % (counter((2026, 12, 3), 0) / 10))

    def test_usage_runs_across_midnight_and_the_month_end(self):
        code, header, rows, err = self.run_tool(self.november, self.december)
        self.assertEqual(rows['2026-11-30 23:30'][2], '0.3')         # needs 1 December 00:00, from the other file
        self.assertEqual(rows['2026-12-05 23:30'][2], '0.3')

    def test_usage_is_empty_without_the_next_reading(self):
        code, header, rows, err = self.run_tool(self.november)       # December is not given
        self.assertEqual(rows['2026-11-30 23:00'][2], '0.3')
        self.assertEqual(rows['2026-11-30 23:30'], [str(counter((2026, 11, 30), 47)), rows['2026-11-30 23:30'][1], ''])

    def test_slot_without_a_reading_keeps_its_row(self):
        code, header, rows, err = self.run_tool(self.december)
        self.assertEqual(rows['2026-12-10 14:00'], ['', '', ''])
        self.assertEqual(rows['2026-12-10 14:30'], ['', '', ''])
        self.assertEqual(rows['2026-12-10 13:30'][2], '')            # the reading after it is missing
        self.assertEqual(rows['2026-12-10 15:00'][2], '0.3')

    def test_days_without_a_reading_are_left_out(self):
        # the cache stored 7 to 28 November as days with no data at all
        code, header, rows, err = self.run_tool(self.november)
        self.assertEqual(sorted(set(time[:10] for time in rows)), ['2026-11-29', '2026-11-30'])

    def test_coefficient_and_unit(self):
        code, header, rows, err = self.run_tool(self.december, '--coefficient', '10', '--unit', '0.01')
        raw = counter((2026, 12, 3), 0)
        self.assertEqual(rows['2026-12-03 00:00'], [str(raw), '%.1f' % (raw / 10), '0.3'])
        code, header, rows, err = self.run_tool(self.december, '--unit', '1')
        self.assertEqual(rows['2026-12-03 00:00'], [str(raw), str(raw), '3'])

    def test_same_month_given_twice(self):
        code, header, once, err = self.run_tool(self.december)
        code, header, twice, err = self.run_tool(self.december, self.december)
        self.assertEqual(once, twice)

    # -- negative -------------------------------------------------------------

    def test_corrupted_record_is_left_out(self):
        with open(self.december, 'r+b') as f:
            f.seek(9 * RECORD + 23)         # one counter byte in the record for 10 December
            byte = f.read(1)
            f.seek(9 * RECORD + 23)
            f.write(bytes([byte[0] ^ 0x01]))
        code, header, rows, err = self.run_tool(self.december)
        self.assertEqual(code, 1)
        self.assertIn('2026-12-10', err)
        self.assertNotIn('2026-12-10 00:00', rows)
        self.assertIn('2026-12-09 00:00', rows)
        self.assertEqual(rows['2026-12-09 23:30'][2], '')            # no reading to subtract from
        self.assertEqual(len(rows), 20 * 48)

    def test_truncated_file(self):
        with open(self.december, 'r+b') as f:
            f.truncate(19 * RECORD + 100)   # torn in the middle of the record for 20 December
        code, header, rows, err = self.run_tool(self.december)
        self.assertEqual(code, 1)
        self.assertIn('2026-12.bin', err)
        self.assertEqual(sorted(set(time[:10] for time in rows))[-1], '2026-12-19')

    def test_empty_file(self):
        open(self.december, 'wb').close()
        code, header, rows, err = self.run_tool(self.november, self.december)
        self.assertEqual(code, 1)
        self.assertIn('2026-12.bin', err)
        self.assertEqual(sorted(set(time[:10] for time in rows)), ['2026-11-29', '2026-11-30'])

    def test_file_that_is_not_a_month_file(self):
        notes = os.path.join(self.folder, 'notes.txt')
        with open(notes, 'w') as f:
            f.write('x' * MONTH)
        code, header, rows, err = self.run_tool(notes, self.november)
        self.assertEqual(code, 1)
        self.assertIn('notes.txt', err)
        self.assertEqual(len(rows), 2 * 48)

    def test_month_that_does_not_exist(self):
        wrong = os.path.join(self.folder, '2026-13.bin')
        shutil.copy(self.december, wrong)
        code, header, rows, err = self.run_tool(wrong)
        self.assertEqual(code, 1)
        self.assertIn('2026-13.bin', err)
        self.assertEqual(rows, {})

    def test_missing_file(self):
        code, header, rows, err = self.run_tool(os.path.join(self.folder, '2027-01.bin'), self.november)
        self.assertEqual(code, 1)
        self.assertIn('2027-01.bin', err)
        self.assertEqual(len(rows), 2 * 48)


if __name__ == '__main__':
    unittest.main()
