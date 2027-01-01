"""Run the guest scripts of scripts/bed/guests/ in a scratch root, with the system commands stubbed.

The provision harness's ``Bed`` gives the scratch root and the stubs that change a machine;
``GuestScriptBed`` adds what every guest script also calls (``systemctl`` with its running units,
``chown``, ``install``), a scratch checkout holding the real script and libraries to run from, and
the ways to run it: a run can be cut off, as by a power loss (``kill_on`` names a command line,
and the stub for that command kills the script process, SIGKILL, so no trap runs, instead of
running it), cut off once a command has done its work (``kill_after``), or have one command fail
(``fail_on``). ``GuestBed`` is the BusyBox guests': it adds the kernel, dropbear and apt stubs,
and a stand-in for the image builder that is the real builder with the BusyBox download replaced
by bytes: the guest table, the pin and every image it writes are the real builder's. A mode of the
stand-in damages one of its outputs, to show what the script does with it.
"""

import bz2
import hashlib
import io
import json
import re
import shlex
import shutil
import subprocess
import tarfile
from pathlib import Path

from scripts.bed.guest_files import MANIFEST_FILE, render_manifest
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.scripts._bed_provision_harness import Bed, Run

REAL_BUILDER = CHECKOUT_ROOT / "scripts" / "build_busybox_guest_images.py"
LIBRARIES = (
    "scripts/bed/provision/_lib.sh",
    "scripts/bed/guests/_lib.sh",
    "scripts/bed/guests/_seed.sh",
    "scripts/bed/guests/_kvm.sh",
)
"""What every guest script sources."""
HOSTS_FILE = "scripts/bed/hosts.json"
"""What every guest script reads first, to know whether this machine is a bed host."""
BED_DIR = "home/vagrant/busybox-bed"

_STAND_IN_BUILDER = """
import dataclasses
import importlib.util
import os
import sys
from pathlib import Path

spec = importlib.util.spec_from_file_location("real_builder", {real!r})
builder = importlib.util.module_from_spec(spec)
sys.modules["real_builder"] = builder
spec.loader.exec_module(builder)

mode = os.environ.get("FAKE_BUILDER_MODE", "")
salted = os.environ.get("FAKE_SALT_VERSION", "")
bytes_dir = Path(os.environ["STUB_STATE"]) / "busybox"
bytes_dir.mkdir(exist_ok=True)


def fake_busybox_binary(release):
    artifact = bytes_dir / f"busybox-{{release.version}}"
    salt = "salt" if release.version == salted else ""
    artifact.write_bytes(f"fake-{{release.version}}-{{salt}}".encode())
    return artifact




def fake_seeded_binary(seed, release):
    if not (seed / release.filename).is_file():
        missing = seed / release.filename
        raise builder.BusyBoxUnavailableError(f"{{missing}} is missing from the guest-files dir")
    return fake_busybox_binary(release)


builder.busybox_binary = fake_busybox_binary
builder.seeded_binary = fake_seeded_binary
if os.environ.get("FAKE_TAP_SUFFIX"):
    first = builder.GUEST_TABLE[0]
    tap = first.tap + os.environ["FAKE_TAP_SUFFIX"]
    builder.GUEST_TABLE[0] = dataclasses.replace(first, tap=tap)
if os.environ.get("FAKE_PIN_SHA256"):
    builder.DROPBEAR_PIN = dataclasses.replace(
        builder.DROPBEAR_PIN, sha256=os.environ["FAKE_PIN_SHA256"]
    )

args = sys.argv[1:]
if args == ["--dropbear-pin"] and mode == "no-pin":
    sys.exit(0)
if args == ["--dropbear-pin"] and mode == "short-pin":
    print(builder.DROPBEAR_PIN.version)
    sys.exit(0)
if args == ["--dropbear-pin"] and mode == "bad-checksum":
    print(f"{{builder.DROPBEAR_PIN.version}}\\tnot-a-checksum\\t{{builder.DROPBEAR_PIN.url}}")
    sys.exit(0)
if args[:1] == ["--table"] and mode == "empty-table":
    sys.exit(0)
if args[:1] == ["--table"] and mode == "short-row":
    print("\\n".join(row.rsplit("\\t", 1)[0] for row in builder.table_rows()))
    sys.exit(0)
sys.exit(builder.main())
"""

