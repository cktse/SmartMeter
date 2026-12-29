#
# History cache: the meter's 30-minute counters for past days, kept on flash by date.
# See docs/spec-history-cache.md.
#
# A date is (year, month, day): the first three fields of a time tuple, as utime.localtime() returns.
# A day's data is 48 counters, None where the meter had no reading.
# On flash: <dir>/<meter id>/YYYY-MM.bin, one file per month with 31 records, one per day of the month.
# A record is the 48 counters followed by their CRC32.
#
import binascii
import os
import struct
import utime

WINDOW_DAYS = 45                    # past days the meter keeps (the protocol's day offset goes up to 99)
SLOTS = 48                          # half-hourly counters in a day
COUNTERS = '>%dI' % SLOTS           # a day's counters as stored
CRC = '>I'
CRC_BYTES = 4
RECORD_BYTES = SLOTS * 4 + CRC_BYTES
RECORDS_PER_FILE = 31
NO_DATA = 0xFFFFFFFE                # the meter's marker for a slot without a reading, stored as it is
EMPTY = b'\xff' * RECORD_BYTES      # a record that has not been written
SECONDS_PER_DAY = 24 * 60 * 60
BYTES_PER_KB = 1024


def seconds(date):
    return utime.mktime(date + (0, 0, 0, 0, 0))    # mktime() pairs with gmtime(): no timezone in either


def days_before(date, count):
    """The date `count` days before `date`. A negative count gives a later date."""
    return tuple(utime.gmtime(seconds(date) - count * SECONDS_PER_DAY)[:3])


def readings(slots):
    """A day's counters in order, without the slots that have no reading."""
    return [counter for counter in slots or () if counter is not None]


