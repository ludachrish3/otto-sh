"""Version- and build-config-dependent facts about a host's userland.

otto's unix path assumes a GNU/coreutils userland with bash. Where that
assumption is wrong, the answer cannot be derived from anything otto declares
— a BusyBox image can have applets compiled out, and ``sh`` may be ash or
hush — so the DEVICE is the only authority. Each capability here is probed
once, cached for the host's lifetime, and degrades to a documented fallback
when the probe cannot answer.

Declared values in ``userland_options`` win outright and skip the probe
entirely, which is the point of declaring them. The shell is the one
capability declared elsewhere: its declaration is the host's own
``command_frame``.

Probe traffic runs at ``LogMode.NEVER``: it is otto's internal machinery, not
the user's command output, and it would otherwise dominate a session log.
Probe RESULTS are emitted at DEBUG and only at DEBUG — ``LogMode`` governs
command I/O, not record level, so the level is the only thing keeping these
off the console and out of both log files at otto's default ``INFO``. They are
written in a form that can be pasted into ``lab.json`` to skip the probes next
time.

**One round asks about all of them, whatever the caller came for.** There is
no per-capability resolution: :meth:`Userland.resolve` settles everything not
already declared, and every consumer awaits that same whole round. Who reads
what today:

``elevation``
    ``otto.host.privilege.PosixPrivilege._elevate``
``timeout_style``
    ``otto.host.transfer.nc.NcFileTransfer._listener_prefix_for``, and
    :func:`bounded_command`, which spells every other bound otto puts on a
    command it sends (``otto.host.survey.dial.hop_dial_script``) and gives a
    host with no ``timeout`` a POSIX fallback rather than no bound at all
``stat_size``
    ``otto.host.transfer.shell.ShellFileTransfer.run_get`` (via
    ``_remote_size``) — ``transfer/nc.py`` still writes its own remote stat
    at three sites (``stat -c %s`` for PUT's size-back verify, and
    ``stat -L -c '%s %F'`` at both GET prefetches), unrelated to this probe
``base64_flag``
    ``otto.host.transfer.shell.ShellFileTransfer`` (both ``run_put`` and
    ``run_get``), and ``otto.host.file_ops.refuse_if_base64_is_absent``
    (``read_file``/``write_file``, which still hard-code the codec and read
    this only to REFUSE when the device has none). That second reader is why
    :class:`UserlandHost` below exists: it reaches the resolver through the
    host's own hook rather than being handed one, and two mixins now share
    that hook.
``checksum``
    ``otto.host.transfer.shell.ShellFileTransfer`` (both ``_put_one`` and
    ``_get_one``, for post-transfer integrity verification — ``md5sum`` on
    both sides when present, a byte-size comparison via ``stat_size``
    otherwise)
``command_frame``
    ``otto.host.survey.dial.hop_dial_script``. A host that declares
    ``command_frame`` is never probed for it. A measured answer is reported
    and offered as a pin; it does not change the frame a session uses, which
    is the declared one only (see
    :func:`otto.host.session.refuse_if_typed_line_would_be_cut` for why)
``applet_<name>``, one per entry in :data:`PROBED_APPLETS`
    three consumers, and NOT the same one for all seven names -- which is the
    point of a per-name capability. ``applet_uudecode``/``applet_uuencode``
    choose the ``shell`` backend's codec
    (``otto.host.transfer.shell.ShellFileTransfer._select_codec``);
    ``applet_shutdown``/``applet_poweroff`` pick the power-off spelling
    (``otto.host.unix_host.shutdown_command``, the one consumer that ADAPTS
    rather than refusing); ``applet_scp`` refuses an scp transfer to a device
    with no such binary
    (``otto.host.transfer.scp.refuse_if_scp_is_absent``). ``applet_base64``
    and ``applet_nc`` still have none, for different reasons: the codec
    question is answered by ``base64_flag`` above (a spelling, not a
    presence), and ``nc``'s presence is an answer about the NAME ``nc`` while
    the backend execs whatever ``NcOptions.exec_name`` says -- see
    :data:`PROBED_APPLETS`. Read them all through
    :meth:`Userland.has_applet`.

So the first ``run(sudo=True)`` against a host issues up to twelve probes to
read one answer that probes 1-2 settled. The whole round is deliberate — splitting
it means a second set of exec channels against a server that refuses rather
than queues them (see ``_RETRY_COOLDOWN_S``), a second chance to strand a
capability at its cannot-ask default, and a partial ``userland_options``
payload in the pasteable log line — but the price is real and it is stated
here rather than left to be discovered: **up to ``_RESOLVE_BUDGET_S`` (30s)
on the first call, and again on any later call that falls outside
``_RETRY_COOLDOWN_S`` (60s) while the host is still refusing probes.** That
time is NOT charged to the caller's ``timeout=``; see
:meth:`otto.host.host.BaseHost.run`.

Two of the seven applet capabilities have no consumer (``applet_base64``,
``applet_nc``), each for a different reason — see the table above.

Most of the probe COMMAND SPELLINGS here have two other copies, and where a
copy exists all three have to agree: ``tests/busybox/test_applet_contracts.py``
measures them against real BusyBox binaries, and
``tests/unit/host/test_userland.py`` pins the exact list and order this module
issues. They are deliberately NOT shared through an import — a module that
read its spellings from the test that checks them could not be caught
drifting by that test — so each of the three names the other two instead.

That third, Tier 1 copy exists only for spellings with a real ARGUMENT-PARSING
question a BusyBox version could answer differently -- ``timeout``'s
``-t SECS PROG`` vs ``SECS PROG``, ``base64``'s ``-d`` vs ``--decode``,
``stat``'s ``-c %s`` vs ``--format=%s``, and ``wc``'s ``-c <`` vs ``-c FILE``.
``elevation`` (a bare ``command -v`` presence check), ``command_frame`` (a
shell-builtin variable read), and ``checksum`` (its ``_LADDERS``
entry's comment: one spelling, not a contested pair) have no such question, so
Tier 1 carries no copy of theirs and the two-copy rule applies to them
instead. ``checksum``'s OUTPUT format (lowercase hex, matching
``hashlib.md5().hexdigest()``) is substantiated a different way, and no longer
by a probe of its own: the ``shell`` backend VERIFIES every transfer by
comparing a device-side ``md5sum`` against a locally accumulated
:func:`hashlib.md5` digest, so each live round trip in
``tests/integration/busybox_bed/test_shell_codec.py`` is that comparison
succeeding on a real device -- presence and format, and a stronger witness
than a probe command could be.

THE APPLET BATCH'S THIRD COPY IS THE LIVE BED, NOT TIER 1, and that is a
property of what it asks rather than a filing choice. ``_applet_probe_command``
is a shell CONSTRUCT (``for``/``command -v``/``&&``/``||``/``>/dev/null``)
whose answer is "is there an applet by this name", and Tier 1 cannot
substantiate an ABSENCE structurally: it SCOPES PATH to a directory of
symlinks it wrote itself, so a missing applet is missing because Tier 1 did
not shim it. A booted guest's ``/bin`` came from BusyBox's own
``--install -s``, so a name that is not there was compiled out. The copy
therefore lives in
``tests/integration/busybox_bed/test_applet_userland.py``, whose pin-less
recon runs THIS module's own probe text against five real userlands, and the
three-copy rule holds with that file in Tier 1's place.

**The other half of this module is the GAP REGISTRY** (:class:`Gap`,
:data:`GAPS`, :func:`gap_for`, :func:`refuse_if_gapped`, at the bottom of the
file). The capabilities above are what otto ASKS A DEVICE; the registry is what
otto has already MEASURED about a whole class of userland and therefore never
needs to ask again. They sit in one module because they answer the same
question from two directions and a caller usually needs both -- and because a
gap that turns out to be probe-answerable should become a capability here
rather than a second table somewhere else.
"""

import asyncio
import json
import logging
import math
import re
import shlex
import time
from collections.abc import AsyncGenerator, Callable, Coroutine, Iterable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager, nullcontext
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Annotated, Any, Literal, cast

from typing_extensions import final

from ..logger.mode import LogMode
from ..result import CommandResult, Result
from ..utils import Opt, PerLoop, Status, cli_exposed
from .errors import PasswordRefusedError, UnsupportedOnUserlandError
from .host import is_dry_run
from .options import UserlandOptions

if TYPE_CHECKING:
    from rich.table import Table
    from rich.text import Text

    from .host import BaseHost
    from .os_profile import ProfileContext
    from .survey.report import MenuPin

_logger = logging.getLogger(__name__)

# The ``probe`` verb's own logger, for the one warning per contradiction it
# finds. Apart from ``_logger`` on purpose: resolution, which every command
# runs, logs at DEBUG only (``test_userland.py`` holds that by source and by
# record), while a declared value the device contradicts is news the user
# asked ``probe`` for, so it is a WARNING on the console and in the run's logs.
_probe_logger = logging.getLogger("otto.host.probe")

# Indirected so a test can drive resolution's budget from a fake clock instead
# of by waiting, which is what keeps the budget guard off the wall clock.
_monotonic = time.monotonic

# Every probe is a single short command whose only job is to exit 0 or not.
# Bounded so an unreachable or wedged host fails resolution instead of hanging
# the first command the caller actually cares about. Its PRESENCE on the call
# is load-bearing and is pinned -- but its VALUE is NOT free to widen, and
# claiming so was the same fallacy _RESOLVE_BUDGET_S's own comment below
# corrects for that constant: this one is the OTHER half of the same ratio,
# ceil(_RESOLVE_BUDGET_S / _PROBE_TIMEOUT_S), and widening it shrinks how many
# probes one resolution affords exactly as widening the budget grows that
# count. MEASURED, by editing just this constant and running
# tests/unit/host/test_userland.py: 20.0 keeps all 102 tests green (30/20 still
# affords 2 probes, ceil'd); 31.0 already reds
# test_resolution_stops_once_the_whole_budget_is_spent[as-shipped] -- the
# budget now affords only 1 probe instead of 2, so elevation is no longer
# measured before the budget runs out. Widening this safely means changing
# the constant, then running tests/unit/host/test_userland.py and reading
# what reds; that run IS the guard, same as below.
#
# ENFORCED BY US, not by the callee, and the difference is the whole reason
# this number means anything. `_probe` wraps the call in `asyncio.wait_for`
# AND passes the same number down as `timeout=`. That is not belt-and-braces:
# otto's own `UnixHost.exec` applies its `timeout` to the COMMAND and not to
# establishing the SSH connection the command needs first — measured at over
# 120s for a nominal 2s call against an unroutable address. Delete the wrapper
# and every number below becomes fiction on exactly the hosts it exists for.
_PROBE_TIMEOUT_S = 10.0

# Ceiling on one whole resolution, and the reason both numbers have to be read
# together. THE ARITHMETIC: resolution issues at most twelve probes (2 elevation +
# 3 timeout + 2 base64 + 2 stat + 1 checksum + 1 dialect + 1 applet batch),
# so a host that swallows every one of them costs 12 x _PROBE_TIMEOUT_S = 120s
# unbounded. The
# applet batch is ONE probe however many names :data:`PROBED_APPLETS` carries --
# that is the whole point of ``_applet_probe_command``, and it is why adding an
# applet does not move this number; adding or removing a CAPABILITY does, and
# retiring ``nc_dash_n`` is what moved it back from fourteen. resolve() holds its
# lock for that whole span, so on a concurrent consumer — nc's bulk put fans
# its files out and each one awaits resolution — every queued caller waits the
# full span out BEFORE its own timeout starts counting. This budget converts
# that into a stated bound: the deadline is set once per resolution, each probe
# is granted min(_PROBE_TIMEOUT_S, whatever is left), and a probe with nothing
# left is never sent. So a wedged host costs at most ceil(30/10) = 3 probe
# timeouts, not twelve.
#
# What the unreached capabilities get is a NO-INFORMATION DEFAULT, not a "no"
# (see _UNASKABLE_DEFAULTS), and they are asked again on a later resolve()
# because nothing about them was measured. "Later" is the operative word and
# _RETRY_COOLDOWN_S is what supplies it: without a gap between attempts the
# queued callers this paragraph is about would each start their own, and the
# stated bound would be per CALLER rather than per host. With it, the sentence
# above stays true — one attempt's worth of probes, however wide the fan-out.
#
# CEIL, not floor: a probe the budget can only PARTLY afford is still sent,
# granted the remainder rather than the full _PROBE_TIMEOUT_S, which is why the
# total can never exceed this number even though the count rounds up.
#
# A runaway guard, deliberately generous: a healthy host resolves in well under
# a second, and no assertion reads this VALUE — the budget guard recomputes
# ceil(_RESOLVE_BUDGET_S / _PROBE_TIMEOUT_S) from whatever the two constants
# are, and is parametrized over ratios that do NOT divide evenly, because two
# separate defects once hid behind the fact that these two divide exactly.
#
# WHAT NOT TO DO WHEN WIDENING THIS: state a "safe up to N seconds" number in
# this comment. An earlier version of this note did exactly that (first 90s,
# then "corrected" to 100s) and BOTH were wrong -- measured directly by
# editing just this constant and running tests/unit/host/test_userland.py:
# 40.0 keeps all 99 tests green; 41.0 already reds
# test_resolution_stops_once_the_whole_budget_is_spent[as-shipped] on one
# assertion; 90.0 reds the SAME row on a DIFFERENT assertion (see 1. below --
# one test, two distinct ways to fail it, not two tests); 101.0 adds a second
# test failing; 111.0 adds a third. Neither prior number was ever guarded by
# an assertion that reads it, which is exactly how both survived being wrong
# until someone happened to measure them.
#
# RE-MEASURED 2026-08-25, when `nc_dash_n` was retired: the last two moved
# (they were 111.0 and 121.0 while it existed) and the first two did not, and
# the test count fell from 102 to 99 with the three field-parametrized rows
# that capability supplied. That is the whole lesson of this comment in one
# change -- the boundaries are properties of the probe TREE, so a capability
# added or removed anywhere in it shifts the ones that count commands and
# leaves the ones that count budget alone.
#
# There is no clean replacement formula, because the real ceiling is the
# INTERACTION of three unrelated mechanisms in three different tests, not one
# arithmetic bound on probe count:
#
# 1. test_resolution_stops_once_the_whole_budget_is_spent's "as-shipped" row
#    hard-codes what ONE SPECIFIC scripted device (answers only
#    `command -v timeout`) measures at the SHIPPED budget. Widening the
#    budget alone -- with that row's own device script unchanged -- lets
#    LATER probes in that script actually run: at affordable=5,
#    timeout_style stops being merely assumed and becomes genuinely
#    MEASURED (as "absent" -- the same value the assumed default already
#    had, but now a settled one, which changes what as_lab_json() reports),
#    reddening the row's own pasteable-dict assertion (41.0); at affordable=9,
#    stat_size is fully measured too, this time to a VALUE that actually
#    differs from its assumed default ("absent" vs "stat"), reddening the
#    row's whole-map _answers() assertion for an unrelated reason (90.0).
# 2. test_a_wedged_host_is_not_amplified_by_the_fan_out scripts a device
#    where EVERY probe is unreachable. Against that script,
#    the timeout ladder's gate short-circuits (`Userland._walk`) the
#    moment `command -v timeout` itself cannot be asked, so the whole
#    resolution can only ever ISSUE 10 commands (2 elevation + 1 timeout +
#    2 base64 + 2 stat + 1 checksum + 1 dialect + 1 applet batch -- confirmed
#    directly from the failing assertion's own captured call list), never 12,
#    no matter how much budget the caller affords. Once the budget affords 11
#    or more, the test's own `affordable = ceil(budget / probe)` prediction
#    exceeds what the algorithm can structurally send, and
#    `len(runner.calls) == affordable` reds on a probe-tree ceiling that
#    has nothing to do with the time budget (101.0).
# 3. test_every_logger_call_site_is_exercised_at_debug is the third red, at
#    111.0, and it breaks for a reason that has nothing to do with either
#    mechanism above. The "resolution budget spent" line (`_probe`, guarding
#    `if remaining <= 0`) is only emitted when a probe is skipped for lack of
#    budget. Its third scenario scripts a device that ANSWERS
#    `command -v timeout` and swallows everything after it, so unlike (2)
#    nothing short-circuits and all TWELVE commands are reachable -- which is
#    why this boundary sits one `affordable` step past (2)'s rather than on
#    it. Once the budget affords twelve, nothing is ever skipped, that line is
#    never emitted, and the log-site coverage guard reds reporting a call site
#    "never exercised". BEWARE when chasing this one: the failure message is
#    about logging and reads like a logging defect; the actual cause is this
#    constant. Check the budget row of
#    test_resolution_stops_once_the_whole_budget_is_spent (and mechanism 2
#    above) before believing the message.
#
# All three are properties of their SCRIPTS, not of this constant in general
# -- a differently-scripted
# device would move any of the three boundaries. So widening this safely
# means changing the constant, then running tests/unit/host/test_userland.py
# and reading what reds; that run IS the guard, and no number typed into this
# comment can substitute for it.
_RESOLVE_BUDGET_S = 30.0

# Spec: docs/superpowers/specs/2026-08-25-nc-universal-spelling-design.md
PROBED_APPLETS = [
    "base64",
    "nc",
    "poweroff",
    "scp",
    "shutdown",
    "uudecode",
    "uuencode",
]
"""The closed list of applet names :meth:`Userland.has_applet` will answer for.

CLOSED ON PURPOSE, and that is the whole of the typo safety. Every name here
becomes a real capability key (``applet_<name>``, see :func:`applet_capability`)
and a real :class:`~otto.host.options.UserlandOptions` field, so a misspelling
is a ``TypeError`` from the dataclass, an ``extra='forbid'`` validation error
from :class:`~otto.host.option_specs.UserlandOptionsSpec`, or a ``ValueError``
from :func:`applet_capability` -- never a guard that silently never fires.
An OPEN "ask the device about any name" probe would have none of those three.

TAKEN FROM THE :data:`GAPS` RECORDS' OWN ``measured_on`` FIELDS, never invented
-- ``nc`` from the ``nc-transfer`` record, which has since been closed and
whose name stays here because the list is what :meth:`Userland.has_applet`
answers for, not a mirror of the registry. Which piece of work reads which
name, and how far presence actually gets each one:

``base64``, ``uuencode``, ``uudecode``
    codec selection for the ``shell`` transfer backend
    (``todo/busybox-parity-sweep-2026-08-11.md``). Presence IS the question
    here: ``base64`` is absent on 1.16.1 and present from 1.21.1, and
    ``uuencode``/``uudecode`` round-trip on all five rows. Both halves of the
    uu pair are listed because a build is free to compile out either one and
    the backend needs both (PUT decodes on the device, GET encodes on it).
``shutdown``, ``poweroff``
    the ``shutdown-command`` surface, and the pair otto ACTS on rather than
    refuses. Presence IS the question, and it is a CHOICE between two names:
    ``shutdown`` is absent and ``poweroff`` present on all five rows, so
    :func:`otto.host.unix_host.shutdown_command` reads both and emits whichever
    the device has. Only a device answering ``absent`` to both is refused.
``scp``
    the ``scp-transfer`` surface, and the one entry where presence is the WHOLE
    question. ``scp`` is a remote BINARY the legacy protocol execs by name,
    absent on all five rows, and :class:`~otto.host.options.ScpOptions` carries
    no binary-name override -- so unlike ``nc`` below there is no second name
    the answer could be about, and unlike ``shutdown``/``poweroff`` above there
    is no alternative spelling to adapt to.
    :func:`otto.host.transfer.scp.refuse_if_scp_is_absent` reads a SETTLED
    ``absent`` here and declines the transfer; a device that answers
    ``present``, or one that could not be asked, transfers exactly as it did
    before that guard existed.
``nc``
    the ``nc`` transfer backend, and the one entry whose answer is not about
    the binary otto will actually exec.
    :attr:`~otto.host.options.NcOptions.exec_name` chooses that, and it may
    name a binary (``ncat``, ``netcat``) this closed list does not carry at
    all, so ``present`` says nothing about WHICH netcat answered. Only the
    ``absent`` direction is a conclusion, and only about the name ``nc``
    itself: nothing to run is nothing to run. There is no second,
    option-shaped question beside this one any more -- the backend emits one
    spelling every measured netcat accepts, which is what closed the
    ``nc-transfer`` record (the nc universal-spelling spec).
    This entry has no consumer.

WHAT IS DELIBERATELY NOT HERE. ``sftp-transfer`` is a blocked surface too
and it gets NO entry, because its question is not a PATH-applet question and a
capability that answered it wrongly would be worse than none. That record's own
``measured_on`` names an ABSOLUTE path -- ``/bin/sh: /usr/lib/sftp-server: not
found`` -- and an sftp-server binary is not on ``PATH`` on a healthy GNU host
either (Debian ships ``/usr/lib/openssh/sftp-server``), so ``command -v
sftp-server`` answers "absent" on hosts where sftp works perfectly. That is a
false negative in the expensive direction: a refusal built on it would decline
a transfer the device can do. Which path to test, and whether the daemon's
configured subsystem is even reachable as a file, is a design question this
probe does not settle.

THAT QUESTION HAS SINCE BEEN ANSWERED, and the answer is that it has no answer
worth having: no fact available before the operation distinguishes a device
that serves sftp from one that does not, so ``sftp-transfer`` gets no
pre-emptive refusal from anywhere -- not from this probe and not from a
"known paths" list, which would fail the same way on the first unusual distro.
Its paths are :data:`PATH_ATTRIBUTED` instead: the attempt is made, and the
failure it produces is translated into the record's words. Read that state for
why an exclusion here is the beginning of that story rather than a gap in it.
"""

SUDO_FORM_SHELL = "shell"
"""An ``exec`` under sudo is one sudo call running the whole command in the login's shell."""

SUDO_FORM_VALIDATE = "validate"
"""An ``exec`` under sudo validates first (``sudo -S -v``), then runs ``sudo -n <cmd>``."""

SUDO_FORM_ADVICE = (
    " If the login may use sudo, set userland_options.sudo_form to 'shell' or 'validate' to "
    "skip this check."
)
"""The last sentence of sudo's refusal, which says to pin the form so ``sudo -l`` is never asked.

Its own constant so ``probe`` can leave it out where the form is pinned
already (``_sudo_form_unmeasured_why``)."""

APPLET_PRESENT = "present"
"""The device resolved this name to something it can run."""

APPLET_ABSENT = "absent"
"""The device resolved this name to nothing. A MEASUREMENT, not a refusal."""

_APPLET_PREFIX = "applet_"
# The capability key and the `UserlandOptions` field share this prefix, and the
# sharing is load-bearing rather than tidy: `_resolve_once` reads a declaration
# through `Userland._declared` for the fixed six, and the applet block
# reads its declarations exactly the same way. A prefix written twice would let
# the two drift into a declaration nothing consults.


_KILL_GRACE_S = 2
"""Seconds between the fallback's ``TERM`` and its ``KILL``, as ``timeout -k`` would give."""

_FALLBACK_WATCHER = (
    "(trap 'kill $s 2>/dev/null; exit 1' TERM; sleep {n} & s=$!; wait $s && kill -{sig} $p) "
    "9<&- >/dev/null 2>&1"
)
"""One watcher of the fallback: after *n* seconds, send *sig* to the command.

Stopped early (the command finished), it kills its own ``sleep`` and exits 1,
so ``wait`` on it tells a watcher that fired (0) from one that was stopped.
It closes fd 9, the saved standard input, so a watcher never holds the
caller's input open."""


def bounded_command(command: str, seconds: float, *, timeout_style: "str | None") -> str:
    """Return *command* run under a time bound of *seconds*, spelled for *timeout_style*.

    The one place a command otto sends to a host is bounded (issue #1765).
    ``coreutils`` uses the host's own ``timeout`` with *seconds* as given.
    ``dash-t`` (BusyBox's ``timeout -t``) uses it too, rounded up to whole
    seconds, which every BusyBox ``timeout`` parses. Any other style
    (``absent``, or ``None`` when nothing was measured) gets a POSIX ``sh``
    equivalent that needs only ``sleep``, ``kill`` and ``wait``, likewise in
    whole seconds: the command runs in the background, a watcher sends it
    ``TERM`` after the bound and another ``KILL`` two seconds later, and the
    exit status is the command's own, or ``124`` when the ``TERM`` was sent,
    as ``timeout`` reports.

    *command* is shell text: a simple command, without a trailing ``&`` or
    ``;``. Append its redirections at the call site; in the fallback they
    apply to the ``sh -c`` and reach the command through it, standard input
    included (it is kept, not the ``/dev/null`` a background command gets).

    Like BusyBox ``timeout``, the fallback stops the command itself, not the
    processes it started. The ``sh -c`` has no job control, so no job notice
    reaches the output otto reads. At the boundary the status can read either
    way: a command that exits just as the ``TERM`` is sent may report ``124``,
    and one the ``TERM`` reached as it was exiting may report ``143``.

    >>> from otto.host.userland import bounded_command
    >>> bounded_command("cat", 2.5, timeout_style="coreutils")
    'timeout 2.5 cat'
    >>> bounded_command("cat", 2.5, timeout_style="dash-t")
    'timeout -t 3 cat'
    >>> fallback = bounded_command("cat", 2.5, timeout_style="absent")
    >>> fallback.startswith("sh -c 'exec 9<&0; 0<&9 9<&- cat & p=$!;")
    True
    >>> "sleep 3 & s=$!; wait $s && kill -TERM $p" in fallback
    True
    >>> "sleep 5 & s=$!; wait $s && kill -KILL $p" in fallback
    True
    """
    if timeout_style == "coreutils":
        return f"timeout {seconds:g} {command}"
    t = max(1, math.ceil(seconds))
    if timeout_style == "dash-t":
        return f"timeout -t {t} {command}"
    script = (
        f"exec 9<&0; 0<&9 9<&- {command} & p=$!; "
        f"{_FALLBACK_WATCHER.format(n=t, sig='TERM')} & w=$!; "
        f"{_FALLBACK_WATCHER.format(n=t + _KILL_GRACE_S, sig='KILL')} & k=$!; "
        "wait $p 2>/dev/null; rc=$?; kill $w $k 2>/dev/null; "
        "wait $w 2>/dev/null && rc=124; wait $k 2>/dev/null; exit $rc"
    )
    return f"sh -c {shlex.quote(script)}"


