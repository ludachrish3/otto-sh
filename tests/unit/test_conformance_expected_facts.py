"""The expected results say of otto what otto declares of itself.

The contracts take what they expect from ``tests/conformance/expected.toml`` and never from otto.
These tests are where the two meet: the day a host class declares something else, one of them is
red and the file is reviewed. They open no host.
"""

import functools
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from otto.host.docker_host import DockerContainerHost
from otto.host.factory import create_host_from_dict
from otto.host.local_host import LocalHost
from otto.host.options import UNESCAPED_IAC
from tests._fixtures.expected_entries import asked_cells
from tests.conformance import _cells, _expected, _options, _terminals
from tests.conformance import test_identity_command_contract as _command
from tests.conformance import test_identity_transfer_contract as _moves
from tests.conformance import test_input_contract as _input
from tests.conformance import test_path_home_user_contract as _home
from tests.conformance import test_transfer_contract as _transfers
from tests.conformance._bed import bed_exact_output, build_bed_host
from tests.conformance._cells import LOOPBACK_SSH
from tests.conformance._entry import CONTAINER, LOCAL_FAMILY
from tests.conformance._expected import ITEM, KNOWN_FAILURE, UNCLASSIFIED
from tests.conformance._expected_at import answer, refusal
from tests.conformance._output_cases import unescaped
from tests.conformance._promise import declared_parts, runnable
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._transfer import (
    opens_its_own_connection,
    signs_in_for_itself,
    transfer_backend_of,
)

# What the suite expects, held against what otto declares; the suite runs on one Python.
pytestmark = pytest.mark.interpreter_agnostic


_bed_host = functools.cache(build_bed_host)


@functools.cache
def _loopback(root: Path, term: str, transfer: str) -> Any:
    endpoint = _cells.LoopbackEndpoint(port=1, client_key=root / "k", known_hosts=root / "h")
    _cells.make_loopback_target(root, endpoint)
    entry = _cells._loopback_entry(root)
    return create_host_from_dict(
        {**_cells.entry_of(entry), "term": term, "transfer": transfer},
        element=_cells.element_of(entry),
    )


@pytest.fixture(scope="module")
def host_of(tmp_path_factory):
    """The host otto builds for a cell, which is never opened; a container's class."""
    root = tmp_path_factory.mktemp("loopback")

    def built(resolved: ResolvedCell) -> Any:
        if resolved.family == CONTAINER:
            return DockerContainerHost
        if resolved.family == LOCAL_FAMILY:
            return LocalHost()
        if resolved.kind == LOOPBACK_SSH:
            return _loopback(
                root / resolved.cell.transfer, resolved.cell.term, resolved.cell.transfer
            )
        return _bed_host(resolved.cell)

    return built


def test_an_option_is_refused_where_the_host_class_declares_it_refused(host_of) -> None:
    for resolved in asked_cells()["exec-options"]:
        declared = host_of(resolved).capabilities
        refused = {
            "expects": declared.expects.limitation is not None,
            "sudo": declared.sudo.limitation is not None,
            "user": declared.user_refusal is not None,
        }
        said = {one: not _options.honours(resolved, one) for one in refused}
        assert said == refused, cell_label(resolved)


def test_an_option_part_is_not_covered_where_it_has_no_stimulus() -> None:
    """Every arm that can be built is asked, and every arm the file expects can be built."""
    for resolved in asked_cells()["exec-options"]:
        login = "someone" if resolved.vocabulary.whoami_command else None
        built = [arm.name for arm in _options.arms(resolved, login=login)]
        assert built == runnable(resolved, "exec-options"), cell_label(resolved)


def test_a_mode_is_refused_where_the_transfer_declares_none(host_of) -> None:
    for resolved in asked_cells()["transfer-mode"]:
        backend = transfer_backend_of(host_of(resolved), resolved.cell, refusal_tail="no mode")
        refused = refusal(resolved, "transfer-mode") is not None
        assert refused == (not backend.supports_mode), cell_label(resolved)


