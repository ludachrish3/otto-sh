"""The support matrix's two axes, DERIVED FROM THE TREE rather than tabulated.

``schemas/support_matrix.json`` is a ``{surface} x {profile}`` grid (spec
2026-08-22 §5). Both axes are answers this repository already holds, so this module
reads them rather than restating them:

``profiles``
    ``axes_for(element).userland`` over every element the bed labs declare.
    Nine today. A hand-written list of nine strings would be a second copy of
    :func:`tests._fixtures.profiles._userland`'s rule, and the copy that goes
    stale is the one nothing runs -- a typo'd profile name is a matrix column
    no observation can ever match, which reads as "never measured" rather than
    as a bug.

``surfaces``
    The conformance CONTRACTS -- the test functions under
    ``tests/conformance/`` that take the ``resolved_cell`` fixture AND are not
    positive controls. Twenty-two today.
    ``test_bed_opener_witness.py``'s two tests name their own cell instead and
    so are not contracts; that is the same distinction
    ``tests/conformance/conftest.py``'s ``_cell_under_test`` makes when it
    answers ``None`` for a callspec without a ``resolved_cell`` param. The
    POSITIVE CONTROLS are the other exclusion and the subtler one: they take
    ``resolved_cell`` too, because a control has to run on the cell it vouches
    for, so only the ``@pytest.mark.positive_control`` marker separates them
    (``tests/conformance/_controls.py``). Twenty-two of those today as well, one
    per surface.

**THE SURFACE TABLE IS KEYED BY NODEID AND IS CHECKED BOTH WAYS.**
:data:`SURFACES` maps each contract's nodeid to the matrix row's id and title.
That mapping cannot be derived -- a slug and a human title are labels, not
facts -- so it is written down. What is *not* left to trust is its agreement
with the tree: :func:`discover_contracts` walks the tree and
``tests/unit/test_support_matrix.py`` asserts the two sets are EQUAL. A
contract added, renamed or deleted therefore fails loudly instead of silently
losing or gaining a row. The failure mode this avoids is the one
``tests/conformance/_vocabulary.py`` records for its own table: *a missing
entry looks like a passing cell*.

**DISCOVERY READS SIGNATURES, and that is a real limit.** RE-MEASURED
(2026-09-11, this module's own walk over the tree): twenty test functions
are defined under ``tests/conformance/``, eighteen of which name
``resolved_cell`` as a parameter -- nine contracts and nine positive
controls -- and NONE of the four contract modules contains the string
``usefixtures``. A contract that requested the
cell through ``@pytest.mark.usefixtures`` instead would be invisible here, so
``tests/unit/test_support_matrix.py`` refuses that spelling outright rather
than leaving the blind spot open.

REGENERATING THE ARTIFACT'S AXES, when a contract or a lab element lands::

    PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -c "
    from tests._fixtures.support_matrix import rewrite_matrix_axes
    print(rewrite_matrix_axes())"

That rewrite adds and removes CELLS; it never touches a verdict an existing
cell carries (spec §5: only collation writes ``measured-*``, and a run that
did not draw a cell says nothing about it).
"""

import ast
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from tests._fixtures.conformance_child import conformance_child_env
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.profiles import axes_for, axis_space
from tests.conformance._bed import BED_LABS, bed_space
from tests.conformance._controls import (
    control_surface_of,
    positive_control_for,
    walk_test_functions,
)
from tests.conformance._entry import space_for
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conformance._venue import BED

SCHEMA_PATH = CHECKOUT_ROOT / "schemas" / "support-matrix.schema.json"
"""The contract ``schemas/support_matrix.json`` validates against."""

MATRIX_PATH = CHECKOUT_ROOT / "schemas" / "support_matrix.json"
"""The committed artifact.

Under ``schemas/`` because spec §4 and §5 both name that path. That directory
is otherwise the git-ignored output of ``make schema``, so ``.gitignore``
re-includes these two files by name -- and it had to switch from ``/schemas/``
to ``/schemas/*`` to do it, because git never descends into an excluded
DIRECTORY and a re-include under one is inert (measured, in a throwaway git repository,
both spellings).
"""

CONFORMANCE_ROOT = CHECKOUT_ROOT / "tests" / "conformance"

FORMAT = 2
"""The artifact's document version, spelled the way ``monitor-export`` spells
its own: required, no default, so an unversioned file fails loud rather than
validating as an empty modern one.

Format 2 gave every ``observed_cells`` entry its own ``observable``, and an
``entry`` for a command contract's cell (``tests/conformance/_entry.py``)."""

#: The fixture a test takes to declare itself a CONTRACT over a resolved cell.
CELL_FIXTURE = "resolved_cell"


MAIN = "main"
"""The venue's own cells, which every row is asked on."""

CONTAINERS = "containers"
"""The container cells of the bed (``tests/conformance/_container_cells.py``)."""

FTP_JAIL = "ftp-jail"
"""The bed's chrooted ftp cell (``tests/conformance/_ftp_jail_cell.py``)."""


@dataclass(frozen=True)
class Domain:
    """The cells, entries, legs, terminals and logins a row is asked on at all.

    Collection takes them from the contract's markers and its module's flags, which
    stay the source; ``tests/unit/test_conformance_route.py`` holds each row to them.
    What is owed is listed from here, so a marker lost from a module is seen as
    evidence that was not collected.
    """

    spaces: "tuple[str, ...]" = (MAIN,)
    """The groups of cells: :data:`MAIN`, and each extra group the row also asks."""

    entries: "tuple[str, ...]" = ()
    """The entries each cell is asked through; empty for a row whose item takes the cell
    whole and picks its own calls."""

    legs: "tuple[str, ...]" = ()
    """The further logins each entry is asked through."""

    terminals: "tuple[str, ...]" = ()
    """The ``terminal`` values asked, each an item, in the words of the contract's mark; empty
    for a row that names none."""

    landings: "tuple[str, ...]" = ()
    """How the items land, each an item, in the words of the contract's mark; empty for a row
    that names none."""

    logins: "tuple[str, ...]" = ()
    """The accounts the calls name, each an item, in the words of the contract's mark; empty for
    a row whose items name none, or name them inside one item as an argument of the call."""


