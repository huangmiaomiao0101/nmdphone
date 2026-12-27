"""Independent, offline-only acceptance runner for ReDroid-Wifi."""

from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
sys.dont_write_bytecode = True


def main():
    suite = unittest.defaultTestLoader.discover(str(HERE), pattern="test_*.py")
    if suite.countTestCases() == 0:
        print("ERROR: no Wi-Fi tests discovered", file=sys.stderr)
        return 1
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful() or result.testsRun <= len(result.skipped):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
