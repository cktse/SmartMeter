#!/usr/bin/env python3
"""Summarise a SmartMeter device log, so that two runs can be compared with numbers.

    python3 utils/loganalyze.py LOG [--fast 10] [--slow 60] [--timeout 60] [--json]

The log is the console output of apps/SMM.py with DEBUG logging, as captured from `make run`.
The report only counts what the log shows. It has no pass or fail.
"""
import argparse
import collections
import json
import re
import sys

# ('E8',) a read, ('E5', 26) a write, ('E7', 'E8') a read of two properties, counted under the first
REQUEST = re.compile(r"^INFO:\w+:(read|write)_property: \('([0-9A-F]{2})'(?:, (?:\d+|'[0-9A-F]{2}'))*,?\)$")
RESULT_TIME = re.compile(r"^INFO:\w+:(?:read|write)_property: \('(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)', (.*)\)$")
COMMAND = re.compile(r"^DEBUG:\w+:(sk\w+)$")
RECEIVED = re.compile(r"^DEBUG:\w+:(< |drain: b')(.*?)(?:\\r\\n')?$")
SEND_STATUS = re.compile(r"^EVENT 21 \S+ ([0-9A-F]{2})$")
FRAME = re.compile(r"^ERXUDP \S+ \S+ ([0-9A-F]{4}) [0-9A-F]{4} \S+ \d ([0-9A-F]{4}) ([0-9A-F]*)$")
LEVEL = re.compile(r"^(DEBUG|INFO|WARNING|ERROR):\w+:(.*)$")
PUBLISH = re.compile(r"^publish: (\w+) ")
WIFI = re.compile(r"^DEBUG:\w+:checkWifi: status=(\d+) connected=(\w+)$")
# lines the app prints that are not log records
OTHER_KNOWN = re.compile(r"^(publish_discovery: |Discovery: |INFO: Opening charge db: |mpremote |Traceback |  File |ERROR: )")

ECHONET_PORT = '0E1A'
METER_OBJECT = '028801'
SEND_NAMES = {'00': 'sent', '01': 'send failed'}
TIME_FORMAT = re.compile(r"(\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d):(\d\d)")


def seconds(stamp):
    """Seconds since midnight of day 0 for a 'YYYY-MM-DD hh:mm:ss' stamp. Only differences are used."""
    import calendar
    return calendar.timegm(tuple(int(x) for x in TIME_FORMAT.match(stamp).groups()))


def read_lines(f):
    """Lines of an open log file. Split on newline only: damaged lines can contain other control characters."""
    lines = f.read().split('\n')
    if lines and lines[-1] == '':
        lines.pop()
    return lines


def classify_frame(text):
    """Name a received ERXUDP line: reply, notification, and so on. Returns (name, property code, payload)."""
    m = FRAME.match(text)
    if not m:
        return 'garbled frame', None, None
    port, length, data = m.groups()
    if len(data) != 2 * int(length, 16):
        return 'garbled frame', None, None
    if port != ECHONET_PORT:
        return 'other frame', None, None      # for example the authentication exchange during a join
    if not data.startswith('1081') or len(data) < 28:
        return 'garbled frame', None, None
    source, service, epc = data[8:14], data[20:22], data[24:26]
    if source != METER_OBJECT:
        return 'node profile frame', epc, data
    if service == '73':
        return 'notification', epc, data
    if service.startswith('5'):
        return 'error reply', epc, data
    return 'reply', epc, data