def applet_capability(applet: str) -> str:
    """Return the capability key for *applet* -- ``"scp"`` -> ``"applet_scp"``.

    The bridge between the two vocabularies, and the reason a consumer can ask
    :meth:`Userland.is_settled` about an applet without spelling the prefix by
    hand. ``is_settled(f"applet_{name}")`` would work and is exactly what this
    exists to stop: an f-string bypasses the closed list, so a typo becomes a
    key ``is_settled`` rejects at the wrong moment (or, worse, one it accepts
    because the typo happened to name another capability).

    Raises:
        ValueError: *applet* is not in :data:`PROBED_APPLETS`. Loud for the
            same reason :meth:`Userland.is_settled` is loud about an unknown
            key -- a consumer gating a refusal on a name nothing probes has a
            guard that cannot fire.
    """
    if applet not in PROBED_APPLETS:
        raise ValueError(
            f"{applet!r} is not an applet this module probes; it asks about {PROBED_APPLETS}"
        )
    return f"{_APPLET_PREFIX}{applet}"


_APPLET_CONTROL = "echo"
"""The POSITIVE CONTROL carried in every applet batch. Never a reported answer.

WHAT IT DEFENDS AGAINST, which is the failure a naive batch has no way to see:
the loop reports ``<name>=0`` both when the device has no such applet and when
``command -v`` itself is missing or broken, and the second case is an ALL-ZEROS
answer that looks exactly like a device with none of the applets. Recorded as a
measurement, that would settle every capability at ``absent`` on the strength of
a probe that measured nothing.

``echo`` is the control because it is a SHELL BUILTIN -- ``command -v echo``
answers 0 with no dependence on ``PATH``, on an applet symlink, or on
``CONFIG_FEATURE_SH_STANDALONE``, so a zero for it can only mean the primitive
itself did not work. Measured 1 on all five matrix rows (2026-08-14, in a
BusyBox-only chroot). :meth:`Userland._probe_applets` discards the whole batch
when it comes back anything else, which leaves the capabilities UNASKED rather
than answered -- see ``_UNASKABLE_DEFAULTS``.
"""


def _applet_probe_command(applets: "list[str]") -> str:
    """Build the ONE command that answers presence for every name in *applets*.

    O(1) ROUND TRIPS, WHATEVER THE LIST LENGTH, and that is the requirement
    rather than an optimisation: BusyBox devices are typically slow, and a
    per-applet round trip would put one SSH exec channel per name on the same
    path ``_RETRY_COOLDOWN_S`` exists to protect -- against a server that
    REFUSES excess channels rather than queueing them.

    WHAT THAT IS WORTH, measured 2026-08-14 over the since-retired dropbear rig
    (real ssh, rootless dropbear on loopback, BusyBox 1.35.0, connection already
    warm): the batch answered all seven names in a median 10.7 ms, while seven
    separate ``command -v`` execs cost a median 61.2 ms -- 5.7x, and that is
    the FLOOR of the saving rather than a typical figure, because loopback has
    no real latency and the per-channel cost is what a slow device on a real
    path multiplies. Six of the seven channels are also six chances to be
    refused by an sshd at its ``MaxSessions`` ceiling, which is the cost that
    does not show up in a timing.

    ENUMERATION IS NOT AVAILABLE, which is why this is per-name detection at
    all. ``busybox --list`` does not exist on 1.16.1: measured, it exits 1 with
    ``--list: applet not found`` and enumerates nothing -- re-measured on the
    live guests by
    ``tests/integration/busybox_bed/test_applet_userland.py``'s
    ``test_applet_enumeration_is_unavailable_on_the_oldest_row``, and the same
    finding that makes every guest image populate ``/bin`` with
    ``--install -s`` instead. It works on the other four rows, so a probe built
    on it covers four fifths of the matrix and reports success.

    ``command -v``, MEASURED rather than assumed, 2026-08-14, in a BusyBox-only
    chroot on all five matrix rows. It answered correctly on every one --
    ``base64`` absent on 1.16.1 alone, ``scp`` and ``shutdown`` absent on all
    five, ``nc``/``poweroff``/``uuencode``/``uudecode`` present on all five.
    ``which`` and the ``type`` builtin answered identically on those same five
    artifacts, so this is a choice between three things that all work here and
    not a lone survivor: ``command -v`` wins because ``which`` is ITSELF an
    optional applet a build may compile out (in which case it reports every
    name absent -- the all-zeros failure ``_APPLET_CONTROL`` exists for),
    and because it is what the ``elevation`` ladder in ``_LADDERS`` already asks, so
    the module asks its presence questions one way.

    A PROBE IS NOT EXEMPT FROM THE LINE BOUNDS, which is why the length is
    guarded rather than eyeballed. Probes go out through :func:`~otto.host.host.exec_own`, which
    types into a shell session; where that session reads a terminal,
    :data:`PTY_TYPED_LINE_MAX` (4095, minus otto's own BEGIN/END framing)
    applies instead. The shipped seven names emit 135 characters, so the slack
    against the tighter of the two is a factor of about seven -- comfortable,
    and nothing like the three orders of magnitude the exec ceiling suggests.
    ``test_the_batch_fits_the_line_bound_the_tighter_transport_imposes`` runs
    otto's real ``refuse_if_typed_line_would_be_cut`` over this command, so
    the guard is the RELATIONSHIP and neither number is retyped: a list long
    enough to approach the bound reds there rather than truncating on a device.
    """
    names = " ".join([_APPLET_CONTROL, *applets])
    return (
        f'for a in {names}; do command -v "$a" >/dev/null 2>&1 && echo "$a=1" || echo "$a=0"; done'
    )


def _parse_applet_answers(output: str) -> "dict[str, bool]":
    """Parse ``<name>=1``/``<name>=0`` lines into a map. Unknown shapes are dropped.

    Dropping rather than raising, and the verdict is not this function's: the
    CALLER compares the parsed map against exactly the names it asked for (see
    ``Userland._probe_applets``), so an unparseable line reaches it as a
    MISSING answer and discards the batch, while a banner line that happens to
    parse reaches it as an EXTRA key and discards it too. Both are the safe
    direction. Raising here would instead turn a chatty login shell into a
    resolution error rather than an unasked capability.
    """
    answers: dict[str, bool] = {}
    for line in output.splitlines():
        name, sep, value = line.strip().partition("=")
        if sep and value in ("0", "1"):
            answers[name] = value == "1"
    return answers


# What each capability answers when its probes could not be ASKED — the
# transport raised, or the budget above ran out before the command was sent.
#
# NOT the same as the answer for a device that says "no", and conflating the
# two is the defect this table exists to prevent. A probe that exits non-zero
# is a measurement; a probe that never arrived is an absence of one, and every
# value here is therefore WHAT OTTO DID BEFORE IT ASKED ANYTHING:
#
# ``elevation``
#     ``sudo``, which is what :meth:`~otto.host.privilege.PosixPrivilege._elevate`
#     still builds for a host with no resolver at all. The alternative is an
#     outage: an sshd at its ``MaxSessions`` ceiling REFUSES an exec channel
#     rather than queueing it, and reading that refusal as "no sudo here"
#     turns one bad moment into a permanent refusal of every elevated command.
# ``timeout_style``
#     ``absent`` — no prefix, which is the listener nc spawned before the CAP
#     existed. Say the baseline precisely, because there are two and only one
#     of them is flattering: before the cap there was no cap, but the cap's
#     first implementation resolved the convention IN-BAND, spliced into the
#     spawn command, so it could only be lost on a device that genuinely had
#     no usable ``timeout``. Out-of-band, this default is also what a host
#     WITH ``timeout`` gets when its probe round was refused — and for up to
#     ``_RETRY_COOLDOWN_S`` after. That is a real capability regression in
#     that one case, taken because the alternative is worse: guessing a
#     spelling builds ``timeout 3600 nc -l`` on a ``-t`` host, the applet
#     fails to exec ``3600``, and nothing listens at all. See
#     ``NcFileTransfer._listener_prefix_for``, which enumerates the four ways
#     the cap is lost.
# ``base64_flag``
#     ``absent``, because the alternative is to claim a decode flag works and
#     build a command that fails. Two consumers read it and they treat this
#     value DIFFERENTLY, which is a property of the consumer and not of the
#     table: :class:`~otto.host.transfer.shell.ShellFileTransfer` refuses a
#     transfer on ``"absent"`` however it got there (base64 is the whole
#     backend, so there is nothing to degrade to), while
#     ``otto.host.file_ops.refuse_if_base64_is_absent`` refuses only when the
#     absence was SETTLED -- see :meth:`Userland.is_settled`. An assumed value
#     is exactly what otto did before it asked anything, so a guard that
#     refused on one would convert a refused probe round into "this device has
#     no base64", which is the expensive direction.
# ``stat_size``
#     ``stat``. ``transfer/nc.py`` has always sized remote files with `stat`
#     (three call sites -- `-c %s` for PUT's verify, `-L -c '%s %F'` at both
#     GET prefetches), so this is the status quo; ``absent`` would be a
#     capability regression rather than a neutral guess.
# ``checksum``
#     ``absent`` — and the reasoning here is the OPPOSITE of ``stat_size``'s.
#     ``stat_size``'s default encodes the status quo (nc already assumed
#     ``stat`` before this table existed); ``checksum`` has no status quo to
#     preserve, because nothing consumed a checksum capability before this
#     one was added. What ``absent`` actually buys is degrading to the check
#     that ALWAYS works: :class:`~otto.host.transfer.shell.ShellFileTransfer`
#     falls back to a byte-size comparison via ``stat_size`` when
#     ``checksum == "absent"``, and that fallback never depends on a binary
#     otto never confirmed exists. Defaulting to ``"md5sum"`` instead would
#     do the opposite of degrading safely: an unasked host would have a
#     transfer emit ``md5sum`` on faith, and on the host that could not even
#     answer the probe that command is exactly the one likely to 127 —
#     turning a transfer that actually landed correctly into a reported
#     failure, not a weaker check.
# ``command_frame``
#     ``bash``. otto's unix path has always assumed it: a session on a host
#     that declares no ``command_frame`` is framed as bash.
# ``applet_<name>``
#     ``present``, for every name, DERIVED rather than typed -- and the six
#     above are the reason it can be one uniform rule instead of seven
#     arguments. Each of those six had to be reasoned about separately because
#     each names a SPELLING otto would emit; an applet capability names only
#     whether otto may reach for a binary at all, and what otto did before it
#     asked anything was reach for it. Before any of these capabilities existed
#     ``Host.shutdown()`` emitted ``shutdown -h now`` unconditionally,
#     ``ScpFileTransfer`` execed ``scp`` unconditionally, and
#     ``ShellFileTransfer`` emitted ``base64`` unconditionally. ``present`` is
#     precisely that status quo, for every name, which is the same standard
#     ``stat_size``'s ``stat`` is held to. ``absent`` would be the expensive
#     direction twice over: a consumer that DEGRADES on the value alone would
#     read a refused probe round as "this device has no scp" and pick a worse
#     backend, and a consumer that REFUSES is already required to check
#     :meth:`Userland.is_settled` first, so ``absent`` buys it nothing.
#
# These are provisional: an unasked capability is not recorded as settled, so
# ``resolve()`` asks again on the next call. See :meth:`Userland.resolve`.
_UNASKABLE_DEFAULTS = {
    "elevation": "sudo",
    "timeout_style": "absent",
    "base64_flag": "absent",
    "stat_size": "stat",
    "checksum": "absent",
    "command_frame": "bash",
    **{applet_capability(a): APPLET_PRESENT for a in PROBED_APPLETS},
}


@dataclass(frozen=True)
class _Arm:
    """One question a capability's ladder asks, and the value a yes means.

    *asks* is the command sent, which is also the key its answer is recorded
    under (:attr:`Userland._evidence`). An applet's arm is the exception: the
    applet batch asks every open name in ONE command, so its *asks* is the
    applet's NAME and its answer is recorded under that.
    """

    value: str
    asks: str
    # Judged on what it PRINTED as well as its exit code: see `Userland._decodes`.
    decodes: bool = False
    # Asked inside the applet batch rather than as a command of its own.
    batched: bool = False


@dataclass(frozen=True)
class _Ladder:
    """A capability's arms in the order the round asks them, and how they read.

    The first arm that answers yes gives the capability its value. When every
    arm answers no, the value is *otherwise*. A *gate* is asked first: a no
    there means *otherwise* without asking any arm, and an unanswered gate
    leaves the capability unanswered. A gate's *value* is never a capability
    value; it is the arm that asks whether the tool is there at all. With
    *preference*, a yes counts only once every earlier arm answered: the arms
    are choices, not spellings of one thing, so a later yes says nothing while
    an earlier one is unknown.
    """

    arms: "tuple[_Arm, ...]"
    otherwise: str
    gate: "_Arm | None" = None
    preference: bool = False

    @property
    def values(self) -> "list[str]":
        """Every value this ladder can measure, and so judge when declared."""
        return [*(arm.value for arm in self.arms), self.otherwise]


# THE ONE PLACE A PROBE SPELLING LIVES. The round walks these to resolve a
# capability, and `Userland.verify` walks the same arms to judge a declared
# value, so the question that measures a value and the question that checks a
# declaration of it cannot drift apart. Keyed exactly as `_UNASKABLE_DEFAULTS`,
# and in the round's order: the fixed six keep the order, spellings and count
# they always had, and the applets come last (see `Userland._resolve_once`).
_LADDERS: "dict[str, _Ladder]" = {
    # sudo > su > none. A PREFERENCE, not two spellings: `sudo` authenticates
    # as the user already logged in and `su -c` as the account being entered,
    # whose password the lab may not hold. So a `su` that answers yes says
    # nothing while `sudo` is unknown, and `none` -- the one answer that makes
    # `_elevate` refuse outright -- needs BOTH arms to have answered no. `su`
    # is still asked when the sudo arm could not be: a host can recover
    # mid-resolution.
    "elevation": _Ladder(
        arms=(_Arm("sudo", "command -v sudo"), _Arm("su", "command -v su")),
        otherwise="none",
        preference=True,
    ),
    # Order does not matter between the two SPELLINGS: each implementation
    # rejects the other's, so the arms are mutually exclusive and converge
    # either way round. Measured against real BusyBox binaries, and pinned by
    # the mutual-exclusivity assertion in `tests/busybox/test_applet_contracts.py`
    # (see the module docstring's note on where the three copies of these
    # spellings live). Being mutually exclusive is also why a spelling that
    # answers yes is a conclusion even if its sibling could not be asked.
    "timeout_style": _Ladder(
        arms=(_Arm("coreutils", "timeout 1 true"), _Arm("dash-t", "timeout -t 1 true")),
        otherwise="absent",
        gate=_Arm("present", "command -v timeout"),
    ),
    "base64_flag": _Ladder(
        arms=(
            _Arm("-d", "echo aGk= | base64 -d", decodes=True),
            _Arm("--decode", "echo aGk= | base64 --decode", decodes=True),
        ),
        otherwise="absent",
    ),
    # Unlike elevation's, these arms are interchangeable -- both answer with a
    # byte count -- so the fallback winning while the preferred arm is unknown
    # is a usable measurement, not a guess.
    "stat_size": _Ladder(
        arms=(_Arm("stat", "stat -c %s /dev/null"), _Arm("wc", "wc -c < /dev/null")),
        otherwise="absent",
    ),
    # One spelling only, unlike stat_size's stat/wc pair: there is no second,
    # widely-available checksum tool to fall back to, so a single probe
    # answers the whole capability the same way command_frame's single
    # `$BASH_VERSION` check does. `< /dev/null` is a redirect, feeding
    # md5sum's stdin -- matching wc's probe, not stat's, which passes
    # `/dev/null` as a positional argument. Only the exit code is read, so a
    # positional `md5sum /dev/null` would answer identically; the redirect
    # form was chosen only to match the OTHER redirect-based probe in this set.
    "checksum": _Ladder(arms=(_Arm("md5sum", "md5sum < /dev/null"),), otherwise="absent"),
    # Behaviour, not a name: BusyBox ships both ash and hush and `sh` may be
    # either, so `$BASH_VERSION` presence is the only thing that actually
    # distinguishes the frame otto should use.
    "command_frame": _Ladder(arms=(_Arm("bash", 'test -n "$BASH_VERSION"'),), otherwise="ash"),
    # Asked together, in ONE command (`_applet_probe_command`), not arm by arm.
    **{
        applet_capability(a): _Ladder(
            arms=(_Arm(APPLET_PRESENT, a, batched=True),), otherwise=APPLET_ABSENT
        )
        for a in PROBED_APPLETS
    },
}


@dataclass(frozen=True)
class _JudgedApart:
    """The rule for a key whose question is not one of the round's ladders.

    ``sudo_form``'s question is itself an elevated call that answers the
    elevation's password, so it is asked apart from the round (see
    :meth:`Userland.resolve_sudo_form`) and is not judged by
    :meth:`Userland.verify`. *values* are the declarations it covers, and
    *verifier* names the :class:`UserlandHost` method that judges them.
    """

    values: "tuple[str, ...]"
    verifier: str


_SUDO_FORM_RULE = _JudgedApart(
    values=(SUDO_FORM_SHELL, SUDO_FORM_VALIDATE), verifier="_verify_sudo_form"
)

# How each declarable key is judged: every capability by its ladder, and
# ``sudo_form`` by its own rule. A key added to ``UserlandOptions`` without a
# rule here reddens ``test_every_userland_option_has_a_verification_rule``.
_VERDICT_RULES: "dict[str, _Ladder | _JudgedApart]" = {**_LADDERS, "sudo_form": _SUDO_FORM_RULE}


@dataclass(frozen=True)
class Evidence:
    """What one arm's question answered: yes, no, or no answer and why.

    *answer* is ``True`` on exit 0 and ``False`` on any positive exit: the
    device answered. It is ``None`` when no answer came -- a negative exit (a
    timeout, a session that died), a send that failed, or a round whose
    budget was spent -- and only a definite answer may contradict a
    declaration. *why* says which.
    """

    answer: "bool | None"
    why: str


def _answered(result: "CommandResult | str") -> "CommandResult | Evidence":
    """Return *result* when the device answered it, else the no-answer :class:`Evidence`.

    The one reading of "no answer" every single-command arm shares: a
    question ``Userland._send`` could not ask (a string, its reason) and a
    negative exit (otto's own timed out, never ran or lost its session) are
    no answer, never a no (:func:`~otto.host.exit_status.answered_nothing`).
    Whether an answer is a yes is the caller's.
    """
    from .exit_status import answered_nothing  # lazy: only an asked question reads it

    if isinstance(result, str):
        return Evidence(answer=None, why=result)
    if answered_nothing(result):
        return Evidence(answer=None, why=f"got no answer (exit {result.retcode})")
    return result


VerdictState = Literal["verified", "contradicted", "unchecked"]


@dataclass(frozen=True)
class KeyVerdict:
    """One declared key, judged against the device on its own.

    *state* is ``"verified"`` when the declared value holds on this host,
    ``"contradicted"`` when the measurement shows it cannot work, and
    ``"unchecked"`` when the question got no definite answer. *measured* is
    what the measuring round settled for the key, or ``None`` when it settled
    nothing. *reason* says what decided the state.
    """

    name: str
    declared: str
    state: VerdictState
    measured: "str | None"
    reason: str


@dataclass(frozen=True)
class Contradiction:
    """A declared value the measurement shows cannot work on this host."""

    attribute: str
    declared: str
    # ``None`` when the round settled no value for the key: the declared
    # value got a definite no, but nothing else was measured in its place.
    # Only ever a measured value, never a reason: the why goes in ``detail``.
    measured: "str | None"
    # Why the declared value cannot work, for the warning, when ``measured``
    # alone does not say (a dead protocol: ``closed on declared port 23``).
    detail: str = ""
    # A login the device refused (``ssh login "admin"``): the cred is the lab
    # data that is wrong, so there is no declared value to quote and nothing
    # the pin can change.
    login: bool = False

    def warning(self, host: str) -> str:
        """Return the one ``WARNING`` ``probe`` logs for this contradiction on *host*."""
        if self.login:
            return f"host {host}: {self.attribute} does not work on this host ({self.detail})"
        said = f"host {host}: {self.attribute} is declared {json.dumps(self.declared)}"
        if self.measured is not None:
            return f"{said} but measured {json.dumps(self.measured)}"
        return f"{said} but it does not work on this host ({self.detail})"

    def unpinned(self) -> "str | None":
        """Why the pin leaves this attribute out, or ``None`` when it pins the measured value.

        Every attribute but ``command_frame`` lives in a table or a list the
        pin replaces whole, so leaving it out of the pin removes it. The
        entry's own ``command_frame`` stays when the pin has none, so the
        reader is told to remove it. A refused login names the cred to fix,
        which no pin can.
        """
        if self.login:
            return (
                f"{self.attribute} does not work on this host ({self.detail}), and no pin "
                f"changes a login: correct its cred in {_PIN_DESTINATION}."
            )
        if self.measured is not None:
            return None
        said = (
            f"{self.attribute} {json.dumps(self.declared)} is left out of the pin: it does not "
            f"work on this host ({self.detail}), and nothing was measured in its place"
        )
        if self.attribute == "command_frame":
            return f"{said}. Remove it from {_PIN_DESTINATION} by hand."
        return f"{said}."


def contradictions_of(verdicts: "Iterable[KeyVerdict]") -> "list[Contradiction]":
    """Return a :class:`Contradiction` for every contradicted verdict, in their order.

    The one place the contradiction list is built from verdicts. A verdict
    whose round settled no value keeps ``measured=None``; its reason is the
    contradiction's ``detail``.
    """
    return [
        Contradiction(attribute=v.name, declared=v.declared, measured=v.measured, detail=v.reason)
        for v in verdicts
        if v.state == "contradicted"
    ]


def pinned_value(*, state: str, declared: str, measured: "str | None") -> "str | None":
    """Return what the pin writes for a declared key whose verdict is *state*.

    The one rule for every declared key, userland and survey alike: a
    contradicted value gives way to the *measured* one, or to ``None`` --
    the key is left out -- when nothing was measured in its place; a
    verified or unchecked one is kept as written, since nothing shows it
    cannot work.
    """
    return measured if state == "contradicted" else declared


def pin_member(key: str, value: object) -> str:
    """Return one member of the pin block, ``"key": <json>``, as the lab file spells it."""
    return f"{json.dumps(key)}: {json.dumps(value)}"


def pin_table(written: object, changes: "Mapping[str, object]") -> dict[str, object]:
    """Return an entry table as the pin writes it: the WRITTEN keys, then *changes* over them.

    Pasting a table replaces the entry's own as a whole, so every key the
    entry writes (``port_cmd``, ``exec_name``, ``version``, ...) rides along
    unless *changes* names it. A change of ``None`` drops its key: a declared
    value that cannot work, with nothing measured to put in its place. A
    ``null`` the entry WRITES is kept as written: it overrides an OS
    profile's value, and dropping it would bring that value back.
    *written* is that table from ``otto.host.lab_record.host_record``
    (anything else when the entry writes none).
    """
    merged = dict(written) if isinstance(written, dict) else {}
    for key, value in changes.items():
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = value
    return merged


def withheld_lines(
    entry: "Mapping[str, Any]", written: "Mapping[str, Any]", pin: list[str]
) -> list[str]:
    """Return one note per table in *pin* whose entry writes keys the pin cannot print.

    :func:`pin_table` builds a table from the host's record, and the record
    withholds secrets and ``otto.host.lab_record.DENIED_PATHS``
    (``snmp.community``, ``*_options.extra``, ``ftp_options.ssl``, ...).
    Pasting a table replaces the entry's own whole, so a key the record
    withheld would be lost without a word: a working host could lose its FTPS
    or its SNMP community. The note names each such key the raw *entry*
    writes, never its value. *written* is the record
    (``otto.host.lab_record.host_record``); *pin* is :func:`host_pin`'s
    block.
    """
    if not pin:
        return []
    lines: list[str] = []
    for table, value in json.loads("{" + "\n".join(pin) + "}").items():
        raw = entry.get(table)
        if not isinstance(value, dict) or not isinstance(raw, Mapping):
            continue
        shown = written.get(table)
        shown = shown if isinstance(shown, Mapping) else {}
        withheld = [json.dumps(k) for k in raw if isinstance(k, str) and k not in shown]
        if not withheld:
            continue
        names = (
            withheld[0] if len(withheld) == 1 else f"{', '.join(withheld[:-1])} and {withheld[-1]}"
        )
        are, it = ("is", "it") if len(withheld) == 1 else ("are", "them")
        lines.append(f"{table}: the entry's {names} {are} not printed; keep {it} when you paste")
    return lines


# Minimum gap between resolution attempts once one has left something unasked.
#
# WHY A RETRY NEEDS A BOUND AT ALL. Re-asking an unsettled capability is what
# stops a blip becoming permanent, but the consumers call resolve() per unit of
# work — nc's bulk put re-enters prepare() once per FILE — so on a host that
# answers nothing, every caller is entitled to its own attempt. Measured
# without this constant: 12 concurrent callers cost 36 probes over 360s where
# one costs 3 over 30s.
#
# The reason that is not merely expensive is that the trigger and the cost are
# THE SAME RESOURCE. The thing that leaves a key unsettled is most often an
# sshd at its `MaxSessions` ceiling refusing an exec channel — it refuses, it
# does not queue — and an unbounded retry answers by opening more channels into
# the server already refusing them. Bounding by caller count would not help
# either, because the fan-out width is the caller's choice.
#
# THE ARITHMETIC: an attempt costs at most ceil(_RESOLVE_BUDGET_S /
# _PROBE_TIMEOUT_S) = 3 probes and _RESOLVE_BUDGET_S = 30s. One attempt is
# allowed per cooldown window, whatever the fan-out, so a wedged host costs at
# most 3 probes per 60s — a duty cycle of half one resolution's worth of
# channel traffic, and independent of how many files the caller passed.
#
# 60s is a runaway guard, not a discriminator: no assertion reads the VALUE
# (the guard advances a fake clock by whatever this is), so it can be widened
# freely. It must stay >= _RESOLVE_BUDGET_S or attempts chain back to back and
# the cooldown stops separating them. Widening only delays recovery from a
# blip, and what it delays TO is the pre-branch behaviour — the assumed
# defaults are exactly what otto did before it asked anything — so the cost of
# a long window is small and the cost of a short one is the amplification
# above.
_RETRY_COOLDOWN_S = 60.0


