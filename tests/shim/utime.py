"""Stand-in for MicroPython's utime: a clock the test controls.

Time only moves when a test sets it, or when the code under test sleeps.
The clock is treated as local time, so results do not depend on the host timezone.
"""
import calendar
import time as _time

_now = 0.0


def set_clock(year, month, day, hour=0, minute=0, second=0):
    """Test control: set the current local time."""
    global _now
    _now = float(calendar.timegm((year, month, day, hour, minute, second)))


def advance(seconds):
    """Test control: let time pass."""
    global _now
    _now += seconds


def time():
    return int(_now)


def localtime(secs=None):
    t = _time.gmtime(time() if secs is None else secs)
    # MicroPython layout: (year, month, mday, hour, minute, second, weekday, yearday)
    return (t.tm_year, t.tm_mon, t.tm_mday, t.tm_hour, t.tm_min, t.tm_sec, t.tm_wday, t.tm_yday)


def gmtime(secs=None):
    return localtime(secs)


def mktime(tm):
    return calendar.timegm(tuple(tm[:6]))


def sleep(seconds):
    advance(seconds)


def sleep_ms(ms):
    advance(ms / 1000)
