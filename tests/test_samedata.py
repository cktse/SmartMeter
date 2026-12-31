"""utils/samedata.py and utils/refresh.sh: a refresh that brought no new data keeps the old file."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import samedata

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, 'tests', 'data')
UTILS = os.path.join(ROOT, 'utils')
FILES = ('tepco_b.json', 'nencho_saiene.json', 'calendar.json')


def restamped(path, stamp='2099-01-01 00:00:00+09:00'):
    """The file's data with every timestamp replaced, as a scraper writes it when it finds nothing new."""
    with open(path, encoding='utf-8') as f:
        data = json.load(f)
    if 'last_updated' in data:
        data['last_updated'] = stamp                    # the calendar keeps it at the top
    if 'last_updated' in data.get('default', {}):
        data['default']['last_updated'] = stamp         # the tariff files keep it under default
    return data


class SameDataTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    def new(self, data, text=None):
        path = os.path.join(self.tmp, 'new.json')
        with open(path, 'w', encoding='utf-8') as f:
            f.write(json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) if text is None else text)
        return path

    def same(self, old, new):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            return samedata.main([old, new]) == 0

    # -- positive -------------------------------------------------------------

    def test_only_the_timestamp_differs(self):
        for name in FILES:
            old = os.path.join(DATA, name)
            data = restamped(old)
            with open(old, encoding='utf-8') as f:
                self.assertNotEqual(json.load(f), data, name)       # the files do differ, in their timestamp
            self.assertTrue(self.same(old, self.new(data)), name)

    def test_file_compared_with_itself(self):
        for name in FILES:
            self.assertTrue(self.same(os.path.join(DATA, name), os.path.join(DATA, name)))

    def test_layout_of_the_text_does_not_matter(self):
        old = os.path.join(DATA, 'calendar.json')
        self.assertTrue(self.same(old, self.new(None, json.dumps(restamped(old)))))     # one line, other key order

    # -- negative -------------------------------------------------------------

    def test_changed_value(self):
        old = os.path.join(DATA, 'nencho_saiene.json')
        data = restamped(old)
        data['2026-12']['nencho'] += 0.01
        self.assertFalse(self.same(old, self.new(data)))

    def test_added_month(self):
        old = os.path.join(DATA, 'calendar.json')
        data = restamped(old)
        data['collect_date']['2028-04'] = 5
        self.assertFalse(self.same(old, self.new(data)))

    def test_removed_month(self):
        old = os.path.join(DATA, 'calendar.json')
        data = restamped(old)
        del data['collect_date']['2026-04']
        self.assertFalse(self.same(old, self.new(data)))

    def test_changed_rate_table(self):
        old = os.path.join(DATA, 'tepco_b.json')
        data = restamped(old)
        data['default']['tiers'][0][1] += 1
        self.assertFalse(self.same(old, self.new(data)))

    def test_file_that_is_not_json(self):
        old = os.path.join(DATA, 'calendar.json')
        self.assertFalse(self.same(old, self.new(None, '<html>503</html>')))
        self.assertFalse(self.same(self.new(None, ''), old))

    def test_missing_file(self):
        old = os.path.join(DATA, 'calendar.json')
        self.assertFalse(self.same(os.path.join(self.tmp, 'none.json'), old))
        self.assertFalse(self.same(old, os.path.join(self.tmp, 'none.json')))