@final
class Userland:
    """Resolved userland capabilities for one host."""

    def __init__(
        self,
        options: UserlandOptions,
        run: Callable[..., Coroutine[Any, Any, CommandResult]],
        *,
        line_turn: "Callable[[], AbstractAsyncContextManager[None]] | None" = None,
        command_frame: "str | None" = None,
        one_round: bool = False,
    ) -> None:
        self._options = options
        # A measuring resolver (``UserlandHost.measuring``) asks ONE round and
        # never retries it after the cooldown, so every verdict, the table and
        # the pin read the same frozen answers.
        self._one_round = one_round
        self._rounds_run = 0
        # The host's declared ``command_frame`` name, or None to probe for it.
        self._command_frame = command_frame
        self._run = run
        # The host's entry (``BaseHost._host_entry``: the loop claim, the
        # hook re-entry refusal and the line turn), taken BEFORE this
        # object's lock, so the one lock order holds: turn, then this lock.
        # A probe asked under the lock re-enters the turn its caller holds.
        self._line_turn = line_turn if line_turn is not None else nullcontext
        self._resolved: dict[str, str] = {}
        # Keys whose value came from a declaration or a real answer, as opposed
        # to _UNASKABLE_DEFAULTS. Only these make resolve() idempotent.
        self._settled: set[str] = set()
        # The host keeps this object across event loops (its answers are worth
        # keeping); the lock is the running loop's own.
        self._lock: PerLoop[asyncio.Lock] = PerLoop(asyncio.Lock)
        self._deadline = 0.0
        # Monotonic time before which another attempt is refused. Zero until an
        # attempt leaves something unasked, so the first caller never waits.
        self._retry_after = 0.0
        # The sudo form, answered apart from the round: its probe is a sudo
        # call that needs the elevation's password, so only an exec under sudo
        # asks it, once per login. sudoers answers per user, so a measured
        # form is keyed by the login sudo was asked as and never read for
        # another; a declared one (the options) is host-wide.
        self._sudo_forms: dict[str, str] = {}
        self._sudo_forms_settled: set[str] = set()
        self._sudo_forms_unread: dict[str, str] = {}
        # Logins whose password sudo refused through this object: never sent
        # again by a caller that asks first (:func:`elevation_unusable`).
        self._sudo_refused: set[str] = set()
        # What every arm asked so far answered, keyed by the arm's ``asks``
        # (see :class:`_Arm`). Filled by the round and by :meth:`verify`, so a
        # verdict reads what the round already measured instead of asking again.
        self._evidence: dict[str, Evidence] = {}

    async def _send(self, cmd: str) -> "CommandResult | str":
        """Issue *cmd* under the resolution budget; why not, if it could not be asked.

        The transport half of ``_probe``, split out so the applet batch can
        read the command's OUTPUT while every probe keeps one grant, one
        budget check and one ``wait_for``. Nothing here interprets the answer:
        the exit-code reading lives in ``_probe`` and the line parsing in
        ``_probe_applets``, so neither can quietly acquire its own
        timeout policy.

        Cancellation is not caught — ``CancelledError`` is a ``BaseException``
        — so a shutdown still ends resolution immediately instead of waiting
        out the remaining probes.

        **The grant is enforced here, not delegated.** ``asyncio.wait_for``
        wraps the call and the same number is passed down as ``timeout=``,
        which looks redundant and is not: otto's own ``UnixHost.exec`` applies
        its ``timeout`` to the COMMAND and not to establishing the connection
        the command needs first — measured at over 120s for a nominal 2s call
        against an unroutable address. Without the wrapper every number in
        ``_RESOLVE_BUDGET_S``'s arithmetic is fiction. The kwarg stays because
        a callee that CAN bound itself should, and because it is what lets the
        remote command be abandoned cleanly rather than orphaned.

        **A DRY RUN CANNOT ASK, AND THAT IS THE ARM IT TAKES.** Every path into
        this method reads the answer as a measurement:
        :meth:`_probe` believes the exit code and ``_probe_applets`` believes
        the stdout. ``BaseHost.exec`` answered a dry run with
        ``_dry_run_result`` — ``retcode=0``, without leaving this machine — so
        every probe issued under one came back a YES and every capability
        settled on an answer nobody took. That is not a cosmetic wrong value:
        SETTLED is precisely what :meth:`as_lab_json` offers as a pasteable
        ``userland_options``, and inside a JSON payload a guess is
        indistinguishable from a measurement. Refusing here rather than at each
        reader is what makes it ONE authority: the applet batch and the six
        single-capability probes share this method, and both need the same answer.

        The consequence is that nothing settles under a dry run, so every
        capability holds its ``_UNASKABLE_DEFAULTS`` value as ``assumed`` —
        which is exactly what it is, and exactly what otto did before it asked
        anything. The ``[DRY RUN]`` echo those probes used to print goes with
        them, and losing it makes the dry run MORE faithful rather than less:
        the probes are issued ``log=LogMode.NEVER`` (redacted from every sink),
        so a real run shows none of them, while ``_dry_run_result`` logged at
        the default ``NORMAL`` and showed all of them. That echo has since been
        taught to honour the caller's mode, so a probe reaching it would now be
        silent anyway — but silence there is a redaction, and this arm is the
        stronger property: the probe is never ASKED, so there is no answer to
        mistake for a measurement.

        ``_dry_run_result`` has since been hardened too — it returns a
        ``Status.NotRun`` decline whose ``output`` raises — so a probe that
        reached it would now break loudly rather than settle a fiction. This
        arm still comes first and still earns its place: belt and braces, and
        "never asked" beats "asked and refused to read the answer".

        The dry-run arm reuses this method's own "could not be asked" template
        rather than adding a second one, on the same ground ``_probe_applets``
        reuses it: that is exactly what this is.
        """
        if is_dry_run():
            why = "a dry run reaches no device"
            _logger.debug("userland: probe %r could not be asked (%s)", cmd, why)
            return f"was not asked: {why}"
        remaining = self._deadline - _monotonic()
        if remaining <= 0:
            _logger.debug("userland: resolution budget spent before %r; leaving it unasked", cmd)
            return "was not asked: the round's budget was spent"
        grant = min(_PROBE_TIMEOUT_S, remaining)
        try:
            return await asyncio.wait_for(
                self._run(cmd, log=LogMode.NEVER, timeout=grant), timeout=grant
            )
        except Exception as exc:  # noqa: BLE001 — a probe that cannot run is an absence of measurement, not an error
            _logger.debug("userland: probe %r could not be asked (%s)", cmd, exc)
            return f"could not be asked ({str(exc) or type(exc).__name__})"

    async def _probe(self, cmd: str) -> "Evidence":
        """Report whether *cmd* exits 0, ``None`` when no answer came; record it.

        On ``rc == 0`` and nothing else. The same "this does not work" outcome
        reaches otto as 127 from the shell when an applet is absent and as 1
        from the applet when a flag is rejected (both measured across the
        BusyBox matrix), so a probe keyed to either code misclassifies the
        other.

        **A probe that could not run is not a NO — it is nothing.** An earlier
        version returned ``False`` there, reasoning that resolution is an
        adaptation step and the real command would report a broken transport
        with its own context. That reasoning holds for a capability whose
        fallback still runs; it collapses for one that GATES the operation,
        because then the real command never runs and there is nothing left to
        report. Measured: with only the first probe refused on an otherwise
        healthy sudo host, elevation resolved to ``su`` and stayed there for
        the object's lifetime. Callers turn ``None`` into no conclusion for
        the whole capability, and :meth:`resolve` declines to cache it.

        **A negative exit is no answer either.** otto reports a command that
        timed out, never ran or lost its session as ``retcode < 0``; the device
        said nothing, so that is ``None`` too, never a no.

        The transport, the grant and the budget check are ``_send``'s;
        this method is only the exit-code reading laid over them. The answer
        is recorded under *cmd* in :attr:`_evidence`.
        """
        result = _answered(await self._send(cmd))
        evidence = (
            result
            if isinstance(result, Evidence)
            else Evidence(answer=result.retcode == 0, why=f"exited {result.retcode}")
        )
        self._evidence[cmd] = evidence
        return evidence

    async def resolve(self) -> None:
        """Settle every capability not already declared. Idempotent once settled.

        Idempotent on what is SETTLED — declared, or answered by the device —
        rather than on having run before. A capability whose probes could not
        be asked holds a provisional value from ``_UNASKABLE_DEFAULTS`` and is
        asked again on the next call, so a transport blip during the first
        elevated command does not pin a guess for the object's lifetime.
        Nothing else would ever undo it: not a later command, not
        ``rebuild_connections()``, nothing short of a new host object.

        The retry is per capability, not per round. A device that answered
        all but one has already paid for the rest, and re-issuing them
        would put probe traffic back on the fan-out path the lock protects.
        The applet capabilities are the one exception, and only because their
        probe is: they ride ONE command, so they settle together or not at all.

        It is also RATE LIMITED, by ``_RETRY_COOLDOWN_S``, and that bound is
        load-bearing rather than tidy. The consumers call this per unit of work
        — nc's bulk put re-enters ``prepare()`` once per file — so on a host
        that answers nothing, "everyone may retry" means the probe traffic
        scales with the caller's fan-out. Worse, the thing that usually leaves
        a key unsettled is a server refusing an exec channel, so the retry
        would answer a refusal with more channels. Inside the window, callers
        get the values already resolved and issue nothing.

        Serialized, and the checks are INSIDE the lock: concurrent first
        callers are the normal case for the consumers, and a check-then-probe
        would let all of them past and multiply the probe traffic by the
        fan-out — against a server that refuses excess SSH channels rather
        than queueing them.

        **WHAT A CALLER PAYS.** Every capability, not the one it came
        for: there is no scoped form of this call, so ``run(sudo=True)``
        issues up to twelve probes to read ``elevation``, which probes 1-2
        settled. Twelve rather than one per capability because several
        capabilities need two or three, and because the applet
        names ride a single batched command whatever their number — see
        ``_applet_probe_command``. On a healthy host that is twelve fast round trips; on a
        refusing one it is up to ``_RESOLVE_BUDGET_S`` (30s), and up to that
        again on the next call outside ``_RETRY_COOLDOWN_S`` (60s). None of it
        is charged to the caller's ``timeout=`` — ``BaseHost.run`` awaits this
        above the single-vs-sequence split, so ``run("reboot", sudo=True,
        timeout=10.0)`` is a call of up to 40s on a host that answers nothing.
        The module docstring's table says which capabilities are read at all
        and why the round is whole anyway.
        """
        async with self._line_turn(), self._lock.get():
            if len(self._settled) == len(_UNASKABLE_DEFAULTS):
                return
            if _monotonic() < self._retry_after:
                return
            if self._one_round and self._rounds_run:
                return
            await self._resolve_once()
            self._rounds_run += 1

    async def _resolve_once(self) -> None:
        """Settle whatever is not settled yet and record the answers. Caller holds the lock.

        Both maps are built as locals and published together at the end, so a
        ``CancelledError`` part-way through leaves the object exactly as it
        was rather than half-resolved — which is what keeps ``_get``'s
        "read before resolve()" error honest.
        """
        self._deadline = _monotonic() + _RESOLVE_BUDGET_S
        resolved = dict(self._resolved)
        settled = set(self._settled)
        sources: dict[str, str] = {}
        for name, ladder in _LADDERS.items():
            if any(arm.batched for arm in ladder.arms):
                continue  # an applet: the block below asks these as one batch
            if name in settled:
                continue
            declared = self._declared(name)
            if declared:
                resolved[name], sources[name] = declared, "declared"
                settled.add(name)
                continue
            answer = await self._walk(ladder)
            if answer is None:
                resolved[name], sources[name] = _UNASKABLE_DEFAULTS[name], "assumed"
            else:
                resolved[name], sources[name] = answer, "probed"
                settled.add(name)
        # THE APPLET CAPABILITIES, RESOLVED AS A GROUP, and the second loop is
        # the point rather than a duplication of the first. Above, one probe
        # answers one capability; here ONE COMMAND answers as many as are still
        # open, so the (name, probe) pairing the loop above is built on cannot
        # express it. Everything else is identical -- same declared-wins
        # short-circuit, same "assumed" vs "probed" source, same settled rule --
        # because that is what makes the override, the debug line and the
        # pasteable pin apply to these without a second mechanism.
        #
        # LAST, deliberately. The six above keep their exact order, their
        # exact spellings and their exact count, so a host that never reads an
        # applet capability sees the resolution it saw before; and when the
        # budget cuts the round short it is this batch that goes, not an
        # incumbent. A capability added later belongs after them for the same
        # reason -- the newest one is what a short budget should lose.
        #
        # ONLY THE UNSETTLED, UNDECLARED NAMES ARE ASKED ABOUT. A maintainer who
        # has pinned every applet costs zero round trips here, which is the
        # requirement the batch exists to serve -- and one who has pinned some
        # gets a shorter command rather than a wasted question.
        open_applets = []
        for applet in PROBED_APPLETS:
            name = applet_capability(applet)
            if name in settled:
                continue
            declared = self._declared(name)
            if declared:
                resolved[name], sources[name] = declared, "declared"
                settled.add(name)
                continue
            open_applets.append(applet)
        if open_applets:
            answers = await self._probe_applets(open_applets)
            for applet in open_applets:
                name = applet_capability(applet)
                if answers is None:
                    resolved[name], sources[name] = _UNASKABLE_DEFAULTS[name], "assumed"
                else:
                    resolved[name], sources[name] = answers[applet], "probed"
                    settled.add(name)
        self._resolved = resolved
        self._settled = settled
        if len(settled) < len(_UNASKABLE_DEFAULTS):
            self._retry_after = _monotonic() + _RETRY_COOLDOWN_S
        for name in sorted(sources):
            _logger.debug("userland: %s = %s (%s)", name, resolved[name], sources[name])
        _logger.debug("userland: pin these to skip the probes -- %s", " ".join(_pin_entries(self)))

    async def _walk(self, ladder: "_Ladder") -> "str | None":
        """Walk *ladder* the way the round does; its value, or ``None`` when unsettled.

        :class:`_Ladder` says how the arms read. ``None`` is no conclusion for
        the whole capability, and :meth:`resolve` declines to cache it.
        """
        if ladder.gate is not None:
            present = (await self._ask(ladder.gate)).answer
            if present is None:
                return None
            if not present:
                return ladder.otherwise
        unknown = False
        for arm in ladder.arms:
            answer = (await self._ask(arm)).answer
            if answer:
                return None if unknown and ladder.preference else arm.value
            unknown = unknown or answer is None
        return None if unknown else ladder.otherwise

    async def _ask(self, arm: "_Arm") -> "Evidence":
        """Ask one *arm*, read the way the arm says it is read, and record the answer."""
        if arm.batched:
            await self._probe_applets([arm.asks])
            return self._evidence[arm.asks]
        return await (self._decodes(arm.asks) if arm.decodes else self._probe(arm.asks))

    async def _recorded(self, arm: "_Arm") -> "Evidence":
        """Return what *arm* answered: recorded when it was asked, else asked now."""
        known = self._evidence.get(arm.asks)
        return known if known is not None else await self._ask(arm)

    async def _decodes(self, cmd: str) -> "Evidence":
        """Report whether *cmd* decoded ``aGk=`` to ``hi``, ``None`` when no answer came; record it.

        A decode probe is judged on what it PRINTED, not on its exit code
        alone (issue #1764): a host with no ``base64`` at all was reported as
        ``-d``, so a zero exit had reached otto from a pipeline whose decoder
        never ran. The decoded text cannot be produced without one, so a
        line reading ``hi`` is the measurement, and a zero exit without one
        is a no. No answer reads as in :meth:`_probe`.
        """
        result = _answered(await self._send(cmd))
        if isinstance(result, Evidence):
            evidence = result
        # Any line, not the whole output: a session can carry a shell's own
        # chatter (a locale warning) beside the answer.
        elif result.retcode == 0 and any(
            line.strip() == "hi" for line in result.output.splitlines()
        ):
            evidence = Evidence(answer=True, why="decoded the sample")
        else:
            evidence = Evidence(
                answer=False, why=f"exited {result.retcode} without decoding the sample"
            )
        self._evidence[cmd] = evidence
        return evidence

    async def _probe_applets(self, applets: "list[str]") -> "dict[str, str] | None":
        """Answer presence for EVERY name in *applets* in ONE round trip, or ``None``.

        The whole list or nothing, and the all-or-nothing is honest rather than
        coarse: one command carries every answer, so either it came back and
        every name in it was measured, or it did not and none of them was. That
        is why there is no per-applet ``None`` arm -- a partial answer is not a
        state this probe can produce.

        THREE THINGS ARE CHECKED BEFORE THE ANSWER IS BELIEVED, and each is a
        way the batch can come back looking like a measurement without being
        one:

        * the exit code, which is 0 whenever the loop ran at all (the final
          ``echo`` succeeds even when every name is absent), so a non-zero here
          means the shell never got through the construct;
        * ``_APPLET_CONTROL``, which separates "this device has none of these
          applets" from "``command -v`` did not work" -- the one failure a
          batch has no other way to see, since both reach otto as a
          well-formed all-zeros reply;
        * that the parsed names are EXACTLY the ones asked about, which rejects
          both a truncated answer (the ``run-command-line-length`` failure
          mode: a silently shortened line running a shorter command, which
          would otherwise present as a device with fewer applets) and a login
          banner whose text happens to parse as an answer.

        Any of the three failing leaves the whole batch UNASKED, which is the
        expensive-direction-safe outcome: the capabilities take their
        ``_UNASKABLE_DEFAULTS`` (``present``, i.e. what otto did before it
        asked), stay unsettled, and are asked again after
        ``_RETRY_COOLDOWN_S``.

        Reuses ``_send``'s "could not be asked" log template rather than
        adding a second one, because that is exactly what this is.

        Each name's answer is recorded in :attr:`_evidence` under the name
        itself (its arm's ``asks``; see :class:`_Arm`): a yes or a no when the
        batch was believed, no answer with the batch's reason when it was not.
        """
        cmd = _applet_probe_command(applets)
        result = await self._send(cmd)
        if isinstance(result, str):
            reason = result
        else:
            seen = _parse_applet_answers(result.output)
            expected = {_APPLET_CONTROL, *applets}
            if result.retcode != 0:
                reason = f"the batch exited {result.retcode}"
            elif not seen.get(_APPLET_CONTROL):
                reason = (
                    f"the {_APPLET_CONTROL!r} control answered no, so `command -v` did not work"
                )
            elif set(seen) != expected:
                reason = f"answered for {sorted(seen)}, not {sorted(expected)}"
            else:
                for a in applets:
                    self._evidence[a] = Evidence(
                        answer=seen[a], why="is present" if seen[a] else "is absent"
                    )
                return {a: APPLET_PRESENT if seen[a] else APPLET_ABSENT for a in applets}
            _logger.debug("userland: probe %r could not be asked (%s)", cmd, reason)
        for a in applets:
            self._evidence[a] = Evidence(answer=None, why=f"was not answered: {reason}")
        return None

    async def verify(
        self, declared: UserlandOptions, *, command_frame: "str | None", acts_as_root: bool
    ) -> "list[KeyVerdict]":
        """Judge every key *declared* sets against this resolver's measurements.

        Call it on a MEASURING resolver (one built with no declarations) after
        :meth:`resolve`: *declared* are the host's own ``userland_options``
        and *command_frame* its declared frame's name. Every declared key is
        judged on its own, by trying the declared value AS DECLARED: a
        declared spelling is asked even when the round preferred another,
        and declared ``absent`` is a claim the host lacks the tool. What the
        round already asked is read from its recorded answers, never asked
        again; an arm the round never reached is asked now, under what is
        left of the round's budget, so a key the budget cut off is
        ``unchecked`` rather than guessed.

        One :class:`KeyVerdict` per declared key, sorted by name.
        ``sudo_form`` is not judged here (its question is an elevated call,
        asked apart from the round) and ``version`` is documentation.
        *acts_as_root* says whether the probing session is root, which is the
        one case where ``elevation: none`` holds whatever tools the host has.
        """
        wanted: dict[str, str] = {}
        for name in _LADDERS:
            value = command_frame if name == "command_frame" else getattr(declared, name)
            if value:
                wanted[name] = value
        async with self._line_turn(), self._lock.get():
            # The applets the round never reached are asked in ONE batch, as
            # the round asks them, rather than one command per name.
            unasked = [
                arm.asks
                for name in wanted
                for arm in _LADDERS[name].arms
                if arm.batched and arm.asks not in self._evidence
            ]
            if unasked:
                await self._probe_applets(unasked)
            return [
                await self._judge(name, wanted[name], acts_as_root=acts_as_root)
                for name in sorted(wanted)
            ]

    async def _judge(self, name: str, value: str, *, acts_as_root: bool) -> "KeyVerdict":
        """Judge whether *value*, declared for capability *name*, holds on this host.

        A value an arm measures holds when that arm answers yes. The ladder's
        *otherwise* value (``absent``, ``none``, ``ash``) holds when every arm
        answers no, and any yes contradicts it. A gate that answers no is a no
        from every arm behind it. Only a definite answer decides; an arm that
        got none leaves the key ``unchecked``, with why.
        """
        ladder = _LADDERS[name]
        measured = self._resolved.get(name) if name in self._settled else None

        def verdict(state: VerdictState, reason: str) -> KeyVerdict:
            return KeyVerdict(
                name=name, declared=value, state=state, measured=measured, reason=reason
            )

        if value not in ladder.values:
            return verdict(
                "unchecked",
                f"no question the probe asks measures {value!r}; it tells apart {ladder.values}",
            )
        if name == "elevation" and value == ladder.otherwise and acts_as_root:
            return verdict("verified", "the session acts as root, so it needs no elevation tool")
        holds_when_all_no = value == ladder.otherwise
        if ladder.gate is not None:
            gate = await self._recorded(ladder.gate)
            if gate.answer is None:
                return verdict("unchecked", f"`{ladder.gate.asks}` {gate.why}")
            if not gate.answer:
                state: VerdictState = "verified" if holds_when_all_no else "contradicted"
                return verdict(state, f"`{ladder.gate.asks}` {gate.why}")
        unanswered: "str | None" = None
        for arm in ladder.arms:
            if not holds_when_all_no and arm.value != value:
                continue
            evidence = await self._recorded(arm)
            said = f"`{arm.asks}` {evidence.why}"
            if evidence.answer is None:
                unanswered = unanswered or said
            elif not holds_when_all_no:
                return verdict("verified" if evidence.answer else "contradicted", said)
            elif evidence.answer:
                return verdict("contradicted", said)
        if unanswered is not None:
            return verdict("unchecked", unanswered)
        return verdict("verified", "every question the probe asks answered no")

    def _declared(self, name: str) -> "str | None":
        """Return the declared answer for capability *name*, or ``None`` to probe.

        Every capability is declared in ``userland_options`` except the shell,
        which the host's ``command_frame`` declares.
        """
        if name == "command_frame":
            return self._command_frame
        return getattr(self._options, name)

    def _get(self, name: str) -> str:
        if not self._resolved:
            raise RuntimeError(f"Userland.{name} read before resolve()")
        return self._resolved[name]

    @property
    def elevation(self) -> str:
        """``"sudo"`` | ``"su"`` | ``"none"``."""
        return self._get("elevation")

    def sudo_form(self, *, login: str) -> str:
        """:data:`SUDO_FORM_SHELL` | :data:`SUDO_FORM_VALIDATE`: an ``exec`` under sudo as *login*.

        The declared value when ``userland_options`` carries one (it holds for
        every login), else what :meth:`resolve_sudo_form` answered for *login*:
        sudoers answers per user, so one login's answer is never read for
        another.

        Raises:
            RuntimeError: nothing is declared and :meth:`resolve_sudo_form`
                was never awaited for *login*.
        """
        if self._options.sudo_form:
            return self._options.sudo_form
        form = self._sudo_forms.get(login)
        if form is None:
            msg = f"Userland.sudo_form read for {login!r} before resolve_sudo_form()"
            raise RuntimeError(msg)
        return form

    def sudo_form_known(self, *, login: str) -> bool:
        """Whether :meth:`sudo_form` can be read for *login*: declared, or asked at least once."""
        return bool(self._options.sudo_form) or login in self._sudo_forms

    def sudo_form_settled(self, *, login: str) -> bool:
        """Whether *login*'s form is declared or measured, so worth pinning."""
        return bool(self._options.sudo_form) or login in self._sudo_forms_settled

    async def resolve_sudo_form(
        self, *, login: str, probe: "Callable[[], Coroutine[Any, Any, bool | str]]"
    ) -> None:
        """Settle :meth:`sudo_form` for *login* with one *probe*, unless declared or settled.

        *probe* asks the host's sudo, as *login*, whether it may run the
        session's shell (``sudo -l "$SHELL"``): ``True`` settles
        :data:`SUDO_FORM_SHELL`, ``False`` (authenticated, not allowed)
        :data:`SUDO_FORM_VALIDATE`. A string is why it got no answer: the form
        reads the default, :data:`SUDO_FORM_SHELL`, for this call, UNSETTLED,
        with that reason kept (:meth:`sudo_form_unread`), and the next exec
        under sudo asks again. A refused password (*probe* raises
        :exc:`~otto.host.errors.PasswordRefusedError`) is unread too, with
        its message kept as the reason, and propagates. Not part of
        :meth:`resolve`'s round, because the question is itself an elevated
        call that answers the elevation's password; it
        is serialized on the same lock, so concurrent first execs of one login
        ask once, and of different logins once each.
        """
        if self._options.sudo_form:
            return
        async with self._line_turn(), self._lock.get():
            if login in self._sudo_forms_settled:
                return
            try:
                answer = await probe()
            except PasswordRefusedError as exc:
                self._sudo_forms_unread[login] = f"the password was refused: {exc}"
                self._sudo_refused.add(login)
                raise
            settled = isinstance(answer, bool)
            form = SUDO_FORM_VALIDATE if answer is False else SUDO_FORM_SHELL
            self._sudo_forms[login] = form
            if settled:
                self._sudo_forms_settled.add(login)
                self._sudo_forms_unread.pop(login, None)
            else:
                self._sudo_forms_unread[login] = str(answer)
            _logger.debug(
                "userland: %s = %s (%s)",
                f"sudo_form for {login!r}",
                form,
                "probed" if settled else "assumed",
            )

    def _sudo_refused_by(self, *, login: str) -> bool:
        """Whether sudo refused *login*'s password in a :meth:`resolve_sudo_form` question."""
        return login in self._sudo_refused

    def _leave_sudo_form_unasked(self, *, login: str, why: str) -> None:
        """Record that *login*'s sudo form was deliberately not asked, and *why*.

        Read back by :meth:`sudo_form_unread`, so the report says why rather
        than guessing. A settled form is left as it is.
        """
        if login not in self._sudo_forms_settled:
            self._sudo_forms_unread[login] = why

    def sudo_form_unread(self, *, login: str) -> "str | None":
        """Why the last ``sudo -l`` question as *login* got no answer.

        ``None`` if it did, or was not asked.
        """
        return self._sudo_forms_unread.get(login)

    @property
    def timeout_style(self) -> str:
        """``"coreutils"`` | ``"dash-t"`` | ``"absent"``."""
        return self._get("timeout_style")

    @property
    def base64_flag(self) -> str:
        """``"-d"`` | ``"--decode"`` | ``"absent"``."""
        return self._get("base64_flag")

    @property
    def stat_size(self) -> str:
        """``"stat"`` | ``"wc"`` | ``"absent"``."""
        return self._get("stat_size")

    @property
    def checksum(self) -> str:
        """``"md5sum"`` | ``"absent"``.

        Consumed by :class:`~otto.host.transfer.shell.ShellFileTransfer` to
        verify a PUT or GET landed intact: ``md5sum`` on both sides when this
        resolves to ``"md5sum"``, a byte-size comparison via
        :attr:`stat_size` when it resolves to ``"absent"``.
        """
        return self._get("checksum")

    @property
    def command_frame(self) -> str:
        """The host's shell, by ``CommandFrame`` type name: declared, else measured.

        The host's declared ``command_frame`` when it has one; otherwise what
        the probe measured, ``"bash"`` or ``"ash"``.
        """
        return self._get("command_frame")

    def has_applet(self, *, applet: str) -> str:
        """:data:`APPLET_PRESENT` or :data:`APPLET_ABSENT` for one *applet*.

        The parameterized reader the fixed six do not need. Seven properties
        would say the same thing seven times and would have to grow with
        :data:`PROBED_APPLETS`; this cannot fall behind that list, because the
        list is what it validates against.

        **A VALUE, NOT A VERDICT** -- and for a consumer that REFUSES that
        distinction is the whole contract. :data:`APPLET_ABSENT` is what an
        unasked capability reads as only if someone changed
        ``_UNASKABLE_DEFAULTS`` (it is ``present`` today, so an unasked
        applet reads as present) -- but do not lean on that, because the rule
        it is an instance of is the one that holds: a consumer that refuses
        asks :meth:`is_settled` first, or a refused probe round becomes a
        verdict about the device. ``otto.host.file_ops.refuse_if_base64_is_absent``
        is the precedent, and the shape here is the same::

            settled = userland.is_settled(applet_capability("scp"))
            if settled and userland.has_applet("scp") == APPLET_ABSENT:
                ...

        Both spellings of the name are checked -- this method against
        :data:`PROBED_APPLETS`, :meth:`is_settled` against
        ``_UNASKABLE_DEFAULTS`` via :func:`applet_capability` -- so neither
        half of that condition can be a typo that quietly never fires.

        Raises:
            ValueError: *applet* is not in :data:`PROBED_APPLETS`.
            RuntimeError: read before :meth:`resolve` was awaited, exactly as
                the six properties do.
        """
        return self._get(applet_capability(applet))

    def is_settled(self, *, name: str) -> bool:
        """Whether *name*'s value was DECLARED or actually MEASURED, not assumed.

        The tri-state ``_probe`` keeps, made readable at the consumer. A
        property cannot answer this: :attr:`base64_flag` says ``"absent"`` both
        for a device that answered "no base64 here" and for one whose probe
        round never arrived, and ``_UNASKABLE_DEFAULTS`` is the whole reason
        those two must not be conflated. A consumer that DEGRADES may read the
        value alone -- degrading on a guess costs a weaker mode. A consumer
        that REFUSES has to ask this first, or a refused probe round becomes a
        verdict about the device.

        ``False`` before :meth:`resolve` has been awaited, which is honest
        rather than a special case: nothing is settled yet.

        Takes an applet capability as readily as one of the fixed six -- pass
        ``applet_capability("scp")``, never ``"applet_" + name``, so the closed
        list gets to reject a typo before this method does. The whole applet
        batch settles or none of it does (see ``_probe_applets``), so
        asking about one of those keys is asking whether the batch landed.

        Raises:
            ValueError: *name* is not a capability this module resolves. A
                typo'd key would otherwise answer ``False`` forever, which for
                a caller gating a refusal on it is a guard that cannot fire.
        """
        if name not in _UNASKABLE_DEFAULTS:
            raise ValueError(
                f"{name!r} is not a userland capability; this module resolves "
                f"{sorted(_UNASKABLE_DEFAULTS)}"
            )
        return name in self._settled

    def as_lab_json(self, *, sudo_login: "str | None" = None) -> dict[str, str]:
        """Return the SETTLED answers, as a table a user may safely pin.

        The table is the host's ``userland_options``, so ``command_frame`` is
        not in it: that one is pinned as the host's own key.

        ``sudo_form`` is in it when declared, or when it was measured for
        *sudo_login*: a measured form is one login's answer, so the caller
        names whose answer it pins.

        Deliberately not the complete map — read the properties for that. What
        this returns is what was declared or actually measured, and the
        difference matters because of what pinning MEANS: a declared value is
        settled forever and never re-probed. An assumed answer offered here
        would invite a user to make permanent, by hand and in their own lab
        data, exactly the stale verdict the tri-state probe exists to prevent
        — and inside a JSON payload a guess is indistinguishable from a
        measurement, whatever the surrounding log lines say.

        A partial table is the right output and not a degraded one: the keys
        it omits stay ``None`` in ``lab.json``, which means "ask the device",
        which is precisely what otto could not do this time.

        The applet capabilities travel here on exactly the same terms, under
        their ``applet_<name>`` keys. That is what makes the batch worth
        having twice over: a maintainer pastes the whole table back and the
        next resolution against that slow device issues no applet round trip
        at all, because ``_resolve_once`` asks only about names that are
        neither settled nor declared.
        """
        pinned = {
            k: v for k, v in self._resolved.items() if k in self._settled and k != "command_frame"
        }
        if self._options.sudo_form or (
            sudo_login is not None and self.sudo_form_settled(login=sudo_login)
        ):
            pinned["sudo_form"] = self.sudo_form(login=sudo_login or "")
        return dict(sorted(pinned.items()))


