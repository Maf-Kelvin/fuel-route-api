"""Compare the detour optimizer with the brute-force oracle on many seeded random cases.

    PYTHONPATH=. python3 scripts/oracle_sweep.py                 # 20,000 + 20,000 cases
    PYTHONPATH=. python3 scripts/oracle_sweep.py --count 100000 --start 500000

The oracle (tests/test_detour_optimizer.py) shares no code with the optimizer: it
enumerates every ordered subset of stations and every integer purchase schedule. Needs
no database. Exits 1 on any disagreement and prints the failing seeds.
"""

import argparse
import random
import sys
import time

sys.path.insert(0, "tests")
from test_detour_optimizer import agree, clustered_case, random_case  # noqa: E402


def sweep(label, make, start, count):
    began = time.time()
    bad = [s for s in range(start, start + count) if not agree(make(random.Random(s)))]
    print(f"{label}: {count} cases from seed {start}, {len(bad)} mismatches "
          f"({time.time() - began:.0f} s)" + (f" seeds {bad[:20]}" if bad else ""))
    return bad


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=20_000)
    parser.add_argument("--start", type=int, default=100_000)
    args = parser.parse_args()
    bad = sweep("general  ", random_case, args.start, args.count)
    bad += sweep("clustered", clustered_case, args.start, args.count)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