def analyze(lines, fast=10, slow=60, timeout=60, fast_epc='E8', slow_epc='E5'):
    """Return the report for a device log as a plain dict."""
    requests = collections.OrderedDict()   # label -> counters
    sequences = collections.Counter()
    send_status = collections.defaultdict(collections.Counter)
    publishes = collections.Counter()
    problems = collections.Counter()
    commands = collections.Counter()
    wifi = collections.Counter()
    notifications, history, half_hourly = set(), [], set()
    stamps = []
    unparsed = garbled = boots = joins = history_replies = 0
    timeouts = timeouts_after_failed_send = 0

    current = None      # the request being followed: dict with label, epc, tokens
    context = None      # 'request', or the name of the radio command in progress

    def close(request):
        if request is not None:
            sequences[' > '.join(request['tokens']) or '(nothing logged)'] += 1

    for raw in lines:
        line = raw.rstrip('\r\n')
        if not line.strip():
            continue

        m = REQUEST.match(line)
        if m:
            close(current)
            label = '%s %s' % (m.group(2), m.group(1))
            current = {'label': label, 'epc': m.group(2), 'tokens': []}
            context = 'request'
            counters = requests.setdefault(label, collections.Counter())
            counters['count'] += 1
            continue

        m = COMMAND.match(line)
        if m:
            if m.group(1) != 'skSendTo':     # skSendTo is part of the request already being followed
                close(current)
                current, context = None, m.group(1)
                commands[context] += 1
            continue

        m = RECEIVED.match(line)
        if m:
            drained, text = m.group(1) != '< ', m.group(2).strip()
            status = SEND_STATUS.match(text)
            if status:
                send_status[context or 'outside'][status.group(1)] += 1
                token = SEND_NAMES.get(status.group(1), 'send status ' + status.group(1))
            elif text.startswith('ERXUDP'):
                token, epc, data = classify_frame(text)
                if token == 'garbled frame':
                    garbled += 1
                elif token == 'notification':
                    notifications.add(data[8:])
                elif token == 'reply' and epc == 'E2':
                    history_replies += 1
                    history.append(data[28:])
            else:
                continue                      # OK, echoes, scan output and similar
            if current is not None:
                if token in SEND_NAMES.values():
                    requests[current['label']][token] += 1
                elif token == 'reply' and not drained:
                    requests[current['label']]['replied'] += 1
                current['tokens'].append('drained ' + token if drained else token)
            continue

        if 'readln() timeout' in line:
            timeouts += 1
            if current is not None:
                requests[current['label']]['timed out'] += 1
                timeouts_after_failed_send += 'send failed' in current['tokens']
                current['tokens'].append('timeout')

        m = RESULT_TIME.match(line)
        if m and current is not None:
            if current['epc'] in ('EA', 'EB'):
                half_hourly.add((m.group(1), m.group(2)))   # the meter's own stamp for a half-hourly value
            else:
                stamps.append(m.group(1))                   # the device clock when the reply was parsed
            continue

        m = PUBLISH.match(line)
        if m:
            publishes[m.group(1)] += 1
            continue

        m = WIFI.match(line)
        if m:
            wifi['checks'] += 1
            wifi['not connected'] += m.group(2) != 'True'
            continue

        m = LEVEL.match(line)
        if m:
            level, text = m.groups()
            if text.startswith('STATUS: Load configuration'):
                boots += 1
                close(current)
                current = context = None
            elif text == 'skJoin: Succeed':
                joins += 1
            if level in ('WARNING', 'ERROR'):
                # collapse values that differ on every line
                text = re.sub(r'TID:[0-9A-F]{4}', 'TID:xxxx', text)
                text = re.sub(r'status \d+', 'status N', text)
                problems['%s %s' % (level, text)] += 1
            continue

        if not OTHER_KNOWN.match(line):
            unparsed += 1

    close(current)

    span = seconds(stamps[-1]) - seconds(stamps[0]) if len(stamps) > 1 else 0

    def cycles(epc, interval):
        run = sum(c['count'] for label, c in requests.items() if label.startswith(epc + ' '))
        return {'property': epc, 'interval_seconds': interval, 'run': run,
                'scheduled': span // interval + 1 if stamps else 0}

    def row(counters):
        r = {key: counters.get(key, 0) for key in ('count', 'sent', 'send failed', 'replied', 'timed out')}
        # neither a clean reply nor a timeout in the log, usually because the capture damaged the reply line
        r['unclear'] = max(0, r['count'] - r['replied'] - r['timed out'])
        return r

    return {
        'log': {'lines': len(lines), 'unparsed_lines': unparsed, 'garbled_frames': garbled},
        'run': {'boots': boots, 'joins': joins,
                'first_reading': stamps[0] if stamps else None,
                'last_reading': stamps[-1] if stamps else None,
                'span_seconds': span},
        'requests': {'total': sum(c['count'] for c in requests.values()),
                     'by_property': {label: row(c) for label, c in sorted(requests.items())}},
        'send_status': {where: dict(sorted(c.items())) for where, c in sorted(send_status.items())},
        'sequences': dict(sequences.most_common()),
        'timeouts': {'count': timeouts, 'after_failed_send': timeouts_after_failed_send,
                     'other': timeouts - timeouts_after_failed_send,
                     'seconds_waited': timeouts * timeout,
                     'share_of_run': round(timeouts * timeout / span, 3) if span else None},
        'cycles': {'fast': cycles(fast_epc, fast), 'slow': cycles(slow_epc, slow),
                   'hourly_run': commands.get('skPing', 0)},
        'meter': {'notifications': len(notifications),
                  'history_replies': history_replies, 'distinct_history_payloads': len(set(history)),
                  'distinct_half_hourly_values': len(half_hourly)},
        'app': {'publishes': dict(sorted(publishes.items())),
                'wifi_checks': wifi['checks'], 'wifi_not_connected': wifi['not connected'],
                'mqtt_failures': sum(n for text, n in problems.items() if 'MQTT connection failed' in text),
                'ntp_failures': sum(n for text, n in problems.items() if 'NTP re-sync failed' in text)},
        'problems': dict(problems.most_common()),
    }


def render(report):
    """The report as text for reading."""
    out = []
    run, log, t = report['run'], report['log'], report['timeouts']

    def heading(text):
        out.extend(['', text, '-' * len(text)])

    out.append('Run: %s to %s (%d min), %d boot(s), %d join(s)' % (
        run['first_reading'], run['last_reading'], run['span_seconds'] // 60, run['boots'], run['joins']))
    out.append('Log: %d lines, %d not recognised, %d frames garbled by the capture' % (
        log['lines'], log['unparsed_lines'], log['garbled_frames']))

    heading('Requests by property (%d in total)' % report['requests']['total'])
    out.append('%-10s %7s %7s %12s %8s %10s %8s' % ('', 'count', 'sent', 'send failed', 'replied', 'timed out', 'unclear'))
    for label, c in report['requests']['by_property'].items():
        out.append('%-10s %7d %7d %12d %8d %10d %8d' % (
            label, c['count'], c['sent'], c['send failed'], c['replied'], c['timed out'], c['unclear']))

    heading('Send status (EVENT 21) by where it occurred')
    for where, statuses in report['send_status'].items():
        out.append('%-10s %s' % (where, '  '.join('%s: %d' % kv for kv in statuses.items())))

    heading('What happened to each request')
    for sequence, n in report['sequences'].items():
        out.append('%7d  %s' % (n, sequence))

    heading('Timeouts')
    share = '' if t['share_of_run'] is None else ', %.0f%% of the run' % (100 * t['share_of_run'])
    out.append('%d in total: %d after a failed send, %d other' % (t['count'], t['after_failed_send'], t['other']))
    out.append('%d min spent waiting%s' % (t['seconds_waited'] // 60, share))

    heading('Polling cycles')
    for name in ('fast', 'slow'):
        c = report['cycles'][name]
        out.append('%-5s every %3d s (starts with %s): %d run of %d scheduled' % (
            name, c['interval_seconds'], c['property'], c['run'], c['scheduled']))
    out.append('hourly block: %d run' % report['cycles']['hourly_run'])

    heading('Meter')
    m = report['meter']
    out.append('notifications: %d' % m['notifications'])
    out.append('history replies: %d, distinct payloads: %d' % (m['history_replies'], m['distinct_history_payloads']))
    out.append('distinct half-hourly values read: %d' % m['distinct_half_hourly_values'])

    heading('App')
    a = report['app']
    for entity, n in a['publishes'].items():
        out.append('publish %-20s %d' % (entity, n))
    out.append('Wi-Fi checks: %d, not connected: %d' % (a['wifi_checks'], a['wifi_not_connected']))
    out.append('MQTT failures: %d, NTP failures: %d' % (a['mqtt_failures'], a['ntp_failures']))

    heading('Errors and warnings')
    for text, n in report['problems'].items():
        out.append('%7d  %s' % (n, text))
    if not report['problems']:
        out.append('none')
    return '\n'.join(out) + '\n'


def main(argv=None):
    ap = argparse.ArgumentParser(description='Summarise a SmartMeter device log.')
    ap.add_argument('log', help='console log captured from the device')
    ap.add_argument('--fast', type=int, default=10, help='interval of the fast polling block in seconds (default 10)')
    ap.add_argument('--slow', type=int, default=60, help='interval of the slow polling block in seconds (default 60)')
    ap.add_argument('--timeout', type=int, default=60, help='driver timeout in seconds (default 60)')
    ap.add_argument('--fast-epc', default='E8', help='property that starts the fast block (default E8)')
    ap.add_argument('--slow-epc', default='E5', help='property that starts the slow block (default E5)')
    ap.add_argument('--json', action='store_true', help='print the report as JSON')
    args = ap.parse_args(argv)

    try:
        with open(args.log, errors='replace') as f:
            lines = read_lines(f)
    except OSError as e:
        print('loganalyze: %s' % e, file=sys.stderr)
        return 1

    report = analyze(lines, args.fast, args.slow, args.timeout, args.fast_epc, args.slow_epc)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        sys.stdout.write(render(report))
    return 0


if __name__ == '__main__':
    sys.exit(main())
