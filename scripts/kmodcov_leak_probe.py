"""Throwaway measurement: how long the leak detector of a guest names freed credentials.

Never merged. No module is loaded. One JSON line per series goes to ``<out>/leaks.jsonl``.
"""

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).parent)]

import kmodcov_runner_probe as probe  # noqa: E402

LEAKS = "/sys/kernel/debug/kmemleak"
FOUND = re.compile(r'unreferenced object (0x[0-9a-f]+) \(size (\d+)\):\s+comm "([^"]*)", pid (\d+), jiffies (\d+)')


async def _series(session, rows: list, tag: dict) -> None:
    async def sh(command: str) -> str:
        return await session.run(f"{command}; echo KL_$((40 + 2))_END", "KL_42_END", 600)

    async def listed(at: str) -> None:
        text = await sh(f"cat {LEAKS}; echo RC=$?")
        rows.append({**tag, "at": at, "read": "RC=0" in text, "objects": FOUND.findall(text)})

    # As the lane does it, except for who waits: a process of the guest, which ends just before
    # the second scan, or nobody in the guest.
    await sh(probe.FORK)
    await sh(f"echo scan > {LEAKS}")
    if tag["waits"] == "guest":
        await sh("sleep 6")
    else:
        await asyncio.sleep(6)
    await sh(f"echo scan > {LEAKS}")
    await listed("second scan")
    await asyncio.sleep(2)
    await sh(f"echo scan > {LEAKS}")
    await listed("third scan, 2 s later")


def _watch(rows: list, boot: int, accel: str):
    async def measure(guest, started, row, limit) -> None:
        await probe._ready(guest, limit)
        session = probe.build.OttoTelnet(23)
        session.client.host = probe.GUEST_IP
        await session.open(60)
        try:
            await session.run(
                "mount -t debugfs none /sys/kernel/debug; "
                "echo MT_$((40 + 2))_END",
                "MT_42_END",
                60,
            )
            for n in range(1, 9):
                for waits in ("guest", "host"):
                    tag = {"accel": accel, "boot": boot, "series": n, "waits": waits}
                    await _series(session, rows, tag)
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
