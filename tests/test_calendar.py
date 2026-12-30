"""Meter reading day calendar: the rolling calendar.json, the list the driver uses, and the scraper."""
import contextlib
import datetime
import io
import json
import logging
import os
import shutil
import tempfile
import unittest

import utime

import baseline
import BP35A1
import samedata
import SMM
import tepco_kenshinbi

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')
PAGES = os.path.join(DATA, 'tepco')

with open(os.path.join(DATA, 'calendar.json'), encoding='utf-8') as f:
    CALENDAR = json.load(f)['collect_date']      # what the scraper should produce from the two saved pages


def url(path):
    return 'file://' + path


class LoadCollectDateTest(unittest.TestCase):
    """apps/SMM.py load_collect_date(): 13 reading days for one calendar year, as the driver has always held them."""

    def setUp(self):
        self.saved = (SMM.calendar_file, SMM.collect_default, SMM.logger)
        self.addCleanup(lambda: setattr(SMM, 'calendar_file', self.saved[0]))
        self.addCleanup(lambda: setattr(SMM, 'collect_default', self.saved[1]))
        self.addCleanup(lambda: setattr(SMM, 'logger', self.saved[2]))
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        SMM.logger = logging.getLogger('SMM')
        SMM.calendar_file = os.path.join(DATA, 'calendar.json')     # fiscal 2026 and 2027: 2026-04 to 2028-03
        SMM.collect_default = '4'                                   # the fixed day in SmartMeter.json, a string there

    def calendar_with(self, text):
        SMM.calendar_file = os.path.join(self.tmp, 'calendar.json')
        with open(SMM.calendar_file, 'w', encoding='utf-8') as f:
            f.write(text)

    def test_lists_per_year(self):
        result = {str(year): SMM.load_collect_date(year) for year in (2026, 2027, 2028)}
        baseline.check(self, 'calendar_lists', result)

    def test_2027(self):
        dates = SMM.load_collect_date(2027)
        self.assertEqual(len(dates), 13)
        self.assertEqual(dates[0], 3)             # December 2026, read from the file
        self.assertEqual(dates[1:4], [5, 3, 4])   # January to March 2027 come from the fiscal 2026 table
        self.assertEqual(dates[12], 3)

    def test_march_differs_between_years(self):
        # the per-year file used fiscal 2027's March (the 6th, which is March 2028) for March 2027
        self.assertEqual(SMM.load_collect_date(2027)[3], 4)
        self.assertEqual(SMM.load_collect_date(2028)[3], 6)

    def test_missing_months_take_the_fixed_day(self):
        SMM.collect_default = '9'
        dates = SMM.load_collect_date(2028)
        self.assertEqual(dates[:4], [3, 5, 3, 6])        # December 2027 to March 2028 are in the file
        self.assertEqual(dates[4:], [9] * 9)             # April 2028 onwards is not published yet

    def test_reading_day_functions_across_the_year_end(self):
        # the list is rebuilt when the year changes; the driver functions that use it are unchanged
        result = {}
        day = datetime.date(2026, 12, 25)
        while day <= datetime.date(2027, 1, 10):
            utime.set_clock(day.year, day.month, day.day, 12, 0)
            dates = SMM.load_collect_date(day.year)
            result[day.isoformat()] = [BP35A1.days_after_collect(dates), BP35A1.last_collect_day(dates)]
            day += datetime.timedelta(days=1)
        self.assertEqual(result['2026-12-31'], [28, (2026, 12, 3)])
        self.assertEqual(result['2027-01-01'], [29, (2026, 12, 3)])
        self.assertEqual(result['2027-01-04'], [32, (2026, 12, 3)])
        self.assertEqual(result['2027-01-05'], [0, (2027, 1, 5)])
        baseline.check(self, 'calendar_year_end', result)

    def test_march_2027_reading_day(self):
        utime.set_clock(2027, 3, 4, 12, 0)
        dates = SMM.load_collect_date(2027)
        self.assertEqual(BP35A1.last_collect_day(dates), (2027, 3, 4))
        self.assertEqual(BP35A1.days_after_collect(dates), 0)

    def test_billing_month_is_the_month_of_the_upcoming_reading_day(self):
        # worked out here from the calendar itself: the first reading day after today, whatever the month
        readings = sorted(datetime.date(int(key[:4]), int(key[5:]), day) for key, day in CALENDAR.items())
        result = {}
        day = datetime.date(2026, 11, 25)
        while day <= datetime.date(2027, 2, 10):
            utime.set_clock(day.year, day.month, day.day, 12, 0)
            upcoming = [reading for reading in readings if reading > day][0]
            billing = SMM.billing_month(SMM.load_collect_date(day.year))
            self.assertEqual(billing, (upcoming.year, upcoming.month), day)
            result[day.isoformat()] = '%04d-%02d' % billing
            day += datetime.timedelta(days=1)
        self.assertEqual(result['2026-12-02'], '2026-12')     # the day before the December reading
        self.assertEqual(result['2026-12-03'], '2027-01')     # a reading day closes its own bill
        self.assertEqual(result['2026-12-29'], '2027-01')
        self.assertEqual(result['2027-01-04'], '2027-01')
        self.assertEqual(result['2027-01-05'], '2027-02')

    def test_billing_month_for_the_bill_of_march_2026(self):
        # the real bill: read on 4 March 2026 for 3 February to 3 March, at the 2026-03 rates
        dates = [3, 5, 3, 4, 6, 7, 4, 6, 4, 3, 5, 4, 3]       # February the 3rd, March the 4th
        for day in (3, 15, 28):
            utime.set_clock(2026, 2, day, 12, 0)
            self.assertEqual(SMM.billing_month(dates), (2026, 3))
        utime.set_clock(2026, 3, 3, 12, 0)
        self.assertEqual(SMM.billing_month(dates), (2026, 3))
        utime.set_clock(2026, 3, 4, 12, 0)
        self.assertEqual(SMM.billing_month(dates), (2026, 4))

    # -- accept_calendar(): a candidate calendar, as used by config push -------------------

    def candidate(self, text):
        path = os.path.join(self.tmp, 'calendar.json.new')
        with open(path, 'wb') as f:
            f.write(text)
        return path

    def test_accept_calendar_has_the_reading_days_rebuilt(self):
        saved = SMM.collect_year
        self.addCleanup(setattr, SMM, 'collect_year', saved)
        SMM.collect_year = 2026
        with open(os.path.join(DATA, 'calendar.json'), 'rb') as f:
            SMM.accept_calendar('calendar.json', self.candidate(f.read()))
        self.assertIsNone(SMM.collect_year)              # no year matches: the 60 s block rebuilds the list
        SMM.collect_year = 2026
        SMM.accept_calendar('calendar.json', self.candidate(b'{"collect_date": {}}'))    # no months yet is usable
        self.assertIsNone(SMM.collect_year)

    def test_accept_calendar_refuses_what_cannot_be_used(self):
        saved = SMM.collect_year
        self.addCleanup(setattr, SMM, 'collect_year', saved)
        SMM.collect_year = 2026
        for text in (b'{"collect_base": 2}',                                # no reading days
                     b'{"collect_date": [3, 5, 3]}',                        # not keyed by month
                     b'{"collect_date": {"2027-13": 5}}',                   # no such month
                     b'{"collect_date": {"2027/01": 5}}',
                     b'{"collect_date": {"January": 5}}',
                     b'{"collect_date": {"2027-01": 0}}',                   # no such day
                     b'{"collect_date": {"2027-01": 29}}',
                     b'{"collect_date": {"2027-01": "5th"}}'):
            with self.assertRaises(Exception, msg=text):
                SMM.accept_calendar('calendar.json', self.candidate(text))
            self.assertEqual(SMM.collect_year, 2026, text)   # nothing is rebuilt

    # -- negative: a calendar that cannot be used must not stop the device -----

    def test_no_calendar_file(self):
        SMM.calendar_file = os.path.join(self.tmp, 'none.json')
        with self.assertLogs('SMM', 'WARNING'):
            self.assertEqual(SMM.load_collect_date(2027), [4] * 13)

    def test_calendar_is_not_json(self):
        self.calendar_with('{"collect_date": {"2027-01": 5')
        with self.assertLogs('SMM', 'WARNING'):
            self.assertEqual(SMM.load_collect_date(2027), [4] * 13)

    def test_calendar_has_no_collect_date(self):
        self.calendar_with('{"collect_base": 2}')
        with self.assertLogs('SMM', 'WARNING'):
            self.assertEqual(SMM.load_collect_date(2027), [4] * 13)

    def test_calendar_in_the_old_list_format(self):
        # a calendar_<year>.json renamed by hand: the list is not usable as a month lookup
        self.calendar_with('{"collect_year": 2026, "collect_date": [2, 5, 3, 4, 6, 7, 4, 6, 4, 3, 5, 4, 3]}')
        with self.assertLogs('SMM', 'WARNING'):
            self.assertEqual(SMM.load_collect_date(2027), [4] * 13)

    def test_calendar_with_a_value_that_is_not_a_day(self):
        self.calendar_with('{"collect_date": {"2027-01": "soon"}}')
        with self.assertLogs('SMM', 'WARNING'):
            self.assertEqual(SMM.load_collect_date(2027), [4] * 13)


