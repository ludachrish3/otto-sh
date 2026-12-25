"""Run scripts/bed/guests/busybox.sh in a scratch root, with the system commands stubbed.

The provision harness's ``Bed`` gives the scratch root and the stubs that change a machine;
this adds what the guest script also calls (``sudo``, ``chown``, ``curl``, the kernel and
dropbear tools) and a scratch checkout to run it from. The checkout holds the real
``busybox.sh`` and ``_lib.sh`` and a stand-in for the image builder that is the real builder
with the BusyBox download replaced by bytes: the guest table, the pin and every image it writes
are the real builder's. A mode of the stand-in damages one of its outputs, to show what the
script does with it.

A run can be cut off, as by a power loss: ``kill_on`` names a command line, and the stub for that
command kills the script process (SIGKILL, so no trap runs) instead of running it.
"""

import bz2
import io
import shutil
import subprocess
import tarfile
from pathlib import Path

from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.scripts._bed_provision_harness import Bed, Run

REAL_BUILDER = CHECKOUT_ROOT / "scripts" / "build_busybox_guest_images.py"
GUEST_DIR = CHECKOUT_ROOT / "scripts" / "bed" / "guests"
LIB = CHECKOUT_ROOT / "scripts" / "bed" / "provision" / "_lib.sh"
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


builder.busybox_binary = fake_busybox_binary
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
if args == ["--table"] and mode == "empty-table":
    sys.exit(0)
if args == ["--table"] and mode == "short-row":
    print("\\n".join(row.rsplit("\\t", 1)[0] for row in builder.table_rows()))
    sys.exit(0)
sys.exit(builder.main())
"""

_STUBS = {
    "systemctl": """
echo "systemctl $*" >> "$STUB_STATE/log"
case "$STUB_KILL_ON" in
"") ;;
*) [ "systemctl $*" = "$STUB_KILL_ON" ] && kill -9 $PPID ;;
esac
if [ "systemctl $*" = "$STUB_FAIL_ON" ]; then
    rm -f "$STUB_STATE/active/$2"
    exit 1
fi
if [ "systemctl $*" = "$STUB_KILL_AFTER" ]; then
    mkdir -p "$STUB_STATE/active"
    : > "$STUB_STATE/active/$2"
    kill -9 $PPID
fi
case "$1" in
is-enabled)
    shift
    [ "$1" = --quiet ] && shift
    [ -e "$STUB_STATE/enabled/$1" ]
    exit $?
    ;;
enable)
    mkdir -p "$STUB_STATE/enabled"
    : > "$STUB_STATE/enabled/$2"
    ;;
is-active)
    shift
    [ "$1" = --quiet ] && shift
    [ -e "$STUB_STATE/active/$1" ]
    exit $?
    ;;
start | restart)
    mkdir -p "$STUB_STATE/active"
    : > "$STUB_STATE/active/$2"
    ;;
esac
exit 0
""",
    "python3": """
echo "python3 $*" >> "$STUB_STATE/log"
exec /usr/bin/python3 "$@"
""",
    "sudo": """
echo "sudo $*" >> "$STUB_STATE/log"
[ "$1" = -u ] && shift 2
exec "$@"
""",
    "chown": """
echo "chown $*" >> "$STUB_STATE/log"
[ "$STUB_KILL_ON" = "chown $*" ] && kill -9 $PPID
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

_UBUNTU_SOURCES = "Types: deb\nURIs: http://archive.ubuntu.com/ubuntu\nComponents: main universe\n"


def dropbear_tarball() -> bytes:
    """A real .tar.bz2 with a ``configure`` that does nothing: what the stubs build from."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        body = b"#!/bin/sh\nexit 0\n"
        info = tarfile.TarInfo("dropbear-pin/configure")
        info.size, info.mode = len(body), 0o755
        tar.addfile(info, io.BytesIO(body))
    return bz2.compress(raw.getvalue())


class GuestBed(Bed):
    """A bare test1 with the guest script's checkout; ``seed()`` makes the downloads exist."""

    def __init__(self, root: Path, *, arch: str = "amd64") -> None:
        super().__init__(root)
        self.checkout = root / "checkout"
        guests = self.checkout / "scripts" / "bed" / "guests"
        provision = self.checkout / "scripts" / "bed" / "provision"
        guests.mkdir(parents=True)
        provision.mkdir(parents=True)
        shutil.copy(GUEST_DIR / "busybox.sh", guests / "busybox.sh")
        shutil.copy(LIB, provision / "_lib.sh")
        (self.checkout / "scripts" / "build_busybox_guest_images.py").write_text(
            _STAND_IN_BUILDER.format(real=str(REAL_BUILDER))
        )
        for name, body in _STUBS.items():
            path = self.stubs / name
            path.write_text("#!/bin/sh\n" + body.lstrip("\n"))
            path.chmod(0o755)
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

    def set_active(self, unit: str, active: bool) -> None:
        marker = self.state / "active" / unit
        marker.parent.mkdir(exist_ok=True)
        if active:
            marker.write_text("")
        else:
            marker.unlink(missing_ok=True)

    def run_guest(
        self, verb: str, *, kill_on: str = "", kill_after: str = "", fail_on: str = "", **env: str
    ) -> Run:
        """Run ``busybox.sh <verb>``.

        ``kill_on`` is the command line that cuts the run off instead of running; ``kill_after``
        cuts it off once that command has done its work; ``fail_on`` makes that command fail
        and leaves its unit down.
        """
        before = len(self._calls())
        base = {
            "PATH": f"{self.stubs}:/usr/bin:/bin",
            "BED_SYSROOT": str(self.root),
            "STUB_STATE": str(self.state),
            "STUB_KILL_ON": kill_on,
            "STUB_KILL_AFTER": kill_after,
            "STUB_FAIL_ON": fail_on,
            "LC_ALL": "C",
            "HOME": str(self.root),
        }
        result = subprocess.run(
            ["bash", str(self.checkout / "scripts/bed/guests/busybox.sh"), verb],
            capture_output=True,
            text=True,
            check=False,
            env={**base, **env},
            cwd=self.root,
        )
        return Run(result.returncode, result.stderr, self._calls()[before:])

    def converge(self, **env: str) -> "tuple[Run, Run]":
        """One full provisioning: install, then start."""
        return self.run_guest("install", **env), self.run_guest("start", **env)

    def calls_matching(self, run: Run, *prefix: str) -> "list[str]":
        return [call for call in run.calls if call.startswith(" ".join(prefix))]
