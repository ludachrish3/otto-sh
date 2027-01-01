"""Throwaway measurement: how long the leak detector of a guest names freed credentials.

Never merged. No module is loaded. One JSON line per series goes to ``<out>/leaks.jsonl``.
"""

import argparse
import asyncio
import json
import re
import sys
import time
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).parent)]

import kmodcov_runner_probe as probe  # noqa: E402

LEAKS = "/sys/kernel/debug/kmemleak"
AT = [6, 12, 18, 30, 60, 90]
FOUND = re.compile(r'unreferenced object (0x[0-9a-f]+) \(size (\d+)\):\s+comm "([^"]*)", pid (\d+), jiffies (\d+)')


async def _series(session, rows: list, tag: dict) -> None:
    async def sh(command: str) -> str:
        return await session.run(f"{command}; echo KL_$((40 + 2))_END", "KL_42_END", 600)

    async def look(at: str) -> None:
        text = await sh(f"echo scan > {LEAKS}; echo UP=$(cut -d' ' -f1 /proc/uptime); cat {LEAKS}")
        up = re.search(r"^UP=([\d.]+)", text, re.MULTILINE)
        rows.append({**tag, "at": at, "up": up and up.group(1), "objects": FOUND.findall(text)})

    await sh(probe.FORK)
    began = time.monotonic()
    await look("0")
    for at in AT:
        await asyncio.sleep(max(0.0, began + at - time.monotonic()))
        await look(str(at))
    # Work on both processors: whatever only waits for one of them to do something goes now.
    await sh(f"({probe.CPU}) & ({probe.CPU}) & ({probe.CPU}) & wait; {probe.FORK}")
    await look("after work 1")
    await look("after work 2")


def _watch(rows: list, boot: int, accel: str):
    async def measure(guest, started, row, limit) -> None:
        await probe._ready(guest, limit)
        session = probe.build.OttoTelnet(23)
        session.client.host = probe.GUEST_IP
        await session.open(60)
        try:
            await session.run(
                "mount -t debugfs none /sys/kernel/debug; echo scan=off > "
                f"{LEAKS}; echo MT_$((40 + 2))_END",
                "MT_42_END",
                60,
            )
            for n in range(1, 4):
                await _series(session, rows, {"accel": accel, "boot": boot, "series": n})
        finally:
            await session.close()

    return measure


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--kernel", required=True)
    ap.add_argument("--accel", required=True)
    ap.add_argument("--boots", type=int, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    everything = probe.table.published_guests
    probe.table.published_guests = lambda: [g for g in everything() if g == args.kernel]
    bad = 0
    for boot in range(1, args.boots + 1):
        rows: list = []
        probe._measure = _watch(rows, boot, args.accel)
        sys.argv = [
            "probe", "--kernel", args.kernel, "--accel", args.accel, "--boots", "1",
            "--out", str(args.out / f"{args.accel}-{boot}"),
        ]
        bad += probe.main()
        with (args.out / "leaks.jsonl").open("a") as fh:
            for row in rows:
                fh.write(json.dumps({"guest": args.kernel, **row}) + "\n")
                print(json.dumps({"guest": args.kernel, **row}), flush=True)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
