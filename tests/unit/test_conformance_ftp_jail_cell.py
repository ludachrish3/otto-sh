"""The bed's chrooted ftp cell: its facts, its open, its draw, its domain and its records.

All hostless: the cell is resolved from its descriptor and the committed lab
data, the open goes to a fake bed opener, and the draw and the domain are
driven through the conformance conftest's own hooks.
"""

import asyncio
import contextlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.collate_support_matrix import collate
from tests._fixtures.ftp_jail import SCRIPT, ftp_jail
from tests._fixtures.profiles import Cell
from tests._fixtures.support_matrix import MATRIX_PATH
from tests.conformance import _ftp_jail_cell, _path_domain, _spaces
from tests.conformance import conftest as _conformance_conftest
from tests.conformance import test_path_contract as _path_contract
from tests.conformance._bed import bed_vocabulary
from tests.conformance._cells import hermetic_space
from tests.conformance._expected import CONTROL
from tests.conformance._ftp_jail_cell import (
    BED_FTP_JAIL,
    FTP_JAIL_CELL,
    ftp_jail_space,
    server_dir,
    transfer_dir,
)
from tests.conformance._observation import observation_record, profile_for
from tests.conformance._promise import known_failure
from tests.conformance._sample import cell_label
from tests.conformance._venue import BED, HERMETIC

_LABEL = f"{BED_FTP_JAIL}[test3-ftpjail:ssh:ftp]"
_CONTRACTS = (
    "test_each_half_of_a_transfer_is_the_source",
    "test_a_name_with_a_space_is_one_file",
    "test_two_sources_with_one_name_do_not_replace_each_other",
)
_CONTROLS = (
    "test_control_a_byte_changed_on_one_side_is_refused",
    "test_control_a_file_of_half_the_name_is_refused",
    "test_control_the_first_file_replaced_is_refused",
)


@pytest.fixture
def on_the_bed(monkeypatch):
    """Resolve the chrooted cell as the bed venue does, with no bed reached."""
    monkeypatch.setattr(_ftp_jail_cell, "current_venue", lambda: BED)


def test_the_cell_is_test3_over_ssh_with_ftp_in_the_login_s_writable_dir(on_the_bed):
    (resolved,) = ftp_jail_space()
    jail = ftp_jail()
    assert cell_label(resolved) == _LABEL
    assert resolved.family == "unix"
    assert resolved.vocabulary == bed_vocabulary("test3")
    assert resolved.remote_scratch is not None
    assert resolved.remote_scratch(Path("/runner")) == Path(jail.root, "vagrant", jail.writable)
    assert FTP_JAIL_CELL.port == jail.port
    assert resolved.proxied is None
    assert resolved.open_shell_host is None


def test_the_cell_is_a_bed_cell_only(monkeypatch):
    monkeypatch.setattr(_ftp_jail_cell, "current_venue", lambda: HERMETIC)
    assert ftp_jail_space() == []


def test_a_control_transfers_by_the_server_path_on_the_jail_alone(on_the_bed):
    (jail_cell,) = ftp_jail_space()
    scratch = Path("/tmp")
    assert transfer_dir(jail_cell, scratch) == server_dir() == Path("/", ftp_jail().writable)
    for resolved in hermetic_space():
        assert transfer_dir(resolved, scratch) == scratch


class _Opened:
    """A fake bed opener: records what it was asked, and fails the open when told to."""

    def __init__(self, *, refuses: bool) -> None:
        self.refuses = refuses
        self.asked: "list[tuple[Cell, object]]" = []

    def opener_for(self, cell, *, options=None):
        self.asked.append((cell, options))

        @contextlib.asynccontextmanager
        async def opener():
            if self.refuses:
                raise RuntimeError("bed host 'test3' did not answer over ssh/ftp")
            yield SimpleNamespace(name="test3")

        return opener


def _open_with(monkeypatch, opened: _Opened, body=None):
    monkeypatch.setattr(_ftp_jail_cell, "_opener_for", opened.opener_for)
    (resolved,) = ftp_jail_space()

    async def run():
        async with resolved.open_host() as host:
            if body is not None:
                body(host)

    asyncio.run(run())


def test_the_open_is_the_bed_opener_of_test3_with_ftp_on_the_jail_port(on_the_bed, monkeypatch):
    opened = _Opened(refuses=False)
    _open_with(monkeypatch, opened)
    assert opened.asked == [
        (Cell("test3", "ssh", "ftp"), {"ftp_options": {"port": ftp_jail().port}})
    ]


def test_an_open_that_fails_names_the_provisioning(on_the_bed, monkeypatch):
    with pytest.raises(RuntimeError) as caught:
        _open_with(monkeypatch, _Opened(refuses=True))
    message = str(caught.value)
    assert SCRIPT.name in message
    assert '--provision-with "test3 ftp-jail"' in message
    assert str(ftp_jail().port) in message
    assert "could not open test3-ftpjail" in message
    assert "did not answer" in str(caught.value.__cause__)


class _BodyError(Exception):
    pass


def test_a_failure_after_the_open_is_raised_as_it_is(on_the_bed, monkeypatch):
    def body(_host):
        raise _BodyError

    with pytest.raises(_BodyError):
        _open_with(monkeypatch, _Opened(refuses=False), body)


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


_MODULES = {
    "jail": SimpleNamespace(__name__="jail", FTP_JAIL_CELLS=True),
    "both": SimpleNamespace(__name__="both", FTP_JAIL_CELLS=True, CONTAINER_CELLS=True),
    "ordinary": SimpleNamespace(__name__="ordinary"),
}