SHARED_STUBS = {
    "uname": """
case "$1" in
-n) echo "${STUB_HOSTNAME-test1}" ;;
-m) echo "${STUB_MACHINE:-x86_64}" ;;
*) command -p uname "$@" ;;
esac
""",
    "systemctl": """
echo "systemctl $*" >> "$STUB_STATE/log"
UNITS="$BED_SYSROOT/etc/systemd/system"
required_in() { # FILE: the units it requires, one a line, as systemd reads it
    sed '/^[[:space:]]*[#;]/d' "$1" | sed -e ':a' -e '/\\\\$/{N;s/\\\\\\n/ /;ba' -e '}' |
        sed -n 's/^[[:space:]]*Requires[[:space:]]*=//p' | tr -s '[:space:]' '\\n' | grep .
}
requires_of() {
    for f in "$UNITS/$1" "$UNITS/$1.d"/*.conf; do
        [ -f "$f" ] && required_in "$f"
    done
}
dependents_of() {
    for f in "$UNITS"/*.service "$UNITS"/*.service.d/*.conf; do
        [ -f "$f" ] || continue
        if required_in "$f" | grep -qxF "$1"; then
            case "${f%/*}" in
            *.d) basename "${f%/*}" .d ;;
            *) basename "$f" ;;
            esac
        fi
    done
}
case "$STUB_KILL_ON" in
"") ;;
*) [ "systemctl $*" != "$STUB_KILL_ON" ] || { kill -9 $PPID; exit 137; } ;;
esac
if [ "systemctl $*" = "$STUB_FAIL_ON" ]; then
    [ "$1" = stop ] || rm -f "$STUB_STATE/active/$2"
    exit 1
fi
case "$1" in
show)
    [ -z "$STUB_SHOW_FAILS" ] || exit 1
    if [ -n "${STUB_SHOW_STATE+x}" ]; then
        echo "$STUB_SHOW_STATE"
        exit 0
    fi
    for unit in "$@"; do :; done
    if [ -e "$STUB_STATE/active/$unit" ]; then echo active; else echo inactive; fi
    exit 0
    ;;
is-enabled)
    shift
    quiet=
    if [ "$1" = --quiet ]; then quiet=1; shift; fi
    [ -z "$STUB_ENABLED_FAILS" ] || exit 1
    if [ -e "$STUB_STATE/enabled/$1" ]; then
        [ -n "$quiet" ] || echo enabled
        exit 0
    fi
    [ -n "$quiet" ] || echo disabled
    exit 1
    ;;
enable)
    mkdir -p "$STUB_STATE/enabled"
    : > "$STUB_STATE/enabled/$2"
    ;;
disable)
    rm -f "$STUB_STATE/enabled/$2"
    ;;
is-active)
    shift
    [ "$1" = --quiet ] && shift
    [ -e "$STUB_STATE/active/$1" ]
    exit $?
    ;;
start | restart)
    mkdir -p "$STUB_STATE/active"
    if [ -n "$STUB_RESTART_DOWN" ]; then
        rm -f "$STUB_STATE/active/$2"
    else
        : > "$STUB_STATE/active/$2"
        for dep in $(requires_of "$2"); do
            if [ ! -e "$STUB_STATE/active/$dep" ]; then
                : > "$STUB_STATE/active/$dep"
                echo "$dep" >> "$STUB_STATE/started-by-requires"
            fi
        done
    fi
    ;;
stop)
    rm -f "$STUB_STATE/active/$2"
    for dep in $(dependents_of "$2"); do
        rm -f "$STUB_STATE/active/$dep"
    done
    ;;
esac
if [ "systemctl $*" = "$STUB_KILL_AFTER" ]; then
    kill -9 $PPID
    exit 137
fi
exit 0
""",
    "chown": """
echo "chown $*" >> "$STUB_STATE/log"
[ "$STUB_KILL_ON" != "chown $*" ] || { kill -9 $PPID; exit 137; }
exit 0
""",
    "install": """
echo "install $*" >> "$STUB_STATE/log"
if [ "$1" = -d ]; then
    shift
    while [ "$#" -gt 0 ]; do
        case "$1" in
        -o | -g | -m) shift 2 ;;
        *) mkdir -p "$1"; shift ;;
        esac
    done
    exit 0
fi
exec /usr/bin/install "$@"
""",
}
"""The stubs every guest script needs: running units, and the commands that change an owner."""

