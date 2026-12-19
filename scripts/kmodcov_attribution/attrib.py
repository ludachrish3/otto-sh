"""attrib <guest> <set> <from> <to> [--tmo S] [--rounds N] [--boots N]: a guest's attribution.

Run from the checkout root as ``python3 -m scripts.kmodcov_attribution.attrib``.

Boots a published kmodcov guest once per index under QEMU on this machine, with
a per-set guest script and the set's modules injected as an extra newc cpio after
the published initramfs (which is never rebuilt). Never retries. Every guest
detail comes from the guest recipe and its helpers: the emulator, the machine and
its memory, the kernel command line, the NIC; the kernel and initramfs are the
verified pinned assets. Modules are built by the conformance cells' own build
(:func:`build_mods`, run when the set's modules are missing) and are loaded only
inside the guest; their hashes are part of the run's id.

A set's run clears only with the evidence it states: ``--boots N`` (given once per
run, recorded in ``run.txt`` with a stress set's rounds) requires boots 1..N all
present and passing, and each stress boot to report those rounds. The status needs the
guest's module files on disk, since their hashes are part of the run's identity: with
them cleaned away, a run reads as unconfirmed. A run with no
stated count never clears. A run with a new id first moves the set's earlier
records, by the run each names, into ``<set>/<run>/``. Within a run, a boot number
that already has a record is refused, unless that complete record shows the host
killed the boot, which is then kept aside.

Writes ``<runs>/<guest>/<set>/boot-NN.log`` (the serial log between the harness's
own lines) and ``boot-NN.json`` (the :func:`evaluate.classify` verdict). On a
stop it first samples the monitor, waits for heartbeats and lists the tasks
(sysrq where the kernel has it), and for the first three stops per guest keeps
the guest's memory image. ``<runs>`` is ``$OTTO_KMODCOV_ATTRIBUTION_DIR`` or
``~/build/kmodcov-attribution``.

Sets: (a) no module, (b) a trivial module, (c) the library, (d) the library and
both consumers, (s) stress of (d); a kernel-gcov twin runs (a), (b) and (k), the
demo built for the kernel's own gcov under stress.
"""

import argparse
import contextlib
import dataclasses
import gzip
import hashlib
import itertools
import json
import lzma
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from scripts.kmodcov_attribution import evaluate
from tests._fixtures.kmodcov_guests import (
    GUEST_NIC,
    asset,
    kernel_cmdline,
    kernel_entry,
    load_guest_recipe,
    machine_options,
    published_guests,
    qemu_binary,
    word_of,
)

HERE = Path(__file__).resolve().parent
GUEST_SCRIPT = HERE / "guest_script.sh"
HELLO_SRC = HERE / "hello"

STRESS_ROUNDS_MAX = 150
"""At most this many stress rounds per boot, so lockdep stays active for the whole boot
instead of switching itself off when its tables fill."""

MODULES: "dict[str, list[str]]" = {
    "a": [],
    "b": ["hello.ko"],
    "c": ["otto_kmodcov.ko"],
    "d": ["otto_kmodcov.ko", "otto_kmod_demo.ko", "otto_kmod_demo2.ko"],
    "s": ["otto_kmodcov.ko", "otto_kmod_demo.ko", "otto_kmod_demo2.ko"],
    "k": ["otto_kmod_demo.ko"],
}
"""The modules each set injects, by file name under the guest's ``mods`` directory."""

BASE_SETS = ["a", "b", "c", "d", "s"]
TWIN_SETS = ["a", "b", "k"]

STOP_TMO_S = {"s": 3600, "k": 3600}
DEFAULT_TMO_S = 180
DUMP_STOPS_PER_GUEST = 3
END_GRACE_S = 15
"""Seconds the harness keeps reading after the end marker, for the halt lines."""
HALT_QUIET_S = 60
"""A guest that halted without the end marker and printed nothing for this long is a stop."""


def runs_dir() -> Path:
    """Where every guest's runs, modules and memory images are kept."""
    return check_evidence_path(
        Path(
            os.environ.get("OTTO_KMODCOV_ATTRIBUTION_DIR")
            or Path.home() / "build" / "kmodcov-attribution"
        )
    )


def _entry(gid: str) -> dict:
    return kernel_entry(load_guest_recipe(), gid)


def is_twin(gid: str) -> bool:
    """Whether *gid* is a kernel-gcov twin."""
    return _entry(gid).get("variant") == "gcov"


def sets_for(gid: str) -> "list[str]":
    """Return the sets a guest runs: the four and stress for a base guest, three for a twin."""
    return list(TWIN_SETS if is_twin(gid) else BASE_SETS)


def check_set(gid: str, st: str) -> None:
    """Refuse a set the guest does not run, naming the ones it does."""
    if st not in sets_for(gid):
        kind = "kernel-gcov twin" if is_twin(gid) else "base guest"
        raise ValueError(f"{gid} is a {kind}; its sets are {', '.join(sets_for(gid))}, not {st!r}")


def check_rounds(rounds: int) -> None:
    """Refuse a stress boot of more than :data:`STRESS_ROUNDS_MAX` rounds."""
    if not 1 <= rounds <= STRESS_ROUNDS_MAX:
        raise ValueError(
            f"stress runs 1 to at most {STRESS_ROUNDS_MAX} rounds per boot, not {rounds}"
        )


def memory_mb(gid: str) -> int:
    """Return the guest's ``-m``, from its recipe entry through :func:`machine_options`."""
    options = machine_options(_entry(gid))
    return int(options[options.index("-m") + 1])


def dump_size(gid: str) -> int:
    """Return the memory image size in bytes: all of the guest's memory."""
    return memory_mb(gid) << 20


