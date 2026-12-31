"""What the BED conformance venue offers, asserted with no bed.

The bed venue's space is a pure function of the committed lab data under
``tests/_fixtures/lab_data/`` -- which hosts declare which lab, and which
``(term, transfer)`` menus the hosts otto builds from those entries report.
So its size, its order, its de-duplication and its kinds are all assertable
here, in the hostless lane, and nothing in this file contacts a host.

Not to be confused with :mod:`otto.testing.conformance`, which asserts that
pluggable *backend interfaces* conform. This covers the *host contract*
conformance suite's BED cell resolution under ``tests/conformance/``.
"""

import asyncio
import contextlib
import dataclasses
import fcntl
import functools
import importlib
import os
import re
import signal
import subprocess
import sys
import tempfile
import types
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable, Iterator, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest import mock

import asyncssh
import pytest
from typing_extensions import Self

from otto.context import try_get_context
from otto.host.command_frame import FRAME_CLASSES, SessionMarkers
from otto.host.element import Element
from otto.host.embedded_filesystem import build_filesystem
from otto.host.embedded_host import EmbeddedHost
from otto.host.errors import (
    ConsoleError,
    ConsoleLoggedInError,
    HostUnreachableError,
    PasswordRefusedError,
    UnsupportedOptionError,
    terminal_refusal,
)
from otto.host.host import BaseHost
from otto.host.identity import ROOT_LOGIN
from otto.host.login_proxy import LoginProxyError
from otto.host.options import UNESCAPED_IAC, ConsoleOptions
from otto.host.remote_host import RemoteHost
from otto.host.session import _SESSION_ID_LEN, NEVER_RAN
from otto.host.transfer.base import aggregate_transfer
from otto.host.unix_host import UnixHost
from otto.result import CommandResult, Result, Results, Status
from otto.testing import EXACT_OUTPUT_CASES, OutputCase
from tests._fixtures._console_lock import GATE_NAME, RESOURCE_NAME, console_access
from tests._fixtures.app_shells import RunAnsweredShell
from tests._fixtures.bed_locks import BED_LOCK_ROOT_ENV
from tests._fixtures.conformance_child import conformance_child_env
from tests._fixtures.labdata import (
    element_of,
    entry_of,
    flat_hosts,
    host_data,
    host_data_console,
    lab_json_v2,
)
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.profiles import (
    Cell,
    HostAxes,
    _ensure_custom_frames,
    axes_for,
    axis_space,
)
from tests._fixtures.run_state import cleared_run_state
from tests._fixtures.shell_transcripts import recordings, zephyr_recorded_output
from tests._fixtures.support_matrix import (
    collect_conformance_nodeids,
    discover_contracts,
    part_of_planned_element,
)
from tests._fixtures.witness_shell import RUNNING, STOPPED, FakeWitnesses
from tests.conformance import _answer as _answer_helpers
from tests.conformance import (
    _bed,
    _console_safety,
    _container_cells,
    _ftp_jail_cell,
    _identity,
    _lab_context,
    _login_seen,
    _options,
    _output_cases,
    _owned_files,
    _path_domain,
    _spaces,
)
from tests.conformance import _entry as _entry_module
from tests.conformance import _vocabulary as _vocabulary_module
from tests.conformance import conftest as _conformance_conftest
from tests.conformance import test_cancel_contract as _cancel_contract
from tests.conformance import test_dry_run_contract as _dry_run_contract
from tests.conformance import test_exec_contract as _exec_contract
from tests.conformance import test_frame_app_shell_contract as _frame_app_shell_contract
from tests.conformance import test_frame_contract as _frame_contract
from tests.conformance import test_frame_identity_contract as _frame_identity_contract
from tests.conformance import test_frame_session_contract as _frame_session_contract
from tests.conformance import test_identity_command_contract as _identity_command_contract
from tests.conformance import test_identity_root_refused_contract as _identity_root_refused_contract
from tests.conformance import test_options_contract as _options_contract
from tests.conformance import test_output_contract as _output_contract
from tests.conformance import test_path_contract as _path_contract
from tests.conformance import test_path_home_contract as _path_home_contract
from tests.conformance import (
    test_path_home_user_console_contract as _path_home_user_console_contract,
)
from tests.conformance import test_path_home_user_contract as _path_home_user_contract
from tests.conformance import test_state_contract as _state_contract
from tests.conformance import test_terminal_contract as _terminal_contract
from tests.conformance import test_timeout_contract as _timeout_contract
from tests.conformance._answer import answer_domain, offers_the_form
from tests.conformance._bed import (
    _POSIX_SCRATCH_DIR,
    BED_BUSYBOX,
    BED_LABS,
    BED_TECH,
    BED_UNIX,
    BED_ZEPHYR,
    LABS_NOT_CROSSED,
    bed_kind,
    bed_scratch_dir,
    bed_space,
    build_bed_host,
)
from tests.conformance._cells import STAND_IN_USER, hermetic_space
from tests.conformance._console_safety import (
    FAMILY_RESOURCE_NAME,
    opens_a_single_client_console,
    serialized_console,
    unhonored_console_lock,
)
from tests.conformance._controls import discover_controls
from tests.conformance._entry import (
    CONTAINER,
    EXEC,
    RUN,
    SESSION,
    crossed,
    hooked_leg,
    selection_of,
    space_for,
    terminal_values,
)
from tests.conformance._evidence import read_manifest
from tests.conformance._framing import framing_leak
from tests.conformance._known_failure import (
    REFUSED_LOGIN_ISSUE,
    ROOT_REFUSAL_ISSUE,
    KnownFailure,
)
from tests.conformance._lab_context import BED_LAB_NAME, bed_lab, hop_targets
from tests.conformance._mints import watch_mints
from tests.conformance._observation import (
    CONTROL,
    DOMAIN_EXCLUSION,
    OBSERVATION,
)
from tests.conformance._owned_files import OwnedFileError, UnrecoveredError
from tests.conformance._parts import NOT_THE_KNOWN, PartsFailed, parts_failed
from tests.conformance._path_domain import NAME_LIMIT, path_domain
from tests.conformance._recording import domain_exclusions
from tests.conformance._resolved import (
    ELEVATION,
    OWN_LOGIN,
    PROXY,
    SERVER_REFUSED,
    STAND_IN,
    ProxyUser,
    ResolvedCell,
    SudoFact,
    Target,
)
from tests.conformance._sample import cell_label
from tests.conformance._terminals import owed_mode
from tests.conformance._transferred import done_result, failed_result
from tests.conformance._venue import (
    BED_ONLY_MODULES,
    GUESTS,
    UNIX,
    part_of_element,
)
from tests.conformance._vocabulary import (
    BUSYBOX,
    OTTO_SENTINEL_PREFIX,
    POSIX,
    ZEPHYR_SHELLS,
    OutputArm,
    Vocabulary,
    vocabulary_for,
)
from tests.conformance._witness import fake_witnesses
from tests.conformance.test_timeout_contract import _BUDGET_S
from tests.conformance.test_transfer_contract import _PAYLOAD_NAME, applicable_cell
from tests.conftest import remote_name

pytestmark = pytest.mark.interpreter_agnostic

# The framing check counts a marker only when its id was minted; the scripted
# hosts mint theirs through the product, so the mints are watched here as the
# conformance conftest watches them.
watch_mints()

# THE RECORDED ORDER. Not derived, not sorted, not regenerated at import: a
# recorded expectation is the only thing that can see a STABLE-BUT-WRONG
# order, which is precisely what comparing two calls of the same
# implementation cannot (measured -- see
# `test_bed_space_order_does_not_move_between_calls` below).
#
# It reads lab-major in `BED_LABS` order, then the lab file's own host order,
# then each host's term-major crossing of the menus IT reported. `test2`
# leading with `telnet` where `test1` and `test3` lead with `ssh` is not a
# transcription slip: it is what the host reports, and a sort here or in the
# resolver would be inventing a value the host did not give.
#
# `test1` appears ONCE, under `unix`, though it declares membership in
# `busybox` as well -- the de-duplication keeps first appearance.
#
# The `console` term crosses without `nc` (otto drops it from the menu a
# console resolves from), so `test2` has three console cells, not four, and
# `bb1350` one, not two.
RECORDED_ORDER = [
    ("test1", "ssh", "scp"),
    ("test1", "ssh", "sftp"),
    ("test1", "ssh", "ftp"),
    ("test1", "ssh", "nc"),
    ("test1", "telnet", "scp"),
    ("test1", "telnet", "sftp"),
    ("test1", "telnet", "ftp"),
    ("test1", "telnet", "nc"),
    ("test2", "telnet", "nc"),
    ("test2", "telnet", "scp"),
    ("test2", "telnet", "sftp"),
    ("test2", "telnet", "ftp"),
    ("test2", "ssh", "nc"),
    ("test2", "ssh", "scp"),
    ("test2", "ssh", "sftp"),
    ("test2", "ssh", "ftp"),
    ("test2", "console", "scp"),
    ("test2", "console", "sftp"),
    ("test2", "console", "ftp"),
    ("test3", "ssh", "scp"),
    ("test3", "ssh", "sftp"),
    ("test3", "ssh", "ftp"),
    ("test3", "ssh", "nc"),
    ("test3", "telnet", "scp"),
    ("test3", "telnet", "sftp"),
    ("test3", "telnet", "ftp"),
    ("test3", "telnet", "nc"),
    ("bb1161", "telnet", "shell"),
    ("bb1161", "telnet", "nc"),
    ("bb1211", "telnet", "shell"),
    ("bb1211", "telnet", "nc"),
    ("bb1281", "telnet", "shell"),
    ("bb1281", "telnet", "nc"),
    ("bb1310", "telnet", "shell"),
    ("bb1310", "telnet", "nc"),
    ("bb1350", "telnet", "shell"),
    ("bb1350", "telnet", "nc"),
    ("bb1350", "ssh", "shell"),
    ("bb1350", "ssh", "nc"),
    ("bb1350", "console", "shell"),
    ("test4", "ssh", "scp"),
    ("test4", "ssh", "sftp"),
    ("test4", "ssh", "ftp"),
    ("test4", "ssh", "nc"),
    ("test4", "telnet", "scp"),
    ("test4", "telnet", "sftp"),
    ("test4", "telnet", "ftp"),
    ("test4", "telnet", "nc"),
    ("zephyr37_fat", "telnet", "console"),
    ("zephyr37_lfs", "telnet", "console"),
    ("zephyr37_nofs", "console", "console"),
    ("zephyr27_fat", "telnet", "console"),
    ("zephyr44_lfs", "telnet", "console"),
    ("zephyr37_llext", "console", "console"),
    ("zephyr44_llext", "console", "console"),
]


def _triples(space):
    return [(r.cell.element, r.cell.term, r.cell.transfer) for r in space]


def test_bed_space_is_not_empty():
    """F5: the ``NotImplementedError`` this venue replaces existed for this.

    An empty space satisfies every sampling assertion vacuously, so a run
    that resolved nothing would be indistinguishable from a run that
    certified everything.
    """
    assert bed_space(), "an empty bed space certifies everything and asserts nothing"


def test_bed_space_crosses_every_bed_lab_host():
    """Every family the bed actually has must be reachable in the space."""
    elements = {r.cell.element for r in bed_space()}
    assert "test1" in elements, f"the unix lab is missing from the bed space: {sorted(elements)}"
    assert any(e.startswith("zephyr") for e in elements), sorted(elements)
    assert any(e.startswith("bb") for e in elements), sorted(elements)


def test_every_bed_lab_contributes_at_least_one_host():
    """A lab named in ``BED_LABS`` that contributes nothing is a silent hole.

    ``axis_space`` raises on a lab NO host declares, so a typo cannot survive
    -- but a lab whose cells were all dropped downstream would look exactly
    like a lab that was never listed.
    """
    space = bed_space()
    for lab in BED_LABS:
        members = {c.element for c in axis_space(lab, BED_TECH)}
        offered = {r.cell.element for r in space} & members
        assert offered, f"lab {lab!r} contributed no host to the bed space"


def test_bed_labs_names_every_lab_the_bed_data_declares():
    """A lab added to the bed data and placed nowhere here is coverage nobody asked for.

    Reads the memberships out of the lab file rather than restating them, so
    the day a new lab appears this fails and names it instead of the venue
    quietly continuing to cross the old three. Every declared lab is either
    crossed (``BED_LABS``) or excluded by name (``LABS_NOT_CROSSED``), never
    both and never neither.
    """
    # ``with_labs``: since v2 the memberships live on the ELEMENT as patterns;
    # this resolves them back against the declared lab names.
    hosts = flat_hosts(BED_TECH, with_labs=True)
    declared = {lab for host in hosts for lab in (host.get("labs") or [])}
    assert LABS_NOT_CROSSED.isdisjoint(BED_LABS), sorted(LABS_NOT_CROSSED & set(BED_LABS))
    assert declared == set(BED_LABS) | LABS_NOT_CROSSED, (
        f"{BED_TECH} lab data declares labs {sorted(declared)} but the bed venue "
        f"crosses {sorted(BED_LABS)} and excludes {sorted(LABS_NOT_CROSSED)}"
    )


def test_bed_space_order_matches_the_recorded_expectation():
    """The order is pinned against a RECORD, because self-comparison cannot see it.

    This is the fix for the ordering test the plan predicted would be blind:
    ``test_bed_space_order_does_not_move_between_calls`` compares two calls of
    one implementation, so any stable order passes it, right or wrong.
    MEASURED: reversing the ``unix`` lab's cells inside ``bed_space`` leaves
    that test green and reddens this one.
    """
    assert _triples(bed_space()) == RECORDED_ORDER


def test_bed_space_order_does_not_move_between_calls():
    """Catches an order that moves WITHIN a process. It cannot catch a wrong one.

    A space ordered by a ``set`` of strings, or a generator consumed once,
    reorders between two calls and is caught here. A stable-but-wrong order
    is invisible to this test by construction -- measured, see
    ``test_bed_space_order_matches_the_recorded_expectation`` above, which is
    the guard that sees it. Kept because the two failure modes are different:
    that one pins WHICH order, this one pins that there is only one.
    """
    assert _triples(bed_space()) == _triples(bed_space())


def test_bed_menus_are_emitted_in_the_hosts_own_order_never_sorted():
    """``test2``'s term menu leads with ``telnet``; the space must say so.

    The discriminator is real rather than theoretical: ``test1`` and ``test3``
    report ``['ssh', 'telnet']``, so a resolver that sorted, or that imposed
    any canonical menu order, would agree with two hosts out of three and
    disagree with ``test2``. Asserted against what ``axes_for`` reports for
    ``test2`` rather than against the literal ``telnet``, so this pins the
    RULE (host order wins) and not today's lab file.
    """
    terms = axes_for("test2", BED_TECH).terms
    seen = list(dict.fromkeys(r.cell.term for r in bed_space() if r.cell.element == "test2"))
    assert seen == terms, f"test2's terms came out {seen}, but the host reports {terms}"


def test_no_bed_cell_is_offered_twice():
    """A duplicate takes two of the sampler's slots and asserts one contract twice.

    ``draw`` samples without replacement and ranks on the cell's label, so
    two identical cells rank identically and both land in the same draw --
    while the run's ``drew N of M`` line still reads correctly.
    """
    cells = [r.cell for r in bed_space()]
    dupes = [cell for cell, n in Counter(cells).items() if n > 1]
    assert not dupes, f"the bed space offers {len(dupes)} cell(s) twice: {dupes}"


def test_the_bed_labs_overlap_so_the_dedup_is_not_vacuous():
    """The guard above must be able to FAIL. Today it can, and this proves it.

    ``test_no_bed_cell_is_offered_twice`` only means something while the raw
    concatenation actually contains a repeat. It does: ``test1`` declares
    membership in both ``unix`` and ``busybox``, so ``BED_LABS`` concatenated
    without de-duplication is 63 cells with ``test1``'s 8 listed twice. If a
    future lab-data edit ends that overlap, this fails and says so, rather
    than letting the de-duplication quietly become untested code.
    """
    raw = [cell for lab in BED_LABS for cell in axis_space(lab, BED_TECH)]
    repeats = sorted({cell.element for cell, n in Counter(raw).items() if n > 1})
    assert repeats, (
        f"no host in {sorted(BED_LABS)} declares two of those labs any more, so "
        f"test_no_bed_cell_is_offered_twice can no longer fail -- either the "
        f"de-duplication in bed_space() is now dead code, or this data changed by "
        f"accident"
    )


def test_bed_cell_labels_are_unique():
    """The sampler's rank is keyed on the label; a collision reweights the space.

    Distinct cells are not sufficient on their own -- the label also carries
    the kind, so this is what pins that the pair together names one cell.
    """
    labels = [cell_label(r) for r in bed_space()]
    assert len(labels) == len(set(labels))


def test_every_bed_cell_names_how_it_was_built():
    """``kind`` is what the run logs; an unnamed cell is unreproducible."""
    for resolved in bed_space():
        assert resolved.kind in {BED_UNIX, BED_BUSYBOX, BED_ZEPHYR}, (
            f"{resolved.cell.element} resolved to kind {resolved.kind!r}"
        )


def test_the_bed_space_covers_more_than_one_kind():
    """Otherwise every kind assertion here passes for the wrong reason."""
    kinds = {r.kind for r in bed_space()}
    assert kinds == {BED_UNIX, BED_BUSYBOX, BED_ZEPHYR}, kinds


def test_bed_kind_is_not_read_off_the_lab_name():
    """``test4`` declares the ``embedded`` lab and is a plain GNU unix VM.

    A kind derived from the lab a host belongs to calls it a Zephyr guest and
    would then assert Zephyr expectations against a Debian box.
    """
    assert "test4" in {c.element for c in axis_space("embedded", BED_TECH)}
    assert bed_kind("test4") == BED_UNIX


def test_bed_kind_is_not_read_off_os_type():
    """Four BusyBox guests declare ``os_type: "unix"`` (with ``command_frame: "ash"``).

    Only bb1350 selects the ``busybox`` profile.

    A kind read off ``os_type`` files them as plain unix hosts, and the
    pinned-userland axis -- the entire reason those guests exist -- vanishes.
    """
    entry = next(host for host in flat_hosts(BED_TECH) if host["element"] == "bb1161")
    assert entry["os_type"] == "unix"
    assert bed_kind("bb1161") == BED_BUSYBOX


def test_bed_kind_is_read_off_the_userland_not_the_element_name(monkeypatch):
    """Every Zephyr guest in this lab is *named* ``zephyr*``; that is a coincidence.

    INJECTS the hostile condition rather than inheriting it: a host whose
    name says nothing and whose userland says ``zephyr-9.9``. An
    ``element.startswith("zephyr")`` sniff passes every real assertion in
    this file and fails here.
    """
    axes = HostAxes(
        os_type="renamed-profile",
        userland="zephyr-9.9",
        terms=["telnet"],
        transfers=["console"],
        hop_depth=1,
        docker_capable=False,
    )
    monkeypatch.setattr(_bed, "axes_for", lambda element, tech: axes)
    assert bed_kind("a-name-that-says-nothing") == BED_ZEPHYR


def test_an_unrecognised_userland_has_no_kind(monkeypatch):
    """A new userland layer must announce itself, not be filed under unix.

    Falling back to a default bucket is the failure that cannot be seen from
    a passing run: the cells would resolve, the contracts would run, and they
    would carry the wrong expectations under a kind that names the wrong
    machinery.
    """
    axes = HostAxes(
        os_type="unix",
        userland="toybox-0.8.11",
        terms=["ssh"],
        transfers=["scp"],
        hop_depth=0,
        docker_capable=False,
    )
    monkeypatch.setattr(_bed, "axes_for", lambda element, tech: axes)
    with pytest.raises(
        ValueError, match=re.escape("no bed venue kind for userland 'toybox-0.8.11'")
    ):
        bed_kind("newcomer")


# --- The openers (Task 2): what a cell actually stands up -------------------
#
# All hostless. Building a host is a pure factory call over committed lab
# data -- measured: `BaseHost.__aenter__` returns `self` and contacts nothing,
# so construction reaches no network -- which is what lets the pin, the
# pair check and the loud-failure path all be asserted here with no bed. The
# one thing that cannot be asserted without a bed is that a real host answers,
# and that has its own witness under `tests/conformance/`.


class _FakeProbeHost:
    """A host stand-in that answers the connect probe however the test says.

    Copies the SEAM'S CALL SHAPE, not a host: `_opener_for` enters the object
    as an async context manager and calls `verify_connection()` on it, so
    those two are what this provides. `closed` records the `__aexit__`, which
    is how the leak assertion below can tell a probe failure that released
    the transports from one that stranded them.
    """

    def __init__(self, answer: "CommandResult | None" = None, hang: bool = False) -> None:
        self.answer = answer
        self.hang = hang
        self.closed = False
        self.probes = 0

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.closed = True

    async def verify_connection(self) -> "CommandResult":
        self.probes += 1
        if self.hang:
            await asyncio.sleep(3600)
        assert self.answer is not None
        return self.answer


def _answer(status: Status, value: str) -> CommandResult:
    return CommandResult(status=status, output=value, command="connect", retcode=0)


# Two real cells of the space, named so the assertions below can say WHICH
# cell they mean instead of indexing into a list whose order is the thing
# under test elsewhere in this file.
#
# `OFF_DEFAULT_CELL` is deliberately neither of `test1`'s first menu entries
# (measured: terms ['ssh', 'telnet'], transfers ['scp', 'sftp', 'ftp', 'nc']),
# because a cell that IS the default cannot tell a pin that was honoured from
# a pin that was dropped.
DEFAULT_CELL = ("test1", "ssh", "scp")
OFF_DEFAULT_CELL = ("test1", "telnet", "nc")


def _resolved(triple):
    """The ResolvedCell the real space offers for *triple*."""
    return _bed.resolved_bed_cell(*triple)


def test_every_bed_cell_carries_a_callable_opener():
    """The plan's Step 2 check: every cell can be opened at all.

    Weak on its own -- it cannot tell an opener that reaches the right host
    from one that reaches the wrong one -- so it is the floor, and the pair
    assertions below are what make it mean something.
    """
    space = bed_space()
    assert space
    for resolved in space:
        assert callable(resolved.open_host), f"{resolved.cell.element} has no opener"


def test_every_bed_cell_builds_a_host_reporting_that_cells_pair():
    """THE crossing guard: a cell must build the transport it was drawn for.

    The failure this exists for is silent. An opener that dropped the pin
    would build each host on its own default ``(term, transfer)`` -- one row
    per host, which is exactly what
    ``tests/integration/host/test_host_contract.py`` already covers -- while
    every cell id here still claimed the pair it was drawn for. The lane
    would stay green and would have stopped crossing anything.

    Over the WHOLE space rather than a sample: the pin is per cell, and the
    cells that would expose a dropped pin are precisely the ones whose pair
    is not their host's default.
    """
    wrong = []
    for resolved in bed_space():
        host = build_bed_host(resolved.cell)
        if (host.term, host.transfer) != (resolved.cell.term, resolved.cell.transfer):
            wrong.append(f"{cell_label(resolved)} built {host.term}/{host.transfer}")
    assert not wrong, f"these cells built a transport nobody drew: {wrong}"


def test_the_space_contains_pairs_that_are_not_the_hosts_default():
    """The guard above must be able to FAIL, and only these cells can make it.

    A space in which every cell happened to be its host's default pair would
    satisfy the pin check with the pin deleted -- the same shape as
    ``bed_kind`` passing every real-data assertion while sniffing the element
    name. MEASURED: ``test1``'s menus are ``['ssh', 'telnet']`` x
    ``['scp', 'sftp', 'ftp', 'nc']``, so seven of its eight cells are
    off-default. This names the count so a lab-data edit that flattened the
    menus could not quietly make the guard vacuous.
    """
    off_default = []
    for resolved in bed_space():
        axes = axes_for(resolved.cell.element, BED_TECH)
        if (resolved.cell.term, resolved.cell.transfer) != (axes.terms[0], axes.transfers[0]):
            off_default.append(cell_label(resolved))
    assert len(off_default) >= 30, (
        f"only {len(off_default)} of {len(bed_space())} bed cells ask for a pair that is "
        f"not their host's default, so test_every_bed_cell_builds_a_host_reporting_"
        f"that_cells_pair would largely pass with the pin deleted"
    )


def test_a_pair_the_host_does_not_serve_is_refused_by_the_factory():
    """The factory validates the pin; this pins that the venue leans on it.

    Not otto's test -- it is the reason ``build_bed_host`` does not re-check
    menu membership itself. INJECTED: a cell asking ``bb1161`` for ``ssh``,
    which the real space never offers because ``axis_space`` crosses only the
    menus the host reported.
    """
    with pytest.raises(ValueError, match=re.escape("term 'ssh' is not in this host's term menu")):
        build_bed_host(Cell("bb1161", "ssh", "shell"))


def test_a_host_that_reports_a_pair_other_than_the_cells_is_refused(monkeypatch):
    """A pin that is WRONG but IN the menu is invisible to the factory.

    INJECTS that condition rather than inheriting it: the factory is replaced
    by one that ignores the pin and answers with the host's first menu entry
    -- the exact shape a dropped pin would produce, and one every real cell
    would otherwise accept, because ``ssh``/``scp`` IS in ``test1``'s menu.
    """

    def collapsed(entry, *args, **kwargs):
        return SimpleNamespace(term=entry["valid_terms"][0], transfer=entry["valid_transfers"][0])

    monkeypatch.setattr(_bed, "create_host_from_dict", collapsed)
    with pytest.raises(RuntimeError, match="built a host reporting ssh/scp instead"):
        build_bed_host(Cell(*OFF_DEFAULT_CELL))


@pytest.mark.asyncio
async def test_the_opener_probes_the_host_because_entering_it_does_not(monkeypatch):
    """MEASURED: ``BaseHost.__aenter__`` returns ``self`` and contacts nothing.

    So an opener that only entered the host would hand a contract a host it
    had never reached, and a contract asserting a FAILING command's status
    would pass against a host that was switched off. The probe is what makes
    "opened" mean "answered", and this pins that it actually runs.
    """
    fake = _FakeProbeHost(_answer(Status.Success, "Connection successful"))
    monkeypatch.setattr(_bed, "build_bed_host", lambda cell, **_: fake)
    async with _resolved(DEFAULT_CELL).open_host() as host:
        assert host is fake
    assert fake.probes == 1, "the opener yielded a host it never asked to answer"
    assert fake.closed


async def _opening_raises(resolved) -> "BaseException | None":
    """Whatever opening *resolved* raised, as a VALUE, or ``None`` if it opened.

    Deliberately not ``pytest.raises``: this file's never-skip rule is about
    an exception type ``pytest.raises`` cannot judge. A ``pytest.skip`` inside
    the opener is a ``Skipped``, which propagates past a
    ``pytest.raises(RuntimeError)`` and marks the test SKIPPED -- an outcome
    that is not red, and so is invisible in exactly the way the rule exists to
    forbid. Handing the exception back as a value lets the caller assert on
    its type in the test body, where a wrong one is a FAILURE.
    """
    try:
        async with resolved.open_host():
            return None
    except BaseException as exc:  # noqa: BLE001 - capturing the type IS the assertion
        return exc


@pytest.mark.asyncio
async def test_a_bed_host_that_does_not_answer_fails_loudly_and_never_skips(monkeypatch):
    """Spec s4: fails loudly, naming the host -- never a skip.

    INJECTED at the seam that can be hostile without a bed: every other test
    here builds the host with the real factory, and this one replaces it with
    a host that refuses the connect probe.

    Asserts the failure is NOT a ``Skipped``, not merely that something was
    raised -- see :func:`_opening_raises` for why that distinction needs a
    helper. Also asserts the text NAMES the element: the bare
    ``ConnectionRefusedError`` otto raises on the first command carries an
    address and a port and no element at all (measured), which is the one
    thing spec s4 requires.
    """
    refused = _answer(Status.Error, "[Errno 111] Connect call failed ('10.10.200.11', 22)")
    monkeypatch.setattr(_bed, "build_bed_host", lambda cell, **_: _FakeProbeHost(refused))
    raised = await _opening_raises(_resolved(DEFAULT_CELL))
    assert raised is not None, "the opener yielded a host that never answered"
    assert not isinstance(raised, pytest.skip.Exception), (
        f"the bed venue skipped an unreachable host: {raised} -- a skipped cell "
        f"reports success for a contract nobody ran"
    )
    assert isinstance(raised, RuntimeError), f"{type(raised).__name__}: {raised}"
    assert "'test1'" in str(raised), str(raised)
    assert "ssh/scp" in str(raised), str(raised)
    assert "Errno 111" in str(raised), str(raised)


@pytest.mark.asyncio
async def test_a_bed_host_that_never_answers_is_bounded(monkeypatch):
    """A powered-off VM blackholes the SYN; ``verify_connection`` is unbounded.

    Without the bound the lane does not fail, it HANGS -- and a hung lane is
    reported by whatever kills it, naming pytest's timeout rather than the
    host. INJECTS a probe that never returns, against a bound shortened so
    the test does not have to wait out the real one.
    """
    fake = _FakeProbeHost(hang=True)
    monkeypatch.setattr(_bed, "build_bed_host", lambda cell, **_: fake)
    monkeypatch.setattr(_bed, "_ANSWER_TIMEOUT_S", 0.05)
    with pytest.raises(RuntimeError, match="no answer within"):
        async with _resolved(DEFAULT_CELL).open_host():
            pass
    assert fake.closed, "a host that never answered was left open"


@pytest.mark.asyncio
async def test_a_failed_probe_still_closes_the_hosts_transports(monkeypatch):
    """The loud failure must not also be a leak.

    An opener that raised before entering the host would strand whatever
    ``verify_connection`` had already dialled -- and on a Zephyr guest a
    stranded console is the wedge issue #260 records, not merely an untidy
    socket. Injected here rather than inferred from the code shape.
    """
    fake = _FakeProbeHost(_answer(Status.Error, "refused"))
    monkeypatch.setattr(_bed, "build_bed_host", lambda cell, **_: fake)
    with pytest.raises(RuntimeError):
        async with _resolved(DEFAULT_CELL).open_host():
            pass
    assert fake.closed, "the probe failed and the host was never closed"


@pytest.mark.asyncio
@pytest.mark.parametrize("body_raises", [False, True], ids=["body-ends", "body-raises"])
async def test_the_opener_closes_every_host_of_the_lab_it_installed(monkeypatch, body_raises):
    """A session the body opens on one of the lab's hosts, a hop say, is closed by the open's end.

    The closes are recorded on the host class, so the lab's real host objects
    are what is counted; one that raises does not stop the others, and a body
    that raised keeps its own error.
    """
    fake = _FakeProbeHost(_answer(Status.Success, "Connection successful"))
    monkeypatch.setattr(_bed, "build_bed_host", lambda cell, **_: fake)
    closed: list[str] = []

    async def close(self) -> None:
        closed.append(self.id)
        if len(closed) == 1:
            raise OSError("the first close failed")

    monkeypatch.setattr(BaseHost, "close", close)
    lab_ids: list[str] = []
    expect = (
        pytest.raises(LookupError, match="the body failed")
        if body_raises
        else contextlib.nullcontext()
    )
    with expect:
        async with _resolved(DEFAULT_CELL).open_host():
            context = try_get_context()
            assert context is not None
            assert context.lab is not None
            lab_ids[:] = [h.id for h in context.lab.hosts.values()]
            if body_raises:
                raise LookupError("the body failed")
    assert lab_ids, "the opener installed a lab with no hosts"
    assert sorted(closed) == sorted(lab_ids)
    assert fake.closed


def test_the_openers_reuse_ottos_factory_rather_than_constructing_a_host(monkeypatch):
    """The bed's own fixtures build hosts with ``create_host_from_dict``; so must this.

    A second construction path -- ``UnixHost(...)`` assembled from raw lab
    fields, say -- would be this suite restating otto's answer and would keep
    passing after the factory stopped agreeing with it (profile defaults, the
    options merge, the product and dev-tool providers). Pinned by INTERCEPT:
    the factory is replaced by a recorder, and a builder that bypassed it
    would record nothing.
    """
    calls = []

    def recorder(entry, *args, **kwargs):
        calls.append((entry, kwargs.get("element")))
        return SimpleNamespace(term=entry["term"], transfer=entry["transfer"])

    monkeypatch.setattr(_bed, "create_host_from_dict", recorder)
    build_bed_host(Cell(*OFF_DEFAULT_CELL))
    assert len(calls) == 1, "build_bed_host did not go through otto's factory exactly once"
    entry, element = calls[0]
    assert element is not None
    assert element.name == "test1"
    assert (entry["term"], entry["transfer"]) == OFF_DEFAULT_CELL[1:]
    assert entry["ip"] == "10.10.200.11", (
        "the entry handed to the factory is not the committed lab entry"
    )


def test_a_cell_builds_even_when_the_out_of_tree_frame_was_evicted():
    """``zephyr27_fat`` needs a command frame that does not live in otto.

    It declares ``command_frame: "zephyr-inline"``, a class under
    ``tests/custom_hosts``, and the root conftest's ``_isolate_registries``
    fixture evicts the registering module per test. Resolution registers it
    once at collection, so a builder that relied on THAT would work under a
    whole-tree run and fail when the opener happened to fire after an
    eviction -- the invocation-shape dependence
    ``tests._fixtures.profiles._ensure_custom_frames`` was written for.

    INJECTS the eviction rather than hoping to inherit it. Whether the frame
    happens to be registered when this test starts depends on what else the
    session collected and on where ``_isolate_registries`` last restored --
    measured: absent under ``pytest tests/unit/test_conformance_bed.py``,
    present under the whole hostless lane. A test that INHERITED the absence
    would be asserting nothing in the second case and would not say so.

    ``Registry.unregister``, not ``monkeypatch.delitem``: ``FRAME_CLASSES`` is
    an :class:`~otto.registry.Registry`, not a dict, and its ``get`` takes no
    default -- so ``delitem`` raised ``TypeError: Registry.get() takes 2
    positional arguments but 3 were given`` in exactly the lane where the key
    was present, i.e. the only lane where the injection was doing anything.
    """
    had_frame = "zephyr-inline" in FRAME_CLASSES
    if had_frame:
        FRAME_CLASSES.unregister(name="zephyr-inline")
    try:
        host = build_bed_host(Cell("zephyr27_fat", "telnet", "console"))
    finally:
        if had_frame and "zephyr-inline" not in FRAME_CLASSES:
            _ensure_custom_frames()
    assert (host.term, host.transfer) == ("telnet", "console")


# --- The lab context a hopped cell needs (Task 4b) --------------------------
#
# 20 of the 55 bed cells name a host that is only reachable THROUGH another
# one: the five BusyBox guests hop `test1` (bb1350 three times, over telnet,
# ssh and console) and the seven Zephyr guests hop `test4` (measured,
# `tests/_fixtures/lab_data/tech1/lab.jsonnet`). `test2`'s three console cells
# reach `test1` too, as their console server, which resolves the same way.
# `RemoteHost._build_hop_transport` resolves that hop id against the host's
# own `_lab` back-reference or, failing that, against the active
# `OttoContext` -- and `create_host_from_dict` hands back a host with
# NEITHER. So before Task 4b every one of those 17 cells failed before any
# transport existed:
#
#     RuntimeError: Host 'bb1161 qemu' cannot resolve hop 'test1': the host
#     has no lab back-reference and there is no active OttoContext.
#
# Hostless throughout, and by construction rather than by hope:
# `asyncssh.connect` is replaced with a stub that refuses to dial, so the
# tunnel factory runs its resolution FOR REAL and stops at the wire. What the
# stub records -- the address it was asked to dial -- is the assertion: an
# opener whose context resolves `bb1161`'s hop dials `test1`'s IP, and one
# that cannot resolve it never reaches the stub at all.

HOPPED_BUSYBOX_CELL = ("bb1161", "telnet", "shell")
HOPPED_ZEPHYR_CELL = ("zephyr37_fat", "telnet", "console")

# The IPs the two hop targets declare, from the same committed lab data the
# space is built from. Written out rather than read back through
# `host_data`, so a lab entry that moved would fail HERE, loudly, instead of
# agreeing with itself.
TEST1_IP = "10.10.200.11"
TEST4_IP = "10.10.200.14"


class _DialRefusedError(Exception):
    """What the stubbed ``asyncssh.connect`` raises instead of dialling out."""


def _dial_recorder(monkeypatch) -> "list[str]":
    """Replace ``asyncssh.connect`` with a stub; return the list of dialled IPs.

    The hop tunnel goes through ``otto.host.connections.ssh_connect``, which
    imports ``connect`` from ``asyncssh`` at call time, so patching the
    attribute on the module still reaches the call the tunnel factory makes
    -- confirmed by the recorder filling in at all, which is itself one of
    the assertions below.
    """
    dialled: "list[str]" = []

    async def _refuse(ip, *args, **kwargs):
        dialled.append(ip)
        raise _DialRefusedError(f"stubbed asyncssh.connect refused to dial {ip}")

    monkeypatch.setattr("asyncssh.connect", _refuse)
    return dialled


async def _always_answers(self) -> CommandResult:
    """A ``verify_connection`` stand-in that answers without a wire."""
    return _answer(Status.Success, "Connection successful")


def _entry(element: str, *, hop: "str | None" = None, board: "str | None" = None) -> dict:
    """A BUILDABLE lab entry of this test's own making, based on a real one.

    Copied from ``test1``'s committed entry rather than assembled field by
    field: :func:`tests.conformance._lab_context.bed_lab` builds every hop
    target through otto's factory, so an entry invented from scratch would
    fail menu validation long before reaching what the test is about.
    """
    entry = dict(host_data("test1", BED_TECH))
    # A flat v1-style dict: `lab_json_v2` hoists `element` back onto the
    # element wrapper, and `_fabricate_lab_data` reads it back off below.
    entry["element"] = element
    entry.pop("hop", None)
    entry.pop("board", None)
    if hop is not None:
        entry["hop"] = hop
    if board is not None:
        entry["board"] = board
    return entry


def _fabricate_lab_data(monkeypatch, entries: "list[dict]") -> None:
    """Point ``_lab_context`` at a lab file *this test* wrote.

    Every reader is replaced, because the module reads the file by three
    different routes -- the whole roster through ``lab_document``, one entry
    at a time through ``host_data``, and that entry's element through
    ``element_for`` -- and a fabrication that moved only some of them would
    have the derivation and the construction disagreeing about which lab they
    are in.
    """
    document = lab_json_v2(entries)

    def _flat(ne):
        return next(e for e in entries if e["element"] == ne)

    monkeypatch.setattr(_lab_context, "lab_document", lambda tech="tech1": document)
    monkeypatch.setattr(_lab_context, "host_data", lambda ne, tech="tech1": entry_of(_flat(ne)))
    monkeypatch.setattr(_lab_context, "element_for", lambda ne, tech="tech1": element_of(_flat(ne)))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("triple", "hop_ip"),
    [(HOPPED_BUSYBOX_CELL, TEST1_IP), (HOPPED_ZEPHYR_CELL, TEST4_IP)],
    ids=["busybox", "zephyr"],
)
async def test_a_hopped_cell_resolves_its_hop_while_the_venue_holds_it_open(
    monkeypatch, triple, hop_ip
):
    """THE Task 4b contract: a hopped cell's opener can resolve its hop.

    Asserted on the ABSENCE of the hop-resolution error and not on a
    successful command, deliberately: this is about the context the venue
    installs, not about whether a BusyBox guest is powered on today. A test
    that needed a live guest would go red for reasons that have nothing to
    do with what it names.

    Both hopped kinds, because they hop through DIFFERENT hosts -- the
    BusyBox guests through ``test1`` and the Zephyr guests through ``test4``
    -- so a lab that carried only one of them would satisfy a single-cell
    version of this test while leaving seven cells or ten unopenable.

    The probe is replaced by one that resolves the hop instead of dialling
    the host, which is the one thing that can be observed from INSIDE the
    opener's window without a bed. Same call shape as the seam it stands in
    for (async, no arguments, answers with a ``CommandResult``), so
    ``_require_an_answer`` reads it exactly as it reads the real one.
    """
    dialled = _dial_recorder(monkeypatch)
    resolved = _resolved(triple)
    raised: "list[BaseException]" = []

    async def _resolve_the_hop_instead_of_probing(self):
        try:
            await self._build_hop_transport().get_tunnel()
        except BaseException as exc:  # noqa: BLE001 - the exception IS the reading
            raised.append(exc)
        return _answer(Status.Success, "hop resolved")

    monkeypatch.setattr(RemoteHost, "verify_connection", _resolve_the_hop_instead_of_probing)
    async with resolved.open_host():
        pass

    assert raised, "the stand-in probe never ran, so nothing was resolved"
    assert isinstance(raised[0], _DialRefusedError), (
        f"{cell_label(resolved)} did not get as far as dialling its hop: {raised[0]!r}"
    )
    assert dialled == [hop_ip], (
        f"{cell_label(resolved)} resolved its hop to {dialled} rather than {hop_ip}"
    )


@pytest.mark.asyncio
async def test_a_hopped_cell_with_no_context_cannot_resolve_its_hop_at_all(monkeypatch):
    """The failure Task 4b removes, INJECTED so the test above can be seen to fail.

    Without this, every assertion up there could be satisfied by a hop that
    never needed resolving. It builds the same cell's host by the same
    factory call and drives the same transport with the context taken away --
    which is precisely the state ``create_host_from_dict`` leaves a host in,
    and precisely what 19 of the 51 cells hit on the first day anyone opened
    one.

    The absence of a context is INJECTED rather than inherited: whether one
    happens to be installed when this test starts depends on what else the
    session ran (``make coverage`` puts the whole suite in one process, and
    the root conftest's ``_reset_otto_context`` restores rather than clears).
    A test that inherited ``None`` would assert nothing on the run where a
    context WAS installed, and would not say so. And the context alone is not
    enough to take away: the hop resolves through the installed resolver, so
    :func:`~tests._fixtures.run_state.cleared_run_state` clears the policy
    and the resolver too.
    """
    dialled = _dial_recorder(monkeypatch)
    with cleared_run_state():
        host = build_bed_host(Cell(*HOPPED_BUSYBOX_CELL))
        with pytest.raises(RuntimeError, match="cannot resolve hop 'test1'") as excinfo:
            await host._build_hop_transport().get_tunnel()

    assert "no lab back-reference and there is no active OttoContext" in str(excinfo.value)
    assert dialled == [], "a host that cannot resolve its hop still reached the wire"


@pytest.mark.asyncio
async def test_the_venues_context_does_not_outlive_the_open(monkeypatch):
    """The install is scoped to the open; nothing after it inherits the bed's lab.

    A process-global ``ContextVar`` is what makes the hop resolvable, so what
    keeps that acceptable is that it is handed back. Asserted against the
    value held BEFORE the open rather than against ``None``: the block
    restores the previous context, and a caller already running under one of
    its own must be left where it started.
    """
    monkeypatch.setattr(RemoteHost, "verify_connection", _always_answers)

    before = try_get_context()
    async with _resolved(HOPPED_BUSYBOX_CELL).open_host():
        inside = try_get_context()
    assert inside is not None, "no context was installed while the host was open"
    assert inside.lab.name == BED_LAB_NAME
    assert try_get_context() is before, "the bed venue's context outlived the open"


def test_the_venues_lab_resolves_the_hop_of_every_hopped_cell_in_the_space():
    """Over the WHOLE space, not the two cells the tests above name.

    The opener tests prove the mechanism on one BusyBox guest and one Zephyr
    guest. This proves the DATA: every cell whose host declares a hop names a
    hop the venue's lab can answer to. A guest repointed at a jump host the
    lab does not carry would leave the mechanism working and that cell
    unopenable, which is the exact shape of the gap Task 4b exists to close.

    The count is recorded so the guard cannot go quiet. If a lab-data edit
    left zero hopped cells this would pass over an empty loop, having
    asserted nothing -- the vacuum item 3's conftest refuses at the space
    level and nothing else here refuses at this one.
    """
    lab = bed_lab(BED_TECH)
    hopped = []
    unresolvable = []
    for resolved in bed_space():
        host = build_bed_host(resolved.cell)
        if host.hop is None:
            continue
        hopped.append(cell_label(resolved))
        if host.hop not in lab.hosts:
            unresolvable.append(f"{cell_label(resolved)} hops {host.hop!r}")
    assert not unresolvable, (
        f"the venue's lab {sorted(lab.hosts)} cannot resolve these cells' hops: {unresolvable}"
    )
    assert len(hopped) == 20, (
        f"expected the 20 hopped cells (the 5 BusyBox guests crossed by 2 transfers, "
        f"plus bb1350's 2 ssh cells and 1 console cell, plus the 7 Zephyr guests), "
        f"got {len(hopped)}: {hopped}"
    )


def test_the_venues_lab_resolves_the_console_server_of_every_console_cell():
    """A console server resolves by the same lab lookup a hop does.

    The venue's lab is DERIVED from hop targets, and today's console servers
    (``test1`` for ``test2``/``bb1350``, ``test4`` for the ARM Zephyr guests)
    are hop targets as well, so the lab answers them without naming them.
    That is a coincidence of this lab data, not a rule: a console server that
    hopped nobody would be missing and the cell unopenable. Asked of every
    console cell so that shape reddens here. The count is recorded for the
    same reason the hopped count above is: an empty loop asserts nothing.
    """
    lab = bed_lab(BED_TECH)
    console_cells = []
    unresolvable = []
    for resolved in bed_space():
        host = build_bed_host(resolved.cell)
        if host.term != "console":
            continue
        console_cells.append(cell_label(resolved))
        if host.console_options.server not in lab.hosts:
            unresolvable.append(f"{cell_label(resolved)} dials {host.console_options.server!r}")
    assert not unresolvable, (
        f"the venue's lab {sorted(lab.hosts)} cannot resolve these console servers: {unresolvable}"
    )
    assert len(console_cells) == 7, (
        f"expected 7 console-term cells (test2 x 3 transfers, bb1350 x 1, the 3 ARM "
        f"Zephyr guests), got {len(console_cells)}: {console_cells}"
    )


def test_the_venues_lab_holds_the_hop_targets_and_nothing_else():
    """Hop targets only -- the cell's own host is never a member.

    A lab carrying all sixteen bed hosts would resolve the same hops and
    would quietly change what the contracts run against: ``Lab.add_host``
    sets ``_lab`` and stamps ``source_lab`` on what it is given, so the
    cell's host would stop being the object ``tests/integration/host/`` and
    ``tests/integration/busybox_bed/`` build. Pinned here because the
    difference is invisible from a passing contract.
    """
    assert sorted(bed_lab(BED_TECH).hosts) == ["test1", "test4"]
    # `test4` first: the derivation keeps first appearance among the HOPPERS,
    # and the seven Zephyr guests are declared ahead of the five BusyBox ones
    # in `lab.json`. Recorded rather than sorted, so a derivation that started
    # ordering by something process-local would be visible here.
    assert hop_targets(BED_TECH) == ["test4", "test1"], (
        "the hop targets moved; the recorded expectation above is what makes a "
        "silently narrowed derivation visible"
    )


def test_a_hop_only_a_requested_only_lab_uses_is_no_hop_target(monkeypatch):
    """The rule is the lab document's own (`requested_only_labs`), read off the document the
    venue reads, a fabricated one included."""
    from scripts._lab_document import REQUESTED_ONLY

    kept, left_out = _entry("relay"), _entry("relay2")
    guest, runner_guest = _entry("guest", hop="relay"), _entry("rguest", hop="relay2")
    kept["labs"] = guest["labs"] = ["whole"]
    left_out["labs"] = runner_guest["labs"] = ["runner"]
    entries = [kept, left_out, guest, runner_guest]
    document = lab_json_v2(entries)
    document["labs"]["runner"] = {
        **document["labs"].get("runner", {}),
        "metadata": {REQUESTED_ONLY: True},
    }
    document["labs"].setdefault("whole", {})
    monkeypatch.setattr(_lab_context, "lab_document", lambda tech="tech1": document)
    assert hop_targets("tech1") == ["relay"]


def test_the_hop_targets_are_read_off_the_lab_data_rather_than_listed(monkeypatch):
    """INJECTED: lab data whose hop target is a host today's data never names.

    Every real hop in this bed points at ``test1`` or ``test4``, so a
    hard-coded pair would satisfy every assertion above. Only lab data that
    names something else can tell a derivation from a list -- the same
    inherit-versus-inject shape ``bed_kind`` hit when every Zephyr element
    happened to be called ``zephyr*``.
    """
    _fabricate_lab_data(monkeypatch, [_entry("relay"), _entry("guest", hop="relay")])
    assert hop_targets("tech1") == ["relay"]
    assert sorted(bed_lab("tech1").hosts) == ["relay"]


def test_every_link_of_a_hop_chain_reaches_the_lab(monkeypatch):
    """INJECTED: today's bed data is flat, so real data cannot exercise this.

    ``_create_tunnel`` builds its hop's own hop transport when the hop host
    declares a ``hop`` of its own, resolving it against the SAME lab, so a
    lab holding only the first link hands otto one that fails a hop further
    in. Measured on the real data: neither ``test1`` nor ``test4`` declares a
    hop, so a derivation that dropped the inner link passes every other test
    in this file.

    Asserted as an OUTCOME -- both links in the lab -- rather than as "the
    derivation recursed". It does not recurse, and the mutation that proved
    it does not is recorded in :func:`~tests.conformance._lab_context.hop_targets`:
    every link of a chain is itself a host that declares a hop, so one pass
    over the entries already collects it.
    """
    _fabricate_lab_data(
        monkeypatch,
        [_entry("guest", hop="inner"), _entry("inner", hop="outer"), _entry("outer")],
    )
    assert hop_targets("tech1") == ["inner", "outer"]
    assert sorted(bed_lab("tech1").hosts) == ["inner", "outer"]


def test_a_hop_that_names_an_undeclared_host_fails_where_the_name_is_still_in_hand(
    monkeypatch, tmp_path
):
    """A hop pointing at nothing raises here, not as an otto ``KeyError`` at open time.

    INJECTED, because the committed data declares every host it hops
    through: the guard cannot fire on real data and would otherwise be a
    claim nobody had tested.
    """
    _fabricate_lab_data(monkeypatch, [_entry("guest", hop="ghost")])
    with pytest.raises(KeyError, match="hops through 'ghost'"):
        hop_targets("tech1")


def test_a_hop_target_whose_host_id_is_not_its_element_is_refused(monkeypatch):
    """``hop`` names an ELEMENT; a ``Lab`` is keyed by host ID, and they can differ.

    INJECTED with a jump host that declares a board, which is what makes
    ``make_host_id`` produce ``relay-qemu`` for element ``relay`` -- the same
    derivation that turns ``bb1161`` into ``bb1161-qemu``. Every hop target
    in today's data is boardless, so real data cannot tell a lab that answers
    to the hop from one that does not.
    """
    _fabricate_lab_data(monkeypatch, [_entry("relay", board="qemu"), _entry("guest", hop="relay")])
    with pytest.raises(RuntimeError, match=r"cannot answer to \['relay'\]"):
        bed_lab("tech1")


# --- Single-client console safety (Task 3) ----------------------------------
#
# The bed's Zephyr guests serve exactly ONE telnet client, and a second one
# arriving at the wrong moment re-initialises the guest's telnet backend,
# after which it refuses every connection until `make qemu-restart` (issue
# #260). `tests/conformance/_console_safety.py` is this tree's protection and
# its docstring is where the mechanism, the rejected options and the gaps are
# argued. What is asserted here is everything about it that a bed cannot be
# needed for -- which is all of it: the classification is a function of the
# space, and the lock is a function of the kernel.

# The hermetic venue's `local` cell, by the substring that selects exactly its
# items and nothing else. `busybox-artifact[busybox-1.16.1:local:local]`
# contains `local:local` but not `local:local:local`, which is why the triple
# is spelled out.
_HERMETIC_LOCAL_CELL = "local:local:local"


# Every contract in `tests/conformance/` is parametrized over every drawn
# cell, and since the support matrix landed so is every POSITIVE CONTROL, so
# one cell is this many items. Asserted rather than assumed by the subprocess
# runs below, which would otherwise pass on zero selected items.
#
# DERIVED, and it used to be the literal `6`. That literal was correct when
# there were six contracts and nothing else took the cell, and it went stale
# the moment their controls joined them -- four guards below turned red on a
# COUNT rather than on the protection they are about, which is the least
# useful place for a suite to fail. The two discovery functions are the same
# ones `tests/_fixtures/support_matrix.py` builds the matrix's rows from, so
# this cannot disagree with the tree about what a cell's items are.
#
# A COMMAND CONTRACT RUNS ONCE PER ENTRY the cell admits, so the count is each
# nodeid's own space over the `local` cell (`space_for`, the one function that
# crosses a cell with the entries a contract declares), not one per nodeid.
def _local_items() -> "list[tuple[types.ModuleType, str, ResolvedCell]]":
    """Each item the injected run collects for the local cell: its module, name and cell.

    Read as that run sees the cell, relabelled a single-client console
    (``_INJECT_CONSOLE_KIND``): a contract module whose ``applicable_cell``
    excludes such a console has no item there.
    """
    local = [rc for rc in hermetic_space() if rc.kind == "local"]
    assert len(local) == 1, [cell_label(rc) for rc in local]
    items = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(_console_safety, "SINGLE_CLIENT_CONSOLE_KINDS", frozenset({"local"}))
        for nodeid in discover_contracts() + [control.nodeid for control in discover_controls()]:
            path, name = nodeid.split("::", 1)
            module = importlib.import_module(path.removesuffix(".py").replace("/", "."))
            applies = getattr(module, "applicable_cell", None)
            items += [
                (module, name, rc)
                for rc in space_for(nodeid, local)
                if applies is None or applies(rc)
            ]
    return items


def _items_per_cell() -> int:
    """The items the injected run collects for the local cell."""
    return len(_local_items())


def _known_item_failures_per_cell() -> int:
    """The items of :func:`_local_items` a module declares an expected failure on."""
    return _declared_per_cell(_conformance_conftest._ITEM_XFAIL_HOOK)


def _known_frame_leaks_per_cell() -> int:
    """The items of :func:`_local_items` a module declares an expected frame leak on.

    Each is reported once more as an expected failure, at its teardown.
    """
    return _declared_per_cell(_conformance_conftest._FRAME_HOOK)


def _declared_per_cell(hook: str) -> int:
    """The items of :func:`_local_items` their module's *hook* answers for."""
    return sum(
        1
        for module, name, rc in _local_items()
        if (declared := getattr(module, hook, None)) is not None and declared(rc, name) is not None
    )


# The plugin the subprocess runs load with `-p`. It INJECTS the hostile
# condition rather than waiting to inherit it: the hermetic venue has no
# console cell at all (that is the point of it), and the bed venue -- which
# COLLECTS since item 4 removed `resolve_space()`'s raise, collecting being a
# very different thing from opening -- could not be RUN here in any case,
# since running it opens the very consoles this protects. Re-labelling the
# `local` cell as a single-client console exercises the real conftest wiring
# against a `LocalHost`, with no lab and no console.
#
# Written to a tmp dir instead of committed under `tests/`: a permanent
# override of the protected-kind set is a switch that could be left on.
_INJECT_CONSOLE_KIND = '''\
"""INJECTED BY tests/unit/test_conformance_bed.py -- not part of the suite."""

from tests.conformance import _console_safety

_console_safety.SINGLE_CLIENT_CONSOLE_KINDS = frozenset({"local"})
'''

# Two ways to have the protection "in place" and not in effect. Both leave
# every local signal looking correct, which is the whole reason the guard
# reads the kernel rather than the fixture's own bookkeeping.
_BREAKAGE = {
    # The fixture requests the lock and gets a context manager that locks
    # nothing and records nothing -- the "the fixture was narrowed away" shape.
    "fixture": """
import contextlib

import tests.conformance.conftest as _conftest


@contextlib.contextmanager
def _no_lock(lock_dir=None):
    yield


_console_safety.serialized_console = _no_lock
_conftest.serialized_console = _no_lock
""",
    # The fixture runs, `_HELD` is populated, everything this tree can see
    # says "protected" -- and no flock was ever taken.
    "flock": """
import contextlib


@contextlib.contextmanager
def _fake_console_access(lock_dir=None, *, exclusive):
    yield


_console_safety.console_access = _fake_console_access
""",
    "none": "",
}


def _run_conformance(tmp_path, *, shape: str, breakage: str, lock_root: "str | None" = None):
    """Run the conformance tree in a subprocess with the console kind injected.

    *lock_root* is where the run takes its console lock; ``None`` is the calling
    test's own bed-lock root.

    A subprocess and not an in-process ``pytest.main``: what is under test is
    plugin/conftest registration and an ``flock`` held across xdist workers,
    and both are properties of a real session's process tree. Two workers, not
    ``-n auto``: enough to make the items land on different workers (measured
    -- one cell's items split gw0/gw1) without putting a full fan-out on a dev
    VM.
    """
    name = f"otto_injected_console_{breakage}"
    (tmp_path / f"{name}.py").write_text(_INJECT_CONSOLE_KIND + _BREAKAGE[breakage])
    args = [
        sys.executable,
        "-m",
        "pytest",
        "-p",
        name,
        "-p",
        "no:cacheprovider",
        "--no-cov",
        "-q",
        "-n2",
        "--dist",
        "loadgroup",
        "-k",
        _HERMETIC_LOCAL_CELL,
    ]
    # `not conformance_bed` rides BOTH arms, and it is load-bearing rather than
    # copied off the Makefile: `tests/conformance/test_bed_opener_witness.py`
    # opens a REAL lab VM over ssh on every run, in either shape. The `-k`
    # above happens to deselect it too, but a hostless test must not be
    # hostless by coincidence of a name filter.
    args += (
        ["-m", "not conformance_bed", "tests/conformance"]
        if shape == "path-named"
        else ["-m", "conformance and not conformance_bed"]
    )
    return subprocess.run(
        args,
        cwd=str(CHECKOUT_ROOT),
        env=conformance_child_env(
            **{
                "PYTHONPATH": os.pathsep.join([str(tmp_path), os.environ.get("PYTHONPATH", "")]),
                # Draw the whole hermetic space, so the `local` cell is present
                # whatever seed the inner run picks.
                "OTTO_CONFORMANCE_CELLS": "all",
                # The console lock this run takes stays under *lock_root*, or the
                # calling unit test's own bed-lock root, never beside a live lab
                # session's. Named rather than inherited so a missing unit-tree
                # fixture is a KeyError here.
                BED_LOCK_ROOT_ENV: (
                    lock_root if lock_root is not None else os.environ[BED_LOCK_ROOT_ENV]
                ),
            }
        ),
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )


@pytest.fixture(scope="module", params=["path-named", "path-less"])
def protected_run(request, tmp_path_factory):
    """One whole inner conformance run per invocation shape, with the protection intact.

    A fixture, so the run is bounded by its own ``timeout=600`` and not by the
    per-test 180 s, which times a test's body only: the path-less shape collects
    the whole repository in three processes (the controller and two workers,
    about 25 CPU-seconds each), and under machine load that alone crossed the
    body's budget (#1277). An inner run that stalls still ends, as a
    ``TimeoutExpired`` naming the command and what it printed.

    The lock root is the fixture's own: the unit tree's per-test root is a
    function-scoped variable, not yet set when a module fixture runs.
    """
    shape = request.param
    result = _run_conformance(
        tmp_path_factory.mktemp("console-protection"),
        shape=shape,
        breakage="none",
        lock_root=str(tmp_path_factory.mktemp("console-protection-locks")),
    )
    return shape, result


def test_the_console_protection_is_in_effect_under_both_invocation_shapes(protected_run):
    """F3's check: the protection cannot depend on how the run was invoked.

    ``tests/integration/host/conftest.py`` learned this the expensive way --
    its collection hook wins when its directory is reached through a full-tree
    run and loses when the directory is NAMED, measured there as 4 failed, 3
    errors and a guest taken down by a CPU exception. This tree's protection is
    a lock taken at fixture setup, which no registration order can reach, and
    this is what says so out loud rather than reasoning about it.

    The `-m conformance` arm is the shape ``make conformance`` really uses.
    """
    shape, result = protected_run
    known = _known_item_failures_per_cell()
    items = _items_per_cell() - known
    xfailed = known + _known_frame_leaks_per_cell()
    assert f"{items} passed, {xfailed} xfailed" in result.stdout, (
        f"the injected console cell did not run {items} items ({shape}) -- a "
        f"pass on zero selected items would prove nothing:\n{result.stdout}\n{result.stderr}"
    )
    assert result.returncode == 0, f"({shape})\n{result.stdout}\n{result.stderr}"


@pytest.mark.parametrize(
    ("breakage", "expected"),
    [
        ("fixture", "holds NO exclusive console lock"),
        ("flock", "is NOT actually locked"),
    ],
)
def test_a_console_cell_running_unprotected_fails_the_run(tmp_path, breakage, expected):
    """The guard's positive control, in the two shapes the failure really takes.

    ``fixture`` is the protection removed; ``flock`` is the protection PRESENT
    and inert -- the fixture runs, ``_HELD`` is populated, and no lock exists.
    The second is the one that matters: a guard that trusted the suite's own
    bookkeeping would pass it, and the guest would be just as exposed.
    """
    result = _run_conformance(tmp_path, shape="path-named", breakage=breakage)
    assert f"{_items_per_cell()} failed" in result.stdout, (
        f"expected every item of the injected console cell to fail:\n"
        f"{result.stdout}\n{result.stderr}"
    )
    assert expected in result.stdout, f"{result.stdout}\n{result.stderr}"
    assert "issue #260" in result.stdout, (
        f"the failure did not name what it costs:\n{result.stdout}"
    )


def _single_client_by_otto(host) -> bool:
    """otto's OWN answer to "does this host's console serve one client"."""
    return isinstance(host, EmbeddedHost) or host.term == "console"


def _unprotected_console_cells():
    """Cells otto builds onto a single-client console that the venue would NOT serialize.

    otto's OWN answer, not this suite's, and it has two halves.
    ``EmbeddedHost.__post_init__`` is the only place in ``src/`` that sets
    ``TelnetOptions.single_client_console=True``, so the class the factory
    picks is one; a host built on the ``console`` term is the other, because
    otto's console transport serves one client whatever the host family (it
    drops ``nc`` from a console's transfer menu for that reason). Returned as
    a list rather than asserted here so the injected negatives below can call
    it and expect a non-empty answer.
    """
    return [
        cell_label(resolved)
        for resolved in bed_space()
        if _single_client_by_otto(build_bed_host(resolved.cell))
        and not opens_a_single_client_console(resolved)
    ]


def test_every_host_otto_builds_as_embedded_is_serialized():
    """The whole space, cross-checked against otto rather than against itself.

    ``SINGLE_CLIENT_CONSOLE_KINDS`` is spelled in this suite's own kind
    vocabulary, so on its own it can only ever agree with itself: rename the
    kind and the protection would switch off with every assertion about it
    still green. This asks otto instead, over all 55 cells, and it is the
    reason the predicate is allowed to stay a cheap string membership.
    """
    assert not _unprotected_console_cells()


# The four Zephyr guests still on the `telnet` term: the kind is their ONLY
# protection. The three ARM guests moved to the `console` term, so the term
# clause covers them as well and an injection against the kind alone cannot
# see them -- which is why the kind injections below count four, not seven.
_KIND_ONLY_ZEPHYR_CELLS = 4


def test_the_cross_check_notices_a_protected_kind_that_was_dropped(monkeypatch):
    """INJECTED: empty the protected set and the cross-check must see every
    Zephyr cell the term clause does not also cover."""
    monkeypatch.setattr(_console_safety, "SINGLE_CLIENT_CONSOLE_KINDS", frozenset())
    unprotected = _unprotected_console_cells()
    assert len(unprotected) == _KIND_ONLY_ZEPHYR_CELLS, unprotected
    assert all(label.startswith(f"{BED_ZEPHYR}[") for label in unprotected), unprotected


def test_the_cross_check_notices_a_dropped_console_term_clause(monkeypatch):
    """INJECTED: the predicate back to kind-only, as it was before the console term.

    A unix host on the ``console`` term is a ``bed-unix`` or ``bed-busybox``
    cell, so no kind protects it; only the term clause does. Dropping that
    clause must leave exactly those cells unprotected -- ``test2``'s three and
    ``bb1350``'s one.
    """
    monkeypatch.setattr(
        sys.modules[__name__],
        "opens_a_single_client_console",
        lambda resolved: resolved.kind in _console_safety.SINGLE_CLIENT_CONSOLE_KINDS,
    )
    assert sorted(_unprotected_console_cells()) == sorted(
        [
            f"{BED_BUSYBOX}[bb1350:console:shell]",
            f"{BED_UNIX}[test2:console:scp]",
            f"{BED_UNIX}[test2:console:sftp]",
            f"{BED_UNIX}[test2:console:ftp]",
        ]
    )


def test_the_cross_check_notices_a_renamed_kind_vocabulary(monkeypatch):
    """INJECTED: the drift that actually happens -- the kind is renamed.

    Not a hypothetical: item 1's kind names (``bed-unix`` / ``bed-busybox`` /
    ``bed-zephyr``) are this suite's invention and appear in every
    parametrization id, so they are exactly the sort of string a later change
    tidies. Renaming ``bed-zephyr`` here leaves every kind assertion in this
    file green -- they are written against ``BED_ZEPHYR`` -- while
    ``SINGLE_CLIENT_CONSOLE_KINDS``, frozen at import from the OLD name,
    matches nothing.
    """
    monkeypatch.setattr(
        _bed,
        "_kind_for_userland",
        lambda userland: "bed-rtos" if userland.startswith("zephyr-") else BED_UNIX,
    )
    assert len(_unprotected_console_cells()) == _KIND_ONLY_ZEPHYR_CELLS


def test_a_cell_that_opens_no_console_is_not_serialized():
    """The predicate has to be able to say no, or the space would serialize whole."""
    assert not opens_a_single_client_console(_resolved(DEFAULT_CELL))
    assert opens_a_single_client_console(_resolved(("zephyr37_fat", "telnet", "console")))
    # The same unix host is single-client on its console and not on ssh.
    assert opens_a_single_client_console(_resolved(("test2", "console", "scp")))
    assert not opens_a_single_client_console(_resolved(("test2", "ssh", "scp")))


def test_the_family_predicate_selects_exactly_the_busybox_cells():
    """One family, by kind: every BusyBox cell is in it, nothing else is.

    Space-driven like the console cross-check above, so a renamed kind or a
    membership typo reddens here rather than silently unserializing the
    family. The overlap with the console set is pinned too, because a cell in
    both takes both locks nested. That is safe only while every item takes
    them in ONE order -- two autouse fixtures of one conftest and one scope,
    which pytest orders identically for every item (measured on a collected
    ``bb1350:console`` item: ``_shared_cpu_family`` then
    ``_single_client_console``) -- and a console-only item never waits on the
    family lock, so no cycle can form. The overlap is exactly the BusyBox
    guests' console cells: a second one appearing is a lab-data change worth
    being told about.
    """
    from tests.conformance._console_safety import BUSYBOX_FAMILY_LOCK, shared_cpu_lock

    def in_family(r) -> bool:
        return shared_cpu_lock(r.kind, r.cell.element) is BUSYBOX_FAMILY_LOCK

    both = []
    for r in bed_space():
        assert in_family(r) == (r.kind == BED_BUSYBOX)
        if in_family(r) and opens_a_single_client_console(r):
            both.append(cell_label(r))
    assert both == [f"{BED_BUSYBOX}[bb1350:console:shell]"]
    assert in_family(_resolved(("bb1281", "telnet", "nc")))
    assert not in_family(_resolved(DEFAULT_CELL))


def test_the_family_lock_excludes_a_second_holder_but_not_the_console(tmp_path):
    """Inside the block a probe on the family file is refused; the console lock
    is untouched (a Zephyr cell must still be able to run in parallel)."""
    from tests.conformance._console_safety import BUSYBOX_FAMILY_LOCK, serialized_shared_cpu

    with serialized_shared_cpu(BUSYBOX_FAMILY_LOCK, tmp_path):
        probe = os.open(str(tmp_path / FAMILY_RESOURCE_NAME), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(probe, fcntl.LOCK_SH | fcntl.LOCK_NB)
        finally:
            os.close(probe)
        # The CONSOLE lock's file is free while the family lock is held.
        with serialized_console(tmp_path):
            pass
    # And released on the way out.
    probe = os.open(str(tmp_path / FAMILY_RESOURCE_NAME), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(probe, fcntl.LOCK_SH | fcntl.LOCK_NB)
    finally:
        os.close(probe)


def test_the_family_fixture_locks_busybox_cells_and_only_those(monkeypatch):
    """The conftest wiring: the autouse fixture takes the family lock for a
    BusyBox cell and stays a no-op for a unix one.

    Driven through the fixture's own function with a recording lock, because
    what can rot independently of the predicate is the FIXTURE — its cell
    lookup, its early-outs, whether it is still autouse at all is pinned by
    deleting it and watching this import fail.
    """
    import tests.conformance.conftest as _conftest

    held: list[str] = []

    @contextlib.contextmanager
    def _recording(lock, lock_dir=None):
        held.append("family" if lock.resource_name == FAMILY_RESOURCE_NAME else lock.name)
        yield

    monkeypatch.setattr(_conftest, "serialized_shared_cpu", _recording)
    fixture_fn = _conftest._shared_cpu_family.__wrapped__

    class _Req:
        def __init__(self, node):
            self.node = node

    class _Node:
        def __init__(self, resolved):
            self.callspec = types.SimpleNamespace(params={"resolved_cell": resolved})

    for triple, expect in ((("bb1281", "telnet", "nc"), ["family"]), (DEFAULT_CELL, [])):
        held.clear()
        gen = fixture_fn(_Req(_Node(_resolved(triple))))
        next(gen)
        assert held == expect, triple
        with pytest.raises(StopIteration):
            next(gen)


def test_the_serialized_console_holds_a_lock_the_kernel_agrees_with(tmp_path):
    """Inside the block the guard is silent, and an independent probe is refused.

    The probe is the point. ``flock`` locks belong to the open file
    DESCRIPTION rather than to the process, so a second descriptor on the same
    file conflicts with this process's own hold -- which is what lets the
    holder verify itself without a second process (measured on this VM:
    ``BlockingIOError: [Errno 11]``).
    """
    with serialized_console(tmp_path):
        assert unhonored_console_lock() is None
        probe = os.open(str(tmp_path / RESOURCE_NAME), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(probe, fcntl.LOCK_SH | fcntl.LOCK_NB)
        finally:
            os.close(probe)


def test_outside_the_block_the_guard_says_nothing_is_held():
    reason = unhonored_console_lock()
    assert reason is not None
    assert "holds NO exclusive console lock" in reason


def test_the_block_releases_the_lock_on_the_way_out(tmp_path):
    """Otherwise the first console cell of a run would hold the bed to the end."""
    with serialized_console(tmp_path):
        pass
    assert unhonored_console_lock() is not None
    probe = os.open(str(tmp_path / RESOURCE_NAME), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(probe, fcntl.LOCK_SH | fcntl.LOCK_NB)  # would raise if still held
        fcntl.flock(probe, fcntl.LOCK_UN)
    finally:
        os.close(probe)


def test_the_guard_reads_the_kernel_and_not_its_own_bookkeeping(monkeypatch, tmp_path):
    """INJECTED: ``console_access`` replaced by a context manager that locks nothing.

    Every signal this suite owns still says protected -- the block was
    entered, ``_HELD`` names a file. The guard must still refuse, because the
    only thing that keeps a second worker off the console is the flock.
    """

    @contextlib.contextmanager
    def _locks_nothing(lock_dir=None, *, exclusive):
        yield

    monkeypatch.setattr(_console_safety, "console_access", _locks_nothing)
    with serialized_console(tmp_path):
        reason = unhonored_console_lock()
    assert reason is not None
    assert "is NOT actually locked" in reason


def test_no_other_process_can_take_the_console_while_the_block_holds_it(tmp_path):
    """Cross-PROCESS, because cross-worker is what the suite actually does."""
    probe = (
        "import fcntl, sys, os\n"
        f"fd = os.open({str(tmp_path / RESOURCE_NAME)!r}, os.O_RDWR | os.O_CREAT, 0o644)\n"
        "try:\n"
        "    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        "except BlockingIOError:\n"
        "    sys.exit(9)\n"
        "sys.exit(0)\n"
    )
    with serialized_console(tmp_path):
        blocked = subprocess.run(
            [sys.executable, "-c", probe], capture_output=True, text=True, timeout=60, check=False
        )
    free = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, timeout=60, check=False
    )
    assert blocked.returncode == 9, f"a second process took the console: {blocked.stderr}"
    assert free.returncode == 0, f"the lock outlived its block: {free.stderr}"


def test_console_transports_are_swept_before_the_lock_is_released(monkeypatch, tmp_path):
    """The sweep must run while the lock is still HELD, not after.

    ``pytest-timeout``'s signal can abort a test before its ``close()`` runs,
    leaving the guest's one client slot occupied by a transport nobody owns.
    Releasing first would hand the next holder a console that is still taken --
    and the ordering is invisible from a passing run, because both orders
    sweep.
    """
    seen: "list[str | None]" = []
    monkeypatch.setattr(
        _console_safety, "abort_console_transports", lambda: seen.append(unhonored_console_lock())
    )
    with serialized_console(tmp_path):
        pass
    assert seen == [None], f"the sweep did not run inside the lock: {seen}"


def test_both_trees_take_the_console_lock_in_the_same_directory(tmp_path, monkeypatch):
    """One directory for the console lock, because two would be two locks.

    ``tests/integration/host/conftest.py`` is the only other holder of this
    lock. Both trees take ``console_access``'s default directory, the bed-lock
    root, and neither derives one from the session: a directory derived from
    ``getbasetemp()`` differs between sessions, and two sessions on one guest
    would then lock different files with no symptom until it wedges.
    """
    for holder in (
        CHECKOUT_ROOT / "tests" / "integration" / "host" / "conftest.py",
        CHECKOUT_ROOT / "tests" / "conformance" / "_console_safety.py",
    ):
        assert "getbasetemp" not in holder.read_text(), (
            f"{holder.relative_to(CHECKOUT_ROOT)} derives a lock directory from the session "
            f"again -- console_access must take its default, the bed-lock root"
        )
    monkeypatch.setenv(BED_LOCK_ROOT_ENV, str(tmp_path))
    with console_access(exclusive=True):
        assert (tmp_path / GATE_NAME).is_file()
        assert (tmp_path / RESOURCE_NAME).is_file()


# --- What resolving the bed space drags in (Task 4) --------------------------
#
# `ResolvedCell` used to live in `tests/conformance/_cells.py`, the HERMETIC
# venue, which imports the tier-2 chaos lane's loopback `sshd` fixtures and the
# BusyBox artifact matrix at module level. Taking the shape from there meant
# the BED resolver imported all of it: measured before the split, `import
# tests.conformance._bed` pulled in `tests.integration.chaos._sshd` and
# `tests.integration.chaos._target`. `tests/conformance/_resolved.py` is the
# shape's own module now, and this is what keeps it that way.


def _tests_modules_imported_by(module: str) -> "list[str]":
    """Which ``tests.*`` modules a FRESH interpreter pulls in to import *module*.

    A subprocess, because THIS process's ``sys.modules`` answers a different
    question depending on how the run was invoked -- and a guard that changes
    its verdict with the command line is the trap
    ``tests/integration/host/conftest.py`` documents at length. Measured in
    this worktree, at the moment a test in this file runs:

    - path-LESS (``pytest -k ...``, the shape ``make coverage``'s hostless
      legs use): ``tests.integration.chaos._sshd`` is ALREADY imported, along
      with every other test module in the suite, because a path-less run
      collects them all;
    - path-NAMED at this file alone: nothing under ``tests.integration`` is
      imported at all.

    So an in-process probe would report the outer session's imports in the
    first shape -- passing or failing whatever ``_bed`` does -- and only
    happen to be right in the second.
    """
    probe = (
        "import importlib, sys; importlib.import_module(sys.argv[1]); "
        "print('\\n'.join(sorted(m for m in sys.modules if m.startswith('tests.'))))"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe, module],
        cwd=str(CHECKOUT_ROOT),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, f"the import probe could not import {module}:\n{result.stderr}"
    return result.stdout.split()


def test_resolving_the_bed_space_does_not_import_the_hermetic_venues_fixtures():
    """The bed venue reaches real hardware; it has no use for a loopback ``sshd``.

    The DIRECT regression -- ``_bed`` importing ``_cells`` again -- can no
    longer happen silently, because ``_cells`` now imports ``_bed`` for the
    dispatch and the pair would be a cycle (measured: ``ImportError: cannot
    import name 'ResolvedCell' from partially initialized module
    'tests.conformance._cells'``). What this catches is the INDIRECT one: a
    convenience import of any module that itself reaches the chaos lane, which
    nothing about a cycle prevents and nothing else in this file would notice.
    """
    dragged = _tests_modules_imported_by("tests.conformance._bed")
    assert dragged, "the import probe reported no tests.* modules at all"
    strays = [m for m in dragged if m.startswith("tests.integration")]
    assert not strays, (
        f"importing tests.conformance._bed dragged in {strays} -- the bed resolver is a "
        f"pure function of committed lab data and must not import the hermetic venue's "
        f"loopback sshd machinery to get there"
    )


def test_the_import_probe_can_see_a_module_that_does_import_them():
    """The guard above must be able to FAIL, and this is what says it still can.

    The hermetic venue genuinely imports the chaos lane's fixtures -- that is
    the machinery it stands its cells up with -- so the same probe pointed at
    ``_cells`` must report them. If this goes quiet (a lazy import there, a
    ``sys.path`` change that makes the subprocess import nothing at all), the
    probe has stopped discriminating and the guard above is green for a reason
    that has nothing to do with ``_bed``.
    """
    strays = [
        m
        for m in _tests_modules_imported_by("tests.conformance._cells")
        if m.startswith("tests.integration")
    ]
    assert strays, (
        "tests.conformance._cells no longer imports anything under tests.integration, so "
        "the probe above can no longer tell a module that drags the chaos fixtures in "
        "from one that does not"
    )


# --- The remote scratch directory, and the transfer contract's domain -------
#
# All hostless, for the reason the module header gives: where a file lands on
# a device is a function of committed lab data plus otto's own filesystem
# model, and neither needs a bed to ask. Reaching the device is the transfer
# contract's job, and it has its own bed run.

# The three guests that declare `filesystem: "none"`, recorded rather than
# derived. Deriving this list from the same call `bed_scratch_dir` makes would
# be the implementation agreeing with itself; the point of writing it down is
# that a fourth no-FS guest, or a variant renamed under one of these three,
# has to come through here and be seen.
NO_FILESYSTEM_GUESTS = ["zephyr37_nofs", "zephyr37_llext", "zephyr44_llext"]

# What the other thirteen elements answer. `/RAM:` and `/lfs` are otto's, via
# `build_filesystem`; `/tmp` is the value `tests/conftest.py`'s `_UNIX_KIT`
# and `_BUSYBOX_KIT` already declare for these same hosts.
EXPECTED_SCRATCH = {
    "test1": "/tmp",
    "test2": "/tmp",
    "test3": "/tmp",
    "test4": "/tmp",
    "bb1161": "/tmp",
    "bb1211": "/tmp",
    "bb1281": "/tmp",
    "bb1310": "/tmp",
    "bb1350": "/tmp",
    "zephyr37_fat": "/RAM:",
    "zephyr27_fat": "/RAM:",
    "zephyr37_lfs": "/lfs",
    "zephyr44_lfs": "/lfs",
}


def _outside_the_domain(space):
    return [rc for rc in space if not applicable_cell(rc)]


def _inside_the_domain(space):
    return [rc for rc in space if applicable_cell(rc)]


def test_the_transfer_domain_excludes_exactly_the_filesystem_less_guests():
    """WHICH cells the narrowing drops, pinned by name and by count.

    The guard the controller asked for, and it fails in both directions on
    purpose: a domain that quietly WIDENS (a nofs guest becoming applicable,
    which is what reversing the two branches of `bed_scratch_dir` would do --
    a filesystem-less host reports the same empty `default_dest_dir` a POSIX
    one does) fails the element comparison, and a domain that quietly NARROWS
    (a `fat-ram` guest losing its mount) fails it the other way.

    52 of 55, not "most of them": the count is written down because the set
    comparison alone would still pass if a fourth guest were added with no
    filesystem and this list were updated to match without anyone asking why.
    """
    space = bed_space()
    assert len(space) == 55

    outside = _outside_the_domain(space)
    assert sorted({rc.cell.element for rc in outside}) == sorted(NO_FILESYSTEM_GUESTS)
    assert len(outside) == 3, (
        f"a Zephyr host reports a single (term, console) pair, so each excluded guest "
        f"contributes exactly one cell -- got {[cell_label(rc) for rc in outside]}"
    )
    assert len(_inside_the_domain(space)) == 52


#: The bed cells the path contracts run on: every cell of the unix kind's richest
#: host (test2, the only one with console cells), every cell of bb1350, and the
#: first cell of every other host with somewhere to put a file.
PATH_DOMAIN_BED = [
    "bed-busybox[bb1161:telnet:shell]",
    "bed-busybox[bb1211:telnet:shell]",
    "bed-busybox[bb1281:telnet:shell]",
    "bed-busybox[bb1310:telnet:shell]",
    "bed-busybox[bb1350:console:shell]",
    "bed-busybox[bb1350:ssh:nc]",
    "bed-busybox[bb1350:ssh:shell]",
    "bed-busybox[bb1350:telnet:nc]",
    "bed-busybox[bb1350:telnet:shell]",
    "bed-unix[test1:ssh:scp]",
    "bed-unix[test2:console:ftp]",
    "bed-unix[test2:console:scp]",
    "bed-unix[test2:console:sftp]",
    "bed-unix[test2:ssh:ftp]",
    "bed-unix[test2:ssh:nc]",
    "bed-unix[test2:ssh:scp]",
    "bed-unix[test2:ssh:sftp]",
    "bed-unix[test2:telnet:ftp]",
    "bed-unix[test2:telnet:nc]",
    "bed-unix[test2:telnet:scp]",
    "bed-unix[test2:telnet:sftp]",
    "bed-unix[test3:ssh:scp]",
    "bed-unix[test4:ssh:scp]",
    "bed-zephyr[zephyr27_fat:telnet:console]",
    "bed-zephyr[zephyr37_fat:telnet:console]",
    "bed-zephyr[zephyr37_lfs:telnet:console]",
    "bed-zephyr[zephyr44_lfs:telnet:console]",
]


#: The bed cells the home path contracts run on: the unix and BusyBox cells of
#: the path domain, every one but the Zephyr guests' (23 cells).
PATH_HOME_DOMAIN_BED = [label for label in PATH_DOMAIN_BED if not label.startswith("bed-zephyr")]

#: The bed cells the relative path contract for a named user runs on: the home path
#: domain's, without the BusyBox guests, which declare no user to name, and the console over
#: ftp, which carries a transfer as none (13 cells).
PATH_HOME_USER_DOMAIN_BED = [
    label
    for label in PATH_HOME_DOMAIN_BED
    if label.startswith("bed-unix") and label != "bed-unix[test2:console:ftp]"
]

#: The bed cells the console's refusals of a relative path run on: the one console's.
PATH_HOME_USER_CONSOLE_DOMAIN_BED = [
    label for label in PATH_HOME_DOMAIN_BED if label.startswith("bed-unix[test2:console:")
]

#: The hermetic cells the home path contracts run on: the loopback ssh host's.
PATH_HOME_DOMAIN_HERMETIC = ["loopback-ssh[loopback:ssh:scp]", "loopback-ssh[loopback:ssh:sftp]"]


#: The hermetic cells the path contracts run on: every one.
PATH_DOMAIN_HERMETIC = [
    "busybox-artifact[busybox-1.16.1:local:local]",
    "busybox-artifact[busybox-1.21.1:local:local]",
    "busybox-artifact[busybox-1.28.1:local:local]",
    "busybox-artifact[busybox-1.31.0:local:local]",
    "busybox-artifact[busybox-1.35.0:local:local]",
    "local[local:local:local]",
    "loopback-ssh[loopback:ssh:scp]",
    "loopback-ssh[loopback:ssh:sftp]",
]


def _domain(
    module: types.ModuleType, space: "list[ResolvedCell]", monkeypatch: pytest.MonkeyPatch
) -> "list[str]":
    """The labels of *space* *module*'s ``applicable_cell`` takes, with *space* as the venue."""
    monkeypatch.setattr(_path_domain, "_venue_domain", lambda extras: path_domain(space))
    return sorted(cell_label(rc) for rc in space if module.applicable_cell(rc))


@pytest.mark.parametrize(
    ("module", "venue", "pinned"),
    [
        (_path_contract, "bed", PATH_DOMAIN_BED),
        (_path_contract, "hermetic", PATH_DOMAIN_HERMETIC),
        (_path_home_contract, "bed", PATH_HOME_DOMAIN_BED),
        (_path_home_contract, "hermetic", PATH_HOME_DOMAIN_HERMETIC),
        (_path_home_user_contract, "bed", PATH_HOME_USER_DOMAIN_BED),
        (_path_home_user_console_contract, "bed", PATH_HOME_USER_CONSOLE_DOMAIN_BED),
    ],
    ids=[
        "path on the bed",
        "path on the hermetic venue",
        "home on the bed",
        "home on the hermetic venue",
        "a named user's home on the bed",
        "a named user's home refused on the bed's console",
    ],
)
def test_a_path_contract_runs_on_its_pinned_cells(module, venue, pinned, monkeypatch):
    """Each path module's ``applicable_cell``, over a venue's whole space, is its pin."""
    space = bed_space() if venue == "bed" else hermetic_space()
    assert _domain(module, space, monkeypatch) == pinned


#: The bed cells the answer contracts run on: the first cell of each host and term.
ANSWER_DOMAIN_BED = [
    "bed-busybox[bb1161:telnet:shell]",
    "bed-busybox[bb1211:telnet:shell]",
    "bed-busybox[bb1281:telnet:shell]",
    "bed-busybox[bb1310:telnet:shell]",
    "bed-busybox[bb1350:console:shell]",
    "bed-busybox[bb1350:ssh:shell]",
    "bed-busybox[bb1350:telnet:shell]",
    "bed-unix[test1:ssh:scp]",
    "bed-unix[test1:telnet:scp]",
    "bed-unix[test2:console:scp]",
    "bed-unix[test2:ssh:nc]",
    "bed-unix[test2:telnet:nc]",
    "bed-unix[test3:ssh:scp]",
    "bed-unix[test3:telnet:scp]",
    "bed-unix[test4:ssh:scp]",
    "bed-unix[test4:telnet:scp]",
    "bed-zephyr[zephyr27_fat:telnet:console]",
    "bed-zephyr[zephyr37_fat:telnet:console]",
    "bed-zephyr[zephyr37_lfs:telnet:console]",
    "bed-zephyr[zephyr37_llext:console:console]",
    "bed-zephyr[zephyr37_nofs:console:console]",
    "bed-zephyr[zephyr44_lfs:telnet:console]",
    "bed-zephyr[zephyr44_llext:console:console]",
]

#: The hermetic cells the answer contracts run on: every one.
ANSWER_DOMAIN_HERMETIC = PATH_DOMAIN_HERMETIC


@pytest.mark.parametrize(
    ("venue", "pinned"),
    [("bed", ANSWER_DOMAIN_BED), ("hermetic", ANSWER_DOMAIN_HERMETIC)],
    ids=["bed", "hermetic"],
)
def test_the_answer_contract_runs_on_its_pinned_cells(venue, pinned):
    """The answer domain over a venue's whole space is its pin."""
    space = bed_space() if venue == "bed" else hermetic_space()
    assert sorted(answer_domain(space, venue)) == pinned


def test_the_answer_domain_keeps_every_element_and_term():
    """Collapsing the transfer axis loses no host and no term."""
    space = bed_space()
    labels = answer_domain(space)
    kept = [rc for rc in space if cell_label(rc) in labels]
    assert len(kept) == len(labels)
    assert {(rc.cell.element, rc.cell.term) for rc in kept} == {
        (rc.cell.element, rc.cell.term) for rc in space
    }


#: The cells the extra spaces add, each the only one of its host: a draw over a space that
#: holds them keeps them all.
EXTRA_CELLS_BED = [
    "bed-container[alpine320-on-test3:ssh:scp]",
    "bed-container[centos7-on-test1:ssh:scp]",
    "bed-ftp-jail[test3-ftpjail:ssh:ftp]",
]


def _whole_bed_space() -> "list[ResolvedCell]":
    """The bed's cells and every extra one, whichever venue this session is in."""
    return [
        *bed_space(),
        *_container_cells.all_container_cells(),
        *_ftp_jail_cell.all_ftp_jail_cells(),
    ]


def test_the_answer_draw_is_what_it_was():
    """One cell per host and term of everything the bed resolves, the extra cells included."""
    assert sorted(answer_domain(_whole_bed_space())) == sorted(
        [*ANSWER_DOMAIN_BED, *EXTRA_CELLS_BED]
    )


def test_the_path_draw_is_what_it_was():
    """An extra cell is a kind of its own, so it takes no other cell's place in the draw."""
    assert sorted(path_domain(_whole_bed_space())) == sorted([*PATH_DOMAIN_BED, *EXTRA_CELLS_BED])


_POSIX_ANSWER_BED = [label for label in ANSWER_DOMAIN_BED if not label.startswith("bed-zephyr")]
_HOOKED_ANSWER_BED = [
    "bed-busybox[bb1350:ssh:shell]",
    "bed-unix[test1:ssh:scp]",
    "bed-unix[test2:ssh:nc]",
    "bed-unix[test3:ssh:scp]",
    "bed-unix[test4:ssh:scp]",
]
_EXPECT_ANSWER_BED = sorted(
    [*ANSWER_DOMAIN_BED, "bed-unix[test2:telnet:sftp]", "bed-unix[test4:telnet:ftp]"]
)
_LOOPBACK_ANSWER = ["loopback-ssh[loopback:ssh:scp]", "loopback-ssh[loopback:ssh:sftp]"]


@pytest.mark.parametrize(
    ("module", "bed", "hermetic"),
    [
        ("test_answer_contract", ANSWER_DOMAIN_BED, ANSWER_DOMAIN_HERMETIC),
        ("test_answer_traced_contract", _POSIX_ANSWER_BED, ANSWER_DOMAIN_HERMETIC),
        ("test_answer_traced_at_open_contract", _HOOKED_ANSWER_BED, _LOOPBACK_ANSWER),
        ("test_answer_expect_contract", _EXPECT_ANSWER_BED, _LOOPBACK_ANSWER),
        ("test_answer_backreference_contract", _POSIX_ANSWER_BED, ANSWER_DOMAIN_HERMETIC),
    ],
)
@pytest.mark.parametrize("venue", ["bed", "hermetic"])
def test_each_answer_module_collects_its_pinned_cells(module, bed, hermetic, venue, monkeypatch):
    """Each answer module's ``applicable_cell``, over a venue's whole space, is its pin."""
    contract = importlib.import_module(f"tests.conformance.{module}")
    space = bed_space() if venue == "bed" else hermetic_space()
    monkeypatch.setattr(_answer_helpers, "_venue_domain", lambda draw: draw(space, venue))
    collected = sorted(cell_label(rc) for rc in space if contract.applicable_cell(rc))
    assert collected == (bed if venue == "bed" else hermetic)


@pytest.mark.parametrize(
    ("contract", "bed", "hermetic"),
    [
        (
            (
                "tests/conformance/test_failure_long_exec_contract.py"
                "::test_a_4000_character_exec_gives_its_own_result"
            ),
            ["bed-busybox[bb1350:ssh:shell:exec]"],
            [
                "local[local:local:local:exec]",
                "loopback-ssh-hooked[loopback:ssh:sftp:exec]",
                "loopback-ssh[loopback:ssh:sftp:exec]",
            ],
        ),
        (
            (
                "tests/conformance/test_failure_container_stop_contract.py"
                "::test_a_stopped_container_exec_leaves_no_command_running"
            ),
            [
                "bed-container[alpine320-on-test3:ssh:scp:exec]",
                "bed-container[centos7-on-test1:ssh:scp:exec]",
            ],
            None,
        ),
    ],
)
@pytest.mark.parametrize("venue", ["bed", "hermetic"])
def test_each_failure_module_collects_its_pinned_cells(contract, bed, hermetic, venue, monkeypatch):
    """Each failure contract's cells, as the conftest selects them from a venue, are its pin.

    The space is the venue's with the extra cells the module opts into, and
    the selection is the one its marks declare (``space_for``), so an
    ``exec`` entry dropped from a mark changes the labels pinned here. A
    hermetic pin of ``None`` is a bed-only module, which the hermetic venue
    never collects.
    """
    path, _, _ = contract.partition("::")
    module = importlib.import_module(path.removesuffix(".py").replace("/", "."))
    if venue == "hermetic" and hermetic is None:
        assert Path(path).name in BED_ONLY_MODULES
        return
    monkeypatch.setattr(_container_cells, "current_venue", lambda: venue)
    monkeypatch.setattr(_spaces, "_SPACE", bed_space() if venue == "bed" else hermetic_space())
    extras = _spaces.extras_of(vars(module))
    selected = space_for(contract, _spaces.venue_space(extras))
    collected = sorted(cell_label(rc) for rc in selected if module.applicable_cell(rc))
    assert collected == (bed if venue == "bed" else hermetic)


def test_a_named_session_is_not_asked_of_a_single_client_console():
    """A console that serves one client runs no named session, and every other entry."""
    space = {cell_label(rc): rc for rc in bed_space()}

    def offered(label: str) -> "list[str]":
        return [
            entry
            for entry in ("run", "exec", "session")
            if offers_the_form(dataclasses.replace(space[label], entry=entry))
        ]

    assert offered("bed-unix[test2:console:scp]") == ["run", "exec"]
    assert offered("bed-unix[test2:ssh:nc]") == ["run", "exec", "session"]


#: The prompts the bed's shells printed, each as the tail of a read that ends at it
#: (``send`` then ``expect``, 2026-12-14).
MEASURED_POSIX_PROMPTS = [
    "vagrant@test1:~$ ",
    "vagrant@zephyr:~$ ",
    "\x1b[?2004hvagrant@test2:~$ ",
    "pgw1af5168n1\r\nvagrant@zephyr:~$ ",
    "\x1b[?2004l\r\r\npgw161f8aen3\r\n\x1b[?2004hvagrant@test2:~$ ",
    "/root # ",
    "~ # ",
    "pgw12d3b87n2\r\n/root # ",
]

#: The BusyBox guests' prompts, from the same measured reads.
MEASURED_BUSYBOX_PROMPTS = ["/root # ", "~ # ", "pgw12d3b87n2\r\n/root # "]

#: Reads ending at a Zephyr prompt as measured on all seven guests (2026-12-14): ``~$ ``
#: on a telnet cell and ``uart:~$ `` on a console, after ``ESC[1;32m``.
MEASURED_ZEPHYR_PROMPTS = [
    "\x1b[m\r\notto-cf-1: command not found\r\n\x1b[1;32m~$ ",
    "\x1b[m\r\notto-cf-1: command not found\r\nretCode = -8\r\n\x1b[1;32muart:~$ ",
    "\x1b[m\r\n\x1b[1;31motto-cf-1: command not found\r\n\x1b[m\x1b[1;32muart:~$ \x1b[m",
]


def test_every_vocabulary_names_a_shell_prompt_pattern():
    assert POSIX.shell_prompt_pattern is not None
    assert BUSYBOX.shell_prompt_pattern is not None
    for words in ZEPHYR_SHELLS.values():
        assert words.shell_prompt_pattern is not None


@pytest.mark.parametrize("read", MEASURED_POSIX_PROMPTS)
def test_the_posix_prompt_pattern_ends_every_measured_read(read):
    assert re.search(POSIX.shell_prompt_pattern, read) is not None


@pytest.mark.parametrize("read", MEASURED_BUSYBOX_PROMPTS)
def test_the_busybox_prompt_pattern_ends_every_measured_read(read):
    assert re.search(BUSYBOX.shell_prompt_pattern, read) is not None


@pytest.mark.parametrize("read", MEASURED_ZEPHYR_PROMPTS)
def test_the_zephyr_prompt_pattern_ends_every_measured_read(read):
    for words in ZEPHYR_SHELLS.values():
        assert re.search(words.shell_prompt_pattern, read) is not None


#: Reads that do not end at a prompt, each a lookalike of one.
NOT_A_PROMPT = [
    "pgw1af5168n1\r\n",
    "pgw1af5168n1",
    "vagrant@test1:~$ pgw1af5168n1\r\n",
    "it costs 5$ ",
    "total: 3 # ",
    "a line ending in #",
    "~$ \x1b[m",
]


@pytest.mark.parametrize("read", NOT_A_PROMPT)
def test_the_login_contract_s_prompt_reading_stays_negative_on_a_lookalike(read):
    """``prompt_ends`` removes only the escapes beside a real prompt, so no lookalike becomes
    one on either unix vocabulary."""
    for words in (POSIX, BUSYBOX):
        resolved = dataclasses.replace(_resolved(DEFAULT_CELL), vocabulary=words)
        assert _login_seen.prompt_ends(resolved, read) is None


@pytest.mark.parametrize("read", NOT_A_PROMPT)
def test_no_prompt_pattern_matches_a_read_that_does_not_end_at_a_prompt(read):
    assert re.search(POSIX.shell_prompt_pattern, read) is None
    assert re.search(BUSYBOX.shell_prompt_pattern, read) is None
    for words in ZEPHYR_SHELLS.values():
        assert re.search(words.shell_prompt_pattern, read) is None


@pytest.mark.parametrize("worker_id", ["master", "gw10"])
def test_every_path_contract_name_fits_a_zephyr_basename(worker_id):
    """The longest name the path contracts land fits 32 characters, with or without xdist."""
    names = _path_contract.all_names(worker_id, "0a1b2c")
    names += _path_home_contract.all_names(worker_id, "0a1b2c")
    longest = max(names, key=len)
    assert len(longest) <= NAME_LIMIT, longest


def test_the_excluded_guests_are_the_ones_otto_says_have_nowhere_to_put_a_file():
    """The REASON, asked of otto directly rather than of the resolver.

    `bed_scratch_dir` reaches otto's answer through the built host's
    `default_dest_dir`; this reaches it through `build_filesystem`, which is
    the single source of truth `tests/conftest.py`'s `_zephyr_kit` names. Two
    different routes to the same answer, so this is a cross-check rather than
    a restatement of the implementation.
    """
    entries = {host["element"]: host for host in flat_hosts(BED_TECH)}
    for element in NO_FILESYSTEM_GUESTS:
        assert entries[element]["filesystem"] == "none"
        filesystem = build_filesystem("none")
        assert filesystem.mount is None
        assert filesystem.supports_transfer is False, (
            "`supports_transfer` is the flag ConsoleFileTransfer short-circuits run_put "
            "and run_get on; if it stopped being False for `none`, otto would no longer "
            "be treating a no-filesystem target as having nowhere to put a file"
        )


def test_every_bed_cells_scratch_dir_is_ottos_own_answer():
    """Each element's landing directory, against the recorded expectation.

    The four guests with a filesystem are cross-checked against
    `build_filesystem` a second time, so this cannot pass by agreeing with
    `bed_scratch_dir`'s route through the host.
    """
    entries = {host["element"]: host for host in flat_hosts(BED_TECH)}
    seen: dict[str, str | None] = {}
    for rc in bed_space():
        element = rc.cell.element
        if element in seen:
            continue
        if rc.remote_scratch is None:
            seen[element] = None
            continue
        # The argument is the hermetic venue's local `tmp_path`, and a bed
        # cell must IGNORE it. Passing a path that could not be a legitimate
        # answer means a resolver that started echoing its argument back
        # fails here rather than looking plausible.
        seen[element] = str(rc.remote_scratch(Path("/a-runner-path-that-must-not-be-used")))

    for element, expected in EXPECTED_SCRATCH.items():
        assert seen[element] == expected, f"{element} lands transfers at {seen[element]}"
        declared = entries[element].get("filesystem")
        if declared is not None:
            assert build_filesystem(declared).mount == expected, (
                f"{element}'s {declared!r} filesystem no longer mounts at {expected}"
            )
    assert sorted(seen) == sorted([*EXPECTED_SCRATCH, *NO_FILESYSTEM_GUESTS])


def test_a_resolved_cell_cannot_be_built_without_answering_where_a_file_lands():
    """The field is REQUIRED, which is the whole of its defence.

    A default of ``None`` would file every cell a future venue resolves as
    "has nowhere to put a file": the transfer contract would narrow to
    nothing, its `pytest_generate_tests` raise would fire, and the venue
    would have silently lost a contract. Nothing at runtime can catch that,
    because the construction site is where the answer has to be given -- so
    this pins that omitting it is an error at all.
    """
    with pytest.raises(TypeError, match="remote_scratch"):
        ResolvedCell(cell=Cell("nowhere", "ssh", "scp"), kind="fabricated", open_host=lambda: None)


def test_a_cell_with_nowhere_to_put_a_file_carries_no_scratch_callable():
    """`None`, not a path that would then be transferred into."""
    for rc in _outside_the_domain(bed_space()):
        assert rc.remote_scratch is None
        assert bed_scratch_dir(rc.cell.element) is None


def test_the_domain_is_read_off_the_filesystem_not_the_element_name(monkeypatch):
    """INJECTS the hostile condition: every real no-FS guest is *named* ``*nofs``/``*llext``.

    Two fabricated hosts, each the opposite of what its name suggests. A
    predicate that sniffed the element -- `"nofs" in element`, `"llext" in
    element` -- passes every real-data assertion in this file and fails both
    of these. So does one that read the `filesystem` STRING and listed the
    variants it knew, once a variant it had not heard of appears.
    """
    entries = {
        "a-name-that-says-nothing": dict(host_data("zephyr37_nofs", BED_TECH)),
        "zephyr99_nofs_llext": dict(host_data("zephyr37_fat", BED_TECH)),
    }

    # Injected at the LAB DATA, which is where a new guest actually comes
    # from -- not at the built host. A resolver that stopped reading lab data
    # and started reading a table would go green here without this. Both
    # readers are replaced: the entry and the element it belongs to are two
    # arguments now, and patching one alone would leave the other reading the
    # committed file for a name that is not in it.
    monkeypatch.setattr(_bed, "host_data", lambda element, tech=BED_TECH: entries[element])
    monkeypatch.setattr(_bed, "element_for", lambda element, tech=BED_TECH: Element(name=element))

    assert bed_scratch_dir("a-name-that-says-nothing") is None
    assert str(bed_scratch_dir("zephyr99_nofs_llext")) == "/RAM:"


def test_a_host_that_declares_its_own_landing_directory_is_honoured(monkeypatch):
    """Lab data wins over the ``/tmp`` fallback, with no edit to the resolver.

    The half of "a new guest gets a correct path for free" that the real lab
    data cannot show, because no entry in it declares `default_dest_dir`
    today. Injected rather than inherited for exactly that reason.
    """
    entry = dict(host_data("test1", BED_TECH))
    entry["default_dest_dir"] = "/var/tmp/otto-scratch"
    monkeypatch.setattr(_bed, "host_data", lambda element, tech=BED_TECH: entry)
    monkeypatch.setattr(_bed, "element_for", lambda element, tech=BED_TECH: Element(name=element))

    answer = bed_scratch_dir("declares-its-own")
    assert str(answer) == "/var/tmp/otto-scratch"
    assert answer != _POSIX_SCRATCH_DIR


def test_the_contracts_remote_basename_fits_every_domain_cells_declared_limit():
    """32 characters on every Zephyr guest, and the name has to fit ALL of them.

    Asked of the host's DECLARED `max_filename_len` rather than of the 32 in
    the lab file, because that field is what
    `BaseFileTransfer.put_files`/`get_files` validate the basename against --
    a refusal before anything transfers, which is how an over-long name would
    present.

    `master` is the longest worker id pytest-xdist can hand out here: a real
    worker is `gwN`, and `worker_id` is `master` under `-n0`.
    """
    longest = remote_name("master", _PAYLOAD_NAME)

    limits = {}
    for rc in _inside_the_domain(bed_space()):
        limits.setdefault(rc.cell.element, build_bed_host(rc.cell).max_filename_len)
    assert min(limits.values()) == 32, f"the tightest declared limit moved: {limits}"

    # The budget check FIRST, so a lengthened name reddens on the thing that
    # actually breaks rather than on the recorded length below it.
    for element, limit in limits.items():
        assert len(longest) <= limit, (
            f"{element} declares max_filename_len={limit}, which refuses {longest!r} "
            f"({len(longest)} chars) before any transfer starts"
        )
    assert len(longest) == 18, f"the recorded worst-case length moved: {longest!r}"


def test_a_nodeid_derived_remote_name_would_not_fit_and_this_check_can_see_it():
    """The check above must be able to FAIL, and this is the name that fails it.

    The obvious way to make a remote filename unique is to derive it from the
    pytest nodeid, and the brief for this work flagged it. Measured here
    rather than asserted: a bed cell's parametrization id alone is over the
    32-character limit every Zephyr guest declares, so that scheme would turn
    every Zephyr transfer into a filename refusal.
    """
    nodeid_derived = (
        "test_put_get_roundtrip_preserves_content[bed-zephyr[zephyr37_fat:telnet:console]].bin"
    )
    limits = {build_bed_host(rc.cell).max_filename_len for rc in _inside_the_domain(bed_space())}
    assert len(nodeid_derived) > min(limits)
    assert len(nodeid_derived) > 32


# --- The narrowing itself, exercised through the conftest hook --------------


class _RecordingMetafunc:
    """Just enough ``Metafunc`` for ``pytest_generate_tests`` to act on.

    The hook parametrizes over ``pytest.param(cell, marks=...)`` rather than
    over the cells themselves, because a cell may carry an expected-failure
    declaration. So this records the two halves separately: ``parametrized``
    is the cells, which is what every domain assertion here is about, and
    ``marks`` is the per-cell mark list, which is what the expected-failure
    assertions are about. Recording only the ``ParameterSet``s would make
    every domain assertion read through ``.values[0]``; recording only the
    cells would make the marks unobservable.

    ``config.stash`` and ``definition`` are REAL pytest objects and not
    stand-ins. The hook now also hands the COMPLEMENT of the domain to
    ``tests/conformance/_recording.py``'s ``note_domain_exclusions``, which
    stashes it against the config under the contract's own nodeid; a double
    that answered a bare ``SimpleNamespace`` there would be a double that
    disagrees with pytest about the shape of the seam.
    """

    def __init__(self, module, nodeid="tests/conformance/test_fabricated.py::test_contract"):
        self.fixturenames = ["resolved_cell"]
        self.config = SimpleNamespace(stash=pytest.Stash())
        self.definition = SimpleNamespace(nodeid=nodeid, name=nodeid.rpartition("::")[2])
        self.module = module
        self.parametrized = None
        self.marks = None

    def parametrize(self, argname, argvalues, ids=None, indirect=False):
        params = list(argvalues)
        self.parametrized = [param.values[0] for param in params]
        self.marks = [list(param.marks) for param in params]


def _module_declaring(applies):
    return SimpleNamespace(__name__="fabricated_contract", applicable_cell=applies)


def test_a_module_with_no_declared_domain_gets_every_drawn_cell(monkeypatch):
    """The positive control: three of the seven contracts declare no domain.

    Three MODULES declare one, covering the other four contracts --
    `test_transfer_contract` (cells with a remote directory, for both of its),
    `test_progress_contract` (the same predicate, for its one) and
    `test_timeout_contract` (cells whose vocabulary has a long-running
    command, for its one). The three that declare nothing are the exec file's,
    so a hook that narrowed unconditionally would still satisfy the declaring
    modules and only this test would notice.
    """
    drawn = bed_space()[:4]
    monkeypatch.setattr(_conformance_conftest, "_drawn_cells", lambda config: drawn)
    metafunc = _RecordingMetafunc(SimpleNamespace(__name__="no_domain"))

    _conformance_conftest.pytest_generate_tests(metafunc)
    assert metafunc.parametrized == drawn


def test_a_declared_domain_narrows_the_parametrization_to_its_cells(monkeypatch):
    """And the cells it drops are dropped, not drawn-and-skipped."""
    space = bed_space()
    drawn = [_inside_the_domain(space)[0], _outside_the_domain(space)[0]]
    monkeypatch.setattr(_conformance_conftest, "_drawn_cells", lambda config: drawn)
    metafunc = _RecordingMetafunc(_module_declaring(applicable_cell))

    _conformance_conftest.pytest_generate_tests(metafunc)
    assert metafunc.parametrized == [drawn[0]]
    # The dropped cell is REMEMBERED, not merely dropped: it generates no
    # item, so nothing downstream could otherwise learn it was ever drawn --
    # and that is the only source the support matrix's `not_observable` list
    # has (tests/conformance/_observation.py).
    assert domain_exclusions(metafunc.config) == {metafunc.definition.nodeid: [drawn[1]]}


def test_a_domain_that_narrows_the_draw_to_nothing_raises_rather_than_skipping(monkeypatch):
    """INJECTED: pytest's answer to an empty parameter set is a SKIP.

    Unreachable from real data -- 3 of 55 bed cells and 0 of 8 hermetic ones
    are outside the only domain that exists, so no draw of 8 can miss every
    applicable cell. That is exactly why it is injected here instead of being
    left as a check nothing has ever reached: a skipped contract reports
    success for a contract nobody ran, and it would be invisible in a report
    that already carries the run's draw line.
    """
    drawn = _outside_the_domain(bed_space())
    monkeypatch.setattr(_conformance_conftest, "_drawn_cells", lambda config: drawn)
    metafunc = _RecordingMetafunc(_module_declaring(applicable_cell))

    with pytest.raises(RuntimeError, match="declares an applicable domain that none of"):
        _conformance_conftest.pytest_generate_tests(metafunc)
    assert metafunc.parametrized is None


def test_the_per_item_failure_hook_marks_only_the_item_it_names(monkeypatch):
    """The hook is read off the module by name and handed this item's own name.

    Two items of one fabricated module that declares the hook for one of them:
    the named item's params carry a strict xfail bounded by the declared
    exception, the other item's carry nothing; a module without the hook marks
    neither.
    """
    drawn = bed_space()[:2]
    monkeypatch.setattr(_conformance_conftest, "_drawn_cells", lambda config: drawn)

    class _DefectError(AssertionError):
        pass

    def declared(resolved, test_name):
        if test_name != "test_named":
            return None
        return KnownFailure(reason="#0: fabricated defect", raises=_DefectError)

    module = SimpleNamespace(__name__="fabricated_contract")
    setattr(module, _conformance_conftest._ITEM_XFAIL_HOOK, declared)
    prefix = "tests/conformance/test_fabricated.py::"
    named = _RecordingMetafunc(module, nodeid=prefix + "test_named")
    other = _RecordingMetafunc(module, nodeid=prefix + "test_other")
    bare = _RecordingMetafunc(SimpleNamespace(__name__="bare"), nodeid=prefix + "test_named")

    for metafunc in (named, other, bare):
        _conformance_conftest.pytest_generate_tests(metafunc)
    assert [[(m.name, m.kwargs) for m in marks] for marks in named.marks] == [
        [("xfail", {"reason": "#0: fabricated defect", "strict": True, "raises": _DefectError})]
    ] * len(drawn)
    assert other.marks == [[]] * len(drawn)
    assert bare.marks == [[]] * len(drawn)


def test_the_scratch_fixture_refuses_a_cell_the_domain_should_have_excluded():
    """The fixture and the domain must not be able to disagree in silence.

    Reached through ``__wrapped__`` because pytest refuses a direct call of a
    fixture function. A lenient fallback here -- ``or tmp_path`` -- would put
    back the original bug (a runner path handed to ``scp`` as a remote
    directory) for any cell whose contract forgot to declare its domain.
    """
    outside = _outside_the_domain(bed_space())[0]
    with pytest.raises(RuntimeError, match="has nowhere on its host to put a file"):
        _conformance_conftest.remote_scratch.__wrapped__(outside, Path("/unused"))


def test_the_hermetic_venue_answers_with_a_runner_path_for_every_cell():
    """The other venue's answer, so the field cannot become bed-only by accident.

    A hermetic cell whose ``remote_scratch`` went ``None`` would silently drop
    the transfer contract out of ``make conformance`` -- the lane CI runs
    nightly -- while every other contract stayed green.
    """
    space = hermetic_space()
    assert len(space) == 8
    for rc in space:
        assert rc.remote_scratch is not None, cell_label(rc)
        assert applicable_cell(rc)

    # And it must be UNDER the tmp_path it was handed, not merely non-None.
    # A hermetic cell answering a device path (`/tmp` on some guest, say)
    # satisfies "not None" while transferring outside the test's own sandbox
    # -- on the runner, into a directory pytest never cleans.
    with tempfile.TemporaryDirectory(prefix="conformance-scratch-check-") as tmp:
        sandbox = Path(tmp)
        for rc in space:
            answer = rc.remote_scratch(sandbox)
            assert answer.is_relative_to(sandbox), (
                f"{cell_label(rc)} answers {answer}, which is outside the tmp_path it "
                f"was given -- the hermetic venue's far side IS this filesystem"
            )
            assert answer.is_dir(), f"{cell_label(rc)} answered a directory that does not exist"


# ---------------------------------------------------------------------------
# The per-cell STIMULUS vocabulary: derived from lab data, and holding the
# asserted property constant while the spelling varies.
# ---------------------------------------------------------------------------

#: Every vocabulary the two venues can hand a cell today, by a short name the
#: parametrization ids read cleanly under. A RECORDED LIST rather than a walk
#: of the module: a vocabulary added and wired into a venue but left out of
#: these guards would otherwise be measured by nothing at all, and the walk
#: would make that invisible. `test_every_vocabulary_in_the_module_is_guarded`
#: pins the two against each other.
VOCABULARIES: "dict[str, Vocabulary]" = {"posix": POSIX, "busybox": BUSYBOX, **ZEPHYR_SHELLS}

#: The real output the measured stimuli answered with on the bed, for the
#: commands whose output the tester cannot choose and that no output case
#: records. Zephyr's ``help`` is not here: each guest's vocabulary carries it
#: as an output case, cut from that guest's recording, and the scripted host
#: answers it from there -- so the framing contract below is driven with the
#: real bytes, ``retval`` listed mid-line and the help formatter's cursor
#: moves included, the two near-misses a framing check must not call leaks.
MEASURED_ANSWERS: dict[str, str] = {
    "kernel uptime": "Uptime: 42441320 ms",
    # The POSIX vocabulary's multi-line `printf`: the tester chose these lines.
    POSIX.multiline_command: "otto-conformance-frame-1\notto-conformance-frame-2",
}


#: The contracts this guard drives, by the short name the case table uses.
#: Named rather than walked for the same reason `VOCABULARIES` is: a contract
#: that stopped being driven here would be a silent hole.
#:
#: Each is called with a NOTES LIST as its second argument, standing in for the
#: `note_observable` fixture `tests/conformance/conftest.py` supplies to a real
#: run. A no-op stub would do to make the call work, and a list is used instead
#: because it lets the honest-host guard below assert the one thing a stub would
#: hide: that the framing contract's observable really does DIFFER between the
#: two vocabularies. A contract that takes no note ignores its argument.
async def _on_an_app_shell(
    contract: "Callable[..., Awaitable[None]]", cell: ResolvedCell, *args: object
) -> None:
    """*contract* on a scripted cell, its application shell answering through ``run``.

    The scripted host has no shell to launch, so the contract's shell is
    :class:`~tests._fixtures.app_shells.RunAnsweredShell`: what this proves is
    how the contract judges a reply, which is where every lie below shows.
    """
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(_frame_app_shell_contract, "shell_on", RunAnsweredShell)
        await contract(cell, *args)


CONTRACTS = {
    "exit code": lambda cell, _notes: _exec_contract.test_exec_reports_the_documented_exit_code(
        cell
    ),
    "framing": lambda cell, _notes: _exec_contract.test_exec_frames_output_without_prompt_noise(
        cell
    ),
    "sequence": lambda cell, _notes: (
        _exec_contract.test_a_failing_command_is_not_reported_as_success(cell)
    ),
    "timeout": lambda cell, _notes: (
        _timeout_contract.test_a_command_exceeding_its_budget_fails_the_documented_way(cell)
    ),
    "output": lambda cell, notes: _output_contract.test_a_commands_value_is_its_exact_output(
        cell, notes.append
    ),
    "terminal": lambda cell, notes: (
        _terminal_contract.test_a_command_sees_the_terminal_mode_it_asked_for(cell, notes.append)
    ),
    "terminal default": lambda cell, notes: (
        _terminal_contract.test_the_default_session_keeps_its_mode(cell, notes.append)
    ),
    "frame output": lambda cell, notes: (
        _frame_contract.test_output_of_every_shape_keeps_the_frame_hidden(cell, notes.append)
    ),
    "frame session": lambda cell, notes: (
        _frame_session_contract.test_a_named_session_keeps_the_frame_hidden(cell, notes.append)
    ),
    # The scripted host keeps its files in memory, under any path it is handed.
    "frame identity": lambda cell, notes: (
        _frame_identity_contract.test_each_way_in_keeps_the_frame_hidden(
            cell, _SCRIPTED_SCRATCH, notes.append
        )
    ),
    "frame app shell": lambda cell, notes: _on_an_app_shell(
        CONTRACT_FUNCTIONS["frame app shell"], cell, notes.append
    ),
    "frame app shell borrowed": lambda cell, notes: _on_an_app_shell(
        CONTRACT_FUNCTIONS["frame app shell borrowed"], cell, notes.append
    ),
}

#: Each driven contract's function, so its entries are read off its own marker
#: (`entries_declared`, the one reader) rather than restated here.
CONTRACT_FUNCTIONS = {
    "exit code": _exec_contract.test_exec_reports_the_documented_exit_code,
    "framing": _exec_contract.test_exec_frames_output_without_prompt_noise,
    "sequence": _exec_contract.test_a_failing_command_is_not_reported_as_success,
    "timeout": _timeout_contract.test_a_command_exceeding_its_budget_fails_the_documented_way,
    "output": _output_contract.test_a_commands_value_is_its_exact_output,
    "terminal": _terminal_contract.test_a_command_sees_the_terminal_mode_it_asked_for,
    "terminal default": _terminal_contract.test_the_default_session_keeps_its_mode,
    "frame output": _frame_contract.test_output_of_every_shape_keeps_the_frame_hidden,
    "frame session": _frame_session_contract.test_a_named_session_keeps_the_frame_hidden,
    "frame identity": _frame_identity_contract.test_each_way_in_keeps_the_frame_hidden,
    "frame app shell": _frame_app_shell_contract.test_an_application_shell_keeps_the_frame_hidden,
    "frame app shell borrowed": (
        _frame_app_shell_contract.test_an_application_shell_on_a_borrowed_session_keeps_the_frame_hidden
    ),
}


def _nodeid(name: str) -> str:
    fn = CONTRACT_FUNCTIONS[name]
    return f"{fn.__module__.replace('.', '/')}.py::{fn.__name__}"


def _cells_of_contract(
    name: str, words: Vocabulary, lie: "str | None", **facts
) -> "list[ResolvedCell]":
    """The scripted cell in each variant contract *name* is asked on it by.

    Its entries, the hooked ``exec`` leg beside ``exec`` and its ``terminal`` values, through
    the one expansion collection uses (``tests/conformance/_entry.py``, ``crossed``), less what
    the contract's own domain leaves out.
    """
    selection = selection_of(_nodeid(name))
    applies = getattr(
        sys.modules[CONTRACT_FUNCTIONS[name].__module__], "applicable_cell", lambda _cell: True
    )
    cells = [
        cell
        for cell in crossed([_scripted_cell(words, lie, "", **facts)], selection)
        # No host of a shell that reads no mode gives a session without a terminal.
        if applies(cell) and (words.terminal_read_command is not None or owed_mode(cell) != "none")
    ]
    assert cells, f"{name} is asked on no scripted cell"
    return cells


#: The lies some variant of a contract is never told, each with the variants it is told to.
TOLD_WHERE: "dict[str, Callable[[ResolvedCell], bool]]" = {
    # Otto's own dispatcher takes no `terminal`, so only the unset variant drives it.
    "garbles_its_own_commands": lambda cell: cell.terminal is None,
    # A value that is owed a refusal anyway shows nothing of a host that refuses them all.
    "refuses_the_terminal_switch": lambda cell: (
        cell.terminal is not None and owed_mode(cell) != "refused"
    ),
    "accepts_a_refused_terminal": lambda cell: owed_mode(cell) == "refused",
    "refuses_without_naming_the_value": lambda cell: owed_mode(cell) == "refused",
    "a_terminal_asked_for_opens_the_way_to_none": lambda cell: (
        cell.terminal is False and owed_mode(cell) == "refused"
    ),
    # Seen where the default session has a terminal to lose, and a command reads it.
    "an_explicit_value_moves_the_default": lambda cell: (
        not cell.hooked and cell.vocabulary.terminal_read_command is not None
    ),
}


#: Each way a host can lie, and every contract that must catch it. A lie whose
#: contract is outside a vocabulary's applicable domain is dropped from that
#: vocabulary's cases by :func:`_lie_cases`, which records the drop as data
#: rather than letting it vanish into an empty assertion.
LIES: dict[str, set[str]] = {
    # The failure code is flattened to 1 -- the exact backend the exit-code
    # contract's "deliberately neither 0 nor 1 nor 255" comment is about.
    "collapses_failure_codes": {"exit code", "sequence"},
    # The `Status.Success` hardcoder the module docstring names.
    "always_reports_success": {"exit code", "sequence"},
    "leaks_a_frame_sentinel": {
        "framing",
        "sequence",
        "exit code",
        "frame output",
        "frame session",
        "frame identity",
        "frame app shell",
        "frame app shell borrowed",
    },
    "echoes_the_command_line": {
        "framing",
        "sequence",
        "exit code",
        "frame output",
        "frame session",
        "frame identity",
        "frame app shell",
        "frame app shell borrowed",
    },
    "swallows_all_output": {
        "framing",
        "sequence",
        "frame output",
        "frame session",
        "frame identity",
        "frame app shell",
        "frame app shell borrowed",
    },
    # A shell prompt where the command's answer should be. This is the case
    # the SHAPE assertion exists for: on a vocabulary that chose its output an
    # equality catches it, and on one that could not, only the pattern does.
    "answers_with_a_prompt": {"sequence", "timeout"},
    "stops_after_the_failure": {"sequence"},
    "never_times_out": {"timeout"},
    "wedges_the_session": {"timeout"},
    # The budget is reported, but the command otto started is left running.
    "leaves_the_command_running": {"timeout"},
    # Every command answered with a value one character off its case's.
    "garbles_the_output": {
        "output",
        "frame output",
        "frame session",
        "frame identity",
        "frame app shell",
        "frame app shell borrowed",
    },
    # A call naming a user answered as the login: user=, as_user() and the proxy road.
    "ignores_the_user_named": {"frame identity"},
    # Only what otto's own `run_own`/`exec_own` send is answered one character off.
    "garbles_its_own_commands": {"frame output"},
    # Every explicit `terminal=` refused, also where the host can give the mode.
    "refuses_the_terminal_switch": {"terminal"},
    # The value the hooked leg cannot give, taken without a word, or refused without its name.
    "accepts_a_refused_terminal": {"terminal"},
    "refuses_without_naming_the_value": {"terminal"},
    # `terminal=False` refused on a fresh host, and taken once `terminal=True` was asked for.
    "a_terminal_asked_for_opens_the_way_to_none": {"terminal"},
    # The session a call with no value uses follows the last explicit value.
    "an_explicit_value_moves_the_default": {"terminal default"},
}


def _contracts_for(words: Vocabulary) -> "list[str]":
    """The contracts whose applicable domain *words* is inside.

    The identity contract's domain is a cell with another user, which a
    scripted cell has exactly where its vocabulary can name the user.
    """
    return [
        name
        for name in CONTRACTS
        if (name != "timeout" or words.long_running_command is not None)
        and (name != "frame identity" or words.whoami_command is not None)
    ]


def _told_somewhere(name: str, words: Vocabulary, lie: str) -> bool:
    """Whether some variant of contract *name* is told *lie* in *words* (:data:`TOLD_WHERE`)."""
    told = TOLD_WHERE.get(lie, lambda _cell: True)
    return any(told(cell) for cell in _cells_of_contract(name, words, lie))


def _lie_cases() -> "list[tuple[str, str, tuple[str, ...]]]":
    """Every (vocabulary, lie) pair that has a contract to catch it, and which."""
    cases = []
    for vocab_name, words in VOCABULARIES.items():
        applicable = _contracts_for(words)
        for lie, caught_by in LIES.items():
            within = tuple(
                name
                for name in applicable
                if name in caught_by and _told_somewhere(name, words, lie)
            )
            if within:
                cases.append((vocab_name, lie, within))
    return cases


class _ScriptedHost:
    """A host that answers a vocabulary's stimuli, honestly or with one lie.

    THE POINT OF THE WHOLE CLASS: it lets the contracts themselves be run once
    per vocabulary, so "every cell asserts the same property" is proved by
    EXECUTION rather than by inspection. An honest host must satisfy every
    contract under every vocabulary, and each lying host must be caught under
    every vocabulary whose domain includes the contract that catches it. A
    vocabulary that quietly weakened an assertion would let a lie through, and
    that is what turns red here.

    Answers only the commands its vocabulary names, and RAISES on anything
    else. A permissive default would make a contract that drifted onto a
    hard-coded bash spelling pass against this double while failing on the
    bed, which is the failure this task exists to end.
    """

    def __init__(  # noqa: PLR0913 - one keyword per modelled behaviour
        self,
        words: Vocabulary,
        lie: "str | None",
        witnesses: "FakeWitnesses | None" = None,
        *,
        hooked: bool = False,
        login: "str | None" = None,
        files: "dict[str, tuple[str, int, str]] | None" = None,
        after_root_refusal: "str | None" = None,
        sudo_keeps: "frozenset[str]" = frozenset(),
        sudo_refuses: "frozenset[str]" = frozenset(),
        exec_shares_the_line: bool = False,
        walk: "tuple[str, ...]" = (),
        reads_also: "frozenset[str]" = frozenset(),
        no_account: "frozenset[str]" = frozenset(),
        refuses: "bool | None" = None,
    ) -> None:
        self._words = words
        # The one `terminal` value this host's entry cannot give, as a container's.
        self._refuses = refuses
        # The `terminal` a call that names none is given instead of the entry's own.
        self._moved_default: "bool | None" = None
        self._asked_for_a_terminal = False
        # The accounts the account database does not hold.
        self._no_account = no_account
        self._lie = lie
        # The accounts the session's shells run as, innermost first, as the vocabulary's
        # ancestry walk reports them; the login alone where empty.
        self._walk = walk
        # The owners whose mode-600 files any reader may read anyway (a hop that broke).
        self._reads_also = reads_also
        # The account a call naming no user runs as.
        self._login_name = login or _SCRIPTED_LOGIN
        # None: `user="root"` is answered. Else otto refuses it, as on a host that
        # declares no password for root, and what a `run` session then does:
        # "times-out" (left at su's prompt until closed), "answers" (usable),
        # "answers-as-root" (still root, which no measurement has shown),
        # "root-then-times-out" (prints root, then runs out of time), "root-then-login"
        # (prints root, then the login, and completes), "raises"
        # (the next run raises), or "cancelled" (the next run is cancelled).
        self._after_root_refusal = after_root_refusal
        self._left_at: "str | None" = None
        # The accounts whose sudo asks a password and keeps its timestamp: on `run`
        # the first elevated call of each prints otto's prompt line, later ones
        # none, until that account runs the vocabulary's sudo reset.
        self._sudo_keeps = sudo_keeps
        self._sudo_answered: "set[str]" = set()
        # The accounts sudo asks a password of and then refuses: on `run` the
        # prompt line and sudo's refusal, status 1; on `exec` otto's
        # PasswordRefusedError, naming the account (another, with the lie
        # "refuses_sudo_naming_another").
        self._sudo_refuses = sudo_refuses
        #: Leaving the device as found fails: the console reset answers not ok,
        #: and closing the host raises.
        self.recovery_fails = False
        # A console: `exec` runs on the line `run` does, so it is stuck where `run` is.
        self._exec_shares_the_line = exec_shares_the_line
        #: How many times the console was reset (`logout`) and the host closed.
        self.logouts = 0
        self.closes = 0
        self._hooked = hooked
        self._timed_out = False
        #: The ``terminal`` every ``run`` and ``exec`` call carried, in order.
        self.terminals: "list[bool | None]" = []
        # Minted as a real session mints its markers on open, so a leaked
        # frame is built from an id the framing check knows is otto's.
        self._markers = SessionMarkers.for_session(session_id=uuid.uuid4().hex[:_SESSION_ID_LEN])
        # Shared by every host one cell opens: the witness observer reads the
        # process the host under test started through a second host.
        self._witnesses = witnesses or fake_witnesses(words)
        # The user an `as_user()` block names, while inside it.
        self._scope_user: "str | None" = None
        # The files the confinement road places: path -> (content, mode, owner).
        # Shared where two hosts reach one device (a leg and its setup road).
        self._files = {} if files is None else files

    #: What the identity contract reads to pick its roads: a unix host's, which honours both.
    capabilities = UnixHost.capabilities

    async def run(
        self, command, timeout=None, terminal=None, _own=False, user=None, sudo=False
    ) -> Results:
        commands = [command] if isinstance(command, str) else list(command)
        self._check_terminal(terminal)
        self.terminals.append(terminal)
        if self._left_at == "times-out":
            return Results.collect(
                items=[self._timed_out_at_a_prompt(one, timeout) for one in commands]
            )
        if self._left_at == "raises":
            raise ConnectionError("scripted: the session is gone")
        if self._left_at == "cancelled":
            raise asyncio.CancelledError
        if self._left_at == "root-then-login":
            both = f"root\n{self._login_name}"
            return Results.collect(
                items=[
                    CommandResult(status=Status.Success, output=both, command=one, retcode=0)
                    for one in map(str, commands)
                ]
            )
        if self._left_at == "root-then-times-out":
            return Results.collect(
                items=[self._root_then_timed_out(one, timeout) for one in commands]
            )
        try:
            entries = [
                self._own_answer(self._run_one(one, timeout, terminal, user, sudo), _own)
                for one in commands
            ]
        except LoginProxyError:
            # The run session is left where the refusal left it.
            self._left_at = self._left_at or self._after_root_refusal
            raise
        if self._lie == "stops_after_the_failure":
            entries = self._truncate_at_the_failure(entries)
        return Results.collect(items=entries)

    @contextlib.asynccontextmanager
    async def open_session(self, name: str, *, terminal: "bool | None" = None):
        """A named session whose commands this host answers as its own ``run`` does.

        *terminal* is refused where ``run`` refuses it.
        ``switch_user`` makes every later command of the session run as that user.
        """
        self._check_terminal(terminal)
        switched: "list[str]" = []

        async def run(command, **kwargs):
            return await self.run(command, user=switched[-1] if switched else None, **kwargs)

        async def switch_user(*, user: str) -> None:
            switched.append(user)

        yield SimpleNamespace(run=run, switch_user=switch_user)

    def _run_one(self, command, timeout, terminal, user, sudo) -> CommandResult:
        """*command* down ``run``, the one session sudo's timestamp lives on."""
        account = user or self._scope_user or self._login_name
        if command == self._words.forget_sudo_command and not sudo:
            self._sudo_answered.discard(account)
            return CommandResult(status=Status.Success, output="", command=command, retcode=0)
        if sudo and account in self._sudo_refuses:
            refused = f"{self._refused_name(account)} is not in the sudoers file."
            return CommandResult(
                status=Status.Failed, output=f"{_PROMPT}\n{refused}", command=command, retcode=1
            )
        answer = self._answer_as(command, timeout, terminal, user, sudo)
        if not sudo or account not in self._sudo_keeps or account in self._sudo_answered:
            return answer
        self._sudo_answered.add(account)
        return dataclasses.replace(answer, output=f"{_PROMPT}\n{answer.output}")

    def _refused_name(self, account: str) -> str:
        """The account a sudo refusal names: *account*, or another under the lie."""
        return _options.REFUSED_USER if self._lie == "refuses_sudo_naming_another" else account

    async def close(self) -> None:
        """Close the session: the next call opens a fresh one, at no prompt."""
        self.closes += 1
        if self.recovery_fails:
            raise ConnectionError("scripted: closing the host failed")
        self._left_at = None

    async def logout(self) -> SimpleNamespace:
        """Reset the console to its login prompt, as otto's ``logout`` does: the session ends."""
        self.logouts += 1
        if self.recovery_fails:
            return SimpleNamespace(is_ok=False, msg="reset: no login prompt came back")
        self._left_at = None
        return SimpleNamespace(is_ok=True, msg="reset: login prompt restored")

    @classmethod
    def _root_then_timed_out(cls, command, timeout) -> CommandResult:
        """What a session that printed ``root`` and then hung answers: otto keeps the line."""
        return _identity.timed_out_follow_up(command, ROOT_LOGIN, timeout=timeout)

    @staticmethod
    def _timed_out_at_a_prompt(command, timeout) -> CommandResult:
        """What a session left at a password prompt answers: nothing, until its budget ran out."""
        return _identity.timed_out_follow_up(command, timeout=timeout)

    @contextlib.asynccontextmanager
    async def as_user(self, *, user: str):
        """Every command inside the block runs as *user*."""
        self._scope_user = user
        try:
            yield self
        finally:
            self._scope_user = None

    def _answer_as(
        self, command, timeout, terminal, user: "str | None", sudo: bool
    ) -> CommandResult:
        """*command*'s answer as the user the call, scope or sudo names."""
        if self._lie == "ignores_the_user_named":
            user = None
        if user == ROOT_LOGIN and not sudo and self._after_root_refusal is not None:
            if self._lie == "refuses_root_in_other_words":
                raise LoginProxyError(
                    "scripted: 'root' asked for a password again after one was sent"
                )
            raise LoginProxyError(
                f"scripted{_options.NO_PASSWORD_SENTENCE.format(account=ROOT_LOGIN)}"
            )
        if self._left_at == "answers-as-root" and user is None:
            user = ROOT_LOGIN
        reader = ROOT_LOGIN if sudo else (user or self._scope_user or self._login_name)
        if command == self._words.whoami_command:
            if self._lie == "times_out_after_answering_who":
                # The right name, status 0, and the call ran out of time anyway.
                return dataclasses.replace(self._lied(command, reader), timed_out=True)
            return self._lied(command, reader)
        if command == _identity_command_contract.SUDO_PROBE:
            # Root, with the account sudo was run from as SUDO_USER.
            sudo_user = user or self._scope_user or self._login_name
            return self._lied(command, f"{reader} {sudo_user}" if sudo else f"{reader} ")
        if (answer := self._file_answer(command, reader)) is not None:
            return answer
        return self._answer(command, timeout, terminal=terminal, default=True)

    def _lied(self, command: str, value: str, retcode: int = 0) -> CommandResult:
        """*value* as this host's lie, if it tells one about output, leaves it."""
        if self._lie == "leaks_a_frame_sentinel":
            value = f"{self._markers.begin}\n{value}"
        elif self._lie == "echoes_the_command_line":
            value = f"{command}\n{value}"
        elif self._lie == "swallows_all_output":
            value = ""
        elif self._lie == "garbles_the_output":
            value += "x"
        status = Status.Success if retcode == 0 else Status.Failed
        return CommandResult(status=status, output=value, command=command, retcode=retcode)

    def _file_answer(self, command: str, reader: str) -> "CommandResult | None":  # noqa: PLR0911 — one arm per command the fixture sends
        """The confinement commands' answers, over files kept in memory; ``None`` for others.

        A file is placed, read back by owner and mode, opened up and removed by
        root (``tests/conformance/_owned_files.py``). A mode-600 file is its
        owner's and root's alone: anyone else is refused it, unless the host
        reads with the login's rights (``reads_as_the_login``) and the login
        owns it.
        """
        if self._lie == "reads_as_the_login" and reader != ROOT_LOGIN:
            reader = self._login_name
        creating = r"sh -c 'umask 077 && set -C && echo (\S+) > (\S+)'"
        if created := re.fullmatch(creating, command):
            if created[2] in self._files:
                return self._lied(command, f"sh: {created[2]}: cannot overwrite existing file", 2)
            self._files[created[2]] = (created[1], 0o600, reader)
            return self._lied(command, "")
        if owned := re.fullmatch(r"sh -c 'chown (\S+) (\S+) && chmod (\d+) \S+'", command):
            token, _, owner = self._files[owned[2]]
            owner = owned[1] if reader == ROOT_LOGIN else owner
            self._files[owned[2]] = (token, int(owned[3], 8), owner)
            return self._lied(command, "")
        if stat := re.fullmatch(r"stat -c '%U %a' (\S+)", command):
            if stat[1] not in self._files:
                return self._lied(command, f"stat: cannot statx '{stat[1]}'", 1)
            _, mode, owner = self._files[stat[1]]
            return self._lied(command, f"{owner} {mode:o}")
        if chmod := re.fullmatch(r"chmod 644 (\S+)", command):
            token, _, owner = self._files[chmod[1]]
            self._files[chmod[1]] = (token, 0o644, owner)
            return self._lied(command, "")
        if account := re.fullmatch(r"getent passwd (\S+)", command):
            if account[1] in self._no_account:
                return self._lied(command, "", 2)
            entry = f"{account[1]}:x:1002:1002::/home/{account[1]}:/bin/bash"
            return self._lied(command, entry)
        scratch = re.escape(str(_SCRIPTED_SCRATCH))
        if removed := re.fullmatch(rf"rm ({scratch}/\S+)", command):
            if self._files.pop(removed[1], None) is None:
                return self._lied(command, f"rm: cannot remove '{removed[1]}'", 1)
            return self._lied(command, "")
        if there := re.fullmatch(rf"test -[ef] ({scratch}/\S+)", command):
            return self._lied(command, "", 0 if there[1] in self._files else 1)
        if read := re.fullmatch(r"cat (\S+)", command):
            if read[1] not in self._files:
                return self._lied(command, f"cat: {read[1]}: No such file or directory", 1)
            token, mode, owner = self._files[read[1]]
            if (
                mode == 0o600
                and reader not in (owner, ROOT_LOGIN)
                and owner not in self._reads_also
            ):
                named = f"{read[1]}.other" if self._lie == "refuses_another_path" else read[1]
                return self._lied(command, f"cat: {named}: Permission denied", 1)
            return self._lied(command, token)
        return None

    async def exec(
        self, command, timeout=None, terminal=None, _own=False, user=None, sudo=False
    ) -> CommandResult:
        self._check_terminal(terminal)
        self.terminals.append(terminal)
        if self._left_at == "times-out" and self._exec_shares_the_line:
            return self._timed_out_at_a_prompt(command, timeout)
        account = user or self._scope_user or self._login_name
        if sudo and account in self._sudo_refuses:
            raise PasswordRefusedError(
                f"scripted: sudo refused {self._refused_name(account)!r}. otto gave the "
                "password once and sudo turned the request down."
            )
        try:
            answer = self._answer_as(command, timeout, terminal, user, sudo)
        except LoginProxyError:
            if self._exec_shares_the_line:
                # A console: exec runs on the one line the refusal left at su's prompt.
                self._left_at = self._left_at or self._after_root_refusal
            raise
        result = self._own_answer(answer, _own)
        if self._lie == "exec_strips":
            # ast-grep-ignore: no-stripped-command-value -- the lie this host tells
            return dataclasses.replace(result, output=result.output.strip())
        return result

    def _own_answer(self, result: CommandResult, own: bool) -> CommandResult:
        """*result*, garbled when otto's own dispatcher sent it and the host lies about those."""
        if own and self._lie == "garbles_its_own_commands":
            return dataclasses.replace(result, output=result.output + "x")
        return result

    def _check_terminal(self, terminal: "bool | None") -> None:
        """Refuse *terminal* where this cell cannot give it, as otto does, by name.

        An ``ssh`` cell whose login is not proxied gives either mode, except
        that its hooked leg has a terminal only; unset, both entries have a
        terminal. A host told to (``refuses``) refuses one value. The lying hosts refuse
        every explicit value, take a refused one, or refuse it without naming it.
        """
        if terminal is None:
            return
        owed = (self._hooked and not terminal) or terminal is self._refuses
        if owed and self._lie == "refuses_without_naming_the_value":
            raise UnsupportedOptionError(option="terminal", host="scripted", reason="not here")
        if owed and self._lie == "accepts_a_refused_terminal":
            return
        if self._lie == "a_terminal_asked_for_opens_the_way_to_none":
            if owed and self._asked_for_a_terminal:
                return
            self._asked_for_a_terminal = self._asked_for_a_terminal or terminal
        if self._lie == "an_explicit_value_moves_the_default" and not owed:
            self._moved_default = terminal
        if self._lie == "refuses_the_terminal_switch" or owed:
            raise terminal_refusal(host="scripted", terminal=terminal, reason="is refused here")

    @staticmethod
    def _truncate_at_the_failure(entries: "list[CommandResult]") -> "list[CommandResult]":
        kept: list[CommandResult] = []
        for entry in entries:
            kept.append(entry)
            if not entry.is_ok:
                break
        return kept

    def _answer(
        self,
        command: str,
        timeout: "float | None",
        *,
        terminal: "bool | None" = None,
        default: bool = True,
    ) -> CommandResult:
        words = self._words
        if words.terminal_read_command is not None and command == words.terminal_read_command:
            if terminal is None and self._moved_default is not None:
                default = self._moved_default
            tty = default if terminal is None else terminal
            value = words.terminal_baseline_answer if tty else _terminal_contract.UNREAD
            return CommandResult(
                status=Status.Success, output=value or "", command=command, retcode=0
            )
        witnessed = self._witnesses.long_running_path(command)
        long_running = {words.long_running_command, words.detached_long_running_command}
        if timeout is not None and (command in long_running or witnessed is not None):
            if witnessed is not None:
                left = self._lie == "leaves_the_command_running"
                self._witnesses.record(witnessed, RUNNING if left else STOPPED)
            if self._lie == "never_times_out":
                return CommandResult(status=Status.Success, output="", command=command, retcode=0)
            self._timed_out = True
            return self._timed_out_at_a_prompt(command, timeout)
        if self._lie == "wedges_the_session" and self._timed_out:
            return CommandResult(
                status=Status.Failed, output="", command=command, retcode=1, msg="session is gone"
            )
        if (printed := self._witnesses.answer(command)) is not None:
            return CommandResult(status=Status.Success, output=printed, command=command, retcode=0)
        if (planted := self._planted(command)) is not None:
            return planted
        return self._ordinary(command)

    def _planted(self, command: str) -> "CommandResult | None":
        """The answer to the vocabulary's plant of a token, or ``None`` for any other command.

        The frame lies reach it as they reach the other commands' output.
        """
        words = self._words
        before, _, after = words.distinct_answer_template.partition("{token}")
        if not (command.startswith(before) and command.endswith(after)):
            return None
        token = command[len(before) : len(command) - len(after)]
        if not token.startswith(OTTO_SENTINEL_PREFIX):
            return None
        value = words.distinct_answer_value_template.format(token=token)
        if self._lie == "leaks_a_frame_sentinel":
            value = f"{self._markers.begin}\n{value}"
        elif self._lie == "echoes_the_command_line":
            value = f"{command}\n{value}"
        elif self._lie == "swallows_all_output":
            value = ""
        code = words.distinct_answer_code
        status = Status.Success if code == 0 else Status.Failed
        return CommandResult(status=status, output=value, command=command, retcode=code)

    def _ordinary(self, command: str) -> CommandResult:
        words = self._words
        if command == words.ancestry_command:
            walked = self._walk or (self._login_name,)
            lines = []
            for account in walked:
                lines += [f"{account} bash", "root su"]
            lines[-1:] = [f"{walked[-1]} sshd", "root sshd"]
            return self._lied(command, "\n".join(lines))
        case = self._case_for(command)
        if case is not None and command != words.multiline_command:
            # The frame lies and the garbling reach a case's value as any other output.
            return self._lied(command, case.value, case.retcode)
        retcode = {
            words.succeeding_command: 0,
            words.failing_command: words.failing_code,
            words.sequence_failing_command: words.sequence_failing_code,
            words.multiline_command: 0,
            words.single_line_command: 0,
            # The lookalike: printed by `printf` on a POSIX shell, quoted back
            # by a Zephyr shell as an unknown command.
            words.sentinel_plant_command: 0
            if words.sentinel_plant_expected
            else words.failing_code,
        }.get(command, "unknown")
        if retcode == "unknown":
            raise AssertionError(
                f"a contract issued {command!r}, which the {words!r} vocabulary does not "
                f"name -- a hard-coded spelling has crept back into a contract body"
            )
        value = self._output_for(command)
        status = Status.Success if retcode == 0 else Status.Failed
        if self._lie == "always_reports_success":
            return CommandResult(status=Status.Success, output=value, command=command, retcode=0)
        if self._lie == "collapses_failure_codes" and retcode != 0:
            retcode = 1
        return CommandResult(status=status, output=value, command=command, retcode=retcode)

    def _case_for(self, command: str) -> "OutputCase | None":
        return next((one for one in self._words.output_cases if one.command == command), None)

    def _output_for(self, command: str) -> str:
        words = self._words
        if command == words.multiline_command:
            # The multi-line command is also an output case on Zephyr (`help`);
            # it is answered here so the framing lies reach it.
            case = self._case_for(command)
            value = case.value if case is not None else MEASURED_ANSWERS[command]
        elif command == words.single_line_command:
            if self._lie == "answers_with_a_prompt":
                # Framing-clean, non-empty, and not the command line -- so only
                # an equality or a SHAPE can reject it.
                return "uart:~$"
            value = words.single_line_expected or MEASURED_ANSWERS[command]
        else:
            # Nothing asserts these commands' output, so an honest host may
            # answer with nothing.
            value = ""
        if self._lie == "leaks_a_frame_sentinel":
            return f"{self._markers.begin}\n{value}"
        if self._lie == "echoes_the_command_line":
            return f"{command}\n{value}"
        if self._lie == "swallows_all_output":
            return ""
        return value


#: The user a scripted session logs in as, and the second user a scripted cell
#: declares where its vocabulary can name a user.
_SCRIPTED_LOGIN, _SCRIPTED_OTHER_USER = "scripted", "scripted-other"

#: The user a scripted cell declares as reached through a proxy, where its
#: vocabulary can name a user; not ``mysql``, whose client the scripted host has not.
_SCRIPTED_PROXY_USER = ProxyUser(login="scripted-proxy", proxy="su", via=_SCRIPTED_LOGIN)

#: The remote directory a scripted cell's confinement road is handed.
_SCRIPTED_SCRATCH = Path("/scripted-scratch")


def _scripted_cell(
    words: Vocabulary,
    lie: "str | None",
    entry: str = RUN,
    *,
    hooked: bool = False,
    refuses: "bool | None" = None,
) -> ResolvedCell:
    """A resolved cell whose host is scripted rather than real, reached by *entry*.

    A unix ``ssh`` cell without a proxied login, the one shape that has a
    hooked leg (*hooked*).
    """

    witnesses = fake_witnesses(words)

    @contextlib.asynccontextmanager
    async def opener():
        yield _ScriptedHost(words, lie, witnesses, refuses=refuses)

    @contextlib.asynccontextmanager
    async def shell_opener():
        yield _ScriptedHost(words, lie, witnesses, hooked=True)

    plain = ResolvedCell(
        cell=Cell("scripted", "ssh", "transfer"),
        kind="scripted",
        open_host=opener,
        remote_scratch=None,
        vocabulary=words,
        entry=entry,
        family="unix",
        open_shell_host=shell_opener,
        login=_SCRIPTED_LOGIN,
        switch_user=_SCRIPTED_OTHER_USER if words.whoami_command is not None else None,
        proxy_users=(_SCRIPTED_PROXY_USER,) if words.whoami_command is not None else (),
    )
    if not hooked:
        return plain
    leg = hooked_leg(plain)
    assert leg is not None
    return leg


LIE_CASES = _lie_cases()


@pytest.mark.asyncio
@pytest.mark.parametrize("vocab_name", sorted(VOCABULARIES))
async def test_an_honest_host_satisfies_every_contract_in_every_vocabulary(vocab_name) -> None:
    """The stimulus varies; the contracts still pass. Half one of the property claim.

    Without this half, the lie matrix below would be satisfied by a contract
    that failed on EVERYTHING -- a body of `assert False` catches every lie in
    every vocabulary. So the honest host has to get through first.

    ALSO CAPTURES WHAT EACH CONTRACT SAYS IT WATCHED, which is what
    :func:`test_the_output_observable_differs_between_the_two_vocabularies`
    below compares across dialects.
    """
    words = VOCABULARIES[vocab_name]
    for name in _contracts_for(words):
        for cell in _cells_of_contract(name, words, None):
            await CONTRACTS[name](cell, [])


@pytest.mark.asyncio
@pytest.mark.parametrize("vocab_name", sorted(VOCABULARIES))
@pytest.mark.parametrize(
    ("name", "control"),
    [
        ("terminal", _terminal_contract.test_control_the_mode_reading_tells_a_terminal_from_none),
        (
            "terminal default",
            _terminal_contract.test_control_a_default_session_that_changed_is_refused,
        ),
    ],
)
async def test_the_terminal_controls_refuse_a_wrong_answer_in_every_vocabulary(
    vocab_name, name, control, monkeypatch
) -> None:
    """Also where no command reads the mode: the wrong answer is then one not the command's own.

    With a judge that takes any answer the control must fail, except where the value is owed a
    refusal: that control proves the refusal's judge.
    """
    words = VOCABULARIES[vocab_name]
    cells = _cells_of_contract(name, words, None)
    for cell in cells:
        await control(cell)
    monkeypatch.setattr(_terminal_contract, "judge", lambda _resolved, _result: "taken")
    for cell in cells:
        if owed_mode(cell) == "refused":
            continue
        with pytest.raises(AssertionError, match="should have refused"):
            await control(cell)


async def _noted_observable(vocab_name: str) -> str:
    """What the output contract says it watched, under *vocab_name*."""
    notes: "list[str]" = []
    await CONTRACTS["output"](_scripted_cell(VOCABULARIES[vocab_name], lie=None), notes)
    assert len(notes) == 1, f"the output contract noted {len(notes)} observables, not 1"
    return notes[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("zephyr", sorted(ZEPHYR_SHELLS))
async def test_the_output_observable_differs_between_the_two_vocabularies(zephyr) -> None:
    """★ THE CLAIM THE `observable` FIELD EXISTS FOR, measured rather than asserted.

    Spec §5 asks a `measured-ok` cell to name its observable BECAUSE a surface's
    observable differs by environment. The exact-output surface is where this
    tree's own version of that difference lives: a POSIX cell runs the shipped
    table of chosen bytes, a Zephyr cell only the stock commands its firmware
    fixes. Both directions are asserted -- the two must differ, AND each must
    name the arm it really ran -- because "they differ" alone is satisfied by
    two strings that differ for no reason.
    """
    posix = await _noted_observable("posix")
    firmware = await _noted_observable(zephyr)
    assert posix != firmware, (
        "the output observable renders identically on a POSIX and a Zephyr cell, so "
        "the matrix's `observable` field could not disagree with the surface's own name"
    )
    table = f"every row of the table `otto.testing.EXACT_OUTPUT_CASES` ({len(EXACT_OUTPUT_CASES)}"
    assert table in posix, posix
    assert "the stock commands whose output this firmware fixes" in firmware, firmware
    assert "`kernel version`" in firmware, firmware


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("vocab_name", "lie", "caught_by"),
    LIE_CASES,
    ids=[f"{vocab}-{lie}" for vocab, lie, _ in LIE_CASES],
)
async def test_every_lie_is_caught_in_every_vocabulary_that_can_be_asked(
    vocab_name, lie, caught_by
) -> None:
    """Half two: the SAME lies are caught whichever dialect the host is asked in.

    THIS IS THE GUARD THE VOCABULARY LAYER IS BUILT AROUND. Varying the
    stimulus per cell is the point; varying the ASSERTION would turn seven
    contracts into a per-userland suite that can never disagree with the
    product. A vocabulary that quietly narrowed what its cells are asked --
    an early return for a userland, an assertion moved behind an `if`, a
    weakened expectation -- lets one of these lies through, and this reddens.

    Each lie is driven through every contract that must catch it, rather than
    through one, so a contract that stopped catching it cannot be covered for
    by a sibling that still does.
    """
    words = VOCABULARIES[vocab_name]
    told = TOLD_WHERE.get(lie, lambda _cell: True)
    for name in caught_by:
        for cell in _cells_of_contract(name, words, lie):
            if not told(cell):
                await CONTRACTS[name](cell, [])
                continue
            with pytest.raises(AssertionError) as caught:
                await CONTRACTS[name](cell, [])
            assert "scripted" in str(caught.value), (
                f"the {name!r} contract caught {lie!r} under {vocab_name} as "
                f"{cell_label(cell)} but its message does not name the cell: {caught.value}"
            )


def _recording_cell(words: Vocabulary, lie: "str | None", entry: str, hosts: list) -> ResolvedCell:
    """:func:`_scripted_cell`, whose every opened host is also appended to *hosts*."""

    @contextlib.asynccontextmanager
    async def opener():
        host = _ScriptedHost(words, lie)
        hosts.append(host)
        yield host

    return dataclasses.replace(_scripted_cell(words, lie, entry), open_host=opener)


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", [RUN, EXEC])
async def test_each_frame_output_item_sends_its_own_terminal_value_and_no_other(entry) -> None:
    """An unproxied, unhooked ssh cell offers ``terminal=False`` too, and it is an item."""
    for asked in (None, False):
        hosts: "list[_ScriptedHost]" = []
        cell = dataclasses.replace(
            _recording_cell(POSIX, None, entry, hosts), entry=entry, terminal=asked
        )
        await CONTRACTS["frame output"](cell, [])
        assert {terminal for host in hosts for terminal in host.terminals} == {asked}
    words = selection_of(_FRAME_OUTPUT_CONTRACT).terminals
    assert terminal_values(dataclasses.replace(cell, terminal=None), words) == [None, False]


#: A container's entries, each with the one ``terminal`` value it refuses.
_CONTAINER_REFUSALS = [
    ("frame output", RUN, False),
    ("frame output", EXEC, True),
    ("frame session", SESSION, False),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "entry", "value"), _CONTAINER_REFUSALS)
@pytest.mark.parametrize(
    ("lie", "seen"),
    [
        (None, None),
        ("accepts_a_refused_terminal", "was not refused"),
        ("refuses_without_naming_the_value", "not by name"),
        ("garbles_the_output", "scripted"),
        ("leaks_a_frame_sentinel", "frame marker"),
    ],
)
async def test_a_value_a_containers_entry_refuses_is_judged_by_its_refusal(
    name, entry, value, lie, seen
) -> None:
    """The refusal item passes on otto's refusal alone, after an answer that is judged too."""
    cell = dataclasses.replace(
        _scripted_cell(POSIX, lie, entry, refuses=value), family=CONTAINER, terminal=value
    )
    notes: "list[str]" = []
    if seen is None:
        await CONTRACTS[name](cell, notes)
        assert len(notes) == 1
        assert f"terminal={value}" in notes[0]
        assert "refused" in notes[0]
        return
    with pytest.raises(AssertionError, match=seen):
        await CONTRACTS[name](cell, notes)
    assert notes == []


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["frame output", "frame session"])
@pytest.mark.parametrize("vocab_name", sorted(VOCABULARIES))
async def test_a_frame_in_a_value_is_refused_by_the_frame_check_itself(name, vocab_name) -> None:
    """A leaked marker fails the frame contracts at ``clean``, before any exact comparison.

    So the frame check of each value is what refuses it, not the comparison
    that happens to fail on the same reply.
    """
    with pytest.raises(AssertionError, match="frame marker"):
        await CONTRACTS[name](
            _scripted_cell(VOCABULARIES[vocab_name], "leaks_a_frame_sentinel"), []
        )


# --------------------------------------------------------------------------
# The identity contract's roads: which are asked, read off the cell's facts
# --------------------------------------------------------------------------

_PROMPT = "otto-sudo-AbCdEfGh12345678:"


def _identity_cell(**facts) -> ResolvedCell:
    """The scripted POSIX cell on the ``run`` entry, with *facts* replaced."""
    return dataclasses.replace(_scripted_cell(POSIX, None), **facts)


_LEG = {"leg": "proxied", "login": "test", "proxied_login": True}


@pytest.mark.parametrize(
    ("facts", "sudo_owes", "handle", "confined"),
    [
        ({}, _options.Answer("root", sudo_prompted=False), True, ["scripted-proxy"]),
        (
            {**_LEG, "password_sudo": True, "login_sudo": SudoFact(True, True, True)},
            _options.Answer("root", sudo_prompted=True),
            True,
            ["scripted-proxy"],
        ),
        (
            {**_LEG, "login_sudo": SudoFact(True, False, True)},
            _options.Denied("test"),
            True,
            ["scripted-proxy"],
        ),
        (
            {**_LEG, "entry": EXEC, "login_sudo": SudoFact(True, False, True)},
            _options.Denied("test", raises=PasswordRefusedError),
            True,
            [],
        ),
        (
            {
                **_LEG,
                "entry": EXEC,
                "password_sudo": True,
                "login_sudo": SudoFact(True, True, keeps_timestamp=True),
            },
            _options.Answer("root", sudo_prompted=False),
            True,
            [],
        ),
        (
            {
                **_LEG,
                "entry": EXEC,
                "password_sudo": True,
                "login_sudo": SudoFact(True, True, keeps_timestamp=False),
            },
            _options.Answer("root", sudo_prompted=True),
            True,
            [],
        ),
        (
            {**_LEG, "login_stand_in": True, "login_sudo": SudoFact(False, True, True)},
            _options.Answer("root", sudo_prompted=False),
            True,
            [],
        ),
        ({"entry": EXEC}, _options.Answer("root", sudo_prompted=False), True, []),
        (
            {"cell": Cell("scripted", "console", "transfer")},
            _options.Answer("root", sudo_prompted=False),
            False,
            ["scripted-proxy"],
        ),
    ],
    ids=[
        "base run",
        "leg asked",
        "leg denied",
        "leg denied on exec",
        "leg asked on exec, timestamp kept",
        "leg asked on exec, every time",
        "stand-in leg",
        "exec item",
        "console",
    ],
)
def test_the_identity_roads_follow_the_cell_s_facts(facts, sudo_owes, handle, confined) -> None:
    """What sudo owes, whether a handle can be switched and who is confined, per fact."""
    resolved = _identity_cell(**facts)
    host = _ScriptedHost(POSIX, None)
    roads = {road.name: road for road in _options.identity_roads(resolved, host)}
    assert roads["sudo"].expected == sudo_owes
    assert set(roads) == {
        "user",
        "as_user",
        "user=scripted-proxy",
        "as_user=scripted-proxy",
        "sudo",
    }
    assert roads["as_user=scripted-proxy"].scope_user == "scripted-proxy"
    assert _identity.takes_a_handle(resolved) is handle
    assert _frame_identity_contract.confined_users(resolved) == confined


@pytest.mark.parametrize(
    ("expected", "value", "retcode", "refused"),
    [
        (_options.Answer("root", sudo_prompted=True), f"{_PROMPT}\nroot", 0, False),
        (_options.Answer("root", sudo_prompted=True), "root", 0, True),
        (_options.Answer("root", sudo_prompted=True), f"{_PROMPT}\nroot\nx", 0, True),
        (_options.Answer("root", sudo_prompted=False), "root", 0, False),
        (_options.Answer("root", sudo_prompted=False), f"{_PROMPT}\nroot", 0, True),
        (_options.Answer("root"), "otto-sudo-x: root", 0, False),
        (
            _options.Denied("test"),
            f"{_PROMPT}\ntest is not in the sudoers file.",
            1,
            False,
        ),
        (_options.Denied("test"), "test is not in the sudoers file.", 1, True),
        (
            _options.Denied("test"),
            f"{_PROMPT}\ntest is not in the sudoers file.",
            0,
            True,
        ),
    ],
)
def test_a_sudo_value_is_compared_whole(expected, value, retcode, refused) -> None:
    """The one judgment of a sudo value: the prompt line only where sudo asks, then the word."""
    why = _options.value_mismatch(expected, value, retcode, timed_out=False)
    assert (why is not None) is refused
    # The same value from a call that ran out of time is never what is owed.
    assert _options.value_mismatch(expected, value, retcode, timed_out=True) is not None


@pytest.mark.asyncio
async def test_a_host_that_reads_as_the_login_fails_the_confinement_road() -> None:
    """A proxy user's read made with the login's rights is caught, on the ``run`` item.

    Not a row of :data:`LIES`: confinement is asked on the ``run`` item alone
    (``confined_users``), so an ``exec`` item cannot catch it, by design.
    """
    with pytest.raises(AssertionError, match="at mode 600, read what it should not"):
        await CONTRACTS["frame identity"](_scripted_cell(POSIX, "reads_as_the_login", RUN), [])


@pytest.mark.parametrize("vocab_name", sorted(VOCABULARIES))
def test_each_vocabulary_states_the_output_shapes_its_cases_hold(vocab_name) -> None:
    """``output_shapes`` is a stated fact, held to the cases it describes."""
    words = VOCABULARIES[vocab_name]
    held = tuple(_output_cases.first_of_each_shape(words.output_cases))
    assert held == words.output_shapes


@pytest.mark.parametrize(
    ("value", "shape"),
    [
        ("", "no output"),
        ("a", "one line"),
        (" ", "one line"),
        ("a\n", "many lines"),
        ("\n", "many lines"),
        ("a\nb", "many lines"),
    ],
)
def test_a_case_s_shape_is_read_off_its_value(value, shape) -> None:
    case = OutputCase(id="x", command="x", writes=f"{value}\n".encode())
    assert _output_cases.shape_of(case) == shape


def test_every_driven_contract_declares_entries() -> None:
    """A contract driven with no entries would be driven over nothing."""
    for name in CONTRACTS:
        assert selection_of(_nodeid(name)).entries, f"the {name!r} contract declares no entries"


@pytest.mark.asyncio
async def test_a_host_whose_exec_strips_fails_the_output_contract() -> None:
    """``exec`` trimming whitespace that ``run`` keeps is caught, hooked and not.

    POSIX only, and that is the evidence rather than an omission: the Zephyr
    cases' outputs carry no leading or trailing whitespace, so a stripping
    exec answers them correctly.
    """
    await CONTRACTS["output"](_scripted_cell(POSIX, lie="exec_strips", entry=RUN), [])
    for hooked in (False, True):
        with pytest.raises(AssertionError, match="scripted"):
            await CONTRACTS["output"](_scripted_cell(POSIX, "exec_strips", EXEC, hooked=hooked), [])


class _ScriptedConsoleHost(_ScriptedHost):
    """A scripted host on the ``console`` term that may claim, and may show, an unescaped 0xFF.

    *claims* sets ``console_options.escapes_iac`` False, the declaration the
    output contract reads; *drops_ff* answers each case as such a console
    carries it (:func:`~tests.conformance._output_cases.carried_unescaped`).
    """

    term = "console"

    def __init__(self, words: Vocabulary, *, claims: bool, drops_ff: bool) -> None:
        super().__init__(words, None)
        self.console_options = ConsoleOptions(escapes_iac=not claims)
        self._drops_ff = drops_ff

    def _case_for(self, command: str) -> "OutputCase | None":
        case = super()._case_for(command)
        if case is None or not self._drops_ff:
            return case
        return dataclasses.replace(case, writes=_output_cases.carried_unescaped(case.writes))


def _scripted_console_cell(*, claims: bool, drops_ff: bool, entry: str) -> ResolvedCell:
    """A unix ``console`` cell over :class:`_ScriptedConsoleHost`, reached by *entry*."""

    @contextlib.asynccontextmanager
    async def opener():
        yield _ScriptedConsoleHost(POSIX, claims=claims, drops_ff=drops_ff)

    return ResolvedCell(
        cell=Cell("scripted", "console", "shell"),
        kind="scripted",
        open_host=opener,
        remote_scratch=None,
        vocabulary=POSIX,
        entry=entry,
        family="unix",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", [RUN, EXEC])
async def test_a_console_declaring_unescaped_iac_runs_its_own_output_arm(entry) -> None:
    """The arm follows the host's declaration and asserts what the declaration says.

    Claiming and dropping the 0xFF passes; claiming it but returning the byte
    fails (the declaration went stale); not claiming it and dropping the byte
    fails (an undeclared loss). The observable names the declared arm.
    """
    notes: list[str] = []
    honest = _scripted_console_cell(claims=True, drops_ff=True, entry=entry)
    await CONTRACTS["output"](honest, notes)
    assert len(notes) == 1
    assert "as a console that does not escape 0xFF carries them" in notes[0]
    with pytest.raises(AssertionError, match="invalid-utf8"):
        await CONTRACTS["output"](
            _scripted_console_cell(claims=True, drops_ff=False, entry=entry), []
        )
    with pytest.raises(AssertionError, match="invalid-utf8"):
        await CONTRACTS["output"](
            _scripted_console_cell(claims=False, drops_ff=True, entry=entry), []
        )
    await _output_contract.test_the_output_comparison_sees_one_added_space(honest)


def test_the_output_control_runs_a_case_with_words_on_every_arm() -> None:
    """The control's case has output, and whitespace inside a line, on every arm.

    Chosen by that property, so the honest baseline cannot pass for a backend
    that returns nothing: the table's first row (``true``) writes nothing and
    is never the one chosen. The unescaped-0xFF arm's cases are the table's,
    carried as that console carries them.
    """
    console = SimpleNamespace(term="console", console_options=ConsoleOptions(escapes_iac=False))
    carried = _output_cases.arm_cases(POSIX, console)
    assert carried.arm is OutputArm.UNESCAPED_IAC
    arms = {
        "table": EXACT_OUTPUT_CASES,
        "unescaped-iac": carried.cases,
        **{element: words.output_cases for element, words in ZEPHYR_SHELLS.items()},
    }
    assert EXACT_OUTPUT_CASES[0].value == "", "the table's first row changed; re-read this"
    for name, cases in arms.items():
        chosen = _output_contract.control_case(cases)
        assert chosen.value != "", name
        assert any(len(line.split()) > 1 for line in chosen.value.splitlines()), name
    with pytest.raises(LookupError):
        _output_contract.control_case([EXACT_OUTPUT_CASES[0]])


def test_the_unescaped_iac_rule_is_the_measured_one() -> None:
    """The arm's expectation for the shipped row and the captured strings.

    Every case the reader makes deterministic is pinned against a replay in
    ``tests/unit/host/test_console_unescaped_iac.py``; here, the bytes no
    0xFF precedes pass intact, and the open-ended cases are refused.
    """
    carried = _output_cases.carried_unescaped
    assert carried(b"\xff\n") == b"\n"
    assert carried(b"SA\xffBE\n") == b"SABE\n"
    assert carried(b"SA\xff\xffBE\n") == b"SA\xffBE\n"
    assert carried(b"a\xfe\xfd\xfb\x00\rb") == b"a\xfe\xfd\xfb\x00\rb"
    with pytest.raises(ValueError, match="0xFA"):
        carried(b"\xff\xfa\x01")
    with pytest.raises(ValueError, match="last byte"):
        carried(b"\xff")


def test_the_bed_declares_unescaped_iac_on_exactly_its_measured_consoles() -> None:
    """Only bb1350's ttyS1 and the kmodcov guests' ttyS0 declare the 0xFF loss.

    bb1350's ttyS1 is where the loss was measured on the BusyBox bed. The twenty-eight
    kmodcov guests sit behind the same QEMU telnet listener and declare it from a
    measurement on a 2.6.32 and a 6.17 guest. The three ARM Zephyr guests sit behind
    the same kind of QEMU ``-serial telnet:`` bridge, but no measurement of 0xFF was
    made on them (no stock firmware command writes a chosen byte), so they declare
    nothing; neither does test2's ser2net console, which no measurement shows
    sending 0xFF unescaped.
    """
    declared = {
        host["element"]
        for host in flat_hosts(BED_TECH)
        if "console_options" in host
        and host_data_console(host["element"], BED_TECH).exact_output is UNESCAPED_IAC
    }
    kmodcov_guests = {
        host["element"] for host in flat_hosts(BED_TECH) if host["element"].startswith("kg")
    }
    assert len(kmodcov_guests) == 28
    assert declared == {"bb1350"} | kmodcov_guests


def test_no_vocabulary_has_an_empty_output_case_list() -> None:
    """An empty list would make the output contract pass by comparing nothing."""
    for vocab_name, words in VOCABULARIES.items():
        assert words.output_cases, f"{vocab_name} names no output case"
        assert isinstance(words.output_cases, list), f"{vocab_name}.output_cases is not a list"


def test_the_posix_output_cases_are_the_shipped_table() -> None:
    """By identity: the contract's arm and every route's unit tests read one table.

    And the arm each vocabulary names agrees with what it holds: only the
    vocabulary holding the shipped table claims it.
    """
    assert POSIX.output_cases is EXACT_OUTPUT_CASES
    for vocab_name, words in VOCABULARIES.items():
        claims_table = words.output_arm is OutputArm.SHIPPED_TABLE
        assert claims_table == (words.output_cases is EXACT_OUTPUT_CASES), vocab_name


def _result(value: str, retcode: int) -> CommandResult:
    status = Status.Success if retcode == 0 else Status.Failed
    return CommandResult(status=status, output=value, command="c", retcode=retcode)


def test_the_output_comparison_refuses_a_wrong_value_and_a_wrong_code_each_alone() -> None:
    """The unit twin of the output control: each half of ``(value, retcode)`` is compared.

    A ``mismatches`` that ignored ``value`` passes the wrong-value row; one
    that ignored ``retcode`` passes the wrong-code row. Each row differs from
    the case in exactly one half, so each such comparison is caught by one.
    """
    case = OutputCase(id="c", command="c", writes=b"a \n", retcode=3)
    assert _output_cases.mismatches([_result("a ", 3)], [case]) == []
    assert _output_cases.mismatches([_result("a", 3)], [case]) != []
    assert _output_cases.mismatches([_result("a ", 4)], [case]) != []
    assert _output_cases.mismatches([], [case]) != []


@pytest.mark.parametrize("element", sorted(ZEPHYR_SHELLS))
def test_each_zephyr_output_case_is_what_its_guest_sent(element) -> None:
    """Each Zephyr case is exactly what the guest's recording holds, and its exit status.

    Equality against the command's body CUT OUT OF ``raw`` -- between the
    frame's own markers, by the recordings' README model
    (:func:`tests._fixtures.shell_transcripts.zephyr_recorded_output`) -- not
    against the ``value`` otto returned, so the expectation is not otto's own
    answer read back. The per-release rows (``kernel version``, the unknown
    command) are hand-written, so this is what checks them against every
    guest of their release.
    """
    matching = [rec for rec in recordings().values() if rec["element"] == element]
    assert len(matching) == 1, f"{element} has {len(matching)} recordings"
    recording = matching[0]
    by_command = {entry["cmd"]: entry for entry in recording["commands"]}
    for case in ZEPHYR_SHELLS[element].output_cases:
        entry = by_command.get(case.command)
        assert entry is not None, f"{element} never recorded `{case.command}`"
        assert zephyr_recorded_output(recording, entry).text == case.text, (
            f"{element}: `{case.command}` did not send {case.writes!r}"
        )
        assert entry["retcode"] == case.retcode, element


def test_the_framing_check_refuses_a_colour_escape_and_keeps_a_cursor_move() -> None:
    """The shell's colourised prompt is a leak; the help formatter's cursor move is output.

    Driven with the bytes the recordings hold: the Zephyr telnet prompt, and a
    ``help`` continuation line. A check on every ``ESC [`` would refuse every
    Zephyr guest's honest ``help``; one on none would pass a leaked prompt.
    """
    assert framing_leak("a\n\x1b[1;32m~$ \x1b[m", "help") is not None
    assert framing_leak("a\n\x1b[1;31mx\x1b[m", "help") is not None
    assert framing_leak("  devmem : x\n\x1b[17CUsage:", "help") is None


def test_the_framing_check_refuses_every_escape_but_cursor_forward() -> None:
    """An erase, a private mode or a cursor-back is the session's, never the command's.

    The recordings hold no CSI in a command's output but the help formatter's
    cursor-forward; a line editor's redraw (``\\x1b[K``) or a cursor toggle
    (``\\x1b[?25l``) arriving in a value is a leak the colour-only check passed.
    """
    assert framing_leak("a\n\x1b[K", "help") is not None
    assert framing_leak("a\n\x1b[J", "help") is not None
    assert framing_leak("a\x1b[3Db", "help") is not None
    assert framing_leak("a\n\x1b[?25l", "help") is not None
    assert framing_leak("a\n\x1b[?2004h", "help") is not None


def test_the_framing_check_sees_an_echo_with_an_escape_inside_it() -> None:
    """The echo comparison runs on the line with its escapes removed.

    A cursor-forward inside the echoed line passes the escape check, so only
    the echo comparison can catch it -- and it must not be fooled by the escape.
    """
    leak = framing_leak("he\x1b[1Clp\na", "help")
    assert leak is not None
    assert "echoed" in leak, leak


def test_the_zephyr_help_case_carries_more_than_one_line() -> None:
    """``help`` is in every Zephyr guest's cases, and it is the multi-line evidence.

    Blank lines, leading spaces and the help formatter's cursor moves: the
    bytes the two single-line rows cannot show a frame mangling.
    """
    for element, words in ZEPHYR_SHELLS.items():
        help_case = next((case for case in words.output_cases if case.command == "help"), None)
        assert help_case is not None, element
        assert help_case.text.count("\n") > 20, element
        assert "\n\n" in help_case.text, f"{element}: no blank line in `help`"
        assert "\n  " in help_case.text, f"{element}: no leading spaces in `help`"
        assert re.search(r"\x1b\[\d+C", help_case.text), f"{element}: no cursor move in `help`"


def test_the_lie_matrix_drops_a_case_only_where_the_contract_does_not_apply() -> None:
    """Which (vocabulary, lie) pairs are NOT measured, recorded rather than implied.

    A pair vanishes from :data:`LIE_CASES` when every contract that would
    catch that lie is outside the vocabulary's applicable domain. That is
    correct -- a Zephyr shell has no command that outlives a budget, so the
    timeout contract is not asked of it -- but it is also exactly how a lie
    could stop being measured by accident. Recorded here so widening or
    narrowing a domain has to come past this line.
    """
    dropped = {
        (vocab_name, lie)
        for vocab_name in VOCABULARIES
        for lie in LIES
        if (vocab_name, lie) not in {(v, ell) for v, ell, _ in LIE_CASES}
    }
    assert dropped == {
        (zephyr, lie)
        for zephyr in ZEPHYR_SHELLS
        for lie in (
            "never_times_out",
            "wedges_the_session",
            "leaves_the_command_running",
            "ignores_the_user_named",
            "an_explicit_value_moves_the_default",
        )
    }, (
        f"the set of unmeasured (vocabulary, lie) pairs moved to {sorted(dropped)}; "
        f"every drop must be a contract outside that vocabulary's domain, not a "
        f"lie that quietly stopped being caught"
    )
    for vocab_name, lie in dropped:
        words = VOCABULARIES[vocab_name]
        if LIES[lie] == {"terminal default"}:
            # No command of the shell reads the mode, so a moved default shows nowhere.
            assert words.terminal_read_command is None, f"{vocab_name}/{lie}"
            continue
        if LIES[lie] == {"frame identity"}:
            # The identity contract asks a cell with another user, which a
            # vocabulary that cannot name the user has none of.
            assert words.whoami_command is None, f"{vocab_name}/{lie}"
            continue
        assert LIES[lie] == {"timeout"}, (
            f"{vocab_name}/{lie} is unmeasured, but it is not a timeout-only lie"
        )
        assert words.long_running_command is None


def test_every_vocabulary_in_the_module_is_guarded() -> None:
    """A vocabulary the module exports but these guards never drive is unmeasured.

    BY IDENTITY, NOT BY VALUE, and that is a measurement rather than a style
    choice. :class:`Vocabulary` is a frozen dataclass, so a second vocabulary
    whose fields happen to equal an existing one's compares EQUAL and
    de-duplicates inside a set -- measured: a fabricated third export copied
    from POSIX left this test green while nothing drove it. ``is`` is what
    distinguishes "the same dialect" from "a different object that currently
    agrees".
    """
    exported = [
        (name, value)
        for name, value in vars(_vocabulary_module).items()
        if isinstance(value, Vocabulary) and not name.startswith("_")
    ] + [
        (f"{name}[{key!r}]", one)
        for name, value in vars(_vocabulary_module).items()
        if isinstance(value, Mapping) and not name.startswith("_")
        for key, one in value.items()
        if isinstance(one, Vocabulary)
    ]
    driven = list(VOCABULARIES.values())
    unguarded = [name for name, value in exported if not any(value is one for one in driven)]
    assert not unguarded, (
        f"tests/conformance/_vocabulary.py exports {unguarded}, which "
        f"tests/unit/test_conformance_bed.py never drives; add each to VOCABULARIES "
        f"or a userland's dialect ships with nothing measuring it"
    )
    assert len(exported) == len(driven), (
        f"{len(driven)} vocabularies are driven here but the module exports "
        f"{len(exported)}: {[name for name, _ in exported]}"
    )


def test_a_vocabulary_carries_data_and_never_behaviour() -> None:
    """No callable, no predicate: the field types are the defence.

    A vocabulary that could carry a checker would let a userland supply its
    own assertion, which is the one thing this layer must not allow. Field
    TYPES rather than a naming convention, because a callable named
    ``expected_something`` would read as data.
    """
    allowed = (str, int, float, type(None))
    for vocab_name, words in VOCABULARIES.items():
        for field in dataclasses.fields(words):
            value = getattr(words, field.name)
            if field.name == "output_cases":
                # The one list field: frozen records of a command, its bytes and
                # its exit status, with no behaviour of their own.
                assert all(type(case) is OutputCase for case in value), vocab_name
                continue
            if field.name == "output_shapes":
                # A stated tuple of shape names: data, read by the frame contract.
                assert all(type(shape) is str for shape in value), vocab_name
                continue
            if field.name == "output_arm":
                # An enum member: a name for which evidence the cases are.
                assert type(value) is OutputArm, vocab_name
                continue
            assert isinstance(value, allowed), (
                f"{vocab_name}.{field.name} is a {type(value).__name__}; a vocabulary "
                f"carries stimuli and expected values, never behaviour"
            )
            assert not callable(value), (
                f"{vocab_name}.{field.name} is callable, so this userland could answer "
                f"a different question from every other one"
            )


def test_no_vocabulary_pins_ottos_never_ran_sentinel_as_a_failure_code() -> None:
    """``-1`` and ``0`` are both unusable as an expected failure code.

    ``retcode == -1`` is otto's reserved "the command never ran" value
    (``CommandResult.exit_code`` maps it to ssh's 255), and Zephyr's
    signed-errno convention makes it a genuinely reachable answer
    (``-EPERM``) -- so a stimulus that returned it would be reported as a
    connection failure and be indistinguishable from one. ``0`` would make
    the failing half of the exit-code contract assert success.

    NOT MEASURED, and deliberately not asserted as fact: whether any bed guest
    can actually be driven to ``-EPERM``. This pins the expectation.
    """
    for vocab_name, words in VOCABULARIES.items():
        for field_name in ("failing_code", "sequence_failing_code"):
            code = getattr(words, field_name)
            assert code not in (0, -1), (
                f"{vocab_name}.{field_name} is {code}: -1 is otto's 'never ran' sentinel "
                f"and 0 is a success, so neither can stand for a command that failed"
            )


def test_the_two_failing_commands_are_never_the_same_command() -> None:
    """The cross-wired-constant discriminator, in the half every vocabulary keeps.

    On a POSIX shell the two contracts' failing commands differ in their CODE
    as well (5 against 42). A Zephyr shell has exactly one failure code that
    is stable across this lab's LTS releases -- measured, ``kernel uptime
    extra arg`` answers ``-22`` on 3.7 and 4.4 and ``0`` on 2.7 -- so there
    the codes coincide and only the command NAMES differ. What survives is
    ``Results.first_failure.command``; this pins that it survives.
    """
    for vocab_name, words in VOCABULARIES.items():
        assert words.sequence_failing_command != words.failing_command, (
            f"{vocab_name} uses one command for both failing contracts, so a "
            f"cross-wired constant could make one pass on the other's evidence"
        )


def test_every_vocabulary_can_plant_ottos_sentinel_prefix_in_its_own_output() -> None:
    """The framing surface's positive control needs a stimulus that CARRIES the prefix.

    Without it the control could only assert that a clean reply is clean,
    which is the vacuous form of exactly the check it exists to make
    meaningful. Pinned per vocabulary because the two spellings work by
    completely different means -- ``printf`` on a POSIX shell, and on a Zephyr
    shell an UNKNOWN COMMAND whose name is the token, since that shell has no
    way to print an arbitrary string and answers ``<name>: command not
    found``.

    NOT MEASURED HERE, and it cannot be: that the host really echoes it back.
    That is what the control itself asserts, on every cell, which is why its
    first assertion is that the plant landed at all.
    """
    for vocab_name, words in VOCABULARIES.items():
        assert OTTO_SENTINEL_PREFIX in words.sentinel_plant_command, (
            f"{vocab_name}.sentinel_plant_command is {words.sentinel_plant_command!r}, which "
            f"cannot put {OTTO_SENTINEL_PREFIX!r} into any output"
        )


def test_every_vocabulary_can_delete_a_file_and_report_whether_it_did() -> None:
    """The controls' cleanup must be a MEASUREMENT, not a best-effort gesture.

    Two properties, and the second is the one measured on the bed. The
    template must take a path; and it must not be a spelling that succeeds
    whether or not the file was there -- ``rm -f`` answers 0 either way, so an
    assertion on it could never fail, while plain ``rm`` and ``fs rm`` both
    answer non-zero for an absent file. That makes the removal its own
    verification: success means there WAS a file and there is not one now.
    """
    for vocab_name, words in VOCABULARIES.items():
        assert "{path}" in words.remove_file_template, (
            f"{vocab_name}.remove_file_template is {words.remove_file_template!r} and "
            f"names no path to delete"
        )
        assert " -f" not in words.remove_file_template, (
            f"{vocab_name}.remove_file_template forces the removal, so it answers success "
            f"for a file that was never there and the controls' cleanup check becomes a "
            f"guard that cannot fail"
        )


def test_every_vocabulary_can_ask_whether_a_regular_file_sits_at_a_path() -> None:
    """The ``transfer-missing-dir`` instrument runs on EVERY cell of its domain, Zephyr included.

    So every vocabulary carries the read, and it takes a path. What it answers
    for a planted file is the surface's positive control's to prove, on the
    cell, not this guard's.
    """
    for vocab_name, words in VOCABULARIES.items():
        assert "{path}" in words.regular_file_at_template, (
            f"{vocab_name}.regular_file_at_template is {words.regular_file_at_template!r} "
            f"and names no path to read"
        )


def test_every_long_running_command_outruns_the_budget_by_an_order_of_magnitude() -> None:
    """The MARGIN is a discriminator, not padding.

    At a margin near 1 a backend that quietly ran the command to completion
    and reported success is indistinguishable from one that timed out, on a
    loaded box. The contract's budget lives in the contract; the duration
    lives in the vocabulary; this is the only place the two meet.
    """
    for vocab_name, words in VOCABULARIES.items():
        assert (words.long_running_command is None) == (words.long_running_seconds is None), (
            f"{vocab_name} names one half of its long-running stimulus and not the other"
        )
        if words.long_running_seconds is None:
            continue
        assert words.long_running_seconds >= _BUDGET_S * 10, (
            f"{vocab_name}'s `{words.long_running_command}` runs for "
            f"{words.long_running_seconds}s against a {_BUDGET_S}s budget; below a 10x "
            f"margin a completed command and a timed-out one are not distinguishable"
        )


def test_every_bed_cell_carries_the_vocabulary_its_own_userland_answers_in() -> None:
    """Derived from lab data over the whole space, not spot-checked.

    ``axes_for`` resolves the userland off the host otto BUILDS from
    ``lab.json``, so this also fails the day a guest's declared userland and
    its vocabulary stop agreeing -- which a table keyed by element could not
    do, because a missing entry would simply never be asked for.
    """
    for resolved in bed_space():
        element = resolved.cell.element
        expected = vocabulary_for(userland=axes_for(element, BED_TECH).userland, element=element)
        assert resolved.vocabulary is expected, (
            f"{cell_label(resolved)} carries a vocabulary its userland did not choose"
        )


def test_the_zephyr_guests_are_asked_in_the_zephyr_dialect_and_nobody_else_is() -> None:
    """The split, pinned against the real space rather than against the mapping.

    Both halves matter: a mapping that answered a Zephyr vocabulary for everything
    would satisfy the first assertion and fail the second.
    """
    zephyr = {
        rc.cell.element
        for rc in bed_space()
        if any(rc.vocabulary is one for one in ZEPHYR_SHELLS.values())
    }
    posix = {rc.cell.element for rc in bed_space() if rc.vocabulary is POSIX}
    busybox = {rc.cell.element for rc in bed_space() if rc.vocabulary is BUSYBOX}
    assert zephyr == {
        "zephyr27_fat",
        "zephyr37_fat",
        "zephyr37_lfs",
        "zephyr37_llext",
        "zephyr37_nofs",
        "zephyr44_lfs",
        "zephyr44_llext",
    }, f"the Zephyr dialect reached {sorted(zephyr)}"
    assert posix == {
        "test1",
        "test2",
        "test3",
        "test4",
    }, f"the POSIX dialect reached {sorted(posix)}"
    assert busybox == {
        "bb1161",
        "bb1211",
        "bb1281",
        "bb1310",
        "bb1350",
    }, f"the BusyBox dialect reached {sorted(busybox)}"
    assert not (zephyr & posix)
    assert not (busybox & (zephyr | posix))


def test_a_userland_with_no_vocabulary_raises_rather_than_defaulting_to_bash() -> None:
    """INJECTS the hostile condition: a userland layer nothing here has heard of.

    A fall-through to POSIX is the failure this raise exists to prevent -- a
    new userland would be asked bash's questions and would either go red for
    something that reads as a product bug or, worse, go green having measured
    the wrong dialect. Two shapes, because a prefix test and an equality test
    fail differently.
    """
    for userland in ("plan9-4", "gnu-but-not-really", "zephyr", "busybox"):
        with pytest.raises(ValueError, match="no conformance vocabulary"):
            vocabulary_for(userland=userland, element="zephyr37_fat")


def test_a_resolved_cell_cannot_be_built_without_naming_its_dialect() -> None:
    """REQUIRED, with no default, for the reason ``remote_scratch`` is.

    A default of POSIX would hand every cell a future venue resolves bash's
    spellings; a userland with none of them would go red for a reason that
    reads as a product bug rather than as a venue that never said what dialect
    it speaks.
    """
    with pytest.raises(TypeError, match="vocabulary"):
        ResolvedCell(
            cell=Cell("nowhere", "ssh", "scp"),
            kind="fabricated",
            open_host=lambda: None,
            remote_scratch=None,
        )


def test_the_timeout_contract_covers_every_cell_with_a_long_running_stimulus() -> None:
    """Which cells the timeout contract's domain includes and excludes, pinned.

    The exclusion is the seven ``bed-zephyr`` cells and nothing else. Both
    directions are asserted: a domain that answered False for everything would
    satisfy "no Zephyr cell is in it" while covering nothing at all, and one
    that answered True for everything would put the wedge shape back on a
    single-client console.
    """
    space = bed_space()
    inside = {cell_label(rc) for rc in space if _timeout_contract.applicable_cell(rc)}
    outside = {cell_label(rc) for rc in space if not _timeout_contract.applicable_cell(rc)}

    assert outside == {cell_label(rc) for rc in space if rc.kind == BED_ZEPHYR}, (
        f"the timeout contract's domain excludes {sorted(outside)}, which is not "
        f"exactly the single-client console cells"
    )
    assert len(outside) == 7, f"expected the 7 Zephyr cells outside the domain, got {len(outside)}"
    assert len(inside) == len(space) - 7
    assert all(rc.vocabulary.long_running_command is None for rc in space if rc.kind == BED_ZEPHYR)

    for resolved in hermetic_space():
        assert _timeout_contract.applicable_cell(resolved), (
            f"{cell_label(resolved)} is a POSIX shell with `sleep`; the timeout "
            f"contract must not have narrowed the hermetic venue"
        )


def test_the_cancel_contract_covers_every_cell_it_can_watch_from_a_second_connection() -> None:
    """Which cells the cancel contract's domain includes and excludes, pinned.

    Outside: the ``bed-zephyr`` cells (no command that blocks) and every
    ``console``-term cell (one client, so no second connection to watch the
    command from). Both directions, as for the timeout domain above, and no
    hermetic cell is narrowed.
    """
    space = bed_space()
    outside = {cell_label(rc) for rc in space if not _cancel_contract.applicable_cell(rc)}
    expected = {
        cell_label(rc) for rc in space if rc.kind == BED_ZEPHYR or rc.cell.term == "console"
    }
    assert outside == expected, (
        f"the cancel contract's domain excludes {sorted(outside)}, not exactly the Zephyr "
        f"and console cells {sorted(expected)}"
    )
    assert {cell_label(rc) for rc in space if rc.kind == BED_ZEPHYR} < outside
    assert len(outside) < len(space)

    for resolved in hermetic_space():
        assert _cancel_contract.applicable_cell(resolved), (
            f"{cell_label(resolved)} is a POSIX shell off a console; the cancel contract "
            f"must not have narrowed the hermetic venue"
        )


def test_the_dry_run_contract_covers_every_cell_with_a_mark_it_can_read_back() -> None:
    """Which cells the dry-run contract's domain includes and excludes, pinned.

    Outside: the ``bed-zephyr`` cells, whose vocabulary has no command that
    leaves a mark a later command reads back, and nothing else. Both
    directions, and no hermetic cell is narrowed.
    """
    space = bed_space()
    outside = {cell_label(rc) for rc in space if not _dry_run_contract.applicable_cell(rc)}
    expected = {cell_label(rc) for rc in space if rc.kind == BED_ZEPHYR}
    assert outside == expected, (
        f"the dry-run contract's domain excludes {sorted(outside)}, not exactly the Zephyr "
        f"cells {sorted(expected)}"
    )
    assert expected, "the bed space has no Zephyr cell, so the exclusion pins nothing"
    assert len(outside) < len(space)

    for resolved in hermetic_space():
        assert _dry_run_contract.applicable_cell(resolved), (
            f"{cell_label(resolved)} is a POSIX shell with `touch`; the dry-run contract "
            f"must not have narrowed the hermetic venue"
        )


def test_the_options_contract_has_a_second_user_on_every_hermetic_cell_and_reads_the_bed_s() -> (
    None
):
    """Which cells give the options contract its user arms, pinned both ways.

    Every hermetic cell names the stand-in's user, reached by ``su`` (no
    credential entry, no login of its own), marked as a stand-in and allowed
    sudo, so ``user=``, ``as_user()`` and sudo-as-them run on every one;
    a bed cell names the second user its lab entry reads, whose own login it
    is, and who may sudo exactly where ``BED_SUDO`` says so. The options
    contract declares no domain: every drawn cell runs it.
    """
    assert not hasattr(_options_contract, "applicable_cell")
    for resolved in hermetic_space():
        facts = (
            resolved.switch_user,
            resolved.switch_user_direct,
            resolved.switch_user_stand_in,
            resolved.switch_user_may_sudo,
        )
        assert facts == (STAND_IN_USER, False, True, True), f"{cell_label(resolved)}: {facts}"
    space = bed_space()
    assert any(resolved.switch_user is not None for resolved in space), (
        "no bed cell names a second user, so the bed runs no user= arm"
    )
    for resolved in space:
        facts = (
            resolved.switch_user_direct,
            resolved.switch_user_stand_in,
            resolved.switch_user_may_sudo,
        )
        other = resolved.switch_user
        may_sudo = other is not None and _bed.BED_SUDO[(resolved.cell.element, other)].may_sudo
        expected = (other is not None, False, may_sudo)
        assert facts == expected, f"{cell_label(resolved)}: {facts}"
    may = {resolved.cell.element for resolved in space if resolved.switch_user_may_sudo}
    assert may == {"test1", "test3"}, may


def _bed_unix_sudo_user_arms() -> "dict[tuple[str, str], _options.OptionArm | None]":
    """The sudo+user arm each bed unix base cell's facts build, by element and entry."""
    return {
        (resolved.cell.element, entry): _options.sudo_user_arm(
            dataclasses.replace(resolved, entry=entry), "id -un"
        )
        for resolved in bed_space()
        if resolved.kind == BED_UNIX and resolved.switch_user is not None
        for entry in (RUN, EXEC)
    }


def test_the_bed_s_sudo_user_arm_owes_what_the_second_user_s_sudo_does() -> None:
    """On every bed unix cell with a second user the arm runs, owing the identity
    contract's answer for that user: root behind otto's prompt line on ``run``,
    and on ``exec`` where sudo asks every time (test3); bare root on ``exec``
    where sudo keeps its timestamp (test1); sudo's refusal where the user may
    not sudo (test2, test4), raised on ``exec``."""
    prompted, bare = (
        _options.Answer(ROOT_LOGIN, sudo_prompted=True),
        _options.Answer(ROOT_LOGIN, sudo_prompted=False),
    )
    built = _bed_unix_sudo_user_arms()
    assert {element for element, _ in built} == {"test1", "test2", "test3", "test4"}, built
    for (element, entry), arm in built.items():
        assert arm is not None, f"{element}/{entry}: no sudo+user arm"
        assert arm.kwargs == {"sudo": True, "user": "test"}, arm.kwargs
        assert arm.elevates_as is not None
        assert arm.elevates_as.user == "test"
        if element in ("test2", "test4"):
            raises = PasswordRefusedError if entry == EXEC else None
            owed: "object" = _options.Denied("test", raises=raises)
        elif entry == RUN or element == "test3":
            owed = prompted
        else:
            owed = bare
        assert arm.expected == owed, f"{element}/{entry}: {arm.expected!r}"


def test_the_sudo_user_arm_and_the_identity_contract_owe_one_answer() -> None:
    """The options arm's owed answer is the identity contract's for the same user."""
    for base in bed_space():
        for entry in (RUN, EXEC):
            resolved = dataclasses.replace(base, entry=entry)
            target = _options.second_user_target(resolved)
            if resolved.kind != BED_UNIX or target is None:
                continue
            arm = _options.sudo_user_arm(resolved, "id -un")
            assert arm is not None
            owed = _identity_command_contract.sudo_user_owed(resolved, target)[1]
            if isinstance(owed, _options.Answer):
                owed = dataclasses.replace(owed, word=ROOT_LOGIN)
            assert arm.expected == owed, cell_label(resolved)


def test_the_hermetic_sudo_user_arm_owes_bare_root() -> None:
    """The stand-in's sudo never asks: every hermetic cell owes bare root, no reset."""
    for resolved in hermetic_space():
        arm = _options.sudo_user_arm(resolved, "id -un")
        assert arm is not None, cell_label(resolved)
        assert arm.expected == _options.Answer(ROOT_LOGIN, sudo_prompted=False), (
            f"{cell_label(resolved)}: {arm.expected!r}"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", [RUN, EXEC])
async def test_the_sudo_user_arm_resets_the_second_user_s_sudo_on_run_only(
    entry, monkeypatch
) -> None:
    """test1's shape: on ``run`` the arm first runs the reset as the second user, so a
    sudo that kept its timestamp prints the prompt line it owes; ``exec`` owes bare
    root and is left alone."""
    resolved = next(
        dataclasses.replace(r, entry=entry)
        for r in bed_space()
        if r.kind == BED_UNIX and r.cell.element == "test1" and r.switch_user is not None
    )
    arm = _options.sudo_user_arm(resolved, "id -un")
    assert arm is not None
    issued: "list[tuple[object, dict]]" = []

    class _ReachedError(Exception):
        """The arm reached its first plain command."""

    async def recorded(_host, _resolved, command, **kwargs):
        issued.append((command, kwargs))
        return CommandResult(command=str(command), output="", status=Status.Success, retcode=0)

    async def plain(*_args):
        raise _ReachedError

    monkeypatch.setattr(_options, "issue", recorded)
    monkeypatch.setattr(_options, "_plain_answer", plain)
    with pytest.raises(_ReachedError):
        await _options.run_arm(_ScriptedHost(POSIX, None), resolved, arm)
    reset = (resolved.vocabulary.forget_sudo_command, {"user": "test"})
    assert issued == ([reset] if entry == RUN else []), issued


# What each bed cell's login, proxied-login, second-user and password-sudo
# answers were before the unix guests declared their `mysql` proxy user,
# recorded per (element, term). A declared proxy user is a third cred with a
# `proxy`, so it must change none of them.
_ANSWERS_BEFORE_THE_PROXY_USER = {
    **{
        (element, term): ("vagrant", False, "test", True)
        for element, terms in (
            ("test1", ("ssh", "telnet")),
            ("test2", ("telnet", "ssh", "console")),
            ("test3", ("ssh", "telnet")),
            ("test4", ("ssh", "telnet")),
        )
        for term in terms
    },
    **{
        (element, "telnet"): ("root", False, None, False)
        for element in ("bb1161", "bb1211", "bb1281", "bb1310", "bb1350")
    },
    ("bb1350", "ssh"): ("root", False, None, False),
    ("bb1350", "console"): ("root", False, None, False),
    **dict.fromkeys(
        (
            ("zephyr37_fat", "telnet"),
            ("zephyr37_lfs", "telnet"),
            ("zephyr37_nofs", "console"),
            ("zephyr27_fat", "telnet"),
            ("zephyr44_lfs", "telnet"),
            ("zephyr37_llext", "console"),
            ("zephyr44_llext", "console"),
        ),
        (None, False, None, False),
    ),
}


def test_the_declared_proxy_user_changes_no_bed_cell_s_login_or_second_user() -> None:
    """Each bed cell answers the login questions exactly as it did before the declaration."""
    from tests._fixtures.labdata import host_data
    from tests.conformance._entry import login_on, password_sudo_on, proxied_on, switch_user_on

    answers = {}
    for resolved in bed_space():
        term = resolved.cell.term
        entry = dict(host_data(resolved.cell.element, BED_TECH))
        family = resolved.family
        answers[(resolved.cell.element, term)] = (
            login_on(entry, term, family=family),
            proxied_on(entry, term, family=family),
            switch_user_on(entry, term, family=family),
            password_sudo_on(entry, term, family=family),
        )
    assert answers == _ANSWERS_BEFORE_THE_PROXY_USER


def test_the_unix_guests_bed_cells_carry_the_declared_mysql_proxy_user() -> None:
    """test1, test2 and test3 offer `mysql` through `sudo-su-shell` from `vagrant` on every term.

    Every other bed cell offers no proxy user, and neither does a hermetic
    cell: the entry the hermetic venue resolves from declares none (the
    stand-in's cred is added by the opener, after resolution).
    """
    from tests.conformance._entry import ProxyUser

    mysql = (ProxyUser(login="mysql", proxy="sudo-su-shell", via="vagrant"),)
    space = bed_space()
    for resolved in space:
        expected = mysql if resolved.cell.element in ("test1", "test2", "test3") else ()
        assert resolved.proxy_users == expected, cell_label(resolved)
    assert any(resolved.proxy_users for resolved in space)
    for resolved in hermetic_space():
        assert resolved.proxy_users == (), cell_label(resolved)


def test_a_proxy_user_is_a_cred_for_the_term_with_a_proxy_that_is_not_the_login() -> None:
    """Scoped as the login is, `via` defaulting to the login, the login's own cred left out."""
    from tests.conformance._entry import ProxyUser, proxy_users_on

    entry = {
        "creds": [
            {"login": "admin", "password": "a", "proxy": "su"},
            {"login": "ops", "password": "o"},
            {"login": "db", "proxy": "sudo-su-shell", "via": "ops"},
            {"login": "app", "proxy": "su"},
            {"login": "web", "proxy": "su", "protocols": ["telnet"]},
        ]
    }
    assert proxy_users_on(entry, "ssh", family="unix") == (
        ProxyUser(login="db", proxy="sudo-su-shell", via="ops"),
        ProxyUser(login="app", proxy="su", via="admin"),
    )
    assert proxy_users_on(entry, "telnet", family="unix")[-1] == ProxyUser(
        login="web", proxy="su", via="admin"
    )
    assert proxy_users_on(entry, "ssh", family="local") == ()
    assert proxy_users_on(entry, "ssh", family="embedded") == ()


def test_a_user_the_server_refuses_is_a_name_alone_over_the_term() -> None:
    """No password, no proxy, not root and not the login; a scope that names another term, or
    a scoped cred that wins over the bare one, leaves the account out."""
    from tests.conformance._entry import server_refused_users_on

    entry = {
        "creds": [
            {"login": "admin", "password": "a"},
            {"login": "bare"},
            {"login": "root"},
            {"login": "db", "proxy": "su"},
            {"login": "scoped", "protocols": ["telnet"]},
            {"login": "both"},
            {"login": "both", "password": "b", "protocols": ["ssh"]},
        ]
    }
    assert server_refused_users_on(entry, "ssh", family="unix") == ("bare",)
    assert server_refused_users_on(entry, "telnet", family="unix") == ("bare", "scoped", "both")
    assert server_refused_users_on(entry, "ssh", family="local") == ()
    keyed = {"creds": [{"login": "admin"}, {"login": "admin", "password": "x"}]}
    assert server_refused_users_on(keyed, "ssh", family="unix") == (), "the login is no target"


def test_each_login_s_cred_is_resolved_once(monkeypatch) -> None:
    asked: "list[str]" = []
    honest = _entry_module.cred_of

    def counted(creds, login, protocol):
        asked.append(login)
        return honest(creds, login, protocol)

    monkeypatch.setattr(_entry_module, "cred_of", counted)
    scoped, last = {"login": "a", "protocols": ["ssh"]}, {"login": "b"}
    entry = {"creds": [{"login": "a"}, scoped, last, {"login": "a", "password": "x"}]}
    assert _entry_module._creds_on(entry, "ssh") == [scoped, last]
    assert asked == ["a", "b"]


@pytest.mark.parametrize(
    ("reader", "found"),
    [
        ("server_refused_users_on", ("bare",)),
        ("proxy_users_on", (ProxyUser(login="db", proxy="su", via="admin"),)),
        ("switch_user_on", "plain"),
        ("root_cred_on", False),
    ],
)
def test_a_reader_resolves_each_login_s_cred_once(monkeypatch, reader, found) -> None:
    """The login's own among them, listed first and again with a scope."""
    asked: "list[str]" = []
    honest = _entry_module.cred_of

    def counted(creds, login, protocol):
        asked.append(login)
        return honest(creds, login, protocol)

    monkeypatch.setattr(_entry_module, "cred_of", counted)
    names = ("admin", "bare", "db", "plain")
    more = ({"password": "a"}, {}, {"proxy": "su"}, {"password": "p"})
    creds = [{"login": name} | facts for name, facts in zip(names, more, strict=True)]
    creds.append({"login": "admin", "password": "s", "protocols": ["ssh"]})
    assert getattr(_entry_module, reader)({"creds": creds}, "ssh", family="unix") == found
    assert asked == list(names)


@pytest.mark.parametrize("name", ["both", "root"])
def test_an_account_is_what_its_winning_cred_over_the_term_says(name) -> None:
    """A scoped cred wins over an unscoped one, whichever is listed first, so an account is
    reached with a password, through a proxy, or refused by the server, and never two of them."""
    from tests.conformance._entry import (
        proxy_users_on,
        root_cred_on,
        server_refused_users_on,
        switch_user_on,
    )

    def read(*creds: "dict[str, object]") -> "tuple[bool, bool, bool]":
        entry = {"creds": [{"login": "admin", "password": "a"}, *creds]}
        by_password = (
            root_cred_on(entry, "ssh", family="unix")
            if name == "root"
            else switch_user_on(entry, "ssh", family="unix") == name
        )
        proxied = [one.login for one in proxy_users_on(entry, "ssh", family="unix")]
        refused = server_refused_users_on(entry, "ssh", family="unix")
        return by_password, proxied == [name], refused == (name,)

    password = {"login": name, "password": "b"}
    for scoped, owed in (
        ({}, (False, False, name != "root")),
        ({"proxy": "su"}, (False, True, False)),
    ):
        over_ssh = {"login": name, "protocols": ["ssh"], **scoped}
        assert read(password, over_ssh) == owed
        assert read(over_ssh, password) == owed
    password_over_ssh = {**password, "protocols": ["ssh"]}
    assert read({"login": name, "proxy": "su"}, password_over_ssh) == (True, False, False)


NEW_STIMULUS_FIELDS = [
    "run_state_set_command",
    "exec_state_set_command",
    "state_read_command",
    "terminal_change_command",
    "terminal_read_command",
    "terminal_baseline_answer",
    "exit_session_command",
    "distinct_answer_template",
    "signal_kill_command",
    "exec_signal_kill_command",
    "signal_exit_code",
    "signal_lookalike_command",
    "stdin_eof_command",
    "pid_long_running_template",
    "exec_pid_long_running_template",
    "witness_running_template",
    "witness_finished_template",
    "process_state_template",
    "witness_cleanup_template",
    "detached_long_running_command",
    "leave_mark_template",
    "mark_left_template",
    "prompting_command",
    "prompting_whoami_command",
    "prompt_text",
    "whoami_command",
    "session_pid_command",
    "typed_checksum_template",
    "regular_file_at_template",
]


def test_every_new_stimulus_field_is_a_scalar_or_none():
    for words in [POSIX, *ZEPHYR_SHELLS.values()]:
        for name in NEW_STIMULUS_FIELDS:
            assert isinstance(getattr(words, name), (str, int, type(None))), name


def test_the_signal_lookalike_reports_the_same_code_without_a_signal():
    assert POSIX.signal_exit_code == 128 + signal.SIGTERM
    assert "kill" not in POSIX.signal_lookalike_command
    assert str(POSIX.signal_exit_code) in POSIX.signal_lookalike_command


def test_run_and_exec_set_different_state_in_every_dimension():
    assert POSIX.run_state_set_command != POSIX.exec_state_set_command
    for word in ["cd ", "export ", "set -"]:
        assert word in POSIX.run_state_set_command
        assert word in POSIX.exec_state_set_command


def test_the_terminal_change_moves_away_from_the_handshake_baseline():
    assert "echo" in POSIX.terminal_change_command.split()
    assert "-icanon" in POSIX.terminal_change_command
    assert POSIX.terminal_baseline_answer == "noecho icanon"


def test_zephyr_declares_no_blocking_signal_stdin_state_terminal_or_mark_stimulus():
    for words in ZEPHYR_SHELLS.values():
        for name in [
            "pid_long_running_template",
            "exec_pid_long_running_template",
            "signal_kill_command",
            "exec_signal_kill_command",
            "stdin_eof_command",
            "run_state_set_command",
            "terminal_change_command",
            "witness_running_template",
            "witness_finished_template",
            "process_state_template",
            "witness_cleanup_template",
            "detached_long_running_command",
            "leave_mark_template",
            "mark_left_template",
            "prompting_command",
            "prompting_whoami_command",
            "prompt_text",
            "whoami_command",
            "session_pid_command",
            "typed_checksum_template",
        ]:
            assert getattr(words, name) is None, name
        assert "{token}" in words.distinct_answer_template


def test_the_session_pid_read_is_declared_exactly_where_the_cancel_stimulus_is():
    """The cancel contract reads both on every cell of its domain, which reads the template."""
    for words in [POSIX, *ZEPHYR_SHELLS.values()]:
        assert (words.session_pid_command is None) == (
            words.exec_pid_long_running_template is None
        ), words
    assert POSIX.session_pid_command == "echo $$"


def test_the_typed_checksum_reads_its_own_argument_through_one_placeholder():
    """One ``{arg}`` and ``md5sum``: the contract compares the MD5 of what it sent."""
    template = POSIX.typed_checksum_template
    assert template is not None
    assert template.count("{arg}") == 1
    assert template.split("|")[-1].split() == ["md5sum"]


def test_the_typed_input_arguments_hold_every_class_the_contract_names():
    """Punctuation, a TAB and multi-byte UTF-8 in the printable argument; BEL in the other."""
    import string

    from tests.conformance import test_input_contract as _input

    printable = _input.PRINTABLE_ARGUMENT
    assert set(string.punctuation) <= set(printable)
    assert "\t" in printable
    assert any(len(ch.encode("utf-8")) == 2 for ch in printable)
    assert any(len(ch.encode("utf-8")) == 3 for ch in printable)
    assert not any(ord(ch) < 0x20 and ch != "\t" for ch in printable)
    assert "\x07" in _input.BEL_ARGUMENT


# --- the netcat rung contract's table and cells (hostless) ---------------------


def test_build_bed_host_merges_an_nc_options_override_and_none_changes_nothing():
    """An ``nc_options`` override reaches the host; omitting it builds the lab's entry."""
    cell = Cell("test2", "ssh", "nc")
    plain = build_bed_host(cell)
    pinned = build_bed_host(
        cell, options={"nc_options": {"port_strategy": "proc", "listener_check": "netstat"}}
    )
    same = build_bed_host(cell, options=None)
    assert (pinned.nc_options.port_strategy, pinned.nc_options.listener_check) == (
        "proc",
        "netstat",
    )
    assert plain.nc_options.port_strategy != "proc"
    assert same.nc_options == plain.nc_options


def test_the_netcat_cells_are_every_port_rung_per_host_and_listener_rung_per_implementation():
    """Every port rung per host, every listener rung per implementation (absent tools included)."""
    from otto.host.transfer.nc_scripts import LISTENER_LADDER, PORT_LADDER
    from tests.conformance._nc_rungs import (
        BED_NETCAT,
        NC_HOST_CELLS,
        NC_IMPLEMENTATION_CELLS,
        NC_LISTENER_CELLS,
        NC_PORT_CELLS,
        nc_listener_id,
        nc_port_id,
    )

    assert list(BED_NETCAT) == NC_HOST_CELLS
    assert len(NC_HOST_CELLS) == 10
    assert [(e, r.name) for e in BED_NETCAT for r in PORT_LADDER] == NC_PORT_CELLS
    assert len(set(NC_PORT_CELLS)) == 10 * len(PORT_LADDER)
    implementations = [
        (e, i.exec_name) for e, row in BED_NETCAT.items() for i in row.implementations
    ]
    assert implementations == NC_IMPLEMENTATION_CELLS
    assert len(set(NC_IMPLEMENTATION_CELLS)) == 12
    assert [
        (e, x, r.name) for e, x in implementations for r in LISTENER_LADDER
    ] == NC_LISTENER_CELLS
    assert len(set(NC_LISTENER_CELLS)) == 12 * len(LISTENER_LADDER)
    assert nc_port_id(("bb1161", "proc")) == "bb1161:proc"
    assert nc_listener_id(("ubu2404", "ncat", "ss")) == "ubu2404:ncat:ss"


def test_the_netcat_table_names_exactly_the_netcat_hosts_of_the_bed_and_the_netcat_only_ones():
    """The bed topology's nc hosts plus NETCAT_ONLY_ELEMENTS; rows hold only rungs, in order."""
    from otto.host.transfer.nc_scripts import LISTENER_LADDER, PORT_LADDER
    from tests._fixtures.netcat_names import NETCAT_EXEC_NAMES
    from tests.conformance._bed import NETCAT_ONLY_ELEMENTS
    from tests.conformance._nc_rungs import BED_NETCAT, TOOL_ABSENT, working_checks

    with_nc = {b.cell.element for b in _bed.bed_topology() if b.cell.transfer == "nc"}
    assert len(with_nc) == 9
    assert set(BED_NETCAT) == with_nc | set(NETCAT_ONLY_ELEMENTS)
    port_order = [r.name for r in PORT_LADDER]
    listener_rungs = {r.name for r in LISTENER_LADDER}
    for element, row in BED_NETCAT.items():
        assert row.port, f"{element}: no port rung listed, so no companion can be pinned"
        assert list(row.port) == [r for r in port_order if r in row.port], element
        assert row.implementations, element
        absent = None
        for impl in row.implementations:
            assert impl.exec_name in NETCAT_EXEC_NAMES, (element, impl.exec_name)
            assert set(impl.listener) == listener_rungs, (element, impl.exec_name)
            assert working_checks(impl), f"{element}:{impl.exec_name}: no listener check works"
            tools = {r for r, c in impl.listener.items() if c.state == TOOL_ABSENT}
            # A tool is the host's: every implementation agrees on which are absent.
            assert absent in (None, tools), element
            absent = tools
        names = [impl.exec_name for impl in row.implementations]
        assert len(names) == len(set(names)), element


def test_every_netcat_row_records_the_route_its_lab_entry_takes():
    """``tunnelled`` exactly where the lab entry declares a hop."""
    from tests._fixtures.labdata import host_data
    from tests.conformance._nc_rungs import BED_NETCAT

    for element, row in BED_NETCAT.items():
        hopped = host_data(element, BED_TECH).get("hop") is not None
        assert row.route == ("tunnelled" if hopped else "direct"), element


def test_the_ubuntu_guest_has_three_implementations_through_a_tunnel():
    """Three implementations by their own names; only bb1161 answers 1 for a missing program."""
    from tests.conformance._nc_rungs import BED_NETCAT

    row = BED_NETCAT["ubu2404"]
    assert [i.exec_name for i in row.implementations] == ["nc.openbsd", "nc.traditional", "ncat"]
    assert row.route == "tunnelled"
    assert {e for e, r in BED_NETCAT.items() if r.missing_binary_status != 127} == {"bb1161"}
    assert BED_NETCAT["bb1161"].missing_binary_status == 1


def test_a_does_not_work_row_carries_its_reason_opening_and_issue():
    """Every ``does-not-work`` check in the table explains itself; the rule is pinned too."""
    from tests.conformance._nc_rungs import BED_NETCAT, DOES_NOT_WORK, ListenerCheck

    def explained(check: ListenerCheck) -> bool:
        return bool(check.reason and check.opens_with and check.issue.startswith("#"))

    for element, row in BED_NETCAT.items():
        for impl in row.implementations:
            for rung, check in impl.listener.items():
                if check.state == DOES_NOT_WORK:
                    assert explained(check), (element, impl.exec_name, rung)
    assert not explained(ListenerCheck(state=DOES_NOT_WORK, reason="x", opens_with="y"))
    assert explained(ListenerCheck(state=DOES_NOT_WORK, reason="x", opens_with="y", issue="#1"))


def test_the_bed_topology_is_unchanged_by_the_netcat_only_hosts():
    """Still 55 cells, none of them a netcat-only host; ``chaos`` is still not crossed."""
    from tests.conformance._bed import NETCAT_ONLY_ELEMENTS

    cells = _bed.bed_topology()
    assert len(cells) == 55
    assert not {b.cell.element for b in cells} & set(NETCAT_ONLY_ELEMENTS)
    assert "chaos" in LABS_NOT_CROSSED


def test_the_netcat_only_cell_is_an_ssh_nc_cell_built_through_the_bed_opener():
    """``ubu2404``'s cell is ssh/nc, builds hopped through test4, and keeps scp the default."""
    bed_cell = _bed.netcat_bed_cell("ubu2404")
    assert bed_cell.cell == Cell("ubu2404", "ssh", "nc")
    assert bed_cell.kind == BED_UNIX
    host = build_bed_host(bed_cell.cell, options={"nc_options": {"exec_name": "ncat"}})
    assert (host.term, host.transfer, host.hop) == ("ssh", "nc", "test4")
    assert host.nc_options.exec_name == "ncat"
    assert host.valid_transfers[0] == "scp"
    with pytest.raises(ValueError, match="bed_topology"):
        _bed.netcat_bed_cell("test1")


def test_the_shared_cpu_lock_selector_picks_busybox_test4_guests_or_none():
    """BusyBox by kind; a guest hopping through test4 that is not a console guest; else none."""
    from tests.conformance._console_safety import (
        BUSYBOX_FAMILY_LOCK,
        TEST4_GUESTS_LOCK,
        shared_cpu_lock,
    )

    assert shared_cpu_lock(BED_BUSYBOX, "bb1281") is BUSYBOX_FAMILY_LOCK
    assert bed_kind("ubu2404") == BED_UNIX
    assert shared_cpu_lock(bed_kind("ubu2404"), "ubu2404") is TEST4_GUESTS_LOCK
    assert shared_cpu_lock(BED_UNIX, "test1") is None
    assert shared_cpu_lock(BED_UNIX, "test4") is None
    assert shared_cpu_lock(BED_ZEPHYR, "zephyr37_fat") is None
    for bed_cell in _bed.bed_topology():
        lock = shared_cpu_lock(bed_cell.kind, bed_cell.cell.element)
        expect = BUSYBOX_FAMILY_LOCK if bed_cell.kind == BED_BUSYBOX else None
        assert lock is expect, bed_cell.cell
    assert BUSYBOX_FAMILY_LOCK.resource_name != TEST4_GUESTS_LOCK.resource_name


def _nc_contract_items() -> "list[tuple[str, dict[str, object]]]":
    """``(test name, callspec params)`` for every parametrized item of the netcat contract.

    Read off the module's own ``parametrize`` marks, so a new cell, or a cell
    parameter the conftest does not read, is in the list without anyone
    adding it here.
    """
    import tests.conformance.test_nc_rung_contract as nc_contract

    items = []
    for name, fn in vars(nc_contract).items():
        if not name.startswith("test_"):
            continue
        for mark in getattr(fn, "pytestmark", []):
            if mark.name != "parametrize":
                continue
            argname, values = mark.args
            items.extend((name, {argname: value}) for value in values)
    return items


class _NcItem:
    """What ``_shared_cpu_lock_of`` reads of a netcat contract item."""

    def __init__(self, params: "dict[str, object]") -> None:
        self.path = Path("tests/conformance/test_nc_rung_contract.py")
        self.callspec = types.SimpleNamespace(params=params)


def test_every_netcat_contract_item_takes_the_lock_the_selector_names():
    """The conftest's fixture, not the test body, holds each netcat cell's shared-CPU lock.

    Every parametrized item of the module resolves, through the conftest's
    one resolution, to the lock :func:`shared_cpu_lock` names for its host,
    and the lock-taking hosts (the BusyBox guests, the test4 guest) are among
    them. A pure-function control has no cell parameter and takes none.
    """
    from tests.conformance._bed import nc_bed_cell
    from tests.conformance._console_safety import (
        BUSYBOX_FAMILY_LOCK,
        TEST4_GUESTS_LOCK,
        shared_cpu_lock,
    )
    from tests.conformance._nc_rungs import nc_cell_element

    taken = set()
    items = _nc_contract_items()
    assert items, "the netcat contract has no parametrized item: this read has rotted"
    for name, params in items:
        element = nc_cell_element(params)
        assert element is not None, f"{name}{params}: a cell parameter the conftest cannot read"
        lock = _conformance_conftest._shared_cpu_lock_of(_NcItem(params))
        assert lock is shared_cpu_lock(nc_bed_cell(element).kind, element), (name, params)
        taken.add(lock)
    assert {BUSYBOX_FAMILY_LOCK, TEST4_GUESTS_LOCK, None} <= taken
    assert _conformance_conftest._shared_cpu_lock_of(_NcItem({})) is None
    other = _NcItem({"element": "bb1161"})
    other.path = Path("tests/conformance/test_exec_contract.py")
    assert _conformance_conftest._shared_cpu_lock_of(other) is None


def test_the_netcat_contract_takes_no_lock_in_its_body():
    """No test body of the netcat contract waits for a lock: that wait would be timed."""
    import inspect

    import tests.conformance.test_nc_rung_contract as nc_contract

    assert "serialized_shared_cpu" not in inspect.getsource(nc_contract)


def test_the_console_fixture_takes_the_shared_cpu_lock_first():
    """The console fixture depends on the shared-CPU one, so a cell taking both takes it first."""
    import inspect

    params = inspect.signature(_conformance_conftest._single_client_console.__wrapped__).parameters
    assert "_shared_cpu_family" in params


def test_no_nc_rung_cell_is_a_support_matrix_contract():
    """The rung contract is not folded into the support matrix."""
    assert not [n for n in discover_contracts() if "nc_rung" in n]


@pytest.mark.parametrize(
    ("ran", "status", "msg"),
    [
        (["ss"], Status.Success, ""),
        (
            ["ss"],
            Status.Error,
            (
                "nc put to /tmp/f: remote readiness: not ready within 10s (nc listener on bb1350"
                " port 9001; listener check 'ss', set nc_options.listener_check to pin another)"
            ),
        ),
        (
            [],
            Status.Error,
            (
                "The netcat listener check's 'ss' rung failed on bb1350: the tool is missing."
                " Set nc_options.listener_check to pin another."
            ),
        ),
    ],
    ids=["passing-result", "readiness-timeout", "rung-never-ran"],
)
def test_control_an_unlisted_rung_cell_rejects_what_is_not_its_tool_failure(ran, status, msg):
    """A pass, a readiness timeout naming the rung and the option, or a rung that never ran."""
    from tests.conformance._nc_rungs import LISTENER, assert_failed_as_the_pin

    with pytest.raises(AssertionError):
        assert_failed_as_the_pin(
            Result(status=status, msg=msg), ran, "control", LISTENER, "ss", "put"
        )


def test_control_an_unlisted_rung_cell_accepts_its_tool_failure():
    from tests.conformance._nc_rungs import LISTENER, PORT, assert_failed_as_the_pin

    tool = (
        "The netcat listener check's 'ss' rung failed on bb1350: the tool is missing."
        " Set nc_options.listener_check to pin another."
    )
    assert_failed_as_the_pin(
        Result(status=Status.Error, msg=tool), ["ss"], "control", LISTENER, "ss", "put"
    )
    port = (
        "The netcat port finder's pinned 'python' rung failed on bb1350: python3 printed"
        " nothing (exit status 127). Set nc_options.port_strategy to pin another, or to auto."
    )
    assert_failed_as_the_pin(
        Result(status=Status.Error, msg=port), ["python"], "control", PORT, "python", "put"
    )


class _ScriptedConsoleShell:
    """A unix console's one shell, modelled: ``run`` changes it, an ``exec`` reads it.

    Answers only the state and terminal words of :data:`POSIX` and the state
    contract's long exec, and raises on anything else. An ``exec`` runs in a
    subshell of the one shell, so what it sets is gone after it and what ``run``
    set is what it reads. *lie* ``"exec_resets_options"`` reads every option
    off inside an ``exec``: a frame that starts its command in a fresh shell.
    """

    term = "console"

    def __init__(self, lie: "str | None") -> None:
        self._lie = lie
        self._state = {"cwd": "/root", "run": "unset", "opts": ""}

    def _read(self, *, in_exec: bool) -> str:
        s = self._state
        opts = "" if in_exec and self._lie == "exec_resets_options" else s["opts"]
        return f"{s['cwd']}|{s['run']}|unset|unset|{opts}|root"

    def _answer(self, command: str, *, in_exec: bool) -> CommandResult:
        words = POSIX
        if command == words.state_read_command:
            value = self._read(in_exec=in_exec)
        elif command == words.run_state_set_command and not in_exec:
            self._state = {"cwd": "/dev", "run": "run", "opts": self._state["opts"] + "f"}
            value = ""
        elif in_exec and command in (words.exec_state_set_command, words.exit_session_command):
            value = ""
        elif command == words.terminal_read_command:
            value = words.terminal_baseline_answer
        elif command == words.terminal_change_command:
            value = ""
        elif command == _state_contract._LONG_EXEC:
            value = "otto-cf-long"
        else:
            raise AssertionError(f"the state contract issued {command!r}, which this shell lacks")
        return CommandResult(
            status=Status.Success,
            output=value,
            command=command,
            retcode=0,
        )

    async def run(self, command, timeout=None) -> Results:
        return Results.collect(items=[self._answer(command, in_exec=False)])

    async def exec(self, command, timeout=None, **_kw) -> CommandResult:
        return self._answer(command, in_exec=True)


def _scripted_state_console_cell(lie: "str | None") -> ResolvedCell:
    @contextlib.asynccontextmanager
    async def opener():
        yield _ScriptedConsoleShell(lie)

    return ResolvedCell(
        cell=Cell("scripted", "console", "shell"),
        kind="scripted",
        open_host=opener,
        remote_scratch=None,
        vocabulary=POSIX,
        entry=EXEC,
        family="unix",
    )


@pytest.mark.asyncio
async def test_the_console_state_arm_passes_run_s_options_and_catches_their_loss() -> None:
    """A console ``exec`` that sees ``run``'s options passes; one that resets them fails."""
    notes: list[str] = []
    await _state_contract.test_an_exec_starts_from_its_own_state_and_leaves_none(
        _scripted_state_console_cell(None), notes.append
    )
    assert len(notes) == 1
    assert "on run's shell, whose directory and variables exec sees" in notes[0]
    with pytest.raises(AssertionError, match="opts"):
        await _state_contract.test_an_exec_starts_from_its_own_state_and_leaves_none(
            _scripted_state_console_cell("exec_resets_options"), notes.append
        )
    assert len(notes) == 1


# --------------------------------------------------------------------------
# The proxied-login leg (tests/conformance/_entry.py, `leg_cell`)
# --------------------------------------------------------------------------

_FRAME_OUTPUT_CONTRACT = (
    "tests/conformance/test_frame_contract.py::test_output_of_every_shape_keeps_the_frame_hidden"
)

#: Each bed element's proxied-leg facts: ``(password_sudo, switch_user,
#: switch_user_may_sudo, login_sudo)``, from `sudo` in scripts/bed/hosts.json
#: (`BED_SUDO`): test1 asks and keeps sudo's timestamp, test3 asks every time,
#: test2 and test4 ask and then refuse.
_BED_LEG_FACTS = {
    "test1": (True, "vagrant", True, SudoFact(True, True, keeps_timestamp=True)),
    "test2": (False, "vagrant", True, SudoFact(True, False, keeps_timestamp=True)),
    "test3": (True, "vagrant", True, SudoFact(True, True, keeps_timestamp=False)),
    "test4": (False, "vagrant", True, SudoFact(True, False, keeps_timestamp=True)),
}

#: The users each leg reaches only through a proxy: the unix guests' declared `mysql`.
_BED_LEG_PROXY_USERS = {
    element: (ProxyUser(login="mysql", proxy="sudo-su-shell", via="vagrant"),)
    for element in ("test1", "test2", "test3")
} | {"test4": ()}


def test_leg_entry_logs_in_through_via_and_becomes_the_login() -> None:
    """The login's cred first with ``su`` and ``via``, the via's own cred second, the rest after."""
    from tests.conformance._entry import leg_entry

    entry = {
        "name": "h",
        "creds": [
            {"login": "vagrant", "password": "v"},
            {"login": "test", "password": "t"},
            {"login": "mysql", "proxy": "sudo-su-shell", "via": "vagrant"},
        ],
    }
    before = repr(entry)
    proxied = leg_entry(entry, path=("vagrant", "test"), term="ssh")
    assert proxied["creds"] == [
        {"login": "test", "password": "t", "proxy": "su", "via": "vagrant"},
        {"login": "vagrant", "password": "v"},
        {"login": "mysql", "proxy": "sudo-su-shell", "via": "vagrant"},
    ]
    assert repr(entry) == before, "leg_entry changed the entry it was given"
    proxied["creds"][1]["password"] = "changed"
    assert entry["creds"][0]["password"] == "v", "leg_entry shares a cred with its input"


def test_leg_entry_walks_a_declared_middle_account_to_the_login() -> None:
    """A two-hop path: the login's cred with ``su`` via the middle account, the middle's cred as
    declared, then the first account's own, then the rest."""
    from tests.conformance._entry import leg_entry

    entry = {
        "creds": [
            {"login": "vagrant", "password": "v"},
            {"login": "test", "password": "t"},
            {"login": "mysql", "proxy": "sudo-su-shell", "via": "vagrant"},
            {"login": "other", "password": "o"},
        ]
    }
    chained = leg_entry(entry, path=("vagrant", "mysql", "test"), term="ssh")
    assert chained["creds"] == [
        {"login": "test", "password": "t", "proxy": "su", "via": "mysql"},
        {"login": "mysql", "proxy": "sudo-su-shell", "via": "vagrant"},
        {"login": "vagrant", "password": "v"},
        {"login": "other", "password": "o"},
    ]
    undeclared = {**entry, "creds": [*entry["creds"][:2], {"login": "mysql", "password": "m"}]}
    with pytest.raises(ValueError, match="cannot reach"):
        leg_entry(undeclared, path=("vagrant", "mysql", "test"), term="ssh")


@pytest.mark.parametrize(("login", "via"), [("nobody", "vagrant"), ("test", "mysql")])
def test_leg_entry_refuses_a_login_or_a_direct_via_the_entry_lacks(login, via) -> None:
    """A login the entry does not hold, or a via whose only cred is itself proxied, raises."""
    from tests.conformance._entry import leg_entry

    entry = {
        "creds": [
            {"login": "vagrant", "password": "v"},
            {"login": "test", "password": "t"},
            {"login": "mysql", "proxy": "sudo-su-shell", "via": "vagrant"},
        ]
    }
    with pytest.raises(ValueError, match="cannot reach"):
        leg_entry(entry, path=(via, login), term="ssh")


def _bed_legs() -> "list[tuple[ResolvedCell, ResolvedCell]]":
    """Every ``(base, leg)`` of the bed space reached by ``run``."""
    from tests.conformance._entry import proxied_leg, with_entry

    pairs = []
    for base in bed_space():
        leg = proxied_leg(with_entry(base, RUN))
        if leg is not None:
            pairs.append((base, leg))
    return pairs


def _bed_leg_misses() -> "list[tuple[str, str, bool]]":
    """Every ``(cell, leg, owed)`` of the bed space where a leg's presence differs from what is
    owed for that ``(element, term, transfer)``: each leg judged on its own, none conditioned
    on another's presence, so losing both path legs of one cell is two misses."""
    from tests.conformance._entry import ALL_LEGS, CHAINED, OWN_CREDENTIAL, leg_of, with_entry
    from tests.conformance._transfer import signs_in_for_itself

    misses = []
    for base in bed_space():
        cell = base.cell
        takes = base.family == "unix" and cell.term in ("ssh", "telnet")
        path = takes and cell.element in _BED_LEG_FACTS
        owed = dict.fromkeys(ALL_LEGS, path) | {
            CHAINED: path and bool(_BED_LEG_PROXY_USERS.get(cell.element)),
            OWN_CREDENTIAL: takes
            and signs_in_for_itself(cell.transfer)
            and base.switch_user is not None,
        }
        for name in ALL_LEGS:
            present = leg_of(with_entry(base, RUN), name) is not None
            if present != owed[name]:
                misses.append((cell_label(base), name, owed[name]))
    return misses


def test_each_bed_leg_is_owed_per_cell_independently_of_the_others(monkeypatch) -> None:
    """The guard on which legs exist judges each leg on its own: a bed space that loses both
    path legs of one ftp cell is two misses, not one skipped."""
    from tests.conformance._entry import CHAINED, PROXIED, leg_of, with_entry

    assert _bed_leg_misses() == []
    cells = bed_space()
    victim = next(
        b
        for b in cells
        if b.cell.transfer == "ftp" and leg_of(with_entry(b, RUN), CHAINED) is not None
    )
    stripped = [
        dataclasses.replace(b, proxied=None, chained=None) if b is victim else b for b in cells
    ]
    monkeypatch.setattr(sys.modules[__name__], "bed_space", lambda: stripped)
    assert sorted(_bed_leg_misses()) == sorted(
        (cell_label(victim), name, True) for name in (PROXIED, CHAINED)
    )


def test_the_bed_proxied_legs_are_the_unix_guests_over_ssh_and_telnet() -> None:
    """Which bed cells have a leg: the unix guests with a `BED_SUDO` row, never a console.

    test2's console has the same second user and no leg (`_bed.py`'s
    `BED_SUDO` comment says why); no BusyBox or Zephyr guest has a second user.
    """
    with_leg = {(base.cell.element, base.cell.term) for base, _leg in _bed_legs()}
    assert with_leg == {(element, term) for element in _BED_LEG_FACTS for term in ("ssh", "telnet")}
    assert _bed_leg_misses() == [], "a leg is missing or unowed on some bed cell"
    assert any(
        base.cell.element == "test2" and base.cell.term == "console" for base in bed_space()
    ), "test2 has no console cell, so its exclusion from the leg is vacuous"


def test_the_bed_proxied_legs_read_their_facts_off_the_transformed_entry() -> None:
    """Login ``test`` through ``vagrant``: proxied, second user ``vagrant``, mysql still reachable.

    The sudo facts are `BED_SUDO`'s, per element, the login's own carried on
    the leg; the leg names its login, which its second user never is; the leg
    is never hooked and has no hooked opener.
    """
    from tests.conformance._entry import leg_entry, login_on

    for base, leg in _bed_legs():
        label = cell_label(leg)
        entry = leg_entry(
            host_data(base.cell.element, BED_TECH), path=("vagrant", "test"), term=base.cell.term
        )
        login = login_on(entry, base.cell.term, family=leg.family)
        assert login == "test", label
        assert leg.login == login, label
        assert leg.switch_user != login, label
        facts = (leg.password_sudo, leg.switch_user, leg.switch_user_may_sudo, leg.login_sudo)
        assert facts == _BED_LEG_FACTS[base.cell.element], f"{label}: {facts}"
        assert leg.proxied_login, label
        assert leg.switch_user_direct, label
        assert not leg.switch_user_stand_in, label
        assert not leg.login_stand_in, label
        assert leg.proxy_users == _BED_LEG_PROXY_USERS[base.cell.element], label
        assert (leg.hooked, leg.open_shell_host, leg.proxied) == (False, None, None), label
        # Files are placed as root through the base login, which may sudo
        # where the leg's own login may not; a base cell uses itself.
        assert leg.open_setup_host is base.open_host, label
        assert leg.setup_login == base.login, label
        assert base.open_setup_host is None, label
        assert base.setup_login is None, label
        assert (leg.cell, leg.kind, leg.family, leg.entry) == (
            base.cell,
            base.kind,
            base.family,
            RUN,
        ), label
        cell = base.cell
        assert label == f"bed-unix+proxied[{cell.element}:{cell.term}:{cell.transfer}:run]"


def test_the_bed_chained_legs_walk_the_declared_proxy_user_to_the_proxied_login() -> None:
    """The chained leg: where the entry declares ``mysql`` reachable from ``vagrant``, login
    ``test`` through ``vagrant`` then ``mysql``, built by the proxied leg's builder, its
    facts read off its own transformed entry; nowhere else."""
    from tests.conformance._entry import (
        CHAINED,
        leg_entry,
        leg_of,
        login_on,
        proxied_leg,
        with_entry,
    )

    chained = 0
    for base in bed_space():
        leg = leg_of(with_entry(base, RUN), CHAINED)
        proxied = proxied_leg(with_entry(base, RUN))
        element = base.cell.element
        if leg is None:
            continue
        assert proxied is not None, cell_label(base)
        chained += 1
        label = cell_label(leg)
        path = ("vagrant", "mysql", "test")
        entry = leg_entry(host_data(element, BED_TECH), path=path, term=base.cell.term)
        assert login_on(entry, base.cell.term, family=leg.family) == leg.login == "test", label
        assert leg.hops == ("vagrant", "mysql"), label
        assert proxied.hops == ("vagrant",), label
        assert (leg.leg, leg.proxied_login, leg.switch_user) == (CHAINED, True, "vagrant"), label
        assert leg.login_sudo == proxied.login_sudo, label
        assert leg.proxy_users == _BED_LEG_PROXY_USERS[element], label
        assert (leg.open_setup_host, leg.setup_login) == (base.open_host, base.login), label
        assert (leg.hooked, leg.proxied, leg.chained) == (False, None, None), label
        cell = base.cell
        assert label == f"bed-unix+chained[{element}:{cell.term}:{cell.transfer}:run]"
    assert chained, "no bed cell has a chained leg"


def test_own_credential_entry_scopes_the_second_user_to_the_transfer_first() -> None:
    """The second user's cred, scoped to the transfer, ahead of every cred as declared: the
    transfer's pick is that user, the term's is still the login."""
    from otto.host.login_proxy import default_login
    from tests.conformance._entry import entry_creds, login_on, own_credential_entry

    entry = {
        "creds": [
            {"login": "vagrant", "password": "v"},
            {"login": "test", "password": "t"},
            {"login": "mysql", "proxy": "sudo-su-shell", "via": "vagrant"},
        ]
    }
    before = repr(entry)
    scoped = own_credential_entry(entry, account="test", protocol="ftp")
    assert scoped["creds"] == [
        {"login": "test", "password": "t", "protocols": ["ftp"]},
        *entry["creds"],
    ]
    assert repr(entry) == before, "own_credential_entry changed the entry it was given"
    assert default_login(entry_creds(scoped), "ftp") == "test"
    assert login_on(scoped, "ssh", family="unix") == "vagrant"
    for refused in ("nobody", "mysql"):
        with pytest.raises(ValueError, match="declares no direct cred"):
            own_credential_entry(entry, account=refused, protocol="ftp")
    with pytest.raises(ValueError, match="already scopes"):
        own_credential_entry(scoped, account="test", protocol="ftp")


def test_own_credential_entry_copies_the_cred_that_applies_not_the_first_by_login() -> None:
    """A cred of the account scoped to another protocol comes first; the copied password is
    the one of the cred the product's lookup gives over the transfer."""
    from tests.conformance._entry import own_credential_entry

    entry = {
        "creds": [
            {"login": "vagrant", "password": "v"},
            {"login": "test", "password": "telnet-only", "protocols": ["telnet"]},
            {"login": "test", "password": "t"},
        ]
    }
    scoped = own_credential_entry(entry, account="test", protocol="ftp")
    assert scoped["creds"][0] == {"login": "test", "password": "t", "protocols": ["ftp"]}


def test_a_login_s_unscoped_proxied_cred_does_not_list_the_login_as_its_own_proxy_user():
    """A login with a term-scoped direct cred and an unscoped proxied one: the proxied cred is
    the login's own account, so it is no proxy user of it; another account's still is."""
    from tests.conformance._entry import login_on, proxy_users_on

    entry = {
        "creds": [
            {"login": "t", "password": "t", "protocols": ["ssh"]},
            {"login": "t", "password": "t", "proxy": "su", "via": "v"},
            {"login": "v", "password": "v"},
            {"login": "m", "proxy": "sudo-su-shell", "via": "t"},
        ]
    }
    assert login_on(entry, "ssh", family="unix") == "t"
    assert proxy_users_on(entry, "ssh", family="unix") == (
        ProxyUser(login="m", proxy="sudo-su-shell", via="t"),
    )


def _pinned_entries() -> "list[tuple[dict, tuple[str, ...]]]":
    """Each bed cell's lab entry and each of its legs' transformed entries, rebuilt from the
    cells' own facts (their accounts, term and transfer), with the protocols each is read
    over: the cell's term, ``ssh``, ``telnet`` and its transfer."""
    from tests.conformance._entry import (
        ALL_LEGS,
        OWN_CREDENTIAL,
        leg_entry,
        leg_of,
        own_credential_entry,
        with_entry,
    )

    pinned = []
    for base in bed_space():
        cell = base.cell
        entry = dict(host_data(cell.element, BED_TECH))
        if "creds" not in entry:
            continue
        protocols = tuple(sorted({cell.term, "ssh", "telnet", cell.transfer}))
        pinned.append((entry, protocols))
        for name in ALL_LEGS:
            leg = leg_of(with_entry(base, RUN), name)
            if leg is None:
                continue
            if name == OWN_CREDENTIAL:
                assert base.switch_user is not None
                built = own_credential_entry(
                    entry, account=base.switch_user, protocol=cell.transfer
                )
            else:
                assert leg.login is not None
                built = leg_entry(entry, path=(*leg.hops, leg.login), term=cell.term)
            pinned.append((built, protocols))
    return pinned


_MIXED_SCOPES = [
    # (a) the login's unscoped proxied cred first, its transfer-scoped direct one later,
    # so the scoped cred wins the transfer by precedence, not by order
    {
        "creds": [
            {"login": "t", "password": "t", "proxy": "su", "via": "v"},
            {"login": "v", "password": "v"},
            {"login": "t", "password": "t2", "protocols": ["ftp"]},
        ]
    },
    # (b) a term-scoped first cred, a via-less proxied cred, an unscoped direct cred ahead
    # of a ftp-scoped one
    {
        "creds": [
            {"login": "s", "password": "s", "protocols": ["telnet"]},
            {"login": "t", "password": "t", "proxy": "su"},
            {"login": "v", "password": "v"},
            {"login": "f", "password": "f", "protocols": ["ftp"]},
        ]
    },
    # (c) unscoped creds first, then a scoped proxied cred whose via holds several creds,
    # one of them proxied and of the same scope
    {
        "creds": [
            {"login": "t", "password": "t", "proxy": "su", "via": "v"},
            {"login": "v", "password": "v2"},
            {"login": "t", "password": "t", "proxy": "su", "via": "v", "protocols": ["ftp"]},
            {"login": "v", "password": "v1", "proxy": "su", "via": "r", "protocols": ["ftp"]},
            {"login": "r", "password": "r"},
        ]
    },
    # an empty scope is no scope
    {"creds": [{"login": "v", "password": "v", "protocols": []}, {"login": "t"}]},
]


def test_the_suite_s_own_reading_of_an_entry_agrees_with_the_product_s() -> None:
    """The venue reads each entry for itself; over every bed cell's entry and its legs'
    transformed ones, and the mixed scopes, its login per protocol is the product's
    ``default_login``, and the account ftp signs in as is ``resolve_chain``'s direct end."""
    from otto.host.login_proxy import default_login, resolve_chain
    from tests.conformance._entry import entry_creds, login_on, proxied_on, transfer_login_on

    pinned = [
        *_pinned_entries(),
        *((entry, ("ssh", "telnet", "ftp")) for entry in _MIXED_SCOPES),
    ]
    assert any(len(entry["creds"]) > 2 for entry, _ in pinned), pinned
    for entry, protocols in pinned:
        creds = entry_creds(entry)
        for protocol in protocols:
            owed = default_login(creds, protocol) or None
            assert login_on(entry, protocol, family="unix") == owed, (entry, protocol)
            chained = bool(owed) and bool(
                resolve_chain(creds, target_login=owed, protocol=protocol)[1]
            )
            assert proxied_on(entry, protocol, family="unix") == chained, (entry, protocol)
        target = default_login(creds, "ftp")
        direct = resolve_chain(creds, target_login=target, protocol="ftp")[0] if target else None
        assert transfer_login_on(entry, "ftp") == (direct.login if direct else None), entry


def test_an_entry_scoping_a_leg_account_to_ftp_first_still_builds_its_path_legs() -> None:
    """A lab entry whose first cred of the proxied login is scoped to ftp: the path legs
    pick each account's cred by the term, so venue resolution builds them as before."""
    from tests.conformance._bed import _bed_legs
    from tests.conformance._entry import CHAINED, PROXIED, leg_of, with_entry

    base = next(
        b
        for b in bed_space()
        if b.cell.transfer == "ftp"
        and b.cell.term == "ssh"
        and leg_of(with_entry(b, RUN), CHAINED) is not None
    )
    entry = dict(host_data(base.cell.element, BED_TECH))
    login = leg_of(with_entry(base, RUN), PROXIED).login
    scoped = {
        **entry,
        "creds": [{"login": login, "password": "f", "protocols": ["ftp"]}, *entry["creds"]],
    }
    built = _bed_legs(dataclasses.replace(base, proxied=None, chained=None), scoped, "unix")
    for name in (PROXIED, CHAINED):
        leg = leg_of(with_entry(built, RUN), name)
        assert leg is not None, name
        assert leg.login == login, name


@pytest.mark.parametrize(
    ("login_scope", "leg_scope", "owed"),
    [
        (["ssh"], None, False),
        (["ssh", "telnet"], ["ssh"], False),
        (["ssh"], ["ssh"], True),
    ],
    ids=["ssh-only-login-unscoped-leg", "differing-scope-lists", "same-scope"],
)
def test_a_path_leg_exists_only_where_its_transformed_chain_resolves(
    login_scope, leg_scope, owed
) -> None:
    """The product reaches a proxied cred's ``via`` through that account's cred of the same
    scope, else its unscoped one: where the transformed chain's hop finds neither there is
    no proxied leg, and where the scopes match there is one."""
    from tests.conformance._bed import _bed_legs
    from tests.conformance._entry import PROXIED, leg_of, with_entry

    base = next(
        b
        for b in bed_space()
        if b.cell.term == "ssh" and leg_of(with_entry(b, RUN), PROXIED) is not None
    )
    entry = dict(host_data(base.cell.element, BED_TECH))
    login = leg_of(with_entry(base, RUN), PROXIED).login

    def scoped(cred: dict) -> dict:
        scope = {base.login: login_scope, login: leg_scope}.get(cred["login"], "keep")
        if scope == "keep":
            return cred
        bare = {k: v for k, v in cred.items() if k != "protocols"}
        return bare if scope is None else {**bare, "protocols": scope}

    rescoped = {**entry, "creds": [scoped(cred) for cred in entry["creds"]]}
    built = _bed_legs(dataclasses.replace(base, proxied=None, chained=None), rescoped, "unix")
    leg = leg_of(with_entry(built, RUN), PROXIED)
    assert (leg is not None) is owed, rescoped["creds"]


def test_an_entry_the_own_credential_transform_cannot_take_gives_no_leg() -> None:
    """A second user already scoped to the transfer, or with no direct cred and password,
    gives no own-credential leg, so one lab entry never breaks collection."""
    from tests.conformance._entry import OWN_CREDENTIAL, leg_of, own_credential_cell, with_entry

    base = next(
        b
        for b in bed_space()
        if b.cell.transfer == "ftp"
        and b.cell.term == "ssh"
        and leg_of(with_entry(b, RUN), OWN_CREDENTIAL)
    )
    entry = dict(host_data(base.cell.element, BED_TECH))
    scoped = {
        **entry,
        "creds": [{"login": "test", "password": "t", "protocols": ["ftp"]}, *entry["creds"]],
    }
    passwordless = {
        **entry,
        "creds": [
            {k: v for k, v in c.items() if k != "password"} if c["login"] == "test" else c
            for c in entry["creds"]
        ],
    }
    for bad in (scoped, passwordless):
        built = own_credential_cell(base, bad, open_host_for=lambda _t: base.open_host, sudo={})
        assert built is None


def test_a_login_cred_with_an_empty_scope_applies_to_every_protocol_as_the_product_reads_it():
    """``protocols: []`` is unscoped to the product (``default_login``), so to this reader."""
    from tests.conformance._entry import login_on

    entry = {"creds": [{"login": "vagrant", "password": "v", "protocols": []}]}
    assert login_on(entry, "ssh", family="unix") == "vagrant"


def test_the_bed_own_credential_legs_exist_exactly_over_a_transfer_that_signs_in() -> None:
    """The own-credential leg: on every bed unix cell over ssh or telnet whose transfer signs
    in for itself, the same login with no hops, its transfer signed in as the second user,
    read off its own transformed entry by the suite's own reading; on no other cell."""
    from tests.conformance._entry import (
        OWN_CREDENTIAL,
        leg_of,
        own_credential_entry,
        transfer_login_on,
        with_entry,
    )
    from tests.conformance._transfer import signs_in_for_itself

    built = 0
    for base in bed_space():
        leg = leg_of(with_entry(base, RUN), OWN_CREDENTIAL)
        cell = base.cell
        owed = (
            base.family == "unix"
            and cell.term in ("ssh", "telnet")
            and signs_in_for_itself(cell.transfer)
            and base.switch_user is not None
        )
        if not owed:
            assert leg is None, cell_label(base)
            continue
        assert leg is not None, cell_label(base)
        built += 1
        label = cell_label(leg)
        entry = own_credential_entry(
            host_data(cell.element, BED_TECH), account="test", protocol=cell.transfer
        )
        assert transfer_login_on(entry, cell.transfer) == leg.transfer_login == "test", label
        assert (leg.leg, leg.login, leg.hops, leg.proxied_login) == (
            OWN_CREDENTIAL,
            base.login,
            (),
            False,
        ), label
        assert leg.switch_user == base.switch_user, label
        assert leg.login_sudo == base.login_sudo, label
        assert (leg.open_setup_host, leg.setup_login) == (base.open_host, base.login), label
        assert (leg.proxied, leg.chained, leg.own_credential) == (None, None, None), label
        assert label == f"bed-unix+own-credential[{cell.element}:{cell.term}:{cell.transfer}:run]"
    assert built, "no bed cell has an own-credential leg"


def test_a_path_leg_over_a_transfer_that_signs_in_reads_its_transfer_login_too() -> None:
    """Every leg goes through one core: a proxied leg over ftp names the account ftp signs in
    as off its own entry (the path's directly-loginable end, the account the session
    connected as), and one over scp names none."""
    from tests.conformance._entry import PROXIED, leg_of, with_entry

    seen = set()
    for base in bed_space():
        leg = leg_of(with_entry(base, RUN), PROXIED)
        if leg is None:
            continue
        seen.add(base.cell.transfer)
        owed = base.login if base.cell.transfer == "ftp" else None
        assert leg.transfer_login == owed, cell_label(leg)
    assert {"ftp", "scp"} <= seen


def _bed_base(element: str, term: str) -> ResolvedCell:
    """The first bed cell of *element* over *term*, as the bed venue resolves it."""
    return next(b for b in bed_space() if (b.cell.element, b.cell.term) == (element, term))


def test_every_cell_carries_its_login_and_a_leg_is_told_by_its_leg_name() -> None:
    """The login is a fact of every cell resolved from a lab entry, not of a leg alone.

    A unix base cell's login is ``vagrant``, its proxied leg's ``test``, a
    BusyBox guest's ``root``; a Zephyr board and the hermetic local and BusyBox
    cells have none; the hermetic loopback cell's is the account its lab entry
    names. Only a leg carries a leg name, so "is this the proxied leg" is read
    off that and never off the login.
    """
    import getpass

    from tests.conformance._cells import BUSYBOX_ARTIFACT, LOCAL, LOOPBACK_SSH

    for resolved in bed_space():
        expected = {BED_UNIX: "vagrant", BED_BUSYBOX: ROOT_LOGIN, BED_ZEPHYR: None}[resolved.kind]
        assert (resolved.login, resolved.leg) == (expected, ""), cell_label(resolved)
    for _base, leg in _bed_legs():
        assert (leg.login, leg.leg) == ("test", "proxied"), cell_label(leg)
    by_kind = {LOCAL: None, BUSYBOX_ARTIFACT: None, LOOPBACK_SSH: getpass.getuser()}
    for resolved in hermetic_space():
        assert (resolved.login, resolved.leg) == (by_kind[resolved.kind], ""), cell_label(resolved)


#: Each bed unix element's base-cell targets: the second user ``test`` by their
#: own login, ``mysql`` through ``sudo-su-shell`` from ``vagrant`` where the
#: guest declares it, ``nocred``, whose login the server refuses, and root by elevating
#: ``vagrant``, who may
#: sudo on every guest.
_BED_BASE_TARGETS = {
    element: (
        Target("test", OWN_LOGIN, sudo=_bed.BED_SUDO[(element, "test")]),
        *((Target("mysql", PROXY, via="vagrant"),) if mysql else ()),
        Target("nocred", SERVER_REFUSED),
        Target(ROOT_LOGIN, ELEVATION),
    )
    for element, mysql in (("test1", True), ("test2", True), ("test3", True), ("test4", False))
}


def test_a_bed_cell_s_targets_are_read_off_its_facts() -> None:
    """The users each bed cell can reach, in order: the second user, proxy users, root.

    A BusyBox guest logs in as root and has no other user, and a Zephyr board
    has no login: neither has a target. Pinned over every bed cell, so a venue
    change that moved one is seen.
    """
    for resolved in bed_space():
        expected = _BED_BASE_TARGETS.get(resolved.cell.element, ())
        assert resolved.targets == expected, cell_label(resolved)
        fact = resolved.switch_user_sudo
        assert resolved.switch_user_may_sudo is (fact is not None and fact.may_sudo), cell_label(
            resolved
        )
    assert _bed_base("test4", "ssh").targets == (
        Target("test", OWN_LOGIN, sudo=_bed.BED_SUDO[("test4", "test")]),
        Target("nocred", SERVER_REFUSED),
        Target(ROOT_LOGIN, ELEVATION),
    )
    root_login = _bed_base("bb1350", "ssh")
    assert (root_login.login, root_login.targets) == (ROOT_LOGIN, ())


def test_a_bed_leg_s_targets_have_root_only_where_its_login_may_sudo() -> None:
    """On the leg (login ``test``): ``vagrant`` by their own login, ``mysql``, then root.

    Root is a target where ``test`` may sudo (test1, test3) and not where sudo
    refuses them (test2, test4).
    """
    may_elevate = {"test1": True, "test2": False, "test3": True, "test4": False}
    for base, leg in _bed_legs():
        element = base.cell.element
        expected = (
            Target("vagrant", OWN_LOGIN, sudo=_bed.BED_SUDO[(element, "vagrant")]),
            *(Target(p.login, PROXY, via=p.via) for p in _BED_LEG_PROXY_USERS[element]),
            Target("nocred", SERVER_REFUSED),
            *((Target(ROOT_LOGIN, ELEVATION),) if may_elevate[element] else ()),
        )
        assert leg.targets == expected, cell_label(leg)


def test_a_hermetic_cell_s_targets_are_the_stand_in_and_root_where_it_has_a_login() -> None:
    """Every hermetic base cell reaches the stand-in second user, whose sudo lets anyone.

    The loopback cell, whose login is a real account, also reaches root
    through the stand-in ``sudo`` unless that account is root itself; the
    local and BusyBox cells have no login, so no root target.
    """
    from tests.conformance._cells import BUSYBOX_ARTIFACT, LOCAL, LOOPBACK_SSH, STAND_IN_SUDO

    space = hermetic_space()
    assert {resolved.kind for resolved in space} == {LOCAL, LOOPBACK_SSH, BUSYBOX_ARTIFACT}
    stand_in = Target(STAND_IN_USER, STAND_IN, sudo=STAND_IN_SUDO)
    for resolved in space:
        elevates = resolved.kind == LOOPBACK_SSH and resolved.login != ROOT_LOGIN
        root = (Target(ROOT_LOGIN, ELEVATION),) if elevates else ()
        assert resolved.targets == (stand_in, *root), cell_label(resolved)


@pytest.mark.parametrize(
    ("facts", "expected"),
    [
        ({"login": ROOT_LOGIN, "login_sudo": None}, ()),
        ({"login": "scripted", "login_sudo": None}, ()),
        ({"login": "scripted", "login_sudo": SudoFact(True, False, True)}, ()),
        (
            {"login": "scripted", "login_sudo": SudoFact(True, True, True)},
            (Target(ROOT_LOGIN, ELEVATION),),
        ),
        ({"login": None, "login_sudo": SudoFact(True, True, True)}, ()),
    ],
    ids=["root login", "no sudo fact", "sudo refused", "may sudo", "no login"],
)
def test_root_is_a_target_only_from_a_known_login_that_is_not_root_and_may_sudo(
    facts, expected
) -> None:
    """The root target's rule, on a cell with no other user."""
    resolved = dataclasses.replace(
        _scripted_cell(POSIX, None), switch_user=None, proxy_users=(), **facts
    )
    assert resolved.targets == expected


@pytest.mark.asyncio
async def test_a_base_cell_s_login_is_not_asked_as_a_leg_s() -> None:
    """The frame identity contract asks "no user named" on the proxied leg alone.

    A base cell carries its login too; the honest scripted host passes the
    contract on it, and the note names no leg's login. A proxy user is asked
    down ``as_user()`` as well as ``user=``.
    """
    notes: "list[str]" = []
    resolved = dataclasses.replace(_scripted_cell(POSIX, None), login=_SCRIPTED_LOGIN)
    await CONTRACTS["frame identity"](resolved, notes)
    assert len(notes) == 1, notes
    assert "the leg's login" not in notes[0], notes[0]
    assert "as_user=scripted-proxy" in notes[0], notes[0]


# --------------------------------------------------------------------------
# The identity contract for commands, on scripted hosts with real permissions
# --------------------------------------------------------------------------


def _identity_command_cell(entry: str = RUN, lie: "str | None" = None, **facts) -> ResolvedCell:
    """A scripted base cell reaching every kind of user: a second user who may sudo, a
    proxy user, and root by its login's sudo; *facts* replaced."""
    base = dataclasses.replace(
        _scripted_cell(POSIX, lie, entry),
        remote_scratch=lambda _tmp: _SCRIPTED_SCRATCH,
        switch_user_sudo=SudoFact(False, True, True),
        login_sudo=SudoFact(False, True, True),
        root_by_name=True,
    )
    return dataclasses.replace(base, **facts)


def _bed_shaped_cell(
    entry: str,
    after_root_refusal: str,
    term: str = "ssh",
    opened: "list[_ScriptedHost] | None" = None,
    *,
    recovery_fails: bool = False,
    close_fails: bool = False,
    lie: "str | None" = None,
) -> ResolvedCell:
    """:func:`_identity_command_cell` as a bed unix cell: no password declared for root, so
    otto refuses ``user="root"``, and the session then does *after_root_refusal*.

    On a ``console`` *term*, ``exec`` shares the line ``run`` does. Each host
    opened is appended to *opened*. With *recovery_fails*, leaving the device
    as found fails; with *close_fails*, the opener's own exit raises, as a
    bed host's ``close`` can.
    """

    @contextlib.asynccontextmanager
    async def opener():
        host = _ScriptedHost(
            POSIX,
            lie,
            after_root_refusal=after_root_refusal,
            exec_shares_the_line=term == "console",
        )
        host.recovery_fails = recovery_fails
        if opened is not None:
            opened.append(host)
        try:
            yield host
        finally:
            if close_fails:
                raise ConnectionError("scripted: closing on exit failed")

    base = _identity_command_cell(entry, kind=BED_UNIX, root_by_name=False, open_host=opener)
    return dataclasses.replace(base, cell=dataclasses.replace(base.cell, term=term))


def _sudo_keeping_cell(entry: str, *, leg: bool) -> ResolvedCell:
    """The bed's test1 shape: the account sudo asks a password of keeps its timestamp.

    On the base cell that is the second user, ``sudo=True`` with their name;
    on the leg it is the login itself, elevated twice in the item.
    """
    keeps = SudoFact(asks_password=True, may_sudo=True, keeps_timestamp=True)
    if leg:
        return _identity_command_leg(
            entry, sudo_keeps=frozenset({"test"}), login_sudo=keeps, password_sudo=True
        )

    @contextlib.asynccontextmanager
    async def opener():
        yield _ScriptedHost(POSIX, None, sudo_keeps=frozenset({_OTHER}))

    return _identity_command_cell(entry, switch_user_sudo=keeps, open_host=opener)


def _identity_command_leg(
    entry: str = RUN,
    lie: "str | None" = None,
    *,
    sudo_keeps: "frozenset[str]" = frozenset(),
    sudo_refuses: "frozenset[str]" = frozenset(),
    setup_answers_as: str = _SCRIPTED_LOGIN,
    leg: str = "proxied",
    hops: "tuple[str, ...]" = (_SCRIPTED_LOGIN,),
    walk: "tuple[str, ...] | None" = None,
    reads_also: "frozenset[str]" = frozenset(),
    stays_at: "str | None" = None,
    **facts,
) -> ResolvedCell:
    """The scripted cell's *leg* (its proxied leg unless named): login ``test`` reached through
    *hops*, its second user the base login. *stays_at* is the account a session that never
    ran its last hop answers as.

    Its setup road is a host logged in as *setup_answers_as* (the base login,
    which the leg declares) over the same files.
    """
    files: "dict[str, tuple[str, int, str]]" = {}

    def opener_for(login: str):
        @contextlib.asynccontextmanager
        async def opener():
            yield _ScriptedHost(
                POSIX,
                lie,
                login=login,
                files=files,
                sudo_keeps=sudo_keeps,
                sudo_refuses=sudo_refuses,
                walk=(login, *reversed(hops)) if walk is None else walk,
                reads_also=reads_also,
            )

        return opener

    return _identity_command_cell(
        entry,
        lie,
        leg=leg,
        login="test",
        proxied_login=True,
        switch_user=_SCRIPTED_LOGIN,
        open_host=opener_for(stays_at or "test"),
        open_setup_host=opener_for(setup_answers_as),
        setup_login=_SCRIPTED_LOGIN,
        hops=hops,
        open_shell_host=None,
        **facts,
    )


@contextlib.contextmanager
def _asked_parts(module) -> "Iterator[list[str]]":
    """The parts an item of *module* asks inside the block, in order, whether they pass or not."""
    asked: "list[str]" = []

    class Recording(module.Parts):
        def bounded(self, name: str, known: bool = True):
            asked.append(name)
            return super().bounded(name, known)

    with mock.patch.object(module, "Parts", Recording):
        yield asked


async def _identity_command_parts(resolved: ResolvedCell) -> "list[str]":
    """The parts the identity command item asked on *resolved*, once it passed."""
    with _asked_parts(_identity_command_contract) as asked:
        await _identity_command_contract.test_a_command_runs_as_the_user_it_names(
            resolved, _SCRIPTED_SCRATCH, lambda note: None
        )
    return asked


async def _root_refused_parts(resolved: ResolvedCell) -> "list[str]":
    """The parts the item of root's refusal asked on *resolved*, once it passed."""
    assert _identity_root_refused_contract.applicable_cell(resolved)
    with _asked_parts(_identity_root_refused_contract) as asked:
        await (
            _identity_root_refused_contract.test_root_by_name_is_refused_and_the_next_call_answers(
                resolved
            )
        )
    return asked


def _root_refused_known(resolved: ResolvedCell) -> "KnownFailure | None":
    """What the item of root's refusal is expected to fail by on *resolved*."""
    module = _identity_root_refused_contract
    return module.expected_item_failure(resolved, module._ITEM)


_OTHER, _PROXIED_USER = _SCRIPTED_OTHER_USER, _SCRIPTED_PROXY_USER.login
_IDENTITY_ITEM = "test_a_command_runs_as_the_user_it_names"


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", [RUN, EXEC])
async def test_the_identity_command_item_asks_every_user_by_every_road_on_a_base_cell(
    entry,
) -> None:
    """Who-am-I and a refused file per user and road; sudo with the second user; root.

    The named handle is the ``session`` item's.
    """
    roads = ["user", "as_user"]
    asked = await _identity_command_parts(_identity_command_cell(entry))
    assert asked == [
        *(f"{_OTHER}/{road}/is-user" for road in roads),
        f"{_PROXIED_USER}/user/is-user",
        f"{_PROXIED_USER}/as_user/is-user",
        f"{_OTHER}/sudo/is-root",
        "root/user/is-user",
        "root/sudo/is-user",
        *(f"{_OTHER}/{road}/denied" for road in roads),
        f"{_PROXIED_USER}/user/denied",
        f"{_PROXIED_USER}/as_user/denied",
        "root/user/reaches",
        "root/sudo/reaches",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("leg", [False, True], ids=["base", "leg"])
async def test_the_session_item_asks_the_second_user_on_a_named_handle(leg) -> None:
    """Its own who-am-I and refused file, and nothing of the other entries' roads."""
    cell = _identity_command_leg(SESSION) if leg else _identity_command_cell(SESSION)
    second = _SCRIPTED_LOGIN if leg else _OTHER
    asked = await _identity_command_parts(cell)
    assert asked == [f"{second}/handle/is-user", f"{second}/handle/denied"]


@pytest.mark.asyncio
async def test_the_identity_command_item_asks_the_leg_s_login_and_the_via_s_file() -> None:
    """On the leg: a call naming no user answers its login and is refused the base login's
    file, and the proxy user is refused a file of the account its proxy is typed from."""
    asked = await _identity_command_parts(_identity_command_leg())
    roads = ["user", "as_user"]
    assert asked == [
        *(f"{_SCRIPTED_LOGIN}/{road}/is-user" for road in roads),
        f"{_PROXIED_USER}/user/is-user",
        f"{_PROXIED_USER}/as_user/is-user",
        "login/is-user",
        "login/path",
        f"{_SCRIPTED_LOGIN}/sudo/is-root",
        "root/user/is-user",
        "root/sudo/is-user",
        *(f"{_SCRIPTED_LOGIN}/{road}/denied" for road in roads),
        f"{_PROXIED_USER}/user/denied",
        f"{_PROXIED_USER}/as_user/denied",
        "login/denied",
        f"{_PROXIED_USER}/user/denied-via",
        f"{_PROXIED_USER}/as_user/denied-via",
        "root/user/reaches",
        "root/sudo/reaches",
    ]


@pytest.mark.asyncio
async def test_the_identity_command_item_proves_each_hop_of_the_chained_leg() -> None:
    """On the chained leg the login is refused a file of the account it connected as and one
    of the account between them, each its own part, and both pass on an honest host."""
    chained = _identity_command_leg(leg="chained", hops=(_SCRIPTED_LOGIN, _PROXIED_USER))
    asked = await _identity_command_parts(chained)
    assert asked.index("login/denied") < asked.index("login/denied-middle")
    assert asked.count("login/denied-middle") == 1


@pytest.mark.parametrize(
    ("broken", "lies", "failed"),
    [
        (
            "a session that skipped the middle account",
            {"walk": ("test", _SCRIPTED_LOGIN)},
            "login/path",
        ),
        (
            "a login that may read the middle account's file",
            {"reads_also": frozenset({_PROXIED_USER})},
            "login/denied-middle",
        ),
    ],
)
@pytest.mark.asyncio
async def test_a_broken_middle_hop_fails_exactly_the_part_that_owns_it(broken, lies, failed):
    chained = _identity_command_leg(leg="chained", hops=(_SCRIPTED_LOGIN, _PROXIED_USER), **lies)
    with pytest.raises(AssertionError) as raised:
        await _identity_command_parts(chained)
    assert isinstance(raised.value, parts_failed(failed)), broken


@pytest.mark.asyncio
async def test_a_session_that_stayed_at_the_middle_account_fails_exactly_its_own_parts():
    """The chained leg's last hop never ran: the session answers as the middle account, so
    the login's who-am-I, its path and the refusal of the middle account's file fail, and
    nothing else."""
    chained = _identity_command_leg(
        leg="chained",
        hops=(_SCRIPTED_LOGIN, _PROXIED_USER),
        stays_at=_PROXIED_USER,
        walk=(_PROXIED_USER, _SCRIPTED_LOGIN),
    )
    with pytest.raises(AssertionError) as raised:
        await _identity_command_parts(chained)
    assert isinstance(raised.value, parts_failed(*_STAYED_AT_THE_MIDDLE)), raised.value


_STAYED_AT_THE_MIDDLE = ("login/is-user", "login/path", "login/denied-middle")


def test_a_walk_that_never_reaches_the_connection_is_an_instrument_fault() -> None:
    """A walk cut short by its bound proves no path: it fails as an observation fault, with
    the raw walk in the message, and never passes."""
    from tests.conformance._halves import InstrumentError
    from tests.conformance._identity import judge_path

    chained = _identity_command_leg(leg="chained", hops=(_SCRIPTED_LOGIN, _PROXIED_USER))
    cut = "test bash\nroot su\nmysql bash\nroot su"
    got = CommandResult(status=Status.Success, output=cut, command="walk", retcode=0)
    with pytest.raises(InstrumentError, match="root su"):
        judge_path(got, chained, "cut")


def test_the_walk_reads_each_account_once_and_stops_at_the_connection() -> None:
    """Root (the ``su`` and ``sudo`` between hops) is left out, a run of one account is read
    once, a user's own ``sshd`` is a wrapper, and nothing past a root ``sshd`` or ``login``
    is read."""
    from tests.conformance._identity import walked_accounts

    output = (
        "test bash\nroot su\nmysql bash\nroot su\nroot sudo\nvagrant bash\n"
        "vagrant sshd\nroot sshd\nnobody bash"
    )
    assert walked_accounts(output) == ["test", "mysql", "vagrant"]


def test_a_walk_cut_at_a_user_s_own_sshd_is_not_complete() -> None:
    """A privilege-separated session's per-user ``sshd`` is not the connection: a walk that
    ends there never reached it."""
    from tests.conformance._identity import walked_accounts

    assert walked_accounts("test bash\nroot su\nvagrant bash\nvagrant sshd") is None


@pytest.mark.parametrize(
    "got",
    [
        CommandResult(status=Status.Failed, output="ps: bad -o", command="walk", retcode=1),
        CommandResult(
            status=Status.Failed, output="test bash", command="walk", retcode=-1, timed_out=True
        ),
    ],
    ids=["nonzero", "timed out"],
)
def test_a_walk_that_did_not_answer_is_an_instrument_fault(got) -> None:
    from tests.conformance._halves import InstrumentError
    from tests.conformance._identity import judge_path

    chained = _identity_command_leg(leg="chained", hops=(_SCRIPTED_LOGIN, _PROXIED_USER))
    with pytest.raises(InstrumentError, match="did not answer"):
        judge_path(got, chained, "walk")


@pytest.mark.asyncio
async def test_the_identity_command_item_proves_identity_only_on_the_runner() -> None:
    """A cell on the runner, its login with no sudo fact: no file part, no root part."""
    from tests.conformance._cells import LOCAL

    asked = await _identity_command_parts(_identity_command_cell(kind=LOCAL, login_sudo=None))
    assert not [name for name in asked if "denied" in name or name.startswith("root/")]
    assert f"{_OTHER}/sudo/is-root" in asked


@pytest.mark.asyncio
async def test_the_identity_command_item_refuses_a_login_that_may_not_sudo() -> None:
    """``sudo=True`` by a login that may not owes sudo's refusal: an answer of root fails it."""
    cell = _identity_command_cell(login_sudo=SudoFact(True, False, True), password_sudo=False)
    with pytest.raises(PartsFailed) as failed:
        await _identity_command_parts(cell)
    assert set(failed.value.parts) == {"login/sudo/refused"}, failed.value


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("lie", "on_a_handle", "broken"),
    [
        (
            "ignores_the_user_named",
            {"is-user", "denied"},
            {
                f"{_OTHER}/user/is-user",
                f"{_PROXIED_USER}/user/is-user",
                f"{_OTHER}/sudo/is-root",
                "root/user/is-user",
                f"{_OTHER}/user/denied",
                f"{_PROXIED_USER}/user/denied",
                "root/user/reaches",
            },
        ),
        (
            "reads_as_the_login",
            {"denied"},
            {
                f"{_OTHER}/user/denied",
                f"{_OTHER}/as_user/denied",
                f"{_PROXIED_USER}/user/denied",
                f"{_PROXIED_USER}/as_user/denied",
            },
        ),
    ],
)
async def test_the_identity_command_item_fails_exactly_the_parts_a_lie_breaks(
    lie, on_a_handle, broken
) -> None:
    """A host that ignores the user named, or reads with the login's rights, fails those parts."""
    with pytest.raises(PartsFailed) as failed:
        await _identity_command_parts(_identity_command_cell(RUN, lie))
    assert set(failed.value.parts) == broken, failed.value
    with pytest.raises(PartsFailed) as failed:
        await _identity_command_parts(_identity_command_cell(SESSION, lie))
    assert set(failed.value.parts) == {f"{_OTHER}/handle/{case}" for case in on_a_handle}


@pytest.mark.asyncio
@pytest.mark.parametrize("make", [_identity_command_cell, _identity_command_leg])
async def test_the_identity_command_control_passes_an_honest_host(make) -> None:
    for entry in (RUN, EXEC, SESSION):
        await _identity_command_contract.test_control_a_wrong_user_or_a_readable_file_is_refused(
            make(entry), _SCRIPTED_SCRATCH
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", [RUN, EXEC, SESSION])
@pytest.mark.parametrize("lie", ["ignores_the_user_named", "reads_as_the_login"])
async def test_the_identity_command_control_fails_a_host_that_cannot_move(lie, entry) -> None:
    with pytest.raises(AssertionError):
        await _identity_command_contract.test_control_a_wrong_user_or_a_readable_file_is_refused(
            _identity_command_cell(entry, lie), _SCRIPTED_SCRATCH
        )


def _bed_shaped_parts() -> "list[str]":
    """The parts the item asks on a bed-shaped cell reached by ``run`` or ``exec``, in order."""
    roads = ["user", "as_user"]
    return [
        *(f"{_OTHER}/{road}/is-user" for road in roads),
        f"{_PROXIED_USER}/user/is-user",
        f"{_PROXIED_USER}/as_user/is-user",
        f"{_OTHER}/sudo/is-root",
        "root/sudo/is-user",
        *(f"{_OTHER}/{road}/denied" for road in roads),
        f"{_PROXIED_USER}/user/denied",
        f"{_PROXIED_USER}/as_user/denied",
        "root/sudo/reaches",
    ]


_ROOT_REFUSED_PARTS = ["root/user/refused", "root/user/then-answers"]


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", [RUN, EXEC])
async def test_a_cell_with_no_root_password_owes_the_refusal_in_an_item_of_its_own(entry) -> None:
    """Root by name is refused and the next call answers, and nothing else is asked there.

    On a host that recovers, the item passes: on ``run`` that is the unexpected
    pass the bed's strict expected failure turns red on, the day the break is
    fixed; on ssh ``exec`` nothing is declared.
    """
    cell = _bed_shaped_cell(entry, "answers")
    assert await _identity_command_parts(cell) == _bed_shaped_parts()
    assert _identity_command_contract.expected_item_failure(cell, _IDENTITY_ITEM) is None
    assert await _root_refused_parts(cell) == _ROOT_REFUSED_PARTS
    assert (_root_refused_known(cell) is not None) is (entry == RUN)


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", [RUN, EXEC])
async def test_the_control_of_root_s_refusal_passes_where_otto_refuses_root(entry) -> None:
    """Whatever the session does after it: no control leaves one at ``su``'s prompt."""
    for after in ("answers", "times-out"):
        await _ROOT_CONTROL(_bed_shaped_cell(entry, after))


_ROOT_CONTROL = (
    _identity_root_refused_contract.test_control_a_success_or_another_accounts_refusal_is_not_roots
)


@pytest.mark.asyncio
async def test_a_session_left_at_su_s_prompt_fails_the_declared_part_alone() -> None:
    """The measured break: on ``run`` the call after the refusal times out.

    It fails exactly ``root/user/then-answers``, which is what the declared
    expected failure absorbs, and the host is closed after it so the next use
    opens a fresh session.
    """
    cell = _bed_shaped_cell(RUN, "times-out")
    with pytest.raises(PartsFailed) as failed:
        await _root_refused_parts(cell)
    known = _root_refused_known(cell)
    assert known is not None
    assert isinstance(failed.value, known.raises), failed.value
    assert set(failed.value.parts) == {"root/user/then-answers"}, failed.value
    assert "timed out" in str(failed.value), failed.value


@pytest.mark.parametrize(
    ("term", "entry", "declared"),
    [
        ("ssh", RUN, True),
        ("telnet", RUN, True),
        ("console", RUN, True),
        ("ssh", EXEC, False),
        ("telnet", EXEC, False),
        ("console", EXEC, True),
    ],
)
def test_the_expected_failure_is_declared_where_the_refusal_leaves_the_session(
    term, entry, declared
) -> None:
    """Declared from the one predicate: every ``run``, and ``exec`` on a console."""
    cell = _bed_shaped_cell(entry, "answers", term)
    known = _root_refused_known(cell)
    assert (known is not None) is declared
    assert _identity_command_contract.refusal_leaves_the_session_at_the_prompt(cell) is declared


@pytest.mark.asyncio
async def test_console_exec_left_at_su_s_prompt_fails_the_declared_part_and_is_reset() -> None:
    """On a console ``exec`` shares the line: the follow-up times out, and the console is reset."""
    opened: "list[_ScriptedHost]" = []
    cell = _bed_shaped_cell(EXEC, "times-out", "console", opened)
    with pytest.raises(PartsFailed) as failed:
        await _root_refused_parts(cell)
    known = _root_refused_known(cell)
    assert known is not None
    assert isinstance(failed.value, known.raises), failed.value
    assert set(failed.value.parts) == {"root/user/then-answers"}, failed.value
    (host,) = opened
    assert (host.logouts, host.closes) == (1, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("term", "entry", "after", "recovery"),
    [
        ("console", EXEC, "answers", (0, 0)),
        ("ssh", EXEC, "answers", (0, 0)),
        ("ssh", RUN, "answers", (0, 0)),
        ("console", EXEC, "times-out", (1, 0)),
        ("ssh", RUN, "times-out", (0, 1)),
        ("ssh", RUN, "answers-as-root", (0, 1)),
        ("ssh", RUN, "root-then-times-out", (0, 1)),
        ("console", RUN, "root-then-login", (1, 0)),
        ("ssh", RUN, "root-then-login", (0, 1)),
    ],
)
async def test_the_device_is_left_as_found_unless_the_next_call_answered_the_login(
    term, entry, after, recovery
) -> None:
    """A console is reset and any other term closed, after a timeout or a wrong identity."""
    opened: "list[_ScriptedHost]" = []
    cell = _bed_shaped_cell(entry, after, term, opened)
    with contextlib.suppress(AssertionError):
        await _root_refused_parts(cell)
    (host,) = opened
    assert (host.logouts, host.closes) == recovery


@pytest.mark.asyncio
async def test_a_session_that_answers_as_another_user_after_the_refusal_fails_as_itself() -> None:
    """A call after the refusal that answers, but not as the login, is not the declared break."""
    cell = _bed_shaped_cell(RUN, "answers-as-root")
    with pytest.raises(AssertionError) as failed:
        await _root_refused_parts(cell)
    known = _root_refused_known(cell)
    assert known is not None
    assert not isinstance(failed.value, known.raises), failed.value
    assert "the call after the refusal" in str(failed.value), failed.value


@pytest.mark.asyncio
async def test_the_control_on_a_cell_with_no_root_password_leaves_no_session_at_a_prompt() -> None:
    """Where the refusal would leave the session at a prompt, the control judges otto's
    words rather than ask for it: a host that would be left there passes."""
    for entry in (RUN, EXEC):
        await _identity_command_contract.test_control_a_wrong_user_or_a_readable_file_is_refused(
            _bed_shaped_cell(entry, "times-out"), _SCRIPTED_SCRATCH
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("leg", [False, True], ids=["base", "leg"])
@pytest.mark.parametrize("entry", [RUN, EXEC])
async def test_a_sudo_that_keeps_its_timestamp_still_owes_its_prompt_where_judged(
    entry, leg
) -> None:
    """Each judged elevated call is preceded by the reset, so the item and control pass."""
    cell = _sudo_keeping_cell(entry, leg=leg)
    await _identity_command_parts(cell)
    await _identity_command_contract.test_control_a_wrong_user_or_a_readable_file_is_refused(
        cell, _SCRIPTED_SCRATCH
    )


@pytest.mark.asyncio
async def test_without_the_reset_the_second_elevation_fails_alone(monkeypatch) -> None:
    """The bed's break, reproduced: the leg's second elevated call prints no prompt line."""

    async def kept(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(_identity_command_contract, "forget_sudo_timestamp", kept)
    with pytest.raises(PartsFailed) as failed:
        await _identity_command_parts(_sudo_keeping_cell(RUN, leg=True))
    assert set(failed.value.parts) == {"root/sudo/reaches"}, failed.value
    assert "expected a sudo prompt line" in str(failed.value), failed.value


_BARE = "nocred"
_BARE_ROADS = ("user", "as_user")
_BARE_PARTS = [
    f"{_BARE}/{road}/{kind}" for road in _BARE_ROADS for kind in ("refused", "then-answers")
]


class _RefusingHost(_ScriptedHost):
    """A bed shape whose server refuses the login ``nocred``, as every call as it says; or, by
    *instead*, what otto does in its place: ``su`` (a switch, left at its password prompt),
    ``su-then-root`` (the same, the session having printed ``root`` before it hung),
    ``answers`` (the call runs as them), ``login`` (it runs as the login), ``unnamed`` (a refusal
    that names no one), ``again`` (another error of otto's that names them), ``cancelled`` (the
    call is cancelled) or ``stuck`` (the right refusal, the session left at a prompt)."""

    instead = ""

    def _answer_as(self, command, timeout, terminal, user, sudo):
        if _BARE not in (user, self._scope_user) or sudo or self.instead == "answers":
            return super()._answer_as(command, timeout, terminal, user, sudo)
        if self.instead == "login":
            self._scope_user, held = None, self._scope_user
            answer = super()._answer_as(command, timeout, terminal, None, sudo)
            self._scope_user = held
            return answer
        if self.instead in ("su", "stuck"):
            self._left_at = "times-out"
        if self.instead == "su-then-root":
            self._left_at = "root-then-times-out"
        if self.instead == "cancelled":
            raise asyncio.CancelledError
        if self.instead == "again":
            raise LoginProxyError(
                f"scripted: {_BARE!r} asked for a password again after one was sent"
            )
        if self.instead in ("su", "su-then-root"):
            raise LoginProxyError(f"scripted{_options.NO_PASSWORD_SENTENCE.format(account=_BARE)}")
        named = "a user" if self.instead == "unnamed" else f"user {_BARE}"
        raise asyncssh.PermissionDenied(f"Permission denied for {named} on host 192.0.2.7")


def _refusing_cell(
    resolved: ResolvedCell,
    instead: str = "",
    opened: "list[_ScriptedHost] | None" = None,
    *,
    recovery_fails: bool = False,
    **host,
) -> ResolvedCell:
    """*resolved*, a bed shape on test1, declaring a login the server refuses; its host, made
    here with *host*'s facts, does *instead* (:class:`_RefusingHost`)."""

    @contextlib.asynccontextmanager
    async def opener():
        made = _RefusingHost(POSIX, None, **{"after_root_refusal": "answers", **host})
        made.instead, made.recovery_fails = instead, recovery_fails
        if opened is not None:
            opened.append(made)
        yield made

    return dataclasses.replace(
        resolved,
        cell=dataclasses.replace(resolved.cell, element="test1"),
        server_refused_users=(_BARE,),
        open_host=opener,
    )


def _refusing_leg(entry: str, instead: str = "") -> ResolvedCell:
    """The bed's test2 leg shape declaring a login the server refuses: its login may not sudo."""
    files: "dict[str, tuple[str, int, str]]" = {}

    @contextlib.asynccontextmanager
    async def setup():
        yield _ScriptedHost(POSIX, None, files=files)

    leg = _refusing_cell(
        _login_refused_leg(entry),
        instead,
        login="test",
        sudo_refuses=frozenset({"test"}),
        walk=("test", _SCRIPTED_LOGIN),
        files=files,
    )
    return dataclasses.replace(leg, open_setup_host=setup)


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", [RUN, EXEC])
async def test_a_login_the_server_refuses_owes_one_outcome_whatever_the_login_may_sudo(entry):
    """The denial and the next call's answer, down each road, after every file is gone; the same
    parts on a login that may sudo and on one that may not. The control passes both."""
    base, leg = _refusing_cell(_bed_shaped_cell(entry, "answers")), _refusing_leg(entry)
    assert await _identity_command_parts(base) == [*_bed_shaped_parts(), *_BARE_PARTS]
    asked = await _identity_command_parts(leg)
    assert [name for name in asked if name.startswith(_BARE)] == _BARE_PARTS
    for cell in (base, leg):
        await _identity_command_contract.test_control_a_wrong_user_or_a_readable_file_is_refused(
            cell, _SCRIPTED_SCRATCH
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("make", [_refusing_cell, _refusing_leg])
@pytest.mark.parametrize(
    ("instead", "kinds"),
    [
        ("su", ("refused", "then-answers")),
        ("answers", (f"refused{NOT_THE_KNOWN}",)),
        ("login", (f"refused{NOT_THE_KNOWN}",)),
        ("unnamed", (f"refused{NOT_THE_KNOWN}",)),
        ("again", (f"refused{NOT_THE_KNOWN}",)),
        ("stuck", ("then-answers",)),
    ],
)
async def test_anything_but_the_denial_fails_its_own_parts_and_no_other(make, instead, kinds):
    """A switch, whose session is left at ``su``'s prompt, fails both; a call that runs, as them
    or as the login, and a refusal that names no one fail the first, under a name no expected
    failure holds. What the item asks after them still passes, so the session was closed."""
    entry = RUN if make is _refusing_leg else _bed_shaped_cell(RUN, "answers")
    with pytest.raises(PartsFailed) as failed:
        await _identity_command_parts(make(entry, instead))
    expected = {f"{_BARE}/{road}/{kind}" for road in _BARE_ROADS for kind in kinds}
    assert failed.value.parts == expected, failed.value


_SU_USER, _SU_BLOCK = (f"{_BARE}/{road}/refused" for road in _BARE_ROADS)


@pytest.mark.parametrize(
    ("entry", "term", "refused", "left"),
    [
        (RUN, "ssh", {_SU_USER, _SU_BLOCK}, True),
        (RUN, "telnet", {_SU_USER, _SU_BLOCK}, True),
        (RUN, "console", {_SU_USER, _SU_BLOCK}, True),
        (EXEC, "ssh", {_SU_BLOCK}, False),
        (EXEC, "telnet", {_SU_USER, _SU_BLOCK}, False),
        (EXEC, "console", {_SU_USER, _SU_BLOCK}, True),
    ],
)
def test_a_refused_login_is_expected_to_fail_on_the_roads_where_su_is_typed(
    entry, term, refused, left
) -> None:
    """Every road but ssh ``exec`` with ``user=``, each defect by its own issue; the next call
    where the session is left at the prompt."""
    cell = _refusing_cell(_bed_shaped_cell(entry, "answers", term))
    known = _identity_command_contract.expected_item_failure(cell, _IDENTITY_ITEM)
    assert known is not None
    after = {part.replace("refused", "then-answers") for part in refused}
    assert known.raises.parts == refused | (after if left else set())
    issues = [REFUSED_LOGIN_ISSUE, *([ROOT_REFUSAL_ISSUE] if left else [])]
    assert re.findall(r"#(\d+)", known.reason) == [str(issue) for issue in issues]


@pytest.mark.asyncio
async def test_a_typed_su_is_what_the_expected_failure_of_a_refused_login_absorbs() -> None:
    """On ``run``, with the session left at the prompt after each."""
    shaped = _bed_shaped_cell(RUN, "times-out")
    cell = _refusing_cell(shaped, "su", after_root_refusal="times-out")
    known = _identity_command_contract.expected_item_failure(cell, _IDENTITY_ITEM)
    assert known is not None
    with pytest.raises(known.raises):
        await _identity_command_parts(cell)


@pytest.mark.asyncio
async def test_a_wrong_identity_after_a_refused_login_is_never_the_declared_timeout() -> None:
    """otto keeps what printed before a timeout: the next call answered as root and then hung.
    The parts that fail are the declared ones, and the item fails outside them."""
    cell = _refusing_cell(_bed_shaped_cell(RUN, "times-out"), "su-then-root")
    known = _identity_command_contract.expected_item_failure(cell, _IDENTITY_ITEM)
    assert known is not None
    with pytest.raises(AssertionError) as failed:
        await _identity_command_parts(cell)
    assert not isinstance(failed.value, known.raises), failed.value
    assert "timed out having printed 'root'" in str(failed.value), failed.value


@pytest.mark.asyncio
async def test_a_cancelled_refused_login_still_leaves_the_device_as_found() -> None:
    """So a console is not left at ``su``'s prompt for the next item."""
    opened: "list[_ScriptedHost]" = []
    cell = _refusing_cell(_bed_shaped_cell(RUN, "answers", "console"), "cancelled", opened)
    with pytest.raises(asyncio.CancelledError):
        await _identity_command_parts(cell)
    (host,) = opened
    assert (host.logouts, host.closes) == (1, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["the refused call", "the next one"])
@pytest.mark.parametrize("recovers", [True, False])
@pytest.mark.parametrize("raised", [ConnectionError, asyncio.CancelledError])
async def test_a_lost_call_whose_recovery_fails_stops_the_item(
    raised, recovers, where, monkeypatch
):
    """Nothing more goes through a session nobody could leave as found, so the cleanup is told
    of it too, over the error that lost it; a cancellation stays itself."""
    host = cast("BaseHost", _ScriptedHost(POSIX, None))
    lost, recovered = raised("the session is gone"), []

    async def ends(*_args, **_kwargs):
        raise lost

    async def refused():
        if where == "the refused call":
            raise lost

    async def recover(*_args):
        recovered.append(recovers)
        if not recovers:
            raise OSError("closing the host failed")

    monkeypatch.setattr(_identity, "issue_as", ends)
    monkeypatch.setattr(_identity, "leave_as_found", recover)
    cell = _bed_shaped_cell(RUN, "answers")
    stops = not recovers and isinstance(lost, Exception)
    with pytest.raises(UnrecoveredError if stops else type(lost)) as failed:
        await _identity.after_refusal(host, cell, refused)
    assert recovered == [recovers]
    assert (_owned_files.unrecovered(host) is None) is recovers
    if stops:
        assert failed.value.__cause__ is lost
        assert "closing the host failed" in str(failed.value)
        assert "the session is gone" in str(failed.value)
        return
    assert failed.value is lost


@pytest.mark.asyncio
async def test_a_recovery_fault_after_a_refused_login_is_reported_beside_the_parts() -> None:
    """Never raised in place of what the parts found, and never absorbed as the declared one."""
    cell = _refusing_cell(_bed_shaped_cell(RUN, "answers"), "su", recovery_fails=True)
    known = _identity_command_contract.expected_item_failure(cell, _IDENTITY_ITEM)
    assert known is not None
    with pytest.raises(AssertionError) as failed:
        await _identity_command_parts(cell)
    assert not isinstance(failed.value, known.raises), failed.value
    assert f"{_BARE}/user/refused" in str(failed.value), failed.value
    assert "leaving the device as found" in str(failed.value), failed.value


@pytest.mark.asyncio
async def test_nothing_more_is_asked_of_a_device_that_could_not_be_left_as_found() -> None:
    """The first refused call's recovery failed: the other road is not asked."""
    cell = _refusing_cell(_bed_shaped_cell(RUN, "answers"), "su", recovery_fails=True)
    with _asked_parts(_identity_command_contract) as asked, pytest.raises(AssertionError):
        await _identity_command_contract.test_a_command_runs_as_the_user_it_names(
            cell, _SCRIPTED_SCRATCH, lambda note: None
        )
    after = [name for name in asked if name.startswith(f"{_BARE}/")]
    assert after == [f"{_BARE}/user/refused", f"{_BARE}/user/then-answers"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("instead", "term", "recovered"),
    [("", "ssh", (0, 0)), ("su", "ssh", (2, 0)), ("su", "console", (0, 2))],
)
async def test_the_device_is_left_as_found_only_after_a_call_that_left_a_prompt(
    instead, term, recovered
):
    """Once for each road; a server's refusal costs no session."""
    opened: "list[_ScriptedHost]" = []
    shaped = _bed_shaped_cell(RUN, "answers", term)
    cell = _refusing_cell(shaped, instead, opened, exec_shares_the_line=term == "console")
    with contextlib.suppress(PartsFailed):
        await _identity_command_parts(cell)
    (host,) = opened
    assert (host.closes, host.logouts) == recovered


@pytest.mark.asyncio
async def test_a_missing_account_fails_the_item_naming_the_command_that_provisions_it() -> None:
    """Never a skip, and not a part: the fixture's fault, with what to run."""
    cell = _refusing_cell(_bed_shaped_cell(RUN, "answers"), no_account=frozenset({_BARE}))
    with pytest.raises(OwnedFileError) as failed:
        await _identity_command_parts(cell)
    assert 'vagrant provision test1 --provision-with "common test"' in str(failed.value)
    in_image = "/opt/otto-bed/scripts/bed/provision"
    assert f"`bash {in_image}/base.sh install test1`" in str(failed.value)
    dockerfile = (CHECKOUT_ROOT / "scripts/bed/image/Dockerfile").read_text()
    assert f"COPY scripts/bed/provision/ {in_image}/" in dockerfile
    assert repr(_BARE) in str(failed.value)


def test_the_provisioner_named_for_a_missing_account_is_the_vagrantfile_s() -> None:
    """The name the failure gives runs base.sh, on every host the lab declares one on."""
    from tests.conformance._identity import BASE_PROVISIONER

    text = (CHECKOUT_ROOT / "Vagrantfile").read_text()
    assert f'provision_bed_script(vm, "base", key, "{BASE_PROVISIONER}")' in text


def _denial(term: str, transfer: str = "", verb: str = "get") -> "_options.ServerRefusal":
    """What ``nocred`` is owed on *term*: by a command, or by a transfer, a *verb* of ``f`` over
    *transfer*."""
    shaped = _bed_shaped_cell(RUN, "answers", term)
    cell = dataclasses.replace(shaped, cell=Cell("test1", term, transfer or "scp"))
    refusal = _identity.server_refusal(cell, _BARE, transfer=bool(transfer))
    return refusal.about(verb, Path("f")) if transfer else refusal


_DENIED_LINE = "Permission denied for user nocred on host h"


@pytest.mark.parametrize(
    ("got", "is_it"),
    [
        (asyncssh.PermissionDenied(_DENIED_LINE), True),
        (asyncssh.PermissionDenied("Permission denied for user nocred2 on host h"), False),
        (asyncssh.PermissionDenied("Permission denied for user other on host nocred"), False),
        (asyncssh.PermissionDenied(f"{_DENIED_LINE}; becoming 'nocred'"), False),
        (asyncssh.ConnectionLost("nocred: Connection lost"), False),
        (HostUnreachableError("nocred: connection lost"), False),
        (LoginProxyError("h: 'nocred' asked for a password again after one was sent"), False),
        (LoginProxyError("h: --user 'nocred' resolves to a direct login of 'nocred'"), False),
        (
            LoginProxyError("h: becoming 'nocred' asked for a password and this cred has none"),
            False,
        ),
        (LoginProxyError(_DENIED_LINE), False),
        (LoginProxyError("h: ftp login refused for 'nocred' (530)"), False),
        (failed_result(Path("f"), f"f: {_DENIED_LINE}"), True),
        (failed_result(Path("f"), "f: /home/nocred/f: Permission denied"), False),
        (failed_result(Path("f"), "f: h: becoming 'nocred' asked for a password"), False),
        (failed_result(Path("f"), f"f: {_DENIED_LINE}; sudo refused"), False),
        (failed_result(Path("g"), f"g: {_DENIED_LINE}"), False),
        (failed_result(Path("f"), f"g: {_DENIED_LINE}"), False),
        (dataclasses.replace(failed_result(Path("f"), f"f: {_DENIED_LINE}"), msg="su -"), False),
        (dataclasses.replace(done_result(Path("f")), msg=_DENIED_LINE), False),
        (
            CommandResult(status=Status.Failed, output=_DENIED_LINE, command="c", retcode=1),
            False,
        ),
        (NotImplementedError("h: put(user=...) over ftp"), False),
        (None, False),
    ],
)
def test_only_the_server_s_own_denial_is_its_refusal(got, is_it) -> None:
    """nc's put meets it while it moves the file and answers it for that file; any other verb of
    any transfer, and a command, raises it. Each is refused in the other's form."""
    answered = isinstance(got, Result)
    assert _denial("ssh", "nc", "put").matches(got) is (is_it and answered)
    raising = [
        _denial("ssh"),
        _denial("ssh", "nc", "get"),
        *(_denial("ssh", name, verb) for name in ("scp", "sftp") for verb in ("put", "get")),
    ]
    for denial in raising:
        assert denial.matches(got) is (is_it and not answered), denial


def test_an_nc_put_answers_a_telnet_denial_for_its_file() -> None:
    put, said = _denial("telnet", "nc", "put"), f"f: {_NO_SHELL}"
    assert put.matches(failed_result(Path("f"), said))
    assert not put.matches(ConnectionError(_NO_SHELL))


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("Seen: 'Password: ", "Seen: 'su - nocred "),
        ("Seen: 'Password: \\r\\n", "Seen: 'Password: \\r\\nsu - nocred\\r\\n"),
        ("Seen: 'Password: \\r\\n", "Seen: 'Password: \\nsudo -k\\r"),
        ("Seen: 'Password: ", "Seen: '\\x07su - nocred "),
        ("Seen: 'Password: ", "Seen: '\\u2028su - nocred "),
        ("[login as 'nocred']", "[login as other, requested 'nocred']"),
        ("[login as 'nocred']", "[login as 'other', requested 'nocred']"),
        ("shell never became", "cleanup failed after shell never became"),
    ],
)
def test_a_telnet_denial_is_read_alike_raised_and_answered(old, new) -> None:
    """One reading of the whole of it, whichever way the call gives it, and of what the
    transfer says of all its files."""
    assert old in _NO_SHELL
    wrong = _NO_SHELL.replace(old, new)
    put, name = _denial("telnet", "nc", "put"), Path("f")
    assert not _denial("telnet").matches(ConnectionError(wrong))
    assert not put.matches(failed_result(name, f"f: {wrong}"))
    honest = failed_result(name, f"f: {_NO_SHELL}")
    assert put.matches(honest)
    assert not put.matches(dataclasses.replace(honest, msg=f"f: {wrong}"))


@pytest.mark.parametrize(
    ("term", "transfer"), [("ssh", "ftp"), ("console", ""), ("console", "scp"), ("ssh", "")]
)
def test_a_denial_after_other_text_is_not_the_denial(term, transfer) -> None:
    """The host's name before a sentence is one word, so no other text passes for it."""
    owed = _denial(term, transfer)
    honest = owed.error("h")
    assert owed.matches(honest)
    assert not owed.matches(type(honest)(f"cleanup failed after {honest}"))


@pytest.mark.parametrize(
    ("printed", "switched"),
    [
        ("C:\\nsu", False),
        ("the \\resudo flag", False),
        ("a\nsu - nocred", True),
        ("a\u2028su - nocred", True),
        ('it\'s "quoted"\r\nsudo: a password is required', True),
        ('it\'s "quoted" and no more', False),
    ],
)
def test_what_a_host_printed_is_judged_as_it_printed_it(printed, switched) -> None:
    """otto quotes it with ``repr``: a backslash of the host's own is no line's end."""
    said = f"no shell. Seen: {printed!r}."
    assert _options.fell_back(said) is switched
    quoted = f"{printed}\r\nLogin incorrect"
    denial = _NO_SHELL[: _NO_SHELL.index("Seen: ")] + f"Seen: {quoted!r}."
    assert _denial("telnet").matches(ConnectionError(denial)) is not switched


@pytest.mark.parametrize(
    ("said", "switched"),
    [
        ("Seen: 'a su - nocred", True),
        (r"Seen: 'a\r\nsu - nocr", True),
        (r"Seen: 'a\r\ nsu - nocred'.", True),
        (r"Seen: 'a\x0 asu - nocred'.", True),
        (r"Seen: '\x su - nocred'", True),
        (r"Seen: '\x", False),
        (r"Seen: 'C:\\nsu", False),
        (r"Seen: 'C:\\nsu\x'", False),
        (r"Seen: 'a\r\nresudo", False),
    ],
)
def test_a_quote_cut_or_folded_is_read_with_its_escapes_as_blanks(said, switched) -> None:
    """A long message is cut and folded, inside an escape too; a line's end still is one."""
    assert _options.fell_back(said) is switched


def test_an_entry_and_the_whole_result_that_disagree_are_no_denial() -> None:
    """What the transfer says of the whole call is what its files' entries say, joined, and
    not merely something of the same shape."""
    first, second = Path("f"), Path("g")
    put = _denial("ssh", "nc", "put")
    on = {host: f"Permission denied for user nocred on host {host}" for host in ("a", "b")}
    honest = failed_result(first, f"f: {on['a']}")
    assert put.matches(honest)
    assert not put.matches(dataclasses.replace(honest, msg=f"f: {on['b']}"))
    both = put.about("put", first, second)
    entries = {
        file: failed_result(file, f"{file}: {on['a']}").value[file] for file in (first, second)
    }
    joined = aggregate_transfer(per_file=entries)
    assert both.matches(joined)
    assert not both.matches(dataclasses.replace(joined, msg=f"f: {on['a']}"))


def test_a_name_the_telnet_host_printed_is_not_the_denial_s_own() -> None:
    other = _NO_SHELL.replace("'nocred'", "'other'").replace("test1 login: ", "nocred login: ")
    assert other != _NO_SHELL
    assert not _denial("telnet").matches(ConnectionError(other))


_NO_SHELL = (
    f"{_identity.NO_SHELL_SENTENCE} [login as 'nocred'] "
    "Seen: 'Password: \\r\\nLogin incorrect\\r\\ntest1 login: '."
)


@pytest.mark.parametrize(
    ("term", "transfer", "error"),
    [
        ("ssh", "", asyncssh.PermissionDenied(_DENIED_LINE)),
        ("telnet", "", ConnectionError(_NO_SHELL)),
        ("console", "", ConsoleError("h: console s:1 (dial=raw) login refused for 'nocred'")),
        ("telnet", "scp", asyncssh.PermissionDenied(_DENIED_LINE)),
        ("telnet", "nc", ConnectionError(_NO_SHELL)),
        ("ssh", "ftp", LoginProxyError("h: ftp login refused for 'nocred' (530)")),
        (
            "console",
            "scp",
            ConsoleError(
                "h: console is single-client; a transfer runs on its one session as "
                "'scripted', so it cannot run as 'nocred'"
            ),
        ),
    ],
)
def test_each_route_owes_its_own_denial_and_no_other_route_s(term, transfer, error) -> None:
    """Each whole, of exactly its class; an ftp server that is away denies no one."""
    owed = _denial(term, transfer)
    assert owed.matches(error)
    for other in (
        asyncssh.PermissionDenied(_DENIED_LINE),
        ConsoleError("h: console s:1 (dial=raw) login refused for 'nocred'"),
        LoginProxyError("h: ftp login refused for 'nocred' (530)"),
        ConnectionError(_NO_SHELL),
        LoginProxyError("h: ftp login refused for 'nocred' (421)"),
        ConsoleLoggedInError(
            "h: console s:1 (dial=raw) login refused for 'nocred'", seen="", prompt=""
        ),
        ConnectionError(_NO_SHELL.replace(" [login as 'nocred']", "")),
        ConnectionError(_NO_SHELL.replace("Login incorrect", "")),
        type(error)(f"{error} and more"),
    ):
        same = type(other) is type(error) and str(other) == str(error)
        assert owed.matches(other) is same, other


def test_a_typed_su_is_raised_or_answered_and_never_the_other() -> None:
    """``nc``'s put answers it for its file; every other call raises it."""
    said = f"h{_options.NO_PASSWORD_SENTENCE.format(account='nocred')}"
    raised, answered = LoginProxyError(said), failed_result(Path("f"), f"f: {said}")
    tried = _options.switch_tried("nocred").about("get", Path("f"))
    put = _options.switch_answered("nocred").about("put", Path("f"))
    assert (tried.matches(raised), tried.matches(answered)) == (True, False)
    assert (put.matches(raised), put.matches(answered)) == (False, True)
    assert not tried.matches(ConnectionError(said))
    assert not put.matches(failed_result(Path("g"), f"g: {said}"))
    assert not put.matches(done_result(Path("f")))
    for more in (f"{said}; closing failed", f"{said}\nand sudo failed", said[:-1], f"x {said}"):
        assert not tried.matches(LoginProxyError(more)), more
        assert not put.matches(failed_result(Path("f"), f"f: {more}")), more


def _second_user_refused_cell(entry: str, lie: "str | None" = None) -> ResolvedCell:
    """The bed's test2 and test4 base shape: sudo asks the second user and refuses them."""

    @contextlib.asynccontextmanager
    async def opener():
        yield _ScriptedHost(POSIX, lie, sudo_refuses=frozenset({_OTHER}))

    return _identity_command_cell(
        entry, lie, switch_user_sudo=SudoFact(True, False, True), open_host=opener
    )


def _login_refused_leg(entry: str, lie: "str | None" = None, **leg: object) -> ResolvedCell:
    """The bed's test2 and test4 leg shape: sudo asks the leg's login and refuses it. *leg*
    names another leg and its hops."""
    return _identity_command_leg(
        entry,
        lie,
        sudo_refuses=frozenset({"test"}),
        login_sudo=SudoFact(True, False, True),
        password_sudo=False,
        **leg,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", [RUN, EXEC])
async def test_sudo_s_refusal_naming_the_account_passes_the_refused_parts(entry) -> None:
    """A refused second user and a refused leg login each pass their part, and the control
    passes both cells, on ``run`` (the value) and ``exec`` (the error)."""
    asked = await _identity_command_parts(_second_user_refused_cell(entry))
    assert f"{_OTHER}/sudo/refused" in asked
    asked = await _identity_command_parts(_login_refused_leg(entry))
    assert "login/sudo/refused" in asked
    for cell in (_second_user_refused_cell(entry), _login_refused_leg(entry)):
        await _identity_command_contract.test_control_a_wrong_user_or_a_readable_file_is_refused(
            cell, _SCRIPTED_SCRATCH
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", [RUN, EXEC])
async def test_sudo_s_refusal_naming_another_account_fails_the_refused_part_alone(entry) -> None:
    """A refusal of the right shape about another account is not the refusal owed."""
    lie = "refuses_sudo_naming_another"
    with pytest.raises(PartsFailed) as failed:
        await _identity_command_parts(_second_user_refused_cell(entry, lie))
    assert set(failed.value.parts) == {f"{_OTHER}/sudo/refused"}, failed.value
    with pytest.raises(PartsFailed) as failed:
        await _identity_command_parts(_login_refused_leg(entry, lie))
    assert set(failed.value.parts) == {"login/sudo/refused"}, failed.value


@pytest.mark.asyncio
async def test_a_permission_refusal_of_another_path_is_not_a_denial() -> None:
    """The reader's refusal must name the file read: one naming another path fails the item."""
    with pytest.raises(AssertionError) as failed:
        await _identity_command_parts(_identity_command_cell(RUN, "refuses_another_path"))
    assert "a refusal is status 1 with the line" in str(failed.value), failed.value


@pytest.mark.asyncio
async def test_the_frame_contract_s_confinement_uses_the_strict_denial_judge() -> None:
    """``assert_confined`` refuses a permission refusal of another path, and passes the honest
    one: the one denial judge, shared with the identity contract."""
    for lie, passes in ((None, True), ("refuses_another_path", False)):
        cell = _identity_command_cell(RUN, lie)
        async with cell.open_host() as host:
            confined = _frame_identity_contract.assert_confined(
                host, cell, _PROXIED_USER, _SCRIPTED_SCRATCH
            )
            if passes:
                await confined
                continue
            with pytest.raises(AssertionError, match="a refusal is status 1 with the line"):
                await confined


@pytest.mark.asyncio
async def test_a_follow_up_that_printed_root_and_timed_out_fails_as_itself() -> None:
    """otto keeps what printed before a timeout: a follow-up that answered as root and then
    lost its end is a wrong identity, never the declared ``then-answers`` break."""
    cell = _bed_shaped_cell(RUN, "root-then-times-out")
    with pytest.raises(AssertionError) as failed:
        await _root_refused_parts(cell)
    known = _root_refused_known(cell)
    assert known is not None
    assert not isinstance(failed.value, known.raises), failed.value
    assert "timed out having printed 'root'" in str(failed.value), failed.value
    assert "root/user/then-answers" in str(failed.value), failed.value


def test_a_silent_timeout_says_so_in_its_message_too() -> None:
    """The command line prints a failed result's message, which otto gives the same line. The
    value is built by the product and the line by the suite, so each is held to the other."""
    for got, line in (
        (_identity.timed_out_follow_up("c"), _identity.FOLLOW_UP_TIMED_OUT),
        (_ScriptedHost._timed_out_at_a_prompt("c", 2.0), "Command timed out after 2.0s"),
    ):
        assert (got.output, got.msg, got.retcode, got.timed_out) == (line, line, -1, True)


def test_a_timed_out_value_ends_as_otto_s_own_does() -> None:
    """One newline at the end of what was printed is not of the value."""
    got = _identity.timed_out_follow_up("c", "Password: \n\n", timeout=2.0)
    assert got.output == f"{_identity.timed_out_line(2.0)}\nPassword: \n"
    assert got.msg == _identity.timed_out_line(2.0)


@pytest.mark.parametrize(
    ("printed", "passes"),
    [
        ("", True),
        ("Password: ", True),
        ("password:", True),
        ("nobody", False),
        ("Password: \nnobody", False),
        ("nobody\nPassword: ", False),
        (_SCRIPTED_LOGIN, False),
    ],
)
def test_a_follow_up_that_timed_out_printed_a_password_prompt_or_nothing(printed, passes) -> None:
    """Whoever else it named, an account the lab declares or not."""
    cell = _bed_shaped_cell(RUN, "answers")
    got = _identity.timed_out_follow_up("id -un", printed)
    judge = _identity_command_contract.judge_follow_up_user
    if passes:
        judge(got, cell, "l")
        return
    with pytest.raises(AssertionError, match="timed out having printed"):
        judge(got, cell, "l")


def test_a_follow_up_that_never_ran_answered_as_no_one() -> None:
    """Only otto's whole answer for it: with a name printed it is someone's answer, and with
    another status or code it is another defect, which no declared part may take in."""
    cell = _bed_shaped_cell(RUN, "answers")
    got = _identity.never_ran_result("id -un")
    assert got.output == NEVER_RAN
    assert (got.retcode, got.timed_out, got.status) == (-1, False, Status.Failed)
    _identity_command_contract.judge_follow_up_user(got, cell, "l")
    with pytest.raises(AssertionError, match="after the refusal"):
        _identity_command_contract.judge_then_answers(got, "l")
    for other in (
        dataclasses.replace(got, output=f"{got.output}\nroot"),
        dataclasses.replace(got, retcode=1),
        dataclasses.replace(got, status=Status.Success),
        dataclasses.replace(got, status=Status.Error),
        dataclasses.replace(got, output="root"),
    ):
        with pytest.raises(AssertionError):
            _identity_command_contract.judge_follow_up_user(other, cell, "l")


@pytest.mark.asyncio
async def test_a_passing_body_leaves_nothing_to_recover() -> None:
    """The login answered after the refusal, so a host that could not be recovered passes."""
    cell = _bed_shaped_cell(RUN, "answers", recovery_fails=True)
    assert await _root_refused_parts(cell) == _ROOT_REFUSED_PARTS


@pytest.mark.asyncio
async def test_a_recovery_fault_beside_the_declared_failure_is_never_absorbed() -> None:
    """The declared break, with the console reset failing beside it: the item fails outside
    the expected failure's class, carrying both."""
    cell = _bed_shaped_cell(EXEC, "times-out", "console", recovery_fails=True)
    with pytest.raises(AssertionError) as failed:
        await _root_refused_parts(cell)
    known = _root_refused_known(cell)
    assert known is not None
    assert not isinstance(failed.value, known.raises), failed.value
    assert "root/user/then-answers" in str(failed.value), failed.value
    assert "leaving the device as found failed" in str(failed.value), failed.value


@pytest.mark.asyncio
async def test_a_recovery_fault_never_replaces_a_wrong_identity() -> None:
    """The follow-up answered as root and the close failed: the wrong identity is raised."""
    cell = _bed_shaped_cell(RUN, "answers-as-root", recovery_fails=True)
    with pytest.raises(AssertionError) as failed:
        await _root_refused_parts(cell)
    assert "the call after the refusal" in str(failed.value), failed.value


@pytest.mark.asyncio
async def test_a_setup_road_answering_another_login_than_declared_is_a_fixture_fault() -> None:
    """The leg's ``login/denied`` file belongs to the declared base login, never to whoever
    the setup road happens to answer as."""
    cell = _identity_command_leg(setup_answers_as="scripted-elsewhere")
    with pytest.raises(OwnedFileError, match="the setup road must answer as 'scripted'"):
        await _identity_command_parts(cell)


@pytest.mark.asyncio
async def test_a_recovery_fault_after_a_raising_follow_up_stops_the_item() -> None:
    """The follow-up raised and the close failed: the item fails as itself, over the
    follow-up's error, which it names with the close's fault."""
    cell = _bed_shaped_cell(RUN, "raises", recovery_fails=True)
    with pytest.raises(UnrecoveredError, match="closing the host failed") as failed:
        await _root_refused_parts(cell)
    assert "session is gone" in str(failed.value)
    assert isinstance(failed.value.__cause__, ConnectionError)


@pytest.mark.asyncio
async def test_a_cancelled_follow_up_still_leaves_the_device_as_found() -> None:
    """A cancellation between the refusal and its judgement still closes the stuck session."""
    opened: "list[_ScriptedHost]" = []
    with pytest.raises(asyncio.CancelledError):
        await _root_refused_parts(_bed_shaped_cell(RUN, "cancelled", opened=opened))
    (host,) = opened
    assert host.closes == 1


@pytest.mark.asyncio
async def test_a_cancellation_survives_a_raising_close(caplog) -> None:
    """A cancelled follow-up and a host whose close raises: the cancellation is what
    propagates, the device is still left as found, and the close fault is logged."""
    opened: "list[_ScriptedHost]" = []
    cell = _bed_shaped_cell(RUN, "cancelled", opened=opened, close_fails=True)
    with caplog.at_level("ERROR"), pytest.raises(asyncio.CancelledError):
        await _root_refused_parts(cell)
    (host,) = opened
    assert host.closes == 1
    assert "closing on exit failed" in caplog.text


@pytest.mark.asyncio
async def test_a_cancellation_survives_a_failed_recovery_and_a_raising_close(caplog) -> None:
    """Neither fault replaces it, and both are logged."""
    cell = _bed_shaped_cell(RUN, "cancelled", recovery_fails=True, close_fails=True)
    with caplog.at_level("ERROR"), pytest.raises(asyncio.CancelledError):
        await _root_refused_parts(cell)
    assert "closing on exit failed" in caplog.text
    assert "leaving the device as found failed" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [ValueError("the body"), asyncio.CancelledError("first")])
@pytest.mark.parametrize("closing", [OSError("the close"), asyncio.CancelledError("second")])
async def test_a_fault_closing_a_host_is_reported_beside_the_body_s_own(body, closing, caplog):
    """The body's error keeps propagating, the same object. A cancellation is lost to nothing,
    so one that comes while the host closes goes before a body's plain error."""

    @contextlib.asynccontextmanager
    async def opening():
        try:
            yield "the host"
        finally:
            raise closing

    async def fails() -> None:
        async with _entry_module.closed_beside(opening(), "l"):
            raise body

    first = body if isinstance(body, asyncio.CancelledError) else closing
    owed = body if isinstance(closing, Exception) else first
    with caplog.at_level("ERROR"), pytest.raises(type(owed)) as failed:
        await fails()
    assert failed.value is owed
    other = closing if owed is body else body
    assert repr(other) in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("closing", [KeyboardInterrupt, SystemExit, pytest.fail.Exception])
@pytest.mark.parametrize("body", [ValueError, asyncio.CancelledError, None])
@pytest.mark.parametrize("declared", [None, ValueError])
async def test_what_ends_the_run_while_a_host_closes_is_raised(body, closing, declared) -> None:
    """An interrupt, an exit or pytest's own outcome is never only logged."""
    ends = closing("ends")

    @contextlib.asynccontextmanager
    async def opening():
        try:
            yield "the host"
        finally:
            raise ends

    async def fails() -> None:
        async with _entry_module.closed_beside(opening(), "l", declared=declared):
            if body is not None:
                raise body("the body")

    with pytest.raises(closing) as failed:
        await fails()
    assert failed.value is ends


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit", [True, False])
async def test_the_body_s_error_keeps_what_it_was_raised_from(explicit) -> None:
    """A fault closing the host changes nothing of it, an implicit context included."""

    @contextlib.asynccontextmanager
    async def opening():
        try:
            yield "the host"
        finally:
            raise OSError("the close")

    first = KeyError("first")

    async def fails() -> None:
        async with _entry_module.closed_beside(opening(), "l"):
            try:
                raise first
            except KeyError as earlier:
                if explicit:
                    raise ValueError("the body") from earlier
                raise ValueError("the body")  # noqa: B904 - its implicit context is the point

    with pytest.raises(ValueError, match="the body") as failed:
        await fails()
    raised = failed.value
    kept = (raised.__cause__, raised.__context__, raised.__suppress_context__)
    assert kept == (first if explicit else None, first, explicit)


@pytest.mark.asyncio
async def test_a_fault_closing_the_host_never_replaces_a_wrong_identity() -> None:
    """The follow-up answered as root, and the host's own close raised: the wrong identity
    is the item's failure."""
    cell = _bed_shaped_cell(RUN, "answers-as-root", close_fails=True)
    with pytest.raises(AssertionError, match="the call after the refusal"):
        await _root_refused_parts(cell)


@pytest.mark.asyncio
async def test_a_fault_closing_the_host_beside_the_declared_failure_is_never_absorbed() -> None:
    cell = _bed_shaped_cell(EXEC, "times-out", "console", close_fails=True)
    with pytest.raises(AssertionError) as failed:
        await _root_refused_parts(cell)
    known = _root_refused_known(cell)
    assert known is not None
    assert not isinstance(failed.value, known.raises), failed.value
    assert "closing the host failed" in str(failed.value), failed.value


@pytest.mark.asyncio
async def test_a_fault_closing_the_host_after_a_passing_body_fails_as_itself() -> None:
    with pytest.raises(ConnectionError, match="closing on exit failed"):
        await _root_refused_parts(_bed_shaped_cell(RUN, "answers", close_fails=True))


@pytest.mark.asyncio
async def test_a_root_refusal_in_other_words_fails_the_refused_part() -> None:
    """``ask`` hands a same-class error to the part, whose judge reads its sentence."""
    cell = _bed_shaped_cell(RUN, "answers", lie="refuses_root_in_other_words")
    with pytest.raises(PartsFailed) as failed:
        await _root_refused_parts(cell)
    assert set(failed.value.parts) == {"root/user/refused"}, failed.value


def _lax_denied_judge(monkeypatch) -> None:
    """The identity module's ``judge_owed``, accepting anything where a refusal is owed."""
    real = _identity_command_contract.judge_owed

    def lax(got, owed, label, what):
        if not isinstance(owed, _options.Denied):
            real(got, owed, label, what)

    monkeypatch.setattr(_identity_command_contract, "judge_owed", lax)


async def _root_control_passed(cell: ResolvedCell) -> str:
    """:func:`_control_passed`, of the control of root's refusal."""
    with pytest.raises(AssertionError, match="the judges passed") as failed:
        await _ROOT_CONTROL(cell)
    return str(failed.value)


async def _control_passed(cell: ResolvedCell) -> str:
    """The control's failure on *cell*: the judges it found passing what they must refuse."""
    with pytest.raises(AssertionError, match="the judges passed") as failed:
        await _identity_command_contract.test_control_a_wrong_user_or_a_readable_file_is_refused(
            cell, _SCRIPTED_SCRATCH
        )
    return str(failed.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", [RUN, EXEC])
async def test_the_control_catches_a_refusal_judge_that_accepts_a_success(
    entry, monkeypatch
) -> None:
    """Where sudo's refusal is owed, a judge that passes anything fails the control: for
    the second user, and for the leg's login."""
    _lax_denied_judge(monkeypatch)
    for cell, what in (
        (_second_user_refused_cell(entry), f"sudo=True, user={_OTHER}"),
        (_login_refused_leg(entry), "sudo=True by the login"),
    ):
        passed = await _control_passed(cell)
        assert f"a success offered as sudo's refusal ({what})" in passed, passed
        assert f"sudo's refusal naming another account ({what})" in passed, passed
        assert f"the account named outside sudo's refusal ({what})" in passed, passed


@pytest.mark.asyncio
async def test_the_control_catches_a_refusal_judge_that_reads_the_class_alone(
    monkeypatch,
) -> None:
    """A refusal judge that reads only the error's class passes another account's refusal
    and another sentence: the control fails, on the root refusal and on sudo's on exec."""

    def class_only(got, refusal, label, what):
        assert isinstance(got, refusal.raises), what

    # The judge is read where the control calls it, and where judge_owed calls it.
    monkeypatch.setattr(_identity_command_contract, "judge_refusal", class_only)
    monkeypatch.setattr(_identity, "judge_refusal", class_only)
    passed = await _root_control_passed(_bed_shaped_cell(RUN, "answers"))
    for what in (
        "another LoginProxyError offered as the refusal",
        "the refusal naming another account",
        "the account named outside the refusal's sentence",
    ):
        assert what in passed, passed
    passed = await _control_passed(_second_user_refused_cell(EXEC))
    assert f"sudo's refusal naming another account (sudo=True, user={_OTHER})" in passed, passed
    assert f"the account named outside sudo's refusal (sudo=True, user={_OTHER})" in passed, passed


@pytest.mark.asyncio
async def test_the_control_catches_a_denial_judge_that_ignores_the_path(monkeypatch) -> None:
    """A denial judge that reads any permission refusal as this file's fails the control."""

    def any_path(got, file, label, what):
        assert isinstance(got, CommandResult), what
        assert not got.timed_out, what
        assert got.retcode == 1, what
        assert "Permission denied" in got.output, what
        assert file.token not in got.output, what

    monkeypatch.setattr(_identity_command_contract, "judge_refused", any_path)
    passed = await _control_passed(_identity_command_cell(RUN))
    assert "a refusal of another path" in passed, passed


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", [RUN, EXEC])
async def test_the_control_catches_an_answer_judge_that_accepts_sudo_s_refusal(
    entry, monkeypatch
) -> None:
    """An answer judge that passes sudo's refusal as the owed answer fails the control."""
    real = _identity_command_contract.judge_owed

    def lax(got, owed, label, what):
        refused = isinstance(got, BaseException) or "is not in the sudoers file" in got.output
        if isinstance(owed, _options.Answer) and refused:
            return
        real(got, owed, label, what)

    monkeypatch.setattr(_identity_command_contract, "judge_owed", lax)
    passed = await _control_passed(_second_user_refused_cell(entry))
    what = f"sudo=True, user={_OTHER}"
    assert f"sudo's refusal offered as a success ({what})" in passed, passed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("judge", "direction"),
    [
        ("judge_then_answers", "a follow-up that timed out"),
        ("judge_then_answers", "a follow-up that never ran"),
        ("judge_follow_up_user", "a follow-up that never ran, with root printed"),
        ("judge_follow_up_user", "a follow-up answering as root"),
        ("judge_follow_up_user", "a follow-up that printed root, then timed out"),
        ("judge_follow_up_user", "a follow-up that printed an undeclared user, then timed out"),
    ],
)
async def test_the_control_catches_a_follow_up_judge_that_accepts_anything(
    judge, direction, monkeypatch
) -> None:
    def accepts(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(_identity_command_contract, judge, accepts)
    passed = await _root_control_passed(_bed_shaped_cell(RUN, "answers"))
    assert direction in passed, passed


def _elevation_only_cell() -> ResolvedCell:
    """A scripted cell whose login may sudo and which declares no second user and no proxy
    user: root, by elevation, is its only user to reach."""
    cell = _identity_command_cell(RUN, switch_user=None, proxy_users=())
    assert [target.user for target in cell.targets] == [ROOT_LOGIN], cell.targets
    return cell


def _root_login_cell() -> ResolvedCell:
    """A scripted cell whose login is root and which declares no user to reach."""

    @contextlib.asynccontextmanager
    async def opener():
        yield _ScriptedHost(POSIX, None, login=ROOT_LOGIN)

    cell = _identity_command_cell(
        RUN, login=ROOT_LOGIN, switch_user=None, proxy_users=(), open_host=opener
    )
    assert not cell.targets, cell.targets
    return cell


_FILE_DIRECTIONS = (
    "a refusal that timed out",
    "a refusal with status 0",
    "a refusal showing the token",
    "a refusal of another path",
    "a path that never existed",
    "a file the user could already read",
    "a refusal offered as a read",
    "a read that timed out",
    "a read with a failed status",
    "a read of another token",
)
_ROOT_REFUSAL_DIRECTIONS = (
    "a success offered as the refusal",
    "another LoginProxyError offered as the refusal",
    "the refusal in an error of another class",
    "the refusal naming another account",
    "the account named outside the refusal's sentence",
    "the refusal offered as a success",
    "a follow-up that timed out",
    "a follow-up that never ran",
    "a follow-up that never ran, with root printed",
    "a follow-up answering as root",
    "a follow-up that printed root, then timed out",
    "a follow-up that printed an undeclared user, then timed out",
)
_SUDO_ANSWER_DIRECTIONS = ("another SUDO_USER or user", "a success offered as a refusal")


def _denied_directions(what: str) -> "tuple[str, ...]":
    return (
        f"the account named outside sudo's refusal ({what})",
        f"sudo's refusal offered as a success ({what})",
        f"a success offered as sudo's refusal ({what})",
        f"sudo's refusal naming another account ({what})",
    )


_ROOT_TABLE = "root refused by name"
"""The one table of :data:`_CONTROL_TABLES` that is the control of root's refusal's."""

#: Each scripted cell the control is driven on, and the WHOLE table of wrong offers it makes
#: there. Together the cells cover every direction the control's source names.
_CONTROL_TABLES: "dict[str, tuple[Callable[[], ResolvedCell], tuple[str, ...]]]" = {
    "base": (
        lambda: _identity_command_cell(RUN),
        (
            "the login's own who-am-I",
            *_FILE_DIRECTIONS,
            "the login's refused read as root's",
            *_SUDO_ANSWER_DIRECTIONS,
        ),
    ),
    _ROOT_TABLE: (lambda: _bed_shaped_cell(RUN, "answers"), _ROOT_REFUSAL_DIRECTIONS),
    "a named handle": (
        lambda: _identity_command_cell(SESSION),
        ("the who-am-I of a handle not switched", *_FILE_DIRECTIONS),
    ),
    "second user refused, exec": (
        lambda: _second_user_refused_cell(EXEC),
        (
            "the login's own who-am-I",
            *_FILE_DIRECTIONS,
            "the login's refused read as root's",
            *_denied_directions(f"sudo=True, user={_OTHER}"),
        ),
    ),
    "leg login refused, run": (
        lambda: _login_refused_leg(RUN),
        (
            "the login's own who-am-I",
            *_FILE_DIRECTIONS,
            f"the walk with the hop through {_SCRIPTED_LOGIN!r} left out",
            "the walk through another account",
            "the walk, timed out",
            "the walk, with a failed status",
            *_SUDO_ANSWER_DIRECTIONS,
            *_denied_directions("sudo=True by the login"),
        ),
    ),
    "chained leg login refused, run": (
        lambda: _login_refused_leg(
            RUN, leg="chained", hops=(_SCRIPTED_LOGIN, _SCRIPTED_PROXY_USER.login)
        ),
        (
            "the login's own who-am-I",
            *_FILE_DIRECTIONS,
            f"the walk with the hop through {_SCRIPTED_LOGIN!r} left out",
            f"the walk with the hop through {_SCRIPTED_PROXY_USER.login!r} left out",
            "the walk through another account",
            "the walk, timed out",
            "the walk, with a failed status",
            *_SUDO_ANSWER_DIRECTIONS,
            *_denied_directions("sudo=True by the login"),
        ),
    ),
    "root by elevation only": (
        _elevation_only_cell,
        ("the login's who-am-I offered as root's",),
    ),
    "root login, no one to reach": (
        _root_login_cell,
        ("another user's who-am-I",),
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("table", sorted(_CONTROL_TABLES))
async def test_the_control_offers_its_whole_table_and_each_direction_is_load_bearing(
    table, monkeypatch
) -> None:
    """THE SYSTEMATIC PIN of the control's directions.

    The control's wrong offers are one table (``passing_directions``). On each
    cell: the table is exactly the directions listed here, so deleting one
    turns this red; the real judges refuse every one, so the control passes;
    and for EVERY direction, an offer whose judge passes (its callable
    replaced by one that passes) makes the control fail naming it. That last
    step proves the control reports each offer it finds passing; that each
    real judge refuses its offer is the second step.
    """
    make, expected = _CONTROL_TABLES[table]
    real = _identity_command_contract.passing_directions
    offered: "list[list[str]]" = []
    lax: "list[str]" = []

    async def driven(wrong):
        offered.append(list(wrong))
        if lax:
            wrong = {**wrong, lax[0]: lambda: None}
        return await real(wrong)

    module = _identity_command_contract
    control = functools.partial(
        module.test_control_a_wrong_user_or_a_readable_file_is_refused,
        remote_scratch=_SCRIPTED_SCRATCH,
    )
    if table == _ROOT_TABLE:
        module, control = _identity_root_refused_contract, _ROOT_CONTROL
    monkeypatch.setattr(module, "passing_directions", driven)
    await control(make())
    (names,) = offered
    assert sorted(names) == sorted(expected), names
    assert len(names) == len(set(names)), names
    for direction in expected:
        lax[:] = [direction]
        with pytest.raises(AssertionError, match="the judges passed") as failed:
            await control(make())
        assert direction in str(failed.value), direction


@pytest.mark.asyncio
async def test_the_frame_identity_who_am_i_answers_must_complete() -> None:
    """A call naming no user on the leg's ``run`` item, and the switched handle of its
    ``session`` item, each answer the right name with status 0, but time out: both fail."""
    for entry, road in ((RUN, "no user named:"), (SESSION, "switch_user:")):
        cell = _identity_command_leg(entry, "times_out_after_answering_who")
        with pytest.raises(AssertionError) as failed:
            await _frame_identity_contract.test_each_way_in_keeps_the_frame_hidden(
                cell, _SCRIPTED_SCRATCH, lambda _note: None
            )
        text = str(failed.value)
        assert road in text, text
        assert "timed out" in text, text


def test_the_cell_s_root_password_is_read_off_its_lab_entry() -> None:
    """A bed unix guest declares no password for root; a BusyBox guest logs in as root."""
    space = bed_space()
    assert not any(rc.root_by_name for rc in space if rc.kind == BED_UNIX)
    assert all(rc.root_by_name for rc in space if rc.kind == BED_BUSYBOX)
    assert all(rc.root_by_name for rc in hermetic_space())


def test_a_bed_element_without_a_sudo_row_for_the_leg_gets_no_leg() -> None:
    """With no `BED_SUDO` row, `leg_cell` gives no leg rather than a guessed fact."""
    from tests.conformance._entry import PROXIED as PROXIED_LEG
    from tests.conformance._entry import leg_cell

    base = next(b for b in bed_space() if b.cell.element == "test1" and b.cell.term == "ssh")
    entry = host_data("test1", BED_TECH)
    assert (
        leg_cell(base, entry, leg=PROXIED_LEG, login="test", open_host_for=_never_called, sudo={})
        is None
    )
    only_login = {("test1", "test"): _bed.BED_SUDO[("test1", "test")]}
    assert (
        leg_cell(
            base, entry, leg=PROXIED_LEG, login="test", open_host_for=_never_called, sudo=only_login
        )
        is None
    ), "a leg whose second user has no sudo row was built"


def test_a_leg_whose_login_is_scoped_to_another_term_gives_no_leg() -> None:
    """A target cred scoped away from the cell's term would log the leg in as someone else:
    the path picks each account's cred by the term, so there is none, and no leg, rather
    than a collection that breaks."""
    from tests.conformance._entry import PROXIED as PROXIED_LEG
    from tests.conformance._entry import leg_cell

    base = next(b for b in bed_space() if b.cell.element == "test1" and b.cell.term == "ssh")
    entry = host_data("test1", BED_TECH)
    entry["creds"] = [
        {**cred, "protocols": ["telnet"]} if cred["login"] == "test" else cred
        for cred in entry["creds"]
    ]
    built = leg_cell(
        base,
        entry,
        leg=PROXIED_LEG,
        login="test",
        open_host_for=_never_called,
        sudo=_bed.BED_SUDO,
    )
    assert built is None


def test_the_leg_opens_with_the_venue_s_opener_given_the_proxied_transform() -> None:
    """`leg_cell` hands the venue's opener factory the transform, and the leg opens with it.

    The transform, applied to the declared entry, logs in as ``vagrant`` and
    becomes ``test``: a leg that kept its base cell's opener would fail here.
    """
    from tests.conformance._entry import PROXIED as PROXIED_LEG
    from tests.conformance._entry import leg_cell

    base = next(b for b in bed_space() if b.cell.element == "test1" and b.cell.term == "ssh")
    transforms = []
    sentinel = object()

    def open_host_for(transform):
        transforms.append(transform)
        return sentinel

    entry = host_data("test1", BED_TECH)
    leg = leg_cell(
        base, entry, leg=PROXIED_LEG, login="test", open_host_for=open_host_for, sudo=_bed.BED_SUDO
    )
    assert leg is not None
    assert leg.open_host is sentinel
    assert leg.open_host is not base.open_host
    (transform,) = transforms
    assert [(c["login"], c.get("proxy"), c.get("via")) for c in transform(entry)["creds"]] == [
        ("test", "su", "vagrant"),
        ("vagrant", None, None),
        ("nocred", None, None),
        ("mysql", "sudo-su-shell", "vagrant"),
    ]


class _BuiltError(Exception):
    """Raised by a recording build in place of building a host."""


@pytest.mark.asyncio
async def test_the_bed_leg_s_opener_hands_its_transform_to_the_build(monkeypatch) -> None:
    """Opening a bed leg builds the host through its transform: `_opener_for` passes it on."""
    seen = []

    def build(cell, **kwargs):
        seen.append((cell, kwargs))
        raise _BuiltError

    monkeypatch.setattr(_bed, "build_bed_host", build)
    base, leg = next(
        (b, lg) for b, lg in _bed_legs() if (b.cell.element, b.cell.term) == ("test1", "ssh")
    )
    with pytest.raises(_BuiltError):
        async with leg.open_host():
            pass
    ((cell, kwargs),) = seen
    assert cell == base.cell
    transform = kwargs["entry_transform"]
    assert transform is not None, "the leg's opener built the host without its transform"
    creds = transform(host_data("test1", BED_TECH))["creds"]
    assert [(c["login"], c.get("proxy")) for c in creds[:2]] == [("test", "su"), ("vagrant", None)]


def _never_called(_transform):
    raise AssertionError("no leg was expected, so no opener should be asked for")


def test_a_hooked_or_proxied_cell_has_no_proxied_leg() -> None:
    """The hooked leg is not combined with the proxied leg, and a leg has no leg of its own."""
    from tests.conformance._entry import proxied_leg, with_entry

    base, leg = _bed_legs()[0]
    hooked_cell = hooked_leg(with_entry(base, EXEC))
    assert hooked_cell is not None
    assert proxied_leg(hooked_cell) is None
    assert proxied_leg(leg) is None


def test_the_bed_opener_builds_test1_logged_in_as_test_through_vagrant() -> None:
    """The built host's creds and chain on test1's entry: ``vagrant`` dials, ``test`` by ``su``."""
    from otto.host.login_proxy import default_login, resolve_chain
    from tests.conformance._entry import leg_entry

    for term in ("ssh", "telnet"):
        cell = next(
            b.cell for b in bed_space() if b.cell.element == "test1" and b.cell.term == term
        )
        host = build_bed_host(
            cell,
            entry_transform=lambda entry, term=term: leg_entry(
                entry, path=("vagrant", "test"), term=term
            ),
        )
        assert [(c.login, c.proxy, c.via) for c in host.creds][:2] == [
            ("test", "su", "vagrant"),
            ("vagrant", None, None),
        ], term
        target = default_login(host.creds, term)
        direct, hops = resolve_chain(host.creds, target_login=target, protocol=term)
        assert (target, direct.login, [hop.login for hop in hops]) == (
            "test",
            "vagrant",
            ["test"],
        ), term


def test_the_bed_opener_builds_test1_chained_through_vagrant_then_mysql() -> None:
    """The chained leg's built host on test1's entry: ``vagrant`` dials, ``mysql`` by its
    declared proxy, then ``test`` by ``su``."""
    from otto.host.login_proxy import default_login, resolve_chain
    from tests.conformance._entry import leg_entry

    for term in ("ssh", "telnet"):
        cell = next(
            b.cell for b in bed_space() if b.cell.element == "test1" and b.cell.term == term
        )
        host = build_bed_host(
            cell,
            entry_transform=lambda entry, term=term: leg_entry(
                entry, path=("vagrant", "mysql", "test"), term=term
            ),
        )
        target = default_login(host.creds, term)
        direct, hops = resolve_chain(host.creds, target_login=target, protocol=term)
        assert (target, direct.login, [(hop.login, hop.proxy) for hop in hops]) == (
            "test",
            "vagrant",
            [("mysql", "sudo-su-shell"), ("test", "su")],
        ), term


def test_the_bed_opener_applies_its_transform_to_a_copy_of_the_declared_entry(monkeypatch) -> None:
    """The transform sees the entry the opener would build from, and the host gets its answer."""
    cell = next(b.cell for b in bed_space() if b.cell.element == "test1" and b.cell.term == "ssh")
    seen: "list[dict]" = []

    def transform(entry: dict) -> dict:
        seen.append(entry)
        return {**entry, "creds": [entry["creds"][1], entry["creds"][0], *entry["creds"][2:]]}

    host = build_bed_host(cell, entry_transform=transform)
    declared = host_data("test1", BED_TECH)
    assert seen == [declared]
    assert seen[0] is not declared
    assert [c.login for c in host.creds] == ["test", "vagrant", "nocred", "mysql"]


def test_the_proxied_leg_follows_its_entry_in_a_contract_s_space() -> None:
    """In `space_for`, each leg sits right after the entry it derives from, hooked leg first.

    Each with its ``terminal`` values side by side, so the legs are read over one value.
    """
    whole = space_for(_FRAME_OUTPUT_CONTRACT, bed_space())
    space = [resolved for resolved in whole if resolved.terminal is None]
    for resolved, before in zip(whole[1:], whole, strict=False):
        if resolved.terminal is not None:
            assert dataclasses.replace(resolved, terminal=None) == before
    labels = [cell_label(resolved) for resolved in space]
    legs = [i for i, resolved in enumerate(space) if resolved.leg]
    assert len(legs) == 2 * len(_BED_LEG_FACTS) * 2, labels
    for i in legs:
        leg, before = space[i], space[i - 1]
        assert (before.cell, before.entry) == (leg.cell, leg.entry) or (
            before.hooked and before.cell == leg.cell and leg.entry == EXEC
        ), labels[i - 1 : i + 1]
    assert len(set(labels)) == len(labels)


def test_a_proxied_leg_takes_the_locks_its_base_cell_takes() -> None:
    """A leg is the same guest on the same term, so it serializes as its base does."""
    for base, leg in _bed_legs():
        assert opens_a_single_client_console(leg) == opens_a_single_client_console(base)
        assert _console_safety.shared_cpu_lock(
            leg.kind, leg.cell.element
        ) == _console_safety.shared_cpu_lock(base.kind, base.cell.element)


def test_the_login_domain_leaves_out_the_unparsed_telnet_console_and_a_console_s_proxy_login():
    """WHICH logins of the unix cells the login contract leaves out, pinned by name.

    A console declaring ``UNESCAPED_IAC`` (bb1350's QEMU ``-serial telnet:``
    bridge) is out; the ser2net console (test2) stays in, for its own login: one through a
    proxy would leave its line logged in. A host whose lab entry declares no user reached
    through a proxy (test4) has no such login to make.
    """
    from tests.conformance._entry import UNIX, asked_logins, logins_declared
    from tests.conformance._login_session import LOGIN_TERMS
    from tests.conformance.test_frame_login_contract import applicable_cell as login_applies

    words = tuple(
        logins_declared(
            "tests/conformance/test_frame_login_contract.py::test_a_login_shows_no_frame"
        )
    )
    space = [rc for rc in bed_space() if rc.family == UNIX and rc.cell.term in LOGIN_TERMS]
    asked = [
        dataclasses.replace(rc, asked_login=user)
        for rc in space
        for user in asked_logins(rc, words)
    ]
    out = {(rc.cell.element, rc.cell.term, rc.asked_login) for rc in asked if not login_applies(rc)}
    assert out == {("bb1350", "console", None), ("test2", "console", "mysql")}
    through = {rc.cell.element for rc in asked if rc.asked_login is not None and login_applies(rc)}
    assert through == {"test1", "test2", "test3"}


@pytest.mark.asyncio
async def test_the_measured_login_requires_a_completed_answer() -> None:
    """The setup road's who-am-I answering the right name, then timing out, proves nothing."""
    cell = _identity_command_cell(RUN)
    honest = _ScriptedHost(POSIX, None)
    assert await _options.measured_login(honest, cell) == _SCRIPTED_LOGIN
    lost = _ScriptedHost(POSIX, "times_out_after_answering_who")
    with pytest.raises(AssertionError, match="timed out"):
        await _options.measured_login(lost, cell)


# --- The two parts of the bed selection (#1047) ------------------------------
#
# `make conformance-bed-unix` and `make conformance-bed-guests` each run the items of the
# hosts they own. What is asserted here is that the split changes WHO runs an item and
# never WHICH items exist: the parts are disjoint, keep the whole selection's order, and
# together are exactly what a run of the whole selection collects, with each kind of item
# placed by its own rule. The rule is `tests/conformance/conftest.py`'s `part_of_item`.


class _PartItem:
    """What ``part_of_item`` and the collection hook read of an item."""

    def __init__(
        self,
        *,
        params: "dict[str, object] | None" = None,
        path: str = str(CHECKOUT_ROOT / "tests" / "conformance" / "test_fabricated.py"),
        marks: "tuple[str, ...]" = (),
    ) -> None:
        self.path = Path(path)
        self.nodeid = f"{path}::test_fabricated"
        self.callspec = None if params is None else types.SimpleNamespace(params=params)
        self.added: "list[str]" = []
        self._marks = set(marks)

    def get_closest_marker(self, name: str) -> "object | None":
        return object() if name in self._marks else None

    def add_marker(self, name: str) -> None:
        self.added.append(name)


def _cell_item(resolved: ResolvedCell) -> _PartItem:
    return _PartItem(params={"resolved_cell": resolved})


def test_every_bed_cell_item_is_owned_by_the_part_of_its_element():
    """An item on a cell runs in the part that owns the cell's element; a leg is its base's.

    Both parts must be non-empty over the real bed space, or the split would be a rename.
    """
    owners: "dict[str, set[str]]" = {UNIX: set(), GUESTS: set()}
    for rc in bed_space():
        expected = part_of_element(rc.cell.element)
        assert _conformance_conftest.part_of_item(_cell_item(rc)) == expected, cell_label(rc)
        owners[expected].add(rc.cell.element)
        for leg in (rc.proxied, rc.chained, rc.own_credential):
            if leg is not None:
                assert _conformance_conftest.part_of_item(_cell_item(leg)) == expected, cell_label(
                    leg
                )
    assert {"test1", "test2", "test3"} <= owners[UNIX]
    assert "test4" in owners[GUESTS], "test4 is a guest, though it is a Linux VM like test1"
    assert owners[UNIX].isdisjoint(owners[GUESTS])
    assert owners[UNIX] | owners[GUESTS] == {rc.cell.element for rc in bed_space()}


def test_a_container_cell_and_the_ftp_jail_cell_are_owned_by_their_parent(monkeypatch):
    """A container is in no lab, so its own element would put it with the guests.

    The element ``centos7-on-test1`` is no lab element, so ``part_of_element`` alone says
    ``guests``; the cell is the unix part's because the host it runs on is test1.
    """
    monkeypatch.setenv("OTTO_CONFORMANCE_BED", "1")
    cells = [*_container_cells.container_space(), *_ftp_jail_cell.ftp_jail_space()]
    assert {rc.cell.element for rc in cells} == {
        "alpine320-on-test3",
        "centos7-on-test1",
        "test3-ftpjail",
    }
    for rc in cells:
        assert part_of_element(rc.cell.element) == GUESTS, "premise: no lab holds the element"
        assert rc.host_element == rc.parent
        assert _conformance_conftest.part_of_item(_cell_item(rc)) == part_of_element(rc.parent)
        assert _conformance_conftest.part_of_item(_cell_item(rc)) == UNIX, rc.cell.element


def test_an_ordinary_cell_has_no_parent_so_its_own_element_decides():
    rc = bed_space()[0]
    assert rc.parent is None
    assert rc.host_element == rc.cell.element


def test_a_netcat_contract_item_is_owned_by_the_element_it_names():
    """The netcat contract's cells are its own parameters, with no ``resolved_cell``."""
    from tests.conformance._nc_rungs import nc_cell_element

    owners = set()
    items = _nc_contract_items()
    assert items, "the netcat contract has no parametrized item: this read has rotted"
    for name, params in items:
        element = nc_cell_element(params)
        assert element is not None, (name, params)
        owner = _conformance_conftest.part_of_item(_NcItem(params))
        assert owner == part_of_element(element), (name, params)
        owners.add((element, owner))
    assert {("test1", UNIX), ("test4", GUESTS), ("ubu2404", GUESTS), ("bb1161", GUESTS)} <= owners


def test_an_item_with_no_cell_is_unix_unless_it_is_marked_for_guests():
    """A pure control opens no host. The one cell-less item that does reach a guest is marked."""
    assert _conformance_conftest.part_of_item(_PartItem()) == UNIX
    assert _conformance_conftest.part_of_item(_PartItem(params={"transfer": "scp"})) == UNIX
    assert _conformance_conftest.part_of_item(_PartItem(marks=("bed_guests",))) == GUESTS
    nc_control = _NcItem({})
    nc_control.get_closest_marker = lambda name: None
    assert _conformance_conftest.part_of_item(nc_control) == UNIX


def test_the_busybox_opener_witness_is_marked_for_guests_and_the_unix_one_is_not():
    import tests.conformance.test_bed_opener_witness as witness

    def marks(fn) -> "tuple[str, ...]":
        return tuple(mark.name for mark in getattr(fn, "pytestmark", []))

    busybox = witness.test_the_bed_opener_opens_a_real_hopped_busybox_guest_over_telnet
    unix = witness.test_the_bed_opener_opens_a_real_unix_host_over_ssh
    assert witness.BUSYBOX_WITNESS_ELEMENT == "bb1350"
    assert _conformance_conftest.part_of_item(_PartItem(marks=marks(busybox))) == GUESTS
    assert witness.WITNESS_ELEMENT == "test2"
    assert _conformance_conftest.part_of_item(_PartItem(marks=marks(unix))) == UNIX


# --- the collection hook and the domain, under a part ---------------------------------------


def _under_a_part(monkeypatch, part: "str | None") -> None:
    monkeypatch.setenv("OTTO_CONFORMANCE_BED", "1")
    if part is None:
        monkeypatch.delenv("OTTO_CONFORMANCE_PART", raising=False)
    else:
        monkeypatch.setenv("OTTO_CONFORMANCE_PART", part)


def _on(space: "list[ResolvedCell]", element: str) -> ResolvedCell:
    return next(rc for rc in space if rc.cell.element == element)


def test_a_domain_notes_only_the_exclusions_its_part_owns(monkeypatch):
    """The cells the domain drops are remembered for the exclusion records, by owner.

    A part writes the exclusions of its own cells only: the other part writes its own.
    The parametrization is the whole domain's either way; items are deselected afterwards.
    """
    _under_a_part(monkeypatch, UNIX)
    space = bed_space()
    unix_cell, zephyr_cell, kept = (
        _on(space, "test1"),
        _on(space, "zephyr37_fat"),
        _on(space, "test2"),
    )
    monkeypatch.setattr(
        _conformance_conftest, "_drawn_cells", lambda config: [unix_cell, zephyr_cell, kept]
    )
    metafunc = _RecordingMetafunc(
        _module_declaring(lambda rc: rc.cell.element == "test2"),
        nodeid="tests/conformance/test_fabricated.py::test_contract",
    )
    _conformance_conftest.pytest_generate_tests(metafunc)
    assert metafunc.parametrized == [kept]
    assert domain_exclusions(metafunc.config) == {metafunc.definition.nodeid: [unix_cell]}

    _under_a_part(monkeypatch, GUESTS)
    again = _RecordingMetafunc(
        _module_declaring(lambda rc: rc.cell.element == "test2"),
        nodeid="tests/conformance/test_fabricated.py::test_contract",
    )
    _conformance_conftest.pytest_generate_tests(again)
    assert domain_exclusions(again.config) == {again.definition.nodeid: [zephyr_cell]}

    _under_a_part(monkeypatch, None)
    whole = _RecordingMetafunc(
        _module_declaring(lambda rc: rc.cell.element == "test2"),
        nodeid="tests/conformance/test_fabricated.py::test_contract",
    )
    _conformance_conftest.pytest_generate_tests(whole)
    assert domain_exclusions(whole.config) == {whole.definition.nodeid: [unix_cell, zephyr_cell]}


def test_a_run_with_no_part_never_asks_who_owns_a_cell(monkeypatch):
    """The whole selection draws as it always did: ownership is read only for a part's run."""
    _under_a_part(monkeypatch, None)
    space = bed_space()
    drawn = [_on(space, "test1"), _on(space, "zephyr37_fat")]
    monkeypatch.setattr(_conformance_conftest, "_drawn_cells", lambda config: drawn)

    def asked(cell):
        raise AssertionError(f"asked who owns {cell}")

    monkeypatch.setattr(_conformance_conftest, "part_of_cell", asked)
    metafunc = _RecordingMetafunc(_module_declaring(lambda rc: rc.cell.element == "test1"))
    _conformance_conftest.pytest_generate_tests(metafunc)
    assert metafunc.parametrized == [drawn[0]]


def test_an_empty_domain_is_judged_over_the_whole_draw_not_over_a_part(monkeypatch):
    """A contract whose every applicable cell is the other part's is not an empty domain.

    The unix part draws the whole space and the domain keeps only a Zephyr cell: that is the
    guests part's contract, and it must not trip the refusal that a domain over nothing
    gets. A domain that keeps no cell of the draw at all still does, part or none.
    """
    _under_a_part(monkeypatch, UNIX)
    space = bed_space()
    drawn = [_on(space, "test1"), _on(space, "zephyr37_fat")]
    monkeypatch.setattr(_conformance_conftest, "_drawn_cells", lambda config: drawn)
    zephyr_only = _RecordingMetafunc(_module_declaring(lambda rc: "zephyr" in rc.cell.element))
    _conformance_conftest.pytest_generate_tests(zephyr_only)
    assert zephyr_only.parametrized == [drawn[1]]

    nothing = _RecordingMetafunc(_module_declaring(lambda rc: False))
    with pytest.raises(RuntimeError, match="declares an applicable domain that none of"):
        _conformance_conftest.pytest_generate_tests(nothing)


class _Hooks:
    def __init__(self) -> None:
        self.deselected: "list[object]" = []

    def pytest_deselected(self, items) -> None:
        self.deselected += list(items)


def test_a_part_deselects_the_other_parts_items_in_this_tree_only(monkeypatch):
    """Items the other part owns are deselected, in order; nothing outside the tree is touched."""
    space = bed_space()
    unix_item = _cell_item(_on(space, "test1"))
    guest_item = _cell_item(_on(space, "test4"))
    later_unix = _cell_item(_on(space, "test2"))
    outside = _PartItem(path=str(CHECKOUT_ROOT / "tests" / "unit" / "test_elsewhere.py"))

    for part, kept, dropped in (
        (UNIX, [unix_item, outside, later_unix], [guest_item]),
        (GUESTS, [guest_item, outside], [unix_item, later_unix]),
        (None, [unix_item, guest_item, outside, later_unix], []),
    ):
        _under_a_part(monkeypatch, part)
        items = [unix_item, guest_item, outside, later_unix]
        hooks = _Hooks()
        config = SimpleNamespace(hook=hooks)
        _conformance_conftest.pytest_collection_modifyitems(config, items)
        assert items == kept, part
        assert hooks.deselected == dropped, part


def test_a_part_in_the_hermetic_venue_is_a_usage_error(monkeypatch):
    monkeypatch.delenv("OTTO_CONFORMANCE_BED", raising=False)
    monkeypatch.setenv("OTTO_CONFORMANCE_PART", UNIX)
    with pytest.raises(pytest.UsageError, match="OTTO_CONFORMANCE_BED=1"):
        _conformance_conftest.pytest_collection_modifyitems(
            SimpleNamespace(hook=_Hooks()), [_PartItem()]
        )


# --- a real collection of each part and of the whole ----------------------------------------


@pytest.fixture(scope="module")
def selections(tmp_path_factory) -> SimpleNamespace:
    """The whole bed selection and each part's, collected once for the module.

    Each: its ordered node ids, and the list of records its run would write.
    """
    collected = {}
    for part in (None, UNIX, GUESTS):
        name = part or "whole"
        observations = tmp_path_factory.mktemp(f"observations-{name}")
        ids = collect_conformance_nodeids(bed=True, part=part, observations=observations)
        manifest = read_manifest(observations)
        assert manifest is not None, f"the {name} run wrote no list of its records"
        collected[name] = SimpleNamespace(ids=ids, header=manifest[0], entries=manifest[1])
    return SimpleNamespace(**collected)


def test_the_parts_are_disjoint_keep_the_order_and_merge_to_the_whole_selection(selections):
    """Ordered node ids: nothing lost, nothing run twice, nothing reordered.

    Over the real tree, so controls, projected entries and the extra cells (containers, the
    ftp jail) are in it, as the whole selection has them. Each part is a subsequence of the
    whole's list.
    """
    whole, unix, guests = selections.whole.ids, selections.unix.ids, selections.guests.ids
    assert len(whole) == len(set(whole)), "the whole selection lists a node id twice"
    assert unix, "a part that selects nothing is a rename"
    assert guests, "a part that selects nothing is a rename"
    assert not set(unix) & set(guests)
    assert set(unix) | set(guests) == set(whole)
    assert unix == [i for i in whole if i in set(unix)]
    assert guests == [i for i in whole if i in set(guests)]


def test_each_kind_of_item_lands_in_its_rules_part(selections):
    """The rules, read off the real node ids rather than off the function that applies them."""
    unix, guests = selections.unix.ids, selections.guests.ids
    nc = "test_nc_rung_contract.py"
    # (the part's ids, the words one node id holds, whether the part holds such an id)
    expected = [
        # a cell, by its element: test1-3 unix, everything else guests, test4 included
        ("unix", unix, ("[bed-unix[test1:",), True),
        ("unix", unix, ("[bed-unix[test3:",), True),
        ("guests", guests, ("[bed-unix[test4:",), True),
        ("guests", guests, ("[bed-zephyr[",), True),
        ("guests", guests, ("[bed-busybox[",), True),
        ("unix", unix, ("[bed-unix[test4:",), False),
        ("unix", unix, ("[bed-busybox[",), False),
        ("guests", guests, ("[bed-unix[test1:",), False),
        # a container cell and the ftp jail cell by their parent, so all are unix
        ("unix", unix, ("bed-container[centos7-on-test1:",), True),
        ("unix", unix, ("bed-container[alpine320-on-test3:",), True),
        ("unix", unix, ("bed-ftp-jail[",), True),
        ("guests", guests, ("bed-container[",), False),
        ("guests", guests, ("bed-ftp-jail[",), False),
        # a control has a cell, so it goes where its cell does
        ("unix", unix, ("test_control_", "[bed-unix[test1:"), True),
        ("guests", guests, ("test_control_", "[bed-zephyr["), True),
        # a netcat cell by its own element
        ("unix", unix, (nc, "test1"), True),
        ("unix", unix, (nc, "bb1161"), False),
        ("unix", unix, (nc, "ubu2404"), False),
        ("guests", guests, (nc, "bb1161"), True),
        ("guests", guests, (nc, "ubu2404"), True),
        ("guests", guests, (nc, "test4"), True),
        # the opener witnesses: test2's with the unix part, BusyBox's with the guests
        ("unix", unix, ("opens_a_real_unix_host_over_ssh[scp]",), True),
        ("guests", guests, ("opens_a_real_hopped_busybox_guest_over_telnet",), True),
        ("unix", unix, ("hopped_busybox_guest",), False),
        # a command contract's entries run on both sides
        ("unix", unix, (":exec]",), True),
        ("unix", unix, (":run]",), True),
        ("guests", guests, (":exec]",), True),
    ]
    wrong = [
        f"the {part} part {'lacks' if want else 'holds'} an id with {words}"
        for part, ids, words, want in expected
        if any(all(word in node for word in words) for node in ids) != want
    ]
    assert not wrong, wrong


def test_each_part_lists_its_own_records_and_the_parts_list_the_whole_selections(selections):
    """The expected-records list: the same split, and the same rule for exclusions as today.

    Observations and controls (one record per item) merge exactly. An exclusion record is
    written only for a contract the run ran an item of (today's rule, for each part alone), so
    a part owes the exclusions of its own cells for the contracts IT runs: a whole run's
    exclusion is in its owner's list, or its owner runs no item of that contract.
    """
    whole, unix, guests = selections.whole, selections.unix, selections.guests
    for run, part in ((whole, None), (unix, UNIX), (guests, GUESTS)):
        assert run.header["part"] == part
        assert run.header["run"] == f"collect-{part or 'whole'}"
        assert run.header["cells"] == "all"
        assert run.header["venue"] == "bed"
    own = {UNIX: selections.unix.entries, GUESTS: selections.guests.entries}
    for part, entries in own.items():
        assert {part_of_planned_element(e["element"]) for e in entries} == {part}, part

    def files(entries, *kinds):
        return {e["file"] for e in entries if e["kind"] in kinds}

    merged = files(unix.entries, OBSERVATION, CONTROL) | files(guests.entries, OBSERVATION, CONTROL)
    assert merged == files(whole.entries, OBSERVATION, CONTROL)
    assert not files(unix.entries, OBSERVATION, CONTROL) & files(
        guests.entries, OBSERVATION, CONTROL
    )

    ran = {
        part: {e["contract"] for e in e_list if e["kind"] == OBSERVATION}
        for part, e_list in own.items()
    }
    for entry in whole.entries:
        if entry["kind"] != DOMAIN_EXCLUSION:
            continue
        owner = part_of_planned_element(entry["element"])
        listed = entry["file"] in files(own[owner], DOMAIN_EXCLUSION)
        assert listed or entry["contract"] not in ran[owner], entry
    for part, entries in own.items():
        for entry in entries:
            if entry["kind"] == DOMAIN_EXCLUSION:
                assert entry["file"] in files(whole.entries, DOMAIN_EXCLUSION), entry
                assert entry["contract"] in ran[part], entry
    assert any(e["kind"] == DOMAIN_EXCLUSION for e in unix.entries + guests.entries), (
        "premise: the bed has domain exclusions, or this proved nothing about them"
    )


def test_a_parented_element_a_planned_record_names_is_owned_by_its_parent():
    """`centos7-on-test1` and `test3-ftpjail` are in no lab; their host is the parent."""
    assert part_of_element("centos7-on-test1") == GUESTS, "premise: no lab holds it"
    for element in ("centos7-on-test1", "alpine320-on-test3", "test3-ftpjail"):
        assert part_of_planned_element(element) == UNIX, element
    assert part_of_planned_element("test4") == GUESTS
    assert part_of_planned_element("test1") == UNIX
