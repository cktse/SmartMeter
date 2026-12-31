"""configsync.py: a data file pushed over MQTT is checked by its action and only then replaces the one on flash."""
import binascii
import json
import logging
import os
import shutil
import tempfile
import unittest

import utime

import chargedb
import configsync
import SMM

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')
OLD = b'{"collect_base": 2, "collect_date": {"2026-12": 3}}'
NEW = b'{"collect_base": 2, "collect_date": {"2026-12": 3, "2027-01": 5}}'
NAME = 'calendar.json'
OTHER = 'tepco_b.json'


def crc(payload):
    return '%08x' % binascii.crc32(payload)


class ConfigSyncTestCase(unittest.TestCase):
    """A folder that stands for the device's flash, and a rule table whose actions record what they were given."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        for name in (NAME, OTHER):
            with open(os.path.join(self.dir, name), 'wb') as f:
                f.write(OLD)
        self.checked = []       # (name, path, what the candidate held, what the file in use held) per action call
        self.sync = configsync.ConfigSync({NAME: self.action, OTHER: self.action}, dir=self.dir)

    def action(self, name, path):
        with open(path, 'rb') as f:
            self.checked.append((name, path, f.read(), self.on_flash(name)))

    def refuse(self, name, path):
        self.action(name, path)
        raise ValueError('collect_date missing')

    def on_flash(self, name=NAME):
        try:
            with open(os.path.join(self.dir, name), 'rb') as f:
                return f.read()
        except OSError:
            return None

    def files(self):
        return sorted(os.listdir(self.dir))

    def receive(self, name, payload):
        self.sync.receive(('echonet/config/' + name).encode(), payload)

    def push(self, payload, name=NAME):
        """One message, received and then handled: the result for that file."""
        self.receive(name, payload)
        handled = self.sync.step()
        self.assertEqual([n for n, _ in handled], [name])
        return handled[0][1]


class ReceiveTest(ConfigSyncTestCase):
    """receive() is the umqtt callback: it keeps a message and does nothing else."""

    def test_receive_only_keeps_the_message(self):
        before = os.stat(os.path.join(self.dir, NAME)).st_mtime_ns
        self.receive(NAME, NEW)
        self.receive(OTHER, b'not even JSON')
        self.assertEqual(self.files(), [NAME, OTHER])                       # nothing written
        self.assertEqual(os.stat(os.path.join(self.dir, NAME)).st_mtime_ns, before)
        self.assertEqual(self.checked, [])                                  # no action called
        self.assertEqual(self.sync.results, {})
        self.assertEqual(sorted(self.sync.pending), [NAME, OTHER])

    def test_files_without_a_rule_are_not_kept(self):
        for name in ('SmartMeter.json', 'smartmeter.json', 'tokyo_gas_1.json', 'main.py', NAME + '.new', ''):
            self.receive(name, b'{"wifi_password": "x"}')
        self.assertEqual(self.sync.pending, {})
        self.assertEqual(self.sync.step(), [])
        self.assertEqual(self.sync.results, {})
        self.assertEqual(self.files(), [NAME, OTHER])

    def test_topic_prefix_does_not_matter(self):
        self.sync.receive(b'home/meter/config/' + NAME.encode(), NEW)
        self.assertEqual(list(self.sync.pending), [NAME])

    def test_later_message_for_the_same_file_replaces_the_earlier_one(self):
        self.receive(NAME, b'garbage')
        self.receive(NAME, OLD)
        self.assertEqual(self.sync.step(), [(NAME, 'unchanged')])


class StepTest(ConfigSyncTestCase):
    """step() handles what was received: compare, check through the file's action, replace, record."""

    # -- positive -------------------------------------------------------------

    def test_nothing_waiting(self):
        self.assertEqual(self.sync.step(), [])

    def test_changed_file_is_checked_and_then_replaces_the_old_one(self):
        self.assertEqual(self.push(NEW), 'ok')
        self.assertEqual(self.on_flash(), NEW)
        self.assertEqual(self.files(), [NAME, OTHER])                       # no candidate left behind
        # the action was given the candidate while the file in use was still the old one
        self.assertEqual(self.checked, [(NAME, os.path.join(self.dir, NAME) + '.new', NEW, OLD)])
        self.assertEqual(self.sync.results[NAME], {'result': 'ok', 'crc32': crc(NEW)})
        self.assertEqual(self.sync.pending, {})

    def test_identical_payload_writes_nothing_and_calls_no_action(self):
        before = os.stat(os.path.join(self.dir, NAME)).st_mtime_ns
        self.assertEqual(self.push(OLD), 'unchanged')
        self.assertEqual(self.checked, [])
        self.assertEqual(self.files(), [NAME, OTHER])
        self.assertEqual(os.stat(os.path.join(self.dir, NAME)).st_mtime_ns, before)
        self.assertEqual(self.sync.results[NAME], {'result': 'unchanged', 'crc32': crc(OLD)})

    def test_everything_received_is_handled_in_one_call(self):
        # at a connect the broker sends all its retained files at once, inside subscribe()
        self.receive(OTHER, NEW)
        self.receive(NAME, OLD)
        self.assertEqual(self.sync.step(), [(NAME, 'unchanged'), (OTHER, 'ok')])
        self.assertEqual([entry[0] for entry in self.checked], [OTHER])
        self.assertEqual(self.sync.step(), [])                              # handled once

    def test_results_are_kept_from_one_step_to_the_next(self):
        self.push(NEW)
        self.push(b'garbage', OTHER)
        self.assertEqual(self.sync.results, {NAME: {'result': 'ok', 'crc32': crc(NEW)},
                                             OTHER: {'result': 'rejected: not JSON'}})

    def test_file_the_device_does_not_have_yet(self):
        os.remove(os.path.join(self.dir, NAME))
        self.assertEqual(self.push(NEW), 'ok')
        self.assertEqual(self.on_flash(), NEW)

    def test_leftover_candidate_is_overwritten(self):
        # a power loss during an earlier apply can leave one behind
        with open(os.path.join(self.dir, NAME) + '.new', 'wb') as f:
            f.write(b'half a fi')
        self.assertEqual(self.push(NEW), 'ok')
        self.assertEqual(self.on_flash(), NEW)
        self.assertEqual(self.files(), [NAME, OTHER])

    def test_payload_is_stored_byte_for_byte(self):
        payload = '{"note": "検針日", "collect_date": {}}\n'.encode('utf-8')
        self.assertEqual(self.push(payload), 'ok')
        self.assertEqual(self.on_flash(), payload)
        self.assertEqual(self.push(payload), 'unchanged')

    # -- negative: the file on flash is untouched, no candidate is left, no checksum is reported ----

    def rejected(self, result, why):
        self.assertTrue(result.startswith('rejected: '), result)
        self.assertIn(why, result)
        self.assertEqual(self.sync.results[NAME], {'result': result})
        self.assertEqual(self.on_flash(), OLD)
        self.assertEqual(self.files(), [NAME, OTHER])

    def test_empty_payload(self):
        # what a broker sends when a retained message is cleared
        self.rejected(self.push(b''), 'empty')
        self.assertEqual(self.checked, [])

    def test_oversized_payload(self):
        self.rejected(self.push(json.dumps({'padding': 'x' * 9000}).encode()), 'limit')
        small = configsync.ConfigSync({NAME: self.action}, dir=self.dir, limit=200)
        small.receive(NAME.encode(), json.dumps({'padding': 'x' * 100}).encode())
        self.assertEqual(small.step(), [(NAME, 'ok')])

    def test_malformed_json(self):
        self.rejected(self.push(b'{"collect_date": {"2026-12": 3'), 'not JSON')
        self.rejected(self.push(b'hello'), 'not JSON')
        self.rejected(self.push(b'\xff\xfe\x00{'), 'not JSON')
        self.assertEqual(self.checked, [])

    def test_json_that_is_not_an_object(self):
        self.rejected(self.push(b'[1, 2, 3]'), 'not a JSON object')
        self.rejected(self.push(b'42'), 'not a JSON object')
        self.assertEqual(self.checked, [])

    def test_file_its_action_refuses(self):
        self.sync.rules[NAME] = self.refuse
        self.rejected(self.push(NEW), 'collect_date missing')
        self.assertEqual(len(self.checked), 1)

    def test_rename_that_fails(self):
        # if the firmware cannot rename over an existing file, the old file must survive
        original = os.rename

        def rename(old, new):
            raise OSError(17, 'EEXIST')
        os.rename = rename
        self.addCleanup(setattr, os, 'rename', original)
        self.rejected(self.push(NEW), 'EEXIST')

    def test_flash_that_cannot_be_written(self):
        sync = configsync.ConfigSync({NAME: self.action}, dir=os.path.join(self.dir, 'missing'))
        sync.receive(NAME.encode(), NEW)
        (name, result), = sync.step()
        self.assertTrue(result.startswith('rejected: '), result)
        self.assertEqual(self.on_flash(), OLD)