def test_a_progress_bar_moves_as_often_as_the_transfer_declares(host_of) -> None:
    for resolved in asked_cells()["transfer-progress"]:
        backend = transfer_backend_of(host_of(resolved), resolved.cell, refusal_tail="no stride")
        declared = backend.effective_progress_granularity()
        said = answer(resolved, "transfer-progress")
        assert said is not None, cell_label(resolved)
        assert (said.get("put"), said.get("get")) == (declared.put, declared.get), cell_label(
            resolved
        )


def test_0xff_is_unescaped_where_the_console_declares_it() -> None:
    for resolved in asked_cells()["exec-output-exact"]:
        told = answer(resolved, "exec-output-exact")
        real = resolved.family not in (CONTAINER, LOCAL_FAMILY) and resolved.kind != LOOPBACK_SSH
        declared = bed_exact_output(resolved.cell) if real else None
        assert unescaped(told) == (declared is UNESCAPED_IAC), cell_label(resolved)


@pytest.mark.parametrize(
    ("issue", "declares"), [(2284, signs_in_for_itself), (2306, opens_its_own_connection)]
)
def test_a_defect_of_a_kind_of_transfer_names_every_one_of_that_kind(issue, declares) -> None:
    """A transfer that is added with the same declaration is in the entry, or this is red."""
    transfers = {cell.cell.transfer for cell in asked_cells()["identity-transfer"]}
    filed = [
        entry
        for listed in _expected.entries().values()
        for entry in listed
        if entry.kind == KNOWN_FAILURE and entry.issue == issue
    ]
    assert filed
    for entry in filed:
        assert set(entry.where["transfer"]) == {one for one in transfers if declares(one)}


def _of_item(behaviour: str, judged: str) -> "Callable[[ResolvedCell], dict[str, str]]":
    """Of an item without named parts: what its judge takes, on the routes of the file, which is
    what its contract asks too."""
    return lambda resolved: {ITEM: judged} if refusal(resolved, behaviour) else {}


def _of_arms(resolved: ResolvedCell) -> "dict[str, str]":
    owed = {arm.name: arm.expected for arm in _options.arms(resolved, login=None)}
    return {name: one.__name__ for name, one in owed.items() if isinstance(one, type)}


def _of_subjects(module: Any, refused: "Callable[[ResolvedCell], list[Any]]") -> Any:
    return lambda resolved: {
        part: one.refusal.raises.__name__
        for one in refused(resolved)
        for part in module.subject_parts(one)
    }


_NO_TERMINAL = _terminals.REFUSAL.__name__
_JUDGED: "dict[str, Callable[[ResolvedCell], dict[str, str]]]" = {
    **{
        name: _of_item(name, judged)
        for name, judged in {
            "frame-output": _NO_TERMINAL,
            "frame-session": _NO_TERMINAL,
            "terminal-switch": _NO_TERMINAL,
            "typed-input-bel": _input.REFUSAL.__name__,
            "transfer-recursive": _transfers.RECURSION_REFUSAL.__name__,
            "transfer-mode": UNCLASSIFIED,
        }.items()
    },
    "exec-options": _of_arms,
    "identity-command-root-refused": lambda _: {
        _command.ROOT_REFUSED: _command.ROOT_CALL.refusal.raises.__name__
    },
    "identity-transfer-console-refused": _of_subjects(_moves, _moves.console_refused_subjects),
    "transfer-path-relative-user-console-refused": _of_subjects(_home, _home.console_refused),
    "transfer-path-named-home": lambda _: dict.fromkeys(("name-put", "name-get"), UNCLASSIFIED),
}
"""By behaviour, what its judges take as each part's refusal on a route: the class. Written out,
so a behaviour whose last refusal leaves the file is still asked about."""


def test_every_refusal_of_the_file_has_a_judge_and_every_judge_a_refusal() -> None:
    listed = _expected.entries().items()
    assert {name for name, every in listed if any(one.refusal for one in every)} == _JUDGED.keys()


@pytest.mark.parametrize("behaviour", _JUDGED)
def test_each_refusal_is_the_one_its_judge_takes(behaviour) -> None:
    for resolved in asked_cells()[behaviour]:
        said = {
            part: entry.refusal
            for part in declared_parts(resolved, behaviour)
            if (entry := refusal(resolved, behaviour, part)) is not None
        }
        assert said == _JUDGED[behaviour](resolved), cell_label(resolved)
