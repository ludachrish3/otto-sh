"""The bed's container cells: their facts, their draw, their records and their containers.

All hostless: the cells are resolved from their descriptors and the committed
lab data, the draw is driven through the conformance conftest's own hook, and
the container commands go to a fake parent that records them.
"""

import asyncio
import contextlib
import json
from types import SimpleNamespace

import pytest

from otto.logger.mode import LogMode
from scripts.collate_support_matrix import collate
from tests._fixtures.docker_reap import REAP_FIXTURE
from tests._fixtures.labdata import make_host
from tests._fixtures.profiles import axes_for
from tests._fixtures.support_matrix import MATRIX_PATH
from tests.conformance import _container_cells, _entry, _spaces
from tests.conformance import conftest as _conformance_conftest
from tests.conformance._bed import BED_TECH
from tests.conformance._cells import hermetic_space
from tests.conformance._container_cells import (
    BED_CONTAINER,
    CONTAINER_CELLS,
    container_space,
    name_prefix,
    remove_stale,
)
from tests.conformance._entry import (
    CONTAINER,
    EXEC,
    RUN,
    has_terminal,
    offers_no_terminal,
    refused_terminal,
    with_entry,
)
from tests.conformance._observation import observation_record, profile_for
from tests.conformance._recording import refuse_mixed_selection
from tests.conformance._sample import cell_label
from tests.conformance._venue import BED, HERMETIC
from tests.e2e.docker._containers import (
    cleaned_up_by,
    container_host,
    remove_container,
    remove_each,
)

_FRAME_CONTRACT = (
    "tests/conformance/test_frame_contract.py::test_output_of_every_shape_keeps_the_frame_hidden"
)


@pytest.fixture
def on_the_bed(monkeypatch):
    """Resolve the container cells as the bed venue does, with no bed reached."""
    monkeypatch.setattr(_container_cells, "current_venue", lambda: BED)


def test_the_container_cells_resolve_as_containers_of_their_kind(on_the_bed):
    space = container_space()
    assert [resolved.cell.element for resolved in space] == [
        spec.element for spec in CONTAINER_CELLS
    ]
    for resolved, spec in zip(space, CONTAINER_CELLS, strict=True):
        assert resolved.family == CONTAINER
        assert resolved.kind == BED_CONTAINER
        assert ":" not in spec.element
        parent = axes_for(spec.parent, BED_TECH)
        assert resolved.cell.term == "ssh"
        assert resolved.cell.transfer in parent.transfers
        label = cell_label(resolved)
        assert label == f"{BED_CONTAINER}[{spec.element}:ssh:{resolved.cell.transfer}]"
        assert not resolved.proxied_login
        assert not resolved.password_sudo
        assert resolved.switch_user is None
        assert resolved.proxy_users == ()
        assert resolved.proxied is None
        assert resolved.open_shell_host is None


def test_the_container_cells_are_bed_cells_only(monkeypatch):
    monkeypatch.setattr(_container_cells, "current_venue", lambda: HERMETIC)
    assert container_space() == []


def test_the_descriptors_are_one_alpine_on_test3_and_one_centos_on_test1():
    assert {(spec.element, spec.image, spec.parent) for spec in CONTAINER_CELLS} == {
        ("alpine320-on-test3", "alpine:3.20", "test3"),
        ("centos7-on-test1", "centos:7", "test1"),
    }


class _RecordingMetafunc:
    """Enough ``Metafunc`` for the conftest hook, sharing one *config*; no seed, so no sample."""

    def __init__(self, config, module):
        self.fixturenames = ["resolved_cell"]
        self.config = config
        self.definition = SimpleNamespace(
            get_closest_marker=lambda _name: None,
            nodeid=f"tests/conformance/{module.__name__}.py::test_x",
            name="test_x",
        )
        self.module = module
        self.labels: "list[str] | None" = None

    def parametrize(self, argname, argvalues, ids=None, indirect=False):
        self.labels = [ids(param.values[0]) for param in argvalues]


def _config():
    return SimpleNamespace(stash=pytest.Stash(), getoption=lambda name, default=None: default)


