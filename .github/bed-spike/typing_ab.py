"""otto itself against zephyr37_nofs: commands typed whole, or BEGIN first, in alternating blocks."""
import asyncio, dataclasses, sys, time
sys.path[:0] = [".", "tests/custom_hosts"]

from pathlib import Path
import custom_hosts; custom_hosts.register()
from otto.host.command_frame import ZephyrSerialFrame
from otto.labs.loader import load_lab

SHORT = "definitely_not_a_zephyr_command"
LONG = "not_a_command " + "41 42 43 44 " * 16
ring = 0

async def block(first, paced, cmd, n):
    lab = load_lab(["unix", "embedded"], search_paths=[Path("tests/_fixtures/lab_data/tech1/lab.jsonnet").resolve()])
    host = next(h for h in lab.hosts.values() if h.id == "zephyr37-nofs")
    host.console_options = dataclasses.replace(host.console_options, port=int(sys.argv[3]))
    host.console_options = dataclasses.replace(host.console_options, write_chunk_size=paced)
    host.rebuild_connections()
    used = host._connections._console_options
    assert used.port == int(sys.argv[3]) and used.write_chunk_size == paced, used
    ZephyrSerialFrame.types_begin_first = first
    bad = 0; slow = 0.0; sample = None
    try:
        for _ in range(n):
            t0 = time.time(); r = (await host.run(cmd, timeout=4)).only; slow = max(slow, time.time() - t0)
            if r.retcode != -8:
                bad += 1; sample = sample or repr(r)[:300]
    finally:
        await host.close()
    return bad, slow, sample

async def main(rounds, n):
    arms = [(f, p, c) for c in ("short", "long") for f, p in ((False, 64), (True, 64), (True, 32), (True, 16))]
    total = {a: [0, 0, 0.0, None] for a in arms}
    for r in range(rounds):
        for a in arms:
            bad, slow, sample = await block(a[0], a[1], SHORT if a[2] == "short" else LONG, n)
            t = total[a]; t[0] += bad; t[1] += n; t[2] = max(t[2], slow); t[3] = t[3] or sample
            print("round", r, a, bad, "of", n, flush=True)
    for (first, paced, c), (bad, count, slow, sample) in total.items():
        print(f"RESULT {'BEGIN first' if first else 'typed whole'}, {f'{paced}/15ms'}, {c}: {bad}/{count} failed, slowest {slow:.2f} s", flush=True)
        if sample: print("   sample:", sample)
if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]), int(sys.argv[2])))
