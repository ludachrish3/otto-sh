"""End-to-end: ``install_dir`` and the kept ``.ko`` on the unix bed (#1647).

Three scenarios, each through the real ``otto run`` verbs against one leased
bed host, each asserting host state read back by a host command:

- a ``shell`` product with ``install_dir`` lands there, not in ``stage_dir``;
  ``otto run cleanup`` removes the file and keeps the directory;
- a ``kmod`` product with ``install_dir`` loads (``/proc/modules``), its
  ``.ko`` stays after ``insmod`` and after ``uninstall``'s ``rmmod``, and
  ``otto run cleanup`` removes it;
- a ``coverage = "module"`` kmod product stages and keeps ``otto_kmodcov.ko``
  (the library, a ``kmodcov`` dev tool with its own ``install_dir``).

Each test drives a throwaway project (the scaffold of ``make_project``) that
points at project5's built modules and the shared ``tech1`` lab data. The
kernel half is built by ``ensure_kmod_artifacts`` when stale.

Every test cleans up after itself through ``otto host exec --sudo``, not
through the verbs under test: a failed run leaves no module loaded and no
file behind. ``otto run cleanup`` runs as ``SHARED_BED_CLEANUP``, without
its lab-wide impairment reset and tunnel reap, because other xdist groups
use the bed at the same time (#1735). The ONE thing left on the host is the
``install_dir`` directory (``/opt/otto-e2e-install``), on purpose: ``otto run
cleanup`` never removes an ``install_dir`` (``/usr/local/bin`` is not otto's),
so the test asserts that the directory survives cleanup and then removes it
itself.

Prerequisites: the shell case needs test1 or test2 of the unix lab. The two module cases run
on the module hosts of ``tests/_fixtures/module_hosts.py`` (test1 and test2 locally, a runner's
module guests when the view names their lab, where nothing of them is leased: the xdist group
below serialises them) with a kernel the build machine has headers for, as the kmod coverage
e2e. The lane that runs the module cases alone needs the view ``modules``; the shell case runs
in the unix lane. Pinned to one xdist group with the other kernel-module
e2es: modules loaded on a bed host are shared state.
"""

import shlex
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests._fixtures._host_pool import lease_unix_host
from tests._fixtures.module_hosts import (
    Sweep,
    loaded_modules,
    module_hosts,
)
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.project_scaffold import make_project
from tests.e2e._otto_subprocess import SHARED_BED_CLEANUP, run_otto
from tests.e2e.cov._kmod_assertions import (
    answer_lines,
    asking,
    host_output_lines,
    require_module_hosts_on_the_built_kernel,
)
from tests.e2e.cov._project5_build import BUILD, DEMO_SRC, KMODCOV, ensure_kmod_artifacts

pytestmark = [pytest.mark.integration, pytest.mark.xdist_group("coverage_e2e")]

_LAB = "unix"
_SHELL_HOSTS = ("test1", "test2")
"""The unix hosts the shell case leases; the module cases take theirs from ``module_hosts``."""

INSTALL_DIR = "/opt/otto-e2e-install"
"""Unique to this module; kept by ``otto run cleanup`` by design, removed here."""
STAGE_DIR = "/tmp/otto-e2e-install-stage"
KMOD = "otto_kmod_demo"
LIBRARY = "otto_kmodcov"
SHELL_FILE = "otto-e2e-install-tool.sh"

_TECH1 = CHECKOUT_ROOT / "tests" / "_fixtures" / "lab_data" / "tech1"
_SHELL_PRODUCT = """\
[[products]]
name = "e2e_install_tool"
kind = "shell"
artifact = "{artifact}"
stage_dir = "{stage}"
install_dir = "{install}"
check = "test -x {install}/{file}"
uninstall = "true"
match = {{ id = "{host}" }}
"""
_KMOD_PRODUCT = """\
[[products]]
name = "{kmod}"
kind = "kmod"
artifact = "{artifact}"
stage_dir = "{stage}"
install_dir = "{install}"
coverage = "module"
cov_dir = "/var/cov/{kmod}"
match = {{ id = "{host}" }}

[[dev_tools]]
name = "{library}"
kind = "kmodcov"
artifact = "{library_artifact}"
source = "{source}"
stage_dir = "{stage}"
{library_install_line}
match = {{ id = "{host}" }}

[coverage]
hosts = "{host}"
"""
"""The demo is built instrumented (project5's build.sh has no plain build), so it only loads
with ``otto_kmodcov`` resident: ``coverage = "module"`` plus the library tool. Whether the
library has an ``install_dir`` of its own is the one thing the two kmod tests vary."""


@pytest.fixture(scope="module")
def built_modules(tmp_path_factory) -> None:
    """Build the kernel-module half when stale, as the kmod coverage e2e does."""
    ensure_kmod_artifacts(tmp_path_factory)


