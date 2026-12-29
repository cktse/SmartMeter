"""utils/loganalyze.py: the report for a curated, sanitised excerpt of a real device log."""
import contextlib
import io
import json
import os
import unittest

import baseline
import loganalyze

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')
EXCERPT = os.path.join(DATA, 'log_excerpt.txt')


def excerpt():
    with open(EXCERPT, errors='replace') as f:
        return loganalyze.read_lines(f)


class LogAnalyzeTest(unittest.TestCase):

    def test_report_for_excerpt(self):
        baseline.check(self, 'loganalyze_excerpt', loganalyze.analyze(excerpt()))

    def test_what_the_excerpt_contains(self):
        r = loganalyze.analyze(excerpt())
        self.assertEqual((r['run']['boots'], r['run']['joins']), (1, 1))
        # every timeout in the excerpt follows a send the radio module reported as failed
        self.assertEqual(r['timeouts']['count'], 4)
        self.assertEqual(r['timeouts']['after_failed_send'], 4)
        self.assertEqual(r['timeouts']['other'], 0)
        # status 02 belongs to the join, not to a request
        self.assertEqual(r['send_status']['skJoin'], {'00': 4, '02': 1})
        self.assertNotIn('02', r['send_status']['request'])
        self.assertEqual(r['meter']['notifications'], 2)
        self.assertEqual(r['app']['ntp_failures'], 1)
        # damage from the console capture is counted, not interpreted
        self.assertEqual(r['log']['garbled_frames'], 1)
        self.assertGreater(r['log']['unparsed_lines'], 0)

    def test_intervals_change_only_the_scheduled_counts(self):
        default = loganalyze.analyze(excerpt())
        other = loganalyze.analyze(excerpt(), fast=20, slow=120, timeout=30)
        self.assertEqual(other['cycles']['fast']['run'], default['cycles']['fast']['run'])
        self.assertLess(other['cycles']['fast']['scheduled'], default['cycles']['fast']['scheduled'])
        self.assertLess(other['cycles']['slow']['scheduled'], default['cycles']['slow']['scheduled'])
        self.assertEqual(other['timeouts']['seconds_waited'], default['timeouts']['seconds_waited'] // 2)

    def test_text_report_renders(self):
        text = loganalyze.render(loganalyze.analyze(excerpt()))
        self.assertIn('4 in total: 4 after a failed send, 0 other', text)
        self.assertIn('send failed > timeout', text)

    def test_request_for_two_properties(self):
        # power and currents asked for in one read: counted as one request, under its first property
        addr = 'FE80:0000:0000:0000:021C:6400:6014:21A3'
        lines = ["INFO:SMM:read_property: ('E7', 'E8')",
                 'DEBUG:SMM:skSendTo',
                 'DEBUG:SMM:> SKSENDTO 1 %s 0E1A 1 0010' % addr,
                 'INFO:SMM:skSendTo: Succeed',
                 'DEBUG:SMM:< ',
                 'DEBUG:SMM:< EVENT 21 %s 00' % addr,
                 'DEBUG:SMM:< OK',
                 'DEBUG:SMM:< ERXUDP %s FE80:0000:0000:0000:021D:1290:0005:747B 0E1A 0E1A 001C6400601421A3 1 0018 '
                 '1081000602880105FF017202E70400000CF0E804001E0032' % addr,
                 "INFO:SMM:read_property: ('2026-12-22 09:14:03', 3312, 3.0, 5.0)",
                 "INFO:SMM:read_property: ('EA',)"]
        r = loganalyze.analyze(lines, fast_epc='E7', slow_epc='EA')
        self.assertEqual(r['log']['unparsed_lines'], 0)
        self.assertEqual(r['requests']['total'], 2)
        self.assertEqual(r['requests']['by_property']['E7 read']['count'], 1)
        self.assertEqual(r['requests']['by_property']['E7 read']['replied'], 1)
        self.assertEqual(r['cycles']['fast']['run'], 1)

    # -- negative -------------------------------------------------------------

    def test_empty_log(self):
        r = loganalyze.analyze([])
        self.assertEqual(r['requests']['total'], 0)
        self.assertEqual(r['run']['span_seconds'], 0)
        self.assertIsNone(r['timeouts']['share_of_run'])
        self.assertIn('none', loganalyze.render(r))

    def test_text_that_is_not_a_device_log(self):
        r = loganalyze.analyze(['hello', 'ERXUDP half a line', '\x00\x01 binary'])
        self.assertEqual(r['log']['unparsed_lines'], 3)
        self.assertEqual(r['requests']['total'], 0)

    def test_missing_file(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = loganalyze.main([os.path.join(DATA, 'no_such.log')])
        self.assertEqual(code, 1)
        self.assertIn('no_such.log', err.getvalue())

    def test_json_output(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = loganalyze.main([EXCERPT, '--json'])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue()), json.loads(json.dumps(loganalyze.analyze(excerpt()))))


if __name__ == '__main__':
    unittest.main()
