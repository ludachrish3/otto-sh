"""Run the real provision scripts in a scratch root, with the system commands stubbed.

``scripts/bed/provision/*.sh`` write under ``BED_SYSROOT`` (empty on a host), so a test can run
them unprivileged: the scripts and the ``scripts/bed/hosts.json`` they read are the real ones, and
what is stubbed is what changes a machine (``systemctl``, ``apt-get``, the user commands, ``ip``).
Every stub appends its call to one log, so a test reads what a run did, in order, and the
files a run wrote are in the scratch root, where it can compare them with the lab's facts.
"""

import hashlib
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from tests._fixtures.paths import CHECKOUT_ROOT

PROVISION = CHECKOUT_ROOT / "scripts" / "bed" / "provision"

_STUBS = {
    "systemctl": """
echo "systemctl $*" >> "$STUB_STATE/log"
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
esac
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
    "dpkg-query": """
for pkg in "$@"; do :; done
if grep -qx "$pkg" "$STUB_STATE/installed" 2>/dev/null; then
    printf 'install ok installed'
    exit 0
fi
exit 1
""",
    "getent": """
[ -e "$STUB_STATE/shadow/$2" ] || exit 2
echo "$2:$(cat "$STUB_STATE/shadow/$2"):19000::::::"
""",
    "chpasswd": """
read -r line
user=${line%%:*}
pass=${line#*:}
echo "chpasswd $user $pass" >> "$STUB_STATE/log"
mkdir -p "$STUB_STATE/shadow"
perl -e 'print crypt($ARGV[0], q($6$saltsalt$))' "$pass" > "$STUB_STATE/shadow/$user"
""",
    "passwd": """
echo "passwd $*" >> "$STUB_STATE/log"
[ "$1" = -l ] || exit 2
printf '!%s' "$(cat "$STUB_STATE/shadow/$2")" > "$STUB_STATE/shadow/$2.new"
mv "$STUB_STATE/shadow/$2.new" "$STUB_STATE/shadow/$2"
""",
    "useradd": """
echo "useradd $*" >> "$STUB_STATE/log"
for arg in "$@"; do :; done
mkdir -p "$STUB_STATE/users" "$STUB_STATE/shadow"
: > "$STUB_STATE/users/$arg"
printf '!' > "$STUB_STATE/shadow/$arg"
""",
    "usermod": """
echo "usermod $*" >> "$STUB_STATE/log"
for arg in "$@"; do :; done
for group in $(echo "$2" | tr , ' '); do echo " $group" >> "$STUB_STATE/groups.$arg"; done
""",
    "id": """
case "$1" in
-u) echo 0 ;;
-nG) echo $2 $(cat "$STUB_STATE/groups.$2" 2>/dev/null) ;;
-gn) echo "$2" ;;
*) [ -e "$STUB_STATE/users/$1" ] ;;
esac
""",
    "visudo": """
echo "visudo $*" >> "$STUB_STATE/log"
[ -s "$2" ]
""",
    "ip": """
cat "$STUB_STATE/ip.out" 2>/dev/null
""",
    "docker": """
case "$1 $2" in
"image inspect") [ -e "$STUB_STATE/images/$3" ] ;;
"pull "*)
    echo "docker pull $2" >> "$STUB_STATE/log"
    if grep -qx "$2" "$STUB_STATE/pull-fails" 2>/dev/null; then
        echo "Error response from daemon: pull access denied for $2" >&2
        exit 1
    fi
    mkdir -p "$STUB_STATE/images"
    : > "$STUB_STATE/images/$2"
    ;;
esac
""",
    "locale-gen": """
echo "locale-gen $*" >> "$STUB_STATE/log"
""",
    "update-locale": """
echo "update-locale $*" >> "$STUB_STATE/log"
mkdir -p "$BED_SYSROOT/etc/default"
echo "$1" > "$BED_SYSROOT/etc/default/locale"
""",
    "netplan": """
echo "netplan $*" >> "$STUB_STATE/log"
""",
    "mysql": """
echo "mysql $*" >> "$STUB_STATE/log"
cat >> "$STUB_STATE/mysql.sql"
""",
    "install": """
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

_SEEDS = {
    "etc/inetd.conf": "#<off># telnet stream tcp nowait telnetd /usr/sbin/tcpd /usr/sbin/telnetd\n",
    "etc/vsftpd.conf": "listen=YES\n#write_enable=YES\n",
    "etc/ssh/sshd_config": "Port 22\n",
}
_BOX = {
    "etc/timezone": "Etc/UTC\n",  # the box's; `timedatectl set-timezone` changes only localtime
    "etc/default/locale": "LANG=en_US.UTF-8\n",
    "home/vagrant/.bashrc": "# ~/.bashrc\nset -o vi\n",
}
"""What the Vagrant box and its global provisioner leave on a VM; a container image has none."""