@pytest.fixture
def host_id() -> Iterator[str]:
    """Lease one unix host for the shell case."""
    with lease_unix_host(_SHELL_HOSTS) as element:
        yield element


@pytest.fixture
def module_host_id() -> Iterator[str]:
    """The host a module case drives: leased on the local bed, the first guest on a runner.

    A runner's guests are leased by nobody, as the other single guests of the bed are not
    (``tests/e2e/chaos/conftest.py``): the module-wide xdist group runs one case at a time.
    """
    hosts = module_hosts()
    if hosts.guests:
        yield hosts.ids[0]
    else:
        with lease_unix_host(hosts.ids) as element:
            yield element


def _lab_of(host: str) -> str:
    """The lab *host* is driven in: the module hosts' own, else the unix lab."""
    hosts = module_hosts()
    return hosts.lab if host in hosts.ids else _LAB


def _otto(
    project: Path, xdir: Path, *argv: str, timeout: int = 300, lab: str = _LAB
) -> subprocess.CompletedProcess[str]:
    """Run ``otto -R --lab <lab> <argv>`` against *project*; the result is the caller's to judge."""
    return run_otto(
        list(argv),
        xdir=xdir,
        roots=project,
        lab=lab,
        extra_argv_prefix=["-R"],
        timeout=timeout,
    )


