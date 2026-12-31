"""End-to-end: the runner's hosts refuse a kernel module that a module guest loads.

On a runner nothing that a host's systemd starts may load a module: ``scripts/bed/image/Dockerfile``
starts it without CAP_SYS_MODULE. The module guests behind ``test1`` and ``test2`` are the one place
a module loads. This test takes a kernel module that is in the guest's own kernel, copies it to the
guest's hop and tries to load it on both:

- on the hop (``test1``), through ``otto host exec --sudo``, which is a ssh login under the
  host's systemd, the root process has no CAP_SYS_MODULE in its bounding set and ``insmod`` itself
  says "Operation not permitted" for the copied file. The kernel checks the capability before it
  reads the file, so what is refused is the caller, not the module;
- on the guest (``ubumod1``) the same file loads, and is unloaded again.

It runs only where the guests' units are enabled, which is a runner (a bed that starts them with
itself): the local bed's hosts have no such setting, and one would need a reboot. The answer to
"where are we" is the unit's own state on the hop, read by :func:`require_enabled_units`, never
the kernel's answer to a load: a runner that lost the setting would then skip the very test that
is there to see it. A unit that is not enabled skips the test and the skip says so; a query that
fails or answers nothing fails it. A ``docker exec`` from the runner is outside the setting by
design and is not tried here.

The destination guard (``tests/unit/test_module_destinations.py``) holds this file like any other:
it takes its hosts from ``module_hosts()`` and spells no bed host (the hop comes from the guest
table), so it is on no list of files that load elsewhere on purpose.
"""

import base64
import re
import shlex
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from scripts.lab_health import on_demand
from scripts.render_chaos_guest_seed import GUESTS, module_guests
from tests._fixtures.module_hosts import (
    MODULE_TEST_TIMEOUT_S,
    Sweep,
    loaded_modules,
    module_hosts,
)
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.project_scaffold import make_project
from tests.e2e._otto_subprocess import run_otto
from tests.e2e.cov._kmod_assertions import answer_lines, asking

_HOSTS = module_hosts()
pytestmark = [
    pytest.mark.integration,
    pytest.mark.bed_modules,
    pytest.mark.timeout(MODULE_TEST_TIMEOUT_S),
    pytest.mark.xdist_group("coverage_e2e"),
]

MODULE = "dummy"
"""A module of the guests' own kernel with no dependency and no effect until a device is made."""
COPY = "/tmp/otto-refused-module.ko.zst"
_TECH1 = CHECKOUT_ROOT / "tests" / "_fixtures" / "lab_data" / "tech1"
_REFUSED = re.compile(rf"insmod: .*{re.escape(COPY)}: Operation not permitted")
_CAP_SYS_MODULE = 16
"""The capability's number in ``linux/capability.h``: its bit in ``CapBnd``."""


@pytest.fixture
def project(tmp_path: Path) -> tuple[Path, Path]:
    """Return ``(project, xdir)``: a project with no products over the shared ``tech1`` lab."""
    xdir = tmp_path / "xdir"
    xdir.mkdir()
    made = make_project(
        tmp_path / "project",
        name="module_loading_refused",
        known_hosts=tmp_path / "known_hosts",
        custom_hosts=True,
        extra=(
            f'[[lab.sources]]\nbackend = "jsonnet"\npaths = ["{_TECH1}"]\n\n'
            '[project]\nlab_patterns = [".*"]\n'
        ),
    )
    return made, xdir


def _on(project: tuple[Path, Path], host: str, command: str) -> subprocess.CompletedProcess[str]:
    """Run *command* as root on *host* through ``otto host <id> exec --sudo``."""
    root, xdir = project
    return run_otto(
        ["host", host, "exec", command, "--sudo"],
        xdir=xdir,
        roots=root,
        lab=_HOSTS.lab,
        extra_argv_prefix=["-R"],
        timeout=120,
    )


def _output(project: tuple[Path, Path], host: str, command: str) -> list[str]:
    """What *command* printed on *host*, as root; it must succeed and answer completely."""
    result = _on(project, host, asking(command, host))
    assert result.returncode == 0, (
        f"`{command}` on {host} exited {result.returncode}\n{result.stdout}\n{result.stderr}"
    )
    return answer_lines(result.stdout, host)


