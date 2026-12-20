"""How each userland is ASKED the question every contract in this tree asserts.

THE STIMULUS VARIES PER CELL; THE ASSERTED PROPERTY DOES NOT. That sentence is
the whole design and it was arrived at by getting it wrong first. The first
six contracts were written against bash -- ``printf '%s\\n%s\\n' ...``, ``(exit
42)``, ``sleep N`` -- and a Zephyr RTOS shell has none of those spellings, so
the first reading of the bed venue's red was "Zephyr cannot express these
contracts" and the first proposal was to narrow four of them. That was wrong.
Zephyr returns an exit code (a signed errno: an unknown command answers ``-8``,
``-ENOEXEC``, and ``kernel version`` answers ``0``) and it frames its output (``help``
is multi-line and exits 0). What is missing is bash's VOCABULARY, not the
PROPERTY. A vocabulary layer that also varied the assertion would turn seven
contracts into a per-userland suite that can never disagree with the product --
exactly the drift this suite exists to remove.

So this module carries STIMULI AND EXPECTED VALUES, and nothing else. It holds
no predicate, no callable and no assertion, which
``tests/unit/test_conformance_bed.py`` pins by inspecting the field types: the
moment a vocabulary can carry behaviour, a userland can quietly answer a
different question.

DERIVED FROM LAB DATA, NOT A HAND-WRITTEN TABLE KEYED BY ELEMENT.
:func:`vocabulary_for` splits on the USERLAND axis
(:func:`tests._fixtures.profiles.axes_for`), which is itself resolved from the
host otto builds out of ``lab.json`` -- so a new guest added to the lab gets a
correct dialect for free, which is the same reason ``tests/conftest.py``'s
``_zephyr_kit`` derives rather than tabulates. A hand-written table keyed by
element goes stale silently, because a missing entry looks like a passing cell.
An unrecognised userland RAISES here for that reason. The one per-element
datum, a Zephyr guest's recorded ``help`` (:data:`ZEPHYR_SHELLS`), is derived
from that guest's recording, and a guest with none raises too.

WHY NOT ``HostKit``. ``tests/conftest.py``'s :class:`~tests.conftest.HostKit`
is the prior art and it is not enough: it carries "a command that succeeds" and
"one that fails", while these contracts also need a KNOWN DISTINCT failure
code, a SECOND failing command whose code cannot be confused with the first's,
and a command with KNOWN MULTI-LINE output. It is also keyed by BACKEND ID,
and the bed's own measurements say that cannot be reached from a
:class:`~tests._fixtures.profiles.Cell`: there is no backend id for ``test2``,
``test3`` or ``test4``. This extends the idea rather than restating it.

Not to be confused with :mod:`otto.testing.conformance`, which asserts that
pluggable BACKEND INTERFACES conform. This tree is about HOST CONTRACTS.
"""

import enum
import functools
import re
import shlex
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from pathlib import PurePath
from typing import Any

from otto.host.command_frame import SessionMarkers, build_command_frame
from otto.testing import EXACT_OUTPUT_CASES, OutputCase
from tests._fixtures import witness_shell
from tests._fixtures.labdata import register_custom_hosts
from tests._fixtures.shell_transcripts import (
    ZEPHYR_EXTRA_COMMANDS,
    recordings,
    zephyr_recorded_output,
)
from tests.conformance._mints import SIZING_ID

#: The sentinel prefix every otto command frame builds its markers from
#: (``otto.host.command_frame``: ``__OTTO_<session-id>_BEGIN__`` and friends).
#: Named here because the framing contract asserts it never reaches a caller,
#: and the same literal is what
#: ``tests/integration/host/test_embedded_host_integration.py``'s
#: ``TestMultilineOutputClean`` checks against these very guests.
OTTO_SENTINEL_PREFIX = "__OTTO_"


#: A command word no frame holds, rendered by :func:`frame_read_back`.
_PROBE_COMMAND = "otto_conformance_status_probe"


def frame_read_back(frame_type: str) -> "str | None":
    """The status read-back the frame registered as *frame_type* types after a command, or None.

    Asked of the frame itself: it renders a command, and the one line that is
    neither the command nor a marker is the read-back. A frame that renders
    more than one such line is refused, since this suite would not know
    which one carries the status.
    """
    register_custom_hosts()
    frame = build_command_frame(type_name=frame_type)
    markers = SessionMarkers.for_session(session_id=SIZING_ID)
    rendered = re.split(r"[\r\n]", frame.frame(_PROBE_COMMAND, m=markers))
    others = [
        line
        for line in rendered
        if line and line != _PROBE_COMMAND and not line.startswith(OTTO_SENTINEL_PREFIX)
    ]
    if len(others) > 1:
        raise ValueError(
            f"the {frame_type!r} frame types {others!r} around a command; the conformance "
            f"suite reads at most one status read-back"
        )
    return others[0] if others else None


# The two POSIX tokens. Neither is a substring of any prompt, sentinel or shell
# builtin, so a leak of any of those breaks the exact-equality assertions the
# POSIX vocabulary can afford.
_FRAME_TOKEN = "otto-conformance-frame"
_TAIL_TOKEN = "otto-conformance-tail"
# How long the unix vocabulary's long-running commands sleep: one value, so a judge
# that reads `long_running_seconds` is reading the sleep that actually runs. Long
# enough that the cancel contract's control (the command must still run for the
# stop bound after the cancel) keeps a wide margin on a loaded runner; no sunny-day
# path waits for it, since every contract that runs it stops or kills it.
_UNIX_LONG_RUNNING_S = 30


class OutputArm(enum.Enum):
    """Which evidence a vocabulary's :attr:`Vocabulary.output_cases` are.

    One rule, two strengths of evidence: the output contract names the arm a
    cell ran in its observable, and this is where that is decided, once, at
    each vocabulary's definition.
    """

    SHIPPED_TABLE = "shipped-table"
    """:data:`otto.testing.EXACT_OUTPUT_CASES`: programs whose bytes the tester chose."""

    FIRMWARE_OUTPUT = "firmware-output"
    """Stock commands whose output the firmware, not the tester, fixes."""

    UNESCAPED_IAC = "unescaped-iac"
    """The shipped table, with each row holding 0xFF expected as a console
    declaring :data:`otto.host.options.UNESCAPED_IAC` carries it. Chosen by the
    output contract from the opened host's declaration, never by a vocabulary."""