def _otto_ok(project: Path, xdir: Path, *argv: str, lab: str = _LAB) -> None:
    result = _otto(project, xdir, *argv, lab=lab)
    assert result.returncode == 0, (
        f"otto --lab {lab} {' '.join(argv)} exited {result.returncode}\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )


def _on_host(
    project: Path, xdir: Path, host: str, command: str
) -> subprocess.CompletedProcess[str]:
    """Run *command* as root on *host* through ``otto host <id> exec --sudo``."""
    return _otto(
        project, xdir, "host", host, "exec", command, "--sudo", timeout=120, lab=_lab_of(host)
    )


def _exists(project: Path, xdir: Path, host: str, path: str) -> bool:
    """Whether *path* exists on *host*; a failure of the probe itself is an error, not "absent"."""
    result = _on_host(
        project,
        xdir,
        host,
        f"if test -e {shlex.quote(path)}; then printf '%s%s\\n' PRE SENT; "
        "else printf '%s%s\\n' AB SENT; fi",
    )
    assert result.returncode == 0, (
        f"probe of {path} on {host} failed:\n{result.stdout}\n{result.stderr}"
    )
    # Exact lines, and sentinels the command text does not spell whole, so an echo of the
    # command can never read as an answer.
    lines = host_output_lines(result.stdout)
    assert ("PRESENT" in lines) != ("ABSENT" in lines), result.stdout
    return "PRESENT" in lines


def _modules_text(project: Path, xdir: Path, host: str) -> str:
    """``/proc/modules`` on *host*."""
    result = _on_host(project, xdir, host, asking("cat /proc/modules", host))
    assert result.returncode == 0, f"/proc/modules on {host}:\n{result.stdout}\n{result.stderr}"
    # Only the lines `host` itself answered, with its end marker: anything else is no answer.
    return "\n".join(answer_lines(result.stdout, host))


def _loaded(project: Path, xdir: Path, host: str, module: str) -> bool:
    """Whether *module* is in ``/proc/modules`` on *host*."""
    return module in loaded_modules(_modules_text(project, xdir, host))


def _kmod_entries(host: str, *, library_in_install_dir: bool) -> str:
    """The kmod product and the library tool it loads, for *host*; see :data:`_KMOD_PRODUCT`."""
    return _KMOD_PRODUCT.format(
        kmod=KMOD,
        artifact=DEMO_SRC / f"{KMOD}.ko",
        library=LIBRARY,
        library_artifact=BUILD / "lib" / f"{LIBRARY}.ko",
        source=KMODCOV,
        stage=STAGE_DIR,
        install=INSTALL_DIR,
        library_install_line=f'install_dir = "{INSTALL_DIR}"' if library_in_install_dir else "",
        host=host,
    )


def _scaffold(tmp_path: Path, extra: str, files: dict[str, str] | None = None) -> Path:
    """The throwaway project: the shared ``tech1`` lab plus the entries in *extra*."""
    return make_project(
        tmp_path / "project",
        name="install_dir_e2e",
        known_hosts=tmp_path / "known_hosts",
        custom_hosts=True,
        extra=(
            f'[[lab.sources]]\nbackend = "jsonnet"\npaths = ["{_TECH1}"]\n\n'
            f'[project]\nlab_patterns = [".*"]\n\n{extra}'
        ),
        files=files,
    )


def _sweep(
    sweeper: Path, xdir: Path, host_id: str, commands: list[str], modules: tuple[str, ...] = ()
) -> list[str]:
    """Run every command through ``host exec --sudo``, whatever an earlier one did.

    Returns what went wrong, as :class:`~tests._fixtures.module_hosts.Sweep` collects it: a
    command that raised, a failed ``rm`` (an absent module is fine, so an ``rmmod`` that fails is
    not an error), and, when *modules* are named, each one the host then still shows loaded.
    """
    sweep = Sweep()
    for command in commands:

        def step(command: str = command) -> None:
            result = _on_host(sweeper, xdir, host_id, command)
            if command.startswith("rm ") and result.returncode != 0:
                raise RuntimeError(f"exited {result.returncode}: {result.stderr}")

        sweep.attempt(repr(command), step)
    if modules:
        sweep.expect_unloaded(host_id, modules, lambda: _modules_text(sweeper, xdir, host_id))
    return sweep.errors


def _sweeper(tmp_path: Path) -> tuple[Path, Path]:
    """Return ``(sweeper project, xdir)``: a minimal project (no products) the sweep runs in."""
    xdir = tmp_path / "xdir"
    xdir.mkdir()
    sweeper = make_project(
        tmp_path / "sweeper",
        name="install_dir_sweeper",
        known_hosts=tmp_path / "known_hosts",
        custom_hosts=True,
        extra=(
            f'[[lab.sources]]\nbackend = "jsonnet"\npaths = ["{_TECH1}"]\n\n'
            '[project]\nlab_patterns = [".*"]\n'
        ),
    )
    return sweeper, xdir


def _fail_on(host_id: str, errors: list[str]) -> None:
    if errors:
        pytest.fail("bed sweep left state behind on " + host_id + ":\n" + "\n".join(errors))


@pytest.fixture
def swept(tmp_path: Path, host_id: str) -> Iterator[tuple[Path, Path]]:
    """Yield ``(sweeper project, xdir)``; on the way out, remove what the test left on the host.

    Teardown runs through ``host exec --sudo`` (never the verbs under test) and
    does not assert: it must run to the end whether the test passed or not.
    It uses a minimal project (no products) so it cannot depend on the one the
    test wrote. It unloads no module: a test that loads one takes ``swept_modules``.
    """
    sweeper, xdir = _sweeper(tmp_path)
    yield sweeper, xdir
    _fail_on(host_id, _sweep(sweeper, xdir, host_id, [f"rm -rf {INSTALL_DIR} {STAGE_DIR}"]))


@pytest.fixture(scope="module")
def module_kernel_checked(tmp_path_factory: pytest.TempPathFactory) -> None:
    """Before the first load of this file's module cases: each module host runs the built kernel."""
    sweeper, xdir = _sweeper(tmp_path_factory.mktemp("kernel_check"))
    lab = module_hosts().lab
    require_module_hosts_on_the_built_kernel(
        lambda host_id, argv: _otto(sweeper, xdir, "host", host_id, *argv, timeout=120, lab=lab),
        module_hosts(),
    )


@pytest.fixture
def swept_modules(tmp_path: Path, module_host_id: str) -> Iterator[tuple[Path, Path]]:
    """``swept`` for a test that loads kernel modules, on the module host.

    Registered before the case's first change. Teardown removes the modules first, then
    ``/var/cov/<module>``, then the install and stage directories, so a module is never loaded
    from a vanished file; every removal is tried, and the host is then asked whether the modules
    are gone: one still loaded, or a host that cannot be asked, fails the case.
    """
    sweeper, xdir = _sweeper(tmp_path)
    yield sweeper, xdir
    # This case answers for the two modules it loads; another suite's resident module is not its.
    modules = (KMOD, LIBRARY)
    commands = [
        *(f"rmmod {module}" for module in modules),
        f"rm -rf /var/cov/{KMOD}",
        f"rm -rf {INSTALL_DIR} {STAGE_DIR}",
    ]
    _fail_on(module_host_id, _sweep(sweeper, xdir, module_host_id, commands, modules))


def test_shell_product_installs_into_install_dir_and_cleanup_keeps_the_directory(
    tmp_path: Path, host_id: str, swept: tuple[Path, Path]
) -> None:
    """The file lands in ``install_dir``, not ``stage_dir``; cleanup removes the file only."""
    sweeper, xdir = swept
    project = _scaffold(
        tmp_path,
        _SHELL_PRODUCT.format(
            artifact=f"src/{SHELL_FILE}",
            stage=STAGE_DIR,
            install=INSTALL_DIR,
            file=SHELL_FILE,
            host=host_id,
        ),
        files={f"src/{SHELL_FILE}": "#!/bin/sh\necho otto-e2e-install\n"},
    )
    (project / "src" / SHELL_FILE).chmod(0o755)
    final = f"{INSTALL_DIR}/{SHELL_FILE}"

    _otto_ok(project, xdir, "run", "install")

    assert _exists(sweeper, xdir, host_id, final), f"{final} missing after install"
    assert not _exists(sweeper, xdir, host_id, f"{STAGE_DIR}/{SHELL_FILE}"), (
        "the file is still in stage_dir: staging copies, the move must take it"
    )

    _otto_ok(project, xdir, *SHARED_BED_CLEANUP)

    assert not _exists(sweeper, xdir, host_id, final), f"cleanup left {final}"
    assert _exists(sweeper, xdir, host_id, INSTALL_DIR), (
        "cleanup removed the install_dir directory: it is the user's, never otto's"
    )


@pytest.mark.bed_modules
def test_kmod_product_loads_from_install_dir_and_keeps_its_ko(
    built_modules: None,
    module_kernel_checked: None,
    tmp_path: Path,
    module_host_id: str,
    swept_modules: tuple[Path, Path],
) -> None:
    """``insmod`` runs on the file in ``install_dir``; the ``.ko`` outlives load and uninstall.

    The demo needs ``otto_kmodcov`` (it is built instrumented), declared without an
    ``install_dir`` so this test isolates the product's own.
    """
    sweeper, xdir = swept_modules
    lab = module_hosts().lab
    project = _scaffold(
        tmp_path,
        _kmod_entries(module_host_id, library_in_install_dir=False),
    )
    final = f"{INSTALL_DIR}/{KMOD}.ko"
    library_stage = f"{STAGE_DIR}/{LIBRARY}.ko"  # the library has no install_dir here

    _otto_ok(project, xdir, "run", "install", lab=lab)

    assert _loaded(sweeper, xdir, module_host_id, KMOD), (
        f"{KMOD} not in /proc/modules after install"
    )
    assert _exists(sweeper, xdir, module_host_id, final), "the .ko was deleted after insmod"

    _otto_ok(project, xdir, "run", "uninstall", lab=lab)

    assert not _loaded(sweeper, xdir, module_host_id, KMOD), f"{KMOD} still loaded after uninstall"
    assert _exists(sweeper, xdir, module_host_id, final), (
        "uninstall removed the .ko: it only unloads"
    )

    _otto_ok(project, xdir, *SHARED_BED_CLEANUP, lab=lab)

    assert not _exists(sweeper, xdir, module_host_id, final), f"cleanup left {final}"
    assert not _exists(sweeper, xdir, module_host_id, library_stage), (
        f"cleanup left {library_stage}"
    )
    assert _exists(sweeper, xdir, module_host_id, INSTALL_DIR), (
        "cleanup removed the install_dir directory"
    )


@pytest.mark.bed_modules
def test_module_coverage_stages_and_keeps_the_library(
    built_modules: None,
    module_kernel_checked: None,
    tmp_path: Path,
    module_host_id: str,
    swept_modules: tuple[Path, Path],
) -> None:
    """``coverage = "module"`` loads ``otto_kmodcov.ko`` from its install and does not delete it."""
    sweeper, xdir = swept_modules
    lab = module_hosts().lab
    project = _scaffold(
        tmp_path,
        _kmod_entries(module_host_id, library_in_install_dir=True),
    )
    demo_ko = f"{INSTALL_DIR}/{KMOD}.ko"
    library_ko = f"{INSTALL_DIR}/{LIBRARY}.ko"

    _otto_ok(project, xdir, "run", "install", lab=lab)

    assert _loaded(sweeper, xdir, module_host_id, LIBRARY), (
        f"{LIBRARY} not loaded: the demo needs it"
    )
    assert _loaded(sweeper, xdir, module_host_id, KMOD), (
        f"{KMOD} not in /proc/modules after install"
    )
    assert _exists(sweeper, xdir, module_host_id, library_ko), (
        "the library's .ko was deleted after insmod"
    )
    assert _exists(sweeper, xdir, module_host_id, demo_ko), (
        "the demo's .ko was deleted after insmod"
    )

    _otto_ok(project, xdir, "run", "uninstall", lab=lab)
    _otto_ok(project, xdir, "run", "uninstall-tools", lab=lab)

    assert not _loaded(sweeper, xdir, module_host_id, LIBRARY), (
        f"{LIBRARY} still loaded after uninstall-tools"
    )
    assert _exists(sweeper, xdir, module_host_id, library_ko), (
        "uninstall-tools removed the library's .ko"
    )
    assert _exists(sweeper, xdir, module_host_id, demo_ko), "uninstall removed the demo's .ko"

    _otto_ok(project, xdir, *SHARED_BED_CLEANUP, lab=lab)

    for ko in (library_ko, demo_ko):
        assert not _exists(sweeper, xdir, module_host_id, ko), f"cleanup left {ko}"