def _collect(order: "tuple[str, ...]") -> "dict[str, list[str]]":
    """Collect an opted-in and an ordinary module in *order*, in one session; their labels."""
    modules = {
        "opted": SimpleNamespace(__name__="opted", CONTAINER_CELLS=True),
        "ordinary": SimpleNamespace(__name__="ordinary"),
    }
    config = _config()
    labels: "dict[str, list[str]]" = {}
    for name in order:
        metafunc = _RecordingMetafunc(config, modules[name])
        _conformance_conftest.pytest_generate_tests(metafunc)
        assert metafunc.labels is not None
        labels[name] = metafunc.labels
    return labels


@pytest.mark.parametrize("entries", [[], [RUN, EXEC]], ids=["entry-less", "entries"])
@pytest.mark.parametrize("order", [("opted", "ordinary"), ("ordinary", "opted")])
def test_only_an_opted_in_module_draws_the_container_cells(monkeypatch, on_the_bed, entries, order):
    space = hermetic_space()
    before = [cell_label(resolved) for resolved in space]
    monkeypatch.setattr(_spaces, "_SPACE", space)
    monkeypatch.setattr(_entry, "entries_declared", lambda contract: entries)
    monkeypatch.setattr(_entry, "legs_declared", lambda contract: [])
    labels = _collect(order)
    elements = {spec.element for spec in CONTAINER_CELLS}

    def drawn_elements(name: str) -> "set[str]":
        return {label.split("[", 1)[1].split(":", 1)[0] for label in labels[name]}

    assert not drawn_elements("ordinary") & elements
    assert drawn_elements("opted") & elements == elements
    assert [label for label in labels["opted"] if not label.startswith(BED_CONTAINER)] == labels[
        "ordinary"
    ]
    # The shared space is never widened, in place or otherwise, by the opted-in draw.
    assert [cell_label(resolved) for resolved in _spaces._SPACE] == before


def test_the_collected_labels_do_not_depend_on_the_worker_id(monkeypatch, on_the_bed):
    """The conftest hook, driven under two xdist worker ids and none, parametrizes alike.

    What xdist needs of every worker's collection; the container names carry
    the worker id, the labels must not.
    """
    monkeypatch.setattr(_spaces, "_SPACE", hermetic_space())
    by_worker = {}
    for worker in ("gw0", "gw2"):
        monkeypatch.setenv("PYTEST_XDIST_WORKER", worker)
        by_worker[worker] = _collect(("opted",))["opted"]
    monkeypatch.delenv("PYTEST_XDIST_WORKER")
    by_worker["master"] = _collect(("opted",))["opted"]
    assert by_worker["gw0"] == by_worker["gw2"] == by_worker["master"]


@pytest.mark.parametrize(
    ("entry", "terminal", "offers", "refused"),
    [(EXEC, False, True, True), (RUN, True, False, False)],
    ids=["exec", "run-and-session"],
)
def test_a_container_entry_has_one_terminal_mode_and_refuses_the_other(
    on_the_bed, entry, terminal, offers, refused
):
    for resolved in container_space():
        reached = with_entry(resolved, entry)
        assert has_terminal(reached) is terminal
        assert offers_no_terminal(reached) is offers
        assert refused_terminal(reached) is refused


def test_a_lab_cell_refuses_no_terminal_value_by_its_entry():
    for resolved in hermetic_space():
        for entry in (RUN, EXEC):
            assert refused_terminal(with_entry(resolved, entry)) is None


def test_a_container_record_names_no_profile_and_the_collator_discards_it(on_the_bed):
    committed = json.loads(MATRIX_PATH.read_text())
    resolved = with_entry(container_space()[0], RUN)
    assert profile_for(resolved.cell.element) is None
    record = observation_record(
        resolved=resolved,
        venue=BED,
        contract=_FRAME_CONTRACT,
        nodeid=f"{_FRAME_CONTRACT}[{cell_label(resolved)}]",
        outcome="passed",
    )
    assert record["profile"] is None

    result = collate(committed, [record])

    assert result.kept == 0
    reasons = {bucket.reason: bucket.records for bucket in result.discarded}
    no_profile = [reason for reason in reasons if reason.startswith("names no profile column")]
    assert len(no_profile) == 1, reasons
    assert reasons[no_profile[0]] == [record]
    assert result.matrix["cells"] == committed["cells"]