@dataclass(frozen=True)
class Vocabulary:
    """One userland's spellings, and what each of them is expected to answer.

    Every field but :attr:`output_cases` and :attr:`output_arm` is a plain
    ``str``, ``int``, ``float`` or ``None`` on purpose; those two are a list
    of frozen records and an enum member.
    A callable field would let a userland supply its own checker, and the
    contract would then be measuring whatever that userland chose to be
    measured on -- the one failure mode this whole layer is built against.
    ``tests/unit/test_conformance_bed.py`` pins the field types for that
    reason.
    """

    succeeding_command: str
    """A command that exits 0. Its output is not asserted on."""

    failing_command: str
    """A command that exits with :attr:`failing_code`, and no other code."""

    failing_code: int
    """The exact code :attr:`failing_command` exits with.

    PINNED EXACTLY, never "any non-zero". ``retcode == -1`` is otto's reserved
    "the command never ran" sentinel -- ``otto.result.CommandResult.exit_code``
    maps it to ssh's 255 -- and Zephyr's signed-errno convention makes ``-1``
    a genuinely reachable value (``-EPERM``), so a command that returned it
    would be reported as a connection failure and be indistinguishable from
    one. NOT MEASURED: whether any bed guest can actually be driven to
    ``-EPERM``. The expectation is pinned rather than the collision asserted.
    ``tests/unit/test_conformance_bed.py`` refuses ``-1`` and ``0`` in every
    vocabulary.
    """

    sequence_failing_command: str
    """The command the SEQUENCE contract fails on. Never :attr:`failing_command`.

    Two different commands so a cross-wired constant cannot make one contract
    pass on the other's evidence -- see :attr:`sequence_failing_code` for the
    half of that discriminator a Zephyr shell cannot supply.
    """

    sequence_failing_code: int
    """The exact code :attr:`sequence_failing_command` exits with.

    ON A POSIX USERLAND THIS DIFFERS FROM :attr:`failing_code`; ON A ZEPHYR
    SHELL IT DOES NOT, AND THAT IS A MEASURED LOSS RATHER THAN AN OVERSIGHT.
    A Zephyr shell has exactly one failure code that is stable across the LTS
    releases in this lab: ``-8`` from an unknown command. The obvious second
    one is not stable -- measured on three guests, ``kernel uptime extra arg``
    answers ``-22`` (``-EINVAL``, "wrong parameter count") on 3.7 and 4.4 and
    ``0`` on 2.7, which ignores the extra words. Using it would have made the
    contract's result depend on the firmware version, which is precisely the
    "conflate a vocabulary difference with a parser bug" trap
    ``TestMultilineOutputClean``'s docstring warns about.

    So on Zephyr the two codes are equal and only the COMMAND NAMES differ.
    What survives is ``Results.first_failure.command``, which still names
    which of the two commands failed; what is lost is the ability of the
    aggregate ``exit_code`` assertion to tell one contract's constant from the
    other's. Said at the assertion in
    ``tests/conformance/test_exec_contract.py`` rather than hidden here.
    """

    multiline_command: str
    """A command whose output is more than one line, and which exits 0."""

    output_cases: "list[OutputCase]"
    """The commands whose exact ``output`` and return code the output contract checks.

    Never empty; ``tests/unit/test_conformance_bed.py`` refuses an empty list.
    On a POSIX shell it is :data:`otto.testing.EXACT_OUTPUT_CASES` itself, the
    one table every route is judged on: programs whose bytes the tester
    chose, so exact equality also catches truncation, reordering,
    interleaving and a leaked prompt. A Zephyr shell has no ``printf`` and no
    ``echo``, so nothing there writes chosen bytes; its list is the stock
    commands whose output the FIRMWARE fixes, as recorded in
    ``tests/unit/host/shell_transcripts/`` -- see :data:`ZEPHYR_SHELLS`. The
    same rule, weaker evidence.

    The one field that is not a scalar, and still data: an
    :class:`~otto.testing.OutputCase` is a frozen record of a command, the
    bytes it writes and its exit status, with no behaviour of its own.
    """

    output_arm: OutputArm
    """Which evidence :attr:`output_cases` are; the output contract's observable names it."""

    single_line_command: str
    """A command whose output is a single line, and which exits 0.

    Used twice, and the sharing is deliberate rather than an economy: the exec
    contract runs it as the entry AFTER a failing one (to prove commands after
    a failure still run) and the timeout contract runs it after a timeout (to
    prove the session survived). Both ask the same thing -- issue a command,
    get its output back -- so one spelling serves both.
    """

    single_line_expected: str | None
    """:attr:`single_line_command`'s exact output, or ``None`` where it cannot be chosen."""

    single_line_pattern: str | None
    """A regex :attr:`single_line_command`'s output must match, or ``None``.

    THE STRENGTH RECOVERED WHERE THE OUTPUT CANNOT BE CHOSEN. A Zephyr
    ``kernel uptime`` cannot be pinned exactly -- it is a clock -- but it does
    have a KNOWN SHAPE, and a shape assertion beats a bare "nothing leaked":
    a backend returning the empty string, or a prompt, or the previous
    command's output, fails it. Deliberately "an integer somewhere in the
    output" rather than "digits only": MEASURED on 2.7, 3.7 and 4.4, the
    output is ``Uptime: 42441320 ms``, not a bare integer, and
    ``tests/integration/host/test_embedded_host_integration.py``'s
    ``test_kernel_uptime_yields_integer_microseconds`` already makes the same
    allowance for the same reason.
    """

    long_running_command: str | None
    """A command that outlives a sub-second budget, or ``None`` where none exists.

    ``None`` DECLARES THE TIMEOUT CONTRACT INAPPLICABLE to every cell of this
    userland; see ``tests/conformance/test_timeout_contract.py``'s
    ``applicable_cell``. It is ``None`` on a Zephyr shell for a reason that is
    a property of the target rather than of this suite: the shell is
    synchronous on the shell thread, so a command that blocked for the
    budget's duration would block the shell ITSELF -- the very thing whose
    survival the contract's second half asserts. A stimulus that made the
    contract's first assertion pass would make its second unmeasurable.
    """

    sentinel_plant_command: str
    """A command whose OWN OUTPUT contains :data:`OTTO_SENTINEL_PREFIX`.

    The stimulus the framing surface's positive control needs, and it is here
    rather than in the control because it is a spelling and spellings are what
    this module holds. A command may print marker-shaped text of its own, and
    that text is output: ``tests/conformance/_framing.py``'s ``framing_leak``
    counts a marker only when it is built from an id otto minted. So the
    control requires this lookalike to come back as output, exact where
    :attr:`sentinel_plant_expected` pins it, while the same reply with a
    minted marker spliced in is refused.

    Not otto's real per-session marker, and it could not be: those are built
    from a session id unique per connection
    (``otto.host.command_frame.SessionMarkers.for_session`` ->
    ``__OTTO_<id>_BEGIN__``), and both frames parse for the escaped id, so a
    literal carrying the prefix alone is never mistaken for a frame by otto.

    THE ZEPHYR SPELLING IS AN UNKNOWN COMMAND, and that is the measurement
    that made this field possible at all: a Zephyr shell has no ``echo`` and
    no ``printf``, so nothing there can be asked to print an arbitrary
    string -- except by NAMING it, since the shell answers an unrecognised
    command by quoting it back (``<name>: command not found``). MEASURED
    2026-08-24 on all seven bed guests (2.7.6, 3.7.2 x4, 4.4.1 x2): identical
    output, retcode -8.
    """

    sentinel_plant_expected: str | None
    """The exact output of :attr:`sentinel_plant_command`, or None where it is not pinned.

    None on a Zephyr shell, whose error text for an unknown command is the
    shell's wording, not a string the tester chose.
    """

    remove_file_template: str
    """How this userland is asked to delete a file; ``{path}`` is substituted.

    The "leave the bed as found" half of the two transfer controls, which put
    a file of their own and must not leave it behind.

    ITS RESULT IS ALSO THE VERIFICATION, which is why the POSIX spelling is
    ``rm`` and NOT ``rm -f``. MEASURED on the bed 2026-08-24: ``rm -f``
    answers 0 whether or not the file was there, so an assertion on it could
    never fail -- the guards-that-cannot-fail defect, in the cleanup. Plain
    ``rm`` and Zephyr's ``fs rm`` both answer non-zero for an absent file
    (``fs rm`` gives retcode -8 and ``Failed to remove <path> (-2)``) and 0
    for one that is there, so a success means both *there was a file* and
    *there is not one now*.
    """

    regular_file_at_template: str
    """Exits 0 exactly when a REGULAR FILE is at ``{path}``; non-zero for a directory or nothing.

    The missing-directory transfer surface's host read. Its contract puts a
    file into a directory that does not exist, and the defect it is there to
    catch (scp's, #1842) leaves the file AS the directory: a regular file at
    the path where a directory was asked for. So the contract asks this, on the
    host, of the directory's path, and a 0 is the defect's signature whatever
    the transfer reported. A directory there (a backend that created it) and
    nothing there (a backend that refused) both answer non-zero, and both are
    true answers.

    POSIX spells it ``test -f``. Zephyr has no ``test``; ``fs read`` refuses
    anything that is not a file -- it stats the path first and answers
    ``-ENOEXEC`` for a directory or a missing path -- and dumps the file in hex
    when it is one, so a binary payload cannot disturb the console. NOT
    MEASURED on a Zephyr guest when it was written: the surface's positive
    control plants a real file at the path and requires this to answer 0 for
    it, so the bed's first run of that control is the measurement.
    """

    leave_mark_template: str | None
    """Leaves a durable mark at ``{path}``: a command a later one can tell ran.

    The dry-run contract's stimulus. ``None`` where no stock command makes an
    effect a later one reads back: the Zephyr shells this lab records have no
    command that creates a file (only ``fs rm`` and a failing ``fs cat`` are
    recorded), and some guests have no filesystem at all.
    """

    mark_left_template: str | None
    """Exits 0 exactly when :attr:`leave_mark_template`'s mark is at ``{path}``, 1 when it is not.

    ``None`` exactly when :attr:`leave_mark_template` is. Any other answer
    (a timeout, a transport error, another code) answers neither. The mark
    is removed with :attr:`remove_file_template`.
    """

    long_running_seconds: float | None
    """How long :attr:`long_running_command` runs. ``None`` exactly when it is.

    Not folded into the command string: the MARGIN between this and the
    contract's budget is a discriminator, not padding -- a backend that
    quietly ran the command to completion and reported success must not be
    confusable with one that timed out -- and
    ``tests/unit/test_conformance_bed.py`` pins that margin over every
    vocabulary rather than leaving it inside a literal only one of them can be
    read out of.
    """

    run_state_set_command: str | None
    """The state ``run`` sets: cwd, an exported variable and an option, each different from
    :attr:`exec_state_set_command`'s (M1).
    """

    exec_state_set_command: str | None
    """The state an exec entry sets, different from :attr:`run_state_set_command` in every
    dimension (M1).
    """

    state_read_command: str | None
    """Prints cwd, both variables, the hook mark, four options and the effective user,
    ``|``-separated (M1).
    """

    terminal_change_command: str | None
    """Changes two tty flags AWAY from the handshake baseline (``-echo icanon``), so a restore is
    observable (M3).
    """

    terminal_read_command: str | None
    """Prints the echo and canonical state, or ``unread`` when ``stty`` fails; never a default
    answer. The group redirect silences the failed open on all five shells, zsh included (M15).
    """

    terminal_baseline_answer: str | None
    """What :attr:`terminal_read_command` answers right after the handshake (M3)."""

    exit_session_command: str | None
    """A command that ends the session's shell with code 7."""

    distinct_answer_template: str
    """Prints ``{token}``; fills in per call so two answers cannot be confused. A Zephyr shell can
    only quote an unknown command back.
    """

    distinct_answer_value_template: str
    """The exact value :attr:`distinct_answer_template` answers, with the same ``{token}``.

    ``{token}`` on a POSIX shell, which prints it; ``{token}: command not
    found`` on a Zephyr shell, which quotes the unknown command back in the
    wording every release shares (the ``unknown command`` output case).
    """

    distinct_answer_code: int
    """The exit code :attr:`distinct_answer_template` answers: 0, or a Zephyr shell's ``-8``."""

    output_shapes: "tuple[str, ...]"
    """The shapes (``no output``, ``one line``, ``many lines``) :attr:`output_cases` holds.

    Stated rather than derived, so a case that left the table or a recording
    that lost its only empty answer is a failure instead of a quieter
    contract: ``tests/unit/test_conformance_bed.py`` pins it against the
    cases, and the frame contract asserts it ran exactly these. Every Zephyr
    guest lacks ``no output`` except ``zephyr27_fat``, whose ``devmem``
    answers nothing (see :data:`_ZEPHYR_SILENT_GUESTS`).
    """

    prompting_command: str | None
    """Prints :attr:`prompt_text` with no newline, reads one line, then prints that line.

    The ``expects=`` stimulus of ``exec-options``: the answer otto types is the
    command's output. ``None`` where the userland has no stock command that
    prompts and reads a line (measured 2026-11-18 on Zephyr 2.7.6, 3.7.2 and
    4.4.1: no command in ``help`` reads a line, ``tests/measurements/zephyr_privilege/``).
    """

    prompting_whoami_command: str | None
    """:attr:`prompting_command` that prints the effective user's login name, a space, then
    the line it read: the ``expects=`` and ``sudo=`` stimulus, so the answer and the
    elevation are both in the one value. One simple command (``sh -c``). ``None`` where
    :attr:`prompting_command` is."""

    prompt_text: str | None
    """What :attr:`prompting_command` prints before it reads; the pattern ``expects=`` answers."""

    trace_on_command: str | None
    """Turns on the shell's trace of each command it runs (``set -x``); ``None`` where the shell
    has no trace (Zephyr)."""

    shell_flags_command: str | None
    """Prints the shell's option letters (``$-``) on one line; ``None`` where
    :attr:`trace_on_command` is."""

    coded_answer_template: str | None
    """Prints ``{token}`` on a line, then exits ``{code}``: a call whose answer and exit code
    are both its own. ``None`` where :attr:`trace_on_command` is."""

    expects_read_twice_command: str | None
    """Prints ``aa`` on a line once, reads a line and prints ``r1:`` and it, then reads again
    for at most 3 s and prints ``r2:`` and what it read, each on a line; the ``expects=``
    stimulus answered once. ``None`` where the shell has no command that reads (Zephyr)."""

    expects_offered_twice_command: str | None
    """:attr:`expects_read_twice_command` printing ``aa`` again before its second read, so a
    pattern that matches ``aa`` is offered twice."""

    shell_prompt_pattern: str | None
    """A regular expression matching the shell's own prompt at the end of a read, for ``expect``.

    Anchored at the end of input, so an earlier prompt in the read does not
    match, and shaped as the measured prompts are, so a line of output that
    merely ends in ``$`` or ``#`` does not. Measured on the bed: ``/root # ``
    and ``~ # `` on the BusyBox guests, ``user@host:~$ `` on the unix guests
    (after ``ESC[?2004h`` on a console), and ``~$ `` or ``uart:~$ `` after
    ``ESC[1;32m`` on the Zephyr guests, which send ``ESC[m`` straight after it.

    Where the measured prompt names the account the shell runs as, the shape
    captures it in a group named ``account`` (the unix guests'); a shape with
    no such group names none (the BusyBox and Zephyr guests').
    """

    whoami_command: str | None
    """Prints the effective user's login name and nothing else. ``None`` where the userland has
    no users (Zephyr: ``whoami`` and ``id`` are ``command not found``, measured 2026-11-18,
    ``tests/measurements/zephyr_privilege/``).
    """

    ancestry_command: str | None
    """Prints the shell's process and each ancestor, one per line, as ``<effective user>
    <command>``: the walk a session made to its login, read off the device. Measured on the
    GNU guests over ssh and telnet, through ``run`` and ``exec``, on the proxied and chained
    legs (2026-12-20): each hop's shell runs as its account, the ``su`` and ``sudo`` between
    them as root, and the walk ends at a root-owned ``sshd`` or ``login``. The longest walk
    measured is the chained leg's, eleven rows to the root ``sshd``; the bound of sixteen
    leaves room for a guest whose per-connection process is ``sshd-session`` (two more
    rows). The user column is 32 wide
    (``user:32=``, taken by procps-ng 4.0.4 on all four guests), so a longer account name is
    not cut to eight. ``None`` where the userland has no users (Zephyr).
    """

    forget_sudo_command: str | None
    """Makes sudo forget the password the account running it answered, so its next elevated
    call asks again (``sudo -k``; it asks no password itself). ``None`` where the userland
    has no sudo (Zephyr)."""

    signal_kill_command: str | None
    """Dies of SIGTERM in a child, for ``run``; never kills the session's shell (M1)."""

    exec_signal_kill_command: str | None
    """The exec entries' spelling: the top process dies of the signal on every process route (M8);
    in the exec frame ``exec`` replaces only the subshell (M1).
    """

    signal_exit_code: int | None
    """The code a SIGTERM death reports (128 + 15)."""

    signal_lookalike_command: str | None
    """The control: exits with :attr:`signal_exit_code` without any signal."""

    stdin_eof_command: str | None
    """Reads its stdin to EOF, then prints a marker."""

    pid_long_running_template: str | None
    """Writes its witness (DEF-WIT) to ``{path}`` and execs a sleeper, so the witnessed process is
    the sleeper; it outlives any budget the timeout contract sets."""

    exec_pid_long_running_template: str | None
    """The exec entries' spelling of :attr:`pid_long_running_template`: ``exec`` makes the
    witnessed process the exec's own top process on every route (as
    :attr:`exec_signal_kill_command` does), so the stop's wait for that process is a wait
    for the witnessed one. Measured 2026-11-14: a local exec's ``/bin/sh -c`` (dash) does
    not exec its last command, so without it the witnessed sleeper is a group member
    that can still read as running, TERM pending, when the leader's reap returns."""

    witness_running_template: str | None
    """Writes its witness to ``{path}`` and is left sleeping in the background, output closed."""

    witness_finished_template: str | None
    """Writes its witness to ``{path}`` and exits before the call returns."""

    process_state_template: str | None
    """The one witness observer (DEF-WIT) of ``{path}``: prints one of the four answers in
    :mod:`tests._fixtures.witness_shell`, and never fails or exits."""

    witness_cleanup_template: str | None
    """The one witness cleanup of ``{path}``: ``kill -9`` only a running witness, then remove it."""

    detached_long_running_command: str | None
    """Closes output in the command's own outer shell, so EOF precedes exit (M8); exec entries
    only.
    """

    session_pid_command: str | None
    """Prints the process id of the shell the command was typed into: ``$$``, which the exec
    frame's subshell does not change, so two answers differ exactly when two shells answered.
    ``None`` exactly when :attr:`exec_pid_long_running_template` is (the cancel contract reads
    it beside that template)."""

    typed_checksum_template: str | None
    """Prints the MD5 of ``{arg}`` (a shell-quoted word) as the first field of its answer: a
    checksum the shell computes over the bytes it received, so a typed command's argument is
    compared byte for byte without trusting how the output is read back. ``None`` where the
    userland has no such command (the Zephyr shell)."""

    status_read_back: str | None
    """The command the shell's frame types after each command to read its status back, whose
    answer otto cuts from the value (``retval`` in :class:`~otto.host.command_frame.ZephyrFrame`),
    or ``None`` where the frame reads none: a POSIX frame carries the status on its END marker,
    and the Zephyr 2.7 frame has each command report its own. Read off the frame the guest was
    recorded with (:func:`frame_read_back`), never written here, so only a cell whose frame
    emits the read-back has its value checked for a leaked one."""

    file_checksum_template: str
    """Reads the file at ``{path}`` (already quoted) in the form :attr:`file_checksum_reading`
    names. Fails for an absent file: ``md5sum`` exits non-zero and ``fs read`` refuses a
    missing path."""

    file_checksum_reading: str
    """How :attr:`file_checksum_template`'s answer is read: ``md5sum`` (the first field is the
    sum) or ``zephyr-hexdump`` (the bytes as ``fs read`` dumps them)."""

    place_file_template: str
    """Writes ``{octal}`` (each byte as a backslash and three octal digits) or ``{hex}`` (each
    byte as two hex digits, space-separated) to ``{path}`` (already quoted), creating the file."""

    overwrite_first_byte_template: str
    """Overwrites the first byte of the file at ``{path}`` (already quoted) with ``{octal}`` or
    ``{hex}`` and leaves the rest of the file as it was."""

    make_dir_template: str
    """Creates the directory at ``{path}`` (already quoted)."""

    path_quoting: str
    """How a path is quoted into a command: ``single`` (shell single quotes) or ``double``
    (double quotes, which a Zephyr shell reads as one word holding a space)."""

    login_home_command: str | None
    """Prints the login's home directory and nothing else; ``None`` where the userland has no
    home (Zephyr)."""

    absent_answer_pattern: str
    """A regex searched in the output of a failed :attr:`regular_file_at_template` command
    when nothing is at the path. A failure with any other output is not read as absence."""

    absent_exit_status: int | None
    """The exit status a failed :attr:`regular_file_at_template` or :attr:`dir_at_template`
    command answers when nothing is at the path; ``None`` where the answer's text alone
    decides (Zephyr)."""

    not_a_file_answer_pattern: str | None
    """A regex searched in the output of a failed :attr:`regular_file_at_template` command
    when something that is not a regular file is at the path (a Zephyr ``fs read`` of a
    directory; 2.7 spells it ``Note a file``); ``None`` where the absent answer covers it."""

    anything_at_template: str | None
    """Succeeds when anything at all is at ``{path}``, a file or a directory, and fails as
    :attr:`regular_file_at_template` does when nothing is; ``None`` where the userland has
    no such command (Zephyr)."""

    place_empty_file_template: str | None
    """Creates an empty file at ``{path}`` (already quoted); ``None`` where it is not needed
    (Zephyr)."""

    remove_dir_template: str
    """Removes the empty directory at ``{path}`` (already quoted); fails for a directory that
    is not empty or not there."""

    dir_at_template: str | None
    """Exits 0 exactly when a directory is at ``{path}`` (already quoted); ``None`` where the
    userland has no such command (Zephyr), which reads :attr:`dir_listing_template` instead."""

    dir_listing_template: str | None
    """Lists the directory at ``{path}`` (already quoted), one entry per line, the entry's name
    last on its line and a directory's name perhaps ending in ``/``; ``None`` where
    :attr:`dir_at_template` reads a directory (POSIX)."""


