#
# Config push: a data file received over MQTT replaces the one on flash, after it has been checked.
# See docs/spec-ota-config.md.
#
# Which files, and how each is checked, is given as a table: file name -> action(name, path).
# An action is called with the candidate file, before it replaces the file in use. It raises if the candidate
# cannot be used. Otherwise it has its consumer read the file again at its next use.
#
import binascii
import json
import os


class ConfigSync:
    def __init__(self, rules, dir='/flash', limit=8192):
        self.rules = rules              # file name -> action(name, path), for the files that may be pushed
        self.dir = dir                  # where the data files are
        self.limit = limit              # largest file accepted, in bytes
        self.pending = {}               # name -> payload received and not yet handled
        self.results = {}               # name -> {'result', 'crc32'} of the last push: the status

    def receive(self, topic, payload):
        """The umqtt callback. It runs inside subscribe() and check_msg(), so it only keeps the message."""
        name = topic.decode().rsplit('/', 1)[-1]
        if name in self.rules:
            self.pending[name] = payload

    def step(self):
        """
        Called once per main loop iteration, after check_msg(). Handles every file received since the last call.
        Returns [(name, result)] with result 'unchanged', 'ok' or 'rejected: <why>'. Empty if nothing was waiting.
        """
        pending, self.pending = self.pending, {}
        handled = []
        for name in sorted(pending):
            payload = pending[name]
            result = self._apply(name, payload)
            self.results[name] = {'result': result}
            if result in ('ok', 'unchanged'):
                self.results[name]['crc32'] = '%08x' % binascii.crc32(payload)     # of the file now in use
            handled.append((name, result))
        return handled

    def _apply(self, name, payload):
        """Replace the file with payload, if it differs and its action accepts it. The file in use is only ever
        replaced by a checked one."""
        path = self.dir + '/' + name
        if not payload:
            return 'rejected: empty'            # what a broker sends when a retained message is cleared
        if len(payload) > self.limit:
            return 'rejected: %d bytes, limit %d' % (len(payload), self.limit)

        # The broker replays every file on each connect: an identical one must not cost a flash write
        try:
            with open(path, 'rb') as f:
                if f.read() == payload:
                    return 'unchanged'
        except OSError:
            pass                                # the device does not have this file yet

        try:
            if not isinstance(json.loads(payload.decode()), dict):
                return 'rejected: not a JSON object'
        except ValueError:
            return 'rejected: not JSON'

        # The candidate is checked beside the file in use, and takes its place in one step
        candidate = path + '.new'
        try:
            with open(candidate, 'wb') as f:
                f.write(payload)
            self.rules[name](name, candidate)
            os.rename(candidate, path)
        except Exception as e:
            try:
                os.remove(candidate)
            except OSError:
                pass
            return 'rejected: %s' % e
        return 'ok'