# ===========================================================================
# The `probe` verb's rendering
# ===========================================================================
#
# Two authorities decide what may be pinned, and these helpers only combine
# them: :meth:`Userland.as_lab_json` (what the measuring round SETTLED, never a
# guess) and :func:`pinned_value` (what a declared key's verdict keeps). The
# rest is layout, and explaining what the pin left behind.


def _pin_entries(userland: "Userland") -> list[str]:
    """Return resolution's DEBUG pin: its own ``command_frame`` if settled, then its options.

    The resolver's settled answers as they stand, declared ones included,
    for the one line every resolution logs. ``probe`` prints its own block
    instead (:func:`host_pin`), which judges each declaration first.
    """
    entries = []
    if userland.is_settled(name="command_frame"):
        entries.append(pin_member("command_frame", userland.command_frame) + ",")
    entries.append(pin_member("userland_options", userland.as_lab_json()))
    return entries


def _userland_pin_values(
    userland: "Userland",
    verdicts: "Mapping[str, KeyVerdict]",
    *,
    sudo_login: "str | None",
) -> dict[str, object]:
    """Return what the pin writes for each userland key, ``command_frame`` included.

    The one place the userland half of the pin is decided; ``None`` is a key
    left out. The values are the measuring round's SETTLED answers
    (:meth:`Userland.as_lab_json`, so never an assumed one), then every
    declared key's :func:`pinned_value`: a verified or unchecked declaration
    as written, a contradicted one as measured, or left out when nothing was
    measured in its place. :func:`_userland_pin` writes them and
    :func:`_userland_pin_note` says what they leave out.
    """
    values: dict[str, object] = dict(userland.as_lab_json(sudo_login=sudo_login))
    for name, v in verdicts.items():
        values[name] = pinned_value(state=v.state, declared=v.declared, measured=v.measured)
    if "command_frame" not in verdicts:
        settled = userland.is_settled(name="command_frame")
        values["command_frame"] = userland.command_frame if settled else None
    return values


def _userland_pin(values: "Mapping[str, object]", *, written: "Mapping[str, Any]") -> list[str]:
    """Return the userland's pin members: ``command_frame``, then ``userland_options``.

    *values* is :func:`_userland_pin_values`. ``userland_options`` is a
    :func:`pin_table` over what the entry writes, so a key nothing judges
    (``version``) rides along. Each member is left out when it has nothing
    to say.
    """
    options = {k: v for k, v in values.items() if k != "command_frame"}
    members: list[str] = []
    frame = values.get("command_frame")
    if frame is not None:
        members.append(pin_member("command_frame", frame))
    table = pin_table(written.get("userland_options"), options)
    if table:
        members.append(f'"userland_options": {json.dumps(table, indent=2, sort_keys=True)}')
    return members


def host_pin(
    values: "Mapping[str, object] | None",
    *,
    written: "Mapping[str, Any]",
    survey_members: list[str],
) -> list[str]:
    """Return ``probe``'s one pin block, as the lines it prints.

    Its members, in order: ``command_frame``, ``userland_options``
    (``_userland_pin`` over *values*, ``_userland_pin_values``; none
    without a resolver), then the survey's
    *survey_members* (``valid_terms``, ``valid_transfers`` and each options
    fragment). They are joined by commas with no trailing one, so the block
    parses as ``json.loads("{" + block + "}")`` and pastes into
    ``_PIN_DESTINATION`` as it stands. Empty when no member has anything
    to say.
    """
    members = [] if values is None else _userland_pin(values, written=written)
    return ",\n".join([*members, *survey_members]).splitlines()


@dataclass(frozen=True)
class _CapabilityRow:
    """One row of the userland table: the value in force, where it came from, and its verdict."""

    name: str
    value: str
    # ``probed`` when the measuring round settled it, else ``assumed``.
    source: str
    # The declared key's verdict, or ``None`` when the host declares nothing for it.
    verdict: "KeyVerdict | None"


def _capability_rows(
    userland: "Userland",
    verdicts: "Mapping[str, KeyVerdict]",
    *,
    sudo_login: "str | None" = None,
) -> "list[_CapabilityRow]":
    """One row for every capability, sorted by name, with its declared key's verdict.

    EVERY capability, including the assumed ones :meth:`Userland.as_lab_json`
    drops -- the omission is the thing a human reader needs explained, so this
    view cannot be built from the pin.

    *userland* is ``probe``'s MEASURING resolver, which declares nothing, so
    the source is one of two arms ``_resolve_once`` classifies with:
    ``probed`` on an answer that settled, ``assumed`` on the arm that settles
    nothing. The source is reconstructed from :meth:`Userland.is_settled`
    rather than read back, because ``_resolve_once`` spends its ``sources``
    map on the debug lines; ``tests/unit/host/test_userland_probe.py`` holds
    the two spellings in agreement by parsing those very lines. What the
    host declares is the *verdicts*' business, one per declared key.
    """
    values = {applet_capability(a): userland.has_applet(applet=a) for a in PROBED_APPLETS}
    # Whatever `_UNASKABLE_DEFAULTS` carries beyond the applets is the fixed
    # six, and each of those names is spelled exactly like the property that
    # reads it. Derived rather than listed, so a seventh capability with no
    # reader raises AttributeError here instead of going quietly missing from
    # the report.
    values |= {n: getattr(userland, n) for n in _UNASKABLE_DEFAULTS if n not in values}
    rows = [
        _CapabilityRow(
            name,
            values[name],
            "probed" if userland.is_settled(name=name) else "assumed",
            verdicts.get(name),
        )
        for name in sorted(values)
    ]
    if userland.elevation == "sudo" or "sudo_form" in verdicts:
        rows.append(_sudo_form_row(userland, sudo_login, verdicts.get("sudo_form")))
        rows.sort(key=lambda r: r.name)
    return rows


def elevation_unusable(userland: "Userland", login: "str | None") -> "str | None":
    """Why a probe must not elevate as *login* by *userland*'s elevation; ``None`` when it may.

    The one check for the three places ``probe`` reaches root through the
    measuring resolver: the declared sudo form's question
    (``UserlandHost._verify_sudo_form``), the undeclared one, and the
    survey's inventory. An elevation the round did not SETTLE is an
    assumption, and an assumed ``sudo`` must never send the password; a
    password sudo already refused as *login* is never sent a second time.
    """
    if not userland.is_settled(name="elevation"):
        return "the elevation was not measured, so sudo is not asked"
    refused = userland._sudo_refused_by(login=login) if login is not None else False  # noqa: SLF001 — same-module read
    if refused and userland.elevation == "sudo":
        return (
            f"sudo refused the password for {login!r} once in this probe, "
            "and otto does not send it again"
        )
    return None


def _sudo_form_unmeasured_why(
    userland: "Userland", sudo_login: "str | None", *, declared: bool = False
) -> str:
    """Say why *sudo_login*'s sudo form was not measured: sudo's own reason, else root.

    :meth:`_probe_report` prints it and :meth:`UserlandHost._verify_sudo_form`
    gives it as a verdict's reason, so the two never explain one miss two ways.
    One sentence-ending period is taken off, since both put their own after
    it. When the form is *declared* already, sudo's advice to pin it
    (:data:`SUDO_FORM_ADVICE`) is left out.
    """
    unread = None if sudo_login is None else userland.sudo_form_unread(login=sudo_login)
    if unread is None:
        return "otto did not ask: the session is already root"
    if declared:
        unread = unread.removesuffix(SUDO_FORM_ADVICE)
    return unread.removesuffix(".")


def _sudo_form_row(
    userland: "Userland", sudo_login: "str | None", verdict: "KeyVerdict | None"
) -> "_CapabilityRow":
    """Return the ``sudo_form`` row for *sudo_login*: probed, or ``unmeasured``.

    Read from the same facts :meth:`Userland.resolve_sudo_form` keeps, so
    the row and the pin agree: only a probed form is pinned unless the host
    declares one. ``unmeasured`` is no form at all, never a guess: the
    question was not asked (a session already root, an elevation that is not
    sudo) or got no answer (:meth:`Userland.sudo_form_unread` says why, and
    the report prints it).
    """
    if sudo_login is not None and userland.sudo_form_settled(login=sudo_login):
        return _CapabilityRow("sudo_form", userland.sudo_form(login=sudo_login), "probed", verdict)
    return _CapabilityRow("sudo_form", "unmeasured", "assumed", verdict)


_PIN_DESTINATION = "this host's entry in its lab file or template"
"""Where the report tells the reader the pin goes, worded for every lab source.

A host may be written in a ``lab.json`` or generated by a Jsonnet template
(where its entry is the arguments that build it), so no sentence names one
file format: every sentence that says where the pin goes reads this.
"""


_SOURCE_LEGEND = (
    "probe measures every value, declared or not. "
    "source: probed = the device answered; assumed = otto could not ask, so the value is only "
    "what otto did before it asked anything -- and it is left out of the pin for that reason, "
    "because inside a JSON payload a guess is indistinguishable from a measurement. "
    f"declared = what {_PIN_DESTINATION} pins, or — when it pins nothing. "
    "verdict: verified = the declared value works on this host; contradicted = it cannot, so "
    "probe warns and exits 3 and the pin carries the measured value; unchecked = no definite "
    "answer came, so the declared value stays in the pin as written."
)


_BUSYBOX_PROFILE_HINT = (
    "This session's shell is not bash. If this host is a BusyBox system, otto's built-in "
    '"busybox" profile (os_type: "busybox") supplies the ash framing, has_bash: false and, '
    "when the entry writes no valid_transfers, a transfer list that starts with shell. An "
    "entry that keeps its own valid_transfers should put shell first or remove the list: "
    "https://otto-sh.readthedocs.io/en/stable/configuration/os-profiles.html"
)
"""The probe's prose pointer to the ``busybox`` profile; never a pasteable line."""


def _busybox_profile_hint(
    host: object,
    userland: "Userland | None",
    *,
    data: "ProfileContext",
    declared_frame: "str | None" = None,
) -> "list[str | Text]":
    """Return the ``busybox`` profile hint and a blank line, or ``[]``.

    Given only to a host on otto's own default ``unix`` profile that declares
    no frame (*declared_frame*) and whose shell this probe measured as
    something other than bash, and only while ``busybox`` still names otto's
    built-in profile. It does not claim the host is BusyBox: nothing
    measures that.
    """
    from rich.text import Text

    from .os_profile import selects_builtin

    if getattr(host, "os_type", None) != "unix" or userland is None:
        return []
    if not userland.is_settled(name="command_frame"):
        return []
    if declared_frame is not None or userland.command_frame == "bash":
        return []
    if not (selects_builtin(name="unix", data=data) and selects_builtin(name="busybox", data=data)):
        return []
    return [Text(_BUSYBOX_PROFILE_HINT), ""]


def _published_profiles() -> "ProfileContext":
    """Return the project profile tables of this run's published composition.

    The projects :mod:`otto.run_context` builds the lab from; empty when
    nothing is published. Never starts composition.
    """
    from ..declared import published_result
    from .os_profile import ProfileContext

    result = published_result()
    if result is None:
        return ProfileContext.empty()
    return ProfileContext.from_projects(projects=result.projects)


def _verdict_cell(verdict: "KeyVerdict | None") -> "Text":
    """Return the ``verdict`` cell: the state, a contradicted one marked to stand out, or ``—``."""
    from rich.text import Text

    if verdict is None:
        return Text("—")
    return Text(verdict.state, style="bold red" if verdict.state == "contradicted" else "")


def _probe_report(
    userland: "Userland",
    verdicts: "Mapping[str, KeyVerdict]",
    *,
    rows: "list[_CapabilityRow]",
    sudo_login: "str | None" = None,
    declared_frame: "str | None" = None,
) -> "list[str | Table | Text]":
    """Lay out the userland section of :meth:`UserlandHost.probe`: the table and what it needs said.

    The table says what this host will actually DO (assumed values included,
    since those are the values in force) beside what it DECLARES and whether
    each declaration holds; the lines under it give the reason for every
    declared key that is not plainly verified. The pin is not here: it is
    ``probe``'s one block, after the survey (:func:`host_pin`).
    """
    from rich import box
    from rich.table import Table
    from rich.text import Text

    from ..console import id_column, literal_cell

    table = Table(title="userland", box=box.ROUNDED)
    id_column(table, "capability")
    id_column(table, "value")
    table.add_column("source")
    id_column(table, "declared")
    table.add_column("verdict")
    for r in rows:
        declared = Text("—") if r.verdict is None else literal_cell(r.verdict.declared)
        table.add_row(
            literal_cell(r.name),
            literal_cell(r.value),
            Text(r.source),
            declared,
            _verdict_cell(r.verdict),
        )
    lines: list[str | Table | Text] = [table, "", Text(_SOURCE_LEGEND), ""]
    judged = [
        Text(f"{v.name} {json.dumps(v.declared)}: {v.state}: {v.reason}.")
        for v in verdicts.values()
        if v.state != "verified"
    ]
    if judged:
        lines += [*judged, ""]
    sudo = next((r for r in rows if r.name == "sudo_form"), None)
    if sudo is not None and sudo.verdict is None:
        if sudo.value == "unmeasured":
            why = _sudo_form_unmeasured_why(userland, sudo_login)
            lines += [Text(f"sudo_form is unmeasured, so it is not pinned: {why}."), ""]
        elif sudo_login is not None:
            lines += [
                Text(
                    f"sudo_form is the answer sudo gave as {sudo_login!r}; sudoers answers per "
                    "user, so another login may need the other form."
                ),
                "",
            ]
    if declared_frame is not None and not any(
        userland.is_settled(name=n) for n in _UNASKABLE_DEFAULTS
    ):
        lines += [
            Text(
                f"The session otto opened to measure is framed by the declared command_frame "
                f"{json.dumps(declared_frame)}, and it answered nothing. A frame that is wrong "
                "for the host's shell can stop every answer, so check it first."
            ),
            "",
        ]
    return lines


def _userland_pin_note(rows: "list[_CapabilityRow]", values: "Mapping[str, object]") -> "Text":
    """Return the sentence before the pin: what its userland half holds and leaves out.

    Read from the report's own *rows* and the pin's own decisions (*values*,
    :func:`_userland_pin_values`), so it names exactly the keys the pin
    leaves out because otto could not ask about them. A contradicted key
    the pin drops has its own line under the pin (:meth:`Contradiction.unpinned`).
    """
    from rich.text import Text

    assumed = [r.name for r in rows if r.source == "assumed"]
    left_out = [
        r.name
        for r in rows
        if values.get(r.name) is None and (r.verdict is None or r.verdict.state != "contradicted")
    ]
    if len(assumed) == len(rows) and len(left_out) == len(rows):
        return Text(
            f"Nothing settled, so otto offers no measured value to pin: all {len(rows)} values in "
            "the userland table are guesses, and recording one would make it permanent. otto "
            f"abandons a resolution after {_RESOLVE_BUDGET_S:.0f}s and refuses the next attempt "
            f"for {_RETRY_COOLDOWN_S:.0f}s once one has left anything unasked, so this says otto "
            "measured nothing this round -- not that the device has nothing. Run this again "
            "outside that window."
        )
    if left_out:
        return Text(
            f"Left out of the pin below because otto could not ask about them "
            f"({len(left_out)} of {len(rows)}): {', '.join(left_out)}. Pin the rest into "
            f"{_PIN_DESTINATION}; otto asks about these again on a later connection."
        )
    # Assumed, yet in the pin: only a declaration the pin keeps as written.
    kept = [r.name for r in rows if r.source == "assumed" and values.get(r.name) is not None]
    if kept:
        return Text(
            f"otto could not ask about {', '.join(kept)}; the pin below keeps them as the "
            f"entry declares them. Pin these into {_PIN_DESTINATION}:"
        )
    if assumed:
        # Each assumed key is a contradicted one the pin drops; its own line says why.
        return Text(f"Pin these into {_PIN_DESTINATION}:")
    return Text(
        f"Every capability settled. Pin these into {_PIN_DESTINATION} and the next connection "
        "to this device issues no probe at all:"
    )


def _pin_section(
    note: "Text | None",
    pin: list[str],
    contradictions: "list[Contradiction]",
    withheld: "list[str] | None" = None,
    menus: "Sequence[MenuPin]" = (),
) -> "list[str | Text]":
    """Lay out the end of ``probe``'s report: the pin, what it leaves out, and the closing line.

    *withheld* is :func:`withheld_lines`: the keys a pasted table would lose.
    *menus* is the survey's menu decisions
    (:func:`~otto.host.survey.report.menu_pins`): each one's note is said
    under the pin, and a dead menu entry the pin keeps (a written selection,
    or a menu left as written) is not said to be left out.

    The closing line is there only when something was contradicted, and it
    is last: how many declared values cannot work, and that ``probe`` exits 3
    for them.
    """
    from rich.text import Text

    lines: list[str | Text] = []
    if note is not None:
        lines.append(note)
    elif pin:
        lines.append(Text(f"Pin these into {_PIN_DESTINATION}:"))
    if pin:
        lines += ["", *pin]
    if withheld:
        lines += ["", *(Text(w) for w in withheld)]
    pinned_menus = {m.menu: m.value for m in menus}

    def kept(c: Contradiction) -> bool:
        if c.attribute not in pinned_menus:
            return False
        menu = pinned_menus[c.attribute]
        return menu is None or c.declared in menu

    unpinned = [
        Text(why) for c in contradictions if not kept(c) and (why := c.unpinned()) is not None
    ]
    unpinned += [Text(m.note) for m in menus if m.note]
    if unpinned:
        lines += ["", *unpinned]
    if contradictions:
        n = len(contradictions)
        lines += [
            "",
            Text(
                f"{n} declared value{'' if n == 1 else 's'} cannot work on this host (each is "
                "warned above), so probe exits 3."
            ),
        ]
    return lines


