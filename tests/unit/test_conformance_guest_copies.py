"""The conformance suite on a bed with copies of a guest, and without one: no VM.

The bed file is a scratch one named by ``OTTO_BED_FILE``; every lock lives in a temporary
directory. Its other half, the lease itself, is ``tests/unit/test_guest_lease.py``.
"""

from __future__ import annotations

import ast
import contextlib
import fcntl
import importlib
import json
import os
import types
from pathlib import Path

import pytest

from scripts.bed import guest_copies
from scripts.bed.guest_copies import BedFile, Copy
from tests._fixtures import guest_lease
from tests._fixtures._console_lock import RESOURCE_NAME
from tests._fixtures._host_pool import lease_lock_path
from tests._fixtures.bed_locks import BED_LOCK_ROOT_ENV
from tests._fixtures.labdata import host_data
from tests.conformance import _bed, _console_safety, _login_session, conftest
from tests.conformance._bed import BED_BUSYBOX, BED_UNIX, nc_bed_cell, resolved_bed_cell
from tests.conformance._console_safety import (
    BUSYBOX_FAMILY_LOCK,
    TEST4_GUESTS_LOCK,
    serialized_console,
    shared_cpu_lock,
    unhonored_console_lock,
)

pytestmark = pytest.mark.interpreter_agnostic

ELEMENT = "bb1350"
CONFORMANCE = Path(conftest.__file__).parent


def _copies(count: int) -> "tuple[Copy, ...]":
    entry = host_data(ELEMENT)
    first = Copy(
        ELEMENT,
        1,
        entry["ip"],
        "198.51.100.2",
        "bbeth-1350",
        entry["console_options"]["port"],
        "1.35.0",
    )
    return guest_copies.expand(first, count)


@pytest.fixture(autouse=True)
def _no_bed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.delenv(guest_lease.BED_FILE_ENV, raising=False)
    monkeypatch.delenv("OTTO_CONFORMANCE_OBSERVATIONS", raising=False)
    monkeypatch.setenv(BED_LOCK_ROOT_ENV, str(tmp_path / "locks"))
    guest_lease.bed_file.cache_clear()
    yield
    guest_lease.bed_file.cache_clear()


@pytest.fixture
def bed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """A factory: name a bed file in the environment."""

    def name(*, count: int = 3, own_bed: bool = True, shared_cpu=None) -> None:
        path = tmp_path / "bed.json"
        guest_copies.write(path, BedFile(_copies(count), shared_cpu or {}, own_bed))
        monkeypatch.setenv(guest_lease.BED_FILE_ENV, str(path))
        guest_lease.bed_file.cache_clear()

    return name


class _Node:
    """What the fixtures and hooks read of an item."""

    def __init__(self, resolved=None, *, module=None, element=None):
        self.nodeid = "tests/conformance/test_x.py::test_x"
        self.module = module
        self.path = CONFORMANCE / "test_x.py"
        self.user_properties: list = []
        self.sections: list = []
        self._mark = None if element is None else pytest.mark.bed_guests(element=element).mark
        if resolved is not None:
            self.callspec = types.SimpleNamespace(params={"resolved_cell": resolved})

    def get_closest_marker(self, name: str):
        return self._mark if name == "bed_guests" else None

    def add_report_section(self, when: str, key: str, content: str) -> None:
        self.sections.append((when, key, content))


def _guest_copy(node: _Node):
    return conftest._guest_copy.__wrapped__(types.SimpleNamespace(node=node))


def _locked(path: Path) -> bool:
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


def _bb1350(term: str = "telnet"):
    return resolved_bed_cell(ELEMENT, term, "shell")


def _login_module():
    return importlib.import_module("tests.conformance.test_identity_login_as_user_contract")


# -- which guest an item uses ------------------------------------------------