_PROMPT_TEXT = "otto-cf-answer? "
"""The prompt :attr:`Vocabulary.prompting_command` prints: a token no shell prints by itself."""


#: Bash, ash and any other POSIX shell: the vocabulary the seven contracts were
#: originally written in. Serves BOTH venues -- every hermetic cell is a GNU or
#: BusyBox userland behind a POSIX shell, and the bed's ``gnu`` and
#: ``busybox-*`` hosts are too.
#:
#: ``(exit N)`` rather than ``sh -c 'exit N'``: ``run()`` drives a PERSISTENT
#: shell session, so a bare ``exit`` would take the session down and the next
#: contract's failure would be this one's fault. The subshell is also free of
#: nested quoting, which is what a shell-dialect difference would bite first.
POSIX = Vocabulary(
    succeeding_command="(exit 0)",
    # Deliberately neither 0 nor 1 nor 255. A backend that collapses every
    # failure to "1", or that reports the ssh-style "the command never ran"
    # 255, is indistinguishable from a correct one under `false`; it is not
    # under this.
    failing_command="(exit 42)",
    failing_code=42,
    sequence_failing_command="(exit 5)",
    sequence_failing_code=5,
    multiline_command=f"printf '%s\\n%s\\n' {_FRAME_TOKEN}-1 {_FRAME_TOKEN}-2",
    output_cases=EXACT_OUTPUT_CASES,
    output_arm=OutputArm.SHIPPED_TABLE,
    single_line_command=f"printf '%s\\n' {_TAIL_TOKEN}",
    single_line_expected=_TAIL_TOKEN,
    # Exact equality already subsumes any shape assertion here.
    single_line_pattern=None,
    sentinel_plant_command=f"printf '%s\\n' {OTTO_SENTINEL_PREFIX}conformance_control__",
    sentinel_plant_expected=f"{OTTO_SENTINEL_PREFIX}conformance_control__",
    remove_file_template="rm {path}",
    regular_file_at_template="test -f {path}",
    leave_mark_template="touch {path}",
    mark_left_template="test -e {path}",
    long_running_command=f"sleep {_UNIX_LONG_RUNNING_S}",
    long_running_seconds=float(_UNIX_LONG_RUNNING_S),
    run_state_set_command="cd /dev && export OTTO_CF_RUN=run && set -f",
    exec_state_set_command="cd / && export OTTO_CF_EXEC=exec && set -C",
    state_read_command=(
        'printf \'%s|%s|%s|%s|%s|%s\\n\' "$PWD" "${OTTO_CF_RUN-unset}" "${OTTO_CF_EXEC-unset}" '
        '"${OTTO_CF_HOOK-unset}" '
        '"$(case $- in *f*) printf f;; esac; case $- in *C*) printf C;; esac; '
        'case $- in *e*) printf e;; esac; case $- in *u*) printf u;; esac)" "$(id -un)"'
    ),
    terminal_change_command="stty echo -icanon </dev/tty",
    terminal_read_command=(
        "if s=$({ stty -a </dev/tty; } 2>/dev/null); then "
        "case $s in *-echo\\ *|*-echo) printf noecho;; *) printf echo;; esac; "
        "case $s in *-icanon*) echo ' noicanon';; *) echo ' icanon';; esac; "
        "else echo unread; fi"
    ),
    terminal_baseline_answer="noecho icanon",
    exit_session_command="exit 7",
    distinct_answer_template="printf '%s\\n' {token}",
    distinct_answer_value_template="{token}",
    distinct_answer_code=0,
    output_shapes=("no output", "one line", "many lines"),
    # One simple command (`sh -c`), so `sudo=True` elevates all of it: a
    # compound command under sudo is a separate, open difference.
    prompting_command=(
        f'sh -c \'printf "%s" "{_PROMPT_TEXT}"; IFS= read -r a; printf "%s\\n" "$a"\''
    ),
    prompting_whoami_command=(
        f'sh -c \'printf "%s" "{_PROMPT_TEXT}"; IFS= read -r a; '
        f'printf "%s %s\\n" "$(id -un)" "$a"\''
    ),
    prompt_text=_PROMPT_TEXT,
    trace_on_command="set -x",
    shell_flags_command="printf '%s\\n' \"$-\"",
    coded_answer_template="printf '%s\\n' {token}; (exit {code})",
    expects_read_twice_command=(
        "printf 'aa\\n'; read a; printf 'r1:%s\\n' \"$a\"; read -t 3 b; printf 'r2:%s\\n' \"$b\""
    ),
    expects_offered_twice_command=(
        "printf 'aa\\n'; read a; printf 'r1:%s\\n' \"$a\"; "
        "printf 'aa\\n'; read -t 3 b; printf 'r2:%s\\n' \"$b\""
    ),
    shell_prompt_pattern=(
        r"(?:\A|[\r\n])(?:\x1b\[[0-9;?]*[A-Za-z])*(?:(?P<account>[\w.-]+)@[\w.-]+:)?"
        r"[~/][^\s$#]* ?[$#] \Z"
    ),
    whoami_command="id -un",
    ancestry_command=(
        'p=$$; i=0; while [ $i -lt 16 ] && [ "$p" -gt 1 ]; do '
        "ps -o user:32=,comm= -p $p; p=$(ps -o ppid= -p $p | tr -d ' '); i=$((i+1)); done"
    ),
    forget_sudo_command="sudo -k",
    signal_kill_command="sh -c 'kill -TERM $$'",
    exec_signal_kill_command="exec sh -c 'kill -TERM $$'",
    signal_exit_code=143,
    signal_lookalike_command="sh -c 'exit 143'",
    stdin_eof_command="cat; echo otto-cf-eof",
    # The witness statements are `witness_shell`'s own (DEF-WIT), as `{path}` templates.
    pid_long_running_template=witness_shell.format_template(
        functools.partial(witness_shell.long_running_template, seconds=_UNIX_LONG_RUNNING_S)
    ),
    exec_pid_long_running_template=witness_shell.format_template(
        lambda path: (
            "exec " + witness_shell.long_running_template(path, seconds=_UNIX_LONG_RUNNING_S)
        )
    ),
    witness_running_template=witness_shell.format_template(
        witness_shell.running_in_background_template
    ),
    witness_finished_template=witness_shell.format_template(witness_shell.finished_template),
    process_state_template=witness_shell.format_template(witness_shell.process_state_template),
    witness_cleanup_template=witness_shell.format_template(witness_shell.witness_cleanup_template),
    detached_long_running_command="exec >/dev/null 2>&1; sleep 10",
    session_pid_command="echo $$",
    # `md5sum` because otto's own transfer check already relies on it on every
    # userland the bed has, BusyBox included (`checksum: md5sum`).
    typed_checksum_template="printf '%s' {arg} | md5sum",
    status_read_back=None,
    file_checksum_template="md5sum {path}",
    file_checksum_reading="md5sum",
    place_file_template="printf '{octal}' > {path}",
    overwrite_first_byte_template="printf '{octal}' | dd of={path} bs=1 conv=notrunc 2>/dev/null",
    make_dir_template="mkdir -p {path}",
    path_quoting="single",
    login_home_command="cd && pwd",
    absent_answer_pattern=r"\A\s*\Z",
    absent_exit_status=1,
    not_a_file_answer_pattern=None,
    anything_at_template="test -e {path}",
    place_empty_file_template=": > {path}",
    remove_dir_template="rmdir {path}",
    dir_at_template="test -d {path}",
    dir_listing_template=None,
)