def _no_resolver_report(host_class: str) -> "list[str | Text]":
    """Say plainly that a host whose ``_userland()`` answers ``None`` has no answers.

    Said rather than swallowed, because the alternative renderings are both
    worse than the hole: a crash blames the user's command for a property of
    the host class, and an empty pin is indistinguishable from a device that
    refused every probe. Naming it makes a recorded gap legible at the one
    moment someone is asking about it.

    CLASS-AGNOSTIC BELOW THE FIRST LINE, and that is a requirement rather than
    a style. Three families reach this now -- ``LocalHost``,
    ``DockerContainerHost`` and ``EmbeddedHost`` -- so a sentence written about
    any one of them would be explaining a sibling's property to somebody
    probing a different machine. ``host_class`` names the subject once, at the
    top; every sentence after it states the rule that puts any of the three
    here. ``UnixHost`` is named because it is the contrast that makes the rule
    legible -- it is the one class that overrides the hook -- not because it is
    the host being probed.
    ``tests/unit/host/test_userland_probe.py::test_the_no_resolver_paragraph_is_about_the_host_being_probed``
    holds that list and fails when a fourth family joins it.
    """
    from rich.text import Text

    return [
        Text(
            f"{host_class} builds no Userland, so otto asked this host nothing about its "
            "userland and there is no userland value to pin."
        ),
        "",
        Text(
            "That is a recorded hole and not a failure of this command: `_userland()` answers "
            "None by default, and otto's own UnixHost is the only host class that overrides "
            "it. What follows from that is written where the hook lives -- `UserlandHost` in "
            "`otto.host.userland` -- and was measured rather than assumed: elevation here "
            "keeps building today's `sudo`, `refuse_if_base64_is_absent` declines to refuse, "
            "and no host class that answers None carries a `userland_options` field to pin an "
            "answer into anyway."
        ),
        "",
        Text(
            "The protocol survey below still runs: what this host serves, and on which port, "
            "is measured from the outside and does not depend on a userland resolver."
        ),
    ]


def _unmeasurable_report(host_class: str) -> "list[str | Text]":
    """Say that a host with a resolver but no measuring seam had nothing of its own measured.

    ``_userland()`` answers, so :func:`_no_resolver_report` would be false;
    but ``measuring()`` yields ``None`` (the class overrides the one hook and
    not the other), so no resolver that trusts none of its pins exists. The
    safe answer is to judge none of its declarations and pin none of them.
    """
    from rich.text import Text

    return [
        Text(
            f"{host_class} has a userland resolver but no measuring seam (`measuring()` yields "
            "None), so otto cannot measure its declared values: none of them was checked and "
            "none is pinned."
        ),
        "",
        Text(
            "The protocol survey below still runs: what this host serves, and on which port, "
            "is measured from the outside and does not depend on a userland resolver."
        ),
    ]


def _dry_run_report() -> "list[str]":
    """Say plainly that a dry run measured nothing, instead of rendering an all-guess table.

    A MESSAGE, NOT A GUARD, and the distinction is worth stating because this
    used to be both. ``Userland._send`` refuses to issue a probe under a dry
    run, so the pin is empty here whether or not this branch exists -- the
    paste-safety property is enforced there, once, for every command that
    triggers a resolution rather than for this verb alone. What is left for
    this function is which of two true answers a user gets, and the table is
    the worse one: thirteen rows of ``assumed`` says what the host WOULD do,
    which is a real reading, but ``_probe_report``'s empty-pin paragraph then
    invites the reader to "run this again outside that window", and there is no
    window. A dry run will not settle anything however long they wait.
    """
    return [
        "Dry run: no probe was issued, so there is nothing to report and nothing to pin.",
        "",
        (
            "Deliberate. `Userland._send` declines to issue a probe under a dry run -- a "
            "dry run reaches no device, so a probe would have no exit code to read and "
            "nothing settles. There is genuinely nothing measured to show. Run this "
            "without --dry-run to reach the device."
        ),
    ]


class UserlandHost:
    """Mixin: the hook a host answers with its one :class:`Userland`, or ``None``.

    Declared here, once, because TWO sibling mixins read it and neither owns
    it: :class:`~otto.host.privilege.PosixPrivilege` (which mechanism
    ``run(sudo=True)`` elevates with) and
    :class:`~otto.host.file_ops.PosixFileOps` (whether the device has the
    ``base64`` its ``read_file``/``write_file`` are built on). It lived on the
    privilege mixin while elevation was its only reader; a second reader made
    that an accident of who arrived first. The two alternatives were a second
    identical default on the other mixin -- one hook with two definitions,
    where MRO decides which is in force -- and reaching into the privilege
    mixin's hook from ``file_ops``, which is the same coupling with less of a
    name. :class:`~otto.host.unix_host.UnixHost` overrides it and is the only
    host that does.

    ``None`` is the default and it means "this host has told us nothing", not
    "nothing works". :class:`~otto.host.local_host.LocalHost` and
    :class:`~otto.host.docker_host.DockerContainerHost` never acquire one, so
    each reader has to decide what an absent resolver means for it, and both
    answer the same way: ``PosixPrivilege._elevate`` keeps building today's
    ``sudo``, and ``otto.host.file_ops.refuse_if_base64_is_absent`` declines to
    refuse. That is :func:`refuse_if_gapped`'s own asymmetry one level down --
    "we were not told" must not become "does not work".

    **WHAT IT WOULD COST TO GIVE THOSE TWO A RESOLVER, MEASURED 2026-08-14.**
    Read this before adding one, because the second reader makes it look like a
    file-ops change and it is not: the hook is shared, so a resolver on either
    class also decides how every ``run(sudo=True)`` there elevates, and
    ``resolve()`` has no scoped form -- there is no way to settle
    ``base64_flag`` without also producing an ``elevation`` verdict. Three
    findings, each from a run rather than a reading:

    * **the mechanism really does move.** A ``Userland`` over
      ``LocalHost.exec`` on this machine issued 7 probes in 16 ms and answered
      ``elevation=sudo``, so the built command was byte-identical -- but that is
      a property of the machine, not of the change. Scripted against the shape
      ``alpine`` actually has (measured: BusyBox 1.36.1, ``/bin/su``, no
      ``sudo``), the same wiring builds ``su -c <cmd>`` with NO password expect
      (neither class has a ``creds`` field, so ``_switch_creds()`` is empty);
      with neither applet it RAISES
      :exc:`~otto.host.errors.UnsupportedOnUserlandError` where today the caller
      gets a non-ok ``CommandResult``. Two of the three arms are a change of
      behaviour on the two host families that reach otto's own machine.
    * **on ``LocalHost`` the probes would measure the wrong shell.** ``exec``
      runs them through ``loop.subprocess_shell`` (``/bin/sh``) while ``run``
      runs commands in a persistent ``bash`` (``LocalSession``), so the resolver
      would describe a shell the caller's commands never use: measured,
      the shell probe answered ``"ash"`` on a machine that declares
      ``has_bash=True`` and really does run ``run()`` in bash, and the
      ``resolve()`` debug line would offer that value as a pasteable
      ``lab.json`` pin.
    * **neither class can be pinned out of it.** ``userland_options`` is a
      :class:`~otto.host.unix_host.UnixHost` field, so the escape hatch
      ``otto.host.file_ops.refuse_if_base64_is_absent`` offers an operator --
      declare all seven and the round issues nothing -- does not exist here, and
      adding one is an init-field change that needs a spec field to reach a
      host from lab data.

    The decomposition that would make it safe is in
    ``todo/busybox-phase-5-followups-2026-08-13.md`` §2 under
    ``file-ops-base64``. The two ``PATH_OPEN`` records on that surface are the
    holes this leaves, and they say so.

    **IT ALSO CARRIES THE ``probe`` VERB**, and the hook is why it lives here
    rather than on :class:`~otto.host.unix_host.UnixHost`. ``@cli_exposed``
    scopes a verb by the class that defines it, so putting it on the hook's own
    class gives ``otto host <id> probe`` to exactly the hosts that answer the
    hook -- INCLUDING the three that answer ``None`` (``LocalHost``,
    ``DockerContainerHost`` and ``EmbeddedHost``; only
    :class:`~otto.host.unix_host.UnixHost` overrides it). That is the point
    rather than a side effect: the paragraph above is a recorded hole, and a
    verb that was simply absent on those three classes would leave a user
    asking about the userland with no way to be told there is none -- and
    would withhold the protocol survey, which needs no resolver at all, from
    the one family that has nothing else to report.

    ``__slots__ = ()`` so it keeps composing with the ``@dataclass(slots=True)``
    hosts, exactly as the two mixins that inherit it do.
    """

    __slots__ = ()

    def _userland(self) -> "Userland | None":
        """Return this host's resolved userland capabilities, or None when it has none."""
        return None

    @asynccontextmanager
    async def measuring(self) -> "AsyncGenerator[Userland | None, None]":
        """Yield a resolver that trusts none of this host's pins, for one block.

        The default has no resolver to swap, so it yields ``None`` and changes
        nothing. :class:`~otto.host.unix_host.UnixHost` overrides it.
        """
        yield None

    def userland(self) -> "Userland | None":
        """Return the resolver the probe verb and the protocol survey share, or ``None``."""
        return self._userland()

    async def _probe_sudo_form(self, user: "str | None") -> "str | None":
        """Settle the sudo form through the exec's own resolver, for :meth:`probe` to report.

        The same call an ``exec(sudo=True)`` makes
        (``PosixPrivilege._prepare_exec_elevation``): one ``sudo -l "$SHELL"``,
        answered with the password when the host's creds hold one and at end
        of file otherwise, and nothing at all when the elevation is not
        sudo, the form is declared, or the session is already root. A refused
        password leaves the form unmeasured rather than failing the report.
        Returns the login sudo was asked as (whose answer the report shows),
        or ``None`` when none was asked.
        """
        prepare = getattr(self, "_prepare_exec_elevation", None)
        if prepare is None:
            return None
        try:
            await prepare(user)
        except PasswordRefusedError as exc:
            _logger.debug("userland: probe %r could not be asked (%s)", "sudo -l", exc)
        return self._probing_login(user)

    def _probing_login(self, user: "str | None") -> "str | None":
        """Return the login :meth:`_probe_sudo_form` asks sudo as, or ``None`` when it asks none.

        *user*, else the session's own; ``None`` on a host with no exec
        elevation to ask through.
        """
        if getattr(self, "_prepare_exec_elevation", None) is None:
            return None
        acting = getattr(self, "_acting_user", None)
        return None if acting is None else acting(user)

    def _sudo_unaskable(self, userland: "Userland", user: "str | None") -> "str | None":
        """Why ``probe`` must not ask sudo's form as *user*'s login; ``None`` when it may.

        The one eligibility check both sudo paths share (the declared form's
        :meth:`_verify_sudo_form` and the undeclared one in :meth:`probe`):
        :func:`elevation_unusable`, then an elevation measured as ``sudo``.
        """
        why = elevation_unusable(userland, self._probing_login(user))
        if why is not None:
            return why
        if userland.elevation != "sudo":
            return (
                f"the measured elevation is {userland.elevation!r}, and the sudo form is "
                "read only when the elevation is sudo"
            )
        return None

    async def _verify_sudo_form(self, user: "str | None", *, declared: str) -> KeyVerdict:
        """Judge the declared ``sudo_form`` against sudo itself, as *user*'s login.

        Call it inside :meth:`measuring`, after the measuring round: the
        resolver in force then declares nothing, so the exec's own question
        (:meth:`_probe_sudo_form`, one ``sudo -l "$SHELL"``) is asked even
        though the host pins a form. It is asked only when the round SETTLED
        the elevation as ``sudo``; otherwise the form is ``unchecked``, with
        why. The password goes out at most once, inside that one question.

        A declared ``shell`` is ``contradicted`` when sudo authenticated and
        refused the shell while holding a timestamp (the validate form works
        instead), and ``verified`` when sudo allowed the shell. A declared
        ``validate`` is ``verified`` when sudo refused the shell while holding
        a timestamp, which is all validate runs on; when sudo allowed the
        shell it is ``unchecked``, since that answer does not show sudo keeps
        a timestamp at all. No answer, a refused password (its message is the
        reason), an elevation the round did not settle as ``sudo`` or a root
        session that asks nothing leaves the form ``unchecked``
        (:meth:`_sudo_unaskable`).

        Raises:
            RuntimeError: the resolver in force declares a sudo form, so this
                was called outside :meth:`measuring` and would judge the pin
                against itself.
        """

        def verdict(state: VerdictState, reason: str, measured: "str | None" = None) -> KeyVerdict:
            return KeyVerdict(
                name="sudo_form", declared=declared, state=state, measured=measured, reason=reason
            )

        if declared not in _SUDO_FORM_RULE.values:
            return verdict(
                "unchecked",
                f"no question the probe asks measures {declared!r}; "
                f"it tells apart {list(_SUDO_FORM_RULE.values)}",
            )
        userland = self._userland()
        if userland is None:
            return verdict(
                "unchecked", "this host builds no userland resolver, so sudo is not asked"
            )
        if userland._options.sudo_form:  # noqa: SLF001 — same-module read of the declaration
            raise RuntimeError(
                "_verify_sudo_form needs the measuring resolver: call it in measuring()"
            )
        unaskable = self._sudo_unaskable(userland, user)
        if unaskable is not None:
            return verdict("unchecked", unaskable)
        login = await self._probe_sudo_form(user)
        if login is None:
            return verdict("unchecked", "this host asks sudo no question")
        if not userland.sudo_form_settled(login=login):
            return verdict("unchecked", _sudo_form_unmeasured_why(userland, login, declared=True))
        measured = userland.sudo_form(login=login)
        if measured == SUDO_FORM_SHELL:
            if declared == SUDO_FORM_SHELL:
                return verdict("verified", f"sudo let {login!r} run the session's shell", measured)
            # Allowed the shell, so sudo never said whether it keeps the
            # timestamp the validate form runs on (timestamp_timeout=0 keeps
            # none). Not asked a second time, so not a verdict either way.
            return verdict(
                "unchecked",
                f"sudo let {login!r} run the session's shell, which does not show whether it "
                "keeps the timestamp the validate form needs",
            )
        held = f"sudo authenticated {login!r}, refused the session's shell and holds a timestamp"
        if declared == SUDO_FORM_SHELL:
            return verdict("contradicted", f"{held}, so only the validate form runs", measured)
        return verdict("verified", f"{held}, which is all the validate form needs", measured)

    @cli_exposed(output_dir=False)
    async def probe(
        self,
        *,
        user: Annotated[
            "str | None",
            Opt(
                host_user="any",
                help="Open the probing session as this login (no sudo/su wrapping).",
            ),
        ] = None,
        scan_ports: "str | None" = None,
    ) -> Result:
        """Resolve this host's userland capabilities and survey the protocols it serves.

        RECON ONCE, THEN PIN -- that is the whole point, and it is why the
        pasteable payload is the product here rather than a footnote to a
        table. BusyBox devices are slow and :meth:`Userland.resolve` costs a
        probe round per fresh host object; a maintainer who runs this once and
        records the answers in that host's ``userland_options`` makes every
        later connection issue nothing, because ``_resolve_once`` asks only
        about names that are neither settled nor declared. Until now the pin
        was reachable only by reading a DEBUG log line, which is a poor place
        to keep the one output a user is meant to copy.

        IT MEASURES WHAT THE HOST DECLARES, TOO. The round runs inside
        :meth:`measuring`, through a resolver that trusts none of the host's
        pins, so every declared key is asked of the device and judged on its
        own (:meth:`Userland.verify`; ``sudo_form`` by
        ``_verify_sudo_form``), and the protocol survey runs in the same
        block. A declared value the measurement shows cannot work is a
        contradiction: one ``WARNING`` each, the measured value in the pin in
        its place, and a closing line. The host's own resolver is untouched.

        ``value`` is the report (``list[str | Table | Text]``), which the CLI
        renderer prints item by item, whatever the status. ``Status.Unstable``
        (exit 3) when anything was contradicted: that is a fact about the lab
        data a sweep across a lab SHOULD surface. Without contradictions, a
        failed session open returns ``Status.Error`` (exit 2). Otherwise ``Status.Success``,
        deliberately, in every other arm: a full table, a partial one, and a
        host with no resolver at all are all ANSWERS, and none of them is this
        command failing. A non-zero exit on the last two would make a sweep
        look broken on exactly the hosts whose state otto has already recorded
        and explained.

        Named ``probe`` rather than ``userland`` for two reasons that point the
        same way: it names what running it COSTS on the device this exists for
        (a real probe round, bounded by ``_RESOLVE_BUDGET_S``), matching the
        other verbs that spend a round trip; and a public ``userland()`` beside
        the ``_userland()`` hook would read as that hook's public face while
        returning something else entirely.

        Inherited by every host family, including the three that answer
        ``None`` -- see ``_no_resolver_report`` for why that is a case to
        state rather than a case to hide.

        THE PROTOCOL SURVEY FOLLOWS THE USERLAND SECTION: every registered
        term/transfer protocol the family serves, on the port it really
        listens on, discovered from inside the session or by a bounded sweep
        (spec 2026-09-14 host-probe-protocol-survey). ``user`` opens the
        session as that login (no sudo/su wrapping); ``scan_ports`` adds ports
        or ``a-b`` ranges to the sweep. Both are refused before any contact
        when they cannot apply, which is why the two checks sit above the
        resolver round rather than inside the survey: a typo in an option is
        the user's to fix and must not cost a probe round on a slow device.

        ``value`` carries Rich tables, otto's own sentences as Rich ``Text``
        (which wraps at the terminal width) and the one pin block
        (:func:`host_pin`) as plain ``str`` lines, which the CLI prints as
        written so the pin stays pasteable.
        """
        if is_dry_run():
            return Result(status=Status.Skipped, value=_dry_run_report())
        from .capability_grid import SessionIdentity
        from .lab_record import host_record
        from .survey.engine import run_survey
        from .survey.report import (
            survey_contradictions,
            survey_menu_pins,
            survey_pin,
            survey_report,
        )
        from .survey.sweep import parse_scan_ports

        try:
            parse_scan_ports(scan_ports)
        except ValueError as exc:
            return Result(status=Status.Error, msg=str(exc))
        # `getattr` rather than `self.capabilities`: the mixin is public, and a
        # third-party host that composes it without a capability grid must get
        # the verb rather than an AttributeError. No grid means no family that
        # refuses `user=`, so the option passes through.
        capabilities = getattr(self, "capabilities", None)
        refuses_user = capabilities is not None and (
            capabilities.session_identity is SessionIdentity.none
        )
        if user is not None and refuses_user:
            msg = f"su/switch_user is not supported on '{type(self).__name__}'"
            return Result(status=Status.Error, msg=msg)
        # One cast for every call below: the mixin is structurally a host to
        # the survey (it reads `valid_terms`/`valid_transfers` and opens a
        # session), but nothing in the hierarchy makes that a static fact --
        # `UserlandHost` deliberately does not inherit `BaseHost`, so that the
        # two sibling mixins can compose it.
        as_host = cast("BaseHost", self)
        # The declarations are the host's own resolver's, read outside
        # `measuring()`: inside it the resolver in force declares nothing.
        own = self._userland()
        declared = UserlandOptions() if own is None else own._options  # noqa: SLF001 — same-module read of the declarations
        declared_frame = None if own is None else own._command_frame  # noqa: SLF001 — same-module read
        verdicts: list[KeyVerdict] = []
        sudo_login: "str | None" = None
        async with self.measuring() as userland:
            if userland is not None:
                await userland.resolve()
                acts_as_root = getattr(self, "_acts_as_root", None)
                verdicts = await userland.verify(
                    declared,
                    command_frame=declared_frame,
                    acts_as_root=acts_as_root is not None and acts_as_root(user),
                )
                sudo_login = self._probing_login(user)
                if declared.sudo_form:
                    verdicts.append(await self._verify_sudo_form(user, declared=declared.sudo_form))
                    verdicts.sort(key=lambda v: v.name)
                elif (unaskable := self._sudo_unaskable(userland, user)) is None:
                    await self._probe_sudo_form(user)
                elif sudo_login is not None:
                    userland._leave_sudo_form_unasked(login=sudo_login, why=unaskable)  # noqa: SLF001 — same-module write
            survey = await run_survey(as_host, user=user, scan_ports=scan_ports)
        contradictions = contradictions_of(verdicts) + survey_contradictions(as_host, survey)
        host_name = getattr(self, "id", None) or type(self).__name__
        if not contradictions and survey.own_session_failure is not None:
            msg = f"{host_name}: probe opened no session: {survey.own_session_failure}"
            return Result(status=Status.Error, msg=msg)
        for c in contradictions:
            _probe_logger.warning("%s", c.warning(host_name))
        by_name = {v.name: v for v in verdicts}
        written = host_record(as_host) or {}
        # The raw entry, read only for which keys it writes (never a value).
        lab_entry = getattr(self, "lab_entry", None)
        entry = {} if lab_entry is None else lab_entry.entry
        values = (
            None
            if userland is None
            else _userland_pin_values(userland, by_name, sudo_login=sudo_login)
        )
        pin = host_pin(
            values,
            written=written,
            survey_members=survey_pin(as_host, survey, written=written),
        )
        if userland is None or values is None:
            # A resolver with no measuring seam is not "no resolver": say which.
            report = _no_resolver_report if own is None else _unmeasurable_report
            lines: "list[str | Table | Text]" = list(report(type(self).__name__))
            note = None
        else:
            rows = _capability_rows(userland, by_name, sudo_login=sudo_login)
            lines = _probe_report(
                userland, by_name, rows=rows, sudo_login=sudo_login, declared_frame=declared_frame
            )
            note = _userland_pin_note(rows, values)
        hint = _busybox_profile_hint(
            self, userland, data=_published_profiles(), declared_frame=declared_frame
        )
        value: "list[str | Table | Text]" = [
            *lines,
            "",
            *hint,
            *survey_report(as_host, survey),
            "",
            *_pin_section(
                note,
                pin,
                contradictions,
                withheld_lines(entry, written, pin),
                survey_menu_pins(as_host, survey, written=written),
            ),
        ]
        status = Status.Unstable if contradictions else Status.Success
        return Result(status=status, value=value)


# ===========================================================================
# The gap registry
# ===========================================================================
#
# ONE SOURCE OF TRUTH FOR THREE AUDIENCES.
# ``docs/superpowers/specs/2026-08-11-busybox-host-support-design.md`` §4:
# what otto knows about a non-GNU userland has to reach the runtime error, a
# user-facing docs page, and the parity queue -- and written three times it
# drifts three ways. It is written once, here, and the other two READ these
# records:
#
# 1. the runtime error -- :meth:`~otto.host.errors.UnsupportedOnUserlandError
#    .for_gap` renders its message from a record rather than from the caller's
#    f-string, so the surface, the evidence and the docs anchor arrive
#    together instead of as a bare ``sudo: not found``;
# 2. the docs page -- ``GAP_DOCS_PAGE``, one table row per record, anchored at
#    :attr:`Gap.docs_anchor`, with a test pinning the table to this list in
#    both directions;
# 3. the parity queue -- :attr:`Gap.queued_for` names the workstream that
#    would close each gap, so ``todo/busybox-parity-sweep-2026-08-11.md`` and
#    ``todo/busybox-tier3-fidelity-2026-08-13.md`` carry the PLAN for the work
#    and this table carries the FACT. Neither restates the other.
#
# THE FIRING RULE, verbatim from the spec, and it is the whole design:
#
#     **Measured-broken refuses up front; unmeasured runs.**
#
# A surface measured broken on the matrix raises
# :exc:`~otto.host.errors.UnsupportedOnUserlandError` immediately rather than
# emitting a command guaranteed to fail confusingly. A surface merely UNTESTED
# is not blocked: it runs, and the outcome is the measurement. Blocking
# untested surfaces would convert "we do not know" into "does not work" -- a
# lie in the expensive direction, which makes otto refuse things that work.
# :func:`refuse_if_gapped` is the only place that rule is spelled out in code,
# and :attr:`Gap.refuses` is the only place it is decided.
#
# WHAT MAY BE WRITTEN HERE. Measurements, not predictions. The spec's
# design-time list was a survey's guesses; every ``measured-broken`` record
# below instead names a command that was RUN and what it answered, and the
# three design-time candidates measurement did NOT support are recorded in the
# comment block below :data:`GAPS` rather than quietly dropped.
#
# WHICH CALL SITES CONSULT :func:`refuse_if_gapped` IS DATA, NOT PROSE. It is
# :attr:`Gap.paths` on each record below, one :class:`GapPath` per place otto
# touches the surface, and every count anything needs is derived from it --
# :func:`gap_path_totals`, :func:`table_guards`, :attr:`Gap.consults_the_table`,
# :attr:`Gap.fully_covered`. NO NUMBER IS WRITTEN IN THIS FILE BY HAND, and that
# is the whole reason the paths exist: this block used to say "THREE PRODUCT CALL
# SITES CONSULT refuse_if_gapped. EXACTLY THREE, and the count is the point",
# having previously said "none yet", then "exactly one", then "exactly two". A
# number a human retypes every change is a number that is wrong between changes,
# and this one was also AMBIGUOUS -- it counted GUARD FUNCTIONS while reading as
# though it counted sites, because ``read_file`` and ``write_file`` share one
# guard. Both counts are derived now and they are allowed to differ.
#
# WHY A SURFACE IS NOT A CALL SITE, which is the mistake the old count made
# structurally rather than by drifting. A surface is a fact about the DEVICE,
# measured once; a path is a place OTTO touches it, and otto touches most of
# these from more than one. Wiring one path leaves the others exactly as broken
# while a count of wired surfaces reports the surface done -- and three such
# holes were live in this codebase, unmentioned by any count, when the paths were
# written: ``run-command-line-length`` was guarded on ``SessionManager.run_cmd``
# and open on a named session and on a pooled ``exec()`` (one shared step
# guards all three now), and
# ``file-ops-base64`` can never fire on ``LocalHost`` or a docker container
# host. Read :data:`PATH_OPEN` for what that state is for.
#
# WHAT A WIRED PATH LOOKS LIKE, and it is the shape every registry consumer
# takes: the CALLER decides that this host belongs to the measured class -- a
# declared shell dialect of ``ash``, a declared ``has_bash=False``, a SETTLED
# ``base64_flag == "absent"``, a SETTLED ``applet_scp == "absent"`` -- and the
# TABLE decides whether that class is
# refused at all. Neither half is enough alone, which is why the record's own
# ``refuses`` cannot be the whole trigger and why no wired call site carries its
# own copy of the message. MOST of the guards key on a PROBE rather than a
# declaration and therefore await a :meth:`Userland.resolve`; that trade is
# argued at :func:`otto.host.file_ops.refuse_if_base64_is_absent`, at
# :func:`otto.host.unix_host.shutdown_command` and at
# :func:`otto.host.transfer.scp.refuse_if_scp_is_absent`, not here -- and they
# do not pay the same price, which is why each argues its own. Only the scp one
# ADDS a resolution to a path that awaited none before.
#
# NOT EVERY TABLE-BACKED PATH IS A REFUSAL, and :data:`PATH_ADAPTED` is where
# that stops being true. ``shutdown-command``'s guard has the same two halves --
# the caller decides the host is in the measured class, the table decides
# whether that class is refused -- and then does something no other consumer
# does: on the measured class it EMITS the spelling the device has and the
# operation succeeds. The record is the authority only for the residue, a device
# with neither spelling, which no matrix row is. Read :data:`PATH_ADAPTED`
# before adding the next consumer, because "wire it and refuse" is not the only
# shape any more.
#
# WIRING A RAISE SITE STAYS A PER-SURFACE DECISION that belongs with the call
# site being changed, and the ``reason`` strings of the unwired surfaces are
# still written to say what a call site WOULD refuse. Some surfaces having made
# that decision does not generalise to the rest, and the docs page states each
# surface's status separately for the same reason.
#
# NOT EVERY REFUSAL IN OTTO IS THIS TABLE'S, and the distinction is what
# :data:`PATH_PROBE_REFUSED` exists to keep straight. ``PosixPrivilege._elevate``
# and ``ShellFileTransfer.run_put``/``run_get`` refuse on what the host in
# front of them ANSWERED and render their OWN messages -- a different thing from
# this table's "otto measured this on the matrix", and downgrading a record would
# not stop them. Only the transfer pair is recorded as a path, because
# ``shell-transfer-base64`` is a surface in this table and elevation is not.
# Note what a WIRED path does NOT do to that distinction: its PREDICATE may be a
# probe, but its VERDICT and its MESSAGE are the record's, so a probe may decide
# that a host is in the measured class without becoming a second authority on
# whether the class is refused.

