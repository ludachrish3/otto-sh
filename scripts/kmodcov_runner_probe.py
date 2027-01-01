"""Throwaway measurement: boot the published kmodcov guests on this machine, with KVM or TCG.

Never merged. One JSON line per boot goes to ``<out>/results.jsonl``.
"""

import argparse
import asyncio
import json
import re
import sys
import time
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).parent / "bed/guests")]

from qemu_guest import GuestProcess, Tap  # noqa: E402

from scripts import build_kmodcov_guest_images as build  # noqa: E402
from tests._fixtures import kmodcov_guests as table  # noqa: E402

HOST_IP, GUEST_IP = "203.0.113.65", "203.0.113.66"
CLOCK = re.compile(r".*(?:BogoMIPS|clocksource|TSC|tsc:|soft lockup|calibrat|Brought up|smp: ).*")
CPU = "i=0; while [ $i -lt 100000 ]; do i=$((i+1)); done"
FORK = "i=0; while [ $i -lt 300 ]; do /bin/true; i=$((i+1)); done"


async def _ready(guest: GuestProcess, limit: float) -> None:
    """Return when the guest's telnet port has sent ``login:``; its exit or *limit* is an error."""
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if not guest.running:
            raise RuntimeError("qemu exited during the boot")
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(GUEST_IP, 23), 5)
        except OSError:
            await asyncio.sleep(0.2)
            continue
        except asyncio.TimeoutError:
            continue
        try:
            await asyncio.wait_for(reader.readuntil(b"login:"), max(1.0, end - time.monotonic()))
            return
        except (asyncio.IncompleteReadError, OSError):
            await asyncio.sleep(0.2)
        finally:
            writer.close()
    raise RuntimeError(f"no login prompt in {limit:.0f} s")


async def _measure(guest: GuestProcess, started: float, row: dict, limit: float) -> None:
    await _ready(guest, limit)
    row["login_s"] = round(time.monotonic() - started, 1)
    session = build.OttoTelnet(23)
    session.client.host = GUEST_IP
    await session.open(60)

    async def timed(name: str, command: str) -> str:
        t = time.monotonic()
        text = await session.run(f"{command}; echo {name}_$((40 + 2))_END", f"{name}_42_END", 600)
        row[f"{name.lower()}_s"] = round(time.monotonic() - t, 2)
        return text

    try:
        text = await timed("INFO", "uname -r; grep -c ^processor /proc/cpuinfo")
        row["release"] = re.findall(r"^(\d+\.\d+\S*)\s*$", text, re.MULTILINE)
        row["cpus"] = re.findall(r"^(\d+)\s*$", text, re.MULTILINE)
        await timed("CPU", CPU)
        await timed("FORK", FORK)
        text = await timed(
            "SLEEP",
            "echo T=$(cut -d' ' -f1 /proc/uptime); sleep 20; echo T=$(cut -d' ' -f1 /proc/uptime)",
        )
        ticks = [float(x) for x in re.findall(r"^T=([\d.]+)", text, re.MULTILINE)]
        row["guest_sleep_s"] = round(ticks[1] - ticks[0], 2) if len(ticks) == 2 else None
    finally:
        await session.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--kernel", required=True, help="base guest id; its variants come with it")
    ap.add_argument("--accel", required=True, choices=["kvm", "tcg"])
    ap.add_argument("--boots", type=int, required=True)
    ap.add_argument("--limit", type=float, default=600)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    recipe = table.load_guest_recipe()
    ids = [
        g for g in table.published_guests() if g == args.kernel or g.startswith(args.kernel + "-")
    ]
    bad = 0
    for gid in ids:
        entry = table.kernel_entry(recipe, gid)
        kernel, initrd = (table.asset(n) for n in table.installed_assets(gid, recipe))
        line = table.kernel_cmdline(gid, entry, ip=GUEST_IP, mask="255.255.255.252", gw=HOST_IP)
        for boot in range(1, args.boots + 1):
            log = args.out / f"{gid}-{args.accel}-{boot}.serial"
            guest = GuestProcess(
                name=gid,
                binary=table.qemu_binary(gid, recipe),
                machine_args=[
                    *table.machine_options(entry),
                    "-kernel",
                    str(kernel),
                    "-initrd",
                    str(initrd),
                    "-append",
                    line,
                    "-netdev",
                    "tap,id=n0,ifname=kgprobe,script=no,downscript=no",
                    "-device",
                    f"{table.GUEST_NIC},netdev=n0",
                ],
                tap=Tap("kgprobe", HOST_IP),
                accel=args.accel,
                console_port=None,
                console_log=log,
                monitor=args.out / "mon",
            )
            row: dict = {"id": gid, "accel": args.accel, "boot": boot}
            started = time.monotonic()
            try:
                with guest:
                    asyncio.run(_measure(guest, started, row, args.limit))
            except Exception as exc:  # noqa: BLE001 -- a probe records every failure
                row["error"] = f"{type(exc).__name__}: {exc}"[:400]
                bad += 1
            console = log.read_text(errors="replace") if log.exists() else ""
            row["findings"] = build.console_findings(console)
            row["clock"] = [m.group(0).strip()[:140] for m in CLOCK.finditer(console)][:14]
            with (args.out / "results.jsonl").open("a") as fh:
                fh.write(json.dumps(row) + "\n")
            print(json.dumps({k: v for k, v in row.items() if k != "clock"}), flush=True)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
