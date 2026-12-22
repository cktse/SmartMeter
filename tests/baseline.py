"""Compare a test result with its committed baseline, or rewrite the baseline in update mode."""
import json
import os

UPDATE = False  # set by run.py --update
DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'baseline')


def check(testcase, name, data):
    """Assert that data equals tests/baseline/<name>.json."""
    path = os.path.join(DIR, name + '.json')
    text = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + '\n'

    if UPDATE:
        with open(path, 'w', encoding='utf-8') as f:
            f.write(text)
        return

    if not os.path.exists(path):
        testcase.fail('No baseline %s. Run "make baseline" and review the result.' % path)
    with open(path, encoding='utf-8') as f:
        expected = json.load(f)
    testcase.maxDiff = None
    # round trip so tuples and lists compare the same way the file stores them
    testcase.assertEqual(expected, json.loads(text))
