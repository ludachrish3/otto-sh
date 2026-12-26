"""One booted kmodcov cell's guest, the verbs its tests speak, and the demo's exact counts.

Shared by the conformance cells (``test_kmodcov_conformance_e2e.py``), the version
controls (``test_kmodcov_versions_e2e.py``) and the debug round trip
(``test_kmodcov_debug_round_trip_e2e.py``). Every result is read over telnet, never the
serial console; counters are read from the ``.gcda`` files fetched off the guest by the
cell's coverage reader.
"""

import shlex
import shutil
import tarfile
from pathlib import Path

from otto.host.factory import create_host_from_dict
from tests._fixtures.kmodcov_kernel_log import (
    TAINT_READ,
    kernel_log_faults,
    taint_file_absent,
    taint_value,
)
from tests._fixtures.kmodcov_loader import insmod_attempts
from tests._fixtures.labdata import element_for, host_data
from tests.e2e.cov._kmod_assertions import DEMO2_TICK_LINE
from tests.e2e.cov._kmodcov_cells import KernelLogWatch, gcda_name, line_counts
from tests.e2e.cov._kmodcov_guests import LAB
from tests.e2e.cov._project5_build import DEMO2_SRC, DEMO_SRC, _line_of

LIB, DEMO, DEMO2 = "otto_kmodcov", "otto_kmod_demo", "otto_kmod_demo2"
REMOTE = "/tmp/kmodcov"
COV = {DEMO: "/var/cov/otto_kmod_demo", DEMO2: "/var/cov/otto_kmod_demo2"}
RO = "/ro"
UNITS = {DEMO: ("demo_main", "demo_parse", "demo_policy"), DEMO2: ("demo2_main",)}

MIX = [
    "limit 3",
    "enqueue 1",
    "enqueue 2",
    "enqueue 3",
    "enqueue 4",
    "enqueue 5",
    "enqueue 6",
    "drain",
]


def _line(unit_file: str, needle: str) -> int:
    src = DEMO2_SRC if unit_file.startswith("demo2") else DEMO_SRC
    return _line_of(src / unit_file, needle)


ENQUEUED = ("demo_policy.c", _line("demo_policy.c", "q->enqueued++;"))
DRAINED = ("demo_policy.c", _line("demo_policy.c", "q->drained += n;"))
ENQUEUE_CALLS = ("demo_main.c", _line("demo_main.c", "err = demo_enqueue(&queue, (int)req.arg);"))
INIT_LINE = ("demo_main.c", _line("demo_main.c", 'pr_info("loaded, queue capacity'))
EXIT_LINE = ("demo_main.c", _line("demo_main.c", 'pr_info("unloaded after'))
TICKS = ("demo2_main.c", DEMO2_TICK_LINE)


class CellSession:
    """One booted cell: what it built, where its results go, and its timings."""

    def __init__(self, cell, build, results: Path, scratch: Path) -> None:
        self.cell = cell
        self.build = build
        self.results = results
        self.scratch = scratch
        self.host_id = f"{cell.guest}-qemu"
        self.timings: "dict[str, float]" = {}
        self.watch = KernelLogWatch()


async def host_for(session: CellSession):
    return create_host_from_dict(
        {**host_data(session.cell.guest), "term": "telnet", "transfer": "nc"},
        lab_name=LAB,
        element=element_for(session.cell.guest),
    )


async def push_on_clean_boot(guest: "Guest", kos: "list[Path]") -> str:
    """Push *kos*, nothing reported since the boot; answer the boot's own log.

    The boot's log is saved and judged as it was read, before the pushes could wrap it
    out of the ring. A marker written then makes such a wrap a failure of the next read.
    """
    session, name = guest.session, guest.session.cell.guest
    boot = await guest.ok("dmesg")
    (session.results / "boot-dmesg.txt").write_text(boot)
    faults = kernel_log_faults(boot)
    assert faults == [], f"{name}'s kernel log after boot: {faults}"
    faults = await Guest(session, guest.host, KernelLogWatch.marker_for("push")).open_window()
    assert faults == [], f"{name}'s kernel log after boot: {faults}"
    await guest.ok(f"mkdir -p {REMOTE}")
    for ko in kos:
        put = await guest.host.put(ko, Path(REMOTE))
        assert put.status.is_ok, f"pushing {ko} to {name}: {put}"
    faults = session.watch.end(await guest.ok("dmesg"))
    assert faults == [], f"{name}'s kernel log while pushing the modules: {faults}"
    return boot