GAP_DOCS_PAGE = (
    "https://otto-sh.readthedocs.io/en/stable/architecture/subsystems/busybox-support.html"
)
"""Where the user-facing rendering of this table lives.

Named here rather than in the docs test so that a page MOVE is one edit and
every rendered error message follows it. ``tests/unit/test_docs_gap_sync.py``
resolves the page through this constant and pins its table to :data:`GAPS` in
both directions, so the anchors below are checked rather than promised.

It sits under ``subsystems/`` because that is where the architecture toctree
keeps its per-area pages; the top level of :doc:`/architecture/index` is
cross-cutting material only.
"""

MEASURED_BROKEN = "measured-broken"
"""Ran it, watched it fail, recorded what it said. This status REFUSES."""

UNTESTED = "untested"
"""Nobody has run it on this class of userland. This status does NOT refuse."""

_STATUSES = [MEASURED_BROKEN, UNTESTED]

# Anchor-safe by construction, because :attr:`Gap.docs_anchor` puts it after a
# `#`. Validated rather than trusted: a surface with a space or a backtick in
# it renders a docs link that silently goes nowhere, and a link that goes
# nowhere is exactly the drift this table exists to prevent.
_SURFACE_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")

# A dotted python name inside otto -- what :attr:`GapPath.site` and
# :attr:`GapPath.checked_by` are. Validated at construction for SHAPE only;
# whether the name RESOLVES, and whether the code it names does what the record
# claims, is checked in ``tests/unit/host/test_gap_registry.py``. Deliberately
# not resolved here: this module is imported on every CLI ``--help`` path, and a
# table that imported ``otto.link`` and ``otto.tunnel`` to validate itself would
# put the whole product behind the import budget guard.
_DOTTED_RE = re.compile(r"^otto(\.[A-Za-z_][A-Za-z0-9_]*)+$")

# ``tests/…/test_x.py::TestClass::test_name`` or ``…::test_name``.
_NODE_ID_RE = re.compile(r"^tests/[\w./-]+\.py(::[A-Za-z_][A-Za-z0-9_]*)+$")

PATH_ADAPTED = "ADAPTED"
"""This path meets the gapped surface and does the thing the device CAN do.

THE FIFTH STATE, and the first one that is good news. The other four all answer
"am I protected" -- three ways of being refused and one way of being broken --
because until ``shutdown-command`` every record described a surface otto could
only decline. This one answers a different question: otto asks the device which
spelling it has and emits that, so a host in the measured class is SERVED here
rather than refused. Recording it as :data:`PATH_WIRED` would tell a reader otto
still turns a BusyBox shutdown away, which is the one thing this state exists to
stop them concluding.

The measurement behind the record does NOT go away when a path reaches this
state, which is why the fix is a path state and not a deletion:
``shutdown`` really is absent on all five matrix rows, and a future caller that
hard-codes it needs to find that written down. The record's :attr:`Gap.status`
stays :data:`MEASURED_BROKEN` for the same reason it does on ``daemon-launch``
and ``run-command-line-length`` -- the status is about the DEVICE, and the
device has not changed.

WHAT IT OBLIGES, and both are enforced in ``__post_init__``.
:attr:`GapPath.checked_by` names the code that makes the choice, so the claim is
resolvable rather than prose. :attr:`GapPath.pinned_by` is REQUIRED, as it is for
:data:`PATH_PROTECTED` and for the same reason: "otto handles this now" is a
claim that stops being true silently. A refactor that lost the probe would put
``shutdown -h now`` back on the wire, the record would still read ADAPTED, and
nothing but the named test would notice.

WHY THE ``shell-transfer-base64`` PATHS ARE NOT THIS, though they also degrade
before they refuse. Those two take the refusal for a host otto meets in normal
service: ``ShellFileTransfer._select_codec`` raises on an UNSETTLED
``base64_flag``, because a probe round that never arrived does not get to choose
a codec, and a refused probe round is an ordinary event on a busy sshd. This
state's claim is stronger and is what earns it a name -- nothing otto can serve
is refused here, and an unsettled probe DEGRADES to the pre-existing GNU
spelling rather than raising. The only refusal left is for a device that
answered, on a batch that landed, that it has neither spelling.
"""

PATH_WIRED = "WIRED"
"""This path reads this record and refuses from it. The table is the authority.

:attr:`GapPath.checked_by` names the guard, and that claim is CHECKED rather
than trusted: the named guard has to exist, the site has to call it, and the
guard has to reach :func:`refuse_if_gapped` with this record's own surface. See
``tests/unit/host/test_gap_registry.py``.
"""

PATH_PROBE_REFUSED = "PROBE_REFUSED"
"""This path refuses, but on its OWN authority rather than this table's.

THE FOURTH STATE, and it exists because ``shell-transfer-base64`` is neither of
the obvious two. ``ShellFileTransfer.run_put`` (in ``otto.host.transfer.shell``)
reads :attr:`Userland.base64_flag`, raises
:exc:`~otto.host.errors.UnsupportedOnUserlandError` itself, and renders its own
message -- so calling it :data:`PATH_WIRED` would be false (downgrading this
record to :data:`UNTESTED` would not stop that refusal, and the message carries
none of the record's evidence or docs anchor), while calling it
:data:`PATH_OPEN` would be false the other way (nothing is silently broken; otto
declines before it sends).

WHAT A READER MUST TAKE FROM IT: the user is protected here, and this table is
a RECORD of the surface rather than the thing deciding it. WHAT A FUTURE
IMPLEMENTER MUST NOT DO: read it as a hole and add a second refusal. Wiring such
a path means MOVING the verdict onto the record, not adding one beside it.
"""

PATH_PROTECTED = "PROTECTED"
"""This path cannot reach the gapped operation -- something upstream refuses first.

Load-bearing on its own: without it ``otto.tunnel.manage.add_tunnel`` reads as a
permanent hole, and the fix someone reaches for is a guard that cannot fire --
this codebase's most common defect. :attr:`GapPath.checked_by` names the protector
and :attr:`GapPath.pinned_by` the test that holds it in place.
"""

PATH_ATTRIBUTED = "ATTRIBUTED"
"""This path attempts the surface, it fails, and this record names the failure.

THE SIXTH STATE, and the first one that is neither a refusal nor a hole. The
other five all answer "was the attempt made" the same way -- four say no
(something declined first) and :data:`PATH_OPEN` says yes and nothing was
learned from it. This one says the attempt was made, it failed on the DEVICE's
authority, and otto turned the device's answer into this record's.

WHY ``sftp-transfer`` COULD NOT TAKE ANY OF THE OTHER FIVE, and the reason this
state exists rather than a sixth guard. Whether a device serves sftp is a
property of its SSH SERVER's subsystem configuration, and the only thing that
answers it is opening the subsystem -- which is the operation. There is no fact
to pre-check: ``sftp-server`` is not on ``PATH`` even on a healthy GNU host (see
the applet-probe block above, which excludes it for exactly this reason), the
absolute path differs across distros and is compiled in on dropbear, and the
daemon is not the authority either. Every pre-check available answers "absent"
on hosts where sftp works, which is a refusal of a working host -- the one
mistake this whole table is ordered to avoid. So the attempt happens, and what
this state adds is that its failure arrives as otto's sentence instead of
asyncssh's.

WHAT IT BUYS OVER :data:`PATH_OPEN`, measured rather than asserted. Left open,
``UnixHost.put`` against a device with no sftp-server raises
``asyncssh.sftp.SFTPConnectionLost: 0 bytes read on a total of 4 expected
bytes`` -- prompt (22ms), residue-free, and naming nothing: not the subsystem,
not the device, not otto's surface, and not the ``shell`` backend this record
says to use instead. It reads as a truncated connection, so the diagnosis it
invites is "the link is flaky". Attributed, the same failure carries the four
facts every other refusal here carries.

WHAT IT DOES NOT CLAIM: that anything is protected. A caller who puts a file
over sftp to such a device still gets an exception and still moves no bytes.
This state is about the MESSAGE, and a reader must not count it as coverage in
the sense :data:`PATH_WIRED` means -- nothing was prevented, only explained.

WHAT IT OBLIGES, both enforced in ``__post_init__`` and both for the reasons
:data:`PATH_ADAPTED` gives. :attr:`GapPath.checked_by` names the code that does
the translating, and it is table-backed, so the same three checks that hold a
:data:`PATH_WIRED` claim hold this one: the guard exists, the site calls it, and
it reaches :func:`refuse_if_gapped` with this record's surface. That last one is
what keeps the table the authority -- downgrading this record to
:data:`UNTESTED` does not merely stop a message, it puts asyncssh's own error
back in the caller's hands untouched. :attr:`GapPath.pinned_by` is REQUIRED
because "otto explains this now" stops being true as silently as "otto handles
this now" does.
"""

PATH_OPEN = "OPEN"
"""This path is reachable, touches the gapped surface, and is still unguarded.

The state that has to be impossible to miss: a surface can be wired at one call
site and silently broken at another, and the count of wired sites says nothing
about that. Every :data:`PATH_OPEN` path is rendered on
:data:`GAP_DOCS_PAGE`, pinned in both directions by
``tests/unit/test_docs_gap_sync.py``, so a hole is visible to a reader and not
only to this table.
"""

_PATH_STATES = [
    PATH_ADAPTED,
    PATH_WIRED,
    PATH_PROBE_REFUSED,
    PATH_PROTECTED,
    PATH_ATTRIBUTED,
    PATH_OPEN,
]
"""The six states, ordered strongest-coverage first. Renders in this order.

:data:`PATH_ADAPTED` leads because it is the only one where the operation
SUCCEEDS on the measured device; the three after it are three ways of being
refused; :data:`PATH_ATTRIBUTED` comes next because the operation still fails
there and only its message is otto's; and :data:`PATH_OPEN` is the hole.

The ordering is a claim about how much a reader is protected, so
:data:`PATH_ATTRIBUTED` sitting BELOW the three refusals is deliberate and not
alphabetical drift: an attributed path prevents nothing.
"""


@dataclass(frozen=True)
class GapPath:
    """One place otto TOUCHES a gapped surface, and what is true of it there.

    **A surface is a fact about the DEVICE; a path is a place otto touches it.**
    One measurement, many call sites -- which is why these hang off a
    :class:`Gap` rather than replacing it. otto reaches most of these surfaces
    from more than one place, and wiring one of them leaves the others silently
    broken while a count of wired surfaces reports the surface done. Three such
    holes were live in this codebase when these records were written, all of them
    invisible to a table that recorded only surfaces.

    Frozen for the same reason :class:`Gap` is: every consumer reads and none
    writes.
    """

    site: str
    """The call site, as a dotted name under ``otto.`` -- ``module.Class.method``
    or ``module.function``.

    Resolvable, and RESOLVED by the test module: a renamed method or a moved
    function reddens rather than sitting here as stale prose. Shape only is
    checked at construction, because resolving it would mean importing
    ``otto.link`` and ``otto.tunnel`` from a module on the ``--help`` path.
    """

    state: str
    """One of :data:`PATH_ADAPTED`, :data:`PATH_WIRED`,
    :data:`PATH_PROBE_REFUSED`, :data:`PATH_PROTECTED`, :data:`PATH_OPEN`. Read
    those five for what each means."""

    detail: str
    """What this state MEANS at this site, in the reader's terms. Never empty.

    The state is the verdict and this is the evidence for it -- why the path is
    still open, or what makes it unreachable. A state with no detail is a claim
    with no argument, so ``__post_init__`` refuses one.
    """

    checked_by: str = ""
    """The dotted name of the code that makes this path safe, where one exists.

    :data:`PATH_WIRED`: the guard that consults this table -- REQUIRED, and
    checked to actually reach :func:`refuse_if_gapped` with this record's
    surface. :data:`PATH_ADAPTED`: the code that picks what the device can
    actually run -- REQUIRED, and checked the same way, because the one
    adaptation there is also the record's authority for the device that can run
    neither spelling. :data:`PATH_PROTECTED`: the upstream refusal -- REQUIRED,
    and checked to exist. Empty for the other two, and that is enforced:
    :data:`PATH_OPEN` has nothing to name, and :data:`PATH_PROBE_REFUSED`'s
    check is inline at the site rather than in a named function.
    """

    pinned_by: str = ""
    """A pytest node id for the test that holds this path where it is, if any.

    ``tests/…/test_x.py::TestClass::test_name``. Checked to EXIST -- the file is
    read and the named test looked for -- so a deleted or renamed test reddens
    here instead of leaving the record pointing at nothing. Optional, because
    not every path has one and inventing a name would be worse than admitting
    it; REQUIRED for :data:`PATH_PROTECTED`, whose whole claim is that something
    else refuses first and keeps refusing, and for :data:`PATH_ADAPTED`, whose
    claim that otto handles this now stops being true just as silently.
    """

    def __post_init__(self) -> None:
        if not _DOTTED_RE.match(self.site):
            raise ValueError(
                f"gap path site {self.site!r} is not a dotted name under `otto.`. It has "
                f"to be resolvable (`otto.host.session.SessionManager.run_cmd`), because "
                f"the site is what a stale claim is caught by -- prose cannot be resolved"
            )
        if self.state not in _PATH_STATES:
            raise ValueError(
                f"gap path {self.site!r} has state {self.state!r}, not one of {_PATH_STATES}"
            )
        if not self.detail:
            raise ValueError(
                f"gap path {self.site!r} is {self.state} and says nothing about what that "
                f"means here. A state with no detail is a verdict with no argument"
            )
        needs_checker = self.state in (
            PATH_WIRED,
            PATH_PROTECTED,
            PATH_ADAPTED,
            PATH_ATTRIBUTED,
        )
        if needs_checker and not self.checked_by:
            raise ValueError(
                f"gap path {self.site!r} is {self.state} and names nothing in `checked_by`. "
                f"{PATH_WIRED} has to name the guard that consults this table, "
                f"{PATH_ADAPTED} the code that picks what the device can run, "
                f"{PATH_ATTRIBUTED} the code that turns the device's failure into this "
                f"record's message, and {PATH_PROTECTED} the code that refuses upstream -- "
                f"unnamed, none of the four claims can be checked, which is the whole point "
                f"of recording it"
            )
        if not needs_checker and self.checked_by:
            raise ValueError(
                f"gap path {self.site!r} is {self.state} and names {self.checked_by!r} in "
                f"`checked_by`. {PATH_OPEN} means nothing guards it, and "
                f"{PATH_PROBE_REFUSED} means the check is inline at the site rather than a "
                f"named function -- neither may claim a checker"
            )
        if self.checked_by and not _DOTTED_RE.match(self.checked_by):
            raise ValueError(
                f"gap path {self.site!r} names checked_by={self.checked_by!r}, which is not "
                f"a dotted name under `otto.`; it has to resolve for the claim to be checked"
            )
        if self.state == PATH_PROTECTED and not self.pinned_by:
            raise ValueError(
                f"gap path {self.site!r} is {PATH_PROTECTED} and names no test. "
                f"'unreachable' is the one state that stops being true silently -- the "
                f"upstream refusal is somebody else's code and nothing here would notice "
                f"it going away, so the test that pins it is part of the claim"
            )
        if self.state == PATH_ADAPTED and not self.pinned_by:
            raise ValueError(
                f"gap path {self.site!r} is {PATH_ADAPTED} and names no test. "
                f"'otto handles this now' stops being true as quietly as 'unreachable' "
                f"does: a refactor that dropped the probe would put the broken spelling "
                f"back on the wire and leave this record reading ADAPTED, so the test "
                f"that pins the choice is part of the claim"
            )
        if self.state == PATH_ATTRIBUTED and not self.pinned_by:
            raise ValueError(
                f"gap path {self.site!r} is {PATH_ATTRIBUTED} and names no test. "
                f"'otto explains this now' stops being true as quietly as 'otto handles "
                f"this now' does, and more so: the translation only runs on a device that "
                f"has ALREADY failed, so losing it restores a green suite and an operator "
                f"back on asyncssh's own message, with nothing else reddening"
            )
        if self.pinned_by and not _NODE_ID_RE.match(self.pinned_by):
            raise ValueError(
                f"gap path {self.site!r} names pinned_by={self.pinned_by!r}, which is not a "
                f"pytest node id (`tests/…/test_x.py::TestClass::test_name`); it has to be "
                f"resolvable for the claim to be checked"
            )


@dataclass(frozen=True)
class Gap:
    """One thing otto cannot do on a userland, with the evidence behind it.

    Frozen because every consumer reads and none writes: the docs page renders
    it, the error renders it, and the parity queue points at it.

    **Frozen but NOT hashable, and that inference is the reason this is written
    down.** ``@dataclass(frozen=True)`` generates a ``__hash__`` over the
    fields, and :attr:`paths` is a ``list``, so the generated one raises
    ``TypeError: unhashable type: 'list'`` when it is finally called --
    ``set(GAPS)`` and ``{gap: ...}`` both fail that way, naming the list and not
    the field that holds it. Nothing hashes a record today, so this is a
    limitation rather than a bug, and the field type is not the thing to
    "fix": lists are this project's API default and a ``tuple[GapPath, ...]``
    would make every record's literal noisier to buy an ability nobody uses.
    :class:`GapPath` IS hashable (every field a ``str``), so a caller that wants
    a set of paths already has one. A caller that needs a set of RECORDS should
    key on :attr:`surface`, which is unique across the table and pinned so by
    ``test_every_surface_is_unique`` in ``tests/unit/host/test_gap_registry.py``.

    The invariant tying :attr:`status` to :attr:`measured_on` is enforced in
    ``__post_init__`` rather than left to review, because it IS the firing
    rule in data form: a record that refuses must carry the measurement that
    earns the refusal, and a record that carries no measurement must not
    refuse. Getting that pair wrong in either direction is the only way this
    table can lie. It is checked at CONSTRUCTION, which for the declared table
    means at import: a malformed record is a broken build, loudly, rather than
    a surprise the first time someone is refused.
    """

    surface: str
    """Stable, anchor-safe id -- ``[a-z0-9]`` words joined by ``-``.

    The lookup key, the docs anchor, and the name the error message prints.
    Not prose: it has to survive being pasted into a URL fragment.
    """

    status: str
    """:data:`MEASURED_BROKEN` or :data:`UNTESTED`. Decides whether this refuses."""

    reason: str
    """What breaks (or what is unknown), and what a caller should do instead.

    Written for the person reading the exception, so it names otto's own
    surface and the device's answer, not the internal that noticed.
    """

    measured_on: str
    """What was run, against which artifacts, and when -- the evidence.

    EMPTY for :data:`UNTESTED` and non-empty for :data:`MEASURED_BROKEN`, as
    ``__post_init__`` enforces. "We measured this on 2026-08-13" with no
    command named is not evidence; every string in the table names the
    artifact rows and the output they gave.

    **Name the code by what it EMITS, not by ``file.py:<line>``.** This string
    renders into the operator's error message, and a line number in it is the
    one claim here that nothing resolves: ``file-ops-base64`` carried two, both
    two lines stale by the time anyone re-read them, and dropping them cost
    nothing because :attr:`paths` already carries the same call sites as dotted
    names a test resolves. NO RECORD BELOW CITES ONE ANY MORE: the last two
    went out with ``shutdown-command``'s rewrite and with the since-closed
    ``nc-transfer`` record's. Keep it that way -- the sites are in ``paths``,
    where something resolves them.
    """

    queued_for: str
    """The workstream that would close this gap, or why nothing is queued.

    The parity queue's entry point. Never empty: "nobody owns this" is itself
    an answer a reader needs, and it is spelled out rather than left blank.
    """

    paths: list[GapPath] = field(default_factory=list)
    """Every place otto TOUCHES this surface, and what is true of it there.

    The surface is one measurement; this is the list of call sites it reaches
    otto through, and the two are not the same shape. A surface wired at one
    site and unguarded at another is COVERED by any count of wired surfaces and
    still broken for the caller who took the other path.

    Compulsory for :data:`MEASURED_BROKEN` and forbidden for :data:`UNTESTED`,
    both enforced in ``__post_init__``: a refusing record with no paths says
    nothing about otto and would vanish from the coverage view, while the
    untested records are test-fidelity gaps rather than call sites and inventing
    paths for them would be inventing evidence.

    Every count anything needs is DERIVED from this -- :attr:`open_paths`,
    :attr:`fully_covered`, :func:`gap_path_totals`, :func:`table_guards`.
    Nothing retypes one.
    """

    def __post_init__(self) -> None:
        if not _SURFACE_RE.match(self.surface):
            raise ValueError(
                f"gap surface {self.surface!r} is not anchor-safe: it must be lowercase "
                f"`[a-z0-9]` words joined by `-`, because it is used verbatim as the "
                f"fragment of {GAP_DOCS_PAGE}#<surface>"
            )
        if self.status not in _STATUSES:
            raise ValueError(
                f"gap {self.surface!r} has status {self.status!r}, not one of {_STATUSES}"
            )
        if not self.reason or not self.queued_for:
            raise ValueError(
                f"gap {self.surface!r} needs both a reason and a queued_for; a gap with no "
                f"stated consequence and no stated owner is a note, not a record"
            )
        # The firing rule, as an invariant on the data rather than a comment.
        if self.status == MEASURED_BROKEN and not self.measured_on:
            raise ValueError(
                f"gap {self.surface!r} is {MEASURED_BROKEN!r} and carries no measurement. "
                f"Measured-broken refuses up front, so the refusal has to be earned by a "
                f"command that was actually run; declare it {UNTESTED!r} instead"
            )
        if self.status == UNTESTED and self.measured_on:
            raise ValueError(
                f"gap {self.surface!r} is {UNTESTED!r} and carries a measurement "
                f"({self.measured_on!r}). Something measured is not untested -- if the "
                f"measurement showed it broken, declare it {MEASURED_BROKEN!r}"
            )
        # The coverage half of the same idea: a record must not be able to claim
        # coverage it does not have, in either direction.
        if self.status == MEASURED_BROKEN and not self.paths:
            raise ValueError(
                f"gap {self.surface!r} is {MEASURED_BROKEN!r} and names no path otto "
                f"touches it from. The surface is a fact about the device; a path is a "
                f"place otto meets it, and a record with none says nothing about otto -- "
                f"it would sit in the coverage view as neither wired nor open. Name at "
                f"least the site the measurement was taken against"
            )
        if self.status == UNTESTED and self.paths:
            raise ValueError(
                f"gap {self.surface!r} is {UNTESTED!r} and carries "
                f"{len(self.paths)} path(s). An untested record is not a call site -- it is "
                f"a surface nobody has run, and two of the three are test-fidelity gaps "
                f"rather than otto code at all. Do not invent paths for them"
            )

    @property
    def refuses(self) -> bool:
        """Whether this gap blocks the call. THE firing rule, decided once.

        ``True`` only for :data:`MEASURED_BROKEN`. Every other value --
        including a status this build has never heard of, were one to reach
        here past ``__post_init__`` -- answers ``False``, because the
        expensive mistake is refusing something that works.
        """
        return self.status == MEASURED_BROKEN

    @property
    def docs_anchor(self) -> str:
        """:data:`GAP_DOCS_PAGE` plus ``#<surface>`` -- where a user reads more."""
        return f"{GAP_DOCS_PAGE}#{self.surface}"

    def paths_in_state(self, state: str) -> list[GapPath]:
        """Return this record's paths in *state*, in declaration order.

        Raises:
            ValueError: *state* is not one of the four. A typo'd state would
                otherwise answer "no paths" forever, which for a caller counting
                holes is a count that cannot rise.
        """
        if state not in _PATH_STATES:
            raise ValueError(f"{state!r} is not a gap path state; there are {_PATH_STATES}")
        return [p for p in self.paths if p.state == state]

    @property
    def wired_paths(self) -> list[GapPath]:
        """The paths that read THIS record and refuse from it."""
        return self.paths_in_state(PATH_WIRED)

    @property
    def adapted_paths(self) -> list[GapPath]:
        """The paths where otto does what the device CAN do. The fixed ones."""
        return self.paths_in_state(PATH_ADAPTED)

    @property
    def attributed_paths(self) -> list[GapPath]:
        """The paths that still fail, with this record's sentence instead of a stranger's."""
        return self.paths_in_state(PATH_ATTRIBUTED)

    @property
    def open_paths(self) -> list[GapPath]:
        """The paths that are reachable and still unguarded. The holes."""
        return self.paths_in_state(PATH_OPEN)

    @property
    def table_backed_paths(self) -> list[GapPath]:
        """Every path whose MESSAGE is THIS record's.

        :data:`PATH_WIRED`, :data:`PATH_ADAPTED` and :data:`PATH_ATTRIBUTED`,
        in that order.

        Three states rather than one because all three reach
        :func:`refuse_if_gapped`, and for reasons that differ in what they do
        for the caller and agree in where the verdict lives. An
        :data:`PATH_ADAPTED` path serves the measured device and keeps the
        record as the floor for a device that can run neither spelling. An
        :data:`PATH_ATTRIBUTED` path serves nobody -- the operation has already
        failed -- and hands the record's four facts back instead of a
        stranger's byte count. A count that read only :data:`PATH_WIRED` would
        leave both guards out of :func:`table_guards` and answer
        :attr:`consults_the_table` ``False`` for records the guards name by
        surface -- a derived value that lies, which is the defect these paths
        exist to remove.

        NOT A COVERAGE COUNT, and the name says so: "table-backed" is about
        WHOSE SENTENCE the caller gets, not about whether anything was
        prevented. :attr:`fully_covered` is the other question and it treats
        these three alike for a different reason -- none of them is
        :data:`PATH_OPEN`, meaning none is silently broken.
        """
        return self.wired_paths + self.adapted_paths + self.attributed_paths

    @property
    def consults_the_table(self) -> bool:
        """Whether this record is the AUTHORITY anywhere -- any table-backed path.

        The question the docs page's "which surfaces does otto refuse from this
        table" prose is asking, and it is NOT :attr:`fully_covered`: the two
        disagree on ``shell-transfer-base64``, which refuses everywhere it is
        reachable and reads none of it from here. Answering that question with
        :attr:`fully_covered` would tell a reader the table decides something it
        does not.
        """
        return bool(self.table_backed_paths)

    @property
    def fully_covered(self) -> bool:
        """Whether no path otto touches this surface from is left silently broken.

        ``True`` when there is at least one path and none of them is
        :data:`PATH_OPEN` -- every place otto meets this surface either refuses
        (from this table, or on its own probe), cannot be reached at all, does
        what the device can do instead, or fails and SAYS SO in this record's
        words.

        SILENTLY is the load-bearing word, and :data:`PATH_ATTRIBUTED` is what
        made it earn its place: that state's operation still fails, so reading
        this as "the caller is protected" would be wrong there. What it means
        is that no path meets this surface and leaves the caller without the
        record -- which is the property the docs page's hole list is about.

        NOT NAMED ``fully_wired``, deliberately. A :data:`PATH_PROBE_REFUSED`
        path is covered and is not wired, so ``fully_wired`` would be a false
        name for ``shell-transfer-base64`` -- and a derived value that lies is
        exactly the defect paths exist to remove. Read :attr:`consults_the_table`
        for the wiring question; they are different questions and both are asked.
        """
        return bool(self.paths) and not self.open_paths


