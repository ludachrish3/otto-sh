"""Run scripts/bed/guests/zephyr_build.sh in a scratch home, with the network and tools stubbed.

The script, its library, the reader, ``zephyr_guests.json`` (with the SDK checksums of the fixture
tarballs) and the overlays and modules under ``tests/firmware/zephyr`` are the real ones,
copied. What
is stood in for:

- the Zephyr tree: a real git repository with the three release tags, whose files are the few the
  recipe reads (``zephyr-env.sh``, the cmake files it greps, the samples) and one marker file per
  fake patch, so that a patch applied, and a patch no longer applied, show in the firmware's bytes;
  ``git clone`` of the Zephyr URL clones it, and git is otherwise the real one (reset, clean, apply
  and describe are what the recipe relies on);
- ``wget``: copies the fixture SDK tarball named by the URL (a real ``.tar.xz`` whose ``setup.sh``
  logs its arguments and makes the toolchain directory, flat for 0.16 and under ``gnu/`` for 1.0);
  when it cannot, it answers as ``wget --server-response`` does, ``404`` or the code in the state's
  ``refuse`` file;
- ``west``: logs, makes ``.west``, fails ``update`` a set number of times, and writes an ``elf``
  whose bytes are the build arguments, the SDK, and the marker files of the tree it was run in;
- ``python3 -m venv`` and ``pip``: a directory with an ``activate``, and a log line;
- ``uname``: ``-n`` names a bed host (``STUB_NODENAME``) and ``-m`` an architecture
  (``STUB_MACHINE``, x86_64), so that no result depends on the machine the tests run on.

A run can be cut off, as by a power loss: ``kill_when`` names a fragment of a ``west build`` line,
and the stub kills the script and every process it started (SIGKILL, no trap) instead of
building.
"""

import hashlib
import io
import json
import re
import shutil
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path

from tests._fixtures.gitrepo import git_env
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.scripts._bed_provision_harness import Bed

SCRIPT = "scripts/bed/guests/zephyr_build.sh"
FIRMWARE = "tests/firmware/zephyr"
COPIED = (
    "scripts/bed/zephyr_guests.py",
    "scripts/bed/hosts.py",
    "scripts/bed/hosts.json",
    "scripts/bed/guests/_lib.sh",
    SCRIPT,
    "scripts/bed/provision/_lib.sh",
    FIRMWARE,
)
TAGS = {"v2.7.6": "old", "v3.7.2": "new", "v4.4.1": "new"}
FAKE_PATCHES = {
    "v2_7-first.patch": "p27a.txt",
    "v3_7-first.patch": "p37a.txt",
    "v3_7-second.patch": "p37b.txt",
}
"""Fake patch files of the scratch checkout and the marker file each one rewrites in the tree."""