@dataclass(frozen=True)
class Surface:
    """One conformance contract, as a matrix row."""

    id: str
    title: str
    contract: str
    """The contract's pytest nodeid, without its ``[cell]`` parametrization."""

    observes: "frozenset[str]"
    """The axes of a route (``otto.testing.route.AXES``) the row's result can differ by. Two
    routes alike on all of them need one answer, so a measurement over either is
    evidence for both. An axis is left out only where nothing the contract asserts can
    see it: a command's answer does not depend on how files move."""

    domain: Domain
    """What the row is asked on at all."""


_BASE = frozenset(
    {
        "specimen",
        "profile",
        "host_class",
        "connection",
        "path",
        "command_frame",
        "landing",
        "login",
    }
)

COMMAND = _BASE
"""What a row about a command observes when one item goes through several entries itself."""

COMMAND_BY_ENTRY = _BASE | {"entry"}
"""What a row about a command observes when each item goes through one entry."""

COMMAND_BY_TERMINAL = COMMAND_BY_ENTRY | {"terminal"}
"""What it observes when each item also asks for one ``terminal`` value."""

TRANSFER = _BASE | {"transfer"}
"""What a row about moving a file observes: its result can differ by backend."""


#: nodeid -> (row id, human title). Order is the rendered row order, and it is
#: a real declaration rather than a sort: the four exec contracts (exact
#: output beside framing) and the signal exit, then the five transfer ones,
#: then timeout -- the order the contract modules and the spec's §4 list both
#: use.
SURFACES: "tuple[Surface, ...]" = (
    Surface(
        id="exec-exit-code",
        title="exec: reports the documented exit code",
        contract=(
            "tests/conformance/test_exec_contract.py::test_exec_reports_the_documented_exit_code"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("run", "exec")),
    ),
    Surface(
        id="exec-framing",
        title="exec: frames output without prompt noise",
        contract=(
            "tests/conformance/test_exec_contract.py::test_exec_frames_output_without_prompt_noise"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("run", "exec")),
    ),
    Surface(
        id="exec-output-exact",
        title="exec: a command's value is its exact output",
        contract=(
            "tests/conformance/test_output_contract.py::test_a_commands_value_is_its_exact_output"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("run", "exec")),
    ),
    Surface(
        id="frame-output",
        title="frame: output of every shape keeps otto's command frame hidden",
        contract=(
            "tests/conformance/test_frame_contract.py"
            "::test_output_of_every_shape_keeps_the_frame_hidden"
        ),
        observes=COMMAND_BY_TERMINAL,
        domain=Domain(
            spaces=(MAIN, CONTAINERS),
            entries=("run", "exec"),
            legs=("proxied",),
            terminals=("unset", "another", "refused"),
        ),
    ),
    Surface(
        id="frame-session",
        title="frame: a named session keeps otto's command frame hidden",
        contract=(
            "tests/conformance/test_frame_session_contract.py"
            "::test_a_named_session_keeps_the_frame_hidden"
        ),
        observes=COMMAND_BY_TERMINAL,
        domain=Domain(
            spaces=(MAIN, CONTAINERS),
            entries=("session",),
            legs=("proxied",),
            terminals=("unset", "refused"),
        ),
    ),
    Surface(
        id="frame-identity",
        title="frame: each way of reaching a user keeps otto's command frame hidden",
        contract=(
            "tests/conformance/test_frame_identity_contract.py"
            "::test_each_way_in_keeps_the_frame_hidden"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("run", "exec", "session"), legs=("proxied",)),
    ),
    Surface(
        id="frame-app-shell",
        title="frame: an application shell keeps otto's command frame hidden",
        contract=(
            "tests/conformance/test_frame_app_shell_contract.py"
            "::test_an_application_shell_keeps_the_frame_hidden"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("app_shell",), legs=("proxied",), logins=("unnamed", "proxy")),
    ),
    Surface(
        id="frame-app-shell-borrowed",
        title="frame: an application shell on a borrowed session keeps otto's frame hidden",
        contract=(
            "tests/conformance/test_frame_app_shell_contract.py"
            "::test_an_application_shell_on_a_borrowed_session_keeps_the_frame_hidden"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("app_shell",)),
    ),
    Surface(
        id="login-frame",
        title="login: none of otto's command frame on the terminal or in session.log",
        contract="tests/conformance/test_frame_login_contract.py::test_a_login_shows_no_frame",
        observes=COMMAND_BY_ENTRY,
        domain=Domain(spaces=(MAIN, CONTAINERS), entries=("login",), logins=("unnamed", "proxy")),
    ),
    Surface(
        id="exec-failure-in-sequence",
        title="exec: a failing command is not reported as success",
        contract=(
            "tests/conformance/test_exec_contract.py"
            "::test_a_failing_command_is_not_reported_as_success"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("run",)),
    ),
    Surface(
        id="exec-signal-exit",
        title="exec: a command killed by a signal reports 128+N",
        contract=(
            "tests/conformance/test_signal_contract.py"
            "::test_a_command_killed_by_a_signal_reports_128_plus_n"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("run", "exec")),
    ),
    Surface(
        id="exec-isolated",
        title="exec: what one exec changes reaches no later exec, and no run reaches it",
        contract=(
            "tests/conformance/test_state_contract.py"
            "::test_an_exec_starts_from_its_own_state_and_leaves_none"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("exec",)),
    ),
    Surface(
        id="run-after-exec",
        title="run: what an exec changes reaches no later run",
        contract=(
            "tests/conformance/test_state_contract.py::test_what_an_exec_does_reaches_no_later_run"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("run",), landings=("own", "hooked")),
    ),
    Surface(
        id="run-keeps-state",
        title="run: what one run does to its session, the next run sees",
        contract=(
            "tests/conformance/test_state_contract.py"
            "::test_what_one_run_does_to_its_session_the_next_run_sees"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("run",)),
    ),
    Surface(
        id="exec-stdin",
        title="exec: a command reads end of file on stdin, also after otto answers a password",
        contract=(
            "tests/conformance/test_stdin_contract.py"
            "::test_an_exec_without_expects_reads_end_of_file"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("exec",)),
    ),
    Surface(
        id="exec-concurrent",
        title="exec: concurrent execs each return their own result",
        contract=(
            "tests/conformance/test_concurrency_contract.py"
            "::test_concurrent_execs_each_return_their_own_result"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("exec",)),
    ),
    Surface(
        id="exec-cancel",
        title="exec: a cancelled exec's command is stopped and the host stays usable",
        contract=(
            "tests/conformance/test_cancel_contract.py"
            "::test_cancelling_an_exec_stops_its_command_and_leaves_the_host_usable"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("exec",)),
    ),
    Surface(
        id="exec-log",
        title="exec: the host log receives the lines of a command's value",
        contract="tests/conformance/test_log_contract.py::test_the_log_receives_the_lines_of_value",
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("run", "exec")),
    ),
    Surface(
        id="exec-dry-run",
        title="exec: a dry run reaches no device and returns one result shape",
        contract=(
            "tests/conformance/test_dry_run_contract.py"
            "::test_a_dry_run_reaches_no_device_and_returns_one_shape"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("run", "exec")),
    ),
    Surface(
        id="exec-options",
        title="exec: an option has the same effect everywhere, or is refused by name",
        contract=(
            "tests/conformance/test_options_contract.py"
            "::test_an_option_has_the_same_effect_everywhere_or_is_refused_by_name"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("run", "exec")),
    ),
    Surface(
        id="identity-command",
        title="identity: a command runs as the user it names, and only as them",
        contract=(
            "tests/conformance/test_identity_command_contract.py"
            "::test_a_command_runs_as_the_user_it_names"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("run", "exec", "session"), legs=("proxied", "chained")),
    ),
    Surface(
        id="identity-command-root-refused",
        title="identity: root with no declared password is refused, and the next call answers",
        contract=(
            "tests/conformance/test_identity_root_refused_contract.py"
            "::test_root_by_name_is_refused_and_the_next_call_answers"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("run", "exec"), legs=("proxied", "chained")),
    ),
    Surface(
        id="identity-login",
        title="identity: a login lands as the user it names, and only as them",
        contract=(
            "tests/conformance/test_identity_login_contract.py"
            "::test_a_login_lands_as_the_user_it_names"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(
            entries=("login",),
            logins=("unnamed", "own-login", "proxy", "server-refused", "root"),
        ),
    ),
    Surface(
        id="identity-login-library",
        title=(
            "identity: a login from Python is the proxied login, or opens where there are no users"
        ),
        contract=(
            "tests/conformance/test_identity_login_library_contract.py"
            "::test_a_library_login_lands_as_the_user_it_is_for"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(
            entries=("login",), legs=("proxied", "chained"), logins=("unnamed", "server-refused")
        ),
    ),
    Surface(
        id="identity-login-library-as-user",
        title="identity: a login from Python inside `as_user()` is the block's user",
        contract=(
            "tests/conformance/test_identity_login_as_user_contract.py"
            "::test_a_library_login_inside_as_user_is_the_blocks_user"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("login",)),
    ),
    Surface(
        id="identity-transfer",
        title="identity: a put or get as a user has their access, and only theirs",
        contract=(
            "tests/conformance/test_identity_transfer_contract.py"
            "::test_a_transfer_runs_as_the_user_it_names"
        ),
        observes=TRANSFER,
        domain=Domain(legs=("proxied", "chained", "own-credential")),
    ),
    Surface(
        id="identity-transfer-console-refused",
        title="identity: a one-client console refuses a transfer as a user it would sign in as",
        contract=(
            "tests/conformance/test_identity_transfer_console_contract.py"
            "::test_a_console_refuses_a_transfer_as_a_user_it_would_sign_in_as"
        ),
        observes=TRANSFER,
        domain=Domain(),
    ),
    Surface(
        id="typed-input",
        title="typed input: a printable command reaches the shell byte for byte",
        contract=(
            "tests/conformance/test_input_contract.py"
            "::test_a_typed_command_reaches_the_shell_byte_for_byte"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("run", "exec")),
    ),
    Surface(
        id="typed-input-bel",
        title="typed input: a command holding a control character arrives, or is refused whole",
        contract=(
            "tests/conformance/test_input_contract.py"
            "::test_a_command_holding_a_control_character_arrives_or_is_refused_whole"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("run", "exec")),
    ),
    Surface(
        id="terminal-switch",
        title=(
            "terminal switch: gives a command the mode it asked for, or refuses the value by name"
        ),
        contract=(
            "tests/conformance/test_terminal_contract.py"
            "::test_a_command_sees_the_terminal_mode_it_asked_for"
        ),
        observes=COMMAND_BY_TERMINAL,
        domain=Domain(entries=("run", "exec"), terminals=("unset", "on", "off")),
    ),
    Surface(
        id="terminal-switch-keeps-default",
        title="terminal switch: asking for a mode leaves the default session's as it was",
        contract=(
            "tests/conformance/test_terminal_contract.py::test_the_default_session_keeps_its_mode"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("run", "exec")),
    ),
    Surface(
        id="transfer-roundtrip",
        title="transfer: put/get roundtrip preserves content",
        contract=(
            "tests/conformance/test_transfer_contract.py::test_put_get_roundtrip_preserves_content"
        ),
        observes=TRANSFER,
        domain=Domain(),
    ),
    Surface(
        id="transfer-mode",
        title="transfer: put lands the documented mode on the host",
        contract=(
            "tests/conformance/test_transfer_contract.py"
            "::test_put_lands_the_documented_mode_on_the_host"
        ),
        observes=TRANSFER,
        domain=Domain(),
    ),
    Surface(
        id="put-placement",
        title="transfer: a put onto a file that exists is written in place or replaced",
        contract=(
            "tests/conformance/test_put_placement_contract.py"
            "::test_a_put_onto_a_file_that_exists_leaves_what_today_s_table_says"
        ),
        observes=TRANSFER,
        domain=Domain(),
    ),
    Surface(
        id="transfer-progress",
        title="transfer: progress events track the bytes, both directions",
        contract=(
            "tests/conformance/test_progress_contract.py"
            "::test_progress_events_track_the_bytes_in_both_directions"
        ),
        observes=TRANSFER,
        domain=Domain(),
    ),
    Surface(
        id="transfer-recursive",
        title="transfer: put -r / get -r round-trip a tree, empty directory included",
        contract=(
            "tests/conformance/test_transfer_contract.py::test_put_get_roundtrip_recursive_tree"
        ),
        observes=TRANSFER,
        domain=Domain(),
    ),
    Surface(
        id="transfer-concurrent",
        title="transfer: a batch larger than the cap lands every file, concurrent and not",
        contract=(
            "tests/conformance/test_transfer_contract.py"
            "::test_put_get_batch_lands_every_file_in_both_modes"
        ),
        observes=TRANSFER,
        domain=Domain(),
    ),
    Surface(
        id="transfer-missing-dir",
        title="transfer: put/get into a missing directory refuse or land in it, never as it",
        contract=(
            "tests/conformance/test_transfer_contract.py"
            "::test_put_and_get_into_a_missing_directory_tell_the_truth"
        ),
        observes=TRANSFER,
        domain=Domain(),
    ),
    Surface(
        id="transfer-path-checksum",
        title="transfer: each half of a transfer is checked alone, by checksum",
        contract=(
            "tests/conformance/test_path_contract.py::test_each_half_of_a_transfer_is_the_source"
        ),
        observes=TRANSFER,
        domain=Domain(spaces=(MAIN, FTP_JAIL)),
    ),
    Surface(
        id="transfer-path-space",
        title="transfer: a name with a space is one file, on put and on get",
        contract="tests/conformance/test_path_contract.py::test_a_name_with_a_space_is_one_file",
        observes=TRANSFER,
        domain=Domain(spaces=(MAIN, FTP_JAIL)),
    ),
    Surface(
        id="transfer-path-duplicate",
        title=(
            "transfer: two sources with one name do not both succeed, and the first is not replaced"
        ),
        contract=(
            "tests/conformance/test_path_contract.py"
            "::test_two_sources_with_one_name_do_not_replace_each_other"
        ),
        observes=TRANSFER,
        domain=Domain(spaces=(MAIN, FTP_JAIL)),
    ),
    Surface(
        id="transfer-path-relative",
        title="transfer: a relative remote path is taken from the login's home",
        contract=(
            "tests/conformance/test_path_home_contract.py"
            "::test_a_relative_path_is_taken_from_the_home"
        ),
        observes=TRANSFER,
        domain=Domain(),
    ),
    Surface(
        id="transfer-path-relative-user",
        title="transfer: a relative remote path is taken from the home of the user it is for",
        contract=(
            "tests/conformance/test_path_home_user_contract.py"
            "::test_a_relative_path_is_taken_from_the_named_user_s_home"
        ),
        observes=TRANSFER,
        domain=Domain(legs=("proxied", "chained", "own-credential")),
    ),
    Surface(
        id="transfer-path-relative-user-console-refused",
        title="transfer: a one-client console refuses a relative path inside a user's block",
        contract=(
            "tests/conformance/test_path_home_user_console_contract.py"
            "::test_a_console_refuses_a_relative_path_inside_a_users_block"
        ),
        observes=TRANSFER,
        domain=Domain(),
    ),
    Surface(
        id="transfer-path-tilde",
        title="transfer: `~` in a remote path is the login's home",
        contract="tests/conformance/test_path_home_contract.py::test_a_tilde_is_the_home",
        observes=TRANSFER,
        domain=Domain(),
    ),
    Surface(
        id="transfer-path-named-home",
        title="transfer: `~name` in a remote path is refused",
        contract="tests/conformance/test_path_home_contract.py::test_a_named_home_is_refused",
        observes=TRANSFER,
        domain=Domain(),
    ),
    Surface(
        id="transfer-path-semicolon",
        title="transfer: a `;` in a name is part of the name, and nothing after it runs",
        contract=(
            "tests/conformance/test_path_home_contract.py::test_a_semicolon_is_part_of_the_name"
        ),
        observes=TRANSFER,
        domain=Domain(),
    ),
    Surface(
        id="failure-long-exec",
        title="exec: a 4,000-character command gives its own result",
        contract=(
            "tests/conformance/test_failure_long_exec_contract.py"
            "::test_a_4000_character_exec_gives_its_own_result"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("exec",)),
    ),
    Surface(
        id="failure-container-stop",
        title="exec: a timed-out or cancelled command in a container is stopped",
        contract=(
            "tests/conformance/test_failure_container_stop_contract.py"
            "::test_a_stopped_container_exec_leaves_no_command_running"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(spaces=(MAIN, CONTAINERS), entries=("exec",)),
    ),
    Surface(
        id="answer-follow-up",
        title="command: a follow-up call returns only its own answer",
        contract=(
            "tests/conformance/test_answer_contract.py::test_a_follow_up_returns_only_its_own_answer"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("run", "exec", "session", "app_shell")),
    ),
    Surface(
        id="answer-traced-prior",
        title="command: after `set -x`, each answer and exit code is still its own",
        contract=(
            "tests/conformance/test_answer_traced_contract.py"
            "::test_a_prior_set_x_leaves_each_answer_its_own"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("run", "session")),
    ),
    Surface(
        id="answer-traced-at-open",
        title="command: on a shell tracing from its setup, each answer is still its own",
        contract=(
            "tests/conformance/test_answer_traced_at_open_contract.py"
            "::test_a_shell_traced_at_open_leaves_each_answer_its_own"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("run", "session"), landings=("hooked",)),
    ),
    Surface(
        id="answer-first-expect",
        title="command: each `expect` after a `send` returns its own round",
        contract=(
            "tests/conformance/test_answer_expect_contract.py"
            "::test_each_expect_returns_its_own_round"
        ),
        observes=COMMAND,
        domain=Domain(),
    ),
    Surface(
        id="answer-backreference",
        title="command: a backreference in `expects` compiles and is answered once",
        contract=(
            "tests/conformance/test_answer_backreference_contract.py"
            "::test_a_backreference_in_expects_compiles_and_answers_once"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("run", "exec")),
    ),
    Surface(
        id="timeout",
        title="timeout: a command over budget fails the documented way",
        contract=(
            "tests/conformance/test_timeout_contract.py"
            "::test_a_command_exceeding_its_budget_fails_the_documented_way"
        ),
        observes=COMMAND_BY_ENTRY,
        domain=Domain(entries=("run", "exec")),
    ),
)


def _takes_the_cell(node: "ast.FunctionDef | ast.AsyncFunctionDef") -> bool:
    """Whether *node* names :data:`CELL_FIXTURE` among its parameters."""
    args = node.args
    named = [*args.posonlyargs, *args.args, *args.kwonlyargs]
    return any(arg.arg == CELL_FIXTURE for arg in named)


def _contracts_in(path: Path) -> "list[str]":
    """Every contract nodeid *path* declares, in source order.

    Walks classes too (through :func:`~tests.conformance._controls.walk_test_functions`),
    so a future ``class TestX`` module is not silently dropped; a dropped
    module would remove matrix rows rather than fail.

    **A POSITIVE CONTROL IS NOT A CONTRACT**, and the exclusion below is what
    keeps it out of the matrix's rows. Both take :data:`CELL_FIXTURE` -- a
    control has to run on the very cell it vouches for -- so the parameter
    alone cannot separate them and every control would otherwise arrive here
    as an eighth, ninth, ... surface. The marker is the declaration; see
    ``tests/conformance/_controls.py``.
    """
    return [
        nodeid
        for nodeid, node in walk_test_functions(path)
        if _takes_the_cell(node) and control_surface_of(node) is None
    ]


def discover_contracts() -> "list[str]":
    """Every conformance contract the tree declares now, in file then source order.

    Sorted by FILE (so the set is stable against a directory listing's order)
    but never within a file, where source order is the module's own statement.
    """
    return [
        nodeid
        for path in sorted(CONFORMANCE_ROOT.glob("test_*.py"))
        for nodeid in _contracts_in(path)
    ]


def _natural_key(name: str) -> "tuple[object, ...]":
    """Sort key that orders ``busybox-1.9`` before ``busybox-1.16``.

    Digit runs compare as integers, everything else as text. Deliberately
    grammar-free: it does NOT parse ``gnu`` / ``busybox-<v>`` / ``zephyr-<v>``,
    so it cannot drift from :func:`tests._fixtures.profiles._userland`, which
    is the one place that grammar is decided.
    """
    return tuple(
        int(part) if part.isdigit() else part for part in re.split(r"(\d+)", name) if part != ""
    )


@dataclass(frozen=True)
class Profile:
    """One userland, as a matrix column, with the elements it stands for."""

    id: str
    elements: "list[str]"


def discover_profiles() -> "list[Profile]":
    """Every ``userland`` the bed labs' elements resolve to, naturally sorted.

    SORTED, unlike the ``(term, transfer)`` menus
    :func:`tests._fixtures.profiles.axis_space` deliberately leaves in the
    order the host reported them. A menu's order is otto's answer; this is a
    SET aggregated over sixteen elements across three labs, and a set has no
    order of its own -- so the choice is between the lab file's incidental
    order and a stable one, and only the stable one keeps the committed
    artifact's diffs about verdicts. The elements inside each profile keep the
    order the labs listed them in.
    """
    elements: "list[str]" = []
    for lab in BED_LABS:
        for cell in axis_space(lab):
            if cell.element not in elements:
                elements.append(cell.element)
    by_userland: "dict[str, list[str]]" = {}
    for element in elements:
        by_userland.setdefault(axes_for(element).userland, []).append(element)
    return [
        Profile(id=userland, elements=by_userland[userland])
        for userland in sorted(by_userland, key=_natural_key)
    ]


UNTESTED: "dict[str, str]" = {"status": "untested"}
"""The default cell. Spec §5: *untested, not unsupported.*"""


def build_matrix(existing: "dict | None" = None) -> dict:
    """The artifact for the tree as it stands, keeping *existing* verdicts.

    Cells the tree still declares keep whatever verdict they carry; cells it
    no longer declares are dropped and new ones start :data:`UNTESTED`. This
    function NEVER writes a ``measured-*`` verdict of its own -- spec §5
    reserves that for collation.
    """
    old = (existing or {}).get("cells", {})
    surfaces = SURFACES
    profiles = discover_profiles()
    return {
        "$schema": "./support-matrix.schema.json",
        "format": FORMAT,
        "surfaces": [{"id": s.id, "title": s.title, "contract": s.contract} for s in surfaces],
        "profiles": [{"id": p.id, "elements": list(p.elements)} for p in profiles],
        "cells": {
            s.id: {p.id: dict(old.get(s.id, {}).get(p.id, UNTESTED)) for p in profiles}
            for s in surfaces
        },
    }


def rewrite_matrix_axes() -> str:
    """Re-derive :data:`MATRIX_PATH`'s axes in place; report what moved."""
    existing = json.loads(MATRIX_PATH.read_text()) if MATRIX_PATH.exists() else None
    rebuilt = build_matrix(existing)
    MATRIX_PATH.write_text(json.dumps(rebuilt, indent=2) + "\n")
    was = {(s, p) for s, row in (existing or {}).get("cells", {}).items() for p in row}
    now = {(s, p) for s, row in rebuilt["cells"].items() for p in row}
    return f"{MATRIX_PATH}: {len(now)} cells (+{len(now - was)} added, -{len(was - now)} removed)"


@dataclass(frozen=True)
class CellCoverage:
    """How much of a profile one cell's verdict actually rests on.

    THE RENDERER'S PRIMITIVE, and it exists because the page is a LOOKUP
    REFERENCE -- "can otto do X against a device like mine?" -- not internal
    bookkeeping. A reader who takes ``zephyr-3.7 x transfer = measured-ok`` as
    covering all four 3.7 elements and then deploys to a no-filesystem board
    has been misled by the artifact meant to inform them. So the sentence a
    page puts next to a verdict is DERIVED from these four lists (the phrasing
    lives in the renderer; the artifact stores no prose, because a hand-written
    sentence beside a machine-written verdict is the fabrication path spec §5's
    guards exist to close).

    ``unaccounted`` is the list nobody should ignore: elements of the profile
    that the cell neither observed nor declared un-observable. Today it is
    always the whole profile, because every cell is ``untested``. It becomes
    meaningful the moment collation lands, and it is deliberately NOT folded
    into ``not_observable`` -- "we did not look here" and "this environment
    cannot express the observable" are different claims, and collapsing them is
    the error §5 names in its other direction.
    """

    elements: "list[str]"
    observed_on: "list[str]"
    not_observable: "list[str]"
    unaccounted: "list[str]"


def cell_coverage(matrix: dict, surface_id: str, profile_id: str) -> CellCoverage:
    """Break *matrix*'s ``(surface_id, profile_id)`` cell down by element."""
    elements = next(p["elements"] for p in matrix["profiles"] if p["id"] == profile_id)
    cell = matrix["cells"][surface_id][profile_id]
    observed = list(cell.get("observed_on", []))
    unobservable = [entry["element"] for entry in cell.get("not_observable", [])]
    named = set(observed) | set(unobservable)
    return CellCoverage(
        elements=list(elements),
        observed_on=observed,
        not_observable=unobservable,
        unaccounted=[e for e in elements if e not in named],
    )


def element_accounting_errors(matrix: dict) -> "list[str]":
    """Every way a cell's per-element evidence contradicts its own profile.

    NOT expressible in the JSON Schema: the check is a cross-reference between
    a cell and the ``profiles`` entry it sits under, and a schema cannot follow
    that pointer. What the schema CAN do -- refuse a state that omits the
    breakdown entirely -- it does; this is the other half.

    Does NOT flag :attr:`CellCoverage.unaccounted`. A run measures the cells it
    DREW, so a ``measured-ok`` cell may legitimately rest on a subset while the
    rest of the profile is simply not yet looked at; failing on that would
    force collation to file "not drawn" under ``not_observable`` and destroy
    the distinction the matrix exists to keep. Naming an element the profile
    does not hold, or filing one under both verdicts, is a different thing
    entirely: it makes a rendered sentence FALSE.
    """
    errors: "list[str]" = []
    for surface_id, row in matrix["cells"].items():
        for profile_id in row:
            coverage = cell_coverage(matrix, surface_id, profile_id)
            held = set(coverage.elements)
            where = f"cells.{surface_id}.{profile_id}"
            for element in coverage.observed_on:
                if element not in held:
                    errors.append(f"{where}: observed_on names {element!r}, not in this profile")
            for element in coverage.not_observable:
                if element not in held:
                    errors.append(f"{where}: not_observable names {element!r}, not in this profile")
            both = sorted(set(coverage.observed_on) & set(coverage.not_observable))
            if both:
                errors.append(f"{where}: {both} are filed as BOTH observed and not-observable")
            duplicates = sorted(
                {e for e in coverage.not_observable if coverage.not_observable.count(e) > 1}
            )
            if duplicates:
                errors.append(f"{where}: not_observable lists {duplicates} more than once")
    return errors


def cell_outcome_errors(matrix: dict) -> "list[str]":
    """Every way a cell's per-CELL breakdown contradicts the rest of the cell.

    ``observed_cells`` is what stops a scalar status reading as uniform over a
    space that is not: the matrix's axis is the PROFILE, but the bed measures
    an (element, term, transfer) cell, and MEASURED 2026-08-24 ``bb1161``
    answers two different things -- the roundtrip passes over ``shell`` and
    fails over ``nc``. The schema already ties the entries' outcomes to the
    status in both directions (every entry passed, or at least one did not).
    These are the three checks it cannot make, each a cross-reference:

    1. **An entry names an element this cell did not observe.** The rendered
       sentence would then attribute a transport result to a device whose
       verdict does not rest on it.
    2. **An observed element has NO entry.** This is the one that matters most
       and the one a schema can never see: a breakdown that silently omits a
       device is exactly the uniform reading this field exists to prevent,
       wearing the field's own clothes. ``observed_on`` and ``observed_cells``
       must name the same element set.
    3. **A ``cell_label`` names a cell the bed venue does not draw** for this
       row's contract, or names axes (``[element:term:transfer]``, plus
       ``:entry`` when the entry carries one) that disagree with its own
       spelling. Resolved against the contract's own space --
       :func:`~tests.conformance._entry.space_for` over
       :func:`~tests.conformance._bed.bed_space` -- the same way
       :func:`acceptable_controls` resolves a control nodeid, because a
       plausible-looking label is precisely what this artifact must not accept
       on trust -- the item's own fixture once cited a positive control that
       could never resolve, and it satisfied every shape check in the file.

    NONE OF THESE CAN FIRE FROM TODAY'S COLLATOR, and that is said out loud
    rather than left to be discovered: it builds the entries by walking
    ``observed_on`` and reads every field off the record, so 1 and 2 are
    structurally impossible there and 3 would need a record whose label the bed
    did not produce. They are guards on the ARTIFACT -- against a hand-edit,
    and against a future collator that starts constructing what it should be
    reading. That is the same standing this file's other accounting checks
    have.
    """
    errors: "list[str]" = []
    for surface_id, row in matrix["cells"].items():
        labels = _labels_by_element(_contract_of(surface_id))
        for profile_id, cell in row.items():
            where = f"cells.{surface_id}.{profile_id}"
            entries = cell.get("observed_cells", [])
            observed = set(cell.get("observed_on", []))
            for entry in entries:
                element, label = entry["element"], entry["cell_label"]
                fields = [element, entry["term"], entry["transfer"]]
                if entry.get("entry"):
                    fields.append(entry["entry"])
                axes = f"[{':'.join(fields)}]"
                if element not in observed:
                    errors.append(
                        f"{where}: observed_cells names {label!r} on {element!r}, "
                        f"which is not in observed_on"
                    )
                if label not in labels.get(element, []):
                    errors.append(
                        f"{where}: observed_cells names {label!r}, which is not a cell the "
                        f"bed venue draws for {element!r}"
                    )
                elif not label.endswith(axes):
                    errors.append(
                        f"{where}: observed_cells entry {label!r} disagrees with the axes "
                        f"beside it {axes}"
                    )
            duplicates = sorted(
                {
                    entry["cell_label"]
                    for entry in entries
                    if [e["cell_label"] for e in entries].count(entry["cell_label"]) > 1
                }
            )
            if duplicates:
                errors.append(f"{where}: observed_cells lists {duplicates} more than once")
            missing = sorted(observed - {entry["element"] for entry in entries})
            if missing:
                errors.append(
                    f"{where}: observed_on names {missing}, which observed_cells does not "
                    f"break down -- the per-transport evidence would hide those devices"
                )
    return errors


# --------------------------------------------------------------------------
# The positive-control guard: §5's central requirement, made checkable
# --------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _bed_space() -> "tuple[ResolvedCell, ...]":
    """:func:`~tests.conformance._bed.bed_space`, built once per process.

    Memoised because it builds hosts through otto's factory to resolve each
    cell (measured 0.06s cold for the 49 bed cells; nothing is opened and
    nothing is fetched). A tuple, so no caller can edit the memo.
    """
    return tuple(bed_space())


def _contract_of(surface_id: str) -> str:
    """The contract nodeid of the row *surface_id*, from :data:`SURFACES`."""
    return next(surface.contract for surface in SURFACES if surface.id == surface_id)


def _labels_by_element(contract: str) -> "dict[str, list[str]]":
    """element -> the ``cell_label`` of every BED cell *contract* is parametrised over.

    PER CONTRACT, because the space is: a command contract
    (``@pytest.mark.entries``) runs over :func:`~tests.conformance._entry.space_for`'s
    projected, entry-crossed space, whose labels carry a fourth field, while
    an unmarked contract keeps the full entry-less one. One map shared by every
    contract would accept a label the contract never draws.

    BED cells and no others, per the ruling of 2026-08-24: the profile axis is
    built from the bed labs' elements, so the hermetic venue populates NO
    matrix cell and its labels can never be a cell's evidence.
    """
    labels: "dict[str, list[str]]" = {}
    for resolved in space_for(contract, list(_bed_space()), venue=BED):
        known = labels.setdefault(resolved.cell.element, [])
        known.append(cell_label(resolved))
    return labels


def acceptable_controls(surface_id: str, observed_on: "list[str]") -> "set[str]":
    """The nodeids a cell may cite as its positive control, DERIVED not parsed.

    A cell's control must satisfy two things at once, and both are answered by
    constructing the acceptable set rather than by pulling a nodeid apart:

    1. **It is THIS surface's control.**
       :func:`~tests.conformance._controls.positive_control_for` is the only
       source, so a cell citing the framing control for the timeout row is not
       in the set.
    2. **It ran on an element the verdict actually rests on.** §5's whole
       point is that a control passing on ``gnu`` says nothing about
       ``busybox-1.16.1``; a control run on an element this cell did not
       observe says only slightly more. So the set is built over
       *observed_on*, not over the profile -- a cell whose verdict rests on
       ``zephyr37_fat`` may not cite evidence gathered on ``zephyr37_lfs``.

    PARAMETRIZED, ALWAYS. The unparametrized nodeid names a control that ran
    somewhere, which is exactly the claim the matrix must not accept: the
    evidence is per cell. (This is why the schema's ``NodeId`` pattern had to
    learn to match a nested-bracket parametrization -- see that ``$def``.)

    The labels are the CONTRACT's (:func:`_labels_by_element`): a control runs
    on exactly the cells its contract runs on, entries included.

    Built by joining a control's nodeid to ``cell_label``, the SAME function
    ``tests/conformance/conftest.py`` passes as ``ids=`` -- so this cannot
    drift from the ids a run really produces, and
    ``tests/unit/test_support_matrix.py`` additionally resolves every accepted
    nodeid against a real ``--collect-only``.
    """
    control = positive_control_for(surface_id)
    labels = _labels_by_element(_contract_of(surface_id))
    return {f"{control}[{label}]" for element in observed_on for label in labels.get(element, [])}


def positive_control_errors(matrix: dict, collected: "set[str] | None" = None) -> "list[str]":
    """Every way a cell's ``positive_control`` fails to be evidence for THAT cell.

    Spec §5: "A ``measured-ok`` cell whose positive control is missing is a
    defect in the same class the matrix exists to expose, so the guard rejects
    it rather than rendering it." The schema already refuses a ``measured-ok``
    cell that omits the field, and refuses a value that is not nodeid-SHAPED.
    Neither can do what this does, because both are local checks and this is a
    cross-reference: a nodeid that merely LOOKS well-formed is precisely the
    failure this item exists to prevent.

    *collected* is the set of nodeids a REAL collection produced. Passing it
    is what turns "this string is the right shape and names the right surface"
    into "this test exists and is really collected on that cell"; ``None``
    skips only that last check, for callers that have no collection in hand.

    ★ AND THE SAME QUESTION IS ASKED OF EVERY PER-ROUTE CITATION, one level
    down. ``observed_cells[].positive_control`` backs a claim about ONE drawn
    cell -- *"you can do this over ``shell``"* -- so the acceptable value is a
    single string, not a set: this surface's control parametrized on THAT VERY
    ``cell_label``. That is strictly stronger than the cell-level rule above,
    which accepts a control run on any cell of an observed ELEMENT, and it has
    to be: ``test1`` alone draws eight cells over four transfer backends, and
    otto's ``nc`` gap is precisely a per-cell defect, so "the control passed
    somewhere on this device" is the weakening the split exists to retire.

    The schema already requires the field on a ``passed`` entry and refuses one
    that is not nodeid-shaped. Neither of those is this: both are local checks,
    and a plausible-looking string on the wrong cell is exactly what this
    artifact must not accept on trust -- the item's own Task 1 fixture once
    cited a control in a module that did not exist and satisfied every shape
    check in the file.
    """
    errors: "list[str]" = []
    for surface_id, row in matrix["cells"].items():
        for profile_id, cell in row.items():
            named = cell.get("positive_control")
            where = f"cells.{surface_id}.{profile_id}"
            errors += _route_control_errors(surface_id, cell, where, collected)
            if named is None:
                continue
            allowed = acceptable_controls(surface_id, list(cell.get("observed_on", [])))
            if named not in allowed:
                errors.append(
                    f"{where}: positive_control {named!r} is not this surface's control "
                    f"run on an element this cell observed -- one of {sorted(allowed)}"
                )
            elif collected is not None and named not in collected:
                errors.append(
                    f"{where}: positive_control {named!r} is well formed and names the "
                    f"right control, but NO collected test has that id"
                )
    return errors


def _route_control_errors(
    surface_id: str, cell: dict, where: str, collected: "set[str] | None"
) -> "list[str]":
    """Every way an ``observed_cells`` entry's own control fails to back ITS route.

    Two checks, both cross-references the schema cannot follow, and both
    DERIVED rather than parsed: the only acceptable citation for an entry is
    ``positive_control_for(surface)`` joined to that entry's own
    ``cell_label``, and it must resolve against a real collection.
    """
    errors: "list[str]" = []
    control = positive_control_for(surface_id)
    for entry in cell.get("observed_cells", []):
        named = entry.get("positive_control")
        if named is None:
            continue
        at = f"{where}.observed_cells[{entry['cell_label']}]"
        expected = f"{control}[{entry['cell_label']}]"
        if named != expected:
            errors.append(
                f"{at}: positive_control {named!r} does not back THIS route -- the only "
                f"citation that does is {expected!r}"
            )
        elif collected is not None and named not in collected:
            errors.append(
                f"{at}: positive_control {named!r} names the right control on the right "
                f"cell, but NO collected test has that id"
            )
    return errors


#: How a nodeid census is taken: one line per collected item, filtered to the
#: ones that are nodeids. `-q --collect-only` is pytest's own answer to "which
#: tests are there", and the alternative -- an injected plugin writing a JSON
#: census -- buys nothing here because nothing about the RUN is in question,
#: only the ids.
_COLLECT_ARGS = (
    "--collect-only",
    "-q",
    "--no-cov",
    "-n0",
    "-p",
    "no:cacheprovider",
)


def collect_conformance_nodeids(
    *,
    bed: bool,
    part: "str | None" = None,
    observations: "Path | None" = None,
    cells: str = "all",
    seed: "int | None" = None,
) -> "list[str]":
    """Every nodeid ``tests/conformance`` really collects, in the named venue, in order.

    A SUBPROCESS, and not ``pytest.main`` in this process, for the reason
    ``tests/unit/test_pytest_addopts.py`` records about in-process configs:
    this repository's ``addopts`` (``--cov``, ``-n auto``)
    ride any Config built here, and the venue is selected by an environment
    variable that ``tests/conftest.py`` has already stripped from THIS
    process. A child gets a clean answer to a clean question. It is also the proof that a
    part variable SURVIVES the strip: a part that was stripped would collect the whole
    selection.

    *part* is ``OTTO_CONFORMANCE_PART`` (``bed`` only); *observations* is a directory for the
    run's list of expected records, which a collection writes beside its records and which
    this gives the run id ``collect-<part or whole>`` so that it does. No host is opened.

    *cells* is ``OTTO_CONFORMANCE_CELLS``: every cell, or how many to draw, which *seed*
    then decides. A collection that fails is an error here, whatever it printed: the ids of
    the modules that did collect would read as a smaller selection.

    Collects rather than runs: MEASURED 2026-08-24, the bed venue's whole
    565-item collection takes 0.20s (1.06s wall including interpreter start)
    and opens nothing -- ``bed_space`` builds hosts through otto's factory to
    read their axes, and never connects.
    """
    env = conformance_child_env(PYTHONDONTWRITEBYTECODE="1", OTTO_CONFORMANCE_CELLS=cells)
    draw = (
        ("-p", "no:randomly")
        if seed is None
        else (f"--randomly-seed={seed}", "--randomly-dont-reorganize")
    )
    if bed:
        env["OTTO_CONFORMANCE_BED"] = "1"
    if part is not None:
        env["OTTO_CONFORMANCE_PART"] = part
    if observations is not None:
        env["OTTO_CONFORMANCE_OBSERVATIONS"] = str(observations)
        env["OTTO_CONFORMANCE_RUN"] = f"collect-{part or 'whole'}"
    result = subprocess.run(
        [sys.executable, "-m", "pytest", str(CONFORMANCE_ROOT), *_COLLECT_ARGS, *draw],
        env=env,
        cwd=str(CHECKOUT_ROOT),
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"collecting tests/conformance (bed={bed}, part={part}, cells={cells}, "
            f"seed={seed}) exited {result.returncode}, so its ids are not the whole "
            f"selection:\n{result.stdout}\n{result.stderr}"
        )
    nodeids = [
        line.strip()
        for line in result.stdout.splitlines()
        if line.startswith("tests/") and "::" in line
    ]
    if not nodeids:
        raise RuntimeError(
            f"collecting tests/conformance (bed={bed}, part={part}) produced NO nodeids, so "
            f"any guard resolving against it would pass or fail for the wrong reason:\n"
            f"{result.stdout}\n{result.stderr}"
        )
    return nodeids


def part_of_planned_element(element: str) -> str:
    """The part that owns an element a run's planned record names, a parented one by its parent.

    `part_of_element` knows lab elements only, and a container cell's element
    (`centos7-on-test1`) or the ftp jail's (`test3-ftpjail`) is in no lab: its host is the
    parent it runs on, which `part_of_cell` reads off the cell. A planned entry carries the
    element only, so a test reading entries resolves it here.
    """
    from tests.conformance._container_cells import CONTAINER_CELLS
    from tests.conformance._ftp_jail_cell import FTP_JAIL_CELL
    from tests.conformance._venue import part_of_element

    parents = {cell.element: cell.parent for cell in CONTAINER_CELLS}
    parents[FTP_JAIL_CELL.element] = FTP_JAIL_CELL.parent
    return part_of_element(parents.get(element, element))