class ScraperTest(unittest.TestCase):
    """utils/tepco_kenshinbi.py against saved copies of the TEPCO pages."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.out = os.path.join(self.tmp, 'new_calendar.json')
        self.addCleanup(shutil.rmtree, self.tmp)

    def run_scraper(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = tepco_kenshinbi.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def load(self, path=None):
        with open(path or self.out, encoding='utf-8') as f:
            return json.load(f)

    def test_one_page_maps_the_fiscal_year_to_calendar_months(self):
        year, months = tepco_kenshinbi.monthly_dates('2', url(os.path.join(PAGES, 'calendar.html')))
        self.assertEqual(year, 2027)
        self.assertEqual(sorted(months)[0], '2027-04')
        self.assertEqual(sorted(months)[-1], '2028-03')
        self.assertEqual(len(months), 12)
        self.assertEqual((months['2027-12'], months['2028-01'], months['2028-03']), (3, 5, 6))

    def test_current_and_previous_fiscal_year(self):
        # the main page shows fiscal 2027; fiscal 2026 is fetched from 2026.html beside it
        code, _, _ = self.run_scraper('2', self.out, '--url', url(os.path.join(PAGES, 'calendar.html')))
        self.assertEqual(code, 0)
        result = self.load()
        self.assertEqual(result['collect_base'], 2)
        self.assertEqual(len(result['collect_date']), 24)
        self.assertEqual(result['collect_date'], CALENDAR)
        self.assertIn('last_updated', result)
        result.pop('last_updated')
        baseline.check(self, 'calendar_scraped', result)

    def test_merges_into_existing_file(self):
        existing = os.path.join(self.tmp, 'calendar.json')
        with open(existing, 'w', encoding='utf-8') as f:
            json.dump({'collect_base': 2, 'last_updated': 'earlier',
                       'collect_date': {'2026-03': 4, '2027-01': 9}}, f)
        code, _, _ = self.run_scraper('2', existing, self.out, '--url', url(os.path.join(PAGES, 'calendar.html')))
        self.assertEqual(code, 0)
        result = self.load()
        self.assertEqual(result['collect_date']['2026-03'], 4)       # an older month is kept
        self.assertEqual(result['collect_date']['2027-01'], 5)       # a published month replaces what was there
        self.assertEqual(len(result['collect_date']), 25)
        self.assertNotEqual(result['last_updated'], 'earlier')

    def test_unchanged_data_differs_only_in_its_timestamp(self):
        # the scraper stamps every run; refresh.sh then keeps the old file, because the data is the same
        existing = os.path.join(DATA, 'calendar.json')
        code, _, _ = self.run_scraper('2', existing, self.out, '--url', url(os.path.join(PAGES, 'calendar.html')))
        self.assertEqual(code, 0)
        with open(existing, encoding='utf-8') as f:
            before = json.load(f)
        self.assertNotEqual(self.load()['last_updated'], before['last_updated'])
        self.assertEqual(samedata.main([existing, self.out]), 0)

    def test_previous_year_page_missing(self):
        only = os.path.join(self.tmp, 'pages')
        os.mkdir(only)
        shutil.copy(os.path.join(PAGES, 'calendar.html'), only)
        code, _, err = self.run_scraper('2', self.out, '--url', url(os.path.join(only, 'calendar.html')))
        self.assertEqual(code, 0)
        self.assertEqual(len(self.load()['collect_date']), 12)
        self.assertIn('2026.html', err)

    # -- negative -------------------------------------------------------------

    def test_page_without_a_table(self):
        code, _, err = self.run_scraper('2', self.out, '--url', url(os.path.join(PAGES, 'no_table.html')))
        self.assertEqual(code, 1)
        self.assertFalse(os.path.exists(self.out))
        self.assertIn('ERROR', err)

    def test_unknown_district_code(self):
        code, _, err = self.run_scraper('77', self.out, '--url', url(os.path.join(PAGES, 'calendar.html')))
        self.assertEqual(code, 1)
        self.assertFalse(os.path.exists(self.out))

    def test_page_cannot_be_fetched(self):
        code, _, err = self.run_scraper('2', self.out, '--url', url(os.path.join(self.tmp, 'gone.html')))
        self.assertEqual(code, 1)
        self.assertFalse(os.path.exists(self.out))


if __name__ == '__main__':
    unittest.main()
