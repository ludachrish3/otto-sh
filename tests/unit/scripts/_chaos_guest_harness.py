"""Run the Ubuntu guest scripts (chaos.sh, ubuntu_modules.sh) in a scratch root, commands stubbed.

``GuestScriptBed`` (see ``_bed_guest_harness``) gives the scratch root, the stubs that change a
machine, the real script and libraries, and the ways to cut a run off. This adds what the reboot
guest's script reads and calls: a stand-in for the seed renderer that is the real renderer with the
pinned cloud image's checksum replaced by that of fake bytes (so the pin check runs for real on
them), the commands that download, build and measure (``curl``, ``cloud-localds``, ``qemu-img``,
``df``, ``journalctl``), and a ``/dev/kvm`` that is absent, open to the ``vagrant`` login, open
only once it has joined the device's group, or never open, and ``mv`` and ``rm`` (logged and
cut-off points, so that a test can read what was done before a file was moved into place).

Every command that makes the guest's disk state logs itself and can be the one a run is cut off
at (``kill_on`` names the command, as the script's own name for it).

``ModuleGuestBed`` is the same machine running the kernel-module guests' script on one hop: the
script, the library both scripts share and the launcher it installs are copied from the real
checkout, and the run has the ``BED_KEY`` that the bed's boot script gives it.
"""

import re
import shlex
from pathlib import Path

from scripts.render_chaos_guest_seed import guest_on
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.scripts._bed_guest_harness import GuestScriptBed, exec_command

REAL_RENDERER = CHECKOUT_ROOT / "scripts" / "render_chaos_guest_seed.py"
UBUNTU_LIBRARY = "scripts/bed/guests/_ubuntu.sh"
LAUNCHER = "scripts/bed/guests/qemu_guest.py"
HOME = "home/vagrant/chaos-guest"
UNIT = "chaos-qemu-ubu2404.service"
WRAPPER = "home/vagrant/run-chaos-qemu-ubu2404.sh"
IMAGE_BYTES = b"cloud image bytes"

_STAND_IN_RENDERER = """
import dataclasses
import hashlib
import importlib.util
import os
import sys
from pathlib import Path

spec = importlib.util.spec_from_file_location("real_renderer", {real!r})
renderer = importlib.util.module_from_spec(spec)
sys.modules["real_renderer"] = renderer
spec.loader.exec_module(renderer)

state = Path(os.environ["STUB_STATE"])
sha = hashlib.sha256((state / "image.bytes").read_bytes()).hexdigest()
if os.environ.get("FAKE_IMAGE_SHA"):
    sha = os.environ["FAKE_IMAGE_SHA"]
guest = renderer.CHAOS_GUEST
renderer.IMAGES = tuple(dataclasses.replace(pin, sha256=sha) for pin in renderer.IMAGES)
renderer.GUESTS[guest.element] = dataclasses.replace(
    guest, instance_id=os.environ.get("FAKE_INSTANCE_ID", guest.instance_id)
)
if os.environ.get("FAKE_RENDERER_FAILS") in sys.argv:
    sys.stdout.write("#!/usr/bin/env bash\\nexec half of a wrapper")
    sys.exit(1)
sys.exit(renderer.main())
"""

_STUBS = {
    "python3": """
exec /usr/bin/python3 "$@"
""",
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
    "cmp": """
# STUB_CMP_FAILS: a comparison that cannot be made (status 2, as for a file that cannot be read).
[ -n "$STUB_CMP_FAILS" ] && exit 2
exec /usr/bin/cmp "$@"
""",
    "mv": """
echo "mv $*" >> "$STUB_STATE/log"
# The cut before the move: the run dies and the move never happens.
if [ "$STUB_KILL_ON" = "mv $*" ]; then
    kill -9 $PPID
    exit 137
fi
exec /bin/mv "$@"
""",
    "rm": """
echo "rm $*" >> "$STUB_STATE/log"
if [ "$STUB_KILL_ON" = "rm $*" ]; then
    # With STUB_RM_HALF the removal got as far as one file of the directory before the cut.
    if [ -n "$STUB_RM_HALF" ]; then
        for last in "$@"; do :; done
        first=$(ls "$last" | head -n 1)
        /bin/rm -f "$last/$first"
    fi
    kill -9 $PPID
    exit 137
fi
exec /bin/rm "$@"
""",
    "dpkg": """
[ "$1" = --print-architecture ] && cat "$STUB_STATE/arch"
exit 0
""",
    "apt-get": """
echo "apt-get $*" >> "$STUB_STATE/log"
seen=0
for arg in "$@"; do
    if [ "$seen" = 1 ]; then echo "$arg" >> "$STUB_STATE/installed"; fi
    [ "$arg" = install ] && seen=1
done
exit 0
""",
    "curl": """
echo "curl $*" >> "$STUB_STATE/log"
while [ "$#" -gt 0 ]; do
    [ "$1" = -o ] && out=$2
    shift
done
if [ "$STUB_KILL_ON" = curl ]; then
    head -c 5 "$STUB_STATE/image.bytes" > "$out"
    kill -9 $PPID
    exit 137
fi
if [ -e "$STUB_STATE/curl-gives" ]; then
    cp "$STUB_STATE/curl-gives" "$out"
else
    cp "$STUB_STATE/image.bytes" "$out"
fi
""",
    "df": """
echo "df $*" >> "$STUB_STATE/log"
echo Avail
cat "$STUB_STATE/avail-mb" 2>/dev/null || echo 99999
""",
    "journalctl": """
echo "journalctl $*" >> "$STUB_STATE/log"
""",
    "cloud-localds": """
echo "cloud-localds $*" >> "$STUB_STATE/log"
if [ "$STUB_KILL_ON" = cloud-localds ]; then
    kill -9 $PPID
    exit 137
fi
# network-config, output, user-data, meta-data: the iso is made of what it is given.
shift
cat "$1" "$3" "$4" > "$2"
""",
    "ssh-keygen": """
echo "ssh-keygen $*" >> "$STUB_STATE/log"
while [ "$#" -gt 0 ]; do
    [ "$1" = -f ] && out=$2
    shift
done
# The real one asks before it replaces a file, and with no stdin it exits 1.
[ ! -e "$out" ] || { echo "$out already exists" >&2; exit 1; }
# A new key at each call, so that a second call shows in the keys.
made=$(cat "$STUB_STATE/keys-made" 2>/dev/null || echo 0)
echo $((made + 1)) > "$STUB_STATE/keys-made"
echo "private key $((made + 1))" > "$out"
echo "public key $((made + 1))" > "$out.pub"
""",
    "qemu-img": """
echo "qemu-img $*" >> "$STUB_STATE/log"
if [ "$STUB_KILL_ON" = qemu-img ]; then
    kill -9 $PPID
    exit 137
fi
# create -f qcow2 -b BACKING -F qcow2 OUT SIZE: a fresh disk of the guest.
echo "fresh overlay on $5" > "$8"
""",
}


