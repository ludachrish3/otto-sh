"""Which host-contract cells the BED venue can build, resolved from lab data.

Bed means the dev VM's real lab: the unix guests, the five pinned-userland
BusyBox guests behind ``test1``, and the Zephyr guests behind ``test4``. The
cells are crossed by :func:`tests._fixtures.profiles.axis_space`, which reads
each host's ``(term, transfer)`` menus off the host **otto builds** rather
than off ``lab.json``, so a host that gains a transfer changes its own cell
count with no edit here.

WHAT THIS VENUE CLAIMS THAT ``tests/integration/host/`` DOES NOT.
``tests/integration/host/test_host_contract.py`` already asserts the same
host contracts against these same bed hosts. It parametrizes by BACKEND ID --
``("ssh", "telnet", "local", *EMBEDDED_BACKENDS, *BUSYBOX_BACKENDS)`` -- which
is ONE transport per backend, and the transfer is whatever that backend's
host defaults to. This venue's distinct claim is the CROSSING: the same
contract over every ``(term, transfer)`` pair a host's own menus permit. That
is where ``test1`` stops being one row and becomes eight, and it is the only
place a contract that holds over ``scp`` and breaks over ``nc`` on the same
host can be seen. A contract asserted here that does not cross is not
earning its place; it is a copy of one over there.

RESOLUTION IS HOSTLESS AND MUST STAY THAT WAY. Everything in this module is a
function of committed lab data under ``tests/_fixtures/lab_data/``: no host is
contacted, no socket is opened, nothing is fetched. That is what lets the
space, its order and its exclusions be asserted in ``tests/unit/``. Reaching
the bed is the OPENER's job, and openers run only for the cells a run actually
draws.

ORDER IS PART OF THE CONTRACT, and be exact about why, because the obvious
reason is not the true one. MEASURED against
``tests/conformance/_sample.draw``: with a budget below the space size the
draw ranks each cell by ``blake2b(seed:label)``, so it is keyed on the cell's
LABEL and is INDEPENDENT of the space's order -- five shuffles of the
hermetic space at each of three seeds returned the identical draw. Order is
still load-bearing at two points that a moving order would break silently:

- ``draw`` returns ``list(space)`` UNCHANGED when the budget is ``None``
  (``OTTO_CONFORMANCE_CELLS=all``), when the budget is at or above the space
  size, or when there is no root seed -- measured: the same shuffle changes
  the result on that path. There the space's order IS the parametrization
  order.
- every process in an xdist session resolves this space independently, and
  ``tests/conformance/conftest.py`` records that xdist rejects a session
  whose workers collected different test ids. A space ordered by anything
  process-local (a ``set`` of strings, say) would differ per worker.

So the order is pinned to a recorded expectation in
``tests/unit/test_conformance_bed.py`` rather than merely compared with
itself. Two calls of a stable-but-wrong implementation agree with each other.

Not to be confused with :mod:`otto.testing.conformance`, which asserts that
pluggable BACKEND INTERFACES conform. This tree is about HOST CONTRACTS.
"""

import asyncio
import contextlib
import copy
import dataclasses
import functools
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from otto.host.connections import teardown_step
from otto.host.embedded_host import EmbeddedHost
from otto.host.factory import create_host_from_dict
from otto.host.host import BaseHost
from otto.host.limitation import Limitation
from otto.host.remote_host import RemoteHost
from tests._fixtures.guest_lease import bed_entry, lab_entry
from tests._fixtures.labdata import element_for
from tests._fixtures.profiles import Cell, _ensure_custom_frames, axes_for, axis_space
from tests.conformance._entry import (
    CHAINED,
    PROXIED,
    EntryTransform,
    cell_sudo,
    chain_middle,
    family_of,
    hooked,
    leg_cell,
    login_on,
    own_credential_cell,
    password_sudo_on,
    proxied_on,
    proxy_users_on,
    root_cred_on,
    server_refused_users_on,
    switch_user_on,
)
from tests.conformance._lab_context import bed_lab_context
from tests.conformance._output_cases import declared_exact_output
from tests.conformance._resolved import ResolvedCell, RouteFacts, SudoFact
from tests.conformance._route_facts import host_route_facts
from tests.conformance._venue import BED
from tests.conformance._vocabulary import Vocabulary, vocabulary_for

# The lab-data tech the bed venue is built from. `axis_space` and `axes_for`
# both default to it; naming it once here keeps `BED_LABS` below and the
# hosts it crosses reading off the same file.
BED_TECH = "tech1"

# Pinned, not derived from a set or from a dict iteration: this is the order
# the space is concatenated in, and the module docstring above sets out the
# two paths a moving order breaks.
#
# `tech2`'s `unix_alt` lab is deliberately absent, and NOT because those hosts
# are imaginary. Measured: alt1/alt2/alt3 carry the IPs 10.10.200.11/12/13 --
# byte-identical to test1/test2/test3. They are the same three VMs declared a
# second time under a second tech, which is the fixture for otto's
# multi-source lab loading. Crossing them here would re-offer the same
# hardware under different element names -- measured, 24 more cells for the
# sampler to spend its budget on and no new coverage at all.
BED_LABS: list[str] = ["unix", "busybox", "embedded"]

# The labs the bed data declares that this venue deliberately does NOT cross.
# `chaos` is a coverage-scope decision: its guest is the reboot lane's target,
# reset and held mid-shutdown by design (tests/e2e/chaos/_bed.py), and its
# Ubuntu 24.04 cells are not in the support matrix yet. Crossing it is #998.
# The guest also carries three netcat implementations and offers `nc` (after
# `scp`, the default). The netcat contract (tests/conformance/test_nc_rung_contract.py)
# reaches it by its own cells, built by `netcat_bed_cell` from
# `NETCAT_ONLY_ELEMENTS` below, not by crossing this lab.
# `test_bed_labs_names_every_lab_the_bed_data_declares` holds every declared
# lab to one list or the other, so a new lab still has to be placed by hand.
# `kmodcov` holds the old-kernel guests behind test1
# (docs/architecture/subsystems/kmodcov-guests.md): booted on demand by the
# kmodcov suite, never by default, so no conformance cell may reach them.
# `modules` holds the kernel-module guests behind test1 and test2: its hosts test1 and test2 are
# crossed through `unix`, its guests never.
LABS_NOT_CROSSED: frozenset[str] = frozenset({"chaos", "kmodcov", "modules"})