KVM_STUBS = {
    "sudo": """
echo "sudo $*" >> "$STUB_STATE/log"
[ "$1" = -u ] && shift 2
# The script asks whether the login can open the device: a shell that opens it.
if [ "$1" = sh ] && [ "$2" = -c ]; then
    [ -e "$STUB_STATE/kvm-open" ]
    exit $?
fi
exec "$@"
""",
    "stat": """
if [ "$1 $2" = "-c %g" ]; then
    cat "$STUB_STATE/kvm-gid" 2>/dev/null || echo 993
    exit 0
fi
exec /usr/bin/stat "$@"
""",
    "getent": """
echo "getent $*" >> "$STUB_STATE/log"
[ "$1" = group ] || exit 2
[ -e "$STUB_STATE/group-ids/$2" ] || exit 2
echo "$(cat "$STUB_STATE/group-ids/$2"):x:$2:"
""",
    "groupadd": """
echo "groupadd $*" >> "$STUB_STATE/log"
mkdir -p "$STUB_STATE/group-ids"
echo "$3" > "$STUB_STATE/group-ids/$2"
""",
    "usermod": """
echo "usermod $*" >> "$STUB_STATE/log"
# Joining the group is what lets the login open the device, on a host that needs it.
[ -e "$STUB_STATE/kvm-needs-join" ] && : > "$STUB_STATE/kvm-open"
exit 0
""",
}
"""What a script that asks for /dev/kvm calls (guests/_kvm.sh): ``GuestScriptBed.kvm`` says what
the device is."""

_BUSYBOX_STUBS = {
    **KVM_STUBS,
    "python3": """
echo "python3 $*" >> "$STUB_STATE/log"
exec /usr/bin/python3 "$@"
""",
    "curl": """
echo "curl $*" >> "$STUB_STATE/log"
while [ "$#" -gt 0 ]; do
    [ "$1" = -o ] && out=$2
    shift
done
cp "$STUB_STATE/dropbear.tar.bz2" "$out"
""",
    "dpkg": """
case "$1" in
--print-architecture) cat "$STUB_STATE/arch" ;;
--print-foreign-architectures) cat "$STUB_STATE/foreign" 2>/dev/null || true ;;
--add-architecture)
    echo "dpkg $*" >> "$STUB_STATE/log"
    echo "$2" >> "$STUB_STATE/foreign"
    ;;
esac
""",
    "apt-cache": """
echo "apt-cache $*" >> "$STUB_STATE/log"
echo "linux-image-virtual:amd64"
echo "  Depends: linux-image-6.8.0-51-generic:amd64"
echo "  Depends: linux-modules-6.8.0-51-generic:amd64"
""",
    "apt-get": """
echo "apt-get $*" >> "$STUB_STATE/log"
seen=0
for arg in "$@"; do
    if [ "$seen" = 1 ]; then echo "$arg" >> "$STUB_STATE/installed"; fi
    [ "$arg" = install ] && seen=1
done
if [ "$1" = download ]; then
    shift
    for arg in "$@"; do
        : > "${arg%%:*}_1_amd64.deb"
    done
fi
exit 0
""",
    "dpkg-deb": """
echo "dpkg-deb $*" >> "$STUB_STATE/log"
case "$1" in
--fsys-tarfile) tar -c -C "$STUB_STATE/debs/${2%%_*}" . ;;
-x) mkdir -p "$3/usr/lib/x86_64-linux-gnu" ;;
esac
""",
    "zstd": """
echo "zstd $*" >> "$STUB_STATE/log"
cp "$3" "$5"
""",
    "make": """
echo "make $*" >> "$STUB_STATE/log"
for arg in "$@"; do
    case "$arg" in
    PROGRAMS=dropbearkey)
        printf '#!/bin/sh\\nwhile [ "$#" -gt 0 ]; do\\n' > dropbearkey
        printf '[ "$1" = -f ] && echo "key $2" > "$2"; shift; done\\n' >> dropbearkey
        chmod +x dropbearkey
        ;;
    PROGRAMS=dropbear) echo built-dropbear > dropbear ;;
    esac
done
""",
    "x86_64-linux-gnu-strip": "exit 0\n",
}