_STUBS = {
    "wget": """
echo "wget $*" >> "$STUB_STATE/log"
while [ "$#" -gt 0 ]; do
    case "$1" in
    -O) out=$2; shift 2 ;;
    --no-verbose | --server-response | --tries=1) shift ;;
    -*) echo "wget: unexpected option $1" >&2; exit 2 ;;
    *) url=$1; shift ;;
    esac
done
fixture="$STUB_STATE/sdk/$(basename "$url")"
# What wget prints with --server-response: the answer's status line, then its own error line.
if [ -f "$STUB_STATE/refuse" ] || [ ! -f "$fixture" ]; then
    code=$(cat "$STUB_STATE/refuse" 2>/dev/null || echo 404)
    if [ "$code" = redirect-then-no-connection ]; then
        echo "  HTTP/1.1 302 Found" >&2
        echo "Connecting to cdn.example... failed: Connection refused." >&2
        exit 4
    fi
    echo "  HTTP/1.1 $code Refused" >&2
    echo "$(date +%T) ERROR $code: Refused." >&2
    exit 8
fi
cp "$fixture" "$out"
""",
    "git": """
echo "git $*" >> "$STUB_STATE/log"
if [ "$1" = clone ]; then
    args=()
    for arg in "$@"; do
        case "$arg" in
        https://github.com/zephyrproject-rtos/zephyr.git) arg=file://$STUB_STATE/zephyr-origin ;;
        esac
        args+=("$arg")
    done
    /usr/bin/git "${args[@]}"
    status=$?
    [ -z "${STUB_KILL_AFTER_CLONE:-}" ] || kill -9 -- "-$(cat "$STUB_STATE/pid")"
    exit $status
fi
exec /usr/bin/git "$@"
""",
    "west": """
echo "west $*" >> "$STUB_STATE/log"
case "$1" in
init)
    [ -z "${ZEPHYR_BASE:-}" ] || { echo "west init: ZEPHYR_BASE is set" >&2; exit 1; }
    here=$PWD
    while [ "$here" != / ]; do
        [ -d "$here/.west" ] && { echo "west init: already initialized in $here" >&2; exit 1; }
        here=$(dirname "$here")
    done
    mkdir -p "$(dirname "$3")/.west"
    : > "$(dirname "$3")/.west/config"
    ;;
update)
    fails=$(cat "$STUB_STATE/west-update-fails" 2>/dev/null || echo 0)
    if [ "$fails" -gt 0 ]; then
        echo $((fails - 1)) > "$STUB_STATE/west-update-fails"
        exit 1
    fi
    ;;
build)
    all="$*"
    fail=$(cat "$STUB_STATE/fail-build")
    kill_when=$(cat "$STUB_STATE/kill-build")
    edit=$(cat "$STUB_STATE/edit-file")
    case "$*" in
    *"$fail"*) [ -z "$fail" ] || { echo "west build: failed" >&2; exit 1; } ;;
    esac
    case "$*" in
    *"$kill_when"*) [ -z "$kill_when" ] || kill -9 -- "-$(cat "$STUB_STATE/pid")" ;;
    esac
    while [ "$#" -gt 0 ]; do
        [ "$1" = -d ] && dir=$2
        shift
    done
    if [ -e "$STUB_STATE/hold-build" ]; then
        : > "$STUB_STATE/holding"
        while [ -e "$STUB_STATE/hold-build" ]; do /usr/bin/sleep 0.1; done
    fi
    [ -z "$edit" ] || echo "# edited during the build" >> "$edit"
    # The SDK's own CMake takes the first of *-*zephyr-* in TOOLCHAIN_HOME (the SDK's directory, or
    # its gnu/) for a toolchain, dot files included: anything else there breaks the build.
    shopt -s dotglob nullglob
    for entry in "$ZEPHYR_SDK_INSTALL_DIR"/*-*zephyr-* "$ZEPHYR_SDK_INSTALL_DIR"/gnu/*-*zephyr-*; do
        case "${entry##*/}" in
        x86_64-zephyr-elf | arm-zephyr-eabi) ;;
        *)
            echo "Zephyr was unable to find the toolchain: CROSS_COMPILE: $entry" >&2
            exit 1
            ;;
        esac
    done
    shopt -u dotglob nullglob
    mkdir -p "$dir/zephyr"
    {
        echo "args: $all"
        echo "sdk: $ZEPHYR_SDK_INSTALL_DIR"
        echo "cwd: $(basename "$PWD")"
        echo "build-id: $(cat "$STUB_STATE/build-id" 2>/dev/null)"
        names='BOARD|BOARD_ROOT|CONF_FILE|DTC_OVERLAY_FILE|EXTRA_[A-Z_]*|OVERLAY_CONFIG'
        names="$names|SHIELD|SNIPPET|ZEPHYR_[A-Z_]*"
        echo "env: $(env | sort | grep -E "^($names)=" | tr '\\n' ' ')"
        echo "west-config: global=${WEST_CONFIG_GLOBAL-unset} system=${WEST_CONFIG_SYSTEM-unset}"
        echo "west-config-local: ${WEST_CONFIG_LOCAL-unset}"
        echo "names: $(env | cut -d= -f1 | sort | tr '\\n' ' ')"
        cat zephyr/p*.txt
    } > "$dir/zephyr/zephyr.elf"
    ;;
esac
exit 0
""",
    "mv": """
echo "mv $*" >> "$STUB_STATE/log"
if [ -n "${STUB_KILL_BEFORE_MV:-}" ]; then
    case "$*" in
    *"$STUB_KILL_BEFORE_MV"*) kill -9 -- "-$(cat "$STUB_STATE/pid")"; exit 1 ;;
    esac
fi
[ ! -f "$1/cmake/.otto-zephyr-setup" ] || echo "mv-found-setup-marker $1" >> "$STUB_STATE/log"
exec /usr/bin/mv "$@"
""",
    "tar": """
/usr/bin/tar "$@"
status=$?
[ -z "${STUB_KILL_AFTER_TAR:-}" ] || kill -9 -- "-$(cat "$STUB_STATE/pid")"
exit $status
""",
    "pip": """
echo "pip $*" >> "$STUB_STATE/log"
""",
    "sleep": """
echo "sleep $*" >> "$STUB_STATE/log"
""",
    "uname": """
case "$1" in
-n) echo "${STUB_NODENAME-zephyr}" ;;
-m) echo "${STUB_MACHINE:-x86_64}" ;;
*) exec /usr/bin/uname "$@" ;;
esac
""",
    "id": """
case "$1" in
-u) echo "$STUB_UID" ;;
*) exit 1 ;;
esac
""",
    "python3": """
if [ "$1" = -m ] && [ "$2" = venv ]; then
    echo "python3 $*" >> "$STUB_STATE/log"
    mkdir -p "$3/bin"
    echo 'deactivate() { echo deactivate >> "$STUB_STATE/log"; }' > "$3/bin/activate"
    exit 0
fi
exec /usr/bin/python3 "$@"
""",
}