# The hosts of the crossed labs that no contract runs on. A lab lists what a run needs to have
# up, and some of its hosts are only the way to others: `test4` is the hop of the Zephyr guests
# and of `ubu2404`. It is one more Ubuntu VM like test1 to test3, which keep each kind of
# promise it had; sudo's refusal is the one that a single host keeps, test2.
HOPS_ONLY: frozenset[str] = frozenset({"test4"})

# The bed's sudo facts, per (element, login), from the guests' provisioning
# (`sudo` in scripts/bed/hosts.json, applied by scripts/bed/provision/base.sh): `test` is a password
# sudoer on test1 (sudo's default timestamp) and on test3 (asked every time,
# `timestamp_timeout=0`), and no sudoer on test2, where sudo
# still asks its password before refusing; `vagrant` is NOPASSWD on every
# guest, because Vagrant itself needs that. Every su host logs in as root and
# needs no row. The one table the base cells and the proxied leg
# (tests/conformance/_entry.py, `leg_cell`) both read, through one resolver
# (`cell_sudo`): no bed base cell is a `password_sudo` cell, because its login
# is `vagrant`, so the password arm of `exec-stdin` is proved only by the
# hermetic unit tests with the stand-in sudo (tests/unit/host/test_exec_stdin.py).
#
# A login with no row is unknown, never a guessed default: a base cell with
# one is refused at resolution, and a leg is not built. A console cell gets no
# leg either (`leg_cell` takes ssh and telnet only): the proxy replay runs
# in the term's session the same way on every term, ssh and telnet already
# reach it on the same guests, and a console leg would only add items to the
# one exclusive console lock (tests/conformance/_console_safety.py).
BED_SUDO: "dict[tuple[str, str], SudoFact]" = {
    ("test1", "test"): SudoFact(asks_password=True, may_sudo=True, keeps_timestamp=True),
    ("test2", "test"): SudoFact(asks_password=True, may_sudo=False, keeps_timestamp=True),
    ("test3", "test"): SudoFact(asks_password=True, may_sudo=True, keeps_timestamp=False),
    **{
        (element, "vagrant"): SudoFact(asks_password=False, may_sudo=True, keeps_timestamp=True)
        for element in ("test1", "test2", "test3")
    },
}

# The hosts the netcat contract reaches outside `BED_LABS`, and only it: every
# other contract runs over `bed_topology()`, which they are not in.
NETCAT_ONLY_ELEMENTS: tuple[str, ...] = ("ubu2404",)

BED_UNIX = "bed-unix"
BED_BUSYBOX = "bed-busybox"
BED_ZEPHYR = "bed-zephyr"


def _kind_for_userland(userland: str) -> str:
    """The venue kind that stands up a host of this userland.

    Split on the USERLAND string
    :func:`tests._fixtures.profiles.axes_for` resolved, which is the one axis
    that is neither the element's name nor its lab nor its ``os_type`` --
    and each of those three would be wrong on a host in this very lab data:

    - the name: every Zephyr guest here happens to be called ``zephyr*``, so
      an ``element.startswith("zephyr")`` sniff passes on all seven while
      being a guess about a naming convention rather than about the host;
    - the lab: ``test4`` declares membership in ``embedded`` and is a plain
      GNU unix VM (measured: ``axes_for("test4").userland == "gnu"``), so a
      kind read off the lab name calls it a Zephyr guest;
    - ``os_type``: four of the five BusyBox guests declare ``os_type: "unix"``
      with ``command_frame: "ash"`` and bb1350 selects the ``busybox`` profile
      (measured, ``tests/_fixtures/lab_data/tech1/lab.jsonnet``), so a kind read
      off it calls four of them plain unix hosts and the pinned-userland axis
      disappears.

    An unrecognised userland RAISES rather than falling into a default
    bucket: a new userland layer must announce itself here, not be quietly
    filed under unix and then asserted against with the wrong expectations.
    """
    if userland.startswith("zephyr-"):
        return BED_ZEPHYR
    if userland.startswith("busybox-"):
        return BED_BUSYBOX
    if userland == "gnu":
        return BED_UNIX
    raise ValueError(
        f"no bed venue kind for userland {userland!r} -- "
        f"tests/conformance/_bed.py must name the machinery that stands it up"
    )


def bed_vocabulary(element: str) -> "Vocabulary":
    """The spellings *element*'s shell answers the contracts in.

    THE SAME AXIS ``bed_kind`` SPLITS ON, and for the same three measured
    reasons: the element name is a naming convention, the lab is wrong
    (``test4`` is in ``embedded`` and is a plain GNU VM), and ``os_type`` is
    wrong (four BusyBox guests declare ``os_type: "unix"`` with
    ``command_frame: "ash"``; only bb1350 selects the ``busybox`` profile). Two questions, one
    fact about the host.

    DERIVED, NOT TABULATED, which is the whole reason this is a function of
    ``element`` rather than a dict literal keyed by one. ``axes_for`` resolves
    the userland from the host otto BUILDS out of ``lab.json``, so a new guest
    gets a correct vocabulary for free -- the reason ``tests/conftest.py``'s
    ``_zephyr_kit`` derives its ``temp_remote_dir`` rather than listing it. A
    table keyed by element goes stale silently: a missing entry looks exactly
    like a passing cell, because nothing would ever ask for it.

    Keyed by ELEMENT and not by ``Cell`` for the same reason
    :func:`bed_scratch_dir` is: the pin a cell carries is a TRANSPORT choice,
    and no transport changes which commands a shell understands.
    """
    return vocabulary_for(userland=axes_for(element, BED_TECH).userland, element=element)


