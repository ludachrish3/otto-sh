"""Run scripts/bed/guests/zephyr.sh in a scratch root, with the system commands stubbed.

``GuestScriptBed`` (see ``_bed_guest_harness``) gives the scratch root, the stubs that change a
machine, the real script and libraries, and the ways to cut a run off. This adds what the Zephyr
script reads and calls: the real table, reader, build script (``verify`` is the one definition of a
complete firmware directory) and ``tests/firmware/zephyr`` in a scratch checkout; ``ip`` with
devices that exist or not; the qemu of the pinned SDK and the distribution's qemu-system-arm, as
files whose bytes a test can change; and firmware written the way the build writes it, with its
manifest and checksums, and for the qemu SDK the host tools tarball with its pin.

The firmware's elf files are the bytes ``"firmware of <unit> <salt>"``, so a test changes one
guest's firmware by giving it another salt.
"""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.scripts._bed_guest_harness import GuestScriptBed

FILES = (
    "scripts/bed/guests/zephyr_build.sh",
    "scripts/bed/zephyr_guests.py",
    "scripts/bed/zephyr_guests.json",
    "scripts/bed/hosts.py",
    "scripts/bed/hosts.json",
    "tests/firmware/zephyr",
)
"""What the script reads from its checkout besides itself and the two libraries."""
INSTALL_ROOT = "home/vagrant"
TABLE = json.loads((CHECKOUT_ROOT / "scripts/bed/zephyr_guests.json").read_text(encoding="utf-8"))
GUESTS = TABLE["guests"]
X86 = [g for g in GUESTS if g["group"] == "x86"]
ARM = [g for g in GUESTS if g["group"] == "arm"]
PACKAGES = "python3 qemu-system-arm libpixman-1-0 libfdt1 socat tftpd-hpa"
"""Every package the script names, as a prepared image holds them."""

_STUBS = {
    "ip": """
echo "ip $*" >> "$STUB_STATE/log"
case "$1 $2" in
"link show") [ -e "$STUB_STATE/devices/$3" ]; exit $? ;;
"link del") rm -f "$STUB_STATE/devices/$3" ;;
esac
exit 0
""",
    "qemu-system-arm": "# the distribution's qemu, build 1\nexit 0\n",
}