#: The Zephyr RTOS shell. Every spelling below is MEASURED on real guests
#: rather than read out of documentation, and every one of them is also
#: exercised by ``tests/integration/host/`` against the same firmware:
#:
#: - ``kernel version`` -> ``0``, ``Zephyr version X.Y.Z``. Measured on ALL
#:   SEVEN bed guests. The bare ``version`` alias was tried first and is
#:   WRONG -- measured, ``zephyr37_llext`` and ``zephyr44_llext`` answer
#:   ``version: command not found`` with retcode ``-8``, and both contract
#:   tests went red on those two cells before this line was corrected. The
#:   reason the mistake was available to make is worth keeping: ``version`` is
#:   ``tests/conftest.py``'s ``_ZEPHYR_COMMON["successful_cmd"]`` and the whole
#:   embedded integration suite runs it, which reads as broad proof -- but
#:   ``EMBEDDED_BACKENDS`` covers five guests and the two ``llext`` builds are
#:   not among them, so that suite has never asked them anything. A command
#:   being exercised across "the matrix" is only as broad as the matrix.
#: - ``definitely_not_a_zephyr_command`` -> ``-8`` (``-ENOEXEC``). Measured on
#:   2.7.6, 3.7.2 and 4.4.1; pinned across the whole embedded matrix by
#:   ``TestSignedRetcode``.
#: - ``help`` -> ``0`` and ~30 lines. Chosen over ``kernel threads`` for the
#:   reason ``TestMultilineOutputClean``'s docstring gives: the subcommand name
#:   moved between LTS releases, which would conflate a vocabulary difference
#:   with a parser bug.
#: - ``kernel uptime`` -> ``0`` and ``Uptime: <int> ms``. Measured on all
#:   three; pinned by ``TestStockBuiltins``.
#:
#: Zephyr's ``-8`` is arguably a BETTER discriminator than bash's 42: a backend
#: that collapses every failure to ``1`` fails it, and so does one that mangles
#: the sign.
#:
#: The base every guest's vocabulary is built from; only
#: :attr:`Vocabulary.output_cases` differs between guests (see
#: :data:`ZEPHYR_SHELLS`).
_ZEPHYR_BASE = Vocabulary(
    succeeding_command="kernel version",
    failing_command="definitely_not_a_zephyr_command",
    failing_code=-8,
    # A DIFFERENT unknown command, so `first_failure.command` still says which
    # of the two failed -- but the same code, because only one is stable
    # across this lab's LTS releases. See `sequence_failing_code`.
    sequence_failing_command="otto_conformance_not_a_command",
    sequence_failing_code=-8,
    multiline_command="help",
    output_cases=[],
    output_arm=OutputArm.FIRMWARE_OUTPUT,
    single_line_command="kernel uptime",
    single_line_expected=None,
    single_line_pattern=r"\d+",
    # The shell quotes an unrecognised command back at the caller, which is
    # the only way to make a Zephyr shell emit a chosen string: it has no
    # `echo` and no `printf`. Measured on all seven bed guests.
    sentinel_plant_command=f"{OTTO_SENTINEL_PREFIX}conformance_control__",
    sentinel_plant_expected=None,
    remove_file_template="fs rm {path}",
    regular_file_at_template="fs read {path}",
    leave_mark_template=None,
    mark_left_template=None,
    long_running_command=None,
    long_running_seconds=None,
    run_state_set_command=None,
    exec_state_set_command=None,
    state_read_command=None,
    terminal_change_command=None,
    terminal_read_command=None,
    terminal_baseline_answer=None,
    exit_session_command=None,
    distinct_answer_template="{token}",
    distinct_answer_value_template="{token}: command not found",
    distinct_answer_code=-8,
    # Set per guest by `_zephyr_shell`, from `_ZEPHYR_SILENT_GUESTS`.
    output_shapes=("one line", "many lines"),
    prompting_command=None,
    prompting_whoami_command=None,
    prompt_text=None,
    trace_on_command=None,
    shell_flags_command=None,
    coded_answer_template=None,
    expects_read_twice_command=None,
    expects_offered_twice_command=None,
    shell_prompt_pattern=r"\x1b\[1;32m(?:uart:)?~\$ (?:\x1b\[m)?\Z",
    whoami_command=None,
    ancestry_command=None,
    forget_sudo_command=None,
    signal_kill_command=None,
    exec_signal_kill_command=None,
    signal_exit_code=None,
    signal_lookalike_command=None,
    stdin_eof_command=None,
    pid_long_running_template=None,
    exec_pid_long_running_template=None,
    witness_running_template=None,
    witness_finished_template=None,
    process_state_template=None,
    witness_cleanup_template=None,
    detached_long_running_command=None,
    session_pid_command=None,
    # No firmware command reads its argument back as data: an unknown command is
    # quoted back by the line editor, which also takes a TAB as completion.
    typed_checksum_template=None,
    # Set per guest by `_zephyr_shell`, from the frame its recording was made with.
    status_read_back=None,
    file_checksum_template="fs read {path}",
    file_checksum_reading="zephyr-hexdump",
    place_file_template="fs write {path} -o 0 {hex}",
    overwrite_first_byte_template="fs write {path} -o 0 {hex}",
    make_dir_template="fs mkdir {path}",
    path_quoting="double",
    login_home_command=None,
    absent_answer_pattern=r"\(err: -2\)",
    absent_exit_status=None,
    not_a_file_answer_pattern=r"\bNote? a file\b",
    anything_at_template=None,
    place_empty_file_template=None,
    remove_dir_template="fs rm {path}",
    dir_at_template=None,
    dir_listing_template="fs ls {path}",
)