def test_the_element_of_an_item_is_its_cells_its_netcat_items_or_its_marks():
    assert conftest.bed_element_of(_Node(_bb1350())) == ELEMENT
    assert conftest.bed_element_of(_Node(element=ELEMENT)) == ELEMENT
    assert conftest.bed_element_of(_Node()) is None
    netcat = _Node()
    netcat.path = CONFORMANCE / "test_nc_rung_contract.py"
    netcat.callspec = types.SimpleNamespace(params={"nc_cell": types.SimpleNamespace(element="x")})
    assert conftest.bed_element_of(netcat) == "x"


def test_the_opener_witness_names_the_guest_it_opens():
    witness = importlib.import_module("tests.conformance.test_bed_opener_witness")
    marked = witness.test_the_bed_opener_opens_a_real_hopped_busybox_guest_over_telnet
    [mark] = [m for m in marked.pytestmark if m.name == "bed_guests"]
    assert mark.kwargs == {"element": witness.BUSYBOX_WITNESS_ELEMENT}


# -- the login modules -------------------------------------------------------


def _modules_that_log_in_a_child() -> "list[str]":
    """Every contract module whose source reaches a login capture, its own or another's."""
    uses = ("login_capture(", "library_capture(", ".see_login(", ".see_the_hosts_login(")
    return [
        path.stem
        for path in sorted(CONFORMANCE.glob("test_*.py"))
        if any(use in path.read_text() for use in uses)
    ]


def test_every_module_that_makes_a_login_is_seen_to():
    modules = _modules_that_log_in_a_child()
    assert "test_identity_login_as_user_contract" in modules
    assert "test_frame_login_contract" in modules
    for name in modules:
        module = importlib.import_module(f"tests.conformance.{name}")
        assert conftest._logs_in_from_the_lab_file(_Node(module=module)), name


def test_a_module_that_makes_no_login_is_not_taken_for_one():
    for name in ("test_exec_contract", "test_transfer_contract", "test_bed_opener_witness"):
        module = importlib.import_module(f"tests.conformance.{name}")
        assert not conftest._logs_in_from_the_lab_file(_Node(module=module)), name


# -- the copy fixture ---------------------------------------------------------


@pytest.mark.parametrize("element", [None, ELEMENT, "test1"])
def test_without_a_bed_file_the_fixture_does_nothing(element, tmp_path):
    node = _Node(element=element)
    held = _guest_copy(node)
    next(held)
    assert guest_lease.leased(ELEMENT) is None
    assert node.user_properties == []
    assert node.sections == []
    assert not (tmp_path / "locks").exists()
    with pytest.raises(StopIteration):
        next(held)


def test_the_fixture_leases_a_copy_and_reports_it(bed, monkeypatch, tmp_path):
    bed()
    monkeypatch.setenv("OTTO_CONFORMANCE_OBSERVATIONS", str(tmp_path / "records"))
    node = _Node(element=ELEMENT)
    held = _guest_copy(node)
    next(held)
    assert guest_lease.leased(ELEMENT).number == 2
    with pytest.raises(StopIteration):
        next(held)
    assert guest_lease.leased(ELEMENT) is None
    properties = dict(node.user_properties)
    assert properties["guest_copy"] == 2
    assert {"guest_wait_s", "guest_hold_s"} <= set(properties)
    assert node.sections == [("setup", "guest copy", f"{ELEMENT} copy 2")]
    [log] = (tmp_path / "records").glob("guest-leases-*.jsonl")
    line = json.loads(log.read_text())
    assert (line["element"], line["copy"], line["item"]) == (ELEMENT, 2, node.nodeid)


def test_an_item_of_a_login_module_leases_copy_one(bed):
    bed()
    held = _guest_copy(_Node(_bb1350(), module=_login_module()))
    next(held)
    assert guest_lease.leased(ELEMENT).number == 1
    held.close()


@pytest.mark.parametrize(("term", "resets"), [("console", 1), ("telnet", 0)])
def test_only_a_console_item_resets_its_copys_console_under_the_lease(
    bed, monkeypatch, term, resets
):
    bed()
    asked = []
    monkeypatch.setattr(
        conftest,
        "reset_leased_console",
        lambda element: asked.append(guest_lease.leased(element).number),
    )
    held = _guest_copy(_Node(_bb1350(term)))
    next(held)
    assert asked == [2] * resets
    held.close()