@unittest.skipUnless(shutil.which('bash'), 'refresh.sh needs a shell')
class RefreshTest(unittest.TestCase):
    """refresh.sh with stand-ins for the three scrapers, which would otherwise fetch from the utility web sites."""

    STUB = ("import os, shutil, sys\n"
            "open('ran_' + os.path.basename(sys.argv[0]), 'w').close()\n"
            "out = sys.argv[-1]\n"
            "scraped = 'scraped_' + out[len('new_'):]     # what this run of the scraper finds\n"
            "if not os.path.exists(scraped):\n"
            "    sys.exit(1)\n"
            "shutil.copy(scraped, out)\n")

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        for name in ('refresh.sh', 'samedata.py'):
            shutil.copy(os.path.join(UTILS, name), self.dir)
        for scraper in ('tepco_scraper.py', 'tokyo_adj_scraper.py', 'tepco_kenshinbi.py'):
            with open(os.path.join(self.dir, scraper), 'w') as f:
                f.write(self.STUB)
        for name in FILES:
            shutil.copy(os.path.join(DATA, name), self.dir)                 # the current files
            self.scraped(name, restamped(os.path.join(DATA, name)))         # by default: nothing new

    def scraped(self, name, data):
        with open(os.path.join(self.dir, 'scraped_' + name), 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False, sort_keys=True)

    def refresh(self, *args, shell='bash', cwd=None, script='refresh.sh'):
        # the interpreter is given, as on a machine where it is not called python3
        return subprocess.run([shell, script] + list(args), cwd=cwd or self.dir, capture_output=True, text=True,
                              env=dict(os.environ, PYTHON=sys.executable))

    def ran(self):
        """The scrapers that were started."""
        return sorted(name[len('ran_'):] for name in os.listdir(self.dir) if name.startswith('ran_'))

    def read(self, name):
        with open(os.path.join(self.dir, name), 'rb') as f:
            return f.read()

    def original(self, name):
        with open(os.path.join(DATA, name), 'rb') as f:
            return f.read()

    def left_over(self):
        return sorted(name for name in os.listdir(self.dir) if name.startswith(('new_', 'old_')))

    def new_fuel_adjustment(self):
        data = restamped(os.path.join(DATA, 'nencho_saiene.json'))
        data['2027-03'] = {'nencho': -7.5, 'saiene': 4.18}                  # next month's figure was published
        self.scraped('nencho_saiene.json', data)
        return data

    def test_no_new_data_leaves_every_file_untouched(self):
        result = self.refresh()
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in FILES:
            self.assertEqual(self.read(name), self.original(name), name)    # byte for byte, old timestamp included
        self.assertEqual(self.left_over(), [])

    def test_new_data_replaces_the_file_and_keeps_the_previous_one(self):
        data = self.new_fuel_adjustment()
        result = self.refresh()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(self.read('nencho_saiene.json').decode()), data)
        self.assertEqual(self.read('old_nencho_saiene.json'), self.original('nencho_saiene.json'))
        for name in ('tepco_b.json', 'calendar.json'):
            self.assertEqual(self.read(name), self.original(name), name)
        self.assertEqual(self.left_over(), ['old_nencho_saiene.json'])

    def test_failed_scraper_keeps_the_file(self):
        os.remove(os.path.join(self.dir, 'scraped_calendar.json'))
        result = self.refresh()
        self.assertEqual(result.returncode, 1)
        self.assertIn('keeping calendar.json', result.stderr)
        for name in FILES:
            self.assertEqual(self.read(name), self.original(name), name)

    def test_first_run_without_a_current_file(self):
        os.remove(os.path.join(self.dir, 'calendar.json'))
        result = self.refresh()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(self.read('calendar.json').decode()),
                         restamped(os.path.join(DATA, 'calendar.json')))

    # -- one file at a time, as Home Assistant calls it ------------------------

    def test_without_a_name_every_scraper_runs(self):
        self.refresh()
        self.assertEqual(self.ran(), ['tepco_kenshinbi.py', 'tepco_scraper.py', 'tokyo_adj_scraper.py'])

    def test_named_file_runs_only_its_scraper(self):
        for name, scraper in (('tepco_b.json', 'tepco_scraper.py'), ('nencho_saiene.json', 'tokyo_adj_scraper.py'),
                              ('calendar.json', 'tepco_kenshinbi.py')):
            for marker in self.ran():
                os.remove(os.path.join(self.dir, 'ran_' + marker))
            result = self.refresh(name)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.ran(), [scraper], name)

    def test_named_file_with_new_data(self):
        data = self.new_fuel_adjustment()
        self.scraped('calendar.json', {'collect_base': 2, 'collect_date': {'2030-01': 7}})     # must not be taken
        result = self.refresh('nencho_saiene.json')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(self.read('nencho_saiene.json').decode()), data)
        self.assertEqual(self.read('calendar.json'), self.original('calendar.json'))

    def test_named_file_whose_scraper_fails(self):
        # the exit status is that scraper's, and a failure of another scraper does not count
        os.remove(os.path.join(self.dir, 'scraped_calendar.json'))
        self.assertEqual(self.refresh('calendar.json').returncode, 1)
        self.assertEqual(self.refresh('tepco_b.json').returncode, 0)

    def test_unknown_name_runs_nothing(self):
        result = self.refresh('SmartMeter.json')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('SmartMeter.json', result.stderr)
        self.assertEqual(self.ran(), [])
        for name in FILES:
            self.assertEqual(self.read(name), self.original(name), name)

    # -- where and how it is started -------------------------------------------

    def test_started_from_another_directory(self):
        # Home Assistant starts it from its own directory, with the full path of the script
        data = self.new_fuel_adjustment()
        elsewhere = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, elsewhere)
        result = self.refresh(cwd=elsewhere, script=os.path.join(self.dir, 'refresh.sh'))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(self.read('nencho_saiene.json').decode()), data)
        self.assertEqual(os.listdir(elsewhere), [])                         # nothing written where it was started

    def test_started_with_sh(self):
        # Home Assistant runs it as `sh refresh.sh <name>`
        data = self.new_fuel_adjustment()
        result = self.refresh('nencho_saiene.json', shell='sh')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(self.read('nencho_saiene.json').decode()), data)

    def test_interpreter_defaults_to_python3(self):
        with open(os.path.join(self.dir, 'refresh.sh')) as f:
            self.assertIn('${PYTHON:-python3}', f.read())


if __name__ == '__main__':
    unittest.main()