#: The Zephyr version string ``kernel version`` prints, per release (the
#: userland :func:`tests._fixtures.profiles.axes_for` resolves). Recorded in
#: ``tests/unit/host/shell_transcripts/`` on every bed guest of that release;
#: ``tests/unit/test_conformance_bed.py`` checks each row against them.
_ZEPHYR_KERNEL_VERSIONS: "dict[str, str]" = {
    "zephyr-2.7": "2.7.6",
    "zephyr-3.7": "3.7.2",
    "zephyr-4.4": "4.4.1",
}


def _zephyr_release_cases(version: str) -> "list[OutputCase]":
    """The stock commands whose output every guest of a Zephyr *version* shares.

    ``kernel version`` names the release; an unknown command is answered by
    the shell itself, identically on every release (its error colour is the
    shell's addition, not output).
    """
    return [
        OutputCase(
            id="kernel version",
            command="kernel version",
            writes=f"Zephyr version {version}\n".encode(),
        ),
        OutputCase(
            id="unknown command",
            command="otto_not_a_command",
            writes=b"otto_not_a_command: command not found\n",
            retcode=-8,
        ),
    ]


def _zephyr_recorded_case(recording: "dict[str, Any]", entry: "dict[str, Any]") -> OutputCase:
    r"""*entry*'s command as *recording*'s guest sent it, by the recordings' README rule.

    Cut from the recording's RAW bytes by
    :func:`tests._fixtures.shell_transcripts.zephyr_recorded_output`: the
    frame's lines, the shell's message-level colouring and the shell's ``\r``
    of each ``\r\n`` removed, everything the command wrote kept -- blank
    lines, leading spaces and the help formatter's cursor moves (``\x1b[17C``)
    included. Never by otto's own frame, which would make the contract agree
    with otto by construction.
    """
    text = zephyr_recorded_output(recording, entry).text
    return OutputCase(
        id=entry["cmd"], command=entry["cmd"], writes=text.encode(), retcode=entry["retcode"]
    )