def boot_argv(gid: str, *, mem_dump: bool) -> "list[str]":
    """Return the QEMU command line one attribution boot of *gid* runs.

    QEMU runs in the boot's directory: the serial log, monitor socket and injected
    initramfs are named relative to it. The guest's RAM is ordinary memory. Every
    boot has the human monitor on ``monitor.sock``, which is all a memory dump
    needs (:func:`pmemsave_command`, sent only at a stop), so *mem_dump* (whether a
    stop's raw image is kept) adds no option. The emulator is the one on ``PATH``,
    or under ``$OTTO_KMODCOV_QEMU_PREFIX``'s
    ``bin`` with its firmware from ``share/qemu``.
    """
    entry = _entry(gid)
    prefix = os.environ.get("OTTO_KMODCOV_QEMU_PREFIX")
    emulator = qemu_binary(gid)
    argv = [f"{prefix}/bin/{emulator}", "-L", f"{prefix}/share/qemu"] if prefix else [emulator]
    del mem_dump  # the monitor every boot has is what a dump needs
    argv += machine_options(entry)
    argv += [
        "-display",
        "none",
        "-serial",
        "file:serial.log",
        "-monitor",
        "unix:monitor.sock,server,nowait",
        "-netdev",
        "user,id=n0",
        "-device",
        f"{GUEST_NIC},netdev=n0",
        "-kernel",
        str(asset(f"{gid}.bzImage")),
        "-initrd",
        "initramfs-run.cpio.gz",
        "-append",
        kernel_cmdline(gid, entry),
    ]
    return argv


def pmemsave_command(gid: str, path: Path) -> str:
    """Return the monitor command that saves all of *gid*'s memory, from 0, to *path*.

    The path is made absolute (QEMU runs in the boot's directory) and refused if it
    holds a quote or a newline.
    """
    return f'pmemsave 0 {dump_size(gid):#x} "{check_evidence_path(path)}"'


def system_map(gid: str) -> str:
    """Return the ``System.map`` in *gid*'s verified published build tree."""
    with tarfile.open(asset(f"{gid}-buildtree.tar.xz")) as tree:
        for member in tree:
            if member.name.endswith("/System.map") or member.name == "System.map":
                handle = tree.extractfile(member)
                if handle is not None:
                    return handle.read().decode("latin1")
    raise KeyError(f"{gid}-buildtree.tar.xz holds no System.map")


# ---- the injected initramfs -------------------------------------------------


def newc(entries: "list[tuple[str, int, bytes]]") -> bytes:
    """Return a newc cpio archive of (name, mode, data) entries and its trailer."""
    out = bytearray()
    ino = 1000

    def header(name: str, mode: int, data: bytes) -> bytes:
        nonlocal ino
        ino += 1
        n = name.encode() + b"\0"
        fields = (ino, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(n), 0)
        b = ("070701" + "".join(f"{v:08X}" for v in fields)).encode() + n
        b += b"\0" * (-len(b) % 4) + data
        return b + b"\0" * (-len(b) % 4)

    for name, mode, data in entries:
        out += header(name, mode, data)
    out += header("TRAILER!!!", 0, b"")
    return bytes(out)


def read_newc(data: bytes, name: str) -> "bytes | None":
    """Return the last *name* in decompressed newc archives laid end to end, or None."""
    found = None
    pos = 0
    while pos + 110 <= len(data):
        if data[pos : pos + 6] != b"070701":
            # Zero padding between concatenated archives.
            pos += 4
            continue
        size = int(data[pos + 54 : pos + 62], 16)
        namesize = int(data[pos + 94 : pos + 102], 16)
        start = pos + 110
        entry = data[start : start + namesize - 1].decode()
        body = start + namesize + (-(start + namesize) % 4)
        if entry == name:
            found = data[body : body + size]
        pos = body + size + (-(body + size) % 4)
    return found


def with_attrib_line(inittab: bytes) -> bytes:
    """Return the published inittab with one line that runs the attribution script once."""
    if b"ttyS0::respawn" not in inittab:
        raise ValueError("the published inittab has no ttyS0::respawn line; not a kmodcov guest's")
    return inittab + b"::once:/bin/busybox sh /etc/attrib.sh\n"


def guest_script(st: str, rounds: int) -> str:
    """Return the guest script of set *st* (``guest_script.sh``)."""
    return subprocess.run(  # noqa: S603 -- the checkout's own script, no shell
        ["sh", str(GUEST_SCRIPT), st, str(rounds)],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def make_initrd(gid: str, st: str, rounds: int, mods: Path, dest: Path) -> None:
    """Write the published initramfs with the set's script and modules appended to *dest*."""
    require_mods(gid, st, mods)
    published = asset(f"initramfs-{word_of(gid)}.cpio.gz").read_bytes()
    inittab = read_newc(gzip.decompress(published), "etc/inittab")
    if inittab is None:
        raise ValueError(f"initramfs-{word_of(gid)}.cpio.gz has no etc/inittab")
    script = guest_script(st, rounds)
    entries = [
        ("etc/inittab", 0o100644, with_attrib_line(inittab)),
        ("etc/attrib.sh", 0o100755, script.encode()),
    ]
    entries += [("lib/modules/" + m, 0o100644, (mods / m).read_bytes()) for m in MODULES[st]]
    dest.write_bytes(published + gzip.compress(newc(entries), mtime=0))
    (dest.parent / "attrib.sh").write_text(script)


# ---- modules ----------------------------------------------------------------


def missing_mods(st: str, mods: Path) -> "list[str]":
    """Return the module files set *st* injects that *mods* does not hold."""
    return [m for m in MODULES[st] if not (mods / m).is_file()]


def require_mods(gid: str, st: str, mods: Path) -> None:
    """Refuse a set whose modules *mods* lacks, naming them and how to build them."""
    absent = missing_mods(st, mods)
    if absent:
        raise FileNotFoundError(
            f"{mods} lacks {', '.join(absent)}: build {gid}'s modules first "
            f"(attrib builds them when they are missing; by hand: "
            f'python3 -c "from scripts.kmodcov_attribution.attrib import build_mods; '
            f"build_mods('{gid}')\")"
        )


def mods_dir(gid: str) -> Path:
    """Where :func:`build_mods` leaves *gid*'s modules."""
    return runs_dir() / "mods" / gid


def build_mods(gid: str) -> Path:
    """Build *gid*'s modules through the conformance cells' build and copy them out.

    A base guest gets its gcc cell's library, demo and demo2 (:func:`build_cell`);
    a twin gets the demo for the kernel's own gcov (:func:`build_kernel_gcov_demo`).
    Both get the trivial module, built by kbuild in the same build column. The
    in-place trees are put back as found. Runs docker; never called by a test.
    """
    # Imported here: the cell build pulls docker-facing helpers no other path needs.
    from tests.e2e.cov import _kmodcov_cells as cells

    out = mods_dir(gid)
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix=f"attrib-{gid}-") as tmp:
        scratch = Path(tmp)
        with cells.trees_kept_as_found(list(cells.IN_PLACE_TREES), scratch / "backup"):
            if is_twin(gid):
                cells.build_kernel_gcov_demo(gid)
                shutil.copy(cells.DEMO_SRC / "otto_kmod_demo.ko", out)
            else:
                built = cells.build_cell(cells.cell(f"{gid}/gcc"), scratch / "cell")
                for ko in (built.lib_ko, built.demo_ko, built.demo2_ko):
                    shutil.copy(ko, out)
                for directory in built.objects.values():
                    for notes in directory.glob("*.gcno"):
                        shutil.copy(notes, out)
        hello = scratch / "hello"
        shutil.copytree(HELLO_SRC, hello)
        cells.build_module_in_column(gid, hello)
        shutil.copy(hello / "hello.ko", out)
    return out