KERNEL_DEB = "linux-image-6.8.0-51-generic_1_amd64.deb"
MODULES_DEB = "linux-modules-6.8.0-51-generic_1_amd64.deb"
CRYPT_DEBS = ("libcrypt-dev_1_amd64.deb", "libcrypt1_1_amd64.deb")
"""The debs the stub ``apt-get download`` makes for the BusyBox guests' packages: what a fill
leaves in the guest-files directory."""
TARBALL = "dropbear-2012.55.tar.bz2"
"""The pinned dropbear tarball's name, the last part of the pin's URL."""


def guest_files_dir() -> str:
    """Where a host has the guest-files directory: ``guest_files_dir`` of the real hosts.json."""
    return json.loads((CHECKOUT_ROOT / HOSTS_FILE).read_text())["bed"]["guest_files_dir"]


def seed_directory(
    bed: "GuestScriptBed", files: "dict[str, bytes]", *, sums: "dict[str, str] | None" = None
) -> Path:
    """Make the guest-files directory of *bed*'s host, holding *files* and a manifest of their sums.

    *sums* replaces the manifest's sum of the files it names (a name that is not in *files* is
    listed too): what a manifest that was edited, or a file that was changed, looks like.
    """
    directory = bed.root / guest_files_dir().lstrip("/")
    directory.mkdir(parents=True)
    recorded = {name: hashlib.sha256(body).hexdigest() for name, body in files.items()}
    for name, body in files.items():
        (directory / name).write_bytes(body)
    recorded.update(sums or {})
    (directory / MANIFEST_FILE).write_text(render_manifest(recorded))
    return directory


_UBUNTU_SOURCES = "Types: deb\nURIs: http://archive.ubuntu.com/ubuntu\nComponents: main universe\n"


def restarts(run: Run) -> "list[str]":
    """The units a run restarted, in order."""
    return [call.split()[-1] for call in run.calls if call.startswith("systemctl restart")]


def exec_command(wrapper: str) -> "list[str]":
    """The wrapper's one command as the shell reads it: continuation lines joined."""
    code = "\n".join(
        line for line in wrapper.splitlines() if not line.startswith("#") and line.strip()
    )
    joined = code.replace("\\\n", " ")
    return shlex.split(joined.splitlines()[-1])