def test_container_host_logs_quietly_unless_asked():
    parent = make_host("test3")
    assert container_host(parent, "c").log is LogMode.QUIET
    assert container_host(parent, "c", log=LogMode.NORMAL).log is LogMode.NORMAL


class _FakeParent:
    """A docker parent that lists *names* and records every command it is sent.

    ``docker run`` answers an id, or fails after "creating" the container when
    *fail_start*; ``docker rm`` fails when *fail_remove*. Every command is also
    appended to *log*, shared with the other fakes of one test.
    """

    id = "fake-parent"

    def __init__(
        self,
        names: "list[str]",
        *,
        log: "list[str] | None" = None,
        fail_start: bool = False,
        fail_remove: bool = False,
    ):
        self.names = names
        self.commands: "list[str]" = []
        self.log = log if log is not None else []
        self.fail_start = fail_start
        self.fail_remove = fail_remove

    async def exec(self, cmd: str, **_kwargs):
        self.commands.append(cmd)
        self.log.append(cmd)
        ok, output = True, ""
        if cmd.startswith("docker ps"):
            output = "\n".join(self.names)
        elif cmd.startswith("docker run"):
            ok, output = (False, "created, then failed") if self.fail_start else (True, "c0ffee")
        elif cmd.startswith("docker rm"):
            ok = not self.fail_remove
        return SimpleNamespace(output=output, status=SimpleNamespace(is_ok=ok))


class _RemovingParent:
    """A docker parent whose every command fails with *output*, as ``docker rm -f`` can."""

    id = "fake-parent"

    def __init__(self, output: str):
        self.output = output

    async def exec(self, cmd: str, **_kwargs):
        return SimpleNamespace(output=self.output, status=SimpleNamespace(is_ok=False))


@pytest.mark.asyncio
async def test_removing_an_absent_container_counts_as_removed():
    parent = _RemovingParent("Error: No such container: otto-gone-1234")
    await remove_container(parent, "otto-gone-1234")


@pytest.mark.asyncio
async def test_a_removal_docker_refuses_for_another_reason_is_raised():
    parent = _RemovingParent("Error response from daemon: cannot remove: device busy")
    with pytest.raises(RuntimeError, match="device busy"):
        await remove_container(parent, "otto-busy-1234")


@pytest.mark.asyncio
async def test_only_this_workers_stale_containers_of_this_element_are_removed():
    element, other = (spec.element for spec in CONTAINER_CELLS)
    mine = f"{name_prefix(element, 'gw1')}0123abcd"
    names = [
        mine,
        f"{name_prefix(element, 'gw10')}0123abcd",
        f"{name_prefix(element, 'gw2')}0123abcd",
        f"{name_prefix(other, 'gw1')}0123abcd",
    ]
    parent = _FakeParent(names)

    removed = await remove_stale(parent, element, "gw1")

    assert removed == [mine]
    assert [cmd for cmd in parent.commands if cmd.startswith("docker rm")] == [
        f"docker rm -f {mine}"
    ]


def test_a_containers_frame_output_items_are_unset_and_the_value_its_entry_refuses(on_the_bed):
    for resolved in container_space():
        for entry, refused in ((RUN, False), (EXEC, True)):
            reached = with_entry(resolved, entry)
            asked = _entry.selection_of(_FRAME_CONTRACT).terminals
            assert _entry.terminal_values(reached, asked) == [None, refused]


# --- The containers' lifecycle, through fakes -------------------------------


class _Lifecycle:
    """Fakes for the parent's opener and the container's host; one ordered event log."""

    def __init__(self) -> None:
        self.events: "list[str]" = []
        self.fail_start = False
        self.fail_remove = False

    def opener_for(self, cell):
        lifecycle = self

        @contextlib.asynccontextmanager
        async def opener():
            parent = _FakeParent(
                [],
                log=lifecycle.events,
                fail_start=lifecycle.fail_start,
                fail_remove=lifecycle.fail_remove,
            )
            lifecycle.events.append(f"open parent {cell.element}")
            try:
                yield parent
            finally:
                lifecycle.events.append(f"close parent {cell.element}")

        return opener

    def container_host(self, parent, name, *, log):
        lifecycle = self

        @contextlib.asynccontextmanager
        async def host():
            lifecycle.events.append(f"open container {name} log={log.name}")
            try:
                yield SimpleNamespace(name=name)
            finally:
                lifecycle.events.append(f"close container {name}")

        return host()

    def commands(self, verb: str) -> "list[str]":
        return [event for event in self.events if event.startswith(f"docker {verb}")]