def _tarball(version: str) -> bytes:
    """A stand-in SDK: ``setup.sh`` logs its arguments, leaves ``hosttools`` (and, for 0.16, its
    qemu-system-i386) when asked for host tools and makes the toolchain directory;
    ``STUB_SETUP_FAIL`` and ``STUB_SETUP_KILL`` then make it fail, or cut the run off, after the
    toolchain is there (where the real one stops)."""
    nested = version.startswith("1.")
    # The 0.16 SDK's host tools carry the qemu that the x86 guests run, at this path.
    host_tools = ": > hosttools"
    if not nested:
        host_tools += (
            '; q="sysroots/$(uname -m)-pokysdk-linux/usr/bin"; mkdir -p "$q"'
            '; printf "#!/bin/sh\\nexit 0\\n" > "$q/qemu-system-i386"'
            '; chmod +x "$q/qemu-system-i386"'
        )
    body = (
        "#!/bin/sh\n"
        'echo "setup.sh $*" >> "$STUB_STATE/log"\n'
        f'case " $* " in *" -h "*) {host_tools} ;; esac\n'
        'tc=; while [ "$#" -gt 0 ]; do [ "$1" = -t ] && tc=$2; shift; done\n'
        + ('mkdir -p "gnu/$tc"\n' if nested else 'mkdir -p "$tc"\n')
        + '[ -z "${STUB_SETUP_FAIL:-}" ] || exit 1\n'
        + '[ -z "${STUB_SETUP_KILL:-}" ] || kill -9 -- "-$(cat "$STUB_STATE/pid")"\n'
    ).encode()
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:xz") as tar:
        info = tarfile.TarInfo(f"zephyr-sdk-{version}/setup.sh")
        info.size, info.mode = len(body), 0o755
        tar.addfile(info, io.BytesIO(body))
        config = b"# the SDK's cmake package\n"
        info = tarfile.TarInfo(f"zephyr-sdk-{version}/cmake/Zephyr-sdkConfig.cmake")
        info.size = len(config)
        tar.addfile(info, io.BytesIO(config))
    return raw.getvalue()


def _hosttools(arch: str) -> bytes:
    """A stand-in ``hosttools`` tarball: the SDK's qemu at its path below ``sysroots`` and the
    installer the real one carries, which logs its arguments and fails when ``STUB_INSTALLER_FAIL``
    is set."""
    machine = arch.removeprefix("linux-")
    qemu = b"#!/bin/sh\nexit 0\n"
    installer = (
        b'#!/bin/sh\necho "hosttools-installer $*" >> "$STUB_STATE/log"\n'
        b'[ -z "${STUB_INSTALLER_FAIL:-}" ] || exit 1\n'
    )
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:xz") as tar:
        for name, body in (
            (f"sysroots/{machine}-pokysdk-linux/usr/bin/qemu-system-i386", qemu),
            ("zephyr-sdk-x86_64-hosttools-standalone-0.9.sh", installer),
        ):
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(body), 0o755
            tar.addfile(info, io.BytesIO(body))
    return raw.getvalue()


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        env=git_env(repo),
    )