def bed_kind(element: str) -> str:
    """How the bed venue stands *element* up: the ``kind`` its cells carry.

    ``kind`` is what :func:`tests.conformance._sample.cell_label` puts in
    front of every cell in the run's log and in every parametrization id, so
    a reader of a failure line can tell a BusyBox guest from the unix VM it
    is hopped through without looking the element up.
    """
    return _kind_for_userland(axes_for(element, BED_TECH).userland)


# How long a bed host has to answer the connect probe before this venue calls
# it unreachable. A RUNAWAY BOUND, not a discriminator: no assertion reads it,
# so widening it can only make the venue more patient. It exists because the
# failure it bounds has no natural end -- `verify_connection` is unbounded,
# and a VM that is powered off blackholes the SYN rather than refusing it, so
# without a bound one dead host hangs the whole lane instead of naming itself.
_ANSWER_TIMEOUT_S = 60.0


def build_bed_host(
    cell: "Cell",
    *,
    session_setup: "str | None" = None,
    login: "str | None" = None,
    options: "Mapping[str, Mapping[str, object]] | None" = None,
    entry_transform: "EntryTransform | None" = None,
    read_entry: "Callable[..., dict[str, Any]]" = bed_entry,
) -> "RemoteHost":
    """Build *cell*'s host through otto's factory, PINNED to the cell's pair.

    THE SAME CALL THE BED'S OWN FIXTURES MAKE. ``tests/conftest.py`` builds
    every real bed host as ``create_host_from_dict`` over that element's raw
    ``lab.json`` entry -- ``host1``'s embedded and BusyBox branches, and
    ``transfer_host``'s guest branch, which pins its transfer into the entry
    exactly as this does. So this is that path with the cell's pair pinned,
    not a second construction: re-deriving a host here would be this suite
    restating otto's answer, the drift ``tests/_fixtures/profiles.py`` exists
    to prevent, and it would keep passing after the factory stopped agreeing.

    THE CALL IS NOT THE WHOLE STORY, and the difference cost this item a task.
    The bed's own fixtures make that call INSIDE an installed ``OttoContext``
    whose lab holds the hop targets, and a host this function builds carries
    no lab of its own -- so for the 20 hopped cells, and for ``test2``'s 3
    console cells whose console server resolves the same way a hop does, the
    call alone produces a host that cannot resolve its way in. ``_opener_for`` below supplies the
    context; ``tests/conformance/_lab_context.py`` is where it comes from.

    THE PIN IS THE WHOLE POINT OF THIS VENUE. An opener that built the entry
    unpinned would get whichever ``(term, transfer)`` the host defaults to,
    which is one row per host -- exactly what
    ``tests/integration/host/test_host_contract.py`` already covers -- and the
    crossing this lane exists for would silently collapse into it while every
    cell id still claimed the pair it was drawn for.

    Two layers make a WRONG pin visible, because they catch different wrongs:

    - the factory validates the pin against the menu the host resolved, so a
      pair outside it raises. Measured against this lab data:
      ``{"term": "ssh"}`` on ``bb1161`` raises ``term 'ssh' is not in this
      host's term menu ['telnet']``, and ``{"transfer": "scp"}`` on
      ``zephyr37_fat`` raises the transfer analogue.
    - that check cannot see a pin that is wrong but IN the menu -- passing
      ``host.valid_terms[0]`` for every cell would satisfy it on every one --
      so the built host is asked what pair it came out with and compared
      against the cell's. ``tests/unit/test_conformance_bed.py`` runs that
      comparison over the whole space with no bed.

    ``_ensure_custom_frames`` first, and not defensively: ``zephyr27_fat``
    declares ``command_frame: "zephyr-inline"``, a class that lives in
    ``tests/custom_hosts`` rather than in otto, and the root conftest's
    ``_isolate_registries`` fixture evicts the registering module per test.
    Resolution registers it once at collection; an opener that relied on that
    surviving would build or fail depending on what else the session had
    collected -- the invocation-shape dependence that function's own
    docstring was written for.

    *session_setup* names a registered hook for the host to carry, which is
    how a hooked cell sends ``exec`` to a pooled session with a terminal
    (``tests/conformance/_entry.py``); the caller registers it first.

    *login* selects which of the entry's ``creds`` the host logs in as
    (:func:`tests._fixtures.labdata.host_data_as`: that cred moves to the
    front; ``None`` keeps the lab's order; a *login* the entry does not hold
    raises).

    *options* overrides option blocks of the entry, merged per key: for
    ``{"nc_options": {"port_strategy": "ss"}}`` the entry's own
    ``nc_options`` keep every field but ``port_strategy``. ``None`` builds
    the entry as the lab declares it. The netcat contract
    (``tests/conformance/test_nc_rung_contract.py``) pins its rungs and selects
    its implementation this way.

    *entry_transform* is applied to a deep copy of the entry (after *login*'s
    reorder, before the pin) and the host is built from what it returns: the
    proxied leg's opener (``tests/conformance/_entry.py``, ``leg_entry``).

    *read_entry* reads the entry: :func:`~tests._fixtures.guest_lease.bed_entry`, which
    every host that is opened takes, so that a guest with copies is opened at the copy this
    process leases; :func:`~tests._fixtures.guest_lease.lab_entry` for a host that is built
    to be read and never dialled.
    """
    _ensure_custom_frames()
    entry = read_entry(cell.element, login, BED_TECH)
    if entry_transform is not None:
        entry = entry_transform(copy.deepcopy(entry))
    pinned = {**entry, "term": cell.term, "transfer": cell.transfer}
    if session_setup is not None:
        pinned["session_setup"] = session_setup
    for key, override in (options or {}).items():
        pinned[key] = {**(entry.get(key) or {}), **override}
    host = create_host_from_dict(pinned, element=element_for(cell.element, BED_TECH))
    if (host.term, host.transfer) != (cell.term, cell.transfer):
        raise RuntimeError(
            f"bed cell {cell.element}:{cell.term}:{cell.transfer} built a host reporting "
            f"{host.term}/{host.transfer} instead -- the cell's pair did not reach the "
            f"factory, so this cell is measuring a transport nobody drew"
        )
    return host


