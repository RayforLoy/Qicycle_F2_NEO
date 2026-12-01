"""Run all F2 firmware simulation checks without attaching to the instrument."""

import argparse
import os
import unittest
from pathlib import Path

from simulation.machine import ROOT, read_flash


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--flash", type=Path, help="Full Flash dump of the verified stock firmware")
    parser.add_argument("-v", "--verbose", action="store_true", help="List each case and result")
    args = parser.parse_args()
    if args.flash is not None:
        os.environ["F2_SIM_IMAGE"] = str(args.flash.resolve())
    try:
        read_flash()
    except (OSError, ValueError) as error:
        parser.error(str(error))

    suite = unittest.defaultTestLoader.discover(str(ROOT / "simulation"), top_level_dir=str(ROOT))
    if not suite.countTestCases():
        parser.error("no firmware simulation cases were discovered")
    result = unittest.TextTestRunner(verbosity=2 if args.verbose else 1).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
