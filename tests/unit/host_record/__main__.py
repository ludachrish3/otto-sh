"""``python -m tests.unit.host_record [--check] [--scenario ID] [--out DIR]``."""

import argparse
import asyncio
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ._generate import Measured


def main(argv: list[str] | None = None) -> int:
    """Write the record, or with ``--check`` say which scenario's record is stale."""
    from ._generate import RECORD_DIR, Timing, check_all, measured, write_all
    from .scenarios import scenarios

    parser = argparse.ArgumentParser(prog="python -m tests.unit.host_record")
    parser.add_argument("--check", action="store_true", help="compare, write nothing")
    parser.add_argument(
        "--scenario", default=None, choices=sorted(scenarios()), help="one scenario id"
    )
    parser.add_argument("--out", type=Path, default=RECORD_DIR, help="the record's directory")
    args = parser.parse_args(argv)
    timings: dict[str, Timing] = {}
    if args.check:
        stale = asyncio.run(check_all(args.out, args.scenario, timings))
        _summary(timings, measured(args.out, timings) if args.scenario is None else None)
        for scenario_id in stale:
            print(f"stale: {scenario_id}", file=sys.stderr)  # noqa: T201 -- the CLI's answer
        return 1 if stale else 0
    for path in asyncio.run(write_all(args.out, args.scenario, timings)):
        print(path)  # noqa: T201 -- the CLI's answer
    _summary(timings, measured(args.out, timings) if args.scenario is None else None)
    return 0


def _summary(timings: dict, figures: "Measured | None") -> None:
    """What each scenario's generation waited, and with every scenario the five figures the
    budgets bound, on stderr: measurements, not the record."""
    for scenario_id, timing in timings.items():
        print(timing.line(scenario_id), file=sys.stderr)  # noqa: T201 -- the CLI's answer
    if figures is not None:
        for line in figures.lines():
            print(line, file=sys.stderr)  # noqa: T201 -- the CLI's answer


if __name__ == "__main__":
    sys.exit(main())
