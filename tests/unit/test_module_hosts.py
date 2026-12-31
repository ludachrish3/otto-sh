"""The one definition of the module hosts (``tests/_fixtures/module_hosts.py``) and what reads it.

Pinned here: that every view gets the module guests, their kernel and the headers' build tree; that
a child process, whose environment is built from scratch, computes the same answer itself; the
check that the guests are up and the headers unpacked, which says what to run when they are not;
the kernel check a suite makes before it loads anything; and that project5's three host
selections agree and never reach ``test1`` or ``test2``, which are the guests' hops and members of
their lab.
"""

import asyncio
import os
import re
import shlex
import subprocess
import sys
from types import SimpleNamespace

import pytest
import tomli

from otto.declared import host_matches
from otto.host.remote_host import make_host_id
from scripts.bed import kernel_headers
from scripts.bed.ubuntu_ready import Answer
from scripts.render_chaos_guest_seed import module_guests
from tests._fixtures.lab_hosts import host_in, hosts_by_lab
from tests._fixtures.labdata import flat_hosts
from tests._fixtures.module_hosts import (
    DEMO_MODULES,
    CleanupError,
    GuestsNotReadyError,
    ModuleHosts,
    Sweep,
    check_kernel_releases,
    loaded_modules,
    module_hosts,
    require_guests,
    require_kernel_release,
)
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.e2e._otto_subprocess import PROJECT5, otto_subprocess_env
from tests.e2e.cov import _kmod_assertions as kmod_assertions
from tests.e2e.cov import test_kmod_coverage_e2e as cov_e2e
from tests.e2e.host import test_install_dir_e2e as install_dir
from tests.e2e.host import test_module_loading_refused_e2e as refused_e2e

LAUNCHED = module_guests()
GUEST_LAB = LAUNCHED[0].lab
GUEST_IDS = tuple(g.host_id for g in LAUNCHED)


def _lab_members(lab: str) -> set[str]:
    """The host ids the lab file puts in *lab*."""
    return {
        make_host_id(h["element"], h.get("board"), h.get("slot"))
        for h in flat_hosts("tech1", with_labs=True)
        if lab in h.get("labs", [])
    }


# ---- the view decides ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "environ",
    [
        {},
        {"BED_LABS": ""},
        {"BED_LABS": "unix"},
        {"BED_LABS": "unix,busybox"},
        {"BED_LABS": "guests"},
        {"BED_LABS": "modules"},
        {"BED_LABS": "unix,modules"},
        {"BED_LABS": "modules,unix"},
    ],
    ids=["unset", "empty", "unix", "unix-busybox", "other-lab", "modules", "unix-modules", "both"],
)
def test_every_view_gives_the_guests_their_kernel_and_headers(environ, monkeypatch):
    monkeypatch.delenv("BED_LABS", raising=False)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    hosts = module_hosts()
    release = LAUNCHED[0].kernel_release
    assert hosts.lab == GUEST_LAB
    assert hosts.ids == GUEST_IDS
    assert hosts.kernel_release == release
    assert hosts.arch == os.uname().machine
    assert hosts.build_tree == kernel_headers.build_tree()
    assert hosts.build_tree.name == f"linux-headers-{release}"
    assert set(hosts.ids) <= _lab_members(hosts.lab)
    assert not hasattr(hosts, "guests")


def test_the_guests_are_never_a_bed_host():
    assert set(module_hosts().ids).isdisjoint({"test1", "test2", "test3", "test4"})


def test_the_guests_run_one_kernel():
    assert len({g.kernel_release for g in LAUNCHED}) == 1


# ---- the child process ---------------------------------------------------------------------


def test_an_old_definition_in_the_environment_changes_nothing(monkeypatch):
    old = (
        '{"lab": "unix", "ids": ["test1", "test2"], "kernel_release": "1", "arch": "x",'
        ' "build_tree": "/"}'
    )
    monkeypatch.setenv("BED_MODULE_HOSTS", old)
    hosts = module_hosts()
    assert hosts.lab == GUEST_LAB
    assert hosts.ids == GUEST_IDS