def _make_origin(path: Path) -> None:
    """A git repository with one commit and tag per release, each tree what the recipe reads."""
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main")
    for tag, era in TAGS.items():
        (path / "scripts").mkdir(exist_ok=True)
        (path / "cmake").mkdir(exist_ok=True)
        (path / "samples/subsys/shell/shell_module").mkdir(parents=True, exist_ok=True)
        (path / "samples/subsys/llext/shell_loader").mkdir(parents=True, exist_ok=True)
        (path / "zephyr-env.sh").write_text('export ZEPHYR_BASE="$PWD/zephyr"\n')
        (path / ".gitignore").write_text("ignored-*\n")
        (path / "scripts/west-commands.yml").write_text("zephyr-export\n")
        (path / "scripts/requirements.txt").write_text("pyelftools\n")
        names = (
            "OVERLAY_CONFIG DTC_OVERLAY_FILE ZEPHYR_EXTRA_MODULES"
            if era == "old"
            else "EXTRA_CONF_FILE EXTRA_DTC_OVERLAY_FILE EXTRA_ZEPHYR_MODULES"
        )
        (path / "cmake/modules.cmake").write_text(f"{names}\n")
        (path / "samples/subsys/shell/shell_module/prj.conf").write_text(f"{tag}\n")
        (path / "samples/subsys/llext/shell_loader/prj.conf").write_text(f"{tag}\n")
        for marker in FAKE_PATCHES.values():
            (path / marker).write_text("original\n")
        _git(path, "add", "-A")
        _git(path, "commit", "-q", "-m", tag)
        _git(path, "tag", tag)


def _patch_text(marker: str, label: str) -> str:
    return (
        f"diff --git a/{marker} b/{marker}\n--- a/{marker}\n+++ b/{marker}\n"
        f"@@ -1 +1 @@\n-original\n+{label}\n"
    )


@dataclass
class Result:
    """One script run: its exit status and output, and the stub calls it made."""

    returncode: int
    stdout: str
    stderr: str
    calls: "list[str]"