@pytest.fixture
def lifecycle(monkeypatch, on_the_bed):
    """A clean worker ``gw1`` (nothing owned or started) with the fakes installed."""
    fakes = _Lifecycle()
    monkeypatch.setattr(_container_cells, "_OWNED", [])
    monkeypatch.setattr(_container_cells, "_STARTED", {})
    monkeypatch.setattr(_container_cells, "_opener_for", fakes.opener_for)
    monkeypatch.setattr(_container_cells, "container_host", fakes.container_host)
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw1")
    return fakes


async def _open_and_close(resolved) -> str:
    async with resolved.open_host() as host:
        return host.name


def test_two_opens_start_one_container_and_close_it_before_its_parent(lifecycle):
    resolved = container_space()[0]
    names = [asyncio.run(_open_and_close(resolved)) for _ in range(2)]
    assert names[0] == names[1]
    assert names[0].startswith(name_prefix(resolved.cell.element, "gw1"))
    assert len(lifecycle.commands("run")) == 1
    closes = [event.split()[1] for event in lifecycle.events if event.startswith("close")]
    assert closes == ["container", "parent", "container", "parent"]
    opened = [event for event in lifecycle.events if event.startswith("open container")]
    assert all(event.endswith(f"log={LogMode.NORMAL.name}") for event in opened)


def test_a_failed_start_is_still_removed_at_session_end(lifecycle):
    lifecycle.fail_start = True
    resolved = container_space()[0]
    with pytest.raises(RuntimeError, match="could not start"):
        asyncio.run(_open_and_close(resolved))
    (started,) = lifecycle.commands("run")
    name = started.split("--name ", 1)[1].split()[0]
    assert _container_cells._STARTED == {}, "a failed start must not be reused"

    lifecycle.fail_start = False
    _container_cells.remove_started()

    assert lifecycle.commands("rm") == [f"docker rm -f {name}"]
    assert _container_cells._OWNED == []


def test_session_end_removes_every_started_container(lifecycle):
    for resolved in container_space():
        asyncio.run(_open_and_close(resolved))
    names = list(_container_cells._STARTED.values())
    assert len(names) == len(CONTAINER_CELLS)

    _container_cells.remove_started()

    assert sorted(lifecycle.commands("rm")) == sorted(f"docker rm -f {name}" for name in names)
    assert _container_cells._STARTED == {}
    assert _container_cells._OWNED == []


def test_a_failed_removal_is_raised_after_every_parent_is_tried(lifecycle):
    for resolved in container_space():
        asyncio.run(_open_and_close(resolved))
    lifecycle.fail_remove = True

    with pytest.raises(RuntimeError, match="could not remove this worker") as raised:
        _container_cells.remove_started()

    for spec in CONTAINER_CELLS:
        assert spec.parent in str(raised.value)
    assert len(lifecycle.commands("rm")) == len(CONTAINER_CELLS)
    assert len(_container_cells._OWNED) == len(CONTAINER_CELLS), "a failed removal is kept"


class _PerNameParent:
    """A docker parent whose ``docker rm -f <name>`` answers by *outcomes*: ok, absent or fail."""

    id = "fake-parent"

    def __init__(self, outcomes: "dict[str, str]"):
        self.outcomes = outcomes
        self.removed: "list[str]" = []

    async def exec(self, cmd: str, **_kwargs):
        name = cmd.rsplit(" ", 1)[1]
        outcome = self.outcomes[name]
        if outcome == "ok":
            self.removed.append(name)
        output = {"ok": "", "absent": f"Error: No such container: {name}", "fail": "busy"}
        return SimpleNamespace(
            output=output[outcome], status=SimpleNamespace(is_ok=outcome == "ok")
        )


@pytest.mark.asyncio
async def test_an_absent_name_before_a_live_one_still_removes_the_live_one():
    parent = _PerNameParent({"a": "absent", "b": "ok"})
    assert await remove_each(parent, ["a", "b"]) == {}
    assert parent.removed == ["b"]