def test_a_reset_that_fails_fails_the_item_and_frees_the_copy(bed, monkeypatch):
    bed()

    def refuse(element):
        raise RuntimeError("could not be reset")

    monkeypatch.setattr(conftest, "reset_leased_console", refuse)
    with pytest.raises(RuntimeError, match="could not be reset"):
        next(_guest_copy(_Node(_bb1350("console"))))
    assert guest_lease.leased(ELEMENT) is None
    assert not _locked(lease_lock_path(f"{ELEMENT}.2"))


# -- opening -------------------------------------------------------------------


def test_the_opener_builds_the_leased_copy_and_refuses_without_a_lease(bed):
    cell = _bb1350("console").cell
    bed()
    with pytest.raises(guest_lease.UnleasedCopyError):
        _bed.build_bed_host(cell)
    with guest_lease.lease_copy(ELEMENT) as copy:
        host = _bed.build_bed_host(cell)
        assert host.ip == copy.ip
        assert host.console_options.port == copy.console_port
    read = _bed.build_bed_host(cell, read_entry=guest_lease.lab_entry)
    assert read.ip == host_data(ELEMENT)["ip"]


@pytest.mark.asyncio
async def test_a_cached_netcat_cell_opens_the_copy_leased_at_the_open(bed, monkeypatch):
    """``nc_bed_cell`` is cached for the process, so the address is chosen at each open."""

    async def answered(cell, host) -> None:
        pass

    monkeypatch.setattr(_bed, "_require_an_answer", answered)
    bed()
    cell = nc_bed_cell(ELEMENT)
    opened = []
    for first_only in (False, True):
        with guest_lease.lease_copy(ELEMENT, first_only=first_only) as copy:
            assert nc_bed_cell(ELEMENT) is cell
            async with cell.open_host() as host:
                opened.append(host.ip)
            async with cell.open_host_with({}) as host:
                assert host.ip == copy.ip
    assert opened == [_copies(3)[1].ip, host_data(ELEMENT)["ip"]]


def test_what_is_read_and_never_dialled_needs_no_lease(bed):
    bed()
    cell = _bb1350("console").cell
    assert _bed.bed_host_id(ELEMENT)
    assert _bed.bed_scratch_dir(ELEMENT)
    assert _bed.bed_route_facts([cell])[cell]
    _bed.bed_exact_output(cell)


def test_a_login_capture_refuses_any_copy_but_the_first(bed, tmp_path):
    bed()
    resolved = _bb1350()
    with pytest.raises(guest_lease.UnleasedCopyError):
        _login_session.library_capture(resolved, tmp_path / "login")
    with (
        guest_lease.lease_copy(ELEMENT),
        pytest.raises(guest_lease.UnleasedCopyError, match="copy 2"),
    ):
        _login_session.library_capture(resolved, tmp_path / "login")
    with guest_lease.lease_copy(ELEMENT, first_only=True):
        _login_session.library_capture(resolved, tmp_path / "login")


@pytest.mark.asyncio
async def test_the_command_line_login_capture_refuses_too(bed, tmp_path):
    bed()
    with pytest.raises(guest_lease.UnleasedCopyError):
        await _login_session.login_capture(_bb1350(), tmp_path / "login", plant=False)


#: Each reader of a host entry ``tests/_fixtures`` offers, but the two the suite may use.
_ENTRY_READERS = {
    "host_data",
    "host_data_as",
    "ssh_host_data_as",
    "host_data_console",
    "flat_hosts",
    "make_host",
    "make_console_host",
    "reset_console_line",
    "load_tech_lab",
    "lab_data_path",
    "tech1_document",
    "lab_document",
}
#: The two uses that reach no guest with copies unguarded, and why.
_ALLOWED = {
    # The names of the hosts others hop through; each entry is read by the two names.
    ("_lab_context.py", "lab_document"),
    # A login module's reset, on copy 1, which the module checks it holds.
    ("test_identity_login_contract.py", "reset_console_line"),
}


