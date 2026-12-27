"""Standalone offline gate. Run with python -B tests/audit/check.py."""

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))


def main():
    suite = unittest.defaultTestLoader.discover(str(HERE), pattern="test_*.py")
    if not suite.countTestCases():
        raise SystemExit("audit: no tests discovered")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.testsRun or result.testsRun == len(result.skipped):
        raise SystemExit("audit: no tests executed")
    return int(not result.wasSuccessful())


if __name__ == "__main__":
    sys.exit(main())