def dropbear_tarball() -> bytes:
    """A real .tar.bz2 with a ``configure`` that does nothing: what the stubs build from."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        body = b"#!/bin/sh\nexit 0\n"
        info = tarfile.TarInfo("dropbear-pin/configure")
        info.size, info.mode = len(body), 0o755
        tar.addfile(info, io.BytesIO(body))
    return bz2.compress(raw.getvalue())


class GuestScriptBed(Bed):
    """A bare host with a scratch checkout of one guest script, its libraries and the stubs.

    ``files`` are the other files of the checkout the script reads, copied from the real one.
    ``checkout`` is a scratch checkout another harness made, which the script and libraries are
    then copied into (what it already holds stays as it is).

    The stub ``systemctl`` models ``Requires=`` as read from the unit files and drop-ins the
    script wrote: starting or restarting a unit starts the units it requires when they are down
    (``started_by_requires`` lists them, in order), and stopping one stops the units that require
    it. A restart does not list its dependents as calls. ``uname -m`` is ``machine``
    (``STUB_MACHINE``) and ``uname -n`` names ``STUB_HOSTNAME`` (a bed host, ``test1``,
    unless a run gives another: ``run_guest(..., STUB_HOSTNAME="otto")``);
    every other ``uname`` is the real one. ``systemctl show -p ActiveState --value UNIT`` reads
    the marker (see ``run_guest`` for the switches). A ``fail_on`` of a ``stop`` leaves the unit
    as it was, active; any other failing command leaves its unit down.
    """

    machine = "x86_64"
    """What `uname -m` says (STUB_MACHINE), so no result depends on the machine of the tests."""

    def __init__(
        self,
        root: Path,
        script: str,
        *,
        files: "tuple[str, ...]" = (),
        stubs: "dict[str, str] | None" = None,
        checkout: "Path | None" = None,
    ) -> None:
        super().__init__(root)
        self.script = script
        self.checkout = checkout or root / "checkout"
        for relative in (f"scripts/bed/guests/{script}", *LIBRARIES, HOSTS_FILE, *files):
            self.copy_into_checkout(relative)
        for name, body in {**SHARED_STUBS, **(stubs or {})}.items():
            path = self.stubs / name
            path.write_text("#!/bin/sh\n" + body.lstrip("\n"))
            path.chmod(0o755)

    def copy_into_checkout(self, relative: str) -> None:
        """Copy a file, or a directory with everything under it, of the real checkout."""
        source = CHECKOUT_ROOT / relative
        found = [source]
        if source.is_dir():
            found = [p for p in sorted(source.rglob("*")) if p.is_file()]
        for file in found:
            target = self.checkout / file.relative_to(CHECKOUT_ROOT)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, target)

    @property
    def device(self) -> Path:
        return self.root / "dev" / "kvm"

    def seed(self) -> None:
        """The packages a first run would fetch, already installed."""
        packages = "python3 curl cloud-image-utils qemu-utils qemu-system-x86 qemu-system-arm"
        (self.state / "installed").write_text("\n".join(packages.split()) + "\n")

    def kvm(self, mode: "str | None", *, gid: int = 993, group: "str | None" = None) -> None:
        """What /dev/kvm is: ``None`` absent, ``open`` the login can open it, ``join`` it can once
        it joined the group of the device (numbered *gid*, already named *group* when given),
        ``never`` it cannot, ``busy`` not even root can (a directory stands for that)."""
        self.device.unlink(missing_ok=True)
        for name in ("kvm-open", "kvm-needs-join"):
            (self.state / name).unlink(missing_ok=True)
        (self.state / "kvm-gid").write_text(f"{gid}\n")
        if group is not None:
            (self.state / "group-ids").mkdir(exist_ok=True)
            (self.state / "group-ids" / str(gid)).write_text(group + "\n")
        if mode is None:
            return
        if mode == "busy":
            self.device.mkdir()
            return
        self.device.write_text("")
        if mode == "open":
            (self.state / "kvm-open").write_text("")
        elif mode == "join":
            (self.state / "kvm-needs-join").write_text("")

    def set_active(self, unit: str, active: bool) -> None:
        marker = self.state / "active" / unit
        marker.parent.mkdir(exist_ok=True)
        if active:
            marker.write_text("")
        else:
            marker.unlink(missing_ok=True)

    def _run(
        self,
        argv: "list[str]",
        *,
        kill_on: str,
        kill_after: str,
        fail_on: str,
        env: "dict[str, str]",
    ) -> Run:
        before = len(self._calls())
        base = {
            "PATH": f"{self.stubs}:/usr/bin:/bin",
            "BED_SYSROOT": str(self.root),
            "STUB_STATE": str(self.state),
            "STUB_KILL_ON": kill_on,
            "STUB_KILL_AFTER": kill_after,
            "STUB_FAIL_ON": fail_on,
            "STUB_MACHINE": self.machine,
            "LC_ALL": "C",
            "HOME": str(self.root),
        }
        result = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            check=False,
            env={**base, **env},
            cwd=self.root,
        )
        return Run(result.returncode, result.stderr, self._calls()[before:])

    def started_by_requires(self) -> "list[str]":
        """The units the stub systemctl started because a started unit requires them."""
        found = self.state / "started-by-requires"
        return found.read_text().split() if found.exists() else []

    def run_guest(
        self,
        verb: str,
        *args: str,
        kill_on: str = "",
        kill_after: str = "",
        fail_on: str = "",
        restart_leaves_down: bool = False,
        **env: str,
    ) -> Run:
        """Run ``<script> <verb> [ARGS]``.

        ``kill_on`` is the command line that cuts the run off instead of running; ``kill_after``
        cuts it off once that command has done its work (the stub does it once, then dies: a
        ``stop`` leaves the unit down, a ``restart`` up); ``fail_on`` makes that command fail
        and leaves its unit down (a failing ``stop`` leaves it active); with
        ``restart_leaves_down`` every ``start`` and ``restart`` succeeds and leaves its unit
        down. ``STUB_SHOW_STATE`` makes ``systemctl show`` answer that state (an empty value is
        an empty answer; unset, it reads the unit's marker) and ``STUB_SHOW_FAILS`` makes it fail.
        """
        if restart_leaves_down:
            env["STUB_RESTART_DOWN"] = "1"
        argv = ["bash", str(self.checkout / "scripts/bed/guests" / self.script), verb, *args]
        return self._run(argv, kill_on=kill_on, kill_after=kill_after, fail_on=fail_on, env=env)

    def run_inline(self, inline: str, **env: str) -> Run:
        """Run a Vagrant provisioner's shell as it would run on a VM, with this checkout where
        ``/vagrant`` is: the text is the Vagrantfile's own."""
        shell = re.sub(r"(?<!home)/vagrant/", f"{self.checkout}/", inline)
        # bash replaces itself with the last command of a `-c` text: a stub that kills its parent
        # would then kill the test process. A command after it keeps the shell between the two.
        text = f"{shell}\nexit $?"
        return self._run(["bash", "-c", text], kill_on="", kill_after="", fail_on="", env=env)

    def converge(self, **env: str) -> "tuple[Run, Run]":
        """One full provisioning: install, then start."""
        return self.run_guest("install", **env), self.run_guest("start", **env)

    def calls_matching(self, run: Run, *prefix: str) -> "list[str]":
        return [call for call in run.calls if call.startswith(" ".join(prefix))]


class GuestBed(GuestScriptBed):
    """A bare test1 with busybox.sh's checkout; ``seed()`` makes the downloads exist."""

    def __init__(self, root: Path, *, arch: str = "amd64") -> None:
        super().__init__(root, "busybox.sh", stubs=_BUSYBOX_STUBS)
        self.copy_into_checkout("scripts/bed/guest_copies.py")
        (self.root / "dev").mkdir(exist_ok=True)
        (self.checkout / "scripts" / "build_busybox_guest_images.py").write_text(
            _STAND_IN_BUILDER.format(real=str(REAL_BUILDER))
        )
        (self.state / "arch").write_text(arch + "\n")
        (self.state / "dropbear.tar.bz2").write_bytes(dropbear_tarball())
        for deb in ("linux-image-6.8.0-51-generic", "linux-modules-6.8.0-51-generic"):
            (self.state / "debs" / deb).mkdir(parents=True)
        image = self.state / "debs" / "linux-image-6.8.0-51-generic" / "boot"
        image.mkdir()
        (image / "vmlinuz-6.8.0-51-generic").write_text("kernel")
        modules = self.state / "debs" / "linux-modules-6.8.0-51-generic"
        driver = modules / "lib/modules/6.8.0-51-generic/kernel/drivers/net/ethernet/intel/e1000"
        driver.mkdir(parents=True)
        (driver / "e1000.ko.zst").write_text("module")
        for relative in ("etc/apt/sources.list.d", "usr/share/misc", BED_DIR, "home/vagrant"):
            (self.root / relative).mkdir(parents=True, exist_ok=True)
        (self.root / "etc/apt/sources.list.d/ubuntu.sources").write_text(_UBUNTU_SOURCES)
        for name, body in (
            ("config.sub", "#!/bin/sh\n"),
            ("config.guess", "#!/bin/sh\necho x86_64-pc-linux-gnu\n"),
        ):
            (self.root / "usr/share/misc" / name).write_text(body)
            (self.root / "usr/share/misc" / name).chmod(0o755)

    @property
    def bed(self) -> Path:
        return self.root / BED_DIR

    def seed(self, *, kernel: bool = True, dropbear: bool = True) -> None:
        """The packages, kernel and dropbear a first run would fetch or build, already there."""
        packages = "python3 qemu-system-x86 zstd bzip2 curl build-essential gcc-x86-64-linux-gnu"
        packages += " libc6-dev-amd64-cross autotools-dev"
        (self.state / "installed").write_text("\n".join(packages.split()) + "\n")
        if kernel:
            (self.bed / "vmlinuz").write_text("kernel")
            (self.bed / "e1000.ko").write_text("module")
        if dropbear:
            (self.bed / "dropbear").write_text("dropbear")
            (self.bed / "dropbear").chmod(0o755)
            (self.bed / "dropbear_rsa_host_key").write_text("key")