@pytest.mark.asyncio
async def test_a_failing_name_before_a_live_one_still_removes_it_and_names_only_the_failure():
    parent = _PerNameParent({"a": "fail", "b": "ok"})
    failed = await remove_each(parent, ["a", "b"])
    assert parent.removed == ["b"]
    assert list(failed) == ["a"]
    assert "busy" in failed["a"]


def test_session_end_keeps_only_the_failed_name_owned_and_raises_naming_it(lifecycle, monkeypatch):
    parent = _PerNameParent({"a": "fail", "b": "ok"})

    @contextlib.asynccontextmanager
    async def opened(_element):
        yield parent

    monkeypatch.setattr(_container_cells, "_open_parent", opened)
    owned = _container_cells._Owned
    _container_cells._OWNED.extend([owned(parent="test3", name="a"), owned("test3", "b")])
    with pytest.raises(RuntimeError, match="could not remove") as raised:
        _container_cells.remove_started()
    assert parent.removed == ["b"]
    assert "test3 a:" in str(raised.value)
    assert " b:" not in str(raised.value)
    assert [owned(parent="test3", name="a")] == _container_cells._OWNED


# --- The e2e cleanup keeps the first failure ---------------------------------


class _BodyFailedError(Exception):
    pass


def _failing_remove() -> None:
    raise RuntimeError("cleanup failed")


def test_a_failing_cleanup_after_a_failing_body_keeps_the_body_failure(caplog):
    with pytest.raises(_BodyFailedError), cleaned_up_by(_failing_remove):
        raise _BodyFailedError
    assert "cleanup failed" in caplog.text


def test_a_failing_cleanup_after_a_clean_body_is_raised():
    with pytest.raises(RuntimeError, match="cleanup failed"), cleaned_up_by(_failing_remove):
        pass


def test_cleanup_runs_once_whether_or_not_the_body_failed():
    calls: "list[str]" = []
    with cleaned_up_by(lambda: calls.append("removed")):
        pass
    with pytest.raises(_BodyFailedError), cleaned_up_by(lambda: calls.append("removed")):
        raise _BodyFailedError
    assert calls == ["removed", "removed"]


# --- A selection mixing container cells and the integration tree -------------


def _item(nodeid: str, resolved=None, fixturenames=()):
    callspec = None if resolved is None else SimpleNamespace(params={"resolved_cell": resolved})
    return SimpleNamespace(nodeid=nodeid, callspec=callspec, fixturenames=list(fixturenames))


_SWEEPING_ID = "tests/integration/test_docker_compose.py::test_compose_up_registers_container_host"

_PLAIN_INTEGRATION_ID = "tests/integration/host/test_unix_host_integration.py::test_run"


def _sweeping_item():
    """An item whose fixture closure holds the orphan sweep, as the docker modules' do."""
    return _item(_SWEEPING_ID, fixturenames=["request", REAP_FIXTURE])


@pytest.fixture
def container_item(on_the_bed):
    resolved = with_entry(container_space()[0], RUN)
    return _item(f"{_FRAME_CONTRACT}[{cell_label(resolved)}]", resolved)


def test_a_conformance_only_selection_is_accepted(container_item):
    lab_cell = with_entry(hermetic_space()[0], RUN)
    refuse_mixed_selection(
        [container_item, _item(f"{_FRAME_CONTRACT}[{cell_label(lab_cell)}]", lab_cell)]
    )


def test_an_integration_only_selection_is_accepted():
    refuse_mixed_selection([_sweeping_item()])


def test_an_integration_item_that_does_not_sweep_is_accepted_beside_container_cells(
    container_item,
):
    refuse_mixed_selection([container_item, _item(_PLAIN_INTEGRATION_ID, fixturenames=["x"])])


def test_a_selection_of_both_is_refused_naming_both(container_item):
    sweeping = _sweeping_item()
    with pytest.raises(pytest.UsageError) as refused:
        refuse_mixed_selection([container_item, sweeping])
    assert container_item.nodeid in str(refused.value)
    assert sweeping.nodeid in str(refused.value)


def test_a_container_item_is_known_by_its_nodeid_alone(container_item):
    with pytest.raises(pytest.UsageError):
        refuse_mixed_selection([_item(container_item.nodeid), _sweeping_item()])