async def _require_an_answer(cell: "Cell", host: "RemoteHost") -> None:
    """Fail loudly, naming the host, unless *host* answers a connect probe.

    Spec s4, verbatim: *"A host that should be reachable in the selected venue
    and is not fails loudly, naming the host -- never a skip."* This is where
    that happens, and it is not decoration over what otto already does.
    MEASURED, both halves:

    - :meth:`~otto.host.host.BaseHost.__aenter__` returns ``self`` and
      contacts NOTHING (``src/otto/host/host.py``), so an opener that only
      entered the host would hand a contract a host it had never reached.
    - the first command against an unreachable host raises a bare
      ``ConnectionRefusedError: [Errno 111] Connect call failed
      ('127.0.0.1', 45247)`` -- measured here against a closed local port.
      That names an address and a port and NOT the element, which is the one
      thing spec s4 requires it to name.

    :meth:`~otto.host.remote_host.RemoteHost.verify_connection` is otto's own
    answer to "is this host there", family-specific through
    ``_probe_connection`` (unix dials its term channel and warms FTP when the
    transfer is ``ftp``; embedded opens its single console), and it runs NO
    command -- so this needs no per-kind probe command and cannot drift from
    what otto considers a connection. It reports the reason as a
    ``CommandResult`` rather than raising, which is why this reads
    ``status.is_ok`` instead of catching.

    NEVER ``pytest.skip``. A skipped cell reports success for a contract
    nobody ran, and the sampler has already announced that cell as drawn.
    """
    try:
        probe = await asyncio.wait_for(host.verify_connection(), _ANSWER_TIMEOUT_S)
    except (TimeoutError, asyncio.TimeoutError) as exc:
        raise RuntimeError(_did_not_answer(cell, f"no answer within {_ANSWER_TIMEOUT_S}s")) from exc
    if not probe.status.is_ok:
        raise RuntimeError(_did_not_answer(cell, probe.output))


def _did_not_answer(cell: "Cell", detail: str) -> str:
    """The loud-failure text, in one place so both callers name the host alike."""
    return (
        f"bed host {cell.element!r} is in the bed lab data but did not answer over "
        f"{cell.term}/{cell.transfer}: {detail}. The bed venue never skips -- a "
        f"skipped cell reports success for a contract nobody ran."
    )


# Where a transfer to a POSIX bed host is staged. THE ONE VALUE ON THIS PATH
# OTTO DOES NOT ANSWER, and it is named here rather than derived because there
# is nothing to derive it from: `UnixHost.default_dest_dir` defaults to an
# empty `Path()`, which `RemoteHost._resolve_dest` returns UNCHANGED -- so the
# landing directory becomes whatever the transport resolves a relative path
# against, the login directory, whose writability is a property of the account
# rather than of the host. `tests/conftest.py` already made this call for
# these hosts: `_UNIX_KIT` and `_BUSYBOX_KIT` both declare
# `temp_remote_dir="/tmp"`, and `tests/integration/host/test_host_contract.py`
# transfers there against `test1` and all five BusyBox guests on every run of
# that tree. This is that value, not a second scheme -- and a host that
# DECLARES a `default_dest_dir` in lab data overrides it below without an edit
# here.
_POSIX_SCRATCH_DIR = Path("/tmp")


def bed_scratch_dir(element: str) -> "Path | None":
    """Where a transfer to *element*'s host lands ON THE DEVICE, or None when nowhere does.

    OTTO'S ANSWER, ASKED OF THE HOST OTTO BUILT, in the order otto itself
    resolves it -- not a table keyed by element and not a predicate of this
    suite's own. `tests/conftest.py`'s `_zephyr_kit` is the prior art and its
    docstring is the reason: `build_filesystem` is *"one source of truth for
    'where does this FS live on the device', shared with the production
    factory"*, so a new guest added to `lab.json` gets a correct path here for
    free. This asks one layer higher than that helper does -- the built host
    rather than `build_filesystem` directly -- because
    :class:`~otto.host.embedded_host.EmbeddedHost` is what turns the declared
    variant into a landing directory, and asking it covers the `fat-ram` ->
    ``/RAM:`` and `littlefs` -> ``/lfs`` resolution AND a per-host
    `default_dest_dir` override in one read.

    KEYED BY ELEMENT AND BUILT UNPINNED, which is the same shape
    :func:`tests._fixtures.profiles.axes_for` uses and not an accident of
    convenience. A cell's ``(term, transfer)`` pin cannot move where a file
    lands -- measured, `test1`'s eight cells all answer ``/tmp`` -- so the
    question has no cell in it. Going through :func:`build_bed_host` instead
    would ALSO make space RESOLUTION depend on the seam this module's opener
    tests stub to control what gets OPENED: measured, four of them replace
    `build_bed_host` with a probe double and every one of them broke the
    moment resolution started calling it. Two concerns, one seam, and the
    double would have had to grow fields it has no business carrying.

    Three answers, measured against this lab data:

    - ``None`` for the three guests declaring ``filesystem: "none"``
      (`zephyr37_nofs`, `zephyr37_llext`, `zephyr44_llext`). NOT this
      module's judgement: their filesystem reports ``supports_transfer``
      False, which is the very flag
      ``otto.host.transfer.console.ConsoleFileTransfer`` short-circuits
      ``run_put`` and ``run_get`` on -- so otto answers "nowhere", loudly
      and by design, and this reads that answer rather than restating it.
      Verified rather than assumed: ``build_filesystem("none").mount`` is
      ``None`` and ``supports_transfer`` is ``False``.
    - the resolved mount for the four guests that have one: ``/RAM:`` for
      `zephyr37_fat` and `zephyr27_fat`, ``/lfs`` for `zephyr37_lfs` and
      `zephyr44_lfs`. Read off ``default_dest_dir``, which
      ``EmbeddedHost.__post_init__`` resolves FROM ``filesystem.mount``, so a
      lab entry that overrides the landing directory is honoured here without
      an edit.
    - :data:`_POSIX_SCRATCH_DIR` for the nine POSIX hosts, whose
      ``default_dest_dir`` otto leaves at its empty default.

    THE NO-FILESYSTEM CHECK MUST PRECEDE THE ``/tmp`` FALLBACK, and be exact
    about which ordering that is -- an earlier draft of this paragraph said
    the check had to come before the ``default_dest_dir`` branch, and a
    mutation measured that FALSE: swapping those two adjacent branches leaves
    all 67 hostless tests green, because a filesystem-less host reports the
    empty ``default_dest_dir`` (measured, `zephyr37_nofs` reports
    ``PosixPath('.')``) and so never takes that branch either way. What is
    real is the fallback: drop the check, or move it behind
    :data:`_POSIX_SCRATCH_DIR`, and all three no-filesystem guests are handed
    ``/tmp``. Their cells then look applicable while every transfer against
    them fails -- measured, both mutations red on four tests, the first being
    ``assert [] == ['zephyr37_llext', 'zephyr37_nofs', 'zephyr44_llext']``.
    """
    host = _unpinned_bed_host(element)
    if isinstance(host, EmbeddedHost) and not host.filesystem.supports_transfer:
        return None
    if host.default_dest_dir != Path():
        return host.default_dest_dir
    return _POSIX_SCRATCH_DIR