def test_the_suite_reads_host_entries_by_two_names_only():
    found = set()
    for path in sorted(CONFORMANCE.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and node.module == "tests._fixtures.labdata":
                found |= {(path.name, a.name) for a in node.names if a.name in _ENTRY_READERS}
            if isinstance(node, ast.Import):
                assert not any(a.name == "tests._fixtures.labdata" for a in node.names), path.name
    assert found == _ALLOWED


# -- the locks ----------------------------------------------------------------


def test_without_a_bed_file_the_shared_cpu_locks_are_todays():
    assert shared_cpu_lock(BED_BUSYBOX, ELEMENT) is BUSYBOX_FAMILY_LOCK
    assert shared_cpu_lock(BED_UNIX, "ubu2404") is TEST4_GUESTS_LOCK
    assert shared_cpu_lock(BED_UNIX, "test1") is None
    assert shared_cpu_lock(None, ELEMENT) is None
    assert conftest._shared_cpu_lock_of(_Node(element=ELEMENT)) is None


def test_the_bed_file_says_who_shares_a_processor(bed):
    bed(shared_cpu={"zephyr37_fat": "test4", "ubu2404": "test4"})
    assert shared_cpu_lock(BED_BUSYBOX, ELEMENT) is None
    zephyr = shared_cpu_lock("bed-zephyr", "zephyr37_fat")
    assert zephyr == shared_cpu_lock(BED_UNIX, "ubu2404")
    assert zephyr is not None
    assert zephyr.resource_name == "shared_cpu.test4.resource"


def test_the_witness_takes_the_lock_of_its_guests_group(bed):
    bed(shared_cpu={ELEMENT: "test1"})
    lock = conftest._shared_cpu_lock_of(_Node(element=ELEMENT))
    assert lock.resource_name == "shared_cpu.test1.resource"


@pytest.mark.parametrize("device", [None, ELEMENT, "test2"])
def test_without_a_bed_file_there_is_one_console_lock(tmp_path, device):
    with serialized_console(tmp_path, device=device):
        assert unhonored_console_lock() is None
        assert _locked(tmp_path / RESOURCE_NAME)
    assert not _locked(tmp_path / RESOURCE_NAME)


def test_a_shared_bed_keeps_the_one_console_lock(bed, tmp_path):
    bed(own_bed=False, count=1)
    with serialized_console(tmp_path, device="test2"):
        assert _locked(tmp_path / RESOURCE_NAME)


def test_on_a_bed_of_its_own_each_device_has_a_console_line(bed, tmp_path):
    bed(count=1)
    with serialized_console(tmp_path, device="test2"):
        assert unhonored_console_lock() is None
        assert _locked(tmp_path / "console.test2.resource")
        assert not _locked(tmp_path / RESOURCE_NAME)
        assert not _locked(tmp_path / "console.zephyr37_fat.resource")


@pytest.mark.parametrize("own_bed", [True, False])
def test_a_leased_copys_console_line_is_its_lease(bed, tmp_path, monkeypatch, own_bed):
    bed(own_bed=own_bed)
    swept = []
    monkeypatch.setattr(
        _console_safety,
        "abort_console_transports",
        lambda: swept.append(_locked(lease_lock_path(f"{ELEMENT}.2"))),
    )
    consoles = tmp_path / "consoles"
    consoles.mkdir()
    with guest_lease.lease_copy(ELEMENT), serialized_console(consoles, device=ELEMENT):
        assert unhonored_console_lock() is None
        assert list(consoles.iterdir()) == [], "a second lock was taken beside the lease"
    assert swept == [True], "transports are swept while the lease is held"


def test_the_console_fixture_takes_the_line_of_the_items_device(bed, monkeypatch):
    bed(count=1)
    asked = []

    @contextlib.contextmanager
    def record(lock_dir=None, *, device=None):
        asked.append(device)
        yield

    monkeypatch.setattr(conftest, "serialized_console", record)
    function = conftest._single_client_console.__wrapped__
    held = function(types.SimpleNamespace(node=_Node(_bb1350("console"))), None)
    next(held)
    held.close()
    assert asked == [ELEMENT]
