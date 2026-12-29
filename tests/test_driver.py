"""BP35A1.py driver: frame parsing, request and reply sequencing, and the join sequence.

Every test talks to the scripted UART in tests/shim/machine.py. The frames were recorded from a real meter.
"""
import json
import os
import unittest

import machine
import utime

import baseline
import BP35A1

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')

with open(os.path.join(DATA, 'frames.json'), encoding='utf-8') as f:
    FRAMES = json.load(f)        # property code -> recorded reply line
with open(os.path.join(DATA, 'exchanges.json'), encoding='utf-8') as f:
    RECORDED = json.load(f)      # recorded lines and the recorded join conversation

ADDR = 'FE80:0000:0000:0000:021C:6400:6014:21A3'    # the meter, as in the recorded frames
SENT_OK = 'EVENT 21 %s 00' % ADDR
SENT_FAILED = 'EVENT 21 %s 01' % ADDR
CALENDAR_2026 = [3, 5, 3, 4, 6, 7, 4, 6, 4, 3, 5, 4, 3]


def with_tid(line, tid):
    """A recorded reply line with its transaction ID replaced."""
    fields = line.split(' ')
    fields[8] = fields[8][:4] + '%04X' % tid + fields[8][8:]
    return ' '.join(fields)


def request(epc, tid, value=None):
    """The ECHONET Lite frame the driver is expected to send: a read, or a write when value is given.

    epc is one property code, or a tuple of them for a read of several properties in one frame.
    """
    header = b'\x10\x81' + bytes([tid >> 8, tid & 0xFF]) + b'\x05\xFF\x01' + b'\x02\x88\x01'
    if value is not None:
        return header + b'\x61' + b'\x01' + bytes([int(epc, 16), 1, value])
    epcs = (epc,) if isinstance(epc, str) else epc
    return header + b'\x62' + bytes([len(epcs)]) + b''.join(bytes([int(code, 16), 0]) for code in epcs)


def exchange(epc, tid, lines, value=None):
    """Script steps for one request: the SKSENDTO header, then the frame, which releases the lines."""
    frame = request(epc, tid, value)
    return [('SKSENDTO 1 %s 0E1A 1 %04X ' % (ADDR, len(frame)), []), (frame, lines)]


def delivered(epc, tid, *replies, value=None):
    return exchange(epc, tid, ['', SENT_OK, 'OK'] + list(replies), value)


BOTH = ('E7', 'E8')      # instantaneous power and currents, asked for in one request