PTY_TYPED_LINE_MAX = 4095
"""Longest single line otto can type into a shell through a terminal. A DISCRIMINATOR.

The measurement behind the ``run-command-line-length`` record (in
:data:`GAPS` below, which reads it), hoisted into a constant because
:func:`otto.host.session.refuse_if_typed_line_would_be_cut` compares against
it and :func:`otto.host.session.typed_line_budget` hands it out. Read that
record for the evidence; this docstring is about the number's standing.

IT IS THE KERNEL'S BOUND, NOT ASH'S. A terminal in canonical mode holds one
line in N_TTY's 4096-byte buffer, the line's own newline included, so 4095
characters arrive and the rest of a longer line is dropped with no error.
Measured on 2026-11-13 through otto's own session on all five BusyBox QEMU
guests over telnet, and on BusyBox 1.35.0 over dropbear ssh and over its serial
console: 4095 intact, 4096 cut to 4095, on every release and every route.

WHY BUSYBOX ASH'S 1022-CHARACTER LINE EDITOR DOES NOT BOUND IT. That editor
(``CONFIG_FEATURE_EDITING_MAX_LEN``, 1024 on the upstream builds) is real and
cuts a typed line at 1022 characters -- but only while the terminal ECHOES.
Upstream ``read_line_input`` (``libbb/lineedit.c``) falls back to a plain
buffered read when the terminal is canonical with echo off, and a buffered read
takes a long line in pieces and loses nothing. otto's handshake turns echo off
(``stty -echo``, see :meth:`~otto.host.command_frame.BashFrame.handshake`)
before it types any command, so the editor never applies to a line otto types.
The same session with ``stty echo`` typed back cuts at 1022 on every release
and route, which is the condition the 2026-08-13 measurements of 1022 were
taken under. The behaviour is measured; the source path is read, not traced.

A device whose ``stty -echo`` fails (no ``stty`` applet, #953, or one that
refuses it) keeps echoing, and there the 1022 cut applies:
:data:`ASH_ECHOING_LINE_MAX` is that bound, and
:func:`otto.host.session.typed_line_ceiling` picks between the two from what
the handshake measured (:attr:`otto.host.terminal_mapping.Measurement.echoes`).

THE SCOPE OF THE CLAIM. 4095 is the Linux terminal's bound (N_TTY's canonical
line), measured on BusyBox guests. It is not claimed for a Zephyr board, whose
shell buffer (``CONFIG_SHELL_CMD_BUFF_SIZE``) is the real bound and is
unmeasured, nor as measured on bash.

**NEVER WIDEN THIS.** It is not a budget otto chose; a larger value re-opens
the silent cut for the band between the two numbers. Only a new measurement
moves it, and then to whatever that measurement answered.
"""

MACOS_TYPED_LINE_MAX = 1023
"""Longest line a macOS terminal holds in canonical mode (``MAX_CANON``, 1024, less the newline).

macOS's counterpart of :data:`PTY_TYPED_LINE_MAX`, read from the platform's
``MAX_CANON``, NOT measured: otto has no macOS machine in its test bed. It
bounds a line otto types into a LOCAL terminal session on macOS
(:func:`otto.host.session.typed_line_ceiling`).
"""

ASH_ECHOING_LINE_MAX = 1022
"""Longest line BusyBox ash takes from a terminal that still ECHOES. A DISCRIMINATOR.

ash's line editor (``CONFIG_FEATURE_EDITING_MAX_LEN``, 1024 on the upstream
builds) cuts a typed line at 1022 characters, with no error, but engages only
while the terminal echoes (:data:`PTY_TYPED_LINE_MAX` has why). Measured
2026-08-13 by a raw harness on BusyBox 1.16.1, 1.21.1, 1.28.1, 1.31.0 and
1.35.0 through a local pty, and on 1.35.0 over dropbear and OpenSSH; and
2026-11-13 through otto's own session after ``stty echo``, on the five BusyBox
QEMU guests over telnet and on 1.35.0 over dropbear ssh and its serial
console: 1022 intact, 1023 cut, on every release and route. It bounds a line
otto types into an ash shell whose handshake could not turn echo off
(:func:`otto.host.session.typed_line_ceiling`). Never widen it either.
"""


