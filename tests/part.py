"""python tests/part.py <i> <n>: every n-th test of the whole suite, starting at i, so that n machines or programs share it."""
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent


def flat(s):
    for x in s:
        yield from flat(x) if isinstance(x, unittest.TestSuite) else [x]


if __name__ == "__main__":
    i, n = int(sys.argv[1]), int(sys.argv[2])
    every = sorted(flat(unittest.defaultTestLoader.discover(str(HERE))), key=lambda t: t.id())
    if len(every) < 50 or any("_FailedTest" in t.id() for t in every):
        sys.exit("the suite could not be collected: " + ", ".join(t.id() for t in every if "_FailedTest" in t.id()))
    mine = every[i::n]
    print(f"part {i} of {n}: {len(mine)} of {len(every)} tests")
    sys.exit(not unittest.TextTestRunner(verbosity=1).run(unittest.TestSuite(mine)).wasSuccessful())