def both(tid=1, power=None, current=None, service='72'):
    """The meter's reply to a read of E7 and E8, as recorded on 2026-12-29: 3396 W, 18.0 A and 12.0 A.

    power and current replace a whole property (code, length and value in hex), and service the service code,
    for the cases the recording does not cover.
    """
    fields = FRAMES['E7E8'].split(' ')
    data = fields[8]
    properties = (data[24:36] if power is None else power) + (data[36:] if current is None else current)
    data = data[:4] + '%04X' % tid + data[8:20] + service + data[22:24] + properties
    fields[7], fields[8] = '%04X' % (len(data) // 2), data
    return ' '.join(fields)


def history_frame(line, day, slots_with_no_data=0):
    """A recorded history reply with its day offset replaced, and optionally its last slots set to "no data".

    The log has no reply for today, so the tests derive one from a recorded reply for a past day.
    """
    fields = line.split(' ')
    data = fields[8]
    data = data[:28] + '%04X' % day + data[32:]
    if slots_with_no_data:
        data = data[:-8 * slots_with_no_data] + 'FFFFFFFE' * slots_with_no_data
    fields[8] = data
    return ' '.join(fields)


def recorded_join():
    """The join conversation recorded on 2026-12-22, as the driver should hold it now.

    The log has the old driver sending WOPT 01 although the module had just answered ROPT with OK 01.
    That write is left out: it is no longer sent when the mode is already right.
    """
    return [(command, lines) for command, lines in RECORDED['join'] if command != 'WOPT 01']


def joined_driver():
    """A driver in the state it has after a successful join to this meter."""
    utime.set_clock(2026, 12, 22, 9, 40)
    d = BP35A1.BP35A1('TESTID', 'TESTPASSWORD', 60, list(CALENDAR_2026))
    d.ipv6_addr = ADDR
    d.power_coefficient = 1
    d.power_unit = 0.1
    return d


class ParsingTest(unittest.TestCase):

    def test_each_parsed_property(self):
        result = {}
        for epc in ('D3', 'E1', 'E2', 'E7', 'E8', 'EA', '8A', '8D'):
            d = joined_driver()
            reply = RECORDED['e1_reply'] if epc == 'E1' else FRAMES[epc]
            machine.UART.expect(delivered(epc, 1, with_tid(reply, 1)))
            result[epc] = d.read_property(epc)
            self.assertTrue(machine.UART.finished(), epc)

        d = joined_driver()
        machine.UART.expect(delivered('E5', 1, with_tid(RECORDED['e5_write_reply'], 1), value=19))
        result['E5 write'] = d.write_property('E5', 19)
        self.assertTrue(machine.UART.finished())

        # history: the day offset and all 48 half-hourly counters, raw
        day, slots = result['E2']
        self.assertEqual(day, 11)
        self.assertEqual(len(slots), 48)
        self.assertEqual((slots[0], slots[47]), (0xF766, 0xF7B6))

        baseline.check(self, 'driver_parse', result)

    def test_truncated_history_reply(self):
        d = joined_driver()
        fields = FRAMES['E2'].split(' ')
        fields[8] = fields[8][:-8]          # one slot short
        machine.UART.expect(delivered('E2', 1, ' '.join(fields)))
        with self.assertRaises(Exception) as caught:
            d.read_property('E2')
        self.assertEqual(str(caught.exception), 'Short E2 reply: 47 of 48 slots.')

    def test_property_the_driver_does_not_parse(self):
        result = {}
        for epc in ('E0', 'D7', '97', '98'):
            d = joined_driver()
            machine.UART.expect(delivered(epc, 1, FRAMES[epc]))
            with self.assertLogs('BP35A1', 'WARNING') as logs:
                result[epc] = d.read_property(epc)
            self.assertIn('Unhandled response', logs.output[0])
        # the raw frame is handed back as it arrived
        self.assertEqual(result['E0'], FRAMES['E0'].split(' ')[8])
        baseline.check(self, 'driver_unparsed', result)

    def test_error_response_from_meter(self):
        for epc in ('83', '9C'):
            d = joined_driver()
            machine.UART.expect(delivered(epc, 1, FRAMES[epc]))
            with self.assertRaises(Exception) as caught:
                d.read_property(epc)
            self.assertEqual(str(caught.exception), 'Meter returned ESV:52 for EPC:%s' % epc)


class InstantaneousTest(unittest.TestCase):
    """instantaneous(): power (E7) and the two phase currents (E8) in one request."""

    def test_power_and_currents_in_one_request(self):
        d = joined_driver()
        machine.UART.expect(delivered(BOTH, 1, both()))
        result = d.instantaneous()
        self.assertTrue(machine.UART.finished())
        self.assertEqual(result[1:], (3396, 18.0, 12.0))          # as the device logged it
        self.assertEqual(both(tid=5), FRAMES['E7E8'])             # the helper returns the recording unchanged
        self.assertTrue(result[0].startswith('2026-12-22 09:40:'))
        self.assertEqual(request(BOTH, 1)[-6:], b'\x62\x02\xE7\x00\xE8\x00')     # one read, two properties
        baseline.check(self, 'driver_instantaneous', result)

    def test_single_reads_are_unchanged(self):
        d = joined_driver()
        machine.UART.expect(delivered('E7', 1, with_tid(FRAMES['E7'], 1))
                            + delivered('E8', 2, with_tid(FRAMES['E8'], 2)))
        self.assertEqual(d.instantaneous_power()[1:], (632,))
        self.assertEqual(d.instantaneous_amperage()[1:], (3.0, 5.0))
        self.assertEqual(request('E7', 1)[-4:], b'\x62\x01\xE7\x00')

    def test_reverse_power_and_negative_current(self):
        d = joined_driver()
        machine.UART.expect(delivered(BOTH, 1, both(power='E704FFFFFF9C', current='E804FFF60014')))
        self.assertEqual(d.instantaneous()[1:], (-100, -1.0, 2.0))

    def test_phase_without_a_value_reads_as_zero(self):
        # 7FFE is the meter's marker for no data, on a single-phase two-wire service for example
        d = joined_driver()
        machine.UART.expect(delivered(BOTH, 1, both(current='E804001E7FFE')))
        self.assertEqual(d.instantaneous()[1:], (3396, 3.0, 0.0))

    def test_stale_single_reply_is_skipped(self):
        d = joined_driver()
        machine.UART.expect(delivered(BOTH, 1, FRAMES['E8'], both()))
        with self.assertLogs('BP35A1', 'WARNING'):
            result = d.instantaneous()
        self.assertEqual(result[1:], (3396, 18.0, 12.0))

    # -- negative -------------------------------------------------------------

    def test_meter_answers_only_one_of_the_two(self):
        # a meter that cannot serve both answers with service 52 and an empty E8; no waiting for a timeout
        d = joined_driver()
        machine.UART.expect(delivered(BOTH, 1, both(current='E800', service='52')))
        started = utime.time()
        with self.assertRaises(Exception) as caught:
            d.instantaneous()
        self.assertEqual(str(caught.exception), 'Meter returned ESV:52 for EPC:E7')
        self.assertLess(utime.time() - started, 5)
        self.assertTrue(machine.UART.finished())

    def test_reply_with_one_property_only(self):
        # not allowed by the protocol for a successful reply, but it must not reach the caller as a short tuple
        d = joined_driver()
        machine.UART.expect(delivered(BOTH, 1, with_tid(FRAMES['E7'], 1)))
        with self.assertRaises(Exception) as caught:
            d.instantaneous()
        self.assertEqual(str(caught.exception), 'Meter answered only part of E7+E8.')

    def test_truncated_reply(self):
        d = joined_driver()
        machine.UART.expect(delivered(BOTH, 1, both(current='E804001E')))
        with self.assertRaises(Exception) as caught:
            d.instantaneous()
        self.assertIn('Unexpected property in reply', str(caught.exception))

    def test_unexpected_property_in_reply(self):
        d = joined_driver()
        machine.UART.expect(delivered(BOTH, 1, both(current='D30400000001')))
        with self.assertRaises(Exception) as caught:
            d.instantaneous()
        self.assertIn('Unexpected property in reply', str(caught.exception))

    def test_failed_send(self):
        d = joined_driver()
        machine.UART.expect(exchange(BOTH, 1, ['', SENT_FAILED, 'OK']))
        with self.assertRaises(Exception) as caught:
            d.instantaneous()
        self.assertEqual(str(caught.exception), 'BP35A1 send failed (EVENT 21 01).')
        self.assertTrue(machine.UART.finished())


class SequencingTest(unittest.TestCase):

    def test_monthly_power(self):
        # the three requests the app makes every 60 s, with the replies recorded on 2026-12-22 at 09:14
        d = joined_driver()
        machine.UART.expect(
            delivered('E5', 1, with_tid(RECORDED['e5_write_reply'], 1), value=19)
            + delivered('E2', 2, with_tid(RECORDED['e2_day19_reply'], 2))
            + delivered('EA', 3, with_tid(RECORDED['ea_0900_reply'], 3)))
        result = d.monthly_power()
        self.assertTrue(machine.UART.finished())

        collect, monthly, cumulative = result
        self.assertEqual(collect, '2026-12-03 00:00:00')
        self.assertAlmostEqual(cumulative, 10271.3, places=6)     # as logged by the device
        self.assertAlmostEqual(monthly, 300.5, places=6)          # as published by the device
        baseline.check(self, 'driver_monthly_power', result)

    # -- monthly figure with the history cache -------------------------------------------------------------
    # The driver is given a lookup (the cache's get) that returns a past day's 48 counters, or None.

    MONTHLY = (delivered('E5', 1, with_tid(RECORDED['e5_write_reply'], 1), value=19)
               + delivered('E2', 2, with_tid(RECORDED['e2_day19_reply'], 2))
               + delivered('EA', 3, with_tid(RECORDED['ea_0900_reply'], 3)))
    READING_DAY = [99708] + [99708 + 6 * slot for slot in range(1, 48)]      # 00:00 as the meter gave it

    def test_monthly_power_from_the_cache(self):
        # the reading day is in the cache: only the half-hourly reading is requested, and the figures are
        # the ones the three-request form gives
        d = joined_driver()
        asked = []
        d.history = lambda date: asked.append(date) or self.READING_DAY
        machine.UART.expect(delivered('EA', 1, with_tid(RECORDED['ea_0900_reply'], 1)))
        result = d.monthly_power()
        self.assertTrue(machine.UART.finished())      # the script has no day offset write and no history read
        self.assertEqual([tuple(date) for date in asked], [(2026, 12, 3)])      # the day last_collect_day() gives
        baseline.check(self, 'driver_monthly_power', result)

    def test_monthly_power_asks_the_cache_for_the_reading_day_across_the_year_end(self):
        # 3 January 2027 is before January's reading day (the 5th), so the day is 3 December 2026, 31 days back
        d = joined_driver()
        utime.set_clock(2027, 1, 3, 0, 5)
        asked = []
        d.history = lambda date: asked.append(date) or self.READING_DAY
        machine.UART.expect(delivered('EA', 1, with_tid(RECORDED['ea_0900_reply'], 1)))
        collect = d.monthly_power()[0]
        self.assertEqual([tuple(date) for date in asked], [(2026, 12, 3)])
        self.assertEqual(collect, '2026-12-03 00:00:00')

    def test_monthly_power_from_the_cache_with_a_counter_of_zero(self):
        # zero is a counter value (a new meter), not a missing reading
        d = joined_driver()
        d.history = lambda date: [0] * 48
        machine.UART.expect(delivered('EA', 1, with_tid(RECORDED['ea_0900_reply'], 1)))
        collect, monthly, cumulative = d.monthly_power()
        self.assertTrue(machine.UART.finished())
        self.assertEqual(monthly, cumulative)

    def test_monthly_power_when_the_cache_does_not_have_the_day(self):
        # the meter is asked, as without a cache
        d = joined_driver()
        d.history = lambda date: None
        machine.UART.expect(self.MONTHLY)
        result = d.monthly_power()
        self.assertTrue(machine.UART.finished())
        baseline.check(self, 'driver_monthly_power', result)

    def test_monthly_power_when_the_cache_fails(self):
        # trouble in the cache must not cost the monthly figure
        d = joined_driver()

        def broken(date):
            raise OSError('flash')
        d.history = broken
        machine.UART.expect(self.MONTHLY)
        with self.assertLogs('BP35A1', 'ERROR'):
            result = d.monthly_power()
        self.assertTrue(machine.UART.finished())
        baseline.check(self, 'driver_monthly_power', result)

    def test_monthly_power_when_the_cached_day_has_no_midnight_reading(self):
        d = joined_driver()
        d.history = lambda date: [None] + self.READING_DAY[1:]
        machine.UART.expect(self.MONTHLY)
        result = d.monthly_power()
        self.assertTrue(machine.UART.finished())
        baseline.check(self, 'driver_monthly_power', result)

    def test_monthly_power_from_the_cache_when_the_reading_fails(self):
        # a failed reading is an error as before; the driver does not turn to the meter's history instead
        d = joined_driver()
        d.history = lambda date: self.READING_DAY
        machine.UART.expect(exchange('EA', 1, ['', SENT_FAILED, 'OK']))
        with self.assertRaises(Exception) as caught:
            d.monthly_power()
        self.assertEqual(str(caught.exception), 'BP35A1 send failed (EVENT 21 01).')
        self.assertTrue(machine.UART.finished())

    def test_history_power(self):
        # one day of history: write the day offset, then read the 48 counters
        d = joined_driver()
        machine.UART.expect(
            delivered('E5', 1, with_tid(RECORDED['e5_write_reply'], 1), value=19)
            + delivered('E2', 2, with_tid(RECORDED['e2_day19_reply'], 2)))
        day, slots = d.history_power(19)
        self.assertTrue(machine.UART.finished())
        self.assertEqual(day, 19)
        self.assertEqual(len(slots), 48)
        self.assertEqual((slots[0], slots[47]), (99708, 99988))      # 9970.8 and 9998.8 kWh on 2026-12-03
        self.assertEqual(slots, sorted(slots))
        baseline.check(self, 'driver_history_power', [day, slots])

    def test_history_power_for_today_has_none_for_no_data(self):
        # the meter marks a slot it has no reading for with 0xFFFFFFFE; callers get None and never see the marker
        d = joined_driver()
        today = history_frame(with_tid(RECORDED['e2_day19_reply'], 2), day=0, slots_with_no_data=28)
        machine.UART.expect(
            delivered('E5', 1, with_tid(RECORDED['e5_write_reply'], 1), value=0)
            + delivered('E2', 2, today))
        day, slots = d.history_power(0)
        self.assertEqual(day, 0)
        self.assertEqual(slots[19], 99761)                           # the last slot left with a reading
        self.assertEqual(slots[20:], [None] * 28)

    def test_monthly_power_without_a_baseline_reading(self):
        # if the meter has no 00:00 reading for the reading day there is no baseline to subtract.
        # Until 2026-12-28 the marker was used as a number and a nonsense monthly figure was returned.
        d = joined_driver()
        no_data = history_frame(with_tid(RECORDED['e2_day19_reply'], 2), day=19, slots_with_no_data=48)
        machine.UART.expect(
            delivered('E5', 1, with_tid(RECORDED['e5_write_reply'], 1), value=19)
            + delivered('E2', 2, no_data))
        with self.assertRaises(Exception) as caught:
            d.monthly_power()
        self.assertEqual(str(caught.exception), 'Meter has no reading for the last meter reading day.')
        self.assertTrue(machine.UART.finished())         # the half-hourly reading is not requested

    def test_history_power_stops_when_the_offset_write_fails(self):
        # the history read must not go out if the day offset was not delivered
        d = joined_driver()
        machine.UART.expect(exchange('E5', 1, ['', SENT_FAILED, 'OK'], value=19))
        with self.assertRaises(Exception) as caught:
            d.history_power(19)
        self.assertEqual(str(caught.exception), 'BP35A1 send failed (EVENT 21 01).')
        self.assertTrue(machine.UART.finished())

    def test_history_power_read_fails(self):
        d = joined_driver()
        machine.UART.expect(
            delivered('E5', 1, with_tid(RECORDED['e5_write_reply'], 1), value=19)
            + exchange('E2', 2, ['', SENT_FAILED, 'OK']))
        with self.assertRaises(Exception) as caught:
            d.history_power(19)
        self.assertEqual(str(caught.exception), 'BP35A1 send failed (EVENT 21 01).')

    def test_notification_before_reply(self):
        d = joined_driver()
        machine.UART.expect(delivered('E8', 1, RECORDED['notification'], FRAMES['E8']))
        with self.assertLogs('BP35A1', 'WARNING') as logs:
            result = d.instantaneous_amperage()
        self.assertEqual(result, ('2026-12-22 09:40:01', 3.0, 5.0))
        self.assertIn('Discarding EPC:EA (want EPC:E8)', logs.output[0])
        self.assertTrue(machine.UART.finished())

    def test_notification_for_the_property_being_read(self):
        # the half-hourly push carries EA, and must not be taken for the reply to an EA read
        d = joined_driver()
        machine.UART.expect(delivered('EA', 1, RECORDED['notification'], with_tid(RECORDED['ea_0900_reply'], 1)))
        created, power = d.total_power()
        self.assertEqual(created, '2026-12-22 09:00:00')
        self.assertAlmostEqual(power, 10271.3, places=6)
        self.assertTrue(machine.UART.finished())

    def test_reply_for_another_property_before_reply(self):
        d = joined_driver()
        machine.UART.expect(delivered('E7', 1, FRAMES['E8'], FRAMES['E7']))
        with self.assertLogs('BP35A1', 'WARNING') as logs:
            result = d.instantaneous_power()
        self.assertEqual(result, ('2026-12-22 09:40:01', 632))
        self.assertIn('Discarding EPC:E8 (want EPC:E7)', logs.output[0])

    def test_frame_from_node_profile_is_ignored(self):
        # D5 comes from the meter's node profile object, not from the meter object
        d = joined_driver()
        machine.UART.expect(delivered('E7', 1, FRAMES['D5'], FRAMES['E7']))
        with self.assertNoLogs('BP35A1', 'WARNING'):
            result = d.instantaneous_power()
        self.assertEqual(result, ('2026-12-22 09:40:01', 632))

    def test_reply_with_another_transaction_id_is_accepted(self):
        # current behaviour: a mismatch is logged and the value is still returned
        d = joined_driver()
        machine.UART.expect(delivered('E7', 1, with_tid(FRAMES['E7'], 9)))
        with self.assertLogs('BP35A1', 'WARNING') as logs:
            result = d.instantaneous_power()
        self.assertEqual(result, ('2026-12-22 09:40:01', 632))
        self.assertIn('TID:0009 (want TID:0001)', logs.output[0])

    def test_send_reported_as_failed_raises_at_once(self):
        # the module says the request was not delivered, so no reply is coming
        d = joined_driver()
        machine.UART.expect(exchange('E7', 1, ['', SENT_FAILED, 'OK']))
        started = utime.time()
        with self.assertRaises(Exception) as caught:
            d.instantaneous_power()
        self.assertEqual(str(caught.exception), 'BP35A1 send failed (EVENT 21 01).')
        self.assertEqual(utime.time() - started, 1)      # the 1 s draining before the send, and no wait after it
        self.assertTrue(machine.UART.finished())         # the command's closing OK was read, nothing is left behind

    def test_failed_write_raises_at_once(self):
        # writes go through the same wait as reads
        d = joined_driver()
        machine.UART.expect(exchange('E5', 1, ['', SENT_FAILED, 'OK'], value=19))
        started = utime.time()
        with self.assertRaises(Exception) as caught:
            d.write_property('E5', 19)
        self.assertEqual(str(caught.exception), 'BP35A1 send failed (EVENT 21 01).')
        self.assertEqual(utime.time() - started, 1)
        self.assertTrue(machine.UART.finished())

    def test_failed_send_is_not_rescued_by_a_notification(self):
        # seen 4 times in the 2026-12-22 log: failed send, then the half-hourly push, then nothing
        d = joined_driver()
        machine.UART.expect(exchange('E7', 1, ['', SENT_FAILED, 'OK', RECORDED['notification']]))
        with self.assertRaises(Exception) as caught:
            d.instantaneous_power()
        self.assertEqual(str(caught.exception), 'BP35A1 send failed (EVENT 21 01).')

    def test_notification_between_failed_send_and_ok(self):
        d = joined_driver()
        machine.UART.expect(exchange('E7', 1, ['', SENT_FAILED, RECORDED['notification'], 'OK']))
        with self.assertRaises(Exception) as caught:
            d.instantaneous_power()
        self.assertEqual(str(caught.exception), 'BP35A1 send failed (EVENT 21 01).')
        self.assertTrue(machine.UART.finished())

    def test_failed_send_without_closing_ok_waits_for_timeout(self):
        # not seen in 575 failed sends: if the OK never comes, the driver falls back to its timeout
        d = joined_driver()
        machine.UART.expect(exchange('E7', 1, ['', SENT_FAILED]))
        started = utime.time()
        with self.assertRaises(Exception) as caught:
            d.instantaneous_power()
        self.assertEqual(str(caught.exception), 'BP35A1.readln() timeout.')
        self.assertEqual(utime.time() - started, 61)

    def test_only_status_01_is_a_failed_send(self):
        # status 02 is normal straight after SKJOIN, and is left alone if it ever follows a request
        d = joined_driver()
        machine.UART.expect(exchange('E7', 1, ['', 'EVENT 21 %s 02' % ADDR, 'OK', FRAMES['E7']]))
        self.assertEqual(d.instantaneous_power(), ('2026-12-22 09:40:01', 632))

    def test_no_reply_waits_for_timeout(self):
        d = joined_driver()
        machine.UART.expect(delivered('E7', 1))
        started = utime.time()
        with self.assertRaises(Exception) as caught:
            d.instantaneous_power()
        self.assertEqual(str(caught.exception), 'BP35A1.readln() timeout.')
        self.assertEqual(utime.time() - started, 61)

    def test_request_after_a_failed_send_succeeds(self):
        # the lines left unread after the failure are drained before the next request
        d = joined_driver()
        machine.UART.expect(exchange('E7', 1, ['', SENT_FAILED, 'OK'])
                            + delivered('E7', 2, with_tid(FRAMES['E7'], 2)))
        with self.assertRaises(Exception):
            d.instantaneous_power()
        self.assertEqual(d.instantaneous_power()[1], 632)
        self.assertTrue(machine.UART.finished())

    def test_request_after_a_timeout_succeeds(self):
        d = joined_driver()
        machine.UART.expect(delivered('E7', 1) + delivered('E7', 2, with_tid(FRAMES['E7'], 2)))
        with self.assertRaises(Exception):
            d.instantaneous_power()
        self.assertEqual(d.instantaneous_power()[1], 632)
        self.assertTrue(machine.UART.finished())


class JoinTest(unittest.TestCase):

    def test_join_replayed_from_log(self):
        # the whole conversation from SKRESET to the fourth property read, as recorded on 2026-12-22.
        # It includes EVENT 21 with status 02 straight after SKJOIN, which is normal during a join.
        utime.set_clock(2026, 12, 22, 9, 13)
        d = BP35A1.BP35A1('TESTID', 'TESTPASSWORD', 60, list(CALENDAR_2026))
        steps = [('\r\n', [])]       # flush() before the first command
        for command, lines in recorded_join():
            steps.append((bytes.fromhex(command[4:]) if command.startswith('hex:') else command, lines))
        machine.UART.expect(steps)

        result = {'open': d.open(),
                  'ipv6_addr': d.ipv6_addr,
                  'power_coefficient': d.power_coefficient,
                  'power_unit': d.power_unit,
                  'manufacturer_code': d.manufacturer_code,
                  'production_number': d.production_number}
        self.assertTrue(machine.UART.finished())
        self.assertEqual(result['open'], ('2F', '21A3', '001C6400601421A3', '6D'))
        # the driver passes on the credentials it was given
        self.assertIn(b'SKSETPWD C TESTPASSWORD\r\n', machine.UART.sent)
        self.assertIn(b'SKSETRBID TESTID\r\n', machine.UART.sent)
        self.assertNotIn(b'WOPT 01\r\n', machine.UART.sent)       # the module was already in hex ASCII mode
        baseline.check(self, 'driver_join', result)

    def test_failed_first_read_during_join_recovers(self):
        # as on 2026-12-23: the join succeeds, the first property read is not delivered,
        # and open() retries from SKLL64. The retry must not pick up lines left by the failed read.
        utime.set_clock(2026, 12, 23, 2, 13)
        d = BP35A1.BP35A1('TESTID', 'TESTPASSWORD', 60, list(CALENDAR_2026))
        join = [(c, lines) for c, lines in recorded_join() if not c.startswith(('SKSENDTO', 'hex:'))]
        retry = [step for step in join if step[0].startswith(('SKLL64', 'SKSREG S2', 'SKSREG S3', 'SKJOIN'))]
        self.assertEqual(len(retry), 4)
        machine.UART.expect(
            [('\r\n', [])] + join
            + exchange('D3', 1, ['', SENT_FAILED, 'OK'])
            + retry
            + delivered('D3', 2, with_tid(FRAMES['D3'], 2))
            + delivered('E1', 3, with_tid(RECORDED['e1_reply'], 3))
            + delivered('8A', 4, with_tid(FRAMES['8A'], 4))
            + delivered('8D', 5, with_tid(FRAMES['8D'], 5)))
        started = utime.time()
        self.assertEqual(d.open(), ('2F', '21A3', '001C6400601421A3', '6D'))
        self.assertEqual(d.ipv6_addr, ADDR)
        self.assertEqual((d.power_coefficient, d.power_unit), (1, 0.1))
        self.assertLess(utime.time() - started, 30)      # no 60 s wait anywhere
        self.assertTrue(machine.UART.finished())


class DisplayModeTest(unittest.TestCase):
    """skInit(): WOPT is written to the module's flash, which takes 10,000 writes at most, so it is sent only when needed."""

    RESET = [('SKRESET', ['OK']), ('SKSREG SFE 0', ['SKSREG SFE 0', 'OK'])]

    def driver(self):
        utime.set_clock(2026, 12, 29, 9, 0)
        return BP35A1.BP35A1('TESTID', 'TESTPASSWORD', 60, list(CALENDAR_2026))

    def test_mode_already_hex_ascii_is_left_alone(self):
        d = self.driver()
        machine.UART.expect(self.RESET + [('ROPT', ['OK 01'])])
        self.assertTrue(d.skInit())
        self.assertTrue(machine.UART.finished())
        self.assertNotIn(b'WOPT 01\r\n', machine.UART.sent)

    def test_binary_mode_is_changed_once(self):
        # a module fresh from the factory answers OK 00
        d = self.driver()
        machine.UART.expect(self.RESET + [('ROPT', ['OK 00']), ('WOPT 01', ['OK'])])
        self.assertTrue(d.skInit())
        self.assertTrue(machine.UART.finished())
        self.assertEqual(machine.UART.sent.count(b'WOPT 01\r\n'), 1)

    def test_mode_query_fails(self):
        d = self.driver()
        machine.UART.expect(self.RESET + [('ROPT', ['FAIL ER04'])])
        self.assertFalse(d.skInit())
        self.assertNotIn(b'WOPT 01\r\n', machine.UART.sent)

    def test_mode_change_fails(self):
        d = self.driver()
        machine.UART.expect(self.RESET + [('ROPT', ['OK 00']), ('WOPT 01', ['FAIL ER10'])])
        self.assertFalse(d.skInit())


if __name__ == '__main__':
    unittest.main()