# ---- one boot ---------------------------------------------------------------


class Monitor:
    """The QEMU human monitor on a unix socket."""

    def __init__(self, path: Path) -> None:
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.connect(str(path))
        self.sock.settimeout(3)
        self.read()

    def read(self) -> str:
        """Return what the monitor printed up to its next prompt, or until it is quiet."""
        buf = b""
        with contextlib.suppress(socket.timeout):
            while True:
                d = self.sock.recv(65536)
                if not d:
                    break
                buf += d
                if buf.endswith(b"(qemu) "):
                    break
        return buf.decode("latin1")

    def cmd_until_prompt(self, command: str, ceiling_s: float) -> str:
        """Send a synchronous command and wait for the prompt that follows it, up to *ceiling_s*.

        Whatever the monitor printed before the command (a late prompt after a
        command whose read ended on quiet) is drained first, so it cannot end the
        wait early. A command still running at the ceiling is an OSError
        (``TimeoutError``).
        """
        self._drain()
        self.sock.sendall(command.encode() + b"\n")
        deadline = time.monotonic() + ceiling_s
        buf = b""
        while not buf.endswith(b"(qemu) "):
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"no monitor prompt {ceiling_s:.0f} s after {command!r}")
            self.sock.settimeout(left)
            d = self.sock.recv(65536)
            if not d:
                raise ConnectionError(f"the monitor closed during {command!r}")
            buf += d
        self.sock.settimeout(3)
        return f"### {command}\n" + buf.decode("latin1")

    def _drain(self) -> None:
        """Discard what the monitor has already sent, without waiting for more."""
        self.sock.setblocking(False)
        try:
            while self.sock.recv(65536):
                pass
        except BlockingIOError:
            pass
        finally:
            self.sock.settimeout(3)

    def cmd(self, command: str, wait: float = 0.3) -> str:
        """Send one command and return its output behind a ``### <command>`` line."""
        self.sock.sendall(command.encode() + b"\n")
        time.sleep(wait)
        return f"### {command}\n" + self.read()

    def close(self) -> None:
        """Close the socket; QEMU keeps running."""
        self.sock.close()


def hoststate(tag: str) -> str:
    """Return one line of this machine's time, load and memory, tagged *tag*."""
    free = subprocess.run(["free", "-m"], capture_output=True, text=True, check=True)  # noqa: S607
    fm = free.stdout.splitlines()
    la = Path("/proc/loadavg").read_text().strip()
    utc = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return (
        f"{tag} utc={utc} loadavg={la} | " + " | ".join(" ".join(x.split()) for x in fm[1:]) + "\n"
    )


def harness_header(gid: str) -> str:
    """Return the checks the guest's recipe requires and its published config's values of them.

    The config is the verified ``<guest>-config`` asset; ``evaluate`` reads these lines.
    """
    checks = list(_entry(gid).get("checks", []))
    config = asset(f"{gid}-config").read_text(errors="replace")
    values = dict(re.findall(r"^CONFIG_(\w+)=(\S+)", config, re.MULTILINE))
    lines = ["HARNESS_CHECKS " + " ".join(checks)]
    lines += [
        f"HARNESS_CONFIG source={gid}-config CONFIG_{c}={values.get(c, 'n')}"
        for c in [*checks, "DEBUG_KMEMLEAK", "MAGIC_SYSRQ"]
    ]
    return "\n".join(lines) + "\n"


def rip_moving(samples: str) -> bool:
    """Whether either CPU's instruction pointer changed across the monitor samples.

    The samples alternate CPU 0 and CPU 1 (``info registers`` after ``cpu N``).
    """
    rips = re.findall(r"\b[RE]IP=([0-9a-f]+)", samples)
    return len(set(rips[0::2])) > 1 or len(set(rips[1::2])) > 1


HB_INTERVALS = 3
"""A stopped guest's heartbeats are waited for over this many beat intervals at its
observed rate, so that two whole beats can arrive."""
HB_WAIT_MIN_S = 2.0
HB_WAIT_CAP_S = 120.0
"""The wait for a stopped guest's heartbeats is at least and at most these host seconds."""
HB_WAIT_UNKNOWN_S = 60.0
"""The wait when the boot's log gives no beat rate (fewer than two beats before the stop)."""
HB_POLL_S = 0.5
ALIVE_BEATS = 2
"""Increasing beats after a stop that show a guest alive; also the fewest a rate needs."""
_HB = re.compile(r"AK_HB (\d+) step=")


