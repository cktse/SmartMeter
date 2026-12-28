"""Run the automated tests on a development machine.

    python3 tests/run.py [--update] [-v] [pattern]
"""
import argparse
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def main():
    ap = argparse.ArgumentParser(description='Run the SmartMeter tests.')
    ap.add_argument('--update', action='store_true',
                    help='rewrite the baselines instead of comparing against them')
    ap.add_argument('-v', '--verbose', action='store_true', help='list each test')
    ap.add_argument('pattern', nargs='?', default='test_*.py',
                    help='test file pattern (default: test_*.py)')
    args = ap.parse_args()

    # appended, not inserted: the root holds a MicroPython-only logging.py that must not shadow the standard one
    sys.path += [ROOT, os.path.join(HERE, 'shim'), os.path.join(ROOT, 'utils'), os.path.join(ROOT, 'apps')]

    import baseline
    baseline.UPDATE = args.update

    suite = unittest.defaultTestLoader.discover(HERE, pattern=args.pattern, top_level_dir=HERE)
    # buffer: the code under test prints and logs freely, show that only for failing tests
    result = unittest.TextTestRunner(verbosity=2 if args.verbose else 1, buffer=True).run(suite)
    if args.update and result.wasSuccessful():
        print('Baselines rewritten in tests/baseline/. Review the diff before committing.')
    sys.exit(0 if result.wasSuccessful() else 1)


if __name__ == '__main__':
    main()