def test_the_pattern_matches_exactly_the_ids():
    hosts = module_hosts()
    assert [i for i in (*GUEST_IDS, "test1", "test3") if hosts.pattern.fullmatch(i)] == [*GUEST_IDS]


_CHILD = (sys.executable, "-I", "-B", "-c")
"""``-I`` ignores the variable that keeps bytecode out of the checkout; ``-B`` writes none."""

_CHILD_SCRIPT = """
import sys
sys.path.insert(0, {root!r})
from tests._fixtures.module_hosts import module_hosts
h = module_hosts()
print(h.lab, *h.ids, h.kernel_release)
"""


def _child(extra_env: "dict[str, str]") -> "list[str]":
    """Start a real child with the environment ``otto test`` is started with; what it chose."""
    env = otto_subprocess_env(roots=None, extra_env=extra_env)
    out = subprocess.run(
        [*_CHILD, _CHILD_SCRIPT.format(root=str(CHECKOUT_ROOT))],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    return out.stdout.split()


def test_a_real_child_computes_the_same_definition_itself():
    parent = module_hosts()
    assert parent.lab == GUEST_LAB
    # Built from scratch, the child has no BED_LABS and no variable from the parent: the guest
    # table decides, so it decides alike. (Its cache home may differ, so the tree is not compared.)
    assert _child({}) == [parent.lab, *parent.ids, parent.kernel_release]


# ---- the check before anything is loaded ---------------------------------------------------

_HOSTS = ModuleHosts("modules", ("a-qemu", "b-qemu"), "6.8.0-147-generic", "x86_64", PROJECT5)


def test_hosts_on_the_definitions_kernel_pass():
    check_kernel_releases(_HOSTS, {"a-qemu": "6.8.0-147-generic", "b-qemu": "6.8.0-147-generic\n"})


def test_a_host_on_another_kernel_is_refused_naming_host_both_releases_and_the_fix():
    found = {"a-qemu": "6.8.0-147-generic", "b-qemu": "6.8.0-86-generic"}
    with pytest.raises(RuntimeError) as refused:
        check_kernel_releases(_HOSTS, found)
    message = str(refused.value)
    assert "b-qemu" in message
    assert "a-qemu" not in message
    assert "6.8.0-86-generic" in message
    assert "6.8.0-147-generic" in message
    assert "Nothing was loaded" in message
    assert "Bring b-qemu up on 6.8.0-147-generic" in message


def test_a_host_nobody_asked_is_refused():
    with pytest.raises(RuntimeError, match="b-qemu"):
        check_kernel_releases(_HOSTS, {"a-qemu": "6.8.0-147-generic"})


class _Machine:
    def __init__(self, host_id: str, output: str, ok: bool = True) -> None:
        self.id = host_id
        self.asked: list[str] = []
        self._answer = SimpleNamespace(is_ok=ok, only=SimpleNamespace(output=output))

    async def run(self, command: str) -> SimpleNamespace:
        self.asked.append(command)
        return self._answer


def test_every_host_is_asked_its_own_release():
    machines = [
        _Machine("a-qemu", "6.8.0-147-generic\n"),
        _Machine("b-qemu", "6.8.0-147-generic\n"),
    ]
    asyncio.run(require_kernel_release(_HOSTS, machines))
    assert [m.asked for m in machines] == [["uname -r"], ["uname -r"]]


def test_the_second_host_on_another_kernel_stops_the_run():
    machines = [_Machine("a-qemu", "6.8.0-147-generic\n"), _Machine("b-qemu", "6.8.0-86-generic\n")]
    with pytest.raises(RuntimeError, match=r"host b-qemu runs kernel '6\.8\.0-86-generic'"):
        asyncio.run(require_kernel_release(_HOSTS, machines))


def test_a_host_that_cannot_be_asked_stops_the_run():
    machines = [_Machine("a-qemu", "", ok=False), _Machine("b-qemu", "6.8.0-147-generic\n")]
    with pytest.raises(RuntimeError, match="could not ask host a-qemu"):
        asyncio.run(require_kernel_release(_HOSTS, machines))


# ---- project5's three selections -----------------------------------------------------------

_SETTINGS = tomli.loads((PROJECT5 / ".otto" / "settings.toml").read_text())
_KMOD_PRODUCTS = {"otto_kmod_demo", "otto_kmod_demo2"}


def _names(entries: "list[dict]", host_id: str, lab: str) -> set[str]:
    """The names of the entries whose match holds for *host_id* as the loader builds it in *lab*."""
    host = host_in(host_id, lab)
    return {e["name"] for e in entries if host_matches(e.get("match", {}), host)}


def _selected(host_id: str, lab: str) -> "tuple[set[str], set[str], bool]":
    """What project5 puts on one host: kmod products, dev tools, and whether coverage walks it."""
    products = _names(_SETTINGS["products"], host_id, lab) & _KMOD_PRODUCTS
    tools = _names(_SETTINGS["dev_tools"], host_id, lab)
    walked = re.fullmatch(_SETTINGS["coverage"]["hosts"], host_id) is not None
    return products, tools, walked


def test_the_guests_get_both_products_the_library_and_coverage():
    hosts = module_hosts()
    for host_id in hosts.ids:
        assert _selected(host_id, hosts.lab) == (_KMOD_PRODUCTS, {"otto_kmodcov"}, True), host_id


def test_only_the_guests_get_a_module_in_their_lab():
    hosts = module_hosts()
    loaded = {
        host_id
        for host_id in _lab_members(hosts.lab)
        if _selected(host_id, hosts.lab)[0] or _selected(host_id, hosts.lab)[1]
    }
    assert loaded == set(hosts.ids)


def test_no_bed_host_gets_a_module_in_any_lab_and_is_not_walked_for_one():
    for lab, hosts in sorted(hosts_by_lab().items()):
        for host in hosts:
            if host.id in ("test1", "test2", "test3", "test4"):
                assert _selected(host.id, lab)[:2] == (set(), set()), (lab, host.id)
    assert not re.fullmatch(_SETTINGS["coverage"]["hosts"], "test4")
    for hop in (g.hop for g in LAUNCHED):
        assert hop in _lab_members(GUEST_LAB)
        assert re.fullmatch(_SETTINGS["coverage"]["hosts"], hop) is None, hop


def test_in_every_lab_the_products_and_the_library_go_to_the_same_hosts():
    """otto refuses a host with a module product and no library, so the selections must agree."""
    labs = {lab for h in flat_hosts("tech1", with_labs=True) for lab in h.get("labs", [])}
    for lab in sorted(labs):
        for host_id in sorted(_lab_members(lab)):
            products, tools, _ = _selected(host_id, lab)
            assert bool(products) == bool(tools), (lab, host_id)
            assert products in (set(), _KMOD_PRODUCTS), (lab, host_id)


# ---- the guests keep nothing ---------------------------------------------------------------


def test_the_listing_of_loaded_modules_names_each_first_word():
    listing = "otto_kmod_demo 16384 1 otto_kmodcov, Live 0x0\n\notto_kmodcov 20480 1 - Live 0x1\n"
    assert loaded_modules(listing) == {"otto_kmod_demo", "otto_kmodcov"}
    assert loaded_modules("") == set()


def test_a_sweep_tries_every_step_and_then_says_everything_that_failed():
    ran: list[str] = []

    def failing() -> None:
        ran.append("first")
        raise RuntimeError("no log to collect")

    sweep = Sweep()
    sweep.attempt("collect the log", failing)
    sweep.attempt("remove the module", lambda: ran.append("second"))
    sweep.expect_unloaded("h1", DEMO_MODULES, lambda: "otto_kmodcov 1 0 - Live 0x0\n")
    assert ran == ["first", "second"]
    with pytest.raises(CleanupError) as left:
        sweep.finish()
    assert "collect the log" in str(left.value)
    assert "h1: module otto_kmodcov is still loaded" in str(left.value)
    assert "remove the module" not in str(left.value)


def test_a_module_that_was_already_absent_is_fine():
    sweep = Sweep()
    sweep.expect_unloaded("h1", DEMO_MODULES, lambda: "nfsd 1 0 - Live 0x0\n")
    sweep.finish()


def test_a_host_that_cannot_be_asked_fails_the_clean_up():
    def refuse() -> str:
        raise OSError("connection lost")

    sweep = Sweep()
    sweep.expect_unloaded("h1", DEMO_MODULES, refuse)
    with pytest.raises(CleanupError, match="h1: could not be asked"):
        sweep.finish()


def test_the_event_loop_forms_judge_the_same_way():
    async def listing() -> str:
        return "otto_kmod_demo 1 0 - Live 0x0\n"

    async def broken() -> None:
        raise RuntimeError("hauling logs failed")

    async def run() -> Sweep:
        sweep = Sweep()
        await sweep.attempt_async("haul logs", broken())
        await sweep.expect_unloaded_async("h2", DEMO_MODULES, listing)
        return sweep

    sweep = asyncio.run(run())
    assert len(sweep.errors) == 2
    assert "haul logs" in sweep.errors[0]
    assert "h2: module otto_kmod_demo is still loaded" in sweep.errors[1]


# ---- the same rules through the ``otto host`` verbs -----------------------------------------


def _log(label: str, *lines: str) -> str:
    """What otto's console log prints for a ``host exec`` whose command printed *lines*."""
    echo = f"INFO     @{label}   | the command\n"
    return echo + "".join(f"INFO     @{label} > | {line}\n" for line in lines)


def test_the_output_of_a_command_is_read_from_otto_log_lines_only():
    assert kmod_assertions.host_output_lines(_log("a", "6.8.0-147-generic")) == [
        "6.8.0-147-generic"
    ]


def _answer(base: str, host_id: str, lines: "list[str]", label: "str | None" = None) -> str:
    """The log of ``host exec <asking(base)>`` that printed *lines* and then the end marker."""
    marker = kmod_assertions.asking(base, host_id).split(" && echo ")[1]
    return _log(label or host_id, *lines, marker)


class _Otto:
    """A stand-in for ``otto host <id> <argv>``: records each call, answers from a table."""

    def __init__(
        self,
        modules: str = "",
        fail: "tuple[str, ...]" = (),
        release: str = "",
        unfinished: bool = False,
        elsewhere: "list[str] | None" = None,
    ):
        self.calls: list[tuple[str, list[str]]] = []
        self.modules, self.fail, self.release = modules, fail, release
        self.unfinished, self.elsewhere = unfinished, elsewhere or []

    def __call__(self, host_id: str, argv: "list[str]") -> subprocess.CompletedProcess:
        self.calls.append((host_id, argv))
        if argv[0] in self.fail:
            return subprocess.CompletedProcess(argv, 1, "", "refused")
        if argv[0] == "exec":
            base = argv[1].split(" && echo ")[0]
            lines = {"cat /proc/modules": self.modules.split("|"), "uname -r": [self.release]}[base]
            if self.unfinished:
                return subprocess.CompletedProcess(argv, 0, _log(host_id, *lines), "")
            stray = _log("another-host", *self.elsewhere)
            return subprocess.CompletedProcess(argv, 0, stray + _answer(base, host_id, lines), "")
        return subprocess.CompletedProcess(argv, 0, "", "")


_GUESTS = ModuleHosts("modules", ("g1", "g2"), "6.8.0-147-generic", "x86_64", PROJECT5)
_ASKED = "exec"


def test_an_answer_is_the_asked_hosts_lines_before_its_own_end_marker():
    out = _log("other", "otto_kmod_demo 1 0 - Live 0x0") + _answer(
        "cat /proc/modules", "g1", ["a 1"]
    )
    assert kmod_assertions.answer_lines(out, "g1") == ["a 1"]


def test_an_answer_is_read_from_a_host_whose_name_holds_a_space():
    """A guest's id is ``ubumod1-qemu`` and its name, which the log shows, ``ubumod1 qemu``."""
    out = _answer("uname -r", "ubumod1-qemu", ["6.8.0-147-generic"], label="ubumod1 qemu")
    assert kmod_assertions.answer_lines(out, "ubumod1-qemu") == ["6.8.0-147-generic"]


@pytest.mark.parametrize(
    "stdout",
    [
        "",
        _log("g1", "nfsd 1 0 - Live 0x0"),
        _answer("cat /proc/modules", "g2", ["nfsd 1 0 - Live 0x0"]),
    ],
    ids=["nothing", "no-marker", "another-hosts-marker"],
)
def test_output_without_the_asked_hosts_marker_is_no_answer(stdout):
    with pytest.raises(RuntimeError, match="no complete answer from g1"):
        kmod_assertions.answer_lines(stdout, "g1")


def test_the_release_is_asked_of_every_host_through_otto():
    otto = _Otto(release="6.8.0-147-generic")
    kmod_assertions.require_module_hosts_on_the_built_kernel(otto, _GUESTS)
    assert [c[0] for c in otto.calls] == ["g1", "g2"]
    with pytest.raises(RuntimeError, match=r"g1 runs kernel '6\.8\.0-86-generic'"):
        kmod_assertions.require_module_hosts_on_the_built_kernel(
            _Otto(release="6.8.0-86-generic"), _GUESTS
        )


_MODS = ("otto_kmod_demo", "otto_kmodcov")


def _asks(argv: "list[str]") -> bool:
    return argv[0] == _ASKED


def test_a_guests_clean_up_runs_its_steps_in_order_then_cleanup_the_clean_check_and_asks_the_host():
    otto = _Otto(modules="nfsd 1 0 - Live 0x0")
    steps = [["uninstall"], ["uninstall-dev-tools"], ["remove-coverage-dirs"]]
    kmod_assertions.settle_through_otto(otto, "g1", steps, _MODS)
    assert [c for c in otto.calls if not _asks(c[1])] == [
        *(("g1", s) for s in steps),
        ("g1", ["cleanup"]),
        ("g1", ["is-clean"]),
    ]
    assert otto.calls[-1][1][0] == _ASKED
    assert otto.calls[-1][1][1].startswith("cat /proc/modules")


def test_a_failed_step_does_not_stop_the_rest_and_fails_the_clean_up_at_the_end():
    otto = _Otto(modules="otto_kmod_demo 1 0 - Live 0x0", fail=("uninstall",))
    steps = [["uninstall"], ["uninstall-dev-tools"], ["remove-coverage-dirs"]]
    with pytest.raises(CleanupError) as left:
        kmod_assertions.settle_through_otto(otto, "g1", steps, _MODS)
    assert [argv[0] for _, argv in otto.calls] == [
        *(s[0] for s in steps),
        "cleanup",
        "is-clean",
        "exec",
    ]
    assert "g1: uninstall" in str(left.value)
    assert "module otto_kmod_demo is still loaded" in str(left.value)


def test_a_case_answers_only_for_the_modules_it_loads():
    resident = "otto_kmod_demo2 1 0 - Live 0x0"  # someone else's, not in this case's list
    kmod_assertions.settle_through_otto(
        _Otto(modules=resident), "g1", [], ("otto_kmod_demo", "otto_kmodcov")
    )
    with pytest.raises(CleanupError, match="module otto_kmod_demo2 is still loaded"):
        kmod_assertions.settle_through_otto(_Otto(modules=resident), "g1", [], ("otto_kmod_demo2",))


def test_an_unfinished_answer_is_an_error_not_nothing_loaded():
    with pytest.raises(CleanupError, match="g1: could not be asked what is loaded"):
        kmod_assertions.settle_through_otto(_Otto(unfinished=True), "g1", [], _MODS)


def test_another_hosts_lines_are_not_this_hosts_modules():
    otto = _Otto(modules="nfsd 1 0 - Live 0x0", elsewhere=["otto_kmod_demo 1 0 - Live 0x0"])
    kmod_assertions.settle_through_otto(otto, "g1", [], _MODS)


def test_guests_are_cleaned_after_a_run():
    otto = _Otto(modules="nfsd 1 0 - Live 0x0")
    kmod_assertions.leave_guests_clean(otto, _GUESTS)
    assert [(h, argv[0]) for h, argv in otto.calls] == [
        ("g1", "cleanup"),
        ("g1", "is-clean"),
        ("g1", "exec"),
        ("g2", "cleanup"),
        ("g2", "is-clean"),
        ("g2", "exec"),
    ]


def test_every_guest_is_cleaned_even_when_the_first_cannot_be():
    otto = _Otto(modules="nfsd 1 0 - Live 0x0", fail=("cleanup",))
    with pytest.raises(CleanupError, match="g1: cleanup"):
        kmod_assertions.leave_guests_clean(otto, _GUESTS)
    assert {h for h, _ in otto.calls} == {"g1", "g2"}


# ---- the commands the suites really build carry the module hosts' lab ------------------------


class _Run:
    """A stand-in for ``run_otto``: records the lab and environment of each command it is given."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.loaded: set[str] = set()
        self.files: set[str] = set()

    def __call__(self, argv, **kwargs):
        argv = list(argv)
        self.calls.append({"argv": argv, **kwargs})
        out = ""
        if argv[:2] == ["run", "install"]:
            self.loaded |= {install_dir.KMOD, install_dir.LIBRARY}
            self.files |= {
                install_dir.INSTALL_DIR,
                f"{install_dir.INSTALL_DIR}/{install_dir.KMOD}.ko",
                f"{install_dir.STAGE_DIR}/{install_dir.LIBRARY}.ko",
                f"{install_dir.INSTALL_DIR}/{install_dir.LIBRARY}.ko",
            }
        elif argv[:2] == ["run", "uninstall"]:
            self.loaded.discard(install_dir.KMOD)
        elif argv[:2] == ["run", "uninstall-tools"]:
            self.loaded.discard(install_dir.LIBRARY)
        elif argv[:2] == ["run", "cleanup"]:
            self.files &= {install_dir.INSTALL_DIR}
        elif argv[0] == "host" and argv[2] == "exec":
            command, host = argv[3], argv[1]
            if "cat /proc/modules" in command:
                marker = command.split(" && echo ")[1]
                listing = [f"{name} 1 0 - Live 0x0" for name in sorted(self.loaded)]
                out = _log(host, *listing, marker)
            elif command.startswith("if test -e"):
                path = shlex.split(command)[3].rstrip(";")
                out = _log(host, "PRESENT" if path in self.files else "ABSENT")
            elif command.startswith("rmmod "):
                self.loaded.discard(command.split()[1])
        return subprocess.CompletedProcess(argv, 0, out, "")


@pytest.fixture
def guest_bed():
    return module_hosts()


module_host_id = install_dir.module_host_id
"""The module cases' own fixture, so that the host they really drive is the one judged here."""


def test_the_install_dir_cases_drive_every_command_in_the_module_hosts_lab(
    guest_bed, module_host_id, monkeypatch, tmp_path
):
    run = _Run()
    monkeypatch.setattr(install_dir, "run_otto", run)
    host = module_host_id
    assert host in guest_bed.ids
    for name in ("first", "second"):
        (tmp_path / name).mkdir()
    sweeper, xdir = install_dir._sweeper(tmp_path / "first")
    install_dir.test_kmod_product_loads_from_install_dir_and_keeps_its_ko(
        None, None, tmp_path / "first", host, (sweeper, xdir)
    )
    install_dir.test_module_coverage_stages_and_keeps_the_library(
        None, None, tmp_path / "second", host, (sweeper, xdir)
    )
    # what each generated project declares is matched by otto to that guest and to no other host
    for name in ("first", "second"):
        settings = tomli.loads(
            (tmp_path / name / "project" / ".otto" / "settings.toml").read_text()
        )
        entries = [*settings["products"], *settings["dev_tools"]]
        assert {e["kind"] for e in entries} == {"kmod", "kmodcov"}
        for entry in entries:
            bed = (h for lab_hosts in hosts_by_lab().values() for h in lab_hosts)
            assert {h.id for h in bed if host_matches(entry["match"], h)} == {host}, entry["name"]
        assert settings["coverage"]["hosts"] == host
    commands = ["rmmod otto_kmod_demo", "rm -rf /var/cov/otto_kmod_demo"]
    modules = (install_dir.KMOD, install_dir.LIBRARY)
    assert install_dir._sweep(sweeper, xdir, host, commands, modules) == []
    assert run.calls
    assert {call["lab"] for call in run.calls} == {GUEST_LAB}
    verbs = {tuple(call["argv"][:2]) for call in run.calls if call["argv"][0] == "run"}
    assert {("run", "install"), ("run", "uninstall"), ("run", "cleanup")} <= verbs
    # a shell case host of the unix lab is still driven in the unix lab
    run.calls.clear()
    install_dir._on_host(sweeper, xdir, "test1", "true")
    assert [call["lab"] for call in run.calls] == ["unix"]


def test_the_direct_cases_and_the_run_build_their_commands_in_the_module_hosts_lab(
    guest_bed, monkeypatch, tmp_path
):
    run = _Run()
    monkeypatch.setattr(kmod_assertions, "run_otto", run)
    monkeypatch.setattr(cov_e2e, "_PARAM_HOST", guest_bed.ids[0])
    cov_e2e._host(["uninstall"], xdir=tmp_path)
    cov_e2e._settle([["uninstall"]], ("otto_kmodcov",), xdir=tmp_path)
    with kmod_assertions.guests_cleaned_after(tmp_path):
        pass
    kmod_assertions.run_otto_in_module_lab(["test", "--cov"], xdir=tmp_path, timeout=1)
    assert {call["lab"] for call in run.calls} == {GUEST_LAB}
    # the guests are cleaned, each, once the direct commands are done
    cleaned = [c["argv"][1] for c in run.calls if c["argv"][2:3] == ["cleanup"]]
    assert cleaned == [guest_bed.ids[0], *guest_bed.ids]
    # the report also needs the lab that declares the unit tier's product
    kmod_assertions.run_otto_in_module_lab(["cov", "report", "x"], xdir=tmp_path, timeout=1)
    assert run.calls[-1]["lab"] == f"{GUEST_LAB}+unix"


def test_the_report_runs_in_the_guests_lab_joined_with_the_unix_lab():
    assert module_hosts().report_lab == f"{GUEST_LAB}+unix"


def test_a_run_that_fails_still_cleans_the_guests_and_only_after_it(
    guest_bed, monkeypatch, tmp_path
):
    """The coverage fixtures' guard: the clean-up follows the run on every path."""
    run = _Run()
    monkeypatch.setattr(kmod_assertions, "run_otto", run)

    def failing_run() -> None:
        with kmod_assertions.guests_cleaned_after(tmp_path):
            kmod_assertions.run_otto_in_module_lab(["test", "--cov"], xdir=tmp_path, timeout=1)
            raise RuntimeError("the report failed")

    with pytest.raises(RuntimeError, match="the report failed"):
        failing_run()
    order = [c["argv"][0] if c["argv"][0] == "test" else c["argv"][2] for c in run.calls]
    assert order[0] == "test"
    assert order.count("cleanup") == len(guest_bed.ids)
    assert order.index("cleanup") > order.index("test")


def test_the_project_names_the_checkout_root_so_a_child_can_import_the_definition():
    """``otto test`` appends the settings' ``libs`` to ``sys.path`` and nothing else."""
    import tomli

    libs = tomli.loads((PROJECT5 / ".otto" / "settings.toml").read_text())["libs"]
    # A plain python child cannot import the package by itself ...
    bare = [*_CHILD, "import tests"]
    env = otto_subprocess_env(roots=None)
    assert subprocess.run(bare, check=False, env=env, cwd="/", capture_output=True).returncode != 0
    # ... and can once the settings' libs, resolved against the project, are on its path.
    script = (
        "import sys\n"
        f"sys.path.extend(str((__import__('pathlib').Path({str(PROJECT5)!r}) / lib).resolve())"
        f" for lib in {libs!r})\n"
        "from tests._fixtures.module_hosts import module_hosts\n"
        "print(module_hosts().lab)"
    )
    done = subprocess.run(
        [*_CHILD, script],
        check=False,
        env=env,
        cwd="/",
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == GUEST_LAB


# ---- the guests are up ---------------------------------------------------------------------


def _hops(*, active: "dict[str, str] | None" = None, cloud_init: bool = True, status: int = 0):
    """A stand-in for the way to each hop: what ``systemctl show`` and the console grep answer."""
    states = {"test1": "active", "test2": "active", **(active or {})}
    asked: list[tuple[str, tuple[str, ...]]] = []

    def way(hop: str):
        def on(argv):
            asked.append((hop, tuple(argv)))
            if argv[0] == "systemctl":
                return Answer(status, f"ActiveState={states[hop]}\nLoadState=loaded\n")
            return Answer(0 if cloud_init else 1, "")

        return on

    way.asked = asked  # type: ignore[attr-defined]
    return way


@pytest.fixture
def headers(tmp_path, monkeypatch):
    tree = tmp_path / "usr" / "src" / "linux-headers-x"
    tree.mkdir(parents=True)
    monkeypatch.setattr(kernel_headers, "build_tree", lambda arch=None: tree)
    return tree


def test_ready_guests_and_unpacked_headers_pass(headers):
    way = _hops()
    require_guests(way)
    assert {hop for hop, _ in way.asked} == {g.hop for g in LAUNCHED}


def test_headers_that_are_not_unpacked_say_to_run_the_command(headers):
    headers.rmdir()
    with pytest.raises(GuestsNotReadyError, match=r"run `make module-guests`") as said:
        require_guests(_hops())
    assert str(headers) in str(said.value)


@pytest.mark.parametrize(
    "way",
    [
        _hops(active={"test2": "inactive"}),
        _hops(cloud_init=False),
        _hops(status=255),
    ],
    ids=["unit-stopped", "cloud-init-unfinished", "hop-unreachable"],
)
def test_a_guest_that_is_not_ready_says_to_run_the_command(headers, way):
    with pytest.raises(GuestsNotReadyError, match=r"run `make module-guests`"):
        require_guests(way)


def test_the_message_names_the_guest_that_is_not_ready(headers):
    with pytest.raises(GuestsNotReadyError, match=LAUNCHED[1].host_id):
        require_guests(_hops(active={"test2": "inactive"}))


def _fail(*_a, **_k):
    raise AssertionError("the modules were built before the guests were looked at")


@pytest.mark.parametrize("fixture", [install_dir.built_modules, cov_e2e.built_modules])
def test_the_fixtures_that_build_modules_look_at_the_guests_first(fixture, monkeypatch):
    module = install_dir if fixture is install_dir.built_modules else cov_e2e

    def missing() -> None:
        raise GuestsNotReadyError("run `make module-guests`")

    monkeypatch.setattr(module, "require_guests", missing)
    monkeypatch.setattr(module, "ensure_kmod_artifacts", _fail)
    with pytest.raises(GuestsNotReadyError):
        fixture.__wrapped__(None)


# ---- the refusal test asks the unit, not the kernel ----------------------------------------


def _answers(lines: "list[str] | Exception"):
    asked: list[tuple[str, str]] = []

    def output(project, host, command):
        asked.append((host, command))
        if isinstance(lines, Exception):
            raise lines
        return lines

    return output, asked


def test_the_refusal_is_asked_of_the_hops_unit_file_state(monkeypatch):
    output, asked = _answers(["enabled"])
    monkeypatch.setattr(refused_e2e, "_output", output)
    refused_e2e.require_enabled_units(("project", "xdir"))
    guest = LAUNCHED[0]
    assert asked == [
        (guest.hop, f"systemctl show -p UnitFileState --value {guest.unit}"),
    ]


@pytest.mark.parametrize("state", ["disabled", "static", "masked", "indirect"])
def test_a_unit_that_is_not_enabled_skips_the_test_saying_the_guests_are_on_demand(
    monkeypatch, state
):
    output, _ = _answers([state])
    monkeypatch.setattr(refused_e2e, "_output", output)
    with pytest.raises(pytest.skip.Exception) as skipped:
        refused_e2e.require_enabled_units(("project", "xdir"))
    assert str(skipped.value) == (
        "the module guests are on demand here: this bed's hosts have no refusal setting"
    )


@pytest.mark.parametrize(
    "answer",
    [[], [""], ["enabled", "disabled"], AssertionError("exited 1"), RuntimeError("no marker")],
    ids=["nothing", "blank", "two-lines", "failed", "no-answer"],
)
def test_a_query_that_fails_or_answers_nothing_fails_and_does_not_skip(monkeypatch, answer):
    output, _ = _answers(answer)
    monkeypatch.setattr(refused_e2e, "_output", output)
    with pytest.raises((pytest.fail.Exception, AssertionError, RuntimeError)) as failed:
        refused_e2e.require_enabled_units(("project", "xdir"))
    assert not isinstance(failed.value, pytest.skip.Exception)