def _unpinned_bed_host(element: str, *, term: "str | None" = None) -> "BaseHost":
    """*element*'s host as its lab entry declares it, with no cell's pair pinned.

    *term*, where given, is the one it is built for: what the way to a host depends on
    (:func:`bed_route_facts`), its transfer left as the entry declares it.

    The construction :func:`bed_scratch_dir` and the login facts in
    :func:`bed_space` both read; see the former for why it is not
    :func:`build_bed_host`.
    """
    _ensure_custom_frames()
    pin = {} if term is None else {"term": term}
    return create_host_from_dict(
        {**lab_entry(element, tech=BED_TECH), **pin}, element=element_for(element, BED_TECH)
    )


def bed_exact_output(cell: "Cell") -> "Limitation | None":
    """The output limitation *cell*'s host declares (:func:`declared_exact_output`).

    Read off the host otto builds from the lab entry pinned to *cell*'s pair,
    which dials nothing: only a ``console`` cell can declare one.
    """
    return declared_exact_output(build_bed_host(cell, read_entry=lab_entry))


def bed_host_id(element: str) -> str:
    """The id otto gives *element*'s host, the name a command line reaches it by.

    Read off the host otto builds from the entry (:func:`_unpinned_bed_host`):
    a BusyBox guest's id is not its element (``bb1161`` builds as
    ``bb1161-qemu``).
    """
    return _unpinned_bed_host(element).id


def bed_lab_of(element: str) -> str:
    """The lab of :data:`BED_LABS` *element*'s cells are crossed under.

    The first that holds it, as :func:`bed_topology` keeps an element's first
    appearance (``test1`` is in both ``unix`` and ``busybox``).
    """
    for lab in BED_LABS:
        if any(cell.element == element for cell in axis_space(lab, BED_TECH)):
            return lab
    raise ValueError(f"{element!r} is in none of the bed's labs {BED_LABS}")


def bed_login(element: str, term: str, host: "BaseHost | None" = None) -> "str | None":
    """The login *element*'s session over *term* authenticates as, read off its lab entry.

    *host* is *element*'s unpinned host when the caller has built it already.
    """
    built = _unpinned_bed_host(element) if host is None else host
    return login_on(dict(lab_entry(element, tech=BED_TECH)), term, family=family_of(built))


def ssh_default_cell(element: str) -> "Cell":
    """*element*'s cell over ``ssh`` with the transfer its lab entry defaults to.

    The transfer is read off the host otto builds from the entry unpinned
    (:func:`_unpinned_bed_host`), never named here. Raises when *element*'s
    term menu has no ``ssh``: the caller needs an ssh host, and another term
    would build a host it cannot use.
    """
    cell = _offered_ssh_cell(element)
    if cell is None:
        raise ValueError(f"{element!r} is not a host offering an ssh term")
    return cell


def _offered_ssh_cell(element: str) -> "Cell | None":
    """:func:`ssh_default_cell`, or ``None`` where *element*'s term menu has no ``ssh``."""
    host = _unpinned_bed_host(element)
    if not isinstance(host, RemoteHost) or "ssh" not in host.valid_terms:
        return None
    return Cell(element, "ssh", host.transfer)


def setup_cell(cell: "Cell") -> "Cell | None":
    """The cell *cell*'s device is prepared through, apart from the host it judges: its own
    over ``ssh``, where its lab entry offers ``ssh`` and no hop. ``None`` where files are
    placed through the judged host itself: a cell over ``ssh``, and a device that is not
    reached that way.

    THE ONE DECISION of it, for a base cell and, through it, for its legs
    (:func:`_bed_leg`). Over ``ssh`` an elevated command answers several times sooner than
    over ``telnet`` or a console, and the judged session carries only what a contract
    asks of it. A console serves one client, and this is never a second one of it.
    """
    if lab_entry(cell.element, tech=BED_TECH).get("hop") is not None:
        return None
    apart = _offered_ssh_cell(cell.element)
    return None if apart is None or apart.term == cell.term else apart


def _prepared(base: ResolvedCell) -> ResolvedCell:
    """*base* with the setup host :func:`setup_cell` names, and the login it declares.

    Raises:
        RuntimeError: that login is not *base*'s, as a credential scoped to one protocol can
            make it: the facts a cell's files are placed by are its own login's.
    """
    apart = setup_cell(base.cell)
    if apart is None:
        return base
    login = bed_login(apart.element, apart.term)
    if login != base.login:
        raise RuntimeError(
            f"{base.cell.element}: its lab entry logs in over {apart.term} as {login!r} and over "
            f"{base.cell.term} as {base.login!r}; the files of a cell are placed as its own login"
        )
    return dataclasses.replace(
        base, open_setup_host=_opener_for(apart), setup_login=login, setup_term=apart.term
    )