class ChaosGuestBed(GuestScriptBed):
    """A bare test4 with the reboot guest script's checkout, on an amd64 host by default."""

    def __init__(self, root: Path, *, arch: str = "amd64") -> None:
        self._init_bed(root, "chaos.sh", arch=arch, files=(UBUNTU_LIBRARY,))

    def _init_bed(self, root: Path, script: str, *, arch: str, files: "tuple[str, ...]") -> None:
        super().__init__(root, script, stubs=_STUBS, files=files)
        scripts = self.checkout / "scripts"
        scripts.mkdir(parents=True, exist_ok=True)
        (scripts / "render_chaos_guest_seed.py").write_text(
            _STAND_IN_RENDERER.format(real=str(REAL_RENDERER))
        )
        (self.state / "arch").write_text(arch + "\n")
        (self.state / "image.bytes").write_bytes(IMAGE_BYTES)
        for relative in ("home/vagrant", "dev"):
            (self.root / relative).mkdir(parents=True, exist_ok=True)

    @property
    def home(self) -> Path:
        return self.root / HOME

    @property
    def record(self) -> Path:
        return self.home / "started-ubu2404"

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

    def set_free_mb(self, megabytes: int) -> None:
        (self.state / "avail-mb").write_text(f"{megabytes}\n")

    def tree(self) -> "dict[str, str]":
        """Every file of the scratch root with its text, for comparing two runs' end states."""
        found = {}
        for path in sorted(self.root.rglob("*")):
            if path.is_file() and not path.is_symlink():
                found[path.relative_to(self.root).as_posix()] = path.read_text(errors="replace")
        return found

    def exec_argv(self) -> "list[str]":
        """The wrapper's one command, as the shell reads it."""
        return exec_command((self.root / WRAPPER).read_text())

    def calls_of(self, run, command: str) -> "list[str]":
        return [c for c in run.calls if re.match(rf"{re.escape(command)}( |$)", c)]


class ModuleGuestBed(ChaosGuestBed):
    """A bare bed host whose key is *hop*, with ubuntu_modules.sh's checkout, on amd64 by default.

    The device is open to the ``vagrant`` login: a module guest always runs on KVM. Every run has
    ``BED_KEY`` of the hop, which a test overrides with ``BED_KEY=...`` (``""`` unsets it).
    """

    def __init__(self, root: Path, *, hop: str = "test1", arch: str = "amd64") -> None:
        self.hop = hop
        self._init_bed(root, "ubuntu_modules.sh", arch=arch, files=(UBUNTU_LIBRARY, LAUNCHER))
        self.guest = guest_on(hop, True)
        self.kvm("open")

    @property
    def home(self) -> Path:
        return self.root / self.guest.home.lstrip("/")

    @property
    def unit(self) -> str:
        return self.guest.unit

    @property
    def program(self) -> Path:
        """The launcher's installed copy: the file the unit runs."""
        return self.root / self.guest.wrapper.lstrip("/")

    @property
    def record(self) -> Path:
        return self.home / f"started-{self.guest.element}"

    @property
    def host_key(self) -> Path:
        """The guest's ssh host key, which ``install`` makes once."""
        return self.home / "ssh_host_ed25519_key"

    def run_guest(self, verb: str, *args: str, **kwargs):  # type: ignore[override]
        kwargs.setdefault("BED_KEY", self.hop)
        return super().run_guest(verb, *args, **kwargs)

    def exec_argv(self) -> "list[str]":
        """The unit's ExecStart, as systemd reads it."""
        text = (self.root / "etc/systemd/system" / self.unit).read_text()
        [line] = [x for x in text.splitlines() if x.startswith("ExecStart=")]
        return shlex.split(line.removeprefix("ExecStart="))