async def prepare(session: CellSession, kos: "list[Path]") -> str:
    """Push *kos*, the kernel's log clean since the boot; answer the guest's release."""
    host = await host_for(session)
    try:
        guest = Guest(session, host, KernelLogWatch.marker_for("prepare"))
        await push_on_clean_boot(guest, kos)
        release = await guest.ok("uname -r")
        assert session.build.vermagic.startswith(release + " "), (session.build.vermagic, release)
        return release
    finally:
        await host.close()


class Guest:
    """The booted guest over telnet, with the few verbs the tests speak."""

    def __init__(self, session: CellSession, host, marker: str) -> None:
        self.session = session
        self.host = host
        self.marker = marker
        self.expected: "tuple[str, ...]" = ()
        """The version diagnostics the test predicts: the only ones its log window allows."""

    async def sh(self, cmd: str, timeout: "float | None" = None) -> "tuple[int, str]":
        """Run *cmd*; *timeout* is for a command that may outlast the host's own limit."""
        res = await self.host.exec(cmd, **({} if timeout is None else {"timeout": timeout}))
        return res.retcode, res.output

    async def ok(self, cmd: str, timeout: "float | None" = None) -> str:
        rc, out = await self.sh(cmd, timeout)
        assert rc == 0, f"{self.session.cell.guest}: `{cmd}` exited {rc}: {out!r}"
        return out

    async def insmod(self, module: str, cov_dir: "str | None" = None) -> "tuple[int, str]":
        ko = {DEMO: "otto_kmod_demo.ko", DEMO2: "otto_kmod_demo2.ko", LIB: "otto_kmodcov.ko"}
        path = f"{REMOTE}/{ko.get(module, module)}"
        param = f" cov_dir={cov_dir}" if cov_dir else ""
        return await self.sh(f"insmod {path}{param}")

    async def load(self, *modules: str, cov_dir: "str | None" = None) -> None:
        for module in modules:
            where = None if module == LIB else (cov_dir or COV[module])
            rc, out = await self.insmod(module, where)
            assert rc == 0, f"insmod {module} on {self.session.cell.guest}: {out!r}"

    async def rmmod(self, module: str) -> "tuple[int, str]":
        return await self.sh(f"rmmod {module}")

    async def write(self, path: str, value: str) -> "tuple[int, str]":
        return await self.sh(f"echo {shlex.quote(value)} > {path}")

    async def cmd(self, module: str, *commands: str) -> None:
        for command in commands:
            rc, out = await self.write(f"/sys/module/{module}/parameters/cmd", command)
            assert rc == 0, f"{module} `{command}` on {self.session.cell.guest}: {out!r}"

    async def dump(self, module: str) -> None:
        rc, out = await self.write(f"/sys/module/{module}/kmodcov/dump", "1")
        assert rc == 0, f"dump of {module} on {self.session.cell.guest}: {out!r}"

    async def ls(self, directory: str) -> "list[str]":
        return (await self.ok(f"ls {directory} | cat")).split()

    async def open_window(self) -> "list[str]":
        """Write this test's marker, then read the log once: the faults before the marker."""
        await self.ok(f"echo {shlex.quote(self.marker)} > /dev/kmsg")
        return self.session.watch.begin(await self.ok("dmesg"), self.marker.split(" ", 1)[1])

    async def dmesg_tail(self) -> str:
        """The kernel log since this test's marker line."""
        return KernelLogWatch.tail(await self.ok("dmesg"), self.marker)

    def gcda_path(self, module: str, unit: str, cov_dir: "str | None" = None) -> str:
        build = self.session.build
        notes = build.objects[module][unit]
        compiled_in = notes.parent if build.built_in is None else build.built_in[module]
        return f"{cov_dir or COV[module]}{compiled_in}/{gcda_name(notes)}"

    async def counts(
        self, module: str, cov_dir: "str | None" = None
    ) -> "dict[str, dict[int, int]]":
        """Each unit of *module*'s line counts, from its ``.gcda`` files fetched off the guest."""
        local = self.session.scratch / "fetched" / module
        if local.exists():
            shutil.rmtree(local)
        local.mkdir(parents=True)
        data = {}
        for unit in UNITS[module]:
            remote = Path(self.gcda_path(module, unit, cov_dir))
            got = await self.host.get(remote, local)
            assert got.status.is_ok, f"fetching {remote.name} of {module}: {got}"
            data[unit] = (local / remote.name).read_bytes()
        counts = line_counts(
            self.session.build.objects[module],
            data,
            self.session.scratch / "gcov" / module,
            self.session.cell.gcov,
            DEMO2_SRC if module == DEMO2 else DEMO_SRC,
        )
        return {f"{unit}.c": lines for unit, lines in counts.items()}

    async def fetch_tree(self, remote: str, local: Path) -> Path:
        """Fetch the directory *remote* into *local* as one archive; answer where it is now.

        One transfer whatever the number of files: a lane keeps hundreds of small ones.
        """
        archive = Path("/tmp/kmodcov-tree.tar")
        parent, name = remote.rsplit("/", 1)
        await self.ok(f"cd {shlex.quote(parent)} && tar -cf {archive} {shlex.quote(name)}")
        local.mkdir(parents=True, exist_ok=True)
        got = await self.host.get(archive, local)
        assert got.status.is_ok, f"fetching {remote} from {self.session.cell.guest}: {got}"
        await self.ok(f"rm -f {archive}")
        with tarfile.open(local / archive.name) as tree:
            tree.extractall(local, filter="data")
        (local / archive.name).unlink()
        return local / name

    async def taint(self) -> "int | None":
        """The kernel's taint; None only where the kernel has no taint file (2.6.16).

        Anywhere else an absent file is a fault of the guest, not a reason to read the log.
        """
        value = taint_value(await self.ok(TAINT_READ))
        if value is None:
            release = await self.ok("uname -r")
            assert taint_file_absent(release), (
                f"{self.session.cell.guest} ({release}) has no /proc/sys/kernel/tainted"
            )
        return value

    async def busybox_version(self) -> str:
        """The version of the guest's BusyBox, from its banner (``BusyBox v1.35.0 ...``)."""
        banner = await self.ok("busybox | head -n 1")
        return banner.split()[1].removeprefix("v")

    async def insmod_attempts(self) -> int:
        """How many times a refused ``insmod`` here asks the kernel (:func:`insmod_attempts`)."""
        release = await self.ok("uname -r")
        return insmod_attempts(await self.busybox_version(), release)

    async def resident(self) -> "set[str]":
        """The modules ``/proc/modules`` lists."""
        listing = await self.ok("cat /proc/modules")
        return {line.split()[0] for line in listing.splitlines() if line.split()}

    async def md5(self, module: str) -> str:
        paths = " ".join(self.gcda_path(module, u) for u in UNITS[module])
        return await self.ok(f"md5sum {paths}")