def _scratch_for(dest: "Path | None") -> "Callable[[Path], Path] | None":
    """Wrap *dest* in the shape :class:`ResolvedCell.remote_scratch` carries.

    The argument is the test's local ``tmp_path`` and this venue ignores it:
    a bed cell's remote directory is on the far side of a hop, and the runner
    path the hermetic venue answers with would be exactly the bug this task
    was written to fix (``scp: /tmp/pytest-of-vagrant/.../remote: No such file
    or directory``, on every bed cell). The parameter exists because the
    HERMETIC venue's answer genuinely needs it.
    """
    if dest is None:
        return None

    def scratch(_tmp_path: Path) -> Path:
        return dest

    return scratch


def _opener_for(
    cell: "Cell",
    *,
    session_setup: "str | None" = None,
    login: "str | None" = None,
    options: "Mapping[str, Mapping[str, object]] | None" = None,
    entry_transform: "EntryTransform | None" = None,
) -> "Callable[[], AbstractAsyncContextManager[BaseHost]]":
    """Open *cell*'s real bed host, pinned to its pair, or fail naming the host.

    ONE opener for all three kinds, and that is a finding rather than a
    shortcut. The plan asked for one per kind; measured, the three kinds
    differ in nothing this function does. otto's factory already dispatches
    on ``os_type`` to the right class, and ``verify_connection`` already
    dispatches on the family to the right probe, so a per-kind opener here
    would be the test tree restating otto's dispatch -- and would keep
    agreeing with itself after otto's stopped.

    THE ONE REAL PER-KIND DIFFERENCE IS NOT HANDLED HERE, and it is not
    absent either: a Zephyr console, and any host on the ``console`` term,
    serves exactly ONE client, and the
    serialization for it lives in ``tests/conformance/_console_safety.py``,
    which holds that console EXCLUSIVELY around every item whose DRAWN cell
    opens one. Its docstring is where the mechanism, the rejected options and
    the gaps are argued; the gaps are real (nothing serializes a second pytest
    SESSION, and an item that is not parametrized over ``resolved_cell`` is not
    covered at all). Two clients on one console can re-initialise the guest's
    telnet backend, after which it refuses every connection until ``make
    qemu-restart`` (issue #260). Worth repeating one measurement from there,
    because the hazard is not the obvious shape: a Zephyr host reports a single
    ``(term, console)`` pair, so there is ONE cell per guest and two Zephyr
    cells can never name the same one -- what collides is the contract items
    of ONE cell, which this tree's default ``-n auto`` scatters across
    workers. (``test2``'s three console cells DO name one serial line; the
    exclusive hold spans every console cell, so they are serialized too.)

    Built per cell, never per session: a contract that leaves a host's
    session in a bad state must not make the next cell's result depend on the
    order the sampler drew them. The host is entered as a context manager so
    its transports are closed even when the probe below raises.

    THE LAB CONTEXT WRAPS THE WHOLE OPEN, and 23 of the 47 cells cannot open
    without it (20 declare a hop; ``test2``'s 3 console cells name a console
    server, which otto resolves through the same lab lookup). A host
    `create_host_from_dict` builds from one lab entry has no `_lab`
    back-reference, so `RemoteHost._build_hop_transport` falls back
    to the active `OttoContext` to resolve its hop -- and this tree installs
    none, which is why the BusyBox and Zephyr guests failed before any
    transport existed. `tests/conformance/_lab_context.py` is the installer
    and its docstring argues why it lives in the OPENER rather than in a
    conftest fixture, and why this venue duplicates
    `tests/integration/host/conftest.py`'s `_install_integration_lab` instead
    of sharing it. It brackets `build_bed_host` as well as the open, which is
    what the integration tree's module-scoped install also does -- a host
    built outside a context and opened inside one would be a third
    construction condition nothing else in the suite uses.

    *session_setup* is passed through to :func:`build_bed_host`: the
    hooked cell's opener is this one with a hook. *login* is passed
    through the same way (:meth:`BedCell.open_host_as`), and so are *options*
    (:meth:`BedCell.open_host_with`) and *entry_transform* (the proxied leg).

    The opener also closes every host of the lab it installs, once the
    guest's own close has run and whether or not the open or the body
    raised. A caller that observes from a hop, as a probe does, runs commands
    on the lab's hop object and so opens a session there; the opener built
    that object and is the only thing that holds it, so nothing else would
    close it. Closing a host that never opened anything does nothing. Each
    close is one guarded teardown step, so a failing one is logged and the
    others still run.
    """

    @contextlib.asynccontextmanager
    async def opener() -> "AsyncIterator[BaseHost]":
        with bed_lab_context(BED_TECH, read_entry=bed_entry) as lab:
            try:
                host = build_bed_host(
                    cell,
                    session_setup=session_setup,
                    login=login,
                    options=options,
                    entry_transform=entry_transform,
                )
                async with host:
                    await _require_an_answer(cell, host)
                    yield host
            finally:
                for lab_host in lab.hosts.values():
                    with teardown_step(lab_host.id, "bed lab host close"):
                        await lab_host.close()

    return opener


def _bed_legs(base: ResolvedCell, entry: "dict[str, Any]", family: str) -> ResolvedCell:
    """*base* carrying each of its legs (:data:`~tests.conformance._entry.ALL_LEGS`), each
    built by the venue's opener from *entry* and set up by :func:`_bed_leg`."""
    open_for = partial(_transformed_opener, base.cell)
    switch_user = base.switch_user

    def path_leg(leg: str, middle: "tuple[str, ...]") -> "ResolvedCell | None":
        built = leg_cell(
            base,
            entry,
            leg=leg,
            login=switch_user,
            middle=middle,
            open_host_for=open_for,
            sudo=BED_SUDO,
        )
        return _bed_leg(base, built)

    middle = chain_middle(entry, base.cell.term, family=family)
    own = own_credential_cell(base, entry, open_host_for=open_for, sudo=BED_SUDO)
    return dataclasses.replace(
        base,
        proxied=path_leg(PROXIED, ()),
        chained=path_leg(CHAINED, (middle,)) if middle else None,
        own_credential=_bed_leg(base, own),
    )