def _zephyr_recorded_cases(recording: "dict[str, Any]") -> "list[OutputCase]":
    """``help``, then each message-level command *recording*'s guest was asked, as it sent them."""
    entries = {one["cmd"]: one for one in recording["commands"]}
    wanted = ["help", *ZEPHYR_EXTRA_COMMANDS]
    return [_zephyr_recorded_case(recording, entries[cmd]) for cmd in wanted if cmd in entries]


@functools.cache
def _zephyr_recordings() -> "dict[str, dict[str, Any]]":
    """Every recorded Zephyr guest's recording, by element."""
    return {
        recording["element"]: recording
        for recording in recordings().values()
        if recording["release"].startswith("zephyr-")
    }


#: The Zephyr guests one of whose recorded commands answers nothing: on
#: ``zephyr27_fat`` (2.7) ``devmem`` prints nothing, where 3.7 and 4.4 print an
#: error and its help. Every other guest's output cases have no empty value.
_ZEPHYR_SILENT_GUESTS = frozenset({"zephyr27_fat"})


def _zephyr_shell(recording: "dict[str, Any]") -> Vocabulary:
    """The vocabulary of the guest *recording* was made on."""
    cases = _zephyr_release_cases(_ZEPHYR_KERNEL_VERSIONS[recording["release"]])
    silent = recording["element"] in _ZEPHYR_SILENT_GUESTS
    return replace(
        _ZEPHYR_BASE,
        status_read_back=frame_read_back(recording["frame"]),
        output_cases=[*cases, *_zephyr_recorded_cases(recording)],
        output_shapes=("no output", "one line", "many lines")
        if silent
        else ("one line", "many lines"),
    )


