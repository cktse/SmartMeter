"""Reading day functions in BP35A1.py: days_after_collect() and last_collect_day()."""
import datetime
import unittest

import utime

import baseline
import BP35A1
import history

# as loaded by the app on 2026-12-22: calendar_2026.json with index 0 overwritten by December
CALENDAR_2026 = [3, 5, 3, 4, 6, 7, 4, 6, 4, 3, 5, 4, 3]
FIRST = datetime.date(2026, 11, 25)
LAST = datetime.date(2027, 2, 10)


def at(date):
    utime.set_clock(date.year, date.month, date.day, 12, 0)


def table(collect_date):
    """days_after_collect and last_collect_day for every day in the range."""
    result = {}
    day = FIRST
    while day <= LAST:
        at(day)
        result[day.isoformat()] = [BP35A1.days_after_collect(collect_date),
                                   BP35A1.last_collect_day(collect_date)]
        day += datetime.timedelta(days=1)
    return result


class ReadingDayTest(unittest.TestCase):

    def test_every_day_across_year_end(self):
        baseline.check(self, 'reading_day_calendar_2026', table(CALENDAR_2026))

    def test_figures_seen_on_device(self):
        # the device wrote E5 = 19 all day on 2026-12-22
        at(datetime.date(2026, 12, 22))
        self.assertEqual(BP35A1.days_after_collect(CALENDAR_2026), 19)
        self.assertEqual(BP35A1.last_collect_day(CALENDAR_2026), (2026, 12, 3))

    def test_on_the_reading_day(self):
        at(datetime.date(2026, 12, 3))
        self.assertEqual(BP35A1.days_after_collect(CALENDAR_2026), 0)
        self.assertEqual(BP35A1.last_collect_day(CALENDAR_2026), (2026, 12, 3))

    def test_january_before_the_reading_day(self):
        # wraps to December of the previous year through index 0
        at(datetime.date(2027, 1, 3))
        self.assertEqual(BP35A1.days_after_collect(CALENDAR_2026), 31)
        self.assertEqual(BP35A1.last_collect_day(CALENDAR_2026), (2026, 12, 3))

    def test_today_minus_the_offset_is_the_reading_day(self):
        # the driver asks the history cache for last_collect_day(), and the meter for days_after_collect() days
        # back: the two must be the same day
        for collect_date in (CALENDAR_2026, [4] * 13, [1] * 13, [28] * 13):
            day = FIRST
            while day <= LAST:
                at(day)
                today = tuple(utime.localtime()[:3])
                asked = history.days_before(today, BP35A1.days_after_collect(collect_date))
                self.assertEqual(asked, BP35A1.last_collect_day(collect_date), day)
                day += datetime.timedelta(days=1)

    def test_scalar_reading_day(self):
        # SmartMeter.json fallback: one day of the month expanded to 13 entries
        baseline.check(self, 'reading_day_scalar_4', table([4] * 13))


if __name__ == '__main__':
    unittest.main()