def _beat_seqs(text: str) -> "list[int]":
    return [int(n) for n in _HB.findall(text)]


def beat_rate(before: str, host_elapsed_s: float) -> "float | None":
    """Return the beats per host second this boot showed before its stop, or None.

    The guest's clock is not the host's under TCG (far ahead when idle, possibly
    behind under load), so the rate is the heartbeat's own sequence numbers over
    the host time the boot has run. It counts from QEMU's start, before the first
    beat, so it errs low: a longer wait.
    """
    seqs = _beat_seqs(before)
    if len(seqs) < ALIVE_BEATS or host_elapsed_s <= 0 or seqs[-1] <= seqs[0]:
        return None
    return (seqs[-1] - seqs[0]) / host_elapsed_s


def heartbeat_wait_s(rate: "float | None") -> float:
    """Return the host seconds to wait for a stopped guest's heartbeats at *rate*."""
    if rate is None or rate <= 0:
        return HB_WAIT_UNKNOWN_S
    return min(HB_WAIT_CAP_S, max(HB_WAIT_MIN_S, HB_INTERVALS / rate))


@dataclass(frozen=True)
class HeartbeatWatch:
    """The heartbeats a stopped guest printed while the harness waited."""

    seen: "list[int]"
    """Their sequence numbers, in log order."""
    alive: bool
    """At least two, each above the one before, starting above the last beat before the stop."""


def _alive(last_seq: int, seen: "list[int]") -> bool:
    chain = [last_seq, *seen]
    return len(seen) >= ALIVE_BEATS and all(b > a for a, b in itertools.pairwise(chain))


def watch_heartbeats(
    read_after: "Callable[[], str]",
    last_seq: int,
    wait_s: float,
    *,
    clock: "Callable[[], float]" = time.monotonic,
    sleep: "Callable[[float], None]" = time.sleep,
) -> HeartbeatWatch:
    """Wait up to *wait_s* host seconds for a stopped guest to show it is still beating.

    Judged in guest terms, by the heartbeat's own sequence numbers in the log text
    after the stop (*read_after*), never by how many arrive in a fixed host time.
    Returns as soon as the guest is alive.
    """
    start = clock()
    while True:
        seen = _beat_seqs(read_after())
        if _alive(last_seq, seen):
            return HeartbeatWatch(seen, alive=True)
        if clock() - start >= wait_s:
            return HeartbeatWatch(seen, alive=False)
        sleep(HB_POLL_S)


DUMP_MARGIN_BYTES = 256 << 20
"""Free space a memory image must leave on the evidence filesystem beyond its own size."""
PMEMSAVE_BASE_S = 60.0
PMEMSAVE_BYTES_PER_S = 4 << 20
"""The ceiling on waiting for ``pmemsave``: this base plus the image at this (slow) rate."""


@dataclass(frozen=True)
class TaskDump:
    """How a stopped guest's tasks were listed."""

    method: str
    """``sysrq``, ``memory image`` or ``limited``."""
    transcript: str
    """The monitor's output for the commands sent."""
    reason: str = ""
    """Why the dump is limited; empty when it is not."""


def _free_bytes(path: Path) -> int:
    return shutil.disk_usage(path).free


def pmemsave_ceiling_s(gid: str) -> float:
    """Return the longest the harness waits for *gid*'s ``pmemsave`` to answer."""
    return PMEMSAVE_BASE_S + dump_size(gid) / PMEMSAVE_BYTES_PER_S


def take_task_dump(
    gid: str,
    mon: "Monitor",
    sd: Path,
    *,
    keep_image: bool,
    free_bytes: "Callable[[Path], int]" = _free_bytes,
    read_system_map: "Callable[[str], str]" = system_map,
) -> TaskDump:
    """List a stopped guest's tasks.

    Sysrq where the kernel has it. Otherwise, when the evidence filesystem has room
    for the guest's whole memory plus :data:`DUMP_MARGIN_BYTES`, the memory is saved
    to ``<stop dir>/mem.bin`` with ``pmemsave`` (waiting for the monitor's prompt, so
    the image is complete) and decoded with the kernel's task layout and
    ``System.map`` into ``tasks.txt``. The image is deleted afterwards whatever
    happened, unless *keep_image* (the first stops per guest) and it is complete,
    when ``main`` compresses it as the stop's evidence. No layout, no room, or a
    save or decode that fails is ``limited``, with the reason in ``tasks.txt``.
    """
    entry = _entry(gid)
    config = asset(f"{gid}-config").read_text(errors="replace")
    plan = evaluate.task_dump_plan(config, entry["version"], entry["arch"])
    if plan.method == "sysrq":
        return TaskDump("sysrq", mon.cmd("sendkey alt-sysrq-t", 5.0))
    layout = evaluate.TASK_LAYOUTS.get((entry["version"], entry["arch"]))
    reason = "" if layout else f"no task layout for {entry['version']} {entry['arch']}"
    out = ""
    if not layout and not keep_image:
        pass
    elif free_bytes(sd) < dump_size(gid) + DUMP_MARGIN_BYTES:
        reason = "no disk space for the memory image"
    else:
        image = (sd / "mem.bin").resolve()
        complete = False
        try:
            save = pmemsave_command(gid, image)
            out = mon.cmd("stop")
            answer = mon.cmd_until_prompt(save, pmemsave_ceiling_s(gid))
            out += answer
            complete = image.exists() and image.stat().st_size == dump_size(gid)
            if not complete:
                said = monitor_reply(answer, save)
                reason = "the memory image is incomplete" + (f": QEMU said: {said}" if said else "")
            elif layout:
                symbols = read_system_map(gid)
                data = image.read_bytes()
                try:
                    tasks = evaluate.tasks_from_dump(data, symbols, layout)
                except (struct.error, IndexError, ValueError) as exc:
                    # A corrupt or truncated image fails the decode itself: this
                    # boot's limited observation, never the run's end.
                    reason = f"task walk failed: {exc!r}"
                else:
                    (sd / "tasks.txt").write_text(tasks)
                    return TaskDump("memory image", out)
        except (
            evaluate.TaskWalkError,
            KeyError,
            tarfile.TarError,
            lzma.LZMAError,
            MemoryError,
            OSError,
        ) as exc:
            reason = f"task walk failed: {exc!r}"
        finally:
            if not (keep_image and complete):
                image.unlink(missing_ok=True)
    (sd / "tasks.txt").write_text(f"limited: {reason}\n")
    return TaskDump("limited", out, reason)


