"""Charge calculation (chargedb.py, charge.py): current behaviour, including known defects."""
import json
import os
import shutil
import tempfile
import unittest

import utime

import baseline
import charge
import chargedb

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')

PLANS = ('tepco', 'tokyo_gas_1', 'tokyo_gas_1s', 'tokyo_gas_2')
AMPERAGES = ('30', '40', '60')
USAGES = (0, 120, 121, 300, 301, 633)
MONTHS = ((2026, 1, 1), (2026, 5, 1), (2026, 12, 1))
TEPCO_FILES = ['nencho_saiene.json', 'tepco_b.json']


class ChargeTest(unittest.TestCase):

    def setUp(self):
        # charge.py opens its data files by bare name
        self.cwd = os.getcwd()
        os.chdir(DATA)
        # each test starts without a cached rate table
        charge._db = chargedb.CalcCharge()
        utime.set_clock(2026, 12, 22, 9, 40)

    def tearDown(self):
        os.chdir(self.cwd)

    # -- positive ------------------------------------------------------------

    def test_grid(self):
        result = {}
        for plan in PLANS:
            func = getattr(charge, plan)
            for amperage in AMPERAGES:
                for month in MONTHS:
                    for usage in USAGES:
                        key = '%s %sA %04d-%02d %dkWh' % (plan, amperage, month[0], month[1], usage)
                        result[key] = func(amperage, usage, month)
        baseline.check(self, 'charge_grid', result)

    def test_figure_published_by_device(self):
        # monthly_charge published by the device on 2026-12-22 13:30 for 315.5 kWh
        self.assertEqual(charge.tepco('60', 315.5, (2026, 12, 1)), 12974)

    def test_each_band_is_priced_at_its_own_rate(self):
        # TEPCO bands in tests/data/tepco_b.json: 120 kWh at 29.85, to 300 kWh at 36.45, then 40.54
        month = (2026, 12, 1)
        basic, nencho, saiene = 2352.36, -4.65, 4.18

        def expected(usage, energy):
            return int(basic + energy + nencho * usage + int(saiene * usage))

        self.assertEqual(charge.tepco('60', 0, month), int(basic))
        self.assertEqual(charge.tepco('60', 100, month), expected(100, 100 * 29.85))
        self.assertEqual(charge.tepco('60', 120, month), expected(120, 120 * 29.85))
        self.assertEqual(charge.tepco('60', 200, month), expected(200, 120 * 29.85 + 80 * 36.45))
        self.assertEqual(charge.tepco('60', 300, month), expected(300, 120 * 29.85 + 180 * 36.45))
        self.assertEqual(charge.tepco('60', 400, month), expected(400, 120 * 29.85 + 180 * 36.45 + 100 * 40.54))

    def test_month_defaults_to_clock(self):
        self.assertEqual(charge.tepco('60', 300),
                         chargedb.CalcCharge(TEPCO_FILES, (2026, 12, 1)).calc_charge('60', 300))

    def test_passing_the_month_picks_up_new_rates(self):
        # what the app does: it passes (year, month) on every call, so a change of month reloads the rates
        december = chargedb.CalcCharge(TEPCO_FILES, (2026, 12, 1)).calc_charge('60', 300)
        january = chargedb.CalcCharge(TEPCO_FILES, (2027, 1, 1)).calc_charge('60', 300)
        self.assertNotEqual(december, january)

        self.assertEqual(charge.tepco('60', 300, (2026, 12)), december)
        self.assertEqual(charge.tepco('60', 300, (2027, 1)), january)
        self.assertEqual(charge.tepco('60', 300, (2026, 12)), december)

    def test_invalidate_makes_the_next_call_read_the_files_again(self):
        # a data file replaced on the running device: same month, new content
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        for name in TEPCO_FILES:
            shutil.copy(os.path.join(DATA, name), tmp)
        os.chdir(tmp)
        month = (2026, 12)
        before = charge.tepco('60', 300, month)

        with open('nencho_saiene.json', encoding='utf-8') as f:
            adjustments = json.load(f)
        adjustments['2026-12']['nencho'] += 1.0             # one yen more per kWh
        with open('nencho_saiene.json', 'w', encoding='utf-8') as f:
            json.dump(adjustments, f)

        self.assertEqual(charge.tepco('60', 300, month), before)             # still the rates read earlier
        charge._db.invalidate()
        self.assertEqual(charge._db.json_files, TEPCO_FILES)                 # the file list survives
        self.assertEqual(charge.tepco('60', 300, month), before + 300)

    # -- accept(): a candidate for one of the data files, as used by config push ---------

    def candidate(self, text):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        path = os.path.join(tmp, 'candidate.new')
        with open(path, 'wb') as f:
            f.write(text)
        return path

    def test_accept_usable_candidate_and_reload_at_the_next_calculation(self):
        charge.tepco('60', 300, (2027, 1))
        with open('tepco_b.json', 'rb') as f:
            path = self.candidate(f.read())
        charge._db.accept('tepco_b.json', path, '60')
        self.assertFalse(charge._db.loaded)                      # the next calculation reads the files again
        self.assertEqual(charge._db.json_files, TEPCO_FILES)     # and the calculator still knows which they are

    def test_accept_again_before_the_next_calculation(self):
        # two files replaced in a row: the second check must not depend on a calculation in between
        charge.tepco('60', 300, (2027, 1))
        for name in TEPCO_FILES:
            with open(name, 'rb') as f:
                charge._db.accept(name, self.candidate(f.read()), '60')
        self.assertEqual(charge.tepco('60', 300, (2027, 1)),
                         chargedb.CalcCharge(TEPCO_FILES, (2027, 1)).calc_charge('60', 300))

    def test_accept_refuses_a_tariff_file_without_rates(self):
        before = charge.tepco('60', 300, (2027, 1))
        with self.assertRaises(Exception):
            charge._db.accept('tepco_b.json', self.candidate(b'{"default": {}}'), '60')
        self.assertTrue(charge._db.loaded)                       # nothing to reload: the file in use is untouched
        self.assertEqual(charge.tepco('60', 300, (2027, 1)), before)

    def test_accept_refuses_adjustments_without_the_month_in_use(self):
        charge.tepco('60', 300, (2027, 1))
        with self.assertRaises(Exception):
            charge._db.accept('nencho_saiene.json',
                              self.candidate(b'{"2026-01": {"nencho": -1.0, "saiene": 3.98}}'), '60')

    def test_accept_refuses_adjustments_of_the_wrong_shape(self):
        charge.tepco('60', 300, (2027, 1))
        with self.assertRaises(Exception):
            charge._db.accept('nencho_saiene.json', self.candidate(b'{"2027-01": 5, "default": {}}'), '60')

    def test_accept_refuses_a_plan_without_the_contracted_amperage(self):
        charge.tepco('60', 300, (2027, 1))
        with open('tepco_b.json', 'rb') as f:
            path = self.candidate(f.read())
        with self.assertRaises(Exception):
            charge._db.accept('tepco_b.json', path, '75')

    def test_accept_before_the_calculator_has_been_used(self):
        with open('tepco_b.json', 'rb') as f:
            path = self.candidate(f.read())
        with self.assertRaises(Exception):
            charge._db.accept('tepco_b.json', path, '60')

    # -- negative: known defects, recorded as they behave today --------------

    def test_missing_fuel_adjustment_is_silently_zero(self):
        # 2027-02 has a renewable levy and no fuel adjustment yet
        result = {'2027-02 300kWh': charge.tepco('60', 300, (2027, 2, 1)),
                  'has_nencho': 'nencho' in charge._db.db,
                  'has_saiene': 'saiene' in charge._db.db}
        self.assertFalse(result['has_nencho'])
        baseline.check(self, 'charge_missing_fuel_adjustment', result)

    def test_month_absent_from_adjustments_is_silently_zero(self):
        result = {'2030-01 300kWh': charge.tepco('60', 300, (2030, 1, 1)),
                  'has_nencho': 'nencho' in charge._db.db,
                  'has_saiene': 'saiene' in charge._db.db}
        self.assertFalse(result['has_nencho'] or result['has_saiene'])
        baseline.check(self, 'charge_month_absent', result)

    def test_month_is_not_re_resolved_after_first_use(self):
        december = chargedb.CalcCharge(TEPCO_FILES, (2026, 12, 1)).calc_charge('60', 300)
        january = chargedb.CalcCharge(TEPCO_FILES, (2027, 1, 1)).calc_charge('60', 300)
        self.assertNotEqual(december, january)

        self.assertEqual(charge.tepco('60', 300), december)
        utime.set_clock(2027, 1, 10, 9, 40)
        # still December's rates: the month was resolved on the first call only
        self.assertEqual(charge.tepco('60', 300), december)

    def test_usage_as_list_raises(self):
        # calc_charge() calls sum() on the list type, not on the argument
        with self.assertRaises(TypeError):
            charge.tepco('60', [1.0, 2.0, 3.0], (2026, 12, 1))

    # -- negative: bad input --------------------------------------------------

    def test_amperage_not_in_plan(self):
        with self.assertRaises(KeyError):
            charge.tepco('25', 300, (2026, 12, 1))

    def test_data_file_missing(self):
        with self.assertRaises(OSError):
            chargedb.CalcCharge(['no_such_file.json'], (2026, 12, 1))


if __name__ == '__main__':
    unittest.main()