@pytest.fixture
def hermetic_venue_with_the_jail(monkeypatch, on_the_bed):
    """The hermetic space as the venue's, with the chrooted cell resolvable beside it."""
    monkeypatch.setattr(_spaces, "_SPACE", hermetic_space())
    monkeypatch.setattr(_conformance_conftest._container_cells, "current_venue", lambda: BED)
    _path_domain._venue_domain.cache_clear()
    yield
    _path_domain._venue_domain.cache_clear()


@pytest.mark.parametrize("order", [("jail", "both", "ordinary"), ("ordinary", "both", "jail")])
def test_only_an_opted_in_module_draws_the_jail(hermetic_venue_with_the_jail, order):
    before = [cell_label(resolved) for resolved in _spaces._SPACE]
    config = SimpleNamespace(stash=pytest.Stash(), getoption=lambda name, default=None: default)
    labels = {}
    for name in order:
        metafunc = _RecordingMetafunc(config, _MODULES[name])
        _conformance_conftest.pytest_generate_tests(metafunc)
        labels[name] = metafunc.labels
    assert _LABEL not in labels["ordinary"]
    assert labels["jail"] == [*labels["ordinary"], _LABEL]
    assert _LABEL in labels["both"]
    assert [label for label in labels["both"] if label != _LABEL] != labels["ordinary"]
    assert [cell_label(resolved) for resolved in _spaces._SPACE] == before


def test_extras_are_read_in_one_order_whatever_the_module_sets():
    assert _spaces.extras_of(vars(_MODULES["both"])) == (
        "CONTAINER_CELLS",
        "FTP_JAIL_CELLS",
    )
    assert _spaces.extras_of(vars(_MODULES["ordinary"])) == ()
    assert _spaces.extras_of({"FTP_JAIL_CELLS": 1}) == ()


@pytest.mark.parametrize("opted_first", [True, False], ids=["opted first", "ordinary first"])
def test_the_jail_is_in_the_domain_of_the_opted_in_module_only(
    hermetic_venue_with_the_jail, opted_first
):
    (jail_cell,) = ftp_jail_space()
    before = [cell_label(resolved) for resolved in _spaces._SPACE]
    ordinary = _path_domain.path_domain(hermetic_space())
    _path_domain._venue_domain.cache_clear()
    asks = [
        ("opted", lambda: _path_contract.applicable_cell(jail_cell)),
        ("ordinary", lambda: _path_domain.in_path_domain(jail_cell)),
    ]
    answers = {name: ask() for name, ask in (asks if opted_first else asks[::-1])}
    assert answers == {"opted": True, "ordinary": False}
    for resolved in hermetic_space():
        assert _path_contract.applicable_cell(resolved) is (cell_label(resolved) in ordinary)
    assert [cell_label(resolved) for resolved in _spaces._SPACE] == before


def test_each_contract_on_the_jail_is_its_own_known_failure_and_no_control_is(on_the_bed):
    """The server refuses every host path, so a put and a get fail; the duplicate contract takes a
    clean refusal of both sources, and its transfer's own known failure is never reached there."""
    (jail_cell,) = ftp_jail_space()
    for row, parts in (
        ("transfer-path-checksum", {"put", "get"}),
        ("transfer-path-space", {"put", "get"}),
        ("transfer-path-duplicate", None),
    ):
        known = known_failure(jail_cell, row)
        assert (None if known is None else known.raises.parts) == parts, row
        assert known_failure(jail_cell, row, CONTROL) is None, row


def test_a_jail_record_names_no_profile_and_the_collator_discards_it(on_the_bed):
    committed = json.loads(MATRIX_PATH.read_text())
    (resolved,) = ftp_jail_space()
    contract = f"tests/conformance/test_path_contract.py::{_CONTRACTS[0]}"
    assert profile_for(resolved.cell.element) is None
    record = observation_record(
        resolved=resolved,
        venue=BED,
        contract=contract,
        nodeid=f"{contract}[{cell_label(resolved)}]",
        outcome="xfailed",
    )
    assert record["profile"] is None

    result = collate(committed, [record])

    assert result.kept == 0
    reasons = [bucket.reason for bucket in result.discarded]
    assert any(reason.startswith("names no profile column") for reason in reasons), reasons
    assert result.matrix["cells"] == committed["cells"]


def test_an_opted_in_unmarked_module_whose_extras_add_no_cell_takes_the_session_draw(
    monkeypatch, caplog
):
    """Off the bed the jail adds no cell, so the opting module draws the session's own cells.

    The same list object, no memo entry of its own and no second draw line.
    """
    monkeypatch.setattr(_ftp_jail_cell, "current_venue", lambda: HERMETIC)
    monkeypatch.setattr(_spaces, "_SPACE", hermetic_space())
    monkeypatch.setattr(_conformance_conftest._entry, "entries_declared", lambda contract: [])
    monkeypatch.setattr(_conformance_conftest._entry, "legs_declared", lambda contract: [])
    config = SimpleNamespace(stash=pytest.Stash(), getoption=lambda name, default=None: default)
    with caplog.at_level("INFO"):
        session = _conformance_conftest._drawn_cells(config)
        opted = _conformance_conftest._drawn_for(
            config, "tests/conformance/opted.py::test_x", extras=("FTP_JAIL_CELLS",)
        )
    assert opted is session
    assert _conformance_conftest._DRAWN_WITH_EXTRAS_KEY not in config.stash
    draws = [record for record in caplog.records if "conformance: venue=" in record.getMessage()]
    assert len(draws) == 1, [record.getMessage() for record in draws]