_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def monitor_reply(answer: str, command: str) -> str:
    """Return what the monitor printed in reply to *command*, without its echo and prompt."""
    text = _ANSI.sub("", answer)
    lines = [ln.strip() for ln in text.replace("\r", "\n").split("\n")]
    return " ".join(
        ln for ln in lines if ln and ln != "(qemu)" and not ln.startswith("### ") and ln != command
    )


def compress_image(
    mem: Path, expected_size: int, *, run: "Callable[..., object]" = subprocess.run
) -> str:
    """Compress a kept memory image with xz; return what happened, never raise.

    A failed xz keeps the uncompressed image if it is complete, else removes it.
    """
    try:
        run(["xz", "-1", "-T1", str(mem)], check=True)
    except (subprocess.CalledProcessError, OSError) as exc:
        if mem.exists() and mem.stat().st_size == expected_size:
            return f"xz failed ({exc!r}); the uncompressed image is kept"
        mem.unlink(missing_ok=True)
        return f"xz failed ({exc!r}); the incomplete image was removed"
    return "compressed"


def record_compression(
    mem: Path, expected_size: int, *, run: "Callable[..., object]" = subprocess.run
) -> str:
    """Compress a kept image and write its note to ``compress.txt``; return a failure or ""."""
    try:
        note = compress_image(mem, expected_size, run=run)
        (mem.parent / "compress.txt").write_text(note + "\n")
    except OSError as exc:
        return f"{mem}: {exc!r}"
    return ""


def harness_digest() -> str:
    """Return a short digest of the harness's own files: a change makes a new run."""
    h = hashlib.sha256()
    hello = sorted(f for f in HELLO_SRC.rglob("*") if f.is_file())
    named = [(Path(f.name), f) for f in [*sorted(HERE.glob("*.py")), GUEST_SCRIPT]]
    named += [(f.relative_to(HELLO_SRC), f) for f in hello]
    for name, f in named:
        h.update(str(name).encode() + b"\0" + f.read_bytes())
    return h.hexdigest()[:12]


def run_id(st: str, rounds: int, mods: Path) -> str:
    """Return the id of a run of set *st*: the harness digest, the modules, a stress set's rounds.

    The modules part hashes the files set *st* injects from *mods*, so boots made with
    other builds of the modules are never counted as this run's.
    """
    require_mods(mods.name, st, mods)
    rid = harness_digest()
    if MODULES[st]:
        h = hashlib.sha256()
        for m in MODULES[st]:
            h.update(m.encode() + b"\0" + (mods / m).read_bytes())
        rid += f"-m{h.hexdigest()[:12]}"
    return rid + (f"-r{rounds}" if st in evaluate.STRESS_SETS else "")


@dataclass(frozen=True)
class RunMarker:
    """A set's ``run.txt``: its current run and the evidence that run requires."""

    run: str
    boots: "int | None" = None
    """Boots 1..N must all be there and pass; None: the campaign stated no requirement."""
    rounds: "int | None" = None
    """For a stress set: the rounds each boot must report."""

    def text(self) -> str:
        """Return the ``run.txt`` line."""
        fields = [self.run]
        if self.boots is not None:
            fields.append(f"boots={self.boots}")
        if self.rounds is not None:
            fields.append(f"rounds={self.rounds}")
        return " ".join(fields) + "\n"


def read_marker(path: Path) -> "RunMarker | None":
    """Read a ``run.txt``; None when there is none."""
    if not path.exists():
        return None
    run, *fields = path.read_text().split()
    values = dict(f.split("=", 1) for f in fields if "=" in f)
    return RunMarker(
        run=run,
        boots=int(values["boots"]) if "boots" in values else None,
        rounds=int(values["rounds"]) if "rounds" in values else None,
    )


def next_marker(
    previous: "RunMarker | None", run: str, st: str, rounds: int, boots: "int | None"
) -> RunMarker:
    """Return the marker a run of set *st* writes: the requirement is frozen when the run starts.

    Continuing the same run keeps its marker; a ``--boots`` that differs from the recorded
    one, or that adds one to a run started without, is refused (a ValueError naming the
    recorded value). A new run takes *boots*, which may be None. A count below 1 is refused.
    """
    if boots is not None and boots < 1:
        raise ValueError(f"--boots {boots}: the boot count must be at least 1")
    if previous is not None and previous.run == run:
        if boots is not None and boots != previous.boots:
            recorded = "none" if previous.boots is None else str(previous.boots)
            raise ValueError(
                f"run {run} was started with boots={recorded}; its requirement cannot change "
                f"(--boots {boots})"
            )
        return previous
    stress_rounds = rounds if st in evaluate.STRESS_SETS else None
    return RunMarker(run=run, boots=boots, rounds=stress_rounds)


def kept_images(gid: str) -> int:
    """Count *gid*'s kept memory images, in every set's current and archived runs alike."""
    guest = runs_dir() / "runs" / gid
    return sum(
        len(list(guest.glob(pattern)))
        for pattern in ("*/boot-*-stop/mem.bin*", "*/*/boot-*-stop/mem.bin*")
    )