def hits(counts: "dict[str, dict[int, int]]", where: "tuple[str, int]") -> int:
    name, line = where
    assert line in counts[name], f"{name}:{line} carries no count: {sorted(counts[name])}"
    return counts[name][line]


async def unload_all(sh) -> None:
    """Unload every otto module, then unmount the read-only test's file system; then check.

    Unload first, so an exit dump into a ``cov_dir`` under ``/ro`` lands there, not on
    the root file system once ``/ro`` is gone. Whether each module went is read from
    ``/proc/modules``, never from ``rmmod``'s exit status (BusyBox 1.21.1 exits 0 after a
    refusal); ``rmmod`` of a module that is not loaded fails, harmlessly.
    """
    said = {}
    for module in (DEMO2, DEMO, LIB):
        res = await sh.exec(f"rmmod {module}")
        said[module] = res.output
    await sh.exec(f"umount {RO} 2>/dev/null; true")
    listing = await sh.exec("cat /proc/modules")
    assert listing.retcode == 0, listing.output
    resident = {line.split()[0] for line in listing.output.splitlines() if line.split()}
    left = [m for m in (DEMO2, DEMO, LIB) if m in resident]
    assert left == [], f"would not unload: {left}; rmmod said {said}\n{listing.output}"


async def final_unload(session: CellSession) -> None:
    """After the cell's last test: unload, then read the kernel log since its last marker."""
    host = await host_for(session)
    try:
        await unload_all(host)
        log = await host.exec("dmesg")
        assert log.retcode == 0, log.output
        KernelLogWatch.keep(
            session.results / "final-unload.dmesg", log.output, session.watch.marker
        )
        faults = session.watch.close(log.output)
        assert faults == [], (
            f"{session.cell.guest}'s kernel log while unloading what "
            f"{session.watch.owner_of_last_window} left loaded, at the end of the cell:\n"
            + "\n".join(faults)
        )
    finally:
        await host.close()