class ZephyrBed(Bed):
    """A scratch home and checkout to run ``zephyr_build.sh`` in."""

    def __init__(self, root: Path) -> None:
        super().__init__(root, container=True)
        self.home = root / "home"
        self.home.mkdir()
        self.checkout = root / "checkout"
        self.out = self.home / "firmware"
        for item in COPIED:
            source = CHECKOUT_ROOT / item
            files = (
                sorted(p for p in source.rglob("*") if p.is_file()) if source.is_dir() else [source]
            )
            for file in files:
                target = self.checkout / file.relative_to(CHECKOUT_ROOT)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(file, target)
        patches = self.checkout / FIRMWARE / "patches"
        shutil.rmtree(patches)
        patches.mkdir()
        for name, marker in FAKE_PATCHES.items():
            (patches / name).write_text(_patch_text(marker, f"patched by {name}"))
        self._table = json.loads(
            (CHECKOUT_ROOT / "scripts/bed/zephyr_guests.json").read_text(encoding="utf-8")
        )
        (self.state / "sdk").mkdir()
        for sdk, hosts in self._table["sdks"].items():
            data = _tarball(sdk)
            digest = hashlib.sha256(data).hexdigest()
            for arch, sums in hosts.items():
                sums["minimal"] = digest
                (self.state / "sdk" / f"zephyr-sdk-{sdk}_{arch}_minimal.tar.xz").write_bytes(data)
                if "hosttools" in sums:
                    tools = _hosttools(arch)
                    sums["hosttools"] = hashlib.sha256(tools).hexdigest()
                    (self.state / "sdk" / f"hosttools_{arch}.tar.xz").write_bytes(tools)
        self.save_table()
        _make_origin(self.state / "zephyr-origin")
        for name, body in _STUBS.items():
            path = self.stubs / name
            # West runs under ``env -i``: what a stub needs it is told here, not by the environment.
            text = body.lstrip("\n").replace("$STUB_STATE", str(self.state))
            path.write_text("#!/bin/bash\n" + text)
            path.chmod(0o755)

    def save_table(self) -> None:
        (self.checkout / "scripts/bed/zephyr_guests.json").write_text(
            json.dumps(self._table, indent=2) + "\n"
        )

    def edit_table(self, change) -> None:
        change(self._table)
        self.save_table()

    @property
    def table(self) -> dict:
        return self._table

    def fixture_sha(self, sdk: str) -> str:
        return self._table["sdks"][sdk]["linux-x86_64"]["minimal"]

    def script_path(self) -> Path:
        return self.checkout / SCRIPT

    def set_build_id(self, value: str) -> None:
        """What every elf the west stub writes says it is: change it between two builds and no
        unit's bytes are the same in both, whichever patches its version has."""
        (self.state / "build-id").write_text(value)

    def _stub_files(self, kill_when: str, fail_build: str, edit_file: str) -> None:
        """What the west stub is asked to do: files, because west runs without the environment."""
        (self.state / "kill-build").write_text(kill_when)
        (self.state / "fail-build").write_text(fail_build)
        (self.state / "edit-file").write_text(edit_file)

    def run_script(
        self,
        *args: str,
        kill_when: str = "",
        fail_build: str = "",
        update_fails: int = 0,
        uid: int = 0,
        kill_after_tar: bool = False,
        cwd: "Path | None" = None,
        unset: "tuple[str, ...]" = (),
        **env: str,
    ) -> Result:
        """Run ``zephyr_build.sh ARGS``; ``kill_when`` cuts the run off at the ``west build`` line
        that holds it, ``fail_build`` makes that build fail, ``update_fails`` makes the first
        ``west update`` calls fail."""
        before = len(self._calls())
        (self.state / "west-update-fails").write_text(f"{update_fails}\n")
        self._stub_files(kill_when, fail_build, env.pop("STUB_EDIT_FILE", ""))
        run_env = {
            **git_env(self.home),
            "PATH": f"{self.stubs}:/usr/bin:/bin",
            "BED_SYSROOT": str(self.root),
            "STUB_STATE": str(self.state),
            "STUB_UID": str(uid),
            "STUB_KILL_AFTER_TAR": "1" if kill_after_tar else "",
            "LC_ALL": "C",
            **env,
        }
        for name in unset:
            run_env.pop(name, None)
        wrapper = f'echo $$ > "{self.state}/pid"; exec bash "$0" "$@"'
        result = subprocess.run(
            ["bash", "-c", wrapper, str(self.script_path()), *args],
            capture_output=True,
            text=True,
            check=False,
            env=run_env,
            cwd=cwd or self.home,
            start_new_session=True,
        )
        return Result(result.returncode, result.stdout, result.stderr, self._calls()[before:])

    def start_script(self, *args: str) -> "subprocess.Popen[str]":
        """Start ``zephyr_build.sh ARGS`` and return at once; with ``hold()`` its ``west build``
        waits, so that a second run can be made while this one is in the middle of its work."""
        (self.state / "west-update-fails").write_text("0\n")
        self._stub_files("", "", "")
        run_env = {
            **git_env(self.home),
            "PATH": f"{self.stubs}:/usr/bin:/bin",
            "BED_SYSROOT": str(self.root),
            "STUB_STATE": str(self.state),
            "STUB_UID": "0",
            "LC_ALL": "C",
        }
        wrapper = f'echo $$ > "{self.state}/pid"; exec bash "$0" "$@"'
        return subprocess.Popen(
            ["bash", "-c", wrapper, str(self.script_path()), *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=run_env,
            cwd=self.home,
            start_new_session=True,
        )

    def hold(self, on: bool) -> None:
        """Make the west stub's ``build`` wait (``holding`` appears once it does) or go on."""
        flag = self.state / "hold-build"
        if on:
            (self.state / "holding").unlink(missing_ok=True)
            flag.write_text("")
        else:
            flag.unlink(missing_ok=True)

    def run_inline(self, inline: str, *, uid: int = 0) -> Result:
        """Run a Vagrant provisioner's shell as it would run on a VM, with the checkout where
        ``/vagrant`` is and the stubs in front: the text is the Vagrantfile's own."""
        before = len(self._calls())
        (self.state / "west-update-fails").write_text("0\n")
        self._stub_files("", "", "")
        result = subprocess.run(
            ["bash", "-c", re.sub(r"(?<!home)/vagrant/", f"{self.checkout}/", inline)],
            capture_output=True,
            text=True,
            check=False,
            env={
                **git_env(self.home),
                "PATH": f"{self.stubs}:/usr/bin:/bin",
                "BED_SYSROOT": str(self.root),
                "STUB_STATE": str(self.state),
                "STUB_UID": str(uid),
                "LC_ALL": "C",
            },
            cwd=self.home,
        )
        return Result(result.returncode, result.stdout, result.stderr, self._calls()[before:])

    def west_builds(self, run: Result) -> "list[str]":
        return [call for call in run.calls if call.startswith("west build ")]

    def log_lines(self, run: Result, prefix: str) -> "list[str]":
        return [call for call in run.calls if call.startswith(prefix)]