def check_evidence_path(path: Path) -> Path:
    """Return *path* made absolute; refuse one a monitor command cannot quote."""
    absolute = path.expanduser().resolve()
    # The monitor reads a backslash inside quotes as an escape, so it would change the path.
    if any(c in str(absolute) for c in '"\n\\'):
        raise ValueError(
            f"the attribution directory {str(absolute)!r} holds a quote, a newline or a "
            "backslash, which the monitor's pmemsave cannot take; choose another "
            "OTTO_KMODCOV_ATTRIBUTION_DIR"
        )
    return absolute


def capture_stop(
    gid: str, sd: Path, log: Path, mark: int, *, mem_dump: bool, host_elapsed_s: float
) -> str:
    """Sample a stopped guest before it is killed; return the ``HARNESS_STOP`` line.

    The line records the heartbeats seen after the stop, whether they show the
    guest alive, and the beat rate and wait (:func:`heartbeat_wait_s`) they were
    judged with.
    """

    def read_after() -> str:
        return log.read_text(errors="replace")[mark:] if log.exists() else ""

    sd.mkdir(exist_ok=True)
    mon = Monitor(sd.parent / "monitor.sock")
    out = []
    try:
        for _ in range(3):
            out.append(mon.cmd("info cpus"))
            for c in (0, 1):
                out.append(mon.cmd(f"cpu {c}"))
                out.append(mon.cmd("info registers", 1.0))
            time.sleep(2)
        moving = rip_moving("".join(out))
        before = log.read_text(errors="replace")[:mark] if log.exists() else ""
        rate = beat_rate(before, host_elapsed_s)
        wait = heartbeat_wait_s(rate)
        beats = watch_heartbeats(read_after, max(_beat_seqs(before), default=0), wait)
        dump = take_task_dump(gid, mon, sd, keep_image=mem_dump)
        method = dump.method
        out.append(dump.transcript)
        (sd / "monitor.txt").write_text("".join(out))
    finally:
        mon.close()
    return (
        f"HARNESS_STOP heartbeats_after_stop={len(beats.seen)} "
        f"rip_moving={'yes' if moving else 'no'} task_dump={method} "
        f"beats_alive={'yes' if beats.alive else 'no'} "
        f"beat_rate_per_s={'unknown' if rate is None else f'{rate:.3f}'} wait_s={wait:.0f}\n"
    )


def _end(p: "subprocess.Popen[bytes]") -> None:
    """Make sure QEMU is gone: terminate, then kill."""
    if p.poll() is None:
        p.terminate()
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()


KILLED_BY_HOST = "killed by host"


def _earlier_class(d: Path, n: int) -> "str | None":
    """Return the class of boot *n*'s existing record in *d*, or None when it has none.

    The log is classified, and a verdict that says otherwise makes the record
    inconsistent. A verdict without its log, or a log without its verdict, is incomplete.
    Only a complete record whose log classifies as a host kill reads as one.
    """
    log = d / f"boot-{n:02d}.log"
    record = log.with_suffix(".json")
    if not log.exists():
        return "incomplete: a verdict without its log" if record.exists() else None
    if not record.exists():
        return "incomplete: a log without its verdict"
    from_log = evaluate.classify(log.read_text(errors="replace")).cls
    try:
        stated = json.loads(record.read_text()).get("cls")
    except ValueError:
        return "incomplete: an unreadable verdict"
    if stated is not None and stated != from_log:
        return f"inconsistent: its verdict says {stated!r}, its log reads {from_log!r}"
    return from_log


_RECORD = re.compile(r"^(boot-\d+(?:\.killed\d+)?)(?:\.log|\.json|-stop)$")


def archive_other_runs(d: Path, run: str) -> None:
    """Move every record in *d* that is not run *run*'s into ``d/<its run>/``; delete nothing.

    A record's run is what its verdict names; a record with no readable verdict goes to
    ``d/unknown-run/``. Moved records stay as evidence and out of the roll-up.
    """
    moves = _archive_plan(d, run)
    for path, target in moves:
        target.parent.mkdir(exist_ok=True)
        path.rename(target)


def _archive_plan(d: Path, run: str) -> "list[tuple[Path, Path]]":
    """Return every (record, destination) :func:`archive_other_runs` would move.

    Every owner is read before anything moves (a verdict moves with its record), and a
    destination already taken is refused here, before any move.
    """
    moves = []
    for path in sorted(d.iterdir()):
        m = _RECORD.match(path.name)
        if m is None:
            continue
        owner = _verdict_run(d / f"{m.group(1)}.json")
        if owner == run:
            continue
        target = d / (owner or "unknown-run") / path.name
        parent = target.parent
        if (parent.exists() or parent.is_symlink()) and not parent.is_dir():
            raise ValueError(f"{parent} exists and is not a directory; nothing is moved")
        if target.exists():
            raise ValueError(f"{target} already exists; {path} is left in place")
        moves.append((path, target))
    return moves


def check_not_archived(d: Path, run: str) -> None:
    """Refuse a run identity this set already archived: an archived run is never resumed."""
    archive = d / run
    if archive.is_dir():
        raise ValueError(
            f"run {run} was archived in {archive}: an identity is never reused; use a fresh "
            "attribution directory (OTTO_KMODCOV_ATTRIBUTION_DIR) or move that archive away by hand"
        )


def _verdict_run(path: Path) -> "str | None":
    """Return the run a verdict file names, or None when it is missing or unreadable."""
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text()).get("run")
    except ValueError:
        return None