@functools.cache
def _zephyr_shell_of(element: str) -> Vocabulary:
    return _zephyr_shell(_zephyr_recordings()[element])


class _RecordedShells(Mapping[str, Vocabulary]):
    """:data:`ZEPHYR_SHELLS`: each recorded guest's vocabulary, cut on first use.

    LAZY so importing this module cuts no recording: the bed's topology
    (``tests/conformance/_bed.py``'s ``bed_topology``) imports it, and
    ``make shell-transcripts`` must open a guest whose recording does not
    exist yet, or is being replaced.
    """

    def __getitem__(self, element: str) -> Vocabulary:
        return _zephyr_shell_of(element)

    def __iter__(self) -> "Iterator[str]":
        return iter(_zephyr_recordings())

    def __len__(self) -> int:
        return len(_zephyr_recordings())


#: The Zephyr RTOS shell's vocabulary, per bed GUEST (element): :data:`_ZEPHYR_BASE`
#: with that guest's :attr:`Vocabulary.output_cases`.
#:
#: PER ELEMENT, NOT PER RELEASE, because of ``help``. ``kernel version`` and
#: the unknown-command answer are the same on every guest of a release, and
#: are written per release; ``help`` is not -- its command list and the
#: column its formatter's cursor moves jump to depend on which shell modules
#: the build enabled, so ``zephyr37_fat`` and ``zephyr37_nofs`` (both 3.7.2)
#: answer differently. ``help`` is the one stock command that is multi-line,
#: has blank lines, leading spaces and in-output escapes, and whose bytes the
#: firmware fixes, so it is the case that makes this arm evidence about more
#: than one line. Its expected bytes are read from that guest's recording.
#:
#: Two stock commands stay out. ``kernel uptime`` is a clock. ``device list``
#: prints each device's runtime state (``- eth0 (READY)``), which a device
#: whose initialisation failed answers differently on the same firmware, so
#: its bytes are fixed by the guest's state rather than by the build.
#:
#: Derived from the recordings, so a Zephyr guest with no recording has no
#: vocabulary and :func:`vocabulary_for` raises for it.
ZEPHYR_SHELLS: "Mapping[str, Vocabulary]" = _RecordedShells()