def _bed_leg(base: ResolvedCell, built: "ResolvedCell | None") -> "ResolvedCell | None":
    """*built*, a leg of *base*, its files placed and removed as root through the base
    login, which may sudo on every guest where a leg's login may not: by *base*'s own setup
    host where it has one (:func:`setup_cell`), else by its judged one."""
    if built is None:
        return None
    return dataclasses.replace(
        built,
        open_setup_host=base.open_setup_host or base.open_host,
        setup_login=base.login,
        setup_term=base.setup_term or base.cell.term,
    )


def _transformed_opener(
    cell: "Cell", entry_transform: "EntryTransform"
) -> "Callable[[], AbstractAsyncContextManager[BaseHost]]":
    """:func:`_opener_for` of *cell*, its host built from the entry *entry_transform* returns."""
    return _opener_for(cell, entry_transform=entry_transform)


def _hooked_open(cell: "Cell", session_setup: str) -> "AbstractAsyncContextManager[BaseHost]":
    """:func:`_opener_for`'s open of *cell*, its host carrying *session_setup*."""
    return _opener_for(cell, session_setup=session_setup)()


@dataclass(frozen=True)
class BedCell:
    """One bed cell's topology: which host and term, its venue kind, and how to open it.

    No evidence: nothing here reads a recording or a vocabulary, so
    ``scripts/capture_shell_transcripts.py`` can open a guest that has never
    been recorded. :func:`bed_space` adds the evidence-dependent fields.
    """

    cell: "Cell"
    kind: str
    open_host: "Callable[[], AbstractAsyncContextManager[BaseHost]]"

    @property
    def host_element(self) -> str:
        """The bed element this cell needs, as ``ResolvedCell.host_element`` says it: its own."""
        return self.cell.element

    def open_host_as(self, login: str) -> "AbstractAsyncContextManager[BaseHost]":
        """:attr:`open_host`'s open of this cell, logged in as *login* (one of its lab creds)."""
        return _opener_for(self.cell, login=login)()

    def open_host_with(
        self, options: "Mapping[str, Mapping[str, object]]"
    ) -> "AbstractAsyncContextManager[BaseHost]":
        """:attr:`open_host`'s open of this cell, option blocks overridden by *options*."""
        return _opener_for(self.cell, options=options)()


def bed_route_facts(cells: "Sequence[Cell]") -> "dict[Cell, RouteFacts]":
    """The route facts of each of *cells*, read off a host otto builds from its lab entry.

    One host per element and term, which is all the way to a host depends on, built
    inside the lab context an opener installs, so its hop or console server resolves.
    Nothing is opened.
    """
    hosts: "dict[tuple[str, str], BaseHost]" = {}
    facts: "dict[Cell, RouteFacts]" = {}
    with bed_lab_context(BED_TECH):
        for cell in cells:
            reached = (cell.element, cell.term)
            if reached not in hosts:
                hosts[reached] = _unpinned_bed_host(cell.element, term=cell.term)
            facts[cell] = host_route_facts(
                hosts[reached],
                dict(lab_entry(cell.element, tech=BED_TECH)),
                venue=BED,
                term=cell.term,
                transfer=cell.transfer,
            )
    return facts


def bed_topology() -> "list[BedCell]":
    """Every bed cell the lab data permits, in :func:`bed_space`'s order, with no evidence read.

    Of the hosts of :data:`BED_LABS`, all but those of :data:`HOPS_ONLY`.
    De-duplicated across labs, first appearance winning; :func:`bed_space`
    gives the measurements behind the order and the de-duplication.
    """
    kinds: dict[str, str] = {}
    seen: set[Cell] = set()
    cells: list[BedCell] = []
    for lab in BED_LABS:
        for cell in axis_space(lab, BED_TECH):
            if cell in seen or cell.element in HOPS_ONLY:
                continue
            seen.add(cell)
            if cell.element not in kinds:
                kinds[cell.element] = bed_kind(cell.element)
            cells.append(BedCell(cell=cell, kind=kinds[cell.element], open_host=_opener_for(cell)))
    return cells


def netcat_bed_cell(element: str) -> "BedCell":
    """*element*'s ``nc`` cell over its first non-console term, for a host outside ``BED_LABS``.

    For the hosts of :data:`NETCAT_ONLY_ELEMENTS` only, which the netcat
    contract reaches and :func:`bed_topology` does not. The cell is read off
    the menus otto resolves for the host, as :func:`bed_topology`'s are, and
    opened by the same opener, so a hop through a host of ``BED_LABS`` resolves
    through the same lab context.
    """
    if element not in NETCAT_ONLY_ELEMENTS:
        raise ValueError(
            f"{element!r} is not a netcat-only bed host; its cells are in bed_topology()"
        )
    axes = axes_for(element, BED_TECH)
    for term in axes.terms:
        if term != "console" and "nc" in axes.transfers:
            cell = Cell(element, term, "nc")
            return BedCell(cell=cell, kind=bed_kind(element), open_host=_opener_for(cell))
    raise RuntimeError(f"the bed lab data offers no non-console nc cell for {element!r}")


@functools.cache
def _nc_bed_cells() -> "dict[str, BedCell]":
    """:func:`nc_bed_cell`'s answer for every host that has one, from one :func:`bed_topology`."""
    cells = {element: netcat_bed_cell(element) for element in NETCAT_ONLY_ELEMENTS}
    for bed_cell in bed_topology():
        cell = bed_cell.cell
        if cell.transfer == "nc" and cell.term != "console":
            cells.setdefault(cell.element, bed_cell)
    return cells


def nc_bed_cell(element: str) -> "BedCell":
    """*element*'s ``nc`` cell over its first declared non-console term.

    The one choice of the cell a netcat contract item runs on.
    """
    if element not in _nc_bed_cells():
        raise RuntimeError(f"the bed space offers no non-console nc cell for {element!r}")
    return _nc_bed_cells()[element]