def _modules(project: tuple[Path, Path], host: str) -> str:
    return "\n".join(_output(project, host, "cat /proc/modules"))


def _may_load(project: tuple[Path, Path], host: str) -> bool:
    """Whether a root process of a login on *host* has CAP_SYS_MODULE in its bounding set."""
    [line] = _output(project, host, "grep CapBnd /proc/self/status")
    return bool(int(line.split()[1], 16) >> _CAP_SYS_MODULE & 1)


def require_enabled_units(project: tuple[Path, Path]) -> None:
    """Skip where the guests are on demand; fail where the unit cannot be asked.

    The unit file state of the first guest's launcher is read on its hop (``systemctl show`` exits
    0 for every state, so a failure is the query's own): ``enabled`` is a runner's, any other state
    is a bed that starts the guests on demand, where no host has the refusal setting.
    """
    guest = module_guests()[0]
    lines = [
        line
        for line in _output(
            project, guest.hop, f"systemctl show -p UnitFileState --value {guest.unit}"
        )
        if line
    ]
    assert len(lines) == 1, (
        f"the state of {guest.unit} in {guest.hop} was not answered with one line: {lines!r}"
    )
    if on_demand(lines[0]):
        pytest.skip(
            "the module guests are on demand here: this bed's hosts have no refusal setting"
        )


@pytest.fixture(autouse=True)
def runner_units(project: tuple[Path, Path]) -> None:
    """Skip the test where the guests' units are not enabled, before anything is touched."""
    require_enabled_units(project)


@pytest.fixture
def swept(project: tuple[Path, Path]) -> Iterator[tuple[str, str]]:
    """Yield ``(guest, hop)``; afterwards unload the module and remove the copy.

    A module that is loaded already is not this test's: it is refused before anything is
    registered for removal.
    Every step runs whatever an earlier one did, and a module still loaded afterwards fails the
    test (:class:`~tests._fixtures.module_hosts.Sweep`).
    """
    guest = _HOSTS.ids[0]
    hop = next(g.hop for g in GUESTS.values() if g.host_id == guest)
    assert MODULE not in loaded_modules(_modules(project, guest)), (
        f"{MODULE} is loaded on {guest} before the test: it would prove nothing"
    )
    yield guest, hop
    sweep = Sweep()
    sweep.attempt("rmmod", lambda: _on(project, guest, f"rmmod {MODULE} || true"))
    sweep.attempt("rm", lambda: _output(project, hop, f"rm -f {COPY}"))
    sweep.expect_unloaded(guest, (MODULE,), lambda: _modules(project, guest))
    sweep.finish()


def test_a_hosts_systemd_cannot_load_the_module_the_guest_loads(
    project: tuple[Path, Path], swept: tuple[str, str]
) -> None:
    guest, hop = swept
    assert _may_load(project, guest)
    assert not _may_load(project, hop)
    # The kernel's own loader is the whole machine's and keeps the capability: a netem qdisc or an
    # ifb device on the hop still brings its module.
    [helper] = _output(project, hop, "cat /proc/sys/kernel/usermodehelper/bset")
    assert int(helper.split()[0]) >> _CAP_SYS_MODULE & 1, helper
    [path] = _output(project, guest, f"modinfo -n {MODULE}")
    # Short lines: the console log wraps a long one, and only its first piece carries the host.
    encoded = "".join(_output(project, guest, f"base64 -w 40 {shlex.quote(path)}"))
    assert base64.b64decode(encoded), f"{path} on {guest} is empty"
    _output(project, hop, f"printf %s {shlex.quote(encoded)} | base64 -d > {COPY}")

    refused = _on(project, hop, f"insmod {COPY}")
    assert refused.returncode != 0, f"insmod succeeded on {hop}: it must be refused"
    said = " ".join((refused.stdout + refused.stderr).split())
    assert _REFUSED.search(said), (
        f"insmod on {hop} failed, but not for the capability:\n{refused.stdout}\n{refused.stderr}"
    )

    _output(project, guest, f"insmod {shlex.quote(path)}")
    assert MODULE in loaded_modules(_modules(project, guest))