BUSYBOX = replace(
    POSIX,
    shell_prompt_pattern=r"(?:\A|[\r\n])(?:\x1b\[[0-9;?]*[A-Za-z])*[~/][^\s$#]* ?[$#] \Z",
)
"""The BusyBox guests' vocabulary: POSIX's, with their measured prompt (``/root # ``,
``~ # ``), which names no account and so has no ``account`` group."""


def prompt_pattern(words: Vocabulary, fallback: "str | None" = None) -> "re.Pattern[str]":
    """THE ONE COMPILER of a vocabulary's measured prompt (:attr:`Vocabulary.shell_prompt_pattern`),
    or of *fallback* where it measured none; an assertion failure where the vocabulary
    measured none and no fallback is given."""
    pattern = words.shell_prompt_pattern if words.shell_prompt_pattern is not None else fallback
    assert pattern is not None, "the vocabulary measured no shell prompt"
    return re.compile(pattern)


def vocabulary_for(*, userland: str, element: str) -> Vocabulary:
    """The vocabulary *element*, a host of *userland*, is asked the contracts in.

    Split on the USERLAND string
    :func:`tests._fixtures.profiles.axes_for` resolved, for the same three
    measured reasons ``tests/conformance/_bed.py``'s ``_kind_for_userland``
    gives: the element NAME is a naming convention rather than a fact about
    the host, the LAB is wrong (``test4`` is in the ``embedded`` lab and is a
    plain GNU VM), and ``os_type`` is wrong (four BusyBox guests declare
    ``os_type: "unix"`` with ``command_frame: "ash"``; only bb1350 selects the
    ``busybox`` profile). *element* only picks WHICH Zephyr guest's recorded
    output the output contract compares (:data:`ZEPHYR_SHELLS`); it never
    decides the dialect.

    An unrecognised userland RAISES rather than falling back to POSIX. A
    default would be the failure this module is shaped to avoid: a new
    userland layer would be asked bash's questions, its cells would go red for
    a reason that looks like a product bug, or -- worse, if its shell happened
    to accept them -- would go green having measured the wrong dialect. A
    Zephyr guest with no recording, or recorded running another release,
    raises for the same reason: its output contract would have nothing true
    to compare.
    """
    if userland in _ZEPHYR_KERNEL_VERSIONS:
        recording = _zephyr_recordings().get(element)
        if recording is None or recording["release"] != userland:
            raise ValueError(
                f"no conformance vocabulary for {element!r} on userland {userland!r} -- "
                f"tests/unit/host/shell_transcripts/ holds no recording of that guest on "
                f"that release (`make shell-transcripts`)"
            )
        return ZEPHYR_SHELLS[element]
    if userland.startswith("busybox-"):
        return BUSYBOX
    if userland == "gnu":
        return POSIX
    raise ValueError(
        f"no conformance vocabulary for userland {userland!r} -- "
        f"tests/conformance/_vocabulary.py must name the spellings its shell answers to"
    )


def quoted(words: Vocabulary, path: PurePath) -> str:
    """*path* quoted for *words*' userland, as one word.

    A plain path is typed as it is in both quotings; ``"double"`` wraps a
    path only when it holds a space.
    """
    text = str(path)
    if words.path_quoting == "single":
        return shlex.quote(text)
    if words.path_quoting == "double":
        if '"' in text:
            raise ValueError(f"a double-quoted path cannot hold a double quote: {text!r}")
        return f'"{text}"' if " " in text else text
    raise ValueError(f"unknown path quoting {words.path_quoting!r}")