@dataclass
class Run:
    """One script run: its exit status, its stderr, and the stub calls it made."""

    returncode: int
    stderr: str
    calls: "list[str]"


class Bed:
    """A scratch root of one bare host, and the stubs that stand in for its commands.

    A host is a Vagrant VM by default, with what its box leaves; ``container=True`` is the image's
    state, where none of that is there yet."""

    def __init__(
        self, root: Path, *, data_ip: str = "192.168.1.11", container: bool = False
    ) -> None:
        self.root = root / "sysroot"
        self.state = root / "stub-state"
        self.stubs = root / "stubs"
        for directory in (self.stubs, self.state):
            directory.mkdir(parents=True)
        for name, body in _STUBS.items():
            path = self.stubs / name
            path.write_text("#!/bin/sh\n" + body.lstrip("\n"))
            path.chmod(0o755)
        for relative in ("etc/sudoers.d", "etc/systemd/system", "srv", "run"):
            (self.root / relative).mkdir(parents=True)
        for relative, text in _SEEDS.items():
            (self.root / relative).parent.mkdir(parents=True, exist_ok=True)
            (self.root / relative).write_text(text)
        if not container:
            for relative, text in _BOX.items():
                (self.root / relative).parent.mkdir(parents=True, exist_ok=True)
                (self.root / relative).write_text(text)
            (self.root / "usr/bin").mkdir(parents=True, exist_ok=True)
            (self.root / "usr/bin/python").symlink_to("python3")
            (self.root / "etc/localtime").symlink_to("/usr/share/zoneinfo/America/Chicago")
            (self.state / "groups.vagrant").write_text(" adm sudo")
        else:
            (self.root / "home/vagrant").mkdir(parents=True)
            (self.root / "home/vagrant/.bashrc").write_text("# ~/.bashrc\n")
        # What a base box has: the vagrant login with a password that is not ours yet, and the
        # mysql account its package makes.
        (self.state / "users").mkdir()
        (self.state / "shadow").mkdir()
        (self.state / "users" / "vagrant").write_text("")
        (self.state / "shadow" / "vagrant").write_text("!")
        (self.state / "shadow" / "mysql").write_text("*")
        self.set_addresses(data_ip)

    def set_addresses(self, data_ip: "str | None") -> None:
        """Give eth2 its IPv4 line and an IPv6 one, as the lab's guests have."""
        tail = "\\       valid_lft forever"
        lines = []
        if data_ip is not None:
            lines.append(f"3: eth2    inet {data_ip}/24 brd 192.168.1.255 scope global eth2{tail}")
            lines.append(f"3: eth2    inet6 fe80::a00:27ff:fe00:1/64 scope link {tail}")
        (self.state / "ip.out").write_text("".join(f"{line}\n" for line in lines))

    def _calls(self) -> "list[str]":
        log = self.state / "log"
        return log.read_text().splitlines() if log.exists() else []

    def run(self, script: str, verb: str, host: "str | None" = None) -> Run:
        """Run ``<script>.sh <verb> [host]``; return what it did."""
        before = len(self._calls())
        env = {
            "PATH": f"{self.stubs}:/usr/bin:/bin",
            "BED_SYSROOT": str(self.root),
            "STUB_STATE": str(self.state),
            "LC_ALL": "C",
            "HOME": str(self.root),
        }
        argv = ["bash", str(PROVISION / f"{script}.sh"), verb, *([host] if host else [])]
        result = subprocess.run(
            argv, capture_output=True, text=True, check=False, env=env, cwd=self.root
        )
        return Run(result.returncode, result.stderr, self._calls()[before:])

    def marks(self) -> "list[str]":
        """The units a changed file has marked for a restart, and not yet brought up."""
        state = self.root / "run" / "otto-bed-provision"
        return sorted(path.name for path in state.iterdir()) if state.is_dir() else []

    def read(self, absolute: str) -> str:
        """The text of *absolute* (``/etc/...``) in the scratch root."""
        return (self.root / absolute.lstrip("/")).read_text()

    def exists(self, absolute: str) -> bool:
        return (self.root / absolute.lstrip("/")).exists()

    def snapshot(self) -> "dict[str, tuple[int, str]]":
        """Every file of the scratch root with its modification time and content hash."""
        found = {}
        for dirpath, _dirs, files in os.walk(self.root):
            for name in files:
                path = Path(dirpath, name)
                if path.is_symlink():
                    found[path.relative_to(self.root).as_posix()] = (0, str(path.readlink()))
                    continue
                found[path.relative_to(self.root).as_posix()] = (
                    path.stat().st_mtime_ns,
                    hashlib.sha256(path.read_bytes()).hexdigest(),
                )
        return found