class History:
    def __init__(self, fetch, meter_id, dir='/flash/hist', interval=30, guard=120, reserve_kb=64):
        """fetch(days_ago) asks the meter for one past day and returns (days_ago as echoed, 48 counters)."""
        self.fetch = fetch
        self.folder = dir + '/' + meter_id     # a replaced meter gets a folder of its own
        self.interval = interval               # seconds between requests
        self.guard = guard                     # seconds either side of midnight in which no request is made
        self.reserve_kb = reserve_kb           # free flash below which no new month file is started
        self.full = False                      # flash cannot take more, so nothing more is fetched
        self.wanted = None                     # a date a caller asked for and did not get, until step() takes it
        self.next_at = 0                       # when the next request may go out, in utime.time() seconds
        self.counts = {'requests': 0, 'failed': 0, 'rejected': 0, 'discarded': 0}

        # Which days are on flash: read once here, then kept up to date as days are written
        self.days = set()
        for folder in (dir, self.folder):
            try:
                os.mkdir(folder)
            except OSError:
                pass                           # already there
        for name in os.listdir(self.folder):
            try:
                year, month = int(name[0:4]), int(name[5:7])
            except ValueError:
                continue                       # not a month file
            with open(self.folder + '/' + name, 'rb') as f:
                for day in range(1, RECORDS_PER_FILE + 1):
                    record = f.read(RECORD_BYTES)
                    counters, crc = record[:-CRC_BYTES], record[-CRC_BYTES:]
                    if len(record) == RECORD_BYTES and record != EMPTY \
                            and binascii.crc32(counters) == struct.unpack(CRC, crc)[0]:
                        self.days.add((year, month, day))

    def get(self, date):
        """
        The 48 counters of a past day, or None if it is not in the cache. It is then fetched ahead of the rest.
        date is a time tuple, as utime.localtime() returns. Only its year, month and day are used.
        """
        date = tuple(date[:3])
        if date not in self.days:
            self.wanted = date
            return None
        return self._read(date)

    def status(self):
        today = tuple(utime.localtime()[:3])
        oldest = days_before(today, WINDOW_DAYS)
        stored = len([date for date in self.days if oldest <= date < today])
        status = {'stored': stored, 'missing': WINDOW_DAYS - stored, 'full': self.full}
        status.update(self.counts)
        return status

    def step(self):
        """
        Called once per main loop iteration. Makes at most one history request.
        Returns None if no request was made, otherwise (outcome, date, why) with outcome one of
        'stored', 'failed' (no answer, or no room on flash), 'rejected' (bad data), 'discarded' (ran into midnight).
        """
        now = utime.time()
        if self.full or now < self.next_at or self._near_midnight():
            return None
        self.next_at = now + self.interval

        # Which day to ask for: the one a caller is waiting for, otherwise the oldest one missing
        today = tuple(utime.localtime()[:3])
        oldest = days_before(today, WINDOW_DAYS)
        date, self.wanted = self.wanted, None
        if date is None or date in self.days or not oldest <= date < today:
            date = oldest
            while date in self.days:
                date = days_before(date, -1)
            if date >= today:
                return None                    # nothing is missing
        days_ago = (seconds(today) - seconds(date)) // SECONDS_PER_DAY

        self.counts['requests'] += 1
        try:
            echoed, slots = self.fetch(days_ago)
        except Exception as e:
            self.counts['failed'] += 1
            return ('failed', date, str(e))

        # The meter counts days back from its own today. If the date changed during the request, or is
        # about to, there is no telling which day the answer is for.
        if tuple(utime.localtime()[:3]) != today or self._near_midnight():
            self.counts['discarded'] += 1
            return ('discarded', date, 'ran into midnight')

        # Is the answer believable?
        counters = readings(slots)
        why = None
        if echoed != days_ago:
            why = 'meter answered for day %s, asked for day %d' % (echoed, days_ago)
        elif len(slots) != SLOTS:
            why = '%d slots' % len(slots)
        elif counters != sorted(counters):
            why = 'counters go down within the day'
        elif counters:
            # Counters only go up, so a day returned for the wrong date overlaps the stored day next to it
            before = readings(self._read(days_before(date, 1)))
            after = readings(self._read(days_before(date, -1)))
            if before and before[-1] > counters[0]:
                why = 'starts below the end of the day before'
            elif after and after[0] < counters[-1]:
                why = 'ends above the start of the day after'
        if why:
            self.counts['rejected'] += 1
            return ('rejected', date, why)

        record = struct.pack(COUNTERS, *[NO_DATA if counter is None else counter for counter in slots])
        if not self._write(date, record + struct.pack(CRC, binascii.crc32(record))):
            self.counts['failed'] += 1
            return ('failed', date, 'no room on flash')
        self.days.add(date)
        return ('stored', date, None)

    def _near_midnight(self):
        hour, minute, second = utime.localtime()[3:6]
        seconds = (hour * 60 + minute) * 60 + second
        return seconds < self.guard or seconds >= SECONDS_PER_DAY - self.guard

    def _read(self, date):
        """A stored day's 48 counters, or None if the day is not on flash."""
        if date not in self.days:
            return None
        year, month, day = date
        try:
            with open('%s/%04d-%02d.bin' % (self.folder, year, month), 'rb') as f:
                f.seek((day - 1) * RECORD_BYTES)
                record = f.read(RECORD_BYTES)
            counters = struct.unpack(COUNTERS, record[:-CRC_BYTES])
        except (OSError, ValueError):
            self.days.discard(date)            # the record cannot be read any more: treat the day as missing
            return None
        return [None if counter == NO_DATA else counter for counter in counters]

    def _write(self, date, record):
        """Put a record in its place in its month file. Returns False, for good, if flash cannot take it."""
        year, month, day = date
        path = '%s/%04d-%02d.bin' % (self.folder, year, month)
        try:
            try:
                os.stat(path)
            except OSError:
                # a new month: start its file only if that leaves the reserve free
                stat = os.statvfs(self.folder)
                if stat[1] * stat[4] < self.reserve_kb * BYTES_PER_KB:     # block size x blocks available
                    self.full = True
                    return False
                with open(path, 'wb') as f:
                    for _ in range(RECORDS_PER_FILE):
                        f.write(EMPTY)
            with open(path, 'r+b') as f:
                f.seek((day - 1) * RECORD_BYTES)
                f.write(record)
        except OSError:
            self.full = True
            return False
        return True
