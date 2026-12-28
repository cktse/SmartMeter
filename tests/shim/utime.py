"""Stand-in for MicroPython's utime: a clock the test controls.

Time only moves when a test sets it, or when the code under test sleeps.

It behaves as the device's firmware was measured to (timetest.py, 2026-12-29):
  localtime() - gmtime()        32400 s   localtime() applies the timezone
  mktime(localtime()) - time()  32400 s   so mktime() does not undo localtime()
  mktime(gmtime()) - time()         0 s   mktime() takes its tuple as UTC: it is the opposite of gmtime()
"""
import calendar
import time as _time

TIMEZONE = 9 * 60 * 60     # JST

_now = 0.0                 # seconds, UTC


def set_clock(year, month, day, hour=0, minute=0, second=0):
    """Test control: set the current local time."""
    global _now
    _now = float(calendar.timegm((year, month, day, hour, minute, second)) - TIMEZONE)


def advance(seconds):
    """Test control: let time pass."""
    global _now
    _now += seconds


def time():
    return int(_now)


def gmtime(secs=None):
    t = _time.gmtime(time() if secs is None else secs)
    # MicroPython layout: (year, month, mday, hour, minute, second, weekday, yearday)
    return (t.tm_year, t.tm_mon, t.tm_mday, t.tm_hour, t.tm_min, t.tm_sec, t.tm_wday, t.tm_yday)


def localtime(secs=None):
    return gmtime((time() if secs is None else secs) + TIMEZONE)


def mktime(tm):
    return calendar.timegm(tuple(tm[:6]))


def sleep(seconds):
    advance(seconds)


def sleep_ms(ms):
    advance(ms / 1000)