class ZephyrGuestBed(GuestScriptBed):
    """A bare test4 with the Zephyr script's checkout.

    With ``shared``, the checkout and the builder's home are the ones of that ``ZephyrBed`` (the
    firmware build's own harness), so what its build provisioners leave is what this bed's
    provisioners read; the pinned qemu is then whatever the build's SDK install left.
    """

    def __init__(self, root: Path, *, shared=None, machine: str = "x86_64") -> None:
        self.machine = machine
        super().__init__(
            root,
            "zephyr.sh",
            files=() if shared else FILES,
            stubs=_STUBS,
            checkout=shared.checkout if shared else None,
        )
        if shared:
            for relative in ("scripts/bed/hosts.json",):
                self.copy_into_checkout(relative)
        for relative in ("etc/default", "etc/systemd/system", "srv", INSTALL_ROOT):
            (self.root / relative).mkdir(parents=True, exist_ok=True)
        if shared:
            home = self.root / INSTALL_ROOT
            for leftover in sorted(home.glob(".*"), reverse=True):
                leftover.unlink()
            home.rmdir()
            home.symlink_to(shared.home)
        (self.state / "devices").mkdir()
        self.firmware = self.root / INSTALL_ROOT / "firmware"

    # --- what a prepared host holds --------------------------------------------------------

    def seed(self, *, packages: str = PACKAGES) -> None:
        """The packages a first run would fetch, already installed."""
        (self.state / "installed").write_text("\n".join(packages.split()) + "\n")

    @property
    def sdk_qemu(self) -> Path:
        pin = TABLE["groups"]["x86"]["qemu_sdk"]
        return (
            self.root
            / INSTALL_ROOT
            / f"zephyr-sdk-{pin}/sysroots/{self.machine}-pokysdk-linux/usr/bin/qemu-system-i386"
        )

    @property
    def sdk_qemu_logical(self) -> str:
        return f"/{self.sdk_qemu.relative_to(self.root).as_posix()}"

    def install_sdk_qemu(self, build: str = "1") -> None:
        """The pinned SDK's qemu, as its hosttools leave it; another ``build`` is other bytes."""
        self.sdk_qemu.parent.mkdir(parents=True, exist_ok=True)
        self.sdk_qemu.write_text(f"#!/bin/sh\n# the SDK's qemu, build {build}\nexit 0\n")
        self.sdk_qemu.chmod(0o755)

    def set_arm_qemu(self, build: str) -> None:
        """Other bytes for the distribution's qemu-system-arm, as after a package upgrade."""
        stub = self.stubs / "qemu-system-arm"
        stub.write_text(f"#!/bin/sh\n# the distribution's qemu, build {build}\nexit 0\n")

    @property
    def arm_qemu(self) -> Path:
        return self.stubs / "qemu-system-arm"

    def prepare(self) -> None:
        """A host ready for a first run: packages, the SDK's qemu, and complete firmware."""
        self.seed()
        self.install_sdk_qemu()
        self.build_firmware()

    # --- firmware, as the build leaves it ----------------------------------------------------

    def elf_bytes(self, unit: str, salt: str = "") -> bytes:
        return f"firmware of {unit} {salt}\n".encode()

    def build_firmware(self, directory: "Path | None" = None, **salts: str) -> None:
        """Write both groups' firmware the way ``zephyr_build.sh build`` leaves it: an elf for
        each guest (``salts`` maps a unit to the salt of its bytes), each group's checksums and
        its manifest, the manifest of this checkout read from the reader, and for a group with a
        qemu SDK the host tools tarball, which the checkout's table is made to pin (``verify``
        holds the directory to the pin)."""
        out = directory or self.firmware
        out.mkdir(parents=True, exist_ok=True)
        self._pin_hosttools(out)
        reader = self.checkout / "scripts/bed/zephyr_guests.py"
        for group in TABLE["groups"]:
            lines = []
            for guest in (g for g in GUESTS if g["group"] == group):
                data = self.elf_bytes(guest["unit"], salts.get(guest["unit"], ""))
                (out / f"{guest['unit']}.elf").write_bytes(data)
                lines.append(f"{hashlib.sha256(data).hexdigest()}  {guest['unit']}.elf\n")
            manifest = subprocess.run(
                [sys.executable, "-B", str(reader), "inputs", group],
                capture_output=True,
                text=True,
                check=True,
                cwd="/",
            ).stdout
            (out / f"{group}.sha256").write_text("".join(lines))
            (out / f"{group}.manifest").write_text(manifest)

    def _pin_hosttools(self, out: Path) -> None:
        """Leave the host tools of the qemu SDK in *out*, and make the table pin their bytes."""
        arch = f"linux-{self.machine}"
        table_file = self.checkout / "scripts/bed/zephyr_guests.json"
        table = json.loads(table_file.read_text(encoding="utf-8"))
        for group in table["groups"].values():
            sdk = group.get("qemu_sdk")
            if sdk is None:
                continue
            data = f"the host tools of Zephyr SDK {sdk}\n".encode()
            (out / f"hosttools-{sdk}_{arch}.tar.xz").write_bytes(data)
            table["sdks"][sdk][arch]["hosttools"] = hashlib.sha256(data).hexdigest()
        table_file.write_text(json.dumps(table, indent=2) + "\n", encoding="utf-8")

    # --- devices -------------------------------------------------------------------------------

    def add_device(self, name: str) -> None:
        (self.state / "devices" / name).write_text("")

    def devices(self) -> "list[str]":
        return sorted(path.name for path in (self.state / "devices").iterdir())

    # --- paths of what the script writes -----------------------------------------------------

    def wrapper(self, unit: str) -> Path:
        return self.root / INSTALL_ROOT / f"run-zephyr-qemu-{unit}.sh"

    def unit_file(self, unit: str) -> Path:
        return self.root / f"etc/systemd/system/zephyr-qemu-{unit}.service"

    def relay_file(self, unit: str) -> Path:
        return self.root / f"etc/systemd/system/zephyr-snmp-relay-{unit}.service"

    def record(self, name: str) -> Path:
        return self.root / INSTALL_ROOT / "zephyr-bed" / f"started-{name}"

    def records(self) -> "dict[str, str]":
        found = self.root / INSTALL_ROOT / "zephyr-bed"
        if not found.is_dir():
            return {}
        return {p.name: p.read_text() for p in sorted(found.glob("started-*"))}