# The records. ORDER IS THE DOCS TABLE'S ORDER, so it is grouped the way a
# reader meets these: the file-moving surfaces first (the ones the `shell`
# backend exists for), then the command surfaces, then what is merely unknown.
#
# Every ``measured_on`` string names a command and its answer. The five matrix
# artifacts are 1.16.1, 1.21.1, 1.28.1, 1.31.0 and 1.35.0 -- the same rows
# `tests/_fixtures/busybox.py`'s BUSYBOX_MATRIX fetches and pins.
GAPS: list[Gap] = [
    Gap(
        surface="shell-transfer-base64",
        status=MEASURED_BROKEN,
        reason=(
            "the `shell` transfer backend prefers the device's own `base64` for every "
            "chunk, and a userland with no `base64` applet used to be unable to use it "
            "at all. It now FALLS BACK to `uuencode`/`uudecode` on a device measured to "
            "have those instead -- which is every BusyBox row in this matrix, including "
            "the 1.16.1 one that has no `base64`. So this record is a measurement about "
            "the applet, not a verdict about the backend: the transfer still works, one "
            "command per chunk plus a scratch file, and the only devices refused are "
            "those with NEITHER codec. base64 stays the preference where it exists, "
            "being the cheaper shape on the wire."
        ),
        measured_on=(
            "BusyBox 1.16.1 ships no `base64` applet -- `tests/integration/busybox_bed/"
            "test_applet_userland.py`'s `_EXPECTED_BASE64` records False for that row "
            "and `tests/integration/busybox_bed/test_shell_codec.py`'s "
            "`_EXPECTED_BASE64_FLAG` records None, while 1.21.1 and every later matrix "
            "row decode with `-d`"
        ),
        queued_for=(
            "nothing -- `todo/busybox-parity-sweep-2026-08-11.md`'s uu item is built and "
            "covered per row in `tests/integration/busybox_bed/test_shell_codec.py`, and "
            "the PTY path that used to be queued here is measured: a `term: telnet` "
            "BusyBox host routes this backend through a pooled shell session whose typed "
            "lines are cut past 4095 characters (the `run-command-line-length` record), "
            "so PUT now SIZES its chunk lines to that budget, and multi-chunk round "
            "trips run over telnet on all five guests -- uuencode on 1.16.1, base64 on "
            "the rest"
        ),
        paths=[
            GapPath(
                site="otto.host.transfer.shell.ShellFileTransfer.run_put",
                state=PATH_PROBE_REFUSED,
                detail=(
                    "DEGRADES first and refuses second, both on its OWN authority. "
                    "`_select_codec` reads `Userland.base64_flag` and, on a settled "
                    "absence, switches to the `uuencode` codec rather than declining -- so "
                    "on the 1.16.1-shaped device this record is about, the surface is "
                    "routed around and the transfer happens. What still refuses is a "
                    "device with NEITHER codec (`applet_uudecode` settled absent too) and "
                    "a host whose probe round never arrived at all, which is kept distinct "
                    "from a measured absence because a refused probe must not select a "
                    "codec. Both raise `UnsupportedOnUserlandError` with their own message "
                    "and consult this record for none of it, so the user is protected here "
                    "and this table is the RECORD rather than the thing deciding: "
                    "downgrading it to `untested` would not stop either refusal. Wiring it "
                    "means MOVING the verdict onto this record, never adding a second "
                    "refusal beside these"
                ),
                pinned_by=(
                    "tests/unit/host/transfer/test_shell_transfer.py::TestShellPutRefusal"
                    "::test_neither_codec_raises_before_any_command"
                ),
            ),
            GapPath(
                site="otto.host.transfer.shell.ShellFileTransfer.run_get",
                state=PATH_PROBE_REFUSED,
                detail=(
                    "the same degrade-then-refuse as `run_put`, through the same "
                    "`_select_codec`, with one difference that is not cosmetic: GET needs "
                    "`uuencode` where PUT needs `uudecode`, because the device only "
                    "ENCODES here. They are separate applets, so a device could support "
                    "one direction and not the other. GET also checks its size probe "
                    "first and the codec second, which changes the order of two refusals "
                    "and nothing about this one"
                ),
                pinned_by=(
                    "tests/unit/host/transfer/test_shell_transfer.py::TestShellGetRefusal"
                    "::test_neither_codec_raises_before_any_command"
                ),
            ),
        ],
    ),
    Gap(
        surface="file-ops-base64",
        status=MEASURED_BROKEN,
        reason=(
            "`Host.read_file` and `Host.write_file` move their payload through the "
            "device's `base64` too, and unlike the `shell` transfer they hard-code it: "
            "`src/otto/host/file_ops.py` emits `base64 <path>` and `... | base64 -d` "
            "whatever `Userland.base64_flag` says. They cannot ADAPT, so otto REFUSES "
            "both up front instead, on any host whose userland actually settled "
            "`base64_flag` on `absent` -- rather than emitting a command that comes "
            "back as the device's own `not found`, attributed to the file the caller "
            "asked for. What the refusal replaces is a `FileNotFoundError` naming a "
            "file that is present, and, for a write, a destination truncated to zero "
            "bytes by the redirect before the missing applet was ever reached. Only "
            "these two are refused: `put`/`get` choose a transfer backend and are "
            "covered by `shell-transfer-base64`"
        ),
        measured_on=(
            "the same 1.16.1 rows as `shell-transfer-base64`, against the two call sites "
            "`paths` names below, both of which still emit the same fixed spelling. NO "
            "LINE NUMBERS, deliberately: `paths` carries each site as a dotted name a "
            "test RESOLVES, so a rename or a move reddens instead of sitting here as "
            "stale prose -- which is what the two numbers this field used to carry had "
            "already become, each off by two, in a string that renders into the "
            "operator's own error message. The DESTRUCTIVE half was "
            "measured directly, 2026-08-14, running the 1.16.1 artifact's own ash with "
            "`PATH=/nonexistent`, the isolation that makes a missing applet genuinely "
            "unreachable on a build that is not a standalone shell: "
            "`echo aGk= | base64 -d > <file>` "
            "against a 17-byte file answered rc=127 `sh: base64: not found` and left "
            "that file at 0 bytes, since the shell opens the redirect before it "
            "resolves the command. `>>` (otto's `append=True`) left it intact"
        ),
        queued_for=(
            "the REFUSAL has landed, in `otto.host.file_ops.refuse_if_base64_is_absent` "
            "-- this registry's third product call site, and the first whose predicate "
            "is a probe rather than a declaration. A FIX is still the full-parity "
            "workstream's, `todo/busybox-parity-sweep-2026-08-11.md`: the codec "
            "SELECTION that landed for `shell-transfer-base64` -- "
            "`ShellFileTransfer._select_codec`, which degrades to `uuencode` on a "
            "settled `base64` absence -- is what these two would need to read, so the "
            "two are one change and not two. The record stays `measured-broken` because "
            "the surface still is -- otto now declines the operation instead of "
            "emitting one it cannot run"
        ),
        paths=[
            GapPath(
                site="otto.host.file_ops.PosixFileOps.read_file",
                state=PATH_WIRED,
                checked_by="otto.host.file_ops.refuse_if_base64_is_absent",
                detail=(
                    "reads this record through the guard and declines before it emits "
                    "`base64 <path>`. The guard's PREDICATE is a probe -- a SETTLED "
                    "`base64_flag == 'absent'` -- and its VERDICT and MESSAGE are this "
                    "record's, which is what makes the table the authority here"
                ),
                pinned_by=(
                    "tests/unit/host/test_file_ops_base64_refusal.py::TestReadFileArrivesAtTheGuard"
                    "::test_a_device_with_no_base64_is_refused_before_anything_is_read"
                ),
            ),
            GapPath(
                site="otto.host.file_ops.PosixFileOps.write_file",
                state=PATH_WIRED,
                checked_by="otto.host.file_ops.refuse_if_base64_is_absent",
                detail=(
                    "the same guard, and the more valuable of the two: the command it "
                    "declines to emit is DESTRUCTIVE on exactly the device that cannot run "
                    "it, since the shell opens `> <path>` before it resolves `base64`. Two "
                    "sites, one guard -- which is why the count of wired PATHS and the count "
                    "of wired GUARDS are different numbers, both derived"
                ),
                pinned_by=(
                    "tests/unit/host/test_file_ops_base64_refusal.py::TestWriteFileArrivesAtTheGuard"
                    "::test_a_device_with_no_base64_is_refused_and_the_file_is_untouched"
                ),
            ),
            GapPath(
                site="otto.host.local_host.LocalHost._userland",
                state=PATH_OPEN,
                detail=(
                    "`LocalHost` mixes in `PosixFileOps` and never builds a `Userland`: it "
                    "inherits `UserlandHost._userland`, which answers `None`, so "
                    "`refuse_if_base64_is_absent` returns on its `None` arm before it ever "
                    "reads this record. Nothing has been measured about such a host's "
                    "userland, so the refusal correctly does not fire -- but the SURFACE is "
                    "still reachable, and a local shell without `base64` gets the "
                    "`FileNotFoundError`-blaming-a-present-file failure this record "
                    "describes. Closing it means giving the host a resolver, not widening "
                    "the guard -- and it stays open because that resolver was MEASURED "
                    "(2026-08-14) to change more than this surface: it also decides how "
                    "every local `run(sudo=True)` elevates, and its probes run in "
                    "`exec`'s `/bin/sh` rather than the `bash` `run()` uses, which "
                    "measured the shell as `ash` on a machine declaring "
                    "`has_bash=True`. See `UserlandHost` for the three findings and "
                    "`todo/busybox-phase-5-followups-2026-08-13.md` §2 for the "
                    "decomposition. The exposure this leaves is also the smaller of the "
                    "two: the device here is the machine otto itself runs on, and every "
                    "`base64` otto has measured absent was BusyBox 1.16.1"
                ),
                pinned_by=(
                    "tests/unit/host/test_file_ops_base64_refusal.py::TestTheFamiliesWithNoResolver"
                    "::test_the_hook_is_declared_once_and_only_unix_host_overrides_it"
                ),
            ),
            GapPath(
                site="otto.host.docker_host.DockerContainerHost._userland",
                state=PATH_OPEN,
                detail=(
                    "the same `None` arm as `LocalHost`, and the sharper case of the two: an "
                    "`alpine` container IS a BusyBox userland, so this is a host otto can "
                    "meet the measured class on and will never refuse. It has no resolver to "
                    "settle `base64_flag` with, so the guard has nothing to key on. Sharper, "
                    "but NOT live on the flagship image: measured 2026-08-14 against "
                    "`alpine:3.20`, BusyBox 1.36.1 ships `/bin/base64` and a `base64 | "
                    "base64 -d` round trip returns its input, matching the matrix "
                    "(`tests/integration/busybox_bed/test_applet_userland.py` records `base64` "
                    "absent on 1.16.1 alone). What is exposed is an image with the applet compiled "
                    "out. Wiring it is held for the same shared-hook reason as `LocalHost` "
                    "-- see `UserlandHost` -- with one cost that is this class's own: every "
                    "probe is a `docker exec` dispatched as one exec channel on the PARENT, "
                    "so the first elevated command or `read_file` would spend 7-11 of them "
                    "against a server that refuses excess channels rather than queueing "
                    "them, with no `userland_options` to pin them out. The elevation arm it "
                    "would take is measured rather than guessed: `alpine` has `su` and no "
                    "`sudo`, so `run(sudo=True)` would move from today's `sudo -S ...` "
                    "(rc 127, `sudo: not found`) to `su -c <cmd>`, which succeeds as root "
                    "and answers `su: must be suid to work properly` under `-u 1000`"
                ),
                pinned_by=(
                    "tests/unit/host/test_file_ops_base64_refusal.py::TestTheFamiliesWithNoResolver"
                    "::test_the_hook_is_declared_once_and_only_unix_host_overrides_it"
                ),
            ),
        ],
    ),
    Gap(
        surface="sftp-transfer",
        status=MEASURED_BROKEN,
        reason=(
            "the `sftp` transfer backend needs a server-side sftp subsystem, and a "
            "stock BusyBox userland ships none. Note what does NOT decide this: the "
            "ssh daemon. Packaged dropbear serves sftp perfectly well when the machine "
            "provides an sftp-server binary, so the question is what the DEVICE has, "
            "not which daemon answered. Use the `shell` backend"
        ),
        measured_on=(
            "TWO measurements of the same device, and the second is what the message keys "
            "on. The dropbear rig, 2026-08-13: an `sftp` session into the pinned BusyBox "
            "root fails "
            "with `/bin/sh: /usr/lib/sftp-server: not found` -- ash inside the chroot, "
            "not the host's shell (driven by `sftp(1)` against a dropbear this codebase "
            "grafted onto that chroot; the rig has since been retired and the live "
            "BusyBox bed is telnet-only by design, so this half is a standing "
            "measurement rather than a re-runnable test). "
            "Then otto's OWN backend against that same dropbear rig, 2026-08-14: "
            "`UnixHost.put` on a host built with `transfer: sftp` raises "
            "`asyncssh.sftp.SFTPConnectionLost: 0 bytes read on a total of 4 expected "
            "bytes` in 22ms, having moved no bytes and left nothing behind on either side "
            "-- the subsystem channel is accepted, the far side's exec of `sftp-server` "
            "exits 127, and the channel closes before the SFTP version exchange. The "
            "first measurement is what a DEVICE does; the second is what a CALLER gets, "
            "and only the second can be improved from a call site"
        ),
        queued_for=(
            "nothing for a fix, deliberately: the `shell` backend is the answer for these "
            "devices and it is verified end to end on five live BusyBox guests "
            "(`tests/integration/busybox_bed/test_shell_codec.py`). The criterion-3 "
            "proof originally ran over real ssh against a dropbear rig that has since "
            "been retired; the guests carry it over telnet instead. "
            "What HAS landed is the ATTRIBUTION, in "
            "`otto.host.transfer.sftp.open_sftp_or_attribute`. Note what deliberately did "
            "NOT land, because the absence is the finding: there is no pre-emptive refusal "
            "here and there is not meant to be one. Every fact a pre-check could key on "
            "answers `absent` on hosts where sftp works -- `sftp-server` is not on `PATH` "
            "even on Debian, its absolute path differs across distros and is compiled into "
            "dropbear, and the daemon is not the authority since packaged dropbear serves "
            "sftp fine when the machine provides the binary. The only definitive test is "
            "opening the subsystem, which IS the operation, so this record improves the "
            "failure instead of preventing it"
        ),
        paths=[
            GapPath(
                site="otto.host.transfer.sftp.SftpFileTransfer.run_get",
                state=PATH_ATTRIBUTED,
                checked_by="otto.host.transfer.sftp.open_sftp_or_attribute",
                detail=(
                    "opens the subsystem through the guard, which is where the attempt is "
                    "made and where its failure is translated. NOT a refusal and not "
                    "protection: a device with no sftp-server still fails, in the same "
                    "22ms and with the same nothing transferred. What changed is the "
                    "sentence -- `SFTPConnectionLost: 0 bytes read on a total of 4 "
                    "expected bytes`, which names no subsystem and reads as a flaky link, "
                    "becomes this record's reason, measurement and docs anchor, with "
                    "asyncssh's own error chained beneath it. It keys on nothing about the "
                    "host: the `busybox` profile lists `sftp` in `valid_transfers` "
                    "deliberately, and a device with an sftp-server installed never "
                    "reaches this arm because its subsystem starts"
                ),
                pinned_by=(
                    "tests/unit/host/test_sftp_transfer_attribution.py::TestGetArrivesAtTheGuard"
                    "::test_a_device_with_no_sftp_server_gets_this_record_instead_of_a_byte_count"
                ),
            ),
            GapPath(
                site="otto.host.transfer.sftp.SftpFileTransfer.run_put",
                state=PATH_ATTRIBUTED,
                checked_by="otto.host.transfer.sftp.open_sftp_or_attribute",
                detail=(
                    "the same guard for the same missing subsystem in the other direction, "
                    "and charged ONCE per `put()` rather than once per file because it sits "
                    "above the per-file fan-out `_put_files_sftp` gathers. That position is "
                    "also why the `file-ops-base64` defect shape -- a present file reported "
                    "missing -- does not occur here even without the guard: the failure "
                    "happens before any `src` is named, so the per-file "
                    "`Result(status=Status.Error, msg=f'{src}: {outcome}')` arm never renders it "
                    "and no file is ever blamed for the subsystem"
                ),
                pinned_by=(
                    "tests/unit/host/test_sftp_transfer_attribution.py::TestPutArrivesAtTheGuard"
                    "::test_a_device_with_no_sftp_server_gets_this_record_instead_of_a_byte_count"
                ),
            ),
        ],
    ),
    Gap(
        surface="scp-transfer",
        status=MEASURED_BROKEN,
        reason=(
            "the legacy `scp` protocol needs an `scp` binary on the far side, and a "
            "stock BusyBox userland has none. Same caveat as `sftp-transfer`: the "
            "daemon is not the authority, the device's userland is. Use the `shell` "
            "backend"
        ),
        measured_on=(
            "TWO measurements, and the second is what the refusal keys on. The dropbear "
            "rig, 2026-08-13: `scp -O` into the pinned BusyBox root fails with "
            "`/bin/sh: scp: not found`, and the file does not land -- same test as "
            "`sftp-transfer`; the two take different routes on purpose, since `scp -O` "
            "reaches for a remote binary while `sftp` opens a subsystem. Then the five "
            "matrix artifacts through the batched applet probe, 2026-08-14: `scp` is "
            "absent from the applet list on 1.16.1, 1.21.1, 1.28.1, 1.31.0 and 1.35.0 "
            "(`tests/integration/busybox_bed/test_applet_userland.py` records it per row). The "
            "first measurement is what a device DOES; the second is what a device can be "
            "ASKED, "
            "and only the second can be read at a call site"
        ),
        queued_for=(
            "nothing for a fix, deliberately: the `shell` backend is the answer for these "
            "devices and it is verified end to end on five live BusyBox guests "
            "(`tests/integration/busybox_bed/test_shell_codec.py`), "
            "and there is no second spelling to adapt to -- `ScpOptions` carries no "
            "binary-name override, and the name the far side runs is the legacy protocol's "
            "rather than otto's. What HAS landed is the REFUSAL, in "
            "`otto.host.transfer.scp.refuse_if_scp_is_absent` -- this registry's fifth "
            "product call site. The record stays `measured-broken` because the surface "
            "still is: otto now declines the transfer instead of attempting one the device "
            "cannot serve"
        ),
        paths=[
            GapPath(
                site="otto.host.transfer.scp.ScpFileTransfer.run_get",
                state=PATH_WIRED,
                checked_by="otto.host.transfer.scp.refuse_if_scp_is_absent",
                detail=(
                    "reads this record through the guard and declines before "
                    "`_get_files_scp` opens the connection. The guard's PREDICATE is a "
                    "probe -- a SETTLED `applet_scp` of `absent` -- and its VERDICT and "
                    "MESSAGE are this record's, which is what makes the table the authority "
                    "here. It keys on what the DEVICE answered and never on the host's "
                    "profile: the `busybox` profile lists `scp` in `valid_transfers` "
                    "deliberately, because a BusyBox device with a real `scp` installed "
                    "alongside transfers perfectly well"
                ),
                pinned_by=(
                    "tests/unit/host/test_scp_transfer_refusal.py::TestGetArrivesAtTheGuard"
                    "::test_a_device_with_no_scp_is_refused_before_the_connection_is_opened"
                ),
            ),
            GapPath(
                site="otto.host.transfer.scp.ScpFileTransfer.run_put",
                state=PATH_WIRED,
                checked_by="otto.host.transfer.scp.refuse_if_scp_is_absent",
                detail=(
                    "the same guard for the same missing remote binary in the other "
                    "direction. Two sites, one guard -- which is why the count of wired "
                    "PATHS and the count of wired GUARDS are different numbers, both "
                    "derived. The guard is charged ONCE per `put()` and not once per file, "
                    "because it sits above the per-file fan-out `_put_files_scp` gathers"
                ),
                pinned_by=(
                    "tests/unit/host/test_scp_transfer_refusal.py::TestPutArrivesAtTheGuard"
                    "::test_a_device_with_no_scp_is_refused_before_the_connection_is_opened"
                ),
            ),
        ],
    ),
    Gap(
        surface="daemon-launch",
        status=MEASURED_BROKEN,
        reason=(
            "`otto.host.daemon.launch_command` wraps every daemon in "
            '`setsid bash -c \'exec -a "$1" "${@:2}"\' _ <sentinel> <argv>` so the '
            "process carries a findable `argv[0]`, and a stock BusyBox userland has no "
            "bash. The body is not portable to ash either, so this is not a `bash`->`sh` "
            "substitution: it needs a different argv[0] mechanism. otto REFUSES the "
            "launch instead, on any host declaring `has_bash=False`, rather than emitting "
            "a command whose failure it would not notice -- `otto.link.manage._root_run` "
            "does not raise on a non-ok result, a qdisc mutation's failure is caught by "
            "the caller's own re-read, and NOTHING re-reads after a timer launch, so `link "
            "impair --expire` used to report SUCCESS for a timer that was never running "
            "and an impairment that therefore never expired. "
            "What is refused is only the DAEMON: impair without `--expire` "
            "and repair when done, since `tc` needs no bash. `otto.tunnel`'s socat launch "
            "is not refused here because it is unreachable -- `resolve_chain` rejects "
            "such a host as a tunnel path member first"
        ),
        measured_on=(
            "the five matrix artifacts, 2026-08-13. `bash` is not an applet on any row, "
            "and the guests carry no `/usr/bin` at all -- "
            "`tests/integration/busybox_bed/test_guest_smoke.py`'s "
            "`test_no_gnu_userland_hides_behind_the_guest` re-measures that per row. "
            "Running the wrapper body under "
            "each row's own ash instead: 1.16.1 and 1.21.1 answer `ash: exec: line 1: "
            "-a: not found`, having no `exec -a`; 1.28.1, 1.31.0 and 1.35.0 DO parse "
            '`exec -a` and then mis-expand `"${@:2}"` into a substring of `$1` -- with '
            "`$1=SENTINEL` the launch execs `NTINEL` and answers `_: exec: line 1: "
            "NTINEL: not found`. So the naive fix trades a clean `not found` for a "
            "corrupted program name"
        ),
        queued_for=(
            "the REFUSAL has landed, in "
            "`otto.host.daemon.refuse_if_launch_wrapper_needs_bash` -- this registry's "
            "second product call site. A FIX has not, and is not written up in the "
            "full-parity workstream (`todo/busybox-parity-sweep-2026-08-11.md`) yet: this "
            "table is the record, and the queue file carries the plan for work that has "
            "one. A fix is a portable argv[0] mechanism, which is a design question and "
            "not a spelling change. The record stays `measured-broken` because the surface "
            "still is -- otto now declines the launch instead of emitting one it cannot "
            "run"
        ),
        paths=[
            GapPath(
                site="otto.link.manage._launch_daemon",
                state=PATH_WIRED,
                checked_by="otto.host.daemon.refuse_if_launch_wrapper_needs_bash",
                detail=(
                    "the only path in `otto.link` that reaches `launch_command`, shared by "
                    "both expire-timer flavours, so the refusal cannot be bypassed by adding "
                    "a third launch. Keys on a DECLARED `has_bash is False` -- free, no probe "
                    "-- and hands the verdict and the message to this record"
                ),
                pinned_by=(
                    "tests/unit/host/test_daemon_launch_refusal.py"
                    "::TestTheTableDecidesWhetherTheClassIsRefused"
                    "::test_flipping_the_record_to_untested_stops_the_refusal"
                ),
            ),
            GapPath(
                site="otto.tunnel.manage.add_tunnel",
                state=PATH_PROTECTED,
                checked_by="otto.tunnel.manage.validate_path",
                detail=(
                    "otto's other tagged-daemon launch, and NOT a hole: `add_tunnel` refuses a "
                    "`has_bash=False` host as a tunnel path member before it plans anything -- "
                    "so the `launch_command` further down is unreachable on exactly the hosts "
                    "this record covers. It correctly has no guard, and adding one here would "
                    "be a guard that cannot fire. The refusal is loud, is a `ValueError` rather "
                    "than this table's error, and predates this record. Named at "
                    "`validate_path` and not at its caller because BOTH of "
                    "`add_tunnel`'s modes route through it -- `resolve_chain` on the real "
                    "path, `planned_chain` under `--dry-run`, which reaches no device and "
                    "launches nothing -- so this is where deleting the refusal has to red"
                ),
                pinned_by=(
                    "tests/unit/tunnel/test_manage_resolve.py::TestResolveChain"
                    "::test_busybox_profile_host_rejected_as_chain_member"
                ),
            ),
        ],
    ),
    Gap(
        surface="shutdown-command",
        status=MEASURED_BROKEN,
        reason=(
            "BusyBox has no `shutdown` applet, and `shutdown -h now` is what "
            "`Host.shutdown()` used to emit unconditionally. otto now ASKS: "
            "`otto.host.unix_host.shutdown_command` reads the resolved `applet_shutdown` "
            "and `applet_poweroff` capabilities and emits the spelling the device has, so "
            "a BusyBox device is powered off through `poweroff` rather than told otto "
            "cannot. THIS RECORD IS NOT A REFUSAL FOR ANY MEASURED DEVICE -- what is left "
            "of it is the floor: a device that answers `absent` to BOTH names has nothing "
            "otto can emit, and is refused before anything is sent instead of being told a "
            "shutdown succeeded. `Host.reboot()` is NOT affected and must not be lumped in "
            "with this -- `reboot` is present on every matrix row and "
            "`UnixHost._soft_reboot` works as shipped"
        ),
        measured_on=(
            "the five matrix artifacts, 2026-08-13, re-measured through the batched applet "
            "probe 2026-08-14: `shutdown` is absent from the applet list on 1.16.1, "
            "1.21.1, 1.28.1, 1.31.0 and 1.35.0, while `reboot` and `poweroff` are present "
            "on all five (`tests/integration/busybox_bed/test_applet_userland.py` records it "
            "per row). "
            "BusyBox will only run an applet its own list carries, so the list is the whole "
            "answer here -- and it is also why the choice always has somewhere to go: no "
            "measured row is refused by this record"
        ),
        queued_for=(
            "nothing -- the FIX has landed, in `otto.host.unix_host.shutdown_command`, and "
            "it is this registry's first. The full-parity workstream "
            "(`todo/busybox-parity-sweep-2026-08-11.md`) asked for a userland probe rather "
            "than a hard-coded swap that would break every GNU host, and that is what "
            "`applet_shutdown`/`applet_poweroff` are. The record stays `measured-broken` "
            "because the DEVICE still is: `shutdown` is absent on every row, a future "
            "caller that hard-codes it needs to find that written down, and the "
            "neither-spelling refusal is still earned by this measurement"
        ),
        paths=[
            GapPath(
                site="otto.host.unix_host.UnixHost.shutdown",
                state=PATH_ADAPTED,
                checked_by="otto.host.unix_host.shutdown_command",
                detail=(
                    "resolves the userland, then emits `shutdown -h now` where the device "
                    "has that applet and `poweroff` where it does not -- so every matrix "
                    "row is shut down rather than refused. The choice reads the capability "
                    "VALUE alone, because degrading on a guess costs at worst the command "
                    "otto already emitted; the refusal for a device with neither asks "
                    "`is_settled` first, so a probe round that never arrived cannot become "
                    "a verdict. `UnixHost.reboot` is a DIFFERENT surface and is not a path "
                    "of this record: `reboot` is present on every matrix row"
                ),
                pinned_by=(
                    "tests/unit/host/test_power.py::TestShutdownPicksTheSpellingTheDeviceHas"
                    "::test_a_device_without_shutdown_is_powered_off_with_poweroff"
                ),
            ),
        ],
    ),
    Gap(
        surface="run-command-line-length",
        status=MEASURED_BROKEN,
        reason=(
            f"a line typed into a shell through a terminal is SILENTLY CUT past "
            f"{PTY_TYPED_LINE_MAX} characters -- the kernel holds one typed line in a "
            "4096-byte buffer, its newline included -- so a different, shorter command "
            "runs and its success is reported as the caller's. `Host.run()` refuses "
            "instead, up front, on any host whose declared shell dialect is `ash`: "
            "`run()` drives a PERSISTENT session, which `SshSession.open_transport` opens "
            'with `term_type="dumb"`, so the far side allocates a pty and the command '
            "arrives as a TYPED LINE. The bound is on the LINE and not on the command -- "
            "otto's framing adds 38 characters to the command's first line, leaving "
            f"{PTY_TYPED_LINE_MAX - 38} for the longest line of the command itself. "
            "BusyBox ash's own line editor cuts at 1022 characters, but only while the "
            "terminal echoes. otto's handshake turns echo off before it types a command "
            "and records whether that took; where it did not (no `stty`, or one that "
            "refuses it) the session's bound is 1022, less the same 38, and `run()` "
            "refuses against it once the session is open, before typing anything. "
            f"{PTY_TYPED_LINE_MAX} is the Linux terminal's bound, measured on BusyBox "
            "guests, not on bash and not on a Zephyr board. "
            "`Host.exec(..., terminal=False)` over direct ssh runs on a pooled session "
            "without a pty, is unaffected, and is NOT refused: it is the way to send this "
            "command there. Every other `exec()` (`terminal` unset or `True`, or on a "
            "telnet, proxied-login or hooked host) types into a pooled shell session "
            "with a terminal, so it is refused like `run()`, measured in the exec "
            "frame it types; `ShellFileTransfer` sizes its chunk lines to the same "
            "budget. A named session's `HostSession.run()`, which `ShellFileTransfer` "
            "rides, is refused the same way, by the same check, against that "
            "session's own frame and echo. A LOCAL host's named session with a terminal is "
            "refused too, whatever its frame, against the canonical line of the machine "
            f"otto runs on ({PTY_TYPED_LINE_MAX} on Linux, {MACOS_TYPED_LINE_MAX} on macOS): "
            "bash's line editor takes the terminal out of canonical mode only while it "
            "reads a line, so a line typed while the previous command still runs is cut "
            "there; `terminal=False` is the way to send such a line"
        ),
        measured_on=(
            "Measured in several runs; the 2026-11-13 ones explain the first two. "
            "2026-08-13, dropbear 2022.83 against BusyBox 1.35.0, then all five pinned rows "
            "(1.16.1, 1.21.1, 1.28.1, 1.31.0, 1.35.0) through a local pty, with a raw "
            "harness typing into a shell whose terminal still echoed: 1022 intact, 1023 "
            "cut with no error, identical against OpenSSH; the exec channel took 9000 "
            "characters and broke at 9001, and the same harness carried 18437 characters "
            "into bash and over 20000 into dash. 2026-08-21, the five BusyBox QEMU guests "
            "over telnet through otto's session: 1023 intact and nothing lost up to 4000; "
            "the stall it recorded at 4090 did not reproduce on 2026-11-13. 2026-11-13, "
            "all five guests over telnet and BusyBox 1.35.0 over dropbear ssh and over its "
            "serial console, through otto's own session (`x=<pad>` then `echo ${#x}`, so a "
            "cut reads as a short count): after otto's handshake, which runs `stty -echo`, "
            f"{PTY_TYPED_LINE_MAX} characters arrive intact and a line of "
            f"{PTY_TYPED_LINE_MAX + 1} is cut to {PTY_TYPED_LINE_MAX}, on every release and "
            "route; the same session after `stty echo` cuts at 1022 on every release and "
            "route. The 1022 bound is the line editor's, which BusyBox engages only while "
            "the terminal echoes, and only the 2026-08-13 harness typed with echo on. "
            "2026-11-13, BusyBox 1.35.0 over telnet, dropbear ssh and its serial console, "
            "through otto's session under the bed's normal (bash) frame, with a "
            "session-setup hook that turned echo back on and made `stty` fail before the "
            "handshake: the handshake reached READY reading `onlcr, echo on`, and a raw line "
            "of 1023 characters was cut to 1022; the same hook on test1's GNU bash over ssh "
            "cut nothing at 1023. 2026-11-13, the same three routes with the `ash` frame "
            "declared and the same hook: the line budget read 984 and a 1023-character "
            "`run()` was refused naming 1022"
        ),
        queued_for=(
            "the REFUSAL has landed, in "
            "`otto.host.session.refuse_if_typed_line_would_be_cut` -- this registry's "
            "first product call site. A FIX has not, and stays unqueued "
            "deliberately: it is a pty-free `run()` path, not a larger buffer, "
            "because the buffer belongs to the device. The record stays `measured-broken` "
            "because the surface still is -- otto now declines the command instead of "
            "running a shorter one"
        ),
        paths=[
            GapPath(
                site="otto.host.session.SessionManager.run_cmd",
                state=PATH_WIRED,
                checked_by="otto.host.session.refuse_if_typed_line_would_be_cut",
                detail=(
                    "the per-command path of `Host.run()` for every host family, and one of "
                    "the two below that read this record. The guard keys on "
                    "`isinstance(frame, AshFrame)` -- the DECLARED dialect, free and "
                    "synchronous -- sizes the line otto would TYPE including its own framing, "
                    "and refuses a line over 4095 before `_ensure_session`, so it costs no "
                    "connection; once the session is open, before anything is typed, "
                    "`_refuse_line` (the path below), called by `_log_and_run`, checks again "
                    "against that session's "
                    "bound (1022 where its terminal still echoes)"
                ),
                pinned_by=(
                    "tests/unit/host/test_run_line_length.py::TestAnAshHostRefusesInsteadOfTruncating"
                    "::test_flipping_the_record_to_untested_stops_the_refusal"
                ),
            ),
            GapPath(
                site="otto.host.session._refuse_line",
                state=PATH_WIRED,
                checked_by="otto.host.session.refuse_if_typed_line_would_be_cut",
                detail=(
                    "the line refusals of `_log_and_run`, the one live step of "
                    "`SessionManager.run_cmd`, of a pooled "
                    "`exec()` (`_exec_on_pooled`) and of a NAMED session's `run()` "
                    "(`HostSession.run`), so the same line gets the same refusal from "
                    "`Host.run()` and from a named session: on an open session that reads a "
                    "terminal it refuses a line over that session's bound before typing "
                    "it, measured in the frame the call types (the exec frame for an "
                    "`exec()`). A pooled `exec()` reads a terminal unless it is "
                    "`terminal=False` on direct ssh (or a command otto wrote that needs "
                    "none); there the call is line-edited like a typed command, and the "
                    "message advises `exec(..., terminal=False)` only where the same call "
                    "would be accepted with it (`BaseHost._exec_plain` for the call's user, "
                    "sudo and expects). A local host's named session with a terminal is refused "
                    "whatever its frame, against the canonical line of the machine otto "
                    "runs on. A session WITHOUT a terminal has no typed-line "
                    "limit and is not refused"
                ),
                pinned_by=(
                    "tests/unit/host/test_run_line_length.py::TestTheRefusalIsScoped"
                    "::test_a_pooled_exec_over_the_line_is_refused_before_anything_is_typed"
                ),
            ),
        ],
    ),
    Gap(
        surface="product-lifecycle",
        status=UNTESTED,
        reason=(
            "nobody has run otto's product verbs -- `Host.stage()`, `Host.install()`, "
            "`Host.uninstall()` and `Host.is_installed()` -- against a BusyBox userland, "
            "and no tier can, because those four emit NO command of their own. Each "
            "iterates `Host.products` and delegates to a `Product`, and `Product` "
            "declares all four of its methods abstract. otto ships exactly ONE concrete "
            "body, `ShellProduct.stage`, and it is a single `await host.put(...)` -- a "
            "surface this table already covers. Everything else that would reach the "
            "device is project-supplied product code otto does not own, so a test that "
            "measured `install` here would be measuring the `Product` subclass the test "
            "itself wrote. Untested, therefore not blocked -- and with no products "
            "declared, `stage`/`install`/`uninstall` are successful no-ops on any "
            "userland and `is_installed()` is False"
        ),
        measured_on="",
        queued_for=(
            "nothing, and not for the usual reason: there is no otto code here to fix. "
            "What would close this is a PROJECT taking a real `Product` to a real "
            "BusyBox device and reporting what its `install` emitted -- at which point "
            "the gap, if there is one, belongs to the command that failed (`run`, `put`) "
            "and is recorded under THAT surface rather than this one. "
            "`todo/busybox-parity-sweep-2026-08-11.md` is where such a finding lands"
        ),
    ),
    Gap(
        surface="busybox-over-a-real-network",
        status=UNTESTED,
        reason=(
            "no BusyBox target is exercised over a PHYSICAL network path. The artifact "
            "tier runs the binary as a local subprocess. The live BusyBox guests moved "
            "onto real NICs on 2026-08-22 -- each one now drives an e1000 through its "
            "own kernel stack onto a TAP device on its hop, where QEMU's user-mode "
            "stack used to terminate the connection and re-originate it, so Ethernet "
            "framing, MTU and window behaviour are genuinely on the path now. What is "
            "still missing is a wire: a TAP is host-local, with no propagation delay "
            "and no loss, and nothing has been measured across the new path yet "
            "either. Untested, therefore not blocked"
        ),
        measured_on="",
        queued_for=(
            "Tier 3 fidelity item B, `todo/busybox-tier3-fidelity-2026-08-13.md`: aim a "
            "BusyBox target across a physical link. The harness that item would have "
            "extended is retired, and the bed that replaced it has since closed the "
            "emulated-stack half of the gap -- the guests' own drivers and kernels are "
            "on the path. What is left is a BusyBox device across a link with real "
            "timing and loss on it, and a measurement taken over one"
        ),
    ),
    Gap(
        surface="console-work-shell-without-alias",
        status=UNTESTED,
        reason=(
            "a console whose shell outlives otto's session (`console_options.login` or "
            "`logout` false) runs otto's commands in a work shell, a child of that shell "
            "that otto proves with an alias mark. A shell with no `alias` command, such "
            "as BusyBox `hush` or an `ash` built without alias support, cannot hold the "
            "mark, so the open is refused with `the shell started none` and otto never "
            "falls back to the console's own shell. This is read from the code, not "
            "measured: no such shell is on the bed. Untested, therefore not blocked here "
            "-- the refusal is the open's own. Use a shell with `alias` (stock BusyBox "
            "`ash` has it), or set `console_options.login` and `logout` true so otto "
            "logs in and out, which needs a login prompt on the line (a `getty`/`login` "
            "in front of the shell)"
        ),
        measured_on="",
        queued_for=(
            "nothing planned, by the maintainer's ruling of 2026-11-28 (hush shells are "
            "not considered for now). A user who needs it opens an issue; see #1406"
        ),
    ),
]
"""Every declared userland gap, in the order the docs table renders them.

The single source of truth §4 of the spec asks for. Read it, do not edit it in
flight: the entries are declared constants, and the three consumers (the
runtime error, the docs page, the parity queue) all assume this list is what
the codebase says it is.

Adding one is a four-part claim -- what breaks, why, what proved it, and who
would fix it -- and :class:`Gap` refuses a record that leaves any of the four
out.
"""

# Design-time candidates that are NOT records above, kept here rather than
# quietly dropped. The spec's §4 "Known entries at design time" came from a
# survey; the entries above are what phases 1-5 actually ran. Where the two
# disagree the measurement wins, and a reader comparing the spec to this file
# is owed the reason each missing candidate is missing.
#
# THREE ENTRIES, ONE REASON, and the reason is what gives this block its
# standing: each was MEASURED, and the measurement did not support the
# prediction -- ``pgrep``/``pkill``, ``sudo`` and ``reboot``. That is the count
# the docs page quotes ("three candidates ... dropped for exactly this reason
# once they were measured"), and it is the count to keep in sync with it.
#
# The survey's fourth candidate, product ``install``/``stage``/``uninstall``,
# is deliberately NOT here any more. Nothing ever measured it, so it never
# belonged in a block whose whole authority is "measured, not predicted" -- one
# entry cleared by reasoning devalues the other three. It is a record above
# instead, ``product-lifecycle``, ``untested``, which is where a surface nobody
# has run belongs. See that record for why nobody can: otto ships no
# implementation of the half that touches the device.
#
# Recorded as a comment and not as records, because a `Gap` is a gap: a
# candidate that measurement CLEARED is not one, and putting it in `GAPS`
# would put a non-gap in the docs table and in the parity queue.
#
# ``pgrep``/``pkill`` -- predicted absent, MEASURED PRESENT on all five matrix
#     artifacts (2026-08-13). The spec's item was test hygiene rather than
#     product behaviour anyway: nothing under ``src/otto/`` spawns either.
# ``sudo`` -- absent on all five rows, but this is ADAPTATION, not a gap.
#     ``su`` is present on all five and ``Userland.elevation`` already probes
#     for exactly this, picking ``su``; it refuses only when BOTH answer no.
# ``reboot`` -- the spec pairs it with ``shutdown``; measurement separates
#     them. ``reboot`` is an applet on all five rows, so only the ``shutdown``
#     half is a gap (see ``shutdown-command``) -- and that half is now ADAPTED
#     to rather than refused, which is a second way this pair had to be kept
#     apart: `_soft_reboot` needed no change at all.


def gap_for(surface: str) -> "Gap | None":
    """Return the declared gap for *surface*, or ``None`` if none is declared.

    ``None`` is the answer for a surface nobody has written down, and that is
    not the same as a surface known to work -- but it leads to the same place,
    because :func:`refuse_if_gapped` does not block what it has no measurement
    for.
    """
    for gap in GAPS:
        if gap.surface == surface:
            return gap
    return None


def gap_path_totals() -> dict[str, int]:
    """How many paths across :data:`GAPS` are in each state. DERIVED, never typed.

    The replacement for the count this module's comment block used to carry by
    hand ("EXACTLY THREE", after "none yet", "exactly one" and "exactly two" --
    a number a human retyped every change, and the reason this function exists).
    Every state is a key even at zero, so a reader of the output cannot mistake
    "no paths in that state" for "that state is not a thing here".

    :data:`GAP_DOCS_PAGE` prints this table verbatim and
    ``tests/unit/test_docs_gap_sync.py`` pins the page's numbers to these, so
    there is no number on either side that a human maintains.
    """
    totals = dict.fromkeys(_PATH_STATES, 0)
    for gap in GAPS:
        for path in gap.paths:
            totals[path.state] += 1
    return totals


def table_guards() -> list[str]:
    """Every distinct guard function a table-backed path names, sorted.

    Table-backed is :attr:`Gap.table_backed_paths` -- :data:`PATH_WIRED` and
    :data:`PATH_ADAPTED`, the two states whose verdict is this record's. Named
    for that rather than ``wired_guards``, which it used to be called: an
    ADAPTED path reaches :func:`refuse_if_gapped` exactly as a wired one does,
    so a name scoped to ``WIRED`` would have to either exclude a real table
    consumer or mean something other than what it says.

    A SECOND count, and it is not the first one: five table-backed paths reach
    this table through four guards, because ``read_file`` and ``write_file``
    share one. The prose that used to say "three product call sites" was
    counting guards and reading as though it counted sites, which is exactly the
    ambiguity a hand-maintained number buys. Both numbers are derived, and they
    are allowed to differ.
    """
    return sorted({p.checked_by for gap in GAPS for p in gap.table_backed_paths})


def refuse_if_gapped(
    surface: str, *, host: str = "", attempted: str = "", observed: str = ""
) -> None:
    """Raise if *surface* is measured broken; return quietly otherwise.

    **Measured-broken refuses up front; unmeasured runs.** The spec's rule,
    and the only implementation of it. Three outcomes and only one of them
    raises:

    * *surface* has a :data:`MEASURED_BROKEN` record -- raise, before anything
      is emitted, with the record's own evidence and docs anchor in the
      message;
    * *surface* has an :data:`UNTESTED` record -- return. otto does not know
      this fails, and refusing would turn "we do not know" into "does not
      work", which is a lie in the expensive direction: it makes otto decline
      things that work;
    * *surface* is not in the table at all -- return, for the same reason,
      more so.

    *host*, *attempted* and *observed* only decorate the message. None of them
    changes the verdict: the table is about a class of userland, and the caller
    is the one that decided this host belongs to it.

    *observed* IS STILL A DECORATION, and it is worth saying plainly because it
    is the one that reads like a mode. It replaces the message's
    ``nothing was attempted`` lead for a caller whose attempt IS the probe --
    today only :func:`otto.host.transfer.sftp.open_sftp_or_attribute`, whose
    surface cannot be pre-checked without refusing hosts that work. The three
    outcomes above are unchanged by it, and so is the ``untested`` behaviour
    that makes such a call worth routing through here at all: downgrade the
    record and this returns, which for that caller means the device's own error
    reaches the operator untranslated rather than a second message being
    silently dropped.

    Raises:
        UnsupportedOnUserlandError: *surface* is declared
            :data:`MEASURED_BROKEN`. Nothing was attempted -- unless the caller
            passed *observed*, which says what was -- which is precisely why it
            is this exception and not
            :class:`~otto.result.HostCommandError`.
    """
    gap = gap_for(surface)
    if gap is None or not gap.refuses:
        return
    raise UnsupportedOnUserlandError.for_gap(gap, host=host, attempted=attempted, observed=observed)
