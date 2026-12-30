#!/usr/bin/env python3
"""Tell whether two JSON data files hold the same data, apart from when they were written.

    python samedata.py OLD NEW      # exit status 0 if the same, 1 if not

Every `last_updated` entry is left out of the comparison, wherever it sits. refresh.sh uses this to keep the
old file when a scraper brought nothing new, so that the device is not asked to rewrite it.
"""
import json
import sys


def without_timestamps(data):
    if isinstance(data, dict):
        return {key: without_timestamps(value) for key, value in data.items() if key != 'last_updated'}
    if isinstance(data, list):
        return [without_timestamps(value) for value in data]
    return data


def main(argv=None):
    old, new = (sys.argv[1:] if argv is None else argv)
    loaded = []
    for path in (old, new):
        try:
            with open(path, encoding='utf-8') as f:
                loaded.append(without_timestamps(json.load(f)))
        except (OSError, ValueError) as e:
            # a file that is missing or not JSON is not the same as anything
            print('%s: %s' % (path, e), file=sys.stderr)
            return 1
    return 0 if loaded[0] == loaded[1] else 1


if __name__ == '__main__':
    sys.exit(main())
