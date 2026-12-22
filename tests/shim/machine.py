"""Stand-in for MicroPython's machine module: a UART driven by a scripted exchange.

A test describes the conversation with the radio module as a list of steps:

    machine.UART.expect([
        ('SKSENDTO', []),                               # what the driver writes, lines the module returns
        (b'\\x10\\x81', ['EVENT 21 FE80:... 00', 'OK', 'ERXUDP ...']),
    ])

Each write by the driver must start with the next step's text, and releases that step's lines.
"""
import utime


class ScriptError(BaseException):
    """The driver left the script. Not an Exception, so the driver's own handlers cannot swallow it."""


class ResetCalled(Exception):
    """machine.reset() was called."""


def _to_bytes(data):
    return data.encode() if isinstance(data, str) else bytes(data)


class Line(bytes):
    """A received line. MicroPython lets bytes methods take a str, and the driver relies on that."""

    def startswith(self, prefix, *args):
        return bytes.startswith(self, _to_bytes(prefix), *args)

    def endswith(self, suffix, *args):
        return bytes.endswith(self, _to_bytes(suffix), *args)

    def __contains__(self, item):
        return bytes.__contains__(self, _to_bytes(item))


class UART:
    steps = []     # remaining (expected write, lines) pairs
    buffer = []    # lines released and not yet read
    sent = []      # everything the driver wrote

    @classmethod
    def expect(cls, steps):
        """Test control: start a new scripted exchange."""
        cls.steps = [(_to_bytes(want), [_to_bytes(ln) + b'\r\n' for ln in lines]) for want, lines in steps]
        cls.buffer = []
        cls.sent = []

    @classmethod
    def finished(cls):
        """Test control: true when every step was used and every line was read."""
        return not cls.steps and not cls.buffer

    def __init__(self, *args, **kwargs):
        pass

    def init(self, *args, **kwargs):
        pass

    def any(self):
        if not UART.buffer:
            utime.advance(1)  # nothing to read: let time pass so the driver's timeout can elapse
        return len(UART.buffer)

    def readline(self):
        return Line(UART.buffer.pop(0)) if UART.buffer else None

    def read(self):
        data = b''.join(UART.buffer)
        UART.buffer = []
        return data or None

    def write(self, data):
        data = _to_bytes(data)
        UART.sent.append(data)
        if not UART.steps:
            raise ScriptError('unexpected write after the end of the script: %r' % data)
        want, lines = UART.steps[0]
        if not data.startswith(want):
            raise ScriptError('driver wrote %r, script expected %r' % (data, want))
        UART.steps.pop(0)
        UART.buffer.extend(lines)
        return len(data)


def reset():
    raise ResetCalled()