class AppRulesTest(unittest.TestCase):
    """The rule table as apps/SMM.py builds it: the calculator's files and the calendar, with their real actions."""

    TARIFF = ['nencho_saiene.json', 'tepco_b.json']
    MONTH = (2027, 1)

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        for name in self.TARIFF + ['calendar.json']:
            shutil.copy(os.path.join(DATA, name), self.dir)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.dir)                              # the calculator opens its files by bare name
        utime.set_clock(2026, 12, 22, 9, 40)
        saved = (SMM.collect_year, SMM.logger)
        self.addCleanup(lambda: (setattr(SMM, 'collect_year', saved[0]), setattr(SMM, 'logger', saved[1])))
        SMM.collect_year = 2026
        SMM.logger = logging.getLogger('SMM')

        self.calculator = chargedb.CalcCharge()
        self.rules = {'calendar.json': SMM.accept_calendar}

    def use(self):
        """Finish the table once the calculator knows its files, as the app does after its first charge call."""
        for name in self.calculator.json_files:
            self.rules[name] = lambda name, path: self.calculator.accept(name, path, '60')
        self.sync = configsync.ConfigSync(self.rules, dir=self.dir)

    def charge(self):
        self.calculator.load_charge_db(self.TARIFF, self.MONTH)
        return self.calculator.calc_charge('60', 300)

    def read(self, name):
        with open(os.path.join(self.dir, name), 'rb') as f:
            return f.read()

    def push(self, name, payload):
        self.sync.receive(('echonet/config/' + name).encode(), payload)
        return self.sync.step()

    def test_tariff_file_is_applied_and_the_next_charge_uses_it(self):
        before = self.charge()
        self.use()
        data = json.loads(self.read('nencho_saiene.json').decode())
        data['2027-01']['nencho'] += 1.0                # one yen more per kWh
        self.assertEqual(self.push('nencho_saiene.json', json.dumps(data).encode()), [('nencho_saiene.json', 'ok')])
        self.assertEqual(self.charge(), before + 300)   # no restart, same month

    def test_unusable_tariff_file_is_rejected_and_the_charge_is_unchanged(self):
        before = self.charge()
        self.use()
        (name, result), = self.push('tepco_b.json', b'{"default": {}}')
        self.assertTrue(result.startswith('rejected: '), result)
        self.assertEqual(self.charge(), before)

    def test_calendar_is_applied_and_the_reading_days_are_due_for_a_rebuild(self):
        self.charge()
        self.use()
        data = json.loads(self.read('calendar.json').decode())
        data['collect_date']['2026-12'] = 10
        payload = json.dumps(data).encode()
        self.assertEqual(self.push('calendar.json', payload), [('calendar.json', 'ok')])
        self.assertEqual(self.read('calendar.json'), payload)
        self.assertIsNone(SMM.collect_year)             # the app's year check rebuilds the list from the new file

    def test_unusable_calendar_is_rejected_and_nothing_is_rebuilt(self):
        self.charge()
        self.use()
        (name, result), = self.push('calendar.json', b'{"collect_date": {"2027-01": 40}}')
        self.assertTrue(result.startswith('rejected: '), result)
        self.assertEqual(SMM.collect_year, 2026)

    def restamped(self, name):
        """The file on flash with a new timestamp, as the Home Assistant host publishes it after a refresh."""
        data = json.loads(self.read(name).decode())
        data['default']['last_updated'] = '2099-01-01 00:00:00+09:00'
        return json.dumps(data).encode()

    def test_two_tariff_files_one_after_the_other(self):
        # the weekly refresh publishes the files seconds apart, with no charge calculation in between.
        # Seen on the device on 2026-12-31: the second was rejected with "'NoneType' object isn't iterable"
        self.charge()
        self.use()
        self.assertEqual(self.push('tepco_b.json', self.restamped('tepco_b.json')), [('tepco_b.json', 'ok')])
        self.assertEqual(self.push('nencho_saiene.json', self.restamped('nencho_saiene.json')),
                         [('nencho_saiene.json', 'ok')])
        self.assertGreater(self.charge(), 0)

    def test_two_tariff_files_replayed_together(self):
        # at a connect both arrive before step() runs
        self.charge()
        self.use()
        for name in self.TARIFF:
            self.sync.receive(('echonet/config/' + name).encode(), self.restamped(name))
        self.assertEqual(self.sync.step(), [('nencho_saiene.json', 'ok'), ('tepco_b.json', 'ok')])
        self.assertGreater(self.charge(), 0)

    def test_broken_tariff_file_on_flash_is_repaired_by_a_push(self):
        # the device started with an unusable file: its first charge calculation failed
        good = self.read('tepco_b.json')
        with open(os.path.join(self.dir, 'tepco_b.json'), 'wb') as f:
            f.write(b'{"default": {')
        with self.assertRaises(Exception):
            self.charge()
        self.use()                                      # the calculator still knows which files it wanted
        self.assertEqual(self.push('tepco_b.json', good), [('tepco_b.json', 'ok')])
        self.assertGreater(self.charge(), 0)


if __name__ == '__main__':
    unittest.main()
