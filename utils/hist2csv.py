#!/usr/bin/env python3
"""Decode the history cache's month files into CSV, one row per half hour.

    python utils/hist2csv.py hist/*/*.bin > history.csv

Columns: time (local), counter (as stored), kwh, usage_kwh (the half hour that starts at time).
See docs/spec-history-cache.md, section 7.2.
"""
import argparse
import binascii
import csv
import datetime
import decimal
import os
import re
import struct
import sys

# The record layout of history.py, restated because that module needs MicroPython's utime
SLOTS = 48                          # half-hourly counters in a day
COUNTERS = '>%dI' % SLOTS
CRC = '>I'
CRC_BYTES = 4
RECORD_BYTES = SLOTS * 4 + CRC_BYTES
RECORDS_PER_FILE = 31
NO_DATA = 0xFFFFFFFE                # the meter's marker for a slot without a reading
EMPTY = b'\xff' * RECORD_BYTES      # a record that has not been written
MINUTES_PER_SLOT = 30


def text(value):
    """A decimal without exponent or trailing zeros."""
    return format(value.normalize(), 'f')


def main(argv=None):
    ap = argparse.ArgumentParser(description="Decode the history cache's month files into CSV.")
    ap.add_argument('files', nargs='+', help='month files copied from the device (YYYY-MM.bin)')
    ap.add_argument('--coefficient', type=int, default=1, help="the meter's coefficient, D3 (default 1)")
    ap.add_argument('--unit', type=decimal.Decimal, default=decimal.Decimal('0.1'),
                    help="the meter's unit in kWh, E1 (default 0.1)")
    args = ap.parse_args(argv)

    problems = 0
    days = {}       # date -> 48 counters, None where the meter had no reading
    for path in args.files:
        name = re.match(r'(\d{4})-(\d{2})\.bin$', os.path.basename(path))
        if not name or not 1 <= int(name.group(2)) <= 12:
            print('%s: not a month file (YYYY-MM.bin)' % path, file=sys.stderr)
            problems += 1
            continue
        year, month = int(name.group(1)), int(name.group(2))
        try:
            with open(path, 'rb') as f:
                data = f.read()
        except OSError as e:
            print('%s: %s' % (path, e.strerror), file=sys.stderr)
            problems += 1
            continue
        if len(data) != RECORDS_PER_FILE * RECORD_BYTES:
            print('%s: %d bytes, a month file has %d' % (path, len(data), RECORDS_PER_FILE * RECORD_BYTES),
                  file=sys.stderr)
            problems += 1

        for day in range(1, RECORDS_PER_FILE + 1):
            record = data[(day - 1) * RECORD_BYTES:day * RECORD_BYTES]
            if len(record) < RECORD_BYTES or record == EMPTY:
                continue
            counters, crc = record[:-CRC_BYTES], record[-CRC_BYTES:]
            try:
                date = datetime.date(year, month, day)
            except ValueError:
                date = None                         # a record where the month has no such day
            if date is None or binascii.crc32(counters) != struct.unpack(CRC, crc)[0]:
                print('%04d-%02d-%02d: bad record, left out' % (year, month, day), file=sys.stderr)
                problems += 1
                continue
            slots = [None if counter == NO_DATA else counter for counter in struct.unpack(COUNTERS, counters)]
            if any(counter is not None for counter in slots):
                days[date] = slots
            else:
                days.pop(date, None)                # a day without a single reading is left out

    factor = args.coefficient * args.unit
    out = csv.writer(sys.stdout, lineterminator='\n')
    out.writerow(['time', 'counter', 'kwh', 'usage_kwh'])
    for date in sorted(days):
        following = days.get(date + datetime.timedelta(days=1))
        readings = days[date] + [following[0] if following else None]   # after 23:30 comes the next day's 00:00
        for slot in range(SLOTS):
            minutes = slot * MINUTES_PER_SLOT
            this, after = readings[slot], readings[slot + 1]
            out.writerow(['%s %02d:%02d' % (date.isoformat(), minutes // 60, minutes % 60),
                          '' if this is None else this,
                          '' if this is None else text(this * factor),
                          '' if this is None or after is None else text((after - this) * factor)])
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
