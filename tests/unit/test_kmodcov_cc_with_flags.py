"""A CC that carries flags (``gcc-4.7 -m32``) reaches kbuild as ONE ``CC=`` argument.

Every place that forwards CC to the kernel's own make -- the library's
``build.sh`` and Makefile, the project's consumers' Makefiles and the
quickstart example's -- is run against a stand-in kernel tree whose Makefile
records the ``CC`` it was given. A plain CC and an unset CC behave as before:
the plain one arrives as is, an unset one leaves kbuild's own default alone.
"""

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

LIB = CHECKOUT_ROOT / "src" / "otto" / "kmodcov"
VENDORED = CHECKOUT_ROOT / "tests" / "project5" / "third_party" / "otto_kmodcov"
MAKEFILES = {
    "library": LIB / "Makefile",
    "vendored library": VENDORED / "Makefile",
    "demo": CHECKOUT_ROOT / "tests" / "project5" / "kmod" / "demo" / "Makefile",
    "demo2": CHECKOUT_ROOT / "tests" / "project5" / "kmod" / "demo2" / "Makefile",
    "quickstart": CHECKOUT_ROOT / "docs" / "examples" / "quickstart-kmod" / "module" / "Makefile",
}
BUILD_SCRIPTS = {
    "library": LIB / "build.sh",
    "vendored library": VENDORED / "build.sh",
}
KBUILD_DEFAULT = "kbuild-default-cc"


def _require(*tools: str) -> None:
    """Fail naming the host tools these pins need, rather than a FileNotFoundError."""
    missing = [tool for tool in tools if shutil.which(tool) is None]
    if missing:
        pytest.fail(f"these pins need {', '.join(missing)} on PATH (gcc, binutils, make)")


def _stand_in_kdir(tmp_path: Path) -> Path:
    """A 'kernel tree' whose Makefile writes the CC it ended up with into $(M)/cc.out."""
    kdir = tmp_path / "kdir"
    kdir.mkdir()
    (kdir / "Makefile").write_text(
        f"CC = {KBUILD_DEFAULT}\nmodules clean:\n\t@printf '%s\\n' '$(CC)' > $(M)/cc.out\n"
    )
    return kdir


def _env(cc: "str | None") -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in ("CC", "KMAKEFLAGS", "MAKEFLAGS")}
    if cc is not None:
        env["CC"] = cc
    return env


@pytest.mark.parametrize("cc", ["gcc-4.7 -m32", "gcc-9", None], ids=["flags", "plain", "unset"])
@pytest.mark.parametrize("name", list(MAKEFILES))
def test_a_makefile_forwards_cc_as_one_argument(tmp_path: Path, name: str, cc: "str | None"):
    _require("make")
    module = tmp_path / "module"
    module.mkdir()
    shutil.copy(MAKEFILES[name], module / "Makefile")
    run = subprocess.run(
        ["make", "-C", str(module), f"KDIR={_stand_in_kdir(tmp_path)}", "KMODCOV=/lib"],
        env=_env(cc),
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stderr
    assert (module / "cc.out").read_text().strip() == (cc or KBUILD_DEFAULT)


@pytest.mark.parametrize("cc", ["gcc-4.7 -m32", "gcc-9", None], ids=["flags", "plain", "unset"])
@pytest.mark.parametrize("name", list(BUILD_SCRIPTS))
def test_build_sh_hands_make_cc_as_one_argument(tmp_path: Path, name: str, cc: "str | None"):
    """A recording ``make`` on PATH: build.sh's own call, argument by argument."""
    _require("bash")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    record = tmp_path / "make.args"
    fake_make = bin_dir / "make"
    fake_make.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$@\" > {record}\nexit 3\n")
    fake_make.chmod(fake_make.stat().st_mode | stat.S_IXUSR)
    env = _env(cc)
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env["KDIR"] = str(tmp_path)
    subprocess.run(
        ["bash", str(BUILD_SCRIPTS[name]), str(tmp_path / "out"), "9.9.9"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    args = record.read_text().splitlines()
    cc_args = [a for a in args if a.startswith("CC=")]
    assert cc_args == ([f"CC={cc}"] if cc else []), args
    assert "-m32" not in args, args