def check_boot_numbers(d: Path, numbers: "range", run: "str | None" = None) -> None:
    """Refuse boot numbers whose earlier record is any but a host kill: it is kept as found.

    With *run*, a record of another run is not in the way: :func:`archive_other_runs`
    moves it aside before the boots start.
    """
    for n in numbers:
        if run is not None and _verdict_run(d / f"boot-{n:02d}.json") != run:
            continue
        cls = _earlier_class(d, n)
        if cls is not None and cls != KILLED_BY_HOST:
            raise ValueError(
                f"{d / f'boot-{n:02d}.log'} already records boot {n} ({cls}); it is kept: "
                "choose boot numbers without a record"
            )


def _keep_aside(d: Path, n: int) -> None:
    """Move an earlier, host-killed record of this boot number aside; refuse any other."""
    check_boot_numbers(d, range(n, n + 1))
    log = d / f"boot-{n:02d}.log"
    if not log.exists():
        return
    k = 1
    while (d / f"boot-{n:02d}.killed{k}.log").exists():
        k += 1
    log.rename(d / f"boot-{n:02d}.killed{k}.log")
    j = d / f"boot-{n:02d}.json"
    if j.exists():
        j.rename(d / f"boot-{n:02d}.killed{k}.json")


def boot(
    gid: str, st: str, n: int, d: Path, tmo: int, *, mem_dump: bool, run: str = ""
) -> evaluate.Verdict:
    """Run one boot in *d* (which holds ``initramfs-run.cpio.gz``) and write its log and verdict."""
    _keep_aside(d, n)
    serial = d / "serial.log"
    for stale in (serial, d / "monitor.sock"):
        stale.unlink(missing_ok=True)
    head = hoststate("HOST_BEFORE") + harness_header(gid)
    t0 = time.monotonic()
    p = subprocess.Popen(  # noqa: S603 -- the argv boot_argv built, no shell
        boot_argv(gid, mem_dump=mem_dump),
        cwd=d,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    # Whatever happens from here (an interrupt, a failed capture), QEMU does not outlive the boot.
    try:
        stop_line, exited = _watch(gid, n, d, p, t0, tmo, mem_dump=mem_dump)
    finally:
        _end(p)
    (d / "monitor.sock").unlink(missing_ok=True)
    body = serial.read_bytes() if serial.exists() else b""
    serial.unlink(missing_ok=True)
    foot = (
        stop_line
        + hoststate("HOST_AFTER")
        + f"HARNESS_END boot={n} qemu_rc={p.returncode} exited_by_itself={exited}\n"
    )
    log = d / f"boot-{n:02d}.log"
    log.write_bytes(head.encode() + body + b"\n" + foot.encode())
    verdict = evaluate.classify(log.read_text(errors="replace"), expected_set=st)
    record = {
        "guest": gid,
        "set": st,
        "boot": n,
        "run": run,
        "seconds": round(time.monotonic() - t0, 1),
    }
    record.update(dataclasses.asdict(verdict))
    (d / f"boot-{n:02d}.json").write_text(json.dumps(record, indent=1))
    return verdict


def _watch(
    gid: str, n: int, d: Path, p: "subprocess.Popen[bytes]", t0: float, tmo: int, *, mem_dump: bool
) -> "tuple[str, bool]":
    """Follow one boot's serial log to its end or stop; answer (stop line, exited by itself)."""
    serial = d / "serial.log"
    end_at = halt_at = None
    while time.monotonic() - t0 < tmo and p.poll() is None:
        txt = serial.read_text(errors="replace") if serial.exists() else ""
        now = time.monotonic()
        if halt_at is None and ("System halted" in txt or "Power down" in txt):
            halt_at = now
        if end_at is None and "AT_END_MARK" in txt:
            end_at = now
        if end_at and now - end_at > END_GRACE_S:
            break
        if halt_at and end_at is None and now - halt_at > HALT_QUIET_S:
            break  # halted and nothing more for a minute
        time.sleep(0.25)
    txt = serial.read_text(errors="replace") if serial.exists() else ""
    stop_line = ""
    if "AT_END_MARK" not in txt and p.poll() is None:
        sd = d / f"boot-{n:02d}-stop"
        try:
            stop_line = capture_stop(
                gid, sd, serial, len(txt), mem_dump=mem_dump, host_elapsed_s=time.monotonic() - t0
            )
        except OSError as exc:
            # No task dump was had: the stop's investigation is limited.
            stop_line = (
                f"HARNESS_CAPTURE_ERROR {exc!r}\n"
                "HARNESS_STOP heartbeats_after_stop=unknown rip_moving=unknown task_dump=limited\n"
            )
    return stop_line, p.poll() is not None


_BOOT_LOG = re.compile(r"^boot-(\d+)\.log$")


def _boot_logs(d: Path) -> "dict[int, Path]":
    """Every boot log in *d* by its number, of any number of digits; kept-aside ones excluded."""
    found = {}
    for log in d.glob("boot-*.log"):
        m = _BOOT_LOG.match(log.name)
        if m:
            found[int(m.group(1))] = log
    return dict(sorted(found.items()))


def _current_logs(gid: str) -> "tuple[list[Path], list[str]]":
    """Return the boot logs of each set's current run of *gid*, and why any set falls short.

    A set's ``run.txt`` names its current run and its requirement (written by
    :func:`main`); a boot counts when its record names that run and the run is this
    harness's. Every set the harness defines for the guest needs one, with a stated
    boot count whose numbers 1..N are all there: a set without ``run.txt``, with a run
    from another harness, without a stated requirement, or with boots missing is named
    with the reason. Older logs stay on disk as evidence but are not counted.
    """
    logs: "list[Path]" = []
    skipped: "list[str]" = []
    digest = harness_digest()
    for st in sets_for(gid):
        d = runs_dir() / "runs" / gid / st
        marker = read_marker(d / "run.txt")
        if marker is None:
            skipped.append(f"set {st}: no current run (no run.txt)")
            continue
        current = marker.run
        if current.split("-", 1)[0] != digest:
            skipped.append(f"set {st}: its run {current} is from another harness, not {digest}")
            continue
        mods = mods_dir(gid)
        if missing_mods(st, mods):
            skipped.append(f"set {st}: its modules are missing, so run {current} is unconfirmed")
            continue
        rounds = marker.rounds if marker.rounds is not None else -1
        expected = run_id(st, rounds, mods)
        if current != expected:
            skipped.append(
                f"set {st}: its run {current} is not this harness's, modules' and rounds' "
                f"run {expected}"
            )
            continue
        found = {
            n: log
            for n, log in _boot_logs(d).items()
            if log.with_suffix(".json").exists()
            and json.loads(log.with_suffix(".json").read_text()).get("run") == current
        }
        if not found:
            skipped.append(f"set {st}: no boots in its current run {current}")
        elif marker.boots is None:
            skipped.append(
                f"set {st}: no requirement stated for run {current} (start it with --boots N)"
            )
        else:
            absent = [n for n in range(1, marker.boots + 1) if n not in found]
            if absent:
                skipped.append(
                    f"set {st}: boots missing from 1-{marker.boots}: "
                    + ", ".join(str(n) for n in absent)
                )
        logs += found.values()
    return logs, skipped


def guest_status(gid: str) -> evaluate.GuestClearance:
    """Return *gid*'s clearance: every set's current run must be complete and clear it."""
    logs, skipped = _current_logs(gid)
    if not logs:
        return evaluate.GuestClearance(cleared=False, blocked_by=skipped or ["no boots"])
    verdicts = [
        evaluate.classify(x.read_text(errors="replace"), expected_set=x.parent.name) for x in logs
    ]
    short: "list[str]" = []
    for log, v in zip(logs, verdicts, strict=True):
        st = log.parent.name
        if v.set != st:
            short.append(f"{st}/{log.name}: its start line names set {v.set}, not {st}")
            continue
        marker = read_marker(log.parent / "run.txt")
        rounds = marker.rounds if marker is not None else None
        if st in evaluate.STRESS_SETS and (rounds is None or v.stress_rounds != rounds):
            short.append(
                f"{log.parent.name}/{log.name}: reported {v.stress_rounds} stress rounds, "
                f"the run requires {'an unstated number' if rounds is None else rounds}"
            )
    rollup = evaluate.guest_rollup(verdicts)
    blocked = skipped + short + rollup.blocked_by
    return evaluate.GuestClearance(cleared=not blocked, blocked_by=blocked)


def main(argv: "list[str] | None" = None) -> int:
    """Run boots <from>..<to> of one guest and set, then print and append a summary line."""
    ap = argparse.ArgumentParser(description="Attribution boots of one kmodcov guest.")
    ap.add_argument("guest")
    ap.add_argument("set")
    ap.add_argument("frm", type=int)
    ap.add_argument("to", type=int)
    ap.add_argument("--tmo", type=int)
    ap.add_argument("--rounds", type=int, default=STRESS_ROUNDS_MAX)
    ap.add_argument(
        "--boots",
        type=int,
        help="the boot count (1..N) this set's run needs to clear; stated once per run",
    )
    a = ap.parse_args(argv)
    try:
        runs_dir()
    except ValueError as exc:
        ap.error(str(exc))
    if a.guest not in published_guests():
        ap.error(f"{a.guest} is not a published guest ({', '.join(published_guests())})")
    check_set(a.guest, a.set)
    check_rounds(a.rounds)
    tmo = a.tmo or STOP_TMO_S.get(a.set, DEFAULT_TMO_S)
    d = runs_dir() / "runs" / a.guest / a.set
    d.mkdir(parents=True, exist_ok=True)
    mods = mods_dir(a.guest)
    if missing_mods(a.set, mods):
        build_mods(a.guest)
    run = run_id(a.set, a.rounds, mods)
    try:
        # Every refusal is decided here, before anything moves or is written.
        check_not_archived(d, run)
        marker = next_marker(read_marker(d / "run.txt"), run, a.set, a.rounds, a.boots)
        check_boot_numbers(d, range(a.frm, a.to + 1), run=run)
        _archive_plan(d, run)
    except ValueError as exc:
        ap.error(str(exc))
    make_initrd(a.guest, a.set, a.rounds, mods, d / "initramfs-run.cpio.gz")
    archive_other_runs(d, run)
    (d / "run.txt").write_text(marker.text())
    dumps = kept_images(a.guest)
    stops = fails = 0
    unrecorded = 0
    for n in range(a.frm, a.to + 1):
        v = boot(a.guest, a.set, n, d, tmo, mem_dump=dumps < DUMP_STOPS_PER_GUEST, run=run)
        if v.stop:
            stops += 1
        if not v.passed:
            fails += 1
        # A kept image is compressed here, between boots, before the next one starts:
        # no boot's timed rules run beside xz, and the next pmemsave's free-space
        # check sees the finished file.
        for mem in d.glob(f"boot-{n:02d}-stop/mem.bin"):
            dumps += 1
            failure = record_compression(mem, dump_size(a.guest))
            if failure:
                unrecorded += 1
                print(f"HARNESS_COMPRESS_FAILED {failure}", flush=True)
        print(json.dumps({"boot": n, **dataclasses.asdict(v)}), flush=True)
    (d / "initramfs-run.cpio.gz").unlink()
    count = a.to - a.frm + 1
    line = (
        f"{a.guest} set {a.set} boots {a.frm}-{a.to}: stops {stops} / {count}; not passing {fails}"
        + (f"; compression not recorded {unrecorded}" if unrecorded else "")
    )
    print(line)
    with (d / "summary.txt").open("a") as fh:
        fh.write(line + "\n")
    status = guest_status(a.guest)
    print(f"{a.guest}: {'cleared' if status.cleared else 'not cleared'}")
    for why in status.blocked_by:
        print(f"   {why}")
    # A kept image whose compression could not be recorded fails the run.
    return 1 if unrecorded else 0


if __name__ == "__main__":
    sys.exit(main())
