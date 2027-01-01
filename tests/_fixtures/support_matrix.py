"""The behaviours the conformance suite promises: one row per contract, and what each is asked on.

:data:`SURFACES` maps each contract's nodeid to its row's id and title, which are labels and so
written down. That the rows are the contracts of the tree is checked both ways
(``scripts/render_support_matrix.py``, ``tests/unit/test_support_matrix.py``): a contract is a test
function under ``tests/conformance/`` that takes the ``resolved_cell`` fixture and is no positive
control. Discovery reads signatures, so a contract that asked for the fixture with
``@pytest.mark.usefixtures`` would not be seen; a test refuses that spelling.
"""

import ast
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from tests._fixtures.conformance_child import conformance_child_env
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.conformance._controls import (
    control_surface_of,
    walk_test_functions,
)

CONFORMANCE_ROOT = CHECKOUT_ROOT / "tests" / "conformance"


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
    """One conformance contract, as a row of the conformance page."""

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


def row_of(row_id: str) -> Surface:
    """The row whose id is *row_id*.

    Raises:
        ValueError: no row is, as for a control that names a row that is gone.
    """
    for row in SURFACES:
        if row.id == row_id:
            return row
    raise ValueError(f"no row of the matrix is {row_id!r}")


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


# --------------------------------------------------------------------------
# The positive-control guard: §5's central requirement, made checkable
# --------------------------------------------------------------------------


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
    "-p",
    "no:randomly",
)


def collect_conformance_nodeids(
    *,
    bed: bool,
    part: "str | None" = None,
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

    *part* is ``OTTO_CONFORMANCE_PART`` (``bed`` only). No host is opened.

    A collection that fails is an error here, whatever it printed: the ids of
    the modules that did collect would read as a smaller selection.

    Collects rather than runs: MEASURED 2026-08-24, the bed venue's whole
    565-item collection takes 0.20s (1.06s wall including interpreter start)
    and opens nothing -- ``bed_space`` builds hosts through otto's factory to
    read their axes, and never connects.
    """
    env = conformance_child_env(PYTHONDONTWRITEBYTECODE="1", OTTO_CONFORMANCE_CELLS="all")
    if bed:
        env["OTTO_CONFORMANCE_BED"] = "1"
    if part is not None:
        env["OTTO_CONFORMANCE_PART"] = part
    result = subprocess.run(
        [sys.executable, "-m", "pytest", str(CONFORMANCE_ROOT), *_COLLECT_ARGS],
        env=env,
        cwd=str(CHECKOUT_ROOT),
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"collecting tests/conformance (bed={bed}, part={part}) "
            f"exited {result.returncode}, so its ids are not the whole "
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