def resolved_bed_cell(element: str, term: str, transfer: str) -> ResolvedCell:
    """THE ONE LOOKUP of the :func:`bed_space` cell of those coordinates.

    Found in the space rather than built, so a caller that names its cell can only get one
    the venue offers: a cell a lab-data edit or a menu change removed fails here by name.

    Raises:
        ValueError: the space offers no such cell, or more than one.
    """
    wanted = (element, term, transfer)
    space = bed_space()
    offered = [(r.cell.element, r.cell.term, r.cell.transfer) for r in space]
    if offered.count(wanted) != 1:
        raise ValueError(
            f"the bed offers {offered.count(wanted)} cells {':'.join(wanted)}, not one; it "
            f"offers for {element!r}: {sorted(t for t in offered if t[0] == element)}"
        )
    return space[offered.index(wanted)]


def bed_space() -> "list[ResolvedCell]":
    """Every ``(host, term, transfer)`` the bed's lab data permits, in pinned order.

    Concatenated lab by lab in :data:`BED_LABS` order, and each lab's cells
    in the order :func:`~tests._fixtures.profiles.axis_space` emits them --
    the lab file's own host order, and within a host the term-major crossing
    of the menus the built host reported. Nothing here sorts: measured,
    ``test2`` reports its terms as ``['telnet', 'ssh', 'console']`` while
    ``test1`` and ``test3`` report ``['ssh', 'telnet']``, so a sort would be this module
    inventing a value the host did not give.

    DE-DUPLICATED ACROSS LABS, first appearance winning, and this fires today
    rather than being defensive: ``test1`` declares membership in BOTH
    ``unix`` and ``busybox`` (measured, ``lab.json``), so the raw
    concatenation has ``test1``'s 8 cells twice. A
    duplicate is not cosmetic here. :func:`tests.conformance._sample.draw`
    samples without replacement and keys its rank on the cell's LABEL, so two
    identical cells get identical ranks and take two of the budget's slots
    between them -- one contract asserted twice while another goes unasserted,
    with the run's own ``drew N of M`` line still reading correctly. They
    would also collide as pytest parametrization ids.

    Exclusions: the hosts of :data:`HOPS_ONLY`, and no cell of any other
    host. Every cell the lab data permits those is offered -- and the spec's
    rule is that a cell the venue cannot build leaves the SPACE, never that
    it is drawn and skipped. The one pair otto refuses to build,
    ``console`` x ``nc`` (a single-client console cannot host nc's second
    session), never reaches this function: ``axis_space`` crosses the
    transfer menu otto resolves from on each term, and on ``console`` that
    menu has no ``nc``. The console-safety decision was the one place an
    exclusion might have landed, and it went the other way: the eleven
    single-client console cells are SERIALIZED rather than dropped
    (``tests/conformance/_console_safety.py`` argues why)
    and stay in the space.

    Nor is a cell that has NOWHERE TO PUT A FILE an exclusion from here. The
    three guests declaring ``filesystem: "none"`` carry
    ``remote_scratch=None`` (:func:`bed_scratch_dir`) and stay in the space,
    because a Zephyr host reports a single ``(term, console)`` pair -- so
    dropping the cell would delete the guest and take its exec and timeout
    coverage with it, paying for one inapplicable contract with two
    applicable ones. The narrowing belongs to the CONTRACT that needs a
    remote directory, which declares its applicable domain; see
    ``tests/conformance/test_transfer_contract.py`` and
    ``tests/conformance/conftest.py``'s ``pytest_generate_tests``.
    """
    scratch: dict[str, Path | None] = {}
    words: dict[str, Vocabulary] = {}
    unpinned: dict[str, BaseHost] = {}
    resolved: list[ResolvedCell] = []
    topology = bed_topology()
    routes = bed_route_facts([bed_cell.cell for bed_cell in topology])
    for bed_cell in topology:
        cell = bed_cell.cell
        if cell.element not in words:
            # Per ELEMENT because the QUESTION is per element --
            # `bed_scratch_dir` and `bed_vocabulary` take no cell, and
            # their docstrings give the measurement. One host build for each
            # at resolve time rather than one for each cell.
            scratch[cell.element] = bed_scratch_dir(cell.element)
            words[cell.element] = bed_vocabulary(cell.element)
            # The family and the login's proxy chain are facts of the lab
            # entry, read off the host built from it unpinned -- never the
            # session manager's own answer.
            unpinned[cell.element] = _unpinned_bed_host(cell.element)
        host = unpinned[cell.element]
        entry = dict(lab_entry(cell.element, tech=BED_TECH))
        proxied = proxied_on(entry, cell.term, family=family_of(host))
        switch_user = switch_user_on(entry, cell.term, family=family_of(host))
        login = bed_login(cell.element, cell.term, host)
        if switch_user is not None and switch_user == login:
            raise RuntimeError(
                f"{cell.element}: the second user {switch_user!r} is the login itself"
            )
        sudo = cell_sudo(
            BED_SUDO,
            cell.element,
            login=login,
            switch_user=switch_user,
            asked=password_sudo_on(entry, cell.term, family=family_of(host)),
        )
        if sudo is None:
            raise RuntimeError(
                f"{cell.element}: BED_SUDO has no row for its login {login!r} or its second "
                f"user {switch_user!r}; a sudo fact is measured on the device, never guessed"
            )
        base = ResolvedCell(
            cell=cell,
            kind=bed_cell.kind,
            open_host=bed_cell.open_host,
            remote_scratch=_scratch_for(scratch[cell.element]),
            vocabulary=words[cell.element],
            family=family_of(host),
            proxied_login=proxied,
            password_sudo=sudo.password_sudo,
            switch_user=switch_user,
            proxy_users=proxy_users_on(entry, cell.term, family=family_of(host)),
            server_refused_users=server_refused_users_on(entry, cell.term, family=family_of(host)),
            switch_user_direct=switch_user is not None,
            switch_user_sudo=sudo.switch_user_sudo,
            login=login,
            login_sudo=sudo.login_sudo,
            root_by_name=root_cred_on(entry, cell.term, family=family_of(host)),
            open_shell_host=(
                hooked(partial(_hooked_open, cell)) if cell.term == "ssh" and not proxied else None
            ),
            route_facts=routes[cell],
        )
        resolved.append(_bed_legs(_prepared(base), entry, family_of(host)))
    return resolved
