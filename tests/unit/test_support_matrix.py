"""Guards on the conformance page, the families page and the command contract pages.

Each row of ``SURFACES`` is a contract of the tree with one positive control, each control is
driven here against a fake host in both directions (it passes where what it watches moves, and
fails where it cannot), and the pages say what the tree and the expected results say.
"""

import ast
import asyncio
import contextlib
import dataclasses
import json
import logging
import os
import re
import shlex
import sys
import uuid
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from otto.host.command_frame import BashFrame, SessionMarkers
from otto.host.errors import UnsupportedOptionError, UntypableCommandError, terminal_refusal
from otto.host.host import BaseHost, ShellCommand, output_log_prefix
from otto.host.limitation import Limitation
from otto.host.session import _SESSION_ID_LEN, ShellSession
from otto.host.transfer import (
    TRANSFER_BACKENDS,
    aggregate_transfer,
)
from otto.logger.mode import LogMode
from otto.logger.relay import log_lines
from otto.result import CommandResult, Result, Results
from otto.utils import Status
from scripts.docs_build_stamp import BuildStamp
from scripts.render_support_matrix import (
    COMMAND_CONTRACTS_DIR,
    COMMAND_PAGES,
    ENTRY_VOICE,
    FAMILIES_PAGE_PATH,
    HOST_KIND_GLOSS,
    HOST_KIND_VOICE,
    KNOWN_GAPS_HEADING,
    PAGE_PATH,
    UNPAGED_ENTRY_VOICE,
    VOICE,
    NotChecked,
    _domain_of,
    _domain_rule,
    _suite_cells,
    _through_a_proxied_login,
    branch_capability,
    code_spans,
    collected_cells,
    contract_rows,
    declaration_problems,
    declared_limitations,
    known_failure_lines,
    measured_table,
    narrowing_mismatch,
    not_checked,
    not_checked_notes,
    reader_narrowed,
    render,
    render_command_contracts,
    render_families,
    tree_mismatch,
)
from scripts.render_support_matrix import main as render_main
from tests._fixtures.app_shells import RunAnsweredShell
from tests._fixtures.docs_conf import assert_conf_renders
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.profiles import Cell
from tests._fixtures.support_matrix import (
    CELL_FIXTURE,
    CONFORMANCE_ROOT,
    SURFACES,
    discover_contracts,
)
from tests._fixtures.witness_shell import RUNNING, STARTED_TOKEN, STOPPED, without_ignoring
from tests.conformance import _entry, _obligations, _options, _output_cases, _terminals
from tests.conformance import test_answer_backreference_contract as _answer_backreference_contract
from tests.conformance import test_answer_contract as _answer_contract
from tests.conformance import test_answer_expect_contract as _answer_expect_contract
from tests.conformance import test_answer_traced_at_open_contract as _answer_traced_at_open_contract
from tests.conformance import test_answer_traced_contract as _answer_traced_contract
from tests.conformance import test_cancel_contract as _cancel_contract
from tests.conformance import test_concurrency_contract as _concurrency_contract
from tests.conformance import test_dry_run_contract as _dry_run_contract
from tests.conformance import test_exec_contract as _exec_contract
from tests.conformance import test_failure_container_stop_contract as _container_stop_contract
from tests.conformance import test_failure_long_exec_contract as _long_exec_contract
from tests.conformance import test_frame_app_shell_contract as _frame_app_shell_contract
from tests.conformance import test_frame_contract as _frame_contract
from tests.conformance import test_frame_identity_contract as _frame_identity_contract
from tests.conformance import test_frame_session_contract as _frame_session_contract
from tests.conformance import test_identity_command_contract as _identity_command_contract
from tests.conformance import test_input_contract as _input_contract
from tests.conformance import test_log_contract as _log_contract
from tests.conformance import test_options_contract as _options_contract
from tests.conformance import test_output_contract as _output_contract
from tests.conformance import test_path_contract as _path_contract
from tests.conformance import test_path_home_contract as _path_home_contract
from tests.conformance import test_progress_contract as _progress_contract
from tests.conformance import test_signal_contract as _signal_contract
from tests.conformance import test_state_contract as _state_contract
from tests.conformance import test_stdin_contract as _stdin_contract
from tests.conformance import test_terminal_contract as _terminal_contract
from tests.conformance import test_timeout_contract as _timeout_contract
from tests.conformance import test_transfer_contract as _transfer_contract
from tests.conformance._container_cells import CONTAINER_CELLS
from tests.conformance._controls import (
    CONTROL_MARK,
    discover_controls,
    positive_control_for,
    remove_command,
    remove_landed,
)
from tests.conformance._entry import (
    CONTAINER,
    EXEC,
    LOCAL_FAMILY,
    LOGIN,
    RUN,
    entries_declared,
)
from tests.conformance._expected import CONTRACT, KNOWN_FAILURE, entries
from tests.conformance._halves import md5_of as md5_of_bytes
from tests.conformance._log import logged_lines
from tests.conformance._mints import watch_mints
from tests.conformance._nc_rungs import NETCAT
from tests.conformance._obligations import items_of, row_of
from tests.conformance._parts import parts_failed
from tests.conformance._promise import failing_routes, promised_items
from tests.conformance._resolved import (
    ResolvedCell,
    RouteFacts,
)
from tests.conformance._route import profile_for
from tests.conformance._spaces import space_of
from tests.conformance._venue import (
    BED,
    BED_ONLY_MODULES,
    HERMETIC,
)
from tests.conformance._vocabulary import POSIX
from tests.conformance._witness import fake_witnesses
from tests.conformance.test_transfer_contract import _MODE as _TRANSFER_MODE
from tests.conformance.test_transfer_contract import _PAYLOAD

pytestmark = pytest.mark.interpreter_agnostic


# The framing check counts a marker only when its id was minted, so the mints are watched
# here as the conformance conftest watches them.
watch_mints()


@pytest.fixture(autouse=True)
def no_test_writes_the_committed_families_page():
    """Fail any test in this file that rewrites ``docs/cli/host/families.md``.

    THE TRIPWIRE FOR A DEFECT THIS FILE ALREADY SHIPPED ONCE. ``render_main``
    writes BOTH pages, so a call site that redirects ``--page`` into ``tmp_path``
    and forgets ``--families-page`` regenerates the committed page in the
    developer's working tree — silently erasing the staleness
    :func:`test_the_committed_families_page_is_what_the_tree_would_generate`
    exists to catch, and racing that test across xdist workers.

    Placed here rather than fixed only at the call site because the failure is
    invisible: the guilty test still passes, and the test it disarms passes for
    the wrong reason. The page is RESTORED as well as reported, so one mistake
    does not leave a dirty tree behind it.
    """
    before = FAMILIES_PAGE_PATH.read_bytes()
    yield
    after = FAMILIES_PAGE_PATH.read_bytes()
    if after != before:
        FAMILIES_PAGE_PATH.write_bytes(before)
        pytest.fail(
            f"this test rewrote the committed {FAMILIES_PAGE_PATH.name}; a "
            f"render_main call must redirect --families-page into tmp_path as "
            f"well as --page (the page has been restored)"
        )


def test_every_contract_the_tree_declares_has_a_surface_row():
    """Both directions: a contract added, renamed or deleted fails here."""
    declared = set(discover_contracts())
    tabulated = {surface.contract for surface in SURFACES}
    assert declared == tabulated, (
        f"tests/conformance declares {sorted(declared - tabulated)} with no matrix row, "
        f"and the matrix names {sorted(tabulated - declared)} that no longer exists"
    )


def test_no_conformance_contract_declares_its_cell_via_usefixtures():
    """The blind spot in :func:`discover_contracts`, refused rather than risked.

    Discovery reads function SIGNATURES for ``resolved_cell``. A contract that
    requested it through ``@pytest.mark.usefixtures`` would be invisible, and
    an invisible contract is a missing matrix row that looks like a complete
    matrix. Measured 2026-08-24: no module under ``tests/conformance`` contains
    the string at all, so this refuses a spelling nothing uses rather than
    breaking one that does.
    """
    offenders = [
        path.name
        for path in sorted(CONFORMANCE_ROOT.glob("*.py"))
        if "usefixtures" in path.read_text(encoding="utf-8")
    ]
    assert offenders == [], (
        f"{offenders} use `usefixtures`; tests/_fixtures/support_matrix.py discovers "
        f"contracts by their `{CELL_FIXTURE}` PARAMETER and would not see one declared "
        f"that way. Take the fixture as an argument, or teach discovery to read marks."
    )


def test_the_committed_families_page_is_what_the_tree_would_generate():
    """The host-families page, re-rendered from the tree and compared byte for byte.

    The sibling above pins the JSON artifact, which is written by a run. This
    pins a PAGE, which is written by the declarations on the host classes —
    committed precisely so a reader of the repository sees the promises without
    building the docs, which only works while the two agree. Mirrors what
    ``render_support_matrix --check`` reports, so the failure a developer sees
    here is the failure CI sees there.
    """
    assert FAMILIES_PAGE_PATH.read_text(encoding="utf-8") == render_families(), (
        f"{FAMILIES_PAGE_PATH} is stale; re-run "
        f"`uv run python -m scripts.render_support_matrix` and commit the page"
    )


def _rendered_into(tmp_path) -> "tuple[Path, Path]":
    """Where the conformance page and the families page go under *tmp_path*."""
    return tmp_path / "support-matrix.md", tmp_path / "families.md"


def test_main_writes_the_families_page_it_was_pointed_at(tmp_path):
    """``main`` writes BOTH pages, and writes the families page where it was told.

    The second half is the part with teeth: a families page that ignored
    ``--families-page`` would land on the committed one instead, which is how a
    test run comes to regenerate the artifact another test is checking. The
    command contract pages are pointed away from the committed ones too: left
    at their default, this test rewrote them whenever they were stale, and the
    guard comparing them with the renderer then passed by running after it.
    """
    page, families = _rendered_into(tmp_path)
    contracts = tmp_path / "command-contracts"
    argv = [
        "--page", str(page), "--families-page", str(families),
        "--contracts-dir", str(contracts),
    ]  # fmt: skip
    assert render_main(argv) == 0
    assert families.read_text(encoding="utf-8") == render_families()
    assert sorted(path.name for path in contracts.glob("*.md")) == sorted(
        render_command_contracts()
    )


def test_check_reports_a_stale_families_page(tmp_path, capsys):
    """``--check`` is what CI runs, so it must SEE a page the tree no longer backs."""
    page, families = _rendered_into(tmp_path)
    families.write_text("# Host families\n\nsomething a person typed\n", encoding="utf-8")
    argv = ["--page", str(page), "--families-page", str(families)]
    assert render_main([*argv, "--check"]) == 1
    assert "is not what the tree would generate" in capsys.readouterr().err
    assert page.exists() is False, "--check must write nothing"


def test_check_accepts_a_current_families_page(tmp_path, capsys):
    """The positive control: a ``--check`` that failed on ANY page would pass above."""
    page, families = _rendered_into(tmp_path)
    families.write_text(render_families(), encoding="utf-8")
    argv = ["--page", str(page), "--families-page", str(families)]
    assert render_main([*argv, "--check"]) == 0
    assert capsys.readouterr().err == ""


def test_check_reports_a_stale_or_orphaned_command_contract_page(tmp_path, capsys):
    """``--check`` sees every command contract page: a stale one, and one nothing generates."""
    page, families = _rendered_into(tmp_path)
    families.write_text(render_families(), encoding="utf-8")
    contracts = tmp_path / "command-contracts"
    contracts.mkdir()
    pages = render_command_contracts()
    argv = [
        "--page", str(page), "--families-page", str(families),
        "--contracts-dir", str(contracts), "--check",
    ]  # fmt: skip
    for name, text in pages.items():
        (contracts / name).write_text(text, encoding="utf-8")
    assert render_main(argv) == 0, "the positive control: current pages pass"
    capsys.readouterr()
    (contracts / "exec.md").write_text("# `exec`\n\nsomething a person typed\n", encoding="utf-8")
    assert render_main(argv) == 1
    assert "exec.md is not what the tree would generate" in capsys.readouterr().err
    (contracts / "exec.md").write_text(pages["exec.md"], encoding="utf-8")
    (contracts / "removed.md").write_text("# a command no longer covered\n", encoding="utf-8")
    assert render_main(argv) == 1
    assert "removed.md is not what the tree would generate" in capsys.readouterr().err
    assert page.exists() is False, "--check must write nothing"


def test_every_surface_has_exactly_one_positive_control():
    """Both directions, so a control deleted, renamed or misfiled fails HERE.

    A surface with no control, or with two, has no one test that proves its
    check can go red (``positive_control_for`` raises).
    """
    by_surface: "dict[str, list[str]]" = {}
    for control in discover_controls():
        by_surface.setdefault(control.surface, []).append(control.nodeid)
    assert sorted(by_surface) == sorted(surface.id for surface in SURFACES), (
        f"controls name surfaces {sorted(by_surface)}, the matrix declares "
        f"{sorted(s.id for s in SURFACES)}"
    )
    assert {s: ids for s, ids in by_surface.items() if len(ids) != 1} == {}


def _walked(path: Path) -> list[str]:
    from tests.conformance._controls import walk_test_functions

    return [nodeid for nodeid, _node in walk_test_functions(path)]


def test_the_conformance_walk_sees_an_edit_that_keeps_the_size_and_the_mtime(tmp_path, monkeypatch):
    """The parse is memoised on the file's TEXT, so no rewrite can be served a stale tree.

    The rewrite keeps the byte count and is stamped back to the first write's
    mtime: exactly what a key on ``(mtime, size)`` cannot tell apart.
    """
    from tests.conformance import _controls

    monkeypatch.setattr(_controls, "CHECKOUT_ROOT", tmp_path)
    path = tmp_path / "test_walked.py"
    path.write_text("def test_aa():\n    pass\n", encoding="utf-8")
    first = path.stat()
    assert _walked(path) == ["test_walked.py::test_aa"]
    path.write_text("def test_bb():\n    pass\n", encoding="utf-8")
    os.utime(path, ns=(first.st_atime_ns, first.st_mtime_ns))
    assert (path.stat().st_size, path.stat().st_mtime_ns) == (first.st_size, first.st_mtime_ns)
    assert _walked(path) == ["test_walked.py::test_bb"]


def test_the_conformance_walk_parses_each_content_once(tmp_path, monkeypatch):
    """``discover_controls`` runs thousands of times per file; unchanged text is parsed once."""
    import ast

    from tests.conformance import _controls

    monkeypatch.setattr(_controls, "CHECKOUT_ROOT", tmp_path)
    path = tmp_path / "test_walked_once.py"
    # The cache is process-wide, so the text is unique to this run.
    path.write_text(f"# {tmp_path}\ndef test_once():\n    pass\n", encoding="utf-8")
    parses: list[str] = []
    real_parse = ast.parse

    def counting_parse(source, *args, **kwargs):
        parses.append(kwargs.get("filename", ""))
        return real_parse(source, *args, **kwargs)

    monkeypatch.setattr(ast, "parse", counting_parse)
    assert _walked(path) == _walked(path) == ["test_walked_once.py::test_once"]
    assert parses == [str(path)]


def test_a_positive_control_is_never_counted_as_a_contract():
    """The exclusion that keeps a control out of the matrix's ROWS.

    Both take ``resolved_cell``, so without the marker every control would
    arrive as a new surface -- and the artifact would then grow seven rows
    whose "contract" is a test about an instrument. Asserted as a disjointness
    AND as the unchanged contract set, because a discovery bug that dropped
    every control by dropping every test would satisfy the first alone.
    """
    contracts = set(discover_contracts())
    controls = {control.nodeid for control in discover_controls()}
    assert contracts.isdisjoint(controls), f"counted as contracts: {sorted(contracts & controls)}"
    assert contracts == {surface.contract for surface in SURFACES}


def test_no_positive_control_declares_a_surface_the_matrix_does_not_have():
    """A marker whose argument this cannot read is a loud failure, not a demotion.

    ``control_surface_of`` answers ``""`` for a marker it cannot resolve to a
    single string literal, which lands here rather than silently reclassifying
    the test as a contract.
    """
    known = {surface.id for surface in SURFACES}
    stray = [c.nodeid for c in discover_controls() if c.surface not in known]
    assert stray == [], f"controls declaring an unknown surface: {stray}"


def test_the_control_marker_is_registered():
    """An unregistered marker is a WARNING, and this repository turns warnings into errors.

    Pinned rather than trusted to the run: ``filterwarnings = ["error"]``
    means a missing registration fails the conformance lane and not this one,
    which is a long way from the edit that caused it.
    """
    registered = [
        line
        for line in (CHECKOUT_ROOT / "pyproject.toml").read_text().splitlines()
        if line.strip().startswith(f'"{CONTROL_MARK}(')
    ]
    assert len(registered) == 1, f"`{CONTROL_MARK}` is registered {len(registered)} times"


def _printf(command: str) -> str:
    """What the POSIX vocabulary's two ``printf`` spellings print.

    A real (tiny) implementation rather than a lookup keyed by the exact
    command string: the stimuli are built from tokens in
    ``tests/conformance/_vocabulary.py``, and a table here would have to
    restate them and could then disagree. Both spellings this suite uses are
    ``%s\\n`` repeated, so the arguments joined by newlines is the answer.
    """
    parts = shlex.split(command)
    return "\n".join(parts[2:])


def _after(command: str, template: "str | None") -> "str | None":
    """The ``{path}`` *command* fills into *template* (a trailing ``{path}``), or ``None``.

    The path comes back unquoted, as the host's shell would read the word.
    """
    if template is None:
        return None
    head = template.format(path="")
    return _unquoted(command[len(head) :]) if command.startswith(head) else None


def _unquoted(word: str) -> str:
    """The one word a shell reads *word* as."""
    return " ".join(shlex.split(word))


def _filled(command: str, template: str) -> "dict[str, str] | None":
    """The fields *command* fills into *template*, the path unquoted; ``None`` on no match."""
    pattern = re.escape(template)
    for field in ("path", "octal", "hex"):
        pattern = pattern.replace(re.escape(f"{{{field}}}"), f"(?P<{field}>.+?)")
    found = re.fullmatch(pattern, command)
    if found is None:
        return None
    fields = found.groupdict()
    fields["path"] = _unquoted(fields["path"])
    return fields


def _from_octal(octal: str) -> bytes:
    """The bytes a ``printf`` octal string (``\\NNN`` per byte) prints."""
    return bytes(int(digits, 8) for digits in re.findall(r"\\(\d{3})", octal))


#: How often ``_FakeHost``'s progress bar moves (:data:`_FAKE_EXPECTED`). Small on purpose: the
#: progress contract sizes its payload as ``3 * stride + 17``, so 16 keeps this
#: harness's files at 65 bytes.
_FAKE_STRIDE = 16

#: What is expected of the fake host, which is on no route of the committed file.
_FAKE_EXPECTED = f"""
[[transfer-progress.expects]]
says = "the fake host's bar moves as often as it is told to"
where = {{}}
answer = {{ put = {_FAKE_STRIDE}, get = {_FAKE_STRIDE} }}

[[typed-input-bel.refuses]]
says = "a BEL cannot be typed on a terminal"
where = {{ connection = ["ssh"] }}
parts = ["item"]
class = "UntypableCommandError"
"""

_FAKE_REFUSED_MODE = """
[[transfer-mode.refuses]]
says = "a fake host without modes refuses one"
where = {}
parts = ["item"]
class = "unclassified"
"""


class _FakeTransfer:
    """Just enough of a transfer backend for the contracts' readers to ask.

    IT ANSWERS A CAP, AND OWNS THE PER-FILE DISPATCHER. The batch control
    reads ``concurrency_limit`` to size its batch and WRAPS
    ``dispatch_per_file`` to count what is in flight, so a fake that carried
    neither would make that control watch nothing at all -- its peak would
    stay 0 and the row that must pass would go red for the harness's reason
    rather than the control's. One is the honest answer for a backend with no
    fan-out story (the base class answers the same), and the dispatcher is a
    PASSTHROUGH: it runs each file in turn, which is what a cap of one means,
    and it is deliberately not a copy of the real bounded implementation --
    ``tests/unit/host/test_transfer_dispatch.py`` measures that; what a control
    needs here is the seam.
    """

    def __init__(self, supports_mode: bool) -> None:
        self.supports_mode = supports_mode
        self.concurrency_limit = 1

    async def dispatch_per_file(self, src_files, transfer_one, *, concurrent):
        """Run *transfer_one* per source, keyed by source exactly as passed."""
        return {src: await transfer_one(src) for src in src_files}


class _FakeSession:
    """A named session of a :class:`_FakeHost`, answering as the user it was switched to."""

    def __init__(self, host: "_FakeHost") -> None:
        self._host = host
        self._user: "str | None" = None

    async def switch_user(self, user: str) -> None:
        self._user = user

    async def run(self, command, **options):
        if self._user is not None:
            options.setdefault("user", self._user)
        return await self._host.run(command, **options)


class _FakeHost:
    """A POSIX cell in memory, honest by default and IMMOVABLE on request.

    Answers only the commands the POSIX vocabulary names, plus the two the
    controls build (``stat -c %a`` and the removal). Anything else RAISES,
    for the reason ``_ScriptedHost`` gives: a permissive default would let a
    control that drifted onto a hard-coded spelling pass here and fail on the
    bed.

    Each *twist* freezes one observable, and each is named for the property it
    removes rather than for the control it defeats -- a twist is a claim about
    a HOST, and which control catches it is what the table below asserts.

    *watches_progress* is NOT a twist and is deliberately spelled as its own
    flag: it removes no observable and defeats no control, it says whether this
    row's control looks at a progress bar at all. Off by default, so the rows
    that do not (roundtrip, mode) build no Rich ``Progress`` -- see
    :meth:`_report_progress`.
    """

    def __init__(
        self, *twists: str, mode_support: bool = True, watches_progress: bool = False
    ) -> None:
        self._twists = frozenset(twists)
        self._watches_progress = watches_progress
        self._files: "dict[str, bytes]" = {}
        # The directories a recursive put created, tracked separately because an
        # EMPTY one is invisible in `_files` and is exactly what the recursive
        # surface is about.
        self._dirs: "set[str]" = set()
        self._modes: "dict[str, int]" = {}
        self._file_transfer = _FakeTransfer(mode_support)
        # The run session's shell state, the fields `state_read_command` prints.
        # An `exec` starts from a copy and leaves this as it was.
        self._state = {"cwd": "/home/fake", "run": "unset", "exec": "unset", "opts": ""}
        self._witnesses = fake_witnesses(POSIX)
        # The one checksum a host whose checksum never moves answers, once read.
        self._stuck_checksum: "str | None" = None
        # What a caching get answered first, by remote path.
        self._got_first: "dict[str, bytes]" = {}
        # Where a relative remote path starts: the login's home, or a put's
        # `default_dest_dir` when that is set, as a remote host resolves it.
        self.home = "/home/fake"
        self.default_dest_dir = Path()
        # Where the twisted host lands a relative put, when the harness names it.
        self.scratch: "Path | None" = None
        self.put_dirs_made: "list[str]" = []
        # Every destination a one-file or batch put was asked for, as given.
        self.put_dirs: "list[Path]" = []
        # What a server whose root is not the host's landed, under that root.
        self.server_root_files: "dict[str, bytes]" = {}
        # The value the last `printf` printed, for a host that answers a call late.
        self._previous_printf: "str | None" = None
        # Whether the shell traces each command, once asked to.
        self._traced = False
        # The `terminal` value this host refuses by name, as a container's entry does.
        self.refuses: "bool | None" = None
        # What a `send` left to read, one round per entry, and the prompt the
        # login left waiting.
        self._sent: "list[str]" = []
        self._waiting = "fake@fake:~$ "

    #: Which shell answers ``session_pid_command``: a cancel closes the session it ran on.
    session = 4242

    name = "fake"

    @contextlib.asynccontextmanager
    async def open_session(self, name: str, *, terminal: "bool | None" = None):
        """A named session whose commands this host answers as its own ``run`` does."""
        self._refuse(terminal)
        yield _FakeSession(self)

    async def run(
        self,
        command,
        timeout=None,
        log=LogMode.NORMAL,
        expects=None,
        terminal=None,
        user=None,
        sudo=False,
    ):
        self._refuse(terminal)
        commands = [command] if isinstance(command, (str, ShellCommand)) else list(command)
        for one in commands:
            self._refuse_untypable(one)
            await self._stop_if_witnessed(one, timeout)
        return Results.collect(
            items=[
                self._logged(
                    self._who(one, user, sudo)
                    or self._prompted(one, expects)
                    or self._terminal_read(one, terminal, default=None)
                    or self._answer(one, timeout, self._state),
                    one.log if isinstance(one, ShellCommand) and one.log is not None else log,
                )
                for one in commands
            ]
        )

    async def exec(
        self,
        command,
        timeout=None,
        log=LogMode.NORMAL,
        expects=None,
        terminal=None,
        user=None,
        sudo=False,
    ) -> CommandResult:
        self._refuse(terminal)
        self._refuse_untypable(command)
        if isinstance(command, ShellCommand) and command.log is not None:
            log = command.log
        command = _without_padding(command)
        if (who := self._who(command, user, sudo)) is not None:
            return self._logged(who, log)
        if (read := self._terminal_read(command, terminal, default=True)) is not None:
            return self._logged(read, log)
        if (prompted := self._prompted(command, expects)) is not None:
            # A call that answers a prompt needs a shell, as on a real ssh cell.
            return self._logged(prompted, log)
        witnessed = self._witnesses.long_running_path(_outside_subshell(command))
        if witnessed is not None and timeout is None:
            await self._run_until_cancelled(witnessed)
        await self._stop_if_witnessed(command, timeout)
        return self._logged(self._answer(command, timeout, dict(self._state)), log)

    def _refuse(self, terminal: "bool | None") -> None:
        """Refuse the value this host was told to, by name."""
        if terminal is not None and terminal is self.refuses:
            raise terminal_refusal(host=self.name, terminal=terminal, reason="is refused here")

    def _refuse_untypable(self, command) -> None:
        """Refuse a command holding BEL whole, as otto does on a session with a terminal.

        The twisted hosts type it, or refuse it once its first half has run.
        """
        if not isinstance(command, str) or "\x07" not in command:
            return
        if "types-a-control-character" in self._twists:
            return
        if "types-half-of-a-refused-command" in self._twists:
            self._checksum_answer(command)
        raise UntypableCommandError(f"{self.name}: a BEL cannot be typed")

    def _who(self, command, user: "str | None", sudo: bool) -> "CommandResult | None":
        """The who-am-I command's answer as the *user* or ``sudo`` a call named, else as the
        login; ``None`` for another command.

        The call is framed with markers minted for it, as :meth:`_answer`'s is.
        """
        if command != POSIX.whoami_command:
            return None
        SessionMarkers.for_session(session_id=uuid.uuid4().hex[:_SESSION_ID_LEN])
        who = "root" if sudo else user or "fake"
        if "ignores-the-user-named" in self._twists:
            who = "fake"
        return CommandResult(status=Status.Success, output=who, command=command, retcode=0)

    def _terminal_read(
        self, command, terminal: "bool | None", *, default: "bool | None"
    ) -> "CommandResult | None":
        """The bare terminal read's answer under *terminal*, or ``None`` for any other call.

        This is an ``ssh`` cell whose login is not proxied: ``run``'s session has
        a terminal and is left to :meth:`_state_answer` (``None`` *default*, the
        state contract changes its settings); an unset ``exec``'s has one too
        (``True``), as a user's unset ``exec`` does; ``terminal=`` asks for
        either. The twisted host reads the run session's baseline whatever was
        asked.
        """
        if command != POSIX.terminal_read_command:
            return None
        mode = default if terminal is None else terminal
        if mode is None:
            return None
        value = (
            POSIX.terminal_baseline_answer
            if mode or "the-terminal-read-answers-one-value" in self._twists
            else _terminal_contract.UNREAD
        )
        return CommandResult(status=Status.Success, output=value, command=command, retcode=0)

    def _read_twice(self, command, expects) -> "CommandResult | None":
        """A command that offers ``aa`` once or twice and reads twice, answered by *expects*.

        Each offer the pattern matches is answered, as a tuple ``expects``
        answers repeatedly. The twisted hosts refuse a backreference as otto's
        composed pattern does, or answer the first offer only.
        """
        offers = {POSIX.expects_read_twice_command: 1, POSIX.expects_offered_twice_command: 2}
        if command not in offers or not expects:
            return None
        pattern, response = expects[0]
        if "expects-refuses-backreference" in self._twists and "\\1" in pattern:
            raise re.error("cannot refer to an open group", pattern, 19)
        answered = offers[command] if re.search(pattern, "aa") else 0
        if "expects-answers-once-only" in self._twists:
            answered = min(answered, 1)
        typed = response.rstrip("\n")
        first = typed if answered >= 1 else ""
        second = typed if answered >= 2 else ""
        again = "aa\n" * (offers[command] - 1)
        value = f"aa\nr1:{first}\n{again}r2:{second}"
        return CommandResult(status=Status.Success, output=value, command=command, retcode=0)

    async def send(self, text: str) -> None:
        """Type *text*: a line the vocabulary names is answered into the read buffer."""
        command = text.rstrip("\n")
        self._sent.append(f"{_printf(command)}\r\nfake@fake:~$ ")

    async def expect(self, pattern, timeout=None) -> str:
        """The read up to the prompt: every answer typed since the last, or one round behind.

        The twisted hosts read the round before (the waiting prompt first),
        or only the latest round.
        """
        if "expect-one-round-behind" in self._twists:
            self._sent.insert(0, self._waiting)
            self._waiting = self._sent.pop()
        if "expect-drops-earlier-rounds" in self._twists:
            self._sent = self._sent[-1:]
        text = "".join(self._sent)
        self._sent = []
        assert re.compile(pattern).search(text), text
        return text

    def _prompted(self, command, expects) -> "CommandResult | None":
        """The prompting command's answer: its prompt, then the line *expects* typed.

        ``None`` for any other command. The twisted host prints one value
        whatever was typed.
        """
        if isinstance(command, ShellCommand):
            expects = command.expects or expects
            command = command.cmd
        if (read := self._read_twice(command, expects)) is not None:
            return read
        if command != POSIX.prompting_command or not expects:
            return None
        typed = expects[0][1].rstrip("\n")
        if "every-prompt-answers-one-value" in self._twists:
            typed = "otto-cf-one-value"
        value = f"{POSIX.prompt_text}{typed}"
        return CommandResult(status=Status.Success, output=value, command=command, retcode=0)

    def _log_output(self, output: str, mode: LogMode = LogMode.NORMAL) -> None:
        """The real host's output seam, looked up on ``BaseHost`` at call time.

        At call time so a control that patches the seam on the class reaches
        this host as it reaches a real one.
        """
        BaseHost._log_output(self, output, mode)  # type: ignore[arg-type]

    def _logged(self, result: CommandResult, mode: LogMode) -> CommandResult:
        """Log *result*'s lines as a host does, through its seam unless a twist bypasses it."""
        for line in log_lines(result.output):
            if "the-log-bypasses-its-seam" in self._twists:
                if mode is not LogMode.NEVER:
                    _fake_output_logger.info(
                        f"{output_log_prefix(self.name)}{line}",
                        extra={"host": self, "relayed": line},
                    )
            else:
                self._log_output(line, mode)
        return result

    async def _run_until_cancelled(self, witnessed: str) -> None:
        """A witnessed command with no budget: relays its start token, then runs until cancelled.

        A cancel stops it through the real seam the cancel contract's control
        disables, read at call time: ``ShellSession``'s stop, which records
        the witnessed process as stopped when it runs. The session it ran on
        is then closed, so the next one is another shell.
        """
        self._witnesses.record(witnessed, RUNNING)
        self._log_output(STARTED_TOKEN)
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await self._stop_through_the_seam(witnessed)
            raise

    async def _stop_if_witnessed(self, command, timeout) -> None:
        """A witnessed command under a budget outlives it: stop it (:meth:`_stopped_at_budget`)."""
        if timeout is None or not isinstance(command, str):
            return
        witnessed = self._witnesses.long_running_path(_outside_subshell(command))
        if witnessed is not None:
            await self._stopped_at_budget(witnessed)

    async def _stopped_at_budget(self, witnessed: str) -> None:
        """A witnessed command that outlives its budget: stopped through the seam.

        The same seam a cancel takes (:meth:`_run_until_cancelled`), so a control
        that disables it sees the command running after the timeout too.
        """
        self._witnesses.record(witnessed, RUNNING)
        await self._stop_through_the_seam(witnessed)

    async def _stop_through_the_seam(self, witnessed: str) -> None:
        """Stop *witnessed* as a pooled ``exec``'s session is stopped, then close that session.

        ``ShellSession``'s stop, read at call time, on a session the pool
        disposes of; it records the witnessed process stopped when it runs.
        """

        def stopped() -> None:
            self._witnesses.record(witnessed, STOPPED)

        await ShellSession._stop_interrupted_command(
            _FakeShell(stopped), restore=None, disposable=True
        )
        self.session += 1

    def _answer(self, command: str, timeout, state: "dict[str, str]") -> CommandResult:
        # A real session frames the command with markers it minted; the framing
        # control needs an id of this host's to splice its scaffolding from.
        SessionMarkers.for_session(session_id=uuid.uuid4().hex[:_SESSION_ID_LEN])
        if "always-times-out" in self._twists:
            return CommandResult(
                status=Status.Error,
                output=f"Command timed out after {timeout}s; partial output discarded",
                command=command,
                retcode=-1,
                timed_out=True,
            )
        if timeout is not None and (
            command in {POSIX.long_running_command, POSIX.detached_long_running_command}
            or self._witnesses.long_running_path(_outside_subshell(command)) is not None
        ):
            return CommandResult(
                status=Status.Error,
                output=f"Command timed out after {timeout}s",
                command=command,
                retcode=-1,
                timed_out=True,
            )
        if (printed := self._witnesses.answer(command)) is not None:
            if printed and "every-process-reads-stopped" in self._twists:
                printed = STOPPED
            if printed == STOPPED and "every-process-reads-running" in self._twists:
                printed = RUNNING
            return CommandResult(status=Status.Success, output=printed, command=command, retcode=0)
        if "one-exit-code" in self._twists:
            return CommandResult(status=Status.Failed, output="", command=command, retcode=7)
        if "every-command-fails" in self._twists:
            return CommandResult(status=Status.Failed, output="", command=command, retcode=3)
        if "every-command-exits-143" in self._twists:
            return CommandResult(status=Status.Failed, output="", command=command, retcode=143)
        if command == POSIX.signal_lookalike_command:
            # The twisted host reads any status above 128 as a signal death.
            retcode = 15 if "rewrites-a-genuine-143" in self._twists else 143
            return CommandResult(status=Status.Failed, output="", command=command, retcode=retcode)
        case = next((one for one in POSIX.output_cases if one.command == command), None)
        if case is None and _is_state_command(command):
            return CommandResult(
                status=Status.Success,
                output=self._state_answer(command, state),
                command=command,
                retcode=0,
            )
        retcode, value = (
            (case.retcode, case.value)
            if case
            else (self._shell_option(command) or self._honest(command))
        )
        status = Status.Success if retcode == 0 else Status.Failed
        return CommandResult(status=status, output=value, command=command, retcode=retcode)

    def _state_answer(self, command: str, state: "dict[str, str]") -> str:
        """Apply the state words *command* chains, in order, to *state*; return the last read.

        *state* is the run session's own for a ``run`` and a copy for an
        ``exec``. The twisted host answers every read with the state the host
        started in, whatever was set.
        """
        read = ""
        for word in _state_words(command) or []:
            if word == POSIX.run_state_set_command:
                state.update(cwd="/dev", run="run", opts=state["opts"] + "f")
            elif word == POSIX.exec_state_set_command:
                state.update(cwd="/", exec="exec", opts=state["opts"] + "C")
            elif word == POSIX.terminal_change_command:
                state["tty"] = "echo noicanon"
            elif word == POSIX.terminal_read_command:
                read = (
                    POSIX.terminal_baseline_answer
                    if "the-state-read-answers-one-value" in self._twists
                    else state.get("tty", POSIX.terminal_baseline_answer)
                ) or ""
            else:
                shown = (
                    {"cwd": "/home/fake", "run": "unset", "exec": "unset", "opts": ""}
                    if "the-state-read-answers-one-value" in self._twists
                    else state
                )
                read = f"{shown['cwd']}|{shown['run']}|{shown['exec']}|unset|{shown['opts']}|fake"
        return read

    def _stdin_answer(self, command: str) -> "str | None":
        """The value of the stdin words, or ``None`` for any other command.

        The twisted host's command never reads what it is given.
        """
        words = POSIX.stdin_eof_command
        if words is None or command not in (words, _stdin_contract.piped(words)):
            return None
        reads = command != words and "the-command-reads-no-stdin" not in self._twists
        given = "x\n" if reads else ""
        return f"{given}otto-cf-eof"

    def _checksum_answer(self, command: str) -> "str | None":
        """``md5sum``'s answer for the typed checksum command, or ``None`` for any other.

        The twisted host answers one checksum whatever its argument was. A command that
        leaves a mark first (``typed-input-bel``'s) leaves it.
        """
        first, chained, rest = command.partition("; ")
        if chained and (mark := _after(first, POSIX.leave_mark_template)) is not None:
            if "leaves-no-mark" not in self._twists:
                self._files[mark] = b""
            command = rest
        template = POSIX.typed_checksum_template
        assert template is not None
        before, after = template.split("{arg}")
        if not (command.startswith(before) and command.endswith(after)):
            return None
        (argument,) = shlex.split(command[len(before) : len(command) - len(after)])
        if "every-checksum-answers-one-value" in self._twists:
            argument = ""
        return f"{_input_contract.md5_of(argument)}  -"

    def _file_read_answer(self, command: str) -> "tuple[int, str] | None":
        """The two reads of whether a file is at a path, or ``None`` for any other command.

        ``mark_left_template`` (the dry-run mark) and ``regular_file_at_template``
        (the missing-directory instrument). The twisted host answers "no regular
        file" for every path, the host on which the missing-directory control's
        planted file is invisible.
        """
        if (mark := _after(command, POSIX.mark_left_template)) is not None:
            return (0 if mark in self._files else 1), ""
        if (path := _after(command, POSIX.regular_file_at_template)) is not None:
            return (0 if self._reads_present(path) else 1), ""
        return None

    def _reads_present(self, path: str) -> bool:
        """Whether a regular file reads as there; each twist hides one kind of file."""
        if "every-name-reads-absent" in self._twists or path not in self._files:
            return False
        if "an-empty-file-reads-absent" in self._twists and not self._files[path]:
            return False
        return not (
            "a-name-with-no-underscore-reads-absent" in self._twists and "_" not in Path(path).name
        )

    def _path_answer(self, command: str) -> "tuple[int, str] | None":
        """The checksum, place, overwrite and make-dir commands' answers; ``None`` for any other.

        The checksum twist answers the first checksum it read for every file
        that is there.
        """
        if (path := _after(command, POSIX.file_checksum_template)) is not None:
            if path not in self._files:
                return 1, f"md5sum: {path}: No such file or directory"
            checksum = md5_of_bytes(self._files[path])
            if "the-checksum-answers-one-value" in self._twists:
                self._stuck_checksum = self._stuck_checksum or checksum
                checksum = self._stuck_checksum
            return 0, f"{checksum}  {path}"
        if (placed := _filled(command, POSIX.place_file_template)) is not None:
            self._files[placed["path"]] = _from_octal(placed["octal"])
            return 0, ""
        if (changed := _filled(command, POSIX.overwrite_first_byte_template)) is not None:
            held = self._files.get(changed["path"])
            if held is None:
                return 1, ""
            self._files[changed["path"]] = _from_octal(changed["octal"]) + held[1:]
            return 0, ""
        if (made := _after(command, POSIX.make_dir_template)) is not None:
            self._dirs.add(made)
            return 0, ""
        if command == POSIX.login_home_command:
            return 0, self.home
        return self._dir_answer(command)

    def _dir_answer(self, command: str) -> "tuple[int, str] | None":
        """The empty-file, directory-read and directory-removal answers; ``None`` for any other."""
        if (empty := _after(command, POSIX.place_empty_file_template)) is not None:
            self._files[empty] = b""
            return 0, ""
        if (seen := _after(command, POSIX.dir_at_template)) is not None:
            return (0 if seen in (self.home, *self._dirs) else 1), ""
        if (seen := _after(command, POSIX.anything_at_template)) is not None:
            return (0 if seen in (self.home, *self._dirs, *self._files) else 1), ""
        if (gone := _after(command, POSIX.remove_dir_template)) is not None:
            inside = any(key.startswith(f"{gone}/") for key in (*self._files, *self._dirs))
            if "rmdir-succeeds-and-removes-nothing" in self._twists:
                return 0, ""
            if gone not in self._dirs or inside:
                return 1, f"rmdir: failed to remove '{gone}'"
            self._dirs.discard(gone)
            return 0, ""
        return None

    def _printed(self, command: str) -> str:
        """What a ``printf`` prints: its text, one value whatever it is, or the call before's."""
        if "every-printf-answers-one-value" in self._twists:
            return "otto-cf-one-value"
        printed = _printf(command)
        if "answers-the-previous-call" not in self._twists:
            return printed
        late, self._previous_printf = self._previous_printf, printed
        return printed if late is None else late

    def _shell_option(self, command: str) -> "tuple[int, str] | None":
        """The trace's switch and the option letters' read; ``None`` for any other command.

        The twisted host takes the switch and never traces.
        """
        if command == POSIX.trace_on_command:
            self._traced = "set-x-is-ignored" not in self._twists
            return 0, ""
        if command == POSIX.shell_flags_command:
            return 0, "hBx" if self._traced else "hB"
        return None

    def _honest(self, command: str) -> "tuple[int, str]":  # noqa: PLR0911 — one arm per command the vocabulary names
        if command == POSIX.succeeding_command:
            return 0, ""
        if "a-mark-check-gives-no-answer" in self._twists and (
            _after(command, POSIX.mark_left_template) is not None
        ):
            return 2, ""
        if command == POSIX.session_pid_command:
            return 0, str(self.session)
        if (checksum := self._checksum_answer(command)) is not None:
            return 0, checksum
        if (path_answer := self._path_answer(command)) is not None:
            return path_answer
        if command == POSIX.whoami_command:
            return 0, "fake"
        if (stdin := self._stdin_answer(command)) is not None:
            return 0, stdin
        if command == POSIX.failing_command:
            return POSIX.failing_code, ""
        if command == POSIX.sequence_failing_command:
            return POSIX.sequence_failing_code, ""
        if command == POSIX.sentinel_plant_command:
            # The immovable framing host is one whose output never carries a
            # sentinel -- exactly the host on which the framing contract's
            # `leak is None` cannot go red.
            return 0, (
                "clean" if "output-never-carries-a-sentinel" in self._twists else _printf(command)
            )
        if command.startswith("printf "):
            printed, coded, code = command.partition("; (exit ")
            return (int(code.rstrip(")")) if coded else 0), self._printed(printed)
        if command.startswith("stat -c %a "):
            path = command[len("stat -c %a ") :]
            if "the-landed-mode-never-moves" in self._twists:
                return 0, f"{_TRANSFER_MODE:o}"
            if path not in self._files:
                return 1, f"stat: cannot stat '{path}'"
            return 0, f"{self._modes.get(path, 0o644):o}"
        if (mark := _after(command, POSIX.leave_mark_template)) is not None:
            if "the-mark-is-never-left" not in self._twists:
                self._files[mark] = b""
            return 0, ""
        if (read := self._file_read_answer(command)) is not None:
            return read
        if command.startswith("rm "):
            path = _unquoted(command[len("rm ") :])
            if path not in self._files:
                return 1, f"rm: cannot remove '{path}': No such file or directory"
            del self._files[path]
            self._modes.pop(path, None)
            return 0, ""
        raise AssertionError(
            f"a control issued {command!r}, which the POSIX vocabulary does not name -- "
            f"a hard-coded spelling has crept into a control body"
        )

    async def put(
        self,
        src: "list[Path] | Path",
        dest_dir: Path,
        mode=None,
        recursive=False,
        concurrent=True,
    ):
        """Store one file, or a batch of them, through the backend's dispatcher.

        A LIST OR A SINGLE PATH, the way the host protocol takes it, so the
        one-file controls and the batch control drive the same method rather
        than two that could drift apart.

        ROUTED THROUGH ``_file_transfer.dispatch_per_file`` even though this
        fake could just loop: that call IS the seam the batch control wraps,
        and a fake that bypassed it would leave that control's fan-out probe
        measuring nothing while still passing.
        """
        if recursive:
            return self._put_tree(src, dest_dir)
        srcs = list(src) if isinstance(src, list) else [src]
        self.put_dirs.append(dest_dir)
        if (elsewhere := self._a_server_root_put(srcs, dest_dir)) is not None:
            return elsewhere
        resolved_dir = self._remote_dir(dest_dir, put=True)
        if resolved_dir is None:
            if "a-named-home-lands-in-the-scratch-directory" in self._twists:
                for one in srcs:
                    self._files[f"{self.scratch}/{one.name}"] = one.read_bytes()
            return self._a_named_home(srcs, dest_dir)
        dest_dir = resolved_dir
        if "a-put-makes-its-directory" in self._twists and not self._is_a_directory(dest_dir):
            self._dirs.add(str(dest_dir))
            self.put_dirs_made.append(str(dest_dir))
        if mode is not None and not self._file_transfer.supports_mode:
            msg = (
                "this backend refuses every put"
                if "the-refusal-says-one-thing" in self._twists
                else (
                    f"host 'fake': _FakeTransfer has no permission model; cannot apply "
                    f"mode 0o{mode:o}."
                )
            )
            return Result(
                status=Status.Error,
                value={one: Result(status=Status.Error, msg=msg) for one in srcs},
                msg=msg,
            )
        if not self._is_a_directory(dest_dir):
            return self._into_a_missing_dir(srcs, dest_dir)
        first_payload: "bytes | None" = None
        sent: "set[str]" = set()

        async def _store(one: Path) -> Result:
            nonlocal first_payload
            # A REAL SUSPENSION POINT, and it is load-bearing rather than
            # decoration: a real per-file transfer awaits I/O, and the batch
            # control's fan-out probe counts what is IN FLIGHT. A callable that
            # never yields runs start-to-finish the moment it is scheduled, so
            # a dispatcher that ignored its cap entirely would still show a
            # peak of one here and the control's upper bound would be proved by
            # nothing.
            await asyncio.sleep(0)
            landed = str(dest_dir / one.name)
            if (refused := self._a_later_source(landed, sent)) is not None:
                return refused
            payload = one.read_bytes()
            # The twist, and it is deliberately the QUIETEST version of itself:
            # every name of the batch lands, and every one of them carries the
            # FIRST file's bytes -- so only one file really made it across,
            # under a pile of other files' names. The put succeeds, the get
            # succeeds, every name comes back, and the count is right --
            # nothing but reading EACH landed name and comparing it to what was
            # sent under that name can catch it, which is exactly the claim the
            # batch control exists to keep honest. A twist that dropped the
            # later files outright would be caught by `get` reporting an error,
            # and the per-name comparison would then be proved by nothing.
            if "the-first-files-bytes-land-under-every-name" in self._twists:
                payload = first_payload if first_payload is not None else payload
            if first_payload is None:
                first_payload = payload
            self._files[landed] = payload
            if mode is not None:
                self._modes[landed] = mode
            self._report_progress(one, landed, len(payload))
            return Result(status=Status.Success)

        return self._transfer_answer(
            await self._file_transfer.dispatch_per_file(
                srcs, transfer_one=_store, concurrent=concurrent
            )
        )

    def _a_server_root_put(self, srcs: "list[Path]", dest_dir: Path) -> "Result | None":
        """A put to a server whose root is not the host's; ``None`` on any other host.

        One twisted server lands the files under its own root, where no host
        path names them, and reports success; the other refuses the host path,
        which it does not have.
        """
        if "the-server-lands-a-put-under-its-own-root" in self._twists:
            for one in srcs:
                self.server_root_files[f"/server-root{dest_dir}/{one.name}"] = one.read_bytes()
            return aggregate_transfer(per_file={one: Result(status=Status.Success) for one in srcs})
        if "the-server-refuses-every-host-path" in self._twists:
            return self._server_refuses(srcs, dest_dir)
        return None

    @staticmethod
    def _refuse_each(srcs: "list[Path]", msg: str) -> Result:
        """A transfer that refuses every one of *srcs* with *msg*."""
        return aggregate_transfer(
            per_file={one: Result(status=Status.Error, msg=msg) for one in srcs}
        )

    @classmethod
    def _server_refuses(cls, srcs: "list[Path]", where: Path) -> Result:
        """Every one of *srcs* refused, as a server refuses a path it does not have."""
        return cls._refuse_each(srcs, f"550 {where}: No such file or directory")

    def _a_later_source(self, landed: str, sent: "set[str]") -> "Result | None":
        """A refusal for a source whose name an earlier source of the call already took.

        The twisted host lets the later one through, so it replaces the earlier;
        another refuses the earlier and lets the later land.
        """
        if "the-earlier-is-refused-and-the-later-lands" in self._twists:
            if landed in sent:
                return None
            sent.add(landed)
            return Result(status=Status.Error, msg=f"{landed}: refused")
        if landed in sent and "a-later-source-replaces-the-earlier" not in self._twists:
            return Result(status=Status.Error, msg=f"{landed}: a source of that name was sent")
        sent.add(landed)
        return None

    def _remote_dir(self, path: Path, *, put: bool) -> "Path | None":
        """Where a remote *path* is on this host; ``None`` for a ``~name`` it refuses.

        ``~`` is the home. Any other relative path starts from the home, or for
        a put from ``default_dest_dir`` when that is set. The twisted hosts take
        ``~`` as a literal name, or land a relative put in the scratch directory.
        """
        if path.is_absolute():
            return path
        head, *rest = path.parts or (".",)
        if head.startswith("~") and "a-tilde-is-a-literal-directory" not in self._twists:
            return Path(self.home, *rest) if head == "~" else None
        base = Path(self.home)
        if put and str(self.default_dest_dir) not in ("", "."):
            base = base / self.default_dest_dir
        elif put and "relative-lands-in-the-scratch-directory" in self._twists:
            base = self.scratch or base
        return base / path

    @classmethod
    def _a_named_home(cls, srcs: "list[Path]", path: Path) -> Result:
        """The refusal of a remote path that names another login's home."""
        return cls._refuse_each(srcs, f"{path}: a named home is not taken")

    def _is_a_directory(self, dest_dir: Path) -> bool:
        """Whether a put may land in *dest_dir*: a directory this host holds.

        The harness's scratch directory is a real one on the runner (see
        ``test_a_control_passes_when_its_observable_moves_and_fails_when_it_cannot``),
        so it is read off the disk; a directory a recursive put created is in
        ``_dirs``. A path this host holds as a FILE is not a directory.
        """
        key = str(dest_dir)
        return key not in self._files and (
            key in (self.home, *self._dirs) or Path(dest_dir).is_dir()
        )

    def _into_a_missing_dir(self, srcs: "list[Path]", dest_dir: Path) -> Result:
        """A put into a directory that is not there: refused per file -- or, twisted, scp's answer.

        The twist is the defect #1842 found in the scp backend, reproduced: with
        one source and a missing target, scp makes the TARGET the file. So the
        payload lands as a regular file at *dest_dir* itself, and the result
        reports success at ``dest_dir/<name>``, a path that does not exist.
        """
        if "a-put-into-a-missing-dir-lands-as-the-dir" in self._twists:
            per_file = {}
            for one in srcs:
                self._files[str(dest_dir)] = one.read_bytes()
                per_file[one] = Result(status=Status.Success, value=dest_dir / one.name)
            return aggregate_transfer(per_file=per_file)
        return self._refuse_each(srcs, f"{dest_dir}: No such file or directory")

    def _report_progress(self, src: Path, landed: str, total: int) -> None:
        """Drive the progress handler the way ``BaseFileTransfer.put_files`` does.

        ONLY FOR THE ROWS THAT WATCH THE BAR. The real ``put_files`` decides
        this on ``show_progress``; this fake's ``put`` carries no such argument,
        so it takes the decision from its own ``watches_progress`` flag. Without
        the gate the roundtrip and mode rows -- which never read a progress
        event -- each built a real Rich ``Progress`` and a real handler on every
        ``put``. Inert (an unstarted ``Progress`` no-ops in ``refresh``, so
        nothing rendered and no ``Live`` opened) but paid for unconditionally.

        The factory is read from :mod:`otto.host.transfer.progress` AT CALL
        TIME, which is the seam ``test_progress_contract`` patches -- a factory
        captured at import would hand this harness the real Rich handler and the
        control would record nothing.
        """
        if not self._watches_progress or total == 0:
            return
        from otto.host.transfer import progress as _progress

        handler = _progress.make_rich_progress_factory(
            progress=_progress.make_transfer_progress(), host_name="fake"
        )()
        if "progress-jumps-to-the-total" in self._twists:
            # The bug the surface exists for: one 0 -> 100% event, whatever the
            # backend promised.
            handler(str(src), landed, total, total)
            return
        done = 0
        while done < total:
            done = min(done + _FAKE_STRIDE, total)
            handler(str(src), landed, done, total)

    async def get(self, src: "list[Path] | Path", dest_dir: Path, recursive=False, concurrent=True):
        """Write back one landed file, or a batch of them, through the dispatcher."""
        if recursive:
            return self._get_tree(src, dest_dir)
        srcs = list(src) if isinstance(src, list) else [src]
        if self._twists & {
            "the-server-lands-a-put-under-its-own-root",
            "the-server-refuses-every-host-path",
        }:
            return self._server_refuses(srcs, Path(srcs[0]).parent)
        if not dest_dir.is_dir():
            return self._get_into_a_missing_dir(srcs, dest_dir)
        sent: "set[str]" = set()

        async def _fetch(one: Path) -> Result:
            await asyncio.sleep(0)  # see `_store`: the probe counts what is in flight
            if "a-spaced-get-fails" in self._twists and " " in Path(one).name:
                return Result(status=Status.Error, msg=f"no such file: {Path(one).name}")
            if (refused := self._a_later_source(str(dest_dir / Path(one).name), sent)) is not None:
                return refused
            where = self._remote_dir(Path(one), put=False)
            if where is None:
                return Result(status=Status.Error, msg=f"{one}: a named home is not taken")
            if "a-semicolon-runs" in self._twists and ";>" in where.name:
                self._files[f"{self.home}/{where.name.split(';>', 1)[1]}"] = b""
                return Result(status=Status.Error, msg=f"no such file: {where.name}")
            data = self._fetched(where)
            if data is None:
                return Result(status=Status.Error, msg=f"no such file: {one}")
            (dest_dir / Path(one).name).write_bytes(data)
            return Result(status=Status.Success)

        return self._transfer_answer(
            await self._file_transfer.dispatch_per_file(
                srcs, transfer_one=_fetch, concurrent=concurrent
            )
        )

    def _transfer_answer(self, per_file: "dict[Path, Result]") -> Result:
        """The transfer's answer; the twisted host answers the status alone, with no entries."""
        answer = aggregate_transfer(per_file=per_file)
        if "a-transfer-answers-no-entries" in self._twists:
            return Result(status=answer.status, msg=answer.msg)
        return answer

    def _fetched(self, one: Path) -> "bytes | None":
        """The bytes a get of *one* brings; the caching host brings what it brought first."""
        if "get-answers-the-contracts-payload" in self._twists:
            return _PAYLOAD
        data = self._files.get(str(one))
        if "get-answers-the-first-bytes" in self._twists and data is not None:
            data = self._got_first.setdefault(str(one), data)
        return data

    def _get_into_a_missing_dir(self, srcs: "list[Path]", dest_dir: Path) -> Result:
        """The runner's side of :meth:`_into_a_missing_dir`: refused, or the file AS the dir."""
        if "a-put-into-a-missing-dir-lands-as-the-dir" in self._twists:
            per_file = {}
            for one in srcs:
                data = self._files.get(str(one))
                if data is None:
                    per_file[one] = Result(status=Status.Error, msg=f"no such file: {one}")
                    continue
                dest_dir.write_bytes(data)
                per_file[one] = Result(status=Status.Success, value=dest_dir / Path(one).name)
            return aggregate_transfer(per_file=per_file)
        return self._refuse_each(srcs, f"{dest_dir}: No such file or directory")

    def _put_tree(self, src: Path, dest_dir: Path):
        """Store every file AND every directory under *src*, keyed by its landed path."""
        root = dest_dir / src.name
        self._dirs.add(str(root))
        for path in sorted(src.rglob("*")):
            landed = str(root / path.relative_to(src))
            if path.is_dir():
                self._dirs.add(landed)
            else:
                self._files[landed] = path.read_bytes()
        return Result(status=Status.Success, value={src: Result(status=Status.Success)})

    def _get_tree(self, src: Path, dest_dir: Path):
        """Write back what a recursive put stored -- or, twisted, the contract's own tree.

        The twist is the tree-shaped sibling of ``get-answers-the-contracts-payload``:
        a ``get`` that answers the shape the contract asserts against however the
        far side got it, which is the host on which every one of the contract's
        three claims is true whatever was sent.
        """
        back = dest_dir / Path(src).name
        back.mkdir(parents=True, exist_ok=True)
        if "get-answers-the-contracts-tree" in self._twists:
            (back / "sub").mkdir()
            (back / "empty").mkdir()
            (back / "a.bin").write_bytes(_PAYLOAD)
            (back / "sub" / "b.bin").write_bytes(bytes(range(256)))
            return Result(status=Status.Success, value={src: Result(status=Status.Success)})
        prefix = f"{src}/"
        stored = [path for path in self._dirs if path.startswith(prefix)]
        if not (stored or any(path.startswith(prefix) for path in self._files)):
            return Result(status=Status.Error, msg=f"no such directory: {src}")
        for path in sorted(stored):
            (back / path[len(prefix) :]).mkdir(parents=True, exist_ok=True)
        for path, data in sorted(self._files.items()):
            if path.startswith(prefix):
                landed = back / path[len(prefix) :]
                landed.parent.mkdir(parents=True, exist_ok=True)
                landed.write_bytes(data)
        return Result(status=Status.Success, value={src: Result(status=Status.Success)})

    async def rm(self, path: Path, recursive=False, force=False):
        """Remove a landed tree, or the one file at *path*: the recursive cleanups.

        Unasserted by its caller, so it answers Success without claiming
        anything was there -- the file spelling's own "the removal is its
        verification" rule lives in ``rm`` the COMMAND, above, which is what
        the other controls read.
        """
        prefix = f"{path}/"
        for landed in [key for key in self._files if key == str(path) or key.startswith(prefix)]:
            del self._files[landed]
        self._dirs -= {key for key in self._dirs if key == str(path) or key.startswith(prefix)}
        return Result(status=Status.Success)


_fake_output_logger = logging.getLogger("otto.host.host")
"""Where :class:`_FakeHost` relays a command's output, as a host's ``_log_output`` does."""


def _outside_subshell(command: str) -> str:
    """*command* without the cancel contract's form around it (``CANCEL_FORMS``)."""
    for form in _cancel_contract.CANCEL_FORMS.values():
        before, after = form.around.split("{command}")
        if (before or after) and command.startswith(before) and command.endswith(after):
            return without_ignoring(command[len(before) : len(command) - len(after)])
    return command


_PADDING = re.compile(r": a+; (?P<rest>.+)", re.DOTALL)
"""A no-op padded command (the long ``exec`` contract's): what it runs after the padding."""


def _without_padding(command):
    """*command* without a leading padded no-op, which a shell runs as nothing."""
    if isinstance(command, str) and (padded := _PADDING.fullmatch(command)) is not None:
        return padded.group("rest")
    return command


class _FakeShell:
    """What ``ShellSession._stop_interrupted_command`` reads of a session: its recovery."""

    def __init__(self, stopped: "Callable[[], None]") -> None:
        self._stopped = stopped
        self._alive = True
        self._needs_recovery = True

    async def _recover_session(self) -> None:
        self._stopped()


def _state_words(command: str) -> "list[str] | None":
    """The POSIX vocabulary's state words *command* chains with ``; ``, in order; ``None`` if not.

    Matched as whole words from the front, since the state read itself holds ``; ``.
    """
    words = [
        POSIX.run_state_set_command,
        POSIX.exec_state_set_command,
        POSIX.state_read_command,
        POSIX.terminal_change_command,
        POSIX.terminal_read_command,
    ]
    found: list[str] = []
    rest = command
    while rest:
        word = next((one for one in words if one is not None and rest.startswith(one)), None)
        if word is None:
            return None
        found.append(word)
        rest = rest[len(word) :].removeprefix("; ")
    return found


def _is_state_command(command: str) -> bool:
    """Whether *command* is made only of the POSIX vocabulary's state words."""
    return _state_words(command) is not None


def _fake_cell(host: _FakeHost, entry: str = "") -> ResolvedCell:
    """A resolved cell whose host is *host*, whose vocabulary is POSIX, reached by *entry*.

    A unix ``ssh`` cell without a proxied login, which admits every entry; both
    its openers yield *host*.
    """

    @contextlib.asynccontextmanager
    async def opener():
        yield host

    return ResolvedCell(
        cell=Cell("fake", "ssh", "transfer"),
        kind="fake",
        open_host=opener,
        remote_scratch=lambda tmp: tmp,
        vocabulary=POSIX,
        entry=entry,
        family="unix",
        open_shell_host=opener,
        route_facts=RouteFacts(
            venue=HERMETIC,
            host_id="fake",
            host_class="unix",
            path=(),
            command_frame="bash",
            landing_frame="bash",
            login_chain=("fake",),
        ),
    )


#: The second user the identity control's fake cell declares: its ``user=`` road.
_FAKE_OTHER_USER = "fake-other"


def _fake_cell_for(
    surface: str, host: "_FakeHost", entry: str, monkeypatch: pytest.MonkeyPatch
) -> ResolvedCell:
    """:func:`_fake_cell`, with what *surface*'s control needs of the cell beyond it.

    The identity control needs a second user to reach; the application-shell
    control a shell on the fake host
    (:class:`~tests._fixtures.app_shells.RunAnsweredShell`), put where the
    contract module builds its shell.
    """
    resolved = _fake_cell(host, entry)
    if surface == "frame-identity":
        return dataclasses.replace(resolved, switch_user=_FAKE_OTHER_USER)
    if surface == "identity-command":
        # A stand-in second user, as on the runner: the who-am-I judges alone run.
        return dataclasses.replace(
            resolved, switch_user=_FAKE_OTHER_USER, switch_user_stand_in=True
        )
    if surface in ("frame-app-shell", "frame-app-shell-borrowed", "answer-follow-up"):
        monkeypatch.setattr(_frame_app_shell_contract, "shell_on", RunAnsweredShell)
    if surface == "answer-traced-at-open":
        monkeypatch.setattr(_answer_traced_at_open_contract, "traced_opener", _fake_traced_opener)
    return resolved


def _fake_traced_opener(resolved: ResolvedCell):
    """The fake cell's opener, turning the trace on as the real setup hook does."""

    @contextlib.asynccontextmanager
    async def opener():
        async with resolved.open_host() as host:
            await host.run(POSIX.trace_on_command)
            yield host

    return opener


#: The controls this harness drives, by surface. NAMED rather than walked, for
#: the reason ``test_conformance_bed.py``'s ``CONTRACTS`` is: a control that
#: stopped being driven here would be a silent hole, and a hole in the thing
#: that catches vacuous controls is the worst one in this file.
#: ``test_the_harness_drives_every_control_the_tree_declares`` closes it.
CONTROLS = {
    "exec-exit-code": _exec_contract.test_control_the_exit_code_channel_reports_more_than_one_code,
    "exec-framing": _exec_contract.test_control_the_framing_check_sees_planted_pollution,
    "exec-output-exact": _output_contract.test_the_output_comparison_sees_one_added_space,
    "frame-output": (
        _frame_contract.test_control_a_frame_in_output_is_refused_and_seen_in_every_sink
    ),
    "frame-session": (
        _frame_session_contract.test_control_a_frame_in_a_named_session_is_refused_and_seen_in_every_sink
    ),
    "frame-identity": (
        _frame_identity_contract.test_control_a_frame_printed_as_another_user_is_refused_and_seen_in_every_sink
    ),
    "frame-app-shell": (
        _frame_app_shell_contract.test_control_a_frame_in_an_application_shell_is_refused_and_seen_in_every_sink
    ),
    "frame-app-shell-borrowed": (
        _frame_app_shell_contract.test_control_a_frame_in_a_borrowed_sessions_shell_is_refused_and_seen_in_every_sink
    ),
    "exec-failure-in-sequence": (
        _exec_contract.test_control_a_succeeding_sequence_is_not_reported_as_failed
    ),
    "exec-signal-exit": (
        _signal_contract.test_control_143_is_reported_as_143_and_an_ordinary_command_as_success
    ),
    "exec-isolated": _state_contract.test_control_state_set_inside_one_exec_is_seen_by_that_exec,
    "run-after-exec": _state_contract.test_control_a_run_whose_state_moved_is_refused,
    "run-keeps-state": (
        _state_contract.test_control_a_run_that_sets_nothing_reads_the_same_and_one_that_sets_reads_it
    ),
    "exec-stdin": _stdin_contract.test_control_input_given_to_the_command_is_read,
    "exec-concurrent": _concurrency_contract.test_control_swapped_results_are_reported,
    "exec-cancel": _cancel_contract.test_control_with_the_stop_disabled_the_command_is_seen_running,
    "exec-log": _log_contract.test_control_a_log_that_drops_blank_lines_is_refused,
    "exec-dry-run": _dry_run_contract.test_control_a_command_issued_live_leaves_its_mark,
    "exec-options": _options_contract.test_control_an_answer_otto_did_not_type_is_refused,
    "typed-input": _input_contract.test_control_the_checksum_comparison_sees_one_changed_byte,
    "typed-input-bel": _input_contract.test_control_a_command_that_was_typed_in_part_is_seen,
    "terminal-switch": (
        _terminal_contract.test_control_the_mode_reading_tells_a_terminal_from_none
    ),
    "terminal-switch-keeps-default": (
        _terminal_contract.test_control_a_default_session_that_changed_is_refused
    ),
    "transfer-roundtrip": (
        _transfer_contract.test_control_the_roundtrip_comparison_rejects_a_corrupted_byte
    ),
    "transfer-mode": (
        _transfer_contract.test_control_the_landed_mode_follows_the_mode_that_was_asked_for
    ),
    "transfer-progress": (_progress_contract.test_control_the_instrument_refuses_a_bar_that_jumps),
    "transfer-recursive": (
        _transfer_contract.test_control_the_tree_that_comes_back_is_the_tree_that_was_sent
    ),
    "transfer-concurrent": (
        _transfer_contract.test_control_the_batch_that_comes_back_is_the_batch_that_was_sent
    ),
    "transfer-missing-dir": (
        _transfer_contract.test_control_a_file_landed_as_the_directory_is_refused
    ),
    "transfer-path-checksum": _path_contract.test_control_a_byte_changed_on_one_side_is_refused,
    "transfer-path-space": _path_contract.test_control_a_file_of_half_the_name_is_refused,
    "transfer-path-duplicate": _path_contract.test_control_the_first_file_replaced_is_refused,
    "transfer-path-relative": (
        _path_home_contract.test_control_a_file_in_another_directory_is_refused
    ),
    "transfer-path-tilde": (
        _path_home_contract.test_control_a_tilde_file_in_another_directory_is_refused
    ),
    "transfer-path-named-home": _path_home_contract.test_control_a_named_home_that_lands_is_refused,
    "transfer-path-semicolon": _path_home_contract.test_control_a_canary_created_is_refused,
    "timeout": (
        _timeout_contract.test_control_a_command_inside_its_budget_is_not_reported_as_timed_out
    ),
    "answer-follow-up": _answer_contract.test_control_an_earlier_answer_is_refused,
    "failure-long-exec": _long_exec_contract.test_control_a_lost_connection_is_refused,
    "identity-command": (
        _identity_command_contract.test_control_a_wrong_user_or_a_readable_file_is_refused
    ),
    "failure-container-stop": (
        _container_stop_contract.test_control_with_the_stop_disabled_the_command_is_seen_running
    ),
    "answer-traced-prior": (
        _answer_traced_contract.test_control_a_wrong_code_a_missing_token_or_a_frame_line_is_refused
    ),
    "answer-traced-at-open": (
        _answer_traced_at_open_contract.test_control_a_shell_traced_through_the_hook_is_seen
    ),
    "answer-first-expect": _answer_expect_contract.test_control_a_round_behind_is_refused,
    "answer-backreference": (
        _answer_backreference_contract.test_control_an_answer_sent_twice_is_refused
    ),
}

#: ``(case name, surface, twists, mode support, must pass)``. Every surface
#: appears at least once in each direction; ``transfer-mode`` appears twice in
#: each, because its two arms are different observables -- a landed mode on a
#: backend that carries one, and a REFUSAL on a backend that does not.
#:
#: DATA AND NEVER A CALLABLE, the rule ``tests/conformance/_vocabulary.py``
#: states for its own table: a row that could build its own host could quietly
#: build a different one from the one it is named for, and the name is what a
#: reader trusts when a row goes red.
HOST_CASES = [
    ("exit-code moves", "exec-exit-code", (), True, True),
    ("exit-code frozen", "exec-exit-code", ("one-exit-code",), True, False),
    ("sentinel survives", "exec-framing", (), True, True),
    (
        "sentinel never arrives",
        "exec-framing",
        ("output-never-carries-a-sentinel",),
        True,
        False,
    ),
    ("a printed minted marker is refused", "frame-output", (), True, True),
    (
        "the output plant never prints the marker",
        "frame-output",
        ("every-printf-answers-one-value",),
        True,
        False,
    ),
    ("a session's printed minted marker is refused", "frame-session", (), True, True),
    (
        "the session plant never prints the marker",
        "frame-session",
        ("every-printf-answers-one-value",),
        True,
        False,
    ),
    ("a marker printed as another user is refused", "frame-identity", (), True, True),
    (
        "the plant as another user never prints the marker",
        "frame-identity",
        ("every-printf-answers-one-value",),
        True,
        False,
    ),
    ("an application shell's printed marker is refused", "frame-app-shell", (), True, True),
    (
        "the application shell's plant never prints the marker",
        "frame-app-shell",
        ("every-printf-answers-one-value",),
        True,
        False,
    ),
    ("a borrowed session's shell is judged alike", "frame-app-shell-borrowed", (), True, True),
    (
        "the borrowed shell's plant never prints the marker",
        "frame-app-shell-borrowed",
        ("every-printf-answers-one-value",),
        True,
        False,
    ),
    ("the honest output matches", "exec-output-exact", (), True, True),
    ("no command answers honestly", "exec-output-exact", ("every-command-fails",), True, False),
    ("aggregate discriminates", "exec-failure-in-sequence", (), True, True),
    (
        "aggregate always fails",
        "exec-failure-in-sequence",
        ("every-command-fails",),
        True,
        False,
    ),
    ("143 and 0 both reach the caller", "exec-signal-exit", (), True, True),
    ("every command exits 143", "exec-signal-exit", ("every-command-exits-143",), True, False),
    ("a genuine 143 is rewritten", "exec-signal-exit", ("rewrites-a-genuine-143",), True, False),
    ("an exec reads the state it set", "exec-isolated", (), True, True),
    (
        "the state read never moves, for exec",
        "exec-isolated",
        ("the-state-read-answers-one-value",),
        True,
        False,
    ),
    ("a run whose state moved is refused", "run-after-exec", (), True, True),
    (
        "the state read never moves, after an exec",
        "run-after-exec",
        ("the-state-read-answers-one-value",),
        True,
        False,
    ),
    ("a run reads the state it set", "run-keeps-state", (), True, True),
    (
        "the state read never moves, for run",
        "run-keeps-state",
        ("the-state-read-answers-one-value",),
        True,
        False,
    ),
    ("a command reads the input it is given", "exec-stdin", (), True, True),
    (
        "the command reads nothing it is given",
        "exec-stdin",
        ("the-command-reads-no-stdin",),
        True,
        False,
    ),
    ("each call reads its own answer", "exec-concurrent", (), True, True),
    (
        "every command answers one value",
        "exec-concurrent",
        ("every-printf-answers-one-value",),
        True,
        False,
    ),
    ("a cancel with the stop disabled leaves the command running", "exec-cancel", (), True, True),
    (
        "every process reads stopped, also after a cancel",
        "exec-cancel",
        ("every-process-reads-stopped",),
        True,
        False,
    ),
    ("a log that drops blank lines is refused", "exec-log", (), True, True),
    (
        "the log bypasses the output seam",
        "exec-log",
        ("the-log-bypasses-its-seam",),
        True,
        False,
    ),
    ("a command issued live leaves its mark", "exec-dry-run", (), True, True),
    (
        "no command leaves a mark",
        "exec-dry-run",
        ("the-mark-is-never-left",),
        True,
        False,
    ),
    ("the prompt is answered with what otto typed", "exec-options", (), True, True),
    (
        "every prompt answers one value",
        "exec-options",
        ("every-prompt-answers-one-value",),
        True,
        False,
    ),
    ("the checksum follows the bytes typed", "typed-input", (), True, True),
    (
        "every checksum answers one value",
        "typed-input",
        ("every-checksum-answers-one-value",),
        True,
        False,
    ),
    ("a marked command that ran is seen", "typed-input-bel", (), True, True),
    ("the mark never shows", "typed-input-bel", ("leaves-no-mark",), True, False),
    (
        "no mark check gives an answer",
        "typed-input-bel",
        ("a-mark-check-gives-no-answer",),
        True,
        False,
    ),
    ("the terminal read follows the mode asked for", "terminal-switch", (), True, True),
    (
        "every terminal read answers one value",
        "terminal-switch",
        ("the-terminal-read-answers-one-value",),
        True,
        False,
    ),
    ("the default session is read again", "terminal-switch-keeps-default", (), True, True),
    (
        "the default session's read never moves",
        "terminal-switch-keeps-default",
        ("the-terminal-read-answers-one-value",),
        True,
        False,
    ),
    ("get reads the far side", "transfer-roundtrip", (), True, True),
    (
        "get answers a constant",
        "transfer-roundtrip",
        ("get-answers-the-contracts-payload",),
        True,
        False,
    ),
    ("mode follows the request", "transfer-mode", (), True, True),
    ("mode never moves", "transfer-mode", ("the-landed-mode-never-moves",), True, False),
    ("refusal reads the mode", "transfer-mode", (), False, True),
    ("refusal is a constant", "transfer-mode", ("the-refusal-says-one-thing",), False, False),
    ("the bar tracks the bytes", "transfer-progress", (), True, True),
    (
        "the bar jumps to 100%",
        "transfer-progress",
        ("progress-jumps-to-the-total",),
        True,
        False,
    ),
    ("get -r reads the far side", "transfer-recursive", (), True, True),
    (
        "get -r answers a constant tree",
        "transfer-recursive",
        ("get-answers-the-contracts-tree",),
        True,
        False,
    ),
    ("every file of a batch lands", "transfer-concurrent", (), True, True),
    (
        "the first file's bytes under every name",
        "transfer-concurrent",
        ("the-first-files-bytes-land-under-every-name",),
        True,
        False,
    ),
    ("a file planted as the directory is refused", "transfer-missing-dir", (), True, True),
    (
        "no path ever reads as a regular file",
        "transfer-missing-dir",
        ("every-name-reads-absent",),
        True,
        False,
    ),
    (
        "the read-back finds the payload at any path",
        "transfer-missing-dir",
        ("get-answers-the-contracts-payload",),
        True,
        False,
    ),
    (
        "a put into a missing dir lands as the dir",
        "transfer-missing-dir",
        ("a-put-into-a-missing-dir-lands-as-the-dir",),
        True,
        True,
    ),
    ("each half reads its own side", "transfer-path-checksum", (), True, True),
    (
        "the host's checksum never moves",
        "transfer-path-checksum",
        ("the-checksum-answers-one-value",),
        True,
        False,
    ),
    (
        "a get answers a cached copy",
        "transfer-path-checksum",
        ("get-answers-the-first-bytes",),
        True,
        False,
    ),
    ("a file at half the name is refused", "transfer-path-space", (), True, True),
    ("the half is never seen", "transfer-path-space", ("every-name-reads-absent",), True, False),
    (
        "the second half is never seen",
        "transfer-path-space",
        ("a-name-with-no-underscore-reads-absent",),
        True,
        False,
    ),
    ("a replaced first file is refused", "transfer-path-duplicate", (), True, True),
    (
        "the replaced file is never seen",
        "transfer-path-duplicate",
        ("the-checksum-answers-one-value",),
        True,
        False,
    ),
    ("a file only in the home is taken", "transfer-path-relative", (), True, True),
    (
        "the other directory is never seen",
        "transfer-path-relative",
        ("every-name-reads-absent",),
        True,
        False,
    ),
    ("a file only in the home is taken, for a tilde", "transfer-path-tilde", (), True, True),
    (
        "the other directory is never seen, for a tilde",
        "transfer-path-tilde",
        ("every-name-reads-absent",),
        True,
        False,
    ),
    ("a refusal that left nothing is taken", "transfer-path-named-home", (), True, True),
    (
        "a landed file is never seen",
        "transfer-path-named-home",
        ("every-name-reads-absent",),
        True,
        False,
    ),
    ("no canary is taken", "transfer-path-semicolon", (), True, True),
    (
        "an empty canary is never seen",
        "transfer-path-semicolon",
        ("an-empty-file-reads-absent",),
        True,
        False,
    ),
    (
        "a canary is never seen",
        "transfer-path-semicolon",
        ("every-name-reads-absent",),
        True,
        False,
    ),
    ("the long-exec judges refuse each planted fault", "failure-long-exec", (), True, True),
    ("a command named for a user answers that user", "identity-command", (), True, True),
    (
        "every call answers as the login",
        "identity-command",
        ("ignores-the-user-named",),
        True,
        False,
    ),
    (
        "the long-exec host answers the previous call",
        "failure-long-exec",
        ("answers-the-previous-call",),
        True,
        False,
    ),
    (
        "a container stop disabled leaves the command running",
        "failure-container-stop",
        (),
        True,
        True,
    ),
    (
        "every container process reads stopped",
        "failure-container-stop",
        ("every-process-reads-stopped",),
        True,
        False,
    ),
    (
        "every container process reads running",
        "failure-container-stop",
        ("every-process-reads-running",),
        True,
        False,
    ),
    ("a follow-up reads its own call", "answer-follow-up", (), True, True),
    (
        "the host answers the previous call",
        "answer-follow-up",
        ("answers-the-previous-call",),
        True,
        False,
    ),
    ("the traced judges refuse each planted fault", "answer-traced-prior", (), True, True),
    (
        "no call answers its own token",
        "answer-traced-prior",
        ("every-printf-answers-one-value",),
        True,
        False,
    ),
    ("the hook traces the shell", "answer-traced-at-open", (), True, True),
    ("the shell ignores the trace", "answer-traced-at-open", ("set-x-is-ignored",), True, False),
    ("a round holding the one before is refused", "answer-first-expect", (), True, True),
    (
        "every read holds only the latest round",
        "answer-first-expect",
        ("expect-drops-earlier-rounds",),
        True,
        False,
    ),
    ("an answer sent twice is refused", "answer-backreference", (), True, True),
    (
        "every offer is answered once at most",
        "answer-backreference",
        ("expects-answers-once-only",),
        True,
        False,
    ),
    ("budget is respected", "timeout", (), True, True),
    ("everything times out", "timeout", ("always-times-out",), True, False),
    ("every process reads stopped", "timeout", ("every-process-reads-stopped",), True, False),
]


@pytest.mark.parametrize("line", ["[x]", "a [/b] c", "\\[y]", ""])
def test_the_log_reader_returns_a_line_as_the_program_wrote_it(line):
    """A bracket the logger escaped comes back from ``logged_lines`` as the program wrote it."""
    host = _FakeHost()
    with logged_lines(host) as logged:  # type: ignore[arg-type]
        host._log_output(line)
        host._log_output(line, LogMode.NEVER)
    assert logged == [line]


def test_every_output_arm_holds_a_case_with_a_blank_line_for_the_log_control():
    """The log control's stimulus exists on every arm ``arm_cases`` can select, hostless.

    The POSIX table (as written, and as a console that does not escape 0xFF
    carries it) and every recorded Zephyr guest's cases (``help`` on each, and
    ``devmem`` too on the 3.7 guests).
    """
    from tests.conformance._vocabulary import ZEPHYR_SHELLS, OutputArm

    selections = {
        "posix": _output_cases.arm_cases(POSIX, None),
        "posix-unescaped-iac": _output_cases.arm_cases(POSIX, {"unescaped": "0xFF"}),
        **{el: _output_cases.arm_cases(ZEPHYR_SHELLS[el], None) for el in ZEPHYR_SHELLS},
    }
    assert len(selections) > 2
    assert selections["posix-unescaped-iac"].arm is OutputArm.UNESCAPED_IAC
    for name, chosen in selections.items():
        assert any(_log_contract._has_blank_line(case) for case in chosen.cases), name


#: The controls this harness cannot drive on a fake host, each with where both of
#: its directions are proved instead. A ``login``'s control runs otto in a child
#: process on a pseudo-terminal and passes only by the item's frame verdict
#: finding its marker on that terminal and in that ``session.log``; no fake host
#: stands in for either. Its failing direction is also driven through the real
#: capture, on a child that records a planted id and never prints it.
#: A transfer identity control needs a device whose put and get obey file permissions,
#: which the fake host here does not model; its own unit file models one. A put placement
#: control needs one with inodes, links and running programs; so does its own unit file.
#: A named user's relative path control needs one with accounts and their homes; so does
#: its own.
NOT_DRIVEN_HERE = {
    "identity-login": (
        "tests/unit/test_conformance_identity_login.py",
        (
            "test_the_honest_login_passes_every_judge",
            "test_an_honest_prompt_passes",
            "test_each_judge_refuses_a_wrong_value",
        ),
    ),
    "identity-login-library": (
        "tests/unit/test_conformance_identity_login_library.py",
        (
            "test_each_item_s_control_passes_on_an_honest_login",
            "test_each_judge_made_lax_lets_its_wrong_offers_through_the_control",
        ),
    ),
    "identity-login-library-as-user": (
        "tests/unit/test_conformance_identity_login_library.py",
        (
            "test_each_item_s_control_passes_on_an_honest_login",
            "test_each_judge_made_lax_lets_its_wrong_offers_through_the_control",
        ),
    ),
    "identity-command-root-refused": (
        "tests/unit/test_conformance_bed.py",
        (
            "test_the_control_of_root_s_refusal_passes_where_otto_refuses_root",
            "test_the_control_catches_a_refusal_judge_that_reads_the_class_alone",
        ),
    ),
    "identity-transfer": (
        "tests/unit/test_conformance_identity_transfer.py",
        (
            "test_the_control_passes_on_an_honest_device",
            "test_each_judge_made_lax_lets_its_wrong_offers_through_the_control",
        ),
    ),
    "identity-transfer-console-refused": (
        "tests/unit/test_conformance_identity_transfer.py",
        (
            "test_the_console_control_passes_whether_the_block_is_broken_or_not",
            "test_each_judge_made_lax_lets_its_wrong_offers_through_the_control",
        ),
    ),
    "put-placement": (
        "tests/unit/test_conformance_put_placement.py",
        (
            "test_the_control_passes_on_each_honest_device",
            "test_each_wrong_offer_is_refused_by_the_judge_it_names",
        ),
    ),
    "transfer-path-relative-user": (
        "tests/unit/test_conformance_path_home_user.py",
        (
            "test_the_control_passes_on_an_honest_device",
            "test_each_judge_made_lax_lets_its_wrong_offers_through_the_control",
        ),
    ),
    "transfer-path-relative-user-console-refused": (
        "tests/unit/test_conformance_path_home_user.py",
        (
            "test_on_a_console_a_refusal_inside_as_user_passes",
            "test_the_control_plants_the_refused_form_on_a_console",
        ),
    ),
    "login-frame": (
        "tests/unit/test_conformance_frame_protocol.py",
        (
            "test_a_login_control_passes_when_its_marker_is_in_both_login_places",
            "test_a_login_control_missing_a_login_place_fails_naming_it",
            "test_a_login_control_whose_child_never_printed_its_marker_fails_naming_both_places",
        ),
    ),
}


def test_every_control_not_driven_here_names_tests_that_exist():
    """Each :data:`NOT_DRIVEN_HERE` entry's file holds the tests that prove its two directions."""
    for surface, (path, names) in NOT_DRIVEN_HERE.items():
        tree = ast.parse((CHECKOUT_ROOT / path).read_text())
        defined = {
            node.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        missing = [name for name in names if name not in defined]
        assert not missing, f"{surface}: {path} has no {missing}"


def test_the_harness_drives_every_control_the_tree_declares():
    """A control missing from :data:`CONTROLS` is a control nothing proves meaningful.

    Unless :data:`NOT_DRIVEN_HERE` names it and where it is proved instead.
    """
    assert not set(CONTROLS) & set(NOT_DRIVEN_HERE)
    assert sorted([*CONTROLS, *NOT_DRIVEN_HERE]) == sorted(
        control.surface for control in discover_controls()
    )
    named = {f"{fn.__module__.replace('.', '/')}.py::{fn.__name__}" for fn in CONTROLS.values()}
    named |= {positive_control_for(surface) for surface in NOT_DRIVEN_HERE}
    assert named == {control.nodeid for control in discover_controls()}
    assert sorted({surface for _, surface, _, _, _ in HOST_CASES}) == sorted(CONTROLS)
    for surface in CONTROLS:
        directions = {passes for _, named, _, _, passes in HOST_CASES if named == surface}
        assert directions == {True, False}, (
            f"{surface} is driven only in the {directions} direction, so its case proves "
            f"either that the control can pass or that it can fail, never both"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "surface", "twists", "mode_support", "must_pass"),
    HOST_CASES,
    ids=[case for case, _, _, _, _ in HOST_CASES],
)
async def test_a_control_passes_when_its_observable_moves_and_fails_when_it_cannot(
    case, surface, twists, mode_support, must_pass, tmp_path, monkeypatch, own_entries
):
    """Each control, driven both ways. THE VACUOUS-CONTROL CATCHER.

    A control edited to ``assert True`` passes the immovable row, which is
    what turns that row red; a control edited to ``assert False`` fails the
    moving row. Neither mutation is caught by any guard above, because both
    leave a well-formed, correctly-parametrized, really-collected nodeid.
    """
    remote = tmp_path / "remote"
    remote.mkdir()
    control = CONTROLS[surface]
    own_entries(_FAKE_EXPECTED + ("" if mode_support else _FAKE_REFUSED_MODE))
    # A command control runs once per entry its own marker declares, as it does
    # in a real run; a transfer control is entry-less.
    for entry in entries_declared(positive_control_for(surface)) or [""]:
        # `watches_progress` is read off the row's own surface rather than added as
        # a sixth column: every `transfer-progress` row watches the bar and no
        # other row does, so a column would be a restatement of `surface` that can
        # drift from it. Same derivation as the `kwargs` branch below.
        resolved = _fake_cell_for(
            surface,
            _FakeHost(
                *twists, mode_support=mode_support, watches_progress=surface == "transfer-progress"
            ),
            entry,
            monkeypatch,
        )
        kwargs = {"resolved_cell": resolved}
        if surface.startswith("transfer-"):
            kwargs |= {"remote_scratch": remote, "tmp_path": tmp_path, "worker_id": "master"}
        elif surface == "identity-command":
            kwargs["remote_scratch"] = remote

        if must_pass:
            await control(**kwargs)
            continue
        with pytest.raises(AssertionError):
            await control(**kwargs)


#: The controls whose item asks for one ``terminal`` value, and the entries a container has.
_REFUSED_VALUES = [
    ("frame-output", RUN, False),
    ("frame-output", EXEC, True),
    ("frame-session", "session", False),
    ("terminal-switch", RUN, False),
    ("terminal-switch", EXEC, True),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("surface", "entry", "value"), _REFUSED_VALUES)
@pytest.mark.parametrize(
    "judge", ["honest", "takes-any-answer", "takes-any-error", "takes-any-refusal"]
)
async def test_the_control_of_a_refused_value_fails_when_the_refusals_judge_is_lax(
    surface, entry, value, judge, monkeypatch, own_entries
):
    """Where a value is owed a refusal, the control proves the refusal's judge, not a mode's.

    With the judge made to pass whatever came back, the control must fail: it handed the
    judge a call the host accepted, and a refusal that names the other value. A judge that
    fails for another reason is no proof either.
    """

    async def lax(call, resolved):
        try:
            await call
        except UnsupportedOptionError:
            return
        if judge == "takes-any-refusal":
            raise AssertionError("it was not refused")
        if judge == "takes-any-error":
            raise AssertionError("something else")

    if judge != "honest":
        monkeypatch.setattr(_terminals, "assert_refused_by_name", lax)
    host = _FakeHost()
    host.refuses = value
    own_entries(
        f"[[{surface}.refuses]]\nsays = 'the value is refused'\nwhere = {{}}\n"
        "parts = ['item']\nclass = 'UnsupportedOptionError'"
    )
    resolved = dataclasses.replace(
        _fake_cell(host, entry), family=CONTAINER, terminal=value, open_shell_host=None
    )
    if judge == "honest":
        await CONTROLS[surface](resolved_cell=resolved)
        return
    with pytest.raises(AssertionError, match="should have refused"):
        await CONTROLS[surface](resolved_cell=resolved)


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", [RUN, EXEC])
@pytest.mark.parametrize("value", [True, False])
async def test_the_terminal_control_proves_each_explicit_value(entry, value):
    """Each value's own item: the other mode's answer is refused, and a read that never moves."""
    control = CONTROLS["terminal-switch"]
    for twists, passes in (((), True), (("the-terminal-read-answers-one-value",), False)):
        resolved = dataclasses.replace(_fake_cell(_FakeHost(*twists), entry), terminal=value)
        if passes:
            await control(resolved_cell=resolved)
            continue
        with pytest.raises(AssertionError):
            await control(resolved_cell=resolved)


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", [RUN, EXEC])
@pytest.mark.parametrize(
    ("twists", "terminal", "seen"),
    [
        ((), True, None),
        (("types-a-control-character",), True, "was not refused"),
        (("types-half-of-a-refused-command",), True, "part of the refused command was typed"),
        (("a-mark-check-gives-no-answer",), True, "gave no answer"),
        (("types-a-control-character",), False, None),
        ((), False, "cannot be typed"),
        (
            ("types-a-control-character", "every-checksum-answers-one-value"),
            False,
            "did not arrive intact",
        ),
    ],
)
async def test_a_bel_is_refused_whole_on_a_terminal_and_arrives_without_one(
    entry, twists, terminal, seen, own_entries
):
    """The contract on each kind of session, on an honest host and on each wrong one."""
    own_entries(_FAKE_EXPECTED)
    resolved = _fake_cell(_FakeHost(*twists), entry)
    if not terminal:
        resolved = dataclasses.replace(
            resolved, family=LOCAL_FAMILY, cell=Cell("fake", "local", "transfer")
        )
    contract = (
        _input_contract.test_a_command_holding_a_control_character_arrives_or_is_refused_whole
    )
    if seen is None:
        await contract(resolved)
        return
    with pytest.raises((AssertionError, UntypableCommandError), match=seen):
        await contract(resolved)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("surface", "module"),
    [
        ("frame-output", _frame_contract),
        ("frame-session", _frame_session_contract),
        ("frame-identity", _frame_identity_contract),
        ("frame-app-shell", _frame_app_shell_contract),
        ("frame-app-shell-borrowed", _frame_app_shell_contract),
    ],
)
async def test_a_frame_control_whose_value_check_accepts_a_splice_fails(
    surface, module, monkeypatch
):
    """Each frame control's spliced-marker half is what fails when its judgment stops refusing.

    ``refusal_of`` (``clean``'s judgment, keeping nothing) is replaced in the frame
    helpers alone, so the control's other
    halves (its exact one-line answer and its printed marker, judged through
    ``issue``) still pass; only the splice can turn it red.
    """
    from tests.conformance import _frame_stimuli

    monkeypatch.setattr(_frame_stimuli, "refusal_of", lambda result, resolved, command: None)
    control = CONTROLS[surface]
    for entry in entries_declared(positive_control_for(surface)):
        with pytest.raises(AssertionError, match="spliced in was accepted"):
            await control(resolved_cell=_fake_cell_for(surface, _FakeHost(), entry, monkeypatch))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("twists", "must_pass"),
    [((), True), (("a-put-into-a-missing-dir-lands-as-the-dir",), False)],
    ids=["a refusing host", "scp's defect"],
)
async def test_the_missing_dir_contract_fails_on_the_scp_defect_and_passes_a_refusal(
    twists, must_pass, tmp_path
):
    """The ``transfer-missing-dir`` CONTRACT, driven on the fake both ways (#1842).

    The control table above proves the instrument can go red; this proves the
    contract goes red on the very defect it was written for, hermetically --
    the twisted host lands the payload AS the missing directory and reports
    success at ``dir/<name>``, the way the scp backend did on both sides --
    and stays green on a host that refuses the transfer.
    """
    remote = tmp_path / "remote"
    remote.mkdir()
    local = tmp_path / "local"
    local.mkdir()
    kwargs = {
        "resolved_cell": _fake_cell(_FakeHost(*twists)),
        "remote_scratch": remote,
        "tmp_path": local,
        "worker_id": "master",
    }
    contract = _transfer_contract.test_put_and_get_into_a_missing_directory_tell_the_truth
    if must_pass:
        await contract(**kwargs)
        return
    with pytest.raises(AssertionError, match="landing"):
        await contract(**kwargs)


_DUPLICATE_PARTS = (
    "put-concurrent",
    "put-serial-earlier-kept",
    "put-serial-later-refused",
    "get-concurrent",
    "get-serial-earlier-kept",
    "get-serial-later-refused",
)
"""The six parts a later source that replaces an earlier one breaks, by the contract's judges."""

_PATH_CONTRACTS = {
    "checksum": _path_contract.test_each_half_of_a_transfer_is_the_source,
    "space": _path_contract.test_a_name_with_a_space_is_one_file,
    "duplicate": _path_contract.test_two_sources_with_one_name_do_not_replace_each_other,
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("contract", "twists", "failed"),
    [
        ("checksum", (), None),
        ("space", (), None),
        ("duplicate", (), None),
        ("space", ("a-spaced-get-fails",), ("get",)),
        ("duplicate", ("a-later-source-replaces-the-earlier",), _DUPLICATE_PARTS),
        (
            "duplicate",
            ("a-transfer-answers-no-entries",),
            (
                "put-concurrent-entries",
                "put-serial-entries",
                "get-concurrent-entries",
                "get-serial-entries",
            ),
        ),
        ("duplicate", ("rmdir-succeeds-and-removes-nothing",), ("left-clean",)),
        (
            "duplicate",
            ("the-earlier-is-refused-and-the-later-lands",),
            (
                "put-concurrent",
                "put-serial-later-refused",
                "put-serial-bytes",
                "get-concurrent",
                "get-serial-later-refused",
                "get-serial-bytes",
            ),
        ),
    ],
    ids=[
        "checksum on an honest host",
        "space on an honest host",
        "duplicate on an honest host",
        "space where a spaced get fails",
        "duplicate where a later source replaces the earlier",
        "duplicate where a transfer answers no entries",
        "duplicate where a directory removal removes nothing",
        "duplicate where the earlier is refused and the later lands",
    ],
)
async def test_a_path_contract_fails_as_exactly_the_parts_a_break_reaches(
    contract, twists, failed, tmp_path
):
    """Each path contract passes an honest host and fails a broken one with the exact parts' class.

    The class is what an expected failure is bounded by, so a break of one
    part must not raise the class of another set.
    """
    remote = tmp_path / "remote"
    remote.mkdir()
    local = tmp_path / "local"
    local.mkdir()
    host = _FakeHost(*twists)
    kwargs = {
        "resolved_cell": _fake_cell(host),
        "remote_scratch": remote,
        "tmp_path": local,
        "worker_id": "gw10",
    }
    if failed is None:
        await _PATH_CONTRACTS[contract](**kwargs)
    else:
        with pytest.raises(AssertionError) as caught:
            await _PATH_CONTRACTS[contract](**kwargs)
        assert type(caught.value) is parts_failed(*failed), caught.value
        if set(twists) & {"a-transfer-answers-no-entries", "rmdir-succeeds-and-removes-nothing"}:
            assert not set(failed) & set(_DUPLICATE_PARTS), (
                f"{twists} fails a part of the known break"
            )
        if "the-earlier-is-refused-and-the-later-lands" in twists:
            assert type(caught.value) is not parts_failed(*_DUPLICATE_PARTS)
    assert host._files == {}, sorted(host._files)
    if "rmdir-succeeds-and-removes-nothing" not in twists:
        assert host._dirs == set(), sorted(host._dirs)


@pytest.mark.asyncio
@pytest.mark.parametrize("module", ["prior", "at-open"])
@pytest.mark.parametrize("entry", ["run", "session"])
@pytest.mark.parametrize(
    ("twists", "failed"),
    [((), None), (("answers-the-previous-call",), ("answers",))],
    ids=["an honest host", "a host that answers a call late"],
)
async def test_a_traced_answer_fails_as_exactly_its_forms_parts(
    module, entry, twists, failed, monkeypatch
):
    """Each traced item passes an honest host and fails a late one with its forms' answer parts."""
    monkeypatch.setattr(_answer_traced_at_open_contract, "traced_opener", _fake_traced_opener)
    contract = (
        _answer_traced_contract.test_a_prior_set_x_leaves_each_answer_its_own
        if module == "prior"
        else _answer_traced_at_open_contract.test_a_shell_traced_at_open_leaves_each_answer_its_own
    )
    resolved = _fake_cell(_FakeHost(*twists), entry)
    if failed is None:
        await contract(resolved_cell=resolved)
        return
    with pytest.raises(AssertionError) as caught:
        await contract(resolved_cell=resolved)
    assert type(caught.value) is parts_failed(*(f"{entry}-{part}" for part in failed)), caught.value


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("twists", "failed"),
    [((), None), (("expect-one-round-behind",), ("round-1",))],
    ids=["an honest host", "a host one round behind"],
)
async def test_the_first_expect_fails_as_its_first_round(twists, failed):
    """The rounds item passes an honest host and fails one round behind as round 1 alone."""
    contract = _answer_expect_contract.test_each_expect_returns_its_own_round
    resolved = _fake_cell(_FakeHost(*twists))
    if failed is None:
        await contract(resolved)
        return
    with pytest.raises(AssertionError) as caught:
        await contract(resolved)
    assert type(caught.value) is parts_failed(*failed), caught.value
    assert caught.value.left, "a later round was judged on an answer that is not its own"


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["run", "exec"])
@pytest.mark.parametrize(
    ("twists", "failed"),
    [((), None), (("expects-refuses-backreference",), "compiles")],
    ids=["an honest host", "a host that refuses the backreference"],
)
async def test_a_backreference_fails_as_exactly_its_forms_compiles_part(entry, twists, failed):
    """The backreference item passes an honest host and a refusal fails only the compiles part."""
    contract = (
        _answer_backreference_contract.test_a_backreference_in_expects_compiles_and_answers_once
    )
    resolved = _fake_cell(_FakeHost(*twists), entry)
    if failed is None:
        await contract(resolved_cell=resolved)
        return
    with pytest.raises(AssertionError) as caught:
        await contract(resolved_cell=resolved)
    assert type(caught.value) is parts_failed(f"{entry}-{failed}"), caught.value


_JAIL_PARTS = {"checksum": ("put", "get"), "space": ("put", "get"), "duplicate": ()}
"""The parts each path contract fails where the server refuses every host path."""

_MISLANDED_PARTS = {
    "checksum": ("put", "get"),
    "space": ("put", "get"),
    "duplicate": ("put-concurrent", "put-serial-later-refused", "put-serial-bytes"),
}
"""The parts each path contract fails when the server lands a put under its own root."""


@pytest.mark.asyncio
@pytest.mark.parametrize("contract", sorted(_PATH_CONTRACTS))
@pytest.mark.parametrize(
    "twist", ["the-server-refuses-every-host-path", "the-server-lands-a-put-under-its-own-root"]
)
async def test_a_path_contract_fails_on_a_server_whose_root_is_not_the_host_s(
    contract, twist, tmp_path
):
    """A server that refuses the host path fails each contract as the chrooted cell declares.

    It fails no part of the duplicate contract, whose judges take a clean
    refusal. One that lands a put under its own root fails every put the host
    reads back, and its gets as the refusing server's do. Neither leaves a
    file at a host path.
    """
    remote = tmp_path / "remote"
    remote.mkdir()
    local = tmp_path / "local"
    local.mkdir()
    host = _FakeHost(twist)
    failed = (
        _JAIL_PARTS[contract]
        if twist == "the-server-refuses-every-host-path"
        else _MISLANDED_PARTS[contract]
    )
    kwargs = {
        "resolved_cell": _fake_cell(host),
        "remote_scratch": remote,
        "tmp_path": local,
        "worker_id": "gw10",
    }
    if not failed:
        await _PATH_CONTRACTS[contract](**kwargs)
    else:
        with pytest.raises(AssertionError) as caught:
            await _PATH_CONTRACTS[contract](**kwargs)
        assert type(caught.value) is parts_failed(*failed), caught.value
    assert host._files == {}, sorted(host._files)
    assert host._dirs == set(), sorted(host._dirs)
    assert bool(host.server_root_files) is (twist == "the-server-lands-a-put-under-its-own-root")


@pytest.mark.asyncio
async def test_the_duplicate_control_fails_when_the_earlier_kept_judge_is_blind(
    tmp_path, monkeypatch
):
    """With the earlier-kept judge reading the first answer it ever read, the control fails.

    The judge first reads the first source's bytes, so a blind judge reads them
    for every later destination too and takes the later source's bytes.
    """
    judge = _path_contract.assert_earlier_kept
    first_answer: "list[str | None]" = []

    async def blind(result, *, read, **kwargs):
        async def stuck():
            if not first_answer:
                first_answer.append(await read())
            return first_answer[0]

        await judge(result, read=stuck, **kwargs)

    monkeypatch.setattr(_path_contract, "assert_earlier_kept", blind)
    remote = tmp_path / "remote"
    remote.mkdir()
    host = _FakeHost()
    with pytest.raises(AssertionError, match="earlier kept"):
        await CONTROLS["transfer-path-duplicate"](
            resolved_cell=_fake_cell(host),
            remote_scratch=remote,
            tmp_path=tmp_path,
            worker_id="master",
        )
    assert host._files == {}, sorted(host._files)


_PATH_HOME_CONTRACTS = {
    "relative": _path_home_contract.test_a_relative_path_is_taken_from_the_home,
    "tilde": _path_home_contract.test_a_tilde_is_the_home,
    "named home": _path_home_contract.test_a_named_home_is_refused,
    "semicolon": _path_home_contract.test_a_semicolon_is_part_of_the_name,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_id", ["master", "gw10"])
@pytest.mark.parametrize(
    ("contract", "twists", "failed"),
    [
        ("relative", (), None),
        ("tilde", (), None),
        ("named home", (), None),
        ("semicolon", (), None),
        ("relative", ("relative-lands-in-the-scratch-directory",), ("put",)),
        (
            "tilde",
            ("a-tilde-is-a-literal-directory",),
            ("put", "get", "put-default-dir", "get-default-dir"),
        ),
        ("named home", ("a-tilde-is-a-literal-directory",), ("name-put", "name-get")),
        ("semicolon", ("a-semicolon-runs",), ("get", "get-canary")),
        ("named home", ("a-named-home-lands-in-the-scratch-directory",), ("name-put",)),
    ],
    ids=[
        "relative on an honest host",
        "tilde on an honest host",
        "named home on an honest host",
        "semicolon on an honest host",
        "relative where a relative put lands in the scratch directory",
        "tilde where a tilde is a literal directory",
        "named home where a tilde is a literal directory",
        "semicolon where the text after a semicolon runs",
        "named home where a refused named home lands in the scratch directory",
    ],
)
async def test_a_home_path_contract_fails_as_exactly_the_parts_a_break_reaches(
    contract, twists, failed, worker_id, tmp_path
):
    """Each home path contract passes an honest host and fails a broken one with the exact class.

    The fake host's ``default_dest_dir`` is restored after the item.
    """
    remote = tmp_path / "remote"
    remote.mkdir()
    local = tmp_path / "local"
    local.mkdir()
    host = _FakeHost(*twists)
    host.scratch = remote
    kwargs = {
        "resolved_cell": _fake_cell(host),
        "remote_scratch": remote,
        "tmp_path": local,
        "worker_id": worker_id,
    }
    if failed is None:
        await _PATH_HOME_CONTRACTS[contract](**kwargs)
    else:
        with pytest.raises(AssertionError) as caught:
            await _PATH_HOME_CONTRACTS[contract](**kwargs)
        assert type(caught.value) is parts_failed(*failed), caught.value
    if "a-tilde-is-a-literal-directory" in twists and contract == "tilde":
        tilde_subs = [one for one in host.put_dirs if len(one.parts) == 2 and one.parts[0] == "~"]
        assert tilde_subs, f"no put to ~/<sub> was attempted: {host.put_dirs}"
    assert host.default_dest_dir == Path()
    assert host._files == {}, sorted(host._files)
    assert host._dirs == set(), sorted(host._dirs)


@pytest.mark.asyncio
@pytest.mark.parametrize("tilde_before", [False, True], ids=["no ~ before", "a ~ before"])
async def test_a_home_path_contract_removes_what_it_made_under_a_literal_tilde(
    tilde_before, tmp_path
):
    """Every token-named path under a literal ``~`` goes; a ``~`` that was there before stays.

    The host takes ``~`` literally and makes a put's missing directory, so the
    item's puts make ``~`` and ``~/<sub>`` in the home and the scratch directory.
    """
    remote = tmp_path / "remote"
    remote.mkdir()
    local = tmp_path / "local"
    local.mkdir()
    host = _FakeHost("a-tilde-is-a-literal-directory", "a-put-makes-its-directory")
    host.scratch = remote
    before = {f"{host.home}/~"} if tilde_before else set()
    host._dirs |= before
    with pytest.raises(AssertionError) as caught:
        await _path_home_contract.test_a_tilde_is_the_home(
            resolved_cell=_fake_cell(host), remote_scratch=remote, tmp_path=local, worker_id="gw10"
        )
    assert "left-clean" not in str(caught.value), caught.value
    assert any("/~/" in one for one in host.put_dirs_made), host.put_dirs_made
    assert host._files == {}, sorted(host._files)
    assert host._dirs == before, sorted(host._dirs)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["a b.bin", "a;touch canary.bin"])
async def test_a_removal_takes_a_spaced_or_semicolon_name_as_one_word(name, tmp_path):
    """The cleanup quotes its path: the whole name is removed and nothing after a ``;`` runs."""
    host = _FakeHost()
    path = tmp_path / name
    host._files[str(path)] = b"x"
    assert shlex.split(remove_command(POSIX, path)) == ["rm", str(path)]
    removed = await remove_landed(host, POSIX, path)  # type: ignore[arg-type]
    assert removed.is_ok, removed.output
    assert host._files == {}, sorted(host._files)


@pytest.mark.parametrize("surface", [surface.id for surface in SURFACES])
def test_every_control_is_reached_through_exactly_its_contracts_entries(surface):
    """A control backs the routes its own marker reaches, so the two must agree."""
    contract = next(one.contract for one in SURFACES if one.id == surface)
    assert entries_declared(positive_control_for(surface)) == entries_declared(contract), surface


_A_BRANCH_BUILD = BuildStamp(is_release=False, base_tag=None, commit=None, commits_since=None)


def _page(results: "dict | None" = None, *, stamp=_A_BRANCH_BUILD, version: str = "0.24.0") -> str:
    return render(results, stamp=stamp, version=version)


_PROGRESS_PROMISES_HEADING = "## Transfer progress: what each backend promises"


def _progress_promise_rows(page: str) -> "dict[str, list[str]]":
    """The rendered promise table, one entry per backend row, cells already split.

    POSITIONAL and not a substring search over the whole row. ``16,384 bytes``
    appearing *somewhere* in scp's line is true of a renderer that swapped the
    two arms, or that printed the put stride into the get column -- the exact
    drift a table derived from a per-direction dataclass exists to prevent. A
    note carrying a literal ``|`` would break the table it is rendered into, so
    a split on ``|`` failing here is the correct failure and not a false one.
    """
    parts = page.split(_PROGRESS_PROMISES_HEADING, 1)
    assert len(parts) == 2, "the page carries no transfer-progress promises section"
    body = parts[1].split("\n## ", 1)[0]
    return {
        cells[0].strip("`"): cells
        for line in body.splitlines()
        if line.startswith("| `")
        for cells in [[cell.strip() for cell in line.strip().strip("|").split("|")]]
    }


def test_the_page_renders_every_backends_progress_promise_from_the_registry():
    """The "what each backend promises" table is DERIVED, not typed.

    One row per REGISTERED backend and no row for anything else, each cell equal to
    that backend's own :class:`~otto.host.transfer.base.ProgressGranularity` declaration,
    and every ``None`` arm's note carried through to the reader -- because a ``None``
    arm without its note is the one shape the dataclass refuses to be constructed in,
    and publishing it unexplained would undo that refusal on the page.

    THE CLASS DECLARATION, deliberately, and the page says so in prose beside the
    table. The registry resolves to the class; ``effective_progress_
    granularity()`` needs an instance, which needs a host's options, which a page
    rendered at documentation-build time does not have. So the published number is
    the DEFAULT promise, and the one backend whose configuration replaces it (``scp``,
    via the ``block_size`` its options hand ``asyncssh``) is named in that prose.

    WHAT THIS DOES NOT PIN, stated because a derived guard is easy to over-read:
    it is not a pin on the NUMBERS. Both sides read the same declarations, so
    editing ``_SFTP_BLOCK_SIZE`` moves the page with the class and this stays green
    (MEASURED: 16384 -> 32768, still passes). What it refuses is the page ceasing to
    be derived -- a hand-typed row that DISAGREES with the declarations, a dropped or
    invented backend, the two arms rendered into each other's column, a note left off.
    A hand-typed row that happens to match today's values passes, which is the same
    sentence as "not a pin on the NUMBERS" read from the other side: what is asserted
    is the page's AGREEMENT with the registry, never the provenance of its characters.
    Each of those was driven red before this was committed. The NUMBERS are pinned
    where they are true: ``scp`` against ``ScpOptions().block_size`` and ``ftp``
    against ``aioftp.DEFAULT_BLOCK_SIZE``, both in
    ``tests/unit/host/test_transfer_registry.py``.
    """
    rows = _progress_promise_rows(_page())
    assert set(rows) == set(TRANSFER_BACKENDS.names()), (
        f"the promise table and the registry disagree about which backends exist: "
        f"page {sorted(rows)} vs registry {sorted(TRANSFER_BACKENDS.names())}"
    )
    for name in sorted(TRANSFER_BACKENDS.names()):
        granularity = TRANSFER_BACKENDS.get(name).cls.progress_granularity
        expected = [
            "one event at completion" if arm is None else f"{arm:,} bytes"
            for arm in (granularity.put, granularity.get)
        ]
        assert rows[name][1:] == [*expected, granularity.note], (
            f"{name}'s row is not what it declares: {rows[name]}"
        )


def test_the_docs_build_renders_the_page_and_fails_when_the_renderer_does():
    """The page reaches a reader only because `docs/conf.py` runs the renderer.

    Hooked on `builder-inited` beside `_generate_docs_media`, for EVERY builder rather
    than html-only -- the toctree names the page, so the doctest builder `make docs`
    also runs has to find it on disk too. A non-zero exit RAISES, which is what makes
    §5's fail-on-undeclared a build failure and not a warning.
    """
    assert_conf_renders("scripts.render_support_matrix", "architecture/support-matrix.md")


def test_the_page_is_reachable_from_the_architecture_index():
    """A page no index names is built, warned about under `-W`, and reachable by URL only.

    In the OVERVIEW toctree beside `testing` and `quality-gates`, and deliberately NOT
    under `subsystems/`: the spec says "alongside the busybox-support page", but this
    matrix is cross-cutting -- nine surfaces spanning execution, transfer and timeouts
    over nine profiles -- and filing a cross-cutting reference under one area makes it less
    findable than it deserves.
    """
    index = (CHECKOUT_ROOT / "docs" / "architecture" / "index.rst").read_text(encoding="utf-8")
    entries = [line.strip() for line in index.splitlines()]
    assert "support-matrix" in entries, "no toctree entry, so the page is an orphan"
    overview = entries[
        entries.index(":caption: Overview") : entries.index(":caption: Design by area")
    ]
    assert "support-matrix" in overview, (
        "the page belongs in the Overview toctree beside testing and quality-gates, "
        "not among the per-area subsystem pages"
    )
    assert "subsystems/support-matrix" not in entries


def test_the_rendered_page_is_build_output_and_not_a_second_committed_copy():
    """Two copies of 54 verdicts, and the one that goes stale is the one nothing runs."""
    ignored = (CHECKOUT_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "docs/architecture/support-matrix.md" in [line.strip() for line in ignored]
    assert PAGE_PATH.relative_to(CHECKOUT_ROOT).as_posix() == "docs/architecture/support-matrix.md"


# --------------------------------------------------------------------------
# The narrowing prose, PINNED TO THE RULE IT DESCRIBES
# --------------------------------------------------------------------------
#
# A `not-observable` cell renders a hand-written clause from `VOICE` saying WHY a
# contract put those devices outside its own domain. Task 5 shipped those six
# clauses and recorded that nothing tied them to anything: if a contract's DOMAIN
# RULE changed, the page would keep publishing the old reason, and a reader could
# not tell -- the verdict, the device list and the probe beside it would all still
# be right.
#
# WHAT IS PINNED IS THE MECHANISM, NOT THE PROSE, and `tests/unit/test_docs_gap_sync.py`
# is the precedent rather than the model to copy: that file says in its own docstring
# that pinning paragraphs verbatim "would buy a copying ritual rather than a check --
# it would redden on a typo fix and stay green on a lie", and pins STRUCTURE instead.
# The equivalent here is that a clause may name only mechanisms its contract's
# `applicable_cell` mentions, and must name at least one identifier that predicate's
# BODY reads. Wording stays review's job.


def test_the_narrowing_prose_is_pinned_to_the_rule_it_describes():
    """The control for every refusal below: today's clauses and rules DO agree.

    Without it a `narrowing_mismatch` that reported a problem unconditionally would
    satisfy all five refusals and prove nothing -- the same shape
    `test_the_renderer_agrees_with_the_committed_artifact` holds for `axes_mismatch`.
    """
    assert narrowing_mismatch() == []


def test_the_narrowing_pin_examines_a_real_mechanism_on_every_narrowing_surface():
    """★ THE VACUITY CONTROL, because a pin over empty sets passes on any prose.

    Both checks in `narrowing_mismatch` are satisfied by a clause that names NOTHING
    if the surface has no domain rule, so a tree where nothing narrows would report
    green while pinning nothing at all. This asserts the inputs are real: the surfaces
    whose contract declares an `applicable_cell` each contribute at least one code span
    AND at least one identifier that predicate's body reads.
    """
    with_rules = {}
    for surface in SURFACES:
        rule = _domain_rule(CHECKOUT_ROOT / surface.contract.split("::")[0])
        if rule is not None:
            with_rules[surface.id] = rule
    narrowing = {
        "exec-signal-exit",
        "exec-isolated",
        "run-after-exec",
        "run-keeps-state",
        "exec-stdin",
        "exec-cancel",
        "exec-dry-run",
        "typed-input",
        "typed-input-bel",
        "transfer-roundtrip",
        "transfer-mode",
        "transfer-progress",
        "transfer-recursive",
        "transfer-concurrent",
        "transfer-missing-dir",
        "transfer-path-checksum",
        "transfer-path-space",
        "transfer-path-duplicate",
        "transfer-path-relative",
        "transfer-path-relative-user",
        "transfer-path-tilde",
        "transfer-path-named-home",
        "transfer-path-semicolon",
        "timeout",
        "frame-session",
        "frame-identity",
        "frame-app-shell",
        "frame-app-shell-borrowed",
        "login-frame",
        "answer-follow-up",
        "answer-traced-prior",
        "answer-traced-at-open",
        "answer-first-expect",
        "answer-backreference",
        "failure-long-exec",
        "failure-container-stop",
        "identity-command",
        "identity-command-root-refused",
        "identity-login",
        "identity-login-library",
        "identity-login-library-as-user",
        "identity-transfer",
        "identity-transfer-console-refused",
        "transfer-path-relative-user-console-refused",
        "put-placement",
    }
    assert set(with_rules) == narrowing, (
        f"the set of narrowing surfaces moved: {sorted(with_rules)}. That is not a "
        f"failure by itself, but every clause below has to be re-read against its new "
        f"rule rather than inherited"
    )
    for surface_id, rule in sorted(with_rules.items()):
        voice = VOICE[surface_id]
        spans = code_spans(voice.narrowed)
        assert spans, f"{surface_id}: its narrowing clause names no mechanism to pin"
        assert spans & rule.reads, (
            f"{surface_id}: nothing its prose names is read by the predicate's body"
        )


def test_a_rule_with_a_draw_is_read_from_both_its_functions():
    """A clause may name what ``applies`` reads or the draw ``applicable_cell`` adds, no more."""
    rule = _domain_rule(CHECKOUT_ROOT / "tests/conformance/test_answer_traced_contract.py")
    assert rule is not None
    assert {"trace_on_command", "in_answer_domain"} <= rule.reads
    assert all(name in rule.source for name in ("trace_on_command", "in_answer_domain"))
    assert "expects_read_twice_command" not in rule.source
    assert "resolved" not in rule.reads


@pytest.mark.parametrize(
    ("body", "read"),
    [
        ("applies(r) and in_answer_domain(r)", {"trace_on_command"}),
        ("in_answer_domain(r, drawn)", {"MEASURED_TOO"}),
        ("in_answer_domain(r)", set()),
    ],
)
def test_a_half_the_predicate_does_not_use_says_nothing_of_the_rule(tmp_path, body, read):
    """A check left behind in ``applies`` decides nothing once nothing calls it."""
    module = tmp_path / "test_x_contract.py"
    module.write_text(
        "def applies(r):\n    return r.trace_on_command\n\n"
        "def drawn(space, venue):\n    return MEASURED_TOO\n\n"
        f"def applicable_cell(r):\n    return {body}\n"
    )
    rule = _domain_rule(module)
    assert rule is not None
    assert rule.reads & {"trace_on_command", "MEASURED_TOO"} == read
    assert {name for name in ("trace_on_command", "MEASURED_TOO") if name in rule.source} == read


def test_a_clause_naming_a_mechanism_its_rule_does_not_is_refused(monkeypatch):
    """★ THE DRIFT ITSELF: the page gives a reason the rule no longer gives.

    Injected on the PROSE side and not on the rule's, because a mutation of the
    contract would move the reference rather than the thing referred to -- the same
    reason `test_the_renderer_refuses_a_surface_the_tree_no_longer_declares` injects
    into the artifact.
    """
    drifted = dict(VOICE)
    drifted["transfer-mode"] = dataclasses.replace(
        VOICE["transfer-mode"],
        narrowed="otto's backend answers `supports_mode` False, so there is no mode to read",
    )
    monkeypatch.setattr("scripts.render_support_matrix.VOICE", drifted)
    problems = narrowing_mismatch()
    assert any("transfer-mode" in problem and "supports_mode" in problem for problem in problems), (
        f"a clause naming a mechanism the rule never mentions was accepted: {problems}"
    )
    assert not any("timeout" in problem for problem in problems), (
        "the refusal is not scoped to the clause that drifted"
    )


def test_a_clause_that_names_no_mechanism_at_all_is_refused(monkeypatch):
    """The vacuous clause, which check 1 alone accepts and this item exists to catch.

    "Every code span must appear in the rule" is trivially true of a clause with no
    code spans, so a reason rewritten into pure English would satisfy it while tying
    the page to nothing.
    """
    wordy = dict(VOICE)
    wordy["timeout"] = dataclasses.replace(
        VOICE["timeout"],
        narrowed="nothing on them can be made to take long enough to matter",
    )
    monkeypatch.setattr("scripts.render_support_matrix.VOICE", wordy)
    problems = narrowing_mismatch()
    assert any("timeout" in problem and "identifiers" in problem for problem in problems), (
        f"a clause tied to no identifier at all was accepted: {problems}"
    )


def test_a_clause_naming_only_the_predicates_own_argument_is_refused(monkeypatch):
    """★ CAUGHT AS A GREEN MUTATION IN THIS TASK'S OWN GUARD, and repaired rather than shipped.

    `_domain_rule` subtracts the predicate's parameter names from what it reports the
    rule as READING. Removing that subtraction (mutation N8) left the whole suite
    green, because no clause happens to name `resolved` -- the narrowing was defensive
    and nothing could see it. So a clause that names ONLY the argument must be refused
    here: `resolved` really is in the predicate's source, so check 1 accepts it, and
    only the subtraction makes check 2 reject it.
    """
    argument_only = dict(VOICE)
    argument_only["timeout"] = dataclasses.replace(
        VOICE["timeout"],
        narrowed="the `resolved` cell offers nothing that can outlive a budget",
    )
    monkeypatch.setattr("scripts.render_support_matrix.VOICE", argument_only)
    problems = narrowing_mismatch()
    assert any("timeout" in problem and "identifiers" in problem for problem in problems), (
        f"a clause tied only to the predicate's own parameter was accepted: {problems}"
    )


def test_a_surface_whose_contract_narrows_nothing_may_not_give_a_reason(monkeypatch):
    """MEASURED: `test_exec_contract.py` declares NO `applicable_cell` -- exec narrows nothing.

    So the three exec clauses can never be rendered, and a surface-specific reason
    there would describe an exclusion no run can produce. Task 5 shipped the generic
    sentence for all three; this is what keeps it generic.
    """
    invented = dict(VOICE)
    invented["exec-framing"] = dataclasses.replace(
        VOICE["exec-framing"],
        narrowed="their `remote_scratch` is `None`, so there is no output to frame",
    )
    monkeypatch.setattr("scripts.render_support_matrix.VOICE", invented)
    problems = narrowing_mismatch()
    assert any(
        "exec-framing" in problem and "narrows nothing" in problem for problem in problems
    ), f"a reason was accepted from a contract with no domain rule: {problems}"


def test_the_renderer_refuses_to_write_when_the_narrowing_came_loose(tmp_path, monkeypatch):
    """`main` must CALL the check: this poisons ONLY the narrowing, and requires the real
    `main` to exit non-zero and write no page.
    """
    drifted = dict(VOICE)
    drifted["transfer-roundtrip"] = dataclasses.replace(
        VOICE["transfer-roundtrip"],
        narrowed="their `supports_mode` answer is False, so there is no roundtrip",
    )
    monkeypatch.setattr("scripts.render_support_matrix.VOICE", drifted)
    assert tree_mismatch() == [], "the poison must violate ONLY the narrowing check"
    assert narrowing_mismatch() != []

    page = tmp_path / "support-matrix.md"
    assert render_main(["--page", str(page)]) == 1
    assert not page.exists(), "the page was written from prose that no longer matches its rule"


def test_a_branch_naming_a_declaration_that_does_not_resolve_is_reported(monkeypatch):
    voice = VOICE["exec-output-exact"]
    for declared_by, resolves in (
        ("otto.host.command_frame:ZephyrFrame.no_such_limitation", False),
        ("otto.host.command_frame:ZephyrFrame.type_name", False),
        ("otto.no_such_module:THING", False),
        ("otto.host.session:LINE_BUDGET_LIMITATION", True),
    ):
        drifted = dict(VOICE)
        drifted["exec-output-exact"] = dataclasses.replace(
            voice, branches=(dataclasses.replace(voice.branches[0], declared_by=declared_by),)
        )
        monkeypatch.setattr("scripts.render_support_matrix.VOICE", drifted)
        reported = [p for p in declaration_problems() if declared_by in p]
        assert bool(reported) is not resolves, (declared_by, reported)


def _overview(**sources) -> str:
    """The command contracts overview, ``docs/command-contracts/index.md``, as rendered."""
    return render_command_contracts(**sources)["index.md"]


def _command_page(entry: str, **sources) -> str:
    """The page *entry*'s promises are on (:data:`ENTRY_VOICE`), as rendered."""
    return render_command_contracts(**sources)[f"{ENTRY_VOICE[entry].page}.md"]


def test_the_committed_command_contract_pages_are_the_generated_ones():
    pages = render_command_contracts()
    assert sorted(path.name for path in COMMAND_CONTRACTS_DIR.glob("*.md")) == sorted(pages)
    for name, text in pages.items():
        path = COMMAND_CONTRACTS_DIR / name
        assert path.read_text(encoding="utf-8") == text, (
            f"{path} is stale; re-run "
            f"`uv run python -m scripts.render_support_matrix` and commit the pages"
        )


def test_every_entry_has_a_command_page_and_every_page_an_entry(monkeypatch):
    """The entry -> page mapping covers the suite's entry vocabulary, and is refused when not."""
    pages = render_command_contracts()
    assert sorted(pages) == sorted(["index.md", *(f"{command}.md" for command in COMMAND_PAGES)])
    for entry in _entry.ALL_ENTRIES:
        assert ENTRY_VOICE[entry].page in COMMAND_PAGES, entry
    for command in COMMAND_PAGES:
        page = pages[f"{command}.md"]
        # Each command page links up to the overview for the general rules.
        assert "{ref}`Command contracts <command-contracts>`" in page.split("\n## ", 1)[0], command
    dropped = {entry: voice for entry, voice in ENTRY_VOICE.items() if entry != "exec"}
    monkeypatch.setattr("scripts.render_support_matrix.ENTRY_VOICE", dropped)
    with pytest.raises(ValueError, match="'exec' has no line in ENTRY_VOICE"):
        render_command_contracts()


def test_every_contract_that_declares_entries_has_a_row_on_its_command_pages(monkeypatch):
    overview = _overview()
    for surface in SURFACES:
        if _entry.entries_declared(surface.contract):
            assert f"`{surface.contract}`" in overview, surface.id
    # And with a declaration the tree does not hold yet, through the same reader.
    chosen = SURFACES[0]
    monkeypatch.setattr(
        "scripts.render_support_matrix.entries_declared",
        lambda contract: ["run", "exec"] if contract == chosen.contract else [],
    )
    pages = render_command_contracts()
    overview = pages["index.md"]
    # Each entry's table names the promise once, under that entry's lead-in; the
    # overview's contributors list maps the same promise id to its test, once.
    for entry in ("run", "exec"):
        page = pages[f"{ENTRY_VOICE[entry].page}.md"]
        rows = [line for line in page.splitlines() if VOICE[chosen.id].capability in line]
        assert len(rows) == 1, page
        assert rows[0] in _entry_table_lines(page, entry), (entry, rows[0])
        assert f"`{chosen.id}`" in rows[0], rows[0]
        assert f"`{chosen.contract}`" not in page, entry
    tests = [line for line in overview.splitlines() if f"`{chosen.contract}`" in line]
    assert tests == [f"- `{chosen.id}`: `{chosen.contract}`"], overview
    assert overview.index("## For contributors") < overview.index(tests[0])
    for surface in SURFACES[1:]:
        for page in pages.values():
            assert f"`{surface.contract}`" not in page, surface.id


def _entry_table_lines(page: str, entry: str) -> "list[str]":
    """The body rows of *entry*'s promise table on *page*, found by its lead-in header."""
    lines = page.splitlines()
    header = (
        f"| {ENTRY_VOICE[entry].lead} | Not checked "
        "| {ref}`Promise id <command-contracts-promise-id>` |"
    )
    assert lines.count(header) == 1, (entry, page)
    start = lines.index(header) + 2
    end = next((i for i in range(start, len(lines)) if not lines[i].startswith("|")), len(lines))
    return lines[start:end]


def _contract_row_line(page: str, surface_id: str, entry: str) -> str:
    rows = [
        line for line in _entry_table_lines(page, entry) if line.endswith(f"| `{surface_id}` |")
    ]
    assert len(rows) == 1, page
    return rows[0]


def _paged_entries(row) -> "list[str]":
    """The entries of *row* that have a table on a command page: never ``login``."""
    return [entry for entry in row.entries if entry in ENTRY_VOICE]


def test_login_is_the_one_entry_without_a_command_page_and_the_overview_lists_its_promise():
    """``login`` has no voice in ``ENTRY_VOICE``, so it has no page; its promises are still listed.

    The page tests read only :func:`_paged_entries`; this pins that what they
    leave out is exactly the ``login-frame``, ``identity-login`` and both
    ``identity-login-library`` rows' ``login``, and that the overview still names
    each promise by its id, with each identity row's known gaps under it.
    """
    unpaged = {
        (row.surface_id, entry)
        for row in contract_rows()
        for entry in row.entries
        if entry not in _paged_entries(row)
    }
    assert unpaged == {
        ("login-frame", LOGIN),
        ("identity-login", LOGIN),
        ("identity-login-library", LOGIN),
        ("identity-login-library-as-user", LOGIN),
    }
    assert LOGIN not in ENTRY_VOICE
    overview = render_command_contracts()["index.md"]
    assert "- `login-frame`: `" in overview
    # Where the login promise is and is not checked is published on the overview,
    # since no page carries it: the hosts read from the suite, the rest from its voice.
    login = overview.split("\n### Login\n", 1)[1].split("\n(command-contracts-checked)=", 1)[0]
    assert f"`login-frame`: you can {VOICE['login-frame'].capability}." in login
    assert (
        "Checked on a GNU/Linux machine, a BusyBox device and a Zephyr board over `telnet`, "
        "and on a GNU/Linux machine and a Zephyr board over `console`, and on a GNU/Linux "
        "machine and a BusyBox device over `ssh`."
    ) in login
    assert (
        "A login as another user through a login proxy (`--user`) is checked only on hosts "
        "that declare such a user: a GNU/Linux machine over `ssh` and `telnet`."
    ) in login
    assert (
        "Not checked on a BusyBox device's console served by QEMU's raw telnet bridge, where a "
        "login currently types stray bytes and drops your first keystroke (issue #2037)."
    ) in login
    assert "container" not in login
    assert "0xFF" not in login
    for surface in (
        "identity-login",
        "identity-login-library",
        "identity-login-library-as-user",
    ):
        identity = login.split(f"`{surface}`: you can ", 1)[1]
        assert identity.startswith(f"{VOICE[surface].capability}.")
        gaps = identity.split(f"{KNOWN_GAPS_HEADING}:", 1)[1]
        failing = known_failure_lines([surface], entry="login")
        assert failing
        for line in failing:
            assert f"- {line}" in gaps


def test_the_login_paragraph_names_hosts_only_the_bed_reaches():
    """The login contract is collected on the bed alone, so no hermetic kind is named."""
    login = render_command_contracts()["index.md"].split("\n### Login\n", 1)[1]
    login = login.split("\n(command-contracts-checked)=", 1)[0]
    for kind in ("local", "loopback-ssh", "busybox-artifact"):
        assert HOST_KIND_VOICE[kind] not in login, kind


def test_the_timeout_row_says_it_is_not_checked_on_a_zephyr_board():
    """The real domain rule excludes every Zephyr cell, and the row says so, with the reason."""
    assert _domain_of(_timeout_contract_path()) is not None, "timeout declares no domain; re-read"
    row = next(row for row in contract_rows() if row.surface_id == "timeout")
    assert row.not_checked[0].startswith("Not checked on a Zephyr board, so not promised there"), (
        row
    )
    assert reader_narrowed("timeout") in row.not_checked[0]
    _assert_note_in_its_tables(row, row.not_checked[0])


def _assert_note_in_its_tables(row, note: str) -> None:
    """*note* is numbered beside *row* in every entry table that carries it, and every
    entry table that drops it has an "only on" note ruling its hosts out."""
    carried = [entry for entry in row.entries if note in [n.text for n in row.notes_for(entry)]]
    assert carried, (row.surface_id, note)
    for entry in carried:
        page = _command_page(entry)
        number = _contract_note_number(page, note)
        assert str(number) in _contract_row_line(page, row.surface_id, entry).split("|")[2]
    for entry in set(row.entries) - set(carried):
        assert any(n.only for n in row.notes_for(entry)), (row.surface_id, entry)


def _contract_note_number(page: str, note: str) -> int:
    """The number of *note* in the page's "Where a promise is not checked" list."""
    section = page.split("## Where a promise is not checked", 1)[1].split("\n## ", 1)[0]
    numbered = [line for line in section.splitlines() if line.endswith(f". {note}")]
    assert len(numbered) == 1, section
    return int(numbered[0].split(".", 1)[0])


def _timeout_contract_path() -> str:
    return next(surface.contract for surface in SURFACES if surface.id == "timeout")


def test_a_narrowed_contract_cannot_render_without_its_qualifier(monkeypatch):
    """A synthetic domain over a contract that has none reaches the page as a qualifier."""
    chosen = next(surface for surface in SURFACES if surface.id == "exec-exit-code")
    assert _domain_of(chosen.contract) is None, "exec-exit-code declares a domain now; re-read"
    real = _domain_of
    monkeypatch.setattr(
        "scripts.render_support_matrix._domain_of",
        lambda contract: (
            (lambda cell: cell.kind != "local") if contract == chosen.contract else real(contract)
        ),
    )
    note = f"Not checked on the local machine, so not promised there: {reader_narrowed(chosen.id)}."
    row = next(row for row in contract_rows() if row.surface_id == chosen.id)
    _assert_note_in_its_tables(row, note)
    assert reader_narrowed(chosen.id) == VOICE[chosen.id].narrowed


def test_an_entry_or_host_outside_what_is_collected_never_reads_as_checked():
    """Every declared entry a collected cell lacks, and every host a domain drops, is named.

    Driven over the suite's own cells and over a synthetic pair whose second cell
    admits no ``exec``; and the converse, a space where every cell admits
    every entry, carries no qualifier at all.
    """
    from tests.conformance._entry import space_for

    cells = _suite_cells()
    for row in contract_rows(cells):
        applies = _domain_of(row.contract)
        text = " ".join(row.not_checked)
        entry_notes = {note.entry for note in row.notes if note.entry is not None}
        for cell in cells:
            # A domain may read the entry, so it is applied to the cell as each
            # entry reaches it, the way the suite collects it.
            reached = space_for(row.contract, [cell])
            admitted = {one.entry for one in reached if applies is None or applies(one)}
            if not admitted:
                assert "Not checked on" in text, (row.surface_id, cell.kind)
                continue
            for entry in row.entries:
                if entry not in admitted:
                    assert entry in entry_notes, (row.surface_id, entry, cell.kind)
    loopback = next(cell for cell in cells if cell.kind == "loopback-ssh")
    artifact = next(cell for cell in cells if cell.kind == "busybox-artifact")
    exec_contract = next(s.contract for s in SURFACES if s.id == "exec-exit-code")
    notes = not_checked_notes("exec-exit-code", exec_contract, [loopback, artifact], applies=None)
    assert notes, notes
    assert notes[0].text.startswith("Checked only on"), notes
    assert (notes[0].entry, notes[0].only) == ("exec", True), notes
    assert not_checked("exec-exit-code", exec_contract, [loopback], applies=None) == []


def test_a_declared_arm_publishes_its_declarations_own_words(monkeypatch):
    """The per-cell promise of an arm with ``declared_by`` carries the Limitation's text.

    So correcting the declaration corrects the promise: a reworded reason
    reaches the promise with no edit to :data:`VOICE`.
    """
    import dataclasses as _dc

    from otto.host import options

    declared = [
        branch for voice in VOICE.values() for branch in voice.branches if branch.declared_by
    ]
    assert declared, "no arm declares a limitation; vacuous"
    for branch in declared:
        assert branch.declared_by == "otto.host.options:UNESCAPED_IAC", branch
        promise = branch_capability(branch)
        assert options.UNESCAPED_IAC.reason in promise, promise
        assert options.UNESCAPED_IAC.affects in promise, promise
    corrected = _dc.replace(options.UNESCAPED_IAC, reason="A corrected reason.")
    monkeypatch.setattr(options, "UNESCAPED_IAC", corrected)
    assert "A corrected reason." in branch_capability(declared[0])


def test_a_declared_arm_on_the_contract_page_links_its_declaration(monkeypatch):
    """The contract page's narrower promise points at the Limitation's own section.

    The link is read off the Limitation's ``affects`` and lands on the label its
    section carries, and the reason is printed in that section, not inline; so
    correcting the declaration corrects both the link and what it lands on.
    """
    import dataclasses as _dc

    from otto.host import options
    from scripts.render_support_matrix import exception_label

    def label_of(limitation: Limitation) -> str:
        item = next(i for i in declared_limitations() if i.limitation is limitation)
        return exception_label(item)

    pages = render_command_contracts()
    page = pages["index.md"]
    label = label_of(options.UNESCAPED_IAC)
    bullets = [
        line
        for line in page.splitlines()
        if f"<{label}>`" in line and line.lstrip().startswith("- What is lost: ")
    ]
    assert len(bullets) == 1, page
    assert options.UNESCAPED_IAC.reason not in bullets[0]
    assert f"{{ref}}`{options.UNESCAPED_IAC.affects[0].upper()}" in bullets[0], bullets[0]
    section = page.split(f"({label})=", 1)[1].split("\n### ", 2)
    assert section[1].startswith(options.UNESCAPED_IAC.affects[0].upper()), section[1]
    for measurement in options.UNESCAPED_IAC.measured_on:
        assert f"- {measurement}\n" in section[1], measurement
    # Each command page links the same section, by its bare label, and restates nothing.
    for command in COMMAND_PAGES:
        child = pages[f"{command}.md"]
        links = [line for line in child.splitlines() if line.endswith(f"<{label}>`")]
        assert len(links) == 1, command
        # The link has readable text, not the bare anchor id.
        assert links[0].startswith("- {ref}`A 0xFF byte in a command's output, on "), links[0]
        assert options.UNESCAPED_IAC.reason not in child, command
    corrected = _dc.replace(options.UNESCAPED_IAC, affects="a corrected promise")
    monkeypatch.setattr(options, "UNESCAPED_IAC", corrected)
    monkeypatch.setitem(options.ConsoleOptions.declared_limitations, "escapes_iac", corrected)
    label = label_of(corrected)
    assert label.startswith("exception-a-corrected-promise-on-"), label
    page = _overview()
    assert f"{{ref}}`A corrected promise <{label}>`" in page, page
    assert f"({label})=" in page, page


def test_every_declared_limitation_is_on_the_contract_page():
    page = _overview()
    real = declared_limitations()
    assert real, "no limitation declared; vacuous"
    for item in real:
        assert _escaped(item.limitation.reason) in page, item.where
        for measurement in item.limitation.measured_on:
            assert f"- {measurement}\n" in page, measurement
    # And a declaration the tree does not hold, through the same collector.
    fake = Limitation(
        affects="a library promise",
        kind="library",
        reason="a reason nobody wrote",
        measured_on=["m1"],
    )

    class _FakeFrame(BashFrame):
        type_name = "fake-frame"
        exact_output = Limitation(
            affects="exact output", kind="device", reason="a frame reason", measured_on=["m2"]
        )

    collected = declared_limitations(frames=[_FakeFrame], sessions={"x": fake})
    page = _overview(limitations=collected)
    for text in ("a reason nobody wrote", "a frame reason", "- m1\n", "- m2\n"):
        assert text in page, page
    assert "None declared." not in page
    none = render_command_contracts(limitations=[])
    assert "None declared." in none["index.md"]
    for command in COMMAND_PAGES:
        assert "- None declared.\n" in none[f"{command}.md"], command


def test_every_declared_exception_is_linked_from_every_command_page():
    from scripts.render_support_matrix import exception_label

    pages = render_command_contracts()
    for item in declared_limitations():
        link = f"<{exception_label(item)}>`\n"
        for command in COMMAND_PAGES:
            assert link in pages[f"{command}.md"], (command, item.where)


def test_the_generator_reads_a_session_limitation_from_its_one_home():
    from otto.host.session import LINE_BUDGET_LIMITATION

    lim = Limitation(affects="a promise", kind="device", reason="r", measured_on=["m"])
    (item,) = declared_limitations(frames=[], sessions={"k": lim}, consoles={}, families=[])
    assert item.sessions == ["k"]
    assert item.limitation is lim
    assert item.where == "a session with a terminal"
    # With otto's own declarations, the line-budget record is the one declared object.
    (budget,) = [item for item in declared_limitations() if item.sessions]
    assert budget.sessions == ["line_budget"]
    assert budget.limitation is LINE_BUDGET_LIMITATION


def test_a_limitation_declared_twice_is_one_row():
    shared = Limitation(affects="a promise", kind="device", reason="shared", measured_on=["m"])
    other = Limitation(affects="a promise", kind="device", reason="shared", measured_on=["m"])
    sessions = {"a": shared, "b": shared, "c": other}
    collected = declared_limitations(frames=[], sessions=sessions, consoles={}, families=[])
    # By identity: an equal object declared elsewhere is its own record.
    assert [item.sessions for item in collected] == [["a", "b"], ["c"]]
    # Two distinct objects that title alike would share a section label: refused.
    with pytest.raises(ValueError, match="two declared limitations share a section label"):
        _overview(limitations=collected)
    # One object declared twice renders one row.
    once = declared_limitations(
        frames=[], sessions={"a": shared, "b": shared}, consoles={}, families=[]
    )
    page = _overview(limitations=once)
    rows = [line for line in page.splitlines() if line.startswith("| {ref}`")]
    assert len(rows) == 1, rows
    # And the real tree's one line-budget limitation is one row.
    real = _overview()
    table = [line for line in real.splitlines() if line.startswith("| {ref}`")]
    assert sum("on a session with a terminal <" in line for line in table) == 1
    assert real.count("Where: a session with a terminal.") == 1, real


def test_the_contract_page_reads_its_frames_from_the_one_builtin_list():
    from otto.host import command_frame
    from scripts.render_support_matrix import _builtin_frames

    assert [frame.type_name for frame in _builtin_frames()] == [
        frame.name for frame in command_frame.BUILTIN_FRAMES
    ]

    class _Overwritten(BashFrame):
        type_name = "bash"
        exact_output = Limitation(
            affects="exact output", kind="device", reason="a user frame", measured_on=["m"]
        )

    # A caller's frame in the registry, even one replacing a built-in, is not otto's.
    command_frame.register_command_frame("bash", _Overwritten, overwrite=True)
    assert command_frame.build_command_frame(type_name="bash").exact_output is not None
    for page in render_command_contracts().values():
        assert "a user frame" not in page


def test_a_malformed_declaration_is_reported_not_raised(monkeypatch):
    voice = VOICE["exec-output-exact"]
    for declared_by in [":X", "a..b", "otto:a..b", "otto.host:", ".relative:X", "otto.:X", ":"]:
        drifted = dict(VOICE)
        drifted["exec-output-exact"] = dataclasses.replace(
            voice, branches=(dataclasses.replace(voice.branches[0], declared_by=declared_by),)
        )
        monkeypatch.setattr("scripts.render_support_matrix.VOICE", drifted)
        reported = [p for p in declaration_problems() if repr(declared_by) in p]
        assert reported, declared_by


def _escaped(text: str) -> str:
    return text.replace("|", r"\|")


# --------------------------------------------------------------------------
# The contract page says each narrowing where the reader looks
# --------------------------------------------------------------------------


def test_a_cell_a_draw_leaves_out_is_no_gap_of_the_page():
    """The answer contracts keep one transfer per host and term; the page asks for a host."""
    (row,) = [row for row in contract_rows() if row.surface_id == "answer-backreference"]
    (note,) = [note for note in row.notes if note.entry is None]
    assert {kind for kind, _term in note.hosts} == {"bed-zephyr"}


_ROAD_WORDS = {
    "`user=`": _options.USER_ROAD,
    "`as_user()`": _options.AS_USER_ROAD,
    "`sudo=True`": _identity_command_contract.SUDO,
    "`sudo=`": _identity_command_contract.SUDO,
    "`switch_user`": _identity_command_contract.HANDLE,
    '`user="root"`': _options.USER_ROAD,
}
"""How a page's sentence names each way to be another user: the words, and the road."""


def _roads_of_identity_command(cell: ResolvedCell) -> "set[str]":
    names = _identity_command_contract.asked_parts(cell, "")
    return {name.split("/")[1] for name in names} & set(_ROAD_WORDS.values())


def _roads_of_the_options_table(cell: ResolvedCell) -> "set[str]":
    """The roads of an item that takes them from ``_options``' tables, a session's its handle."""
    if cell.entry == _entry.SESSION:
        return {_identity_command_contract.HANDLE}
    return {
        _identity_command_contract.SUDO if arm.kwargs.get("sudo") else arm.name.partition("=")[0]
        for arm in _options.identity_roads(cell)
    }


_ROADS_ASKED = {
    "identity-command": _roads_of_identity_command,
    "identity-command-root-refused": lambda _cell: {_options.USER_ROAD},
    "identity-login-library-as-user": lambda _cell: {_options.AS_USER_ROAD},
    "frame-identity": _roads_of_the_options_table,
    "exec-options": _roads_of_the_options_table,
}
"""What each command row that names a way to be another user asks, by its items."""


def test_a_page_names_through_an_entry_only_the_ways_its_items_ask():
    """One row has a sentence per entry: what a ``run`` item asks is not promised of a session.

    Both ways round: each way the sentence names is asked by an item of that entry on the bed's
    GNU hosts, and each way they ask is named. A row that starts to name one says here how its
    items are read.
    """
    seen: "set[tuple[str, str]]" = set()
    for row in contract_rows():
        for entry, sentence in row.capabilities.items():
            named = {road for words, road in _ROAD_WORDS.items() if words in sentence}
            if not named and row.surface_id not in _ROADS_ASKED:
                continue
            surface = row_of(row.surface_id)
            asked = {
                road
                for cell in items_of(surface, space_of(BED, surface.domain.spaces))
                if cell.entry == entry and cell.kind == "bed-unix"
                for road in _ROADS_ASKED[row.surface_id](cell)
            }
            assert named == asked, (row.surface_id, entry)
            seen.add((row.surface_id, entry))
    assert seen >= {
        (row, entry)
        for row in ("identity-command", "frame-identity")
        for entry in ("run", "exec", "session")
    }


def test_a_note_on_one_entrys_words_is_on_no_other_entrys_page():
    """A note excuses words of the promise, so it goes where the page has them."""
    (row,) = [row for row in contract_rows() if row.surface_id == "identity-command"]
    texts = {entry: " ".join(n.text for n in row.notes_for(entry)) for entry in row.entries}
    for words, at in (("no `SUDO_USER`", "run exec session"), ("declare none", "run exec")):
        assert {entry for entry, text in texts.items() if words in text} == set(at.split()), words
    assert "ssh key or agent" in texts["session"]
    assert "ssh key or agent" not in texts["run"] + texts["exec"]


def test_an_entrys_note_gives_the_reason_of_that_entry():
    """A named session is left out for its own reason, not for that of the hosts no entry asks."""
    rows = {row.surface_id: row for row in contract_rows()}
    for surface_id in ("frame-identity", "identity-command", "answer-traced-prior"):
        own = [note for note in rows[surface_id].notes if note.entry == "session" and note.hosts]
        assert own, surface_id
        for note in own:
            assert "a console that serves one client" in note.text, note.text
            assert reader_narrowed(surface_id) not in note.text, note.text


def test_a_row_asked_only_in_the_lab_says_so_of_every_host_beside_it():
    """A kind of host that needs no lab is in no item of a bed-only row, so its page names it,
    whether the row's own rule leaves it out or only the venue does."""
    beside = {kind for kind, (_words, needs_lab) in HOST_KIND_GLOSS.items() if not needs_lab}
    rows = {
        row.surface_id: {kind for note in row.notes if not note.only for kind, _term in note.hosts}
        for row in contract_rows()
        if row.contract.partition("::")[0].rpartition("/")[2] in BED_ONLY_MODULES
    }
    assert {"identity-command-root-refused", "identity-login"} <= set(rows)
    for surface_id, named in rows.items():
        assert beside <= named, surface_id
    (login,) = [row for row in contract_rows() if row.surface_id == "identity-login"]
    (venue,) = [note for note in login.notes if "the lab's test bed" in note.text]
    assert {kind for kind, _term in venue.hosts} == {"loopback-ssh"}


def test_the_overview_names_the_promises_checked_through_a_proxy_and_in_a_container():
    """Both lists are the declared ones: a row with a proxied leg, and one with the containers."""
    page = _overview().partition("## What is not covered at all")[2]
    proxied, containers = page.partition("## Declared exceptions")[0].split("A docker container's")
    for text, ids, not_ids in (
        (proxied, ("frame-output", "identity-command", "identity-login"), ("exec-exit-code",)),
        (containers, ("frame-output", "failure-container-stop"), ("identity-command", "timeout")),
    ):
        assert all(f"`{one}`" in text for one in ids), text
        assert not any(f"`{one}`" in text for one in not_ids), text


def test_a_row_asked_through_a_chain_alone_is_named_among_the_proxied(monkeypatch):
    """A chained login walks through a proxy too, so its row is in the overview's list."""
    chained = SimpleNamespace(legs=(_entry.CHAINED,), logins=())
    direct = SimpleNamespace(legs=(_entry.OWN_CREDENTIAL,), logins=("unnamed",))
    monkeypatch.setattr(
        _obligations, "selection_for", lambda row: chained if row.id == "timeout" else direct
    )
    assert _through_a_proxied_login(contract_rows()) == ["timeout"]


def test_the_overview_says_which_login_a_container_is_checked_with():
    """``login-frame`` promises the command line's login; a container is asked the library's."""
    text = " ".join(_overview().partition("A docker container's")[2].split())
    assert "`login-frame` is checked for a login from Python" in text
    assert "and not for `otto host <id> login`" in text


def test_the_not_checked_cell_says_each_place_in_words_beside_its_note():
    """The table's **Not checked** cell names each place, then points at its note.

    Read off the same notes as the numbered list: every short form sits in the
    row's cell beside the number of the note that explains it.
    """
    pages = render_command_contracts()
    rows = contract_rows()
    assert any(row.not_checked for row in rows), "no row is narrowed; vacuous"
    for row in rows:
        # Every note of the row reaches the table of some entry it is about.
        placed = [note for entry in row.entries for note in row.notes_for(entry)]
        # A note no table carries is one an "only on" note of its entry rules out.
        for note in row.notes:
            if note not in placed:
                ruling = [
                    other
                    for other in row.notes
                    if other.only
                    and other.entry in (note.entry, *row.entries)
                    and not (other.hosts & note.hosts)
                ]
                assert ruling, (row.surface_id, note)
        for entry in _paged_entries(row):
            page = pages[f"{ENTRY_VOICE[entry].page}.md"]
            cell = _contract_row_line(page, row.surface_id, entry).split("|")[2].strip()
            own = row.notes_for(entry)
            if not own:
                assert cell == "--", (row.surface_id, entry, cell)
                continue
            for note in own:
                number = _contract_note_number(page, note.text)
                assert f"{note.short} (note {number})" in cell, (row.surface_id, entry, cell)
            # A note about two entries is one note of each, in the same words.
            for note in row.notes:
                if note.text not in {one.text for one in own}:
                    assert note.short not in cell, (row.surface_id, entry, cell)


def test_a_narrower_promise_names_the_device_it_applies_to():
    """Every bullet under the narrower-promise heading starts with where it holds."""
    page = _overview()
    section = page.split("## Where a device gets a narrower promise", 1)[1].split("\n## ", 1)[0]
    bullets = [line for line in section.splitlines() if line.startswith("- ")]
    assert bullets, section
    assert len(bullets) == len(set(bullets)), "one device and promise, two bullets"
    for bullet in bullets:
        assert bullet.startswith("- On "), bullet
    assert any(bullet.startswith("- On a Zephyr board, ") for bullet in bullets), bullets
    assert any(
        bullet.startswith("- On a console whose host record sets `console_options.")
        for bullet in bullets
    ), bullets


def test_the_zephyr_colour_removal_is_with_the_zephyr_promise_not_with_the_unmeasured():
    from otto.host.command_frame import ZEPHYR_LEVEL_SEQUENCES

    page = _overview()
    narrower = page.split("## Where a device gets a narrower promise", 1)[1].split("\n## ", 1)[0]
    undefined = page.split("## Undefined: never measured", 1)[1].split("\n## ", 1)[0]
    for sequence in ZEPHYR_LEVEL_SEQUENCES:
        spelled = f"`{sequence.encode('unicode_escape').decode('ascii')}`"
        assert spelled in narrower, spelled
        assert spelled not in undefined, spelled
    for command in COMMAND_PAGES:
        child = render_command_contracts()[f"{command}.md"]
        assert "{ref}`Where a device gets a narrower promise <command-contracts-narrower>`" in child
        for sequence in ZEPHYR_LEVEL_SEQUENCES:
            assert sequence.encode("unicode_escape").decode("ascii") not in child, command


def test_the_zephyr_recordings_say_what_the_undefined_bullet_relies_on():
    """The recorded facts the page's Zephyr bullet is derived from, pinned.

    README caveats 2 and 4: empty output was recorded on 2.7 only (``devmem``),
    leading spaces are recorded (``help``), trailing spaces never are.
    """
    from scripts.render_support_matrix import zephyr_recorded

    recorded = zephyr_recorded()
    assert recorded.releases == ["zephyr-2.7", "zephyr-3.7", "zephyr-4.4"], recorded
    assert recorded.empty_on == ["zephyr-2.7"], recorded
    assert recorded.leading_spaces is True
    assert recorded.trailing_spaces is False
    page = _overview()
    assert "empty output on Zephyr 3.7 and 4.4 (on Zephyr 2.7 a command" in page
    assert "spaces at the end of a line (spaces at the start of a line" in page


def test_the_zephyr_undefined_bullet_follows_the_recordings():
    """A recording that showed trailing spaces and empty output everywhere drops both clauses."""
    from scripts.render_support_matrix import ZephyrRecorded, _zephyr_unrecorded

    releases = ["zephyr-2.7", "zephyr-3.7"]
    full = ZephyrRecorded(
        releases=releases, empty_on=releases, leading_spaces=True, trailing_spaces=True
    )
    bullet = _zephyr_unrecorded(full)
    assert "empty output" not in bullet, bullet
    assert "spaces at the" not in bullet, bullet
    bare = ZephyrRecorded(
        releases=releases, empty_on=[], leading_spaces=False, trailing_spaces=False
    )
    bullet = _zephyr_unrecorded(bare)
    assert "empty output on Zephyr 2.7 and 3.7;" in bullet, bullet
    assert "spaces at the start of a line" in bullet, bullet


def test_the_timeout_promise_is_said_where_it_is_checked_and_nowhere_narrower():
    """`applicable_cell` drops only Zephyr cells: every other kind, console-served
    BusyBox and the no-lab kinds included, is collected, and the pages say exactly that.

    The overview states no host list for the timeout (it is not common to every
    command); each command's timeout row names only the Zephyr board.
    """
    row = next(row for row in contract_rows() if row.surface_id == "timeout")
    collected = collected_cells(row.contract, _suite_cells(), applies=_domain_of(row.contract))
    kinds = {cell.kind for cell in collected}
    assert kinds == set(HOST_KIND_VOICE) - {"bed-zephyr", "bed-container", "bed-ftp-jail"}, kinds
    assert any(c.kind == "bed-busybox" and c.cell.term == "console" for c in collected)
    assert "The timeout promise is checked on" not in _overview()
    domain = [note for note in row.notes if note.entry is None]
    assert [note.short for note in domain] == ["not on a Zephyr board"], domain
    pages = render_command_contracts()
    run_cell = _contract_row_line(pages["run.md"], "timeout", "run").split("|")[2]
    assert run_cell.strip().startswith("not on a Zephyr board (note "), run_cell
    assert ";" not in run_cell, "run's timeout is checked on every other kind of host"


def test_the_contract_page_says_what_a_promise_id_is_and_how_zephyr_exit_codes_read():
    pages = render_command_contracts()
    page = pages["index.md"]
    assert (
        "Each promise has a **Promise id**: a fixed name, shared by every command's\n"
        "page and by the support matrix. The `exec-` at the start of most ids is\n"
        "historical; it does not mean the `exec` command." in page
    )
    for command in COMMAND_PAGES:
        assert "{ref}`Promise id <command-contracts-promise-id>`" in pages[f"{command}.md"]
    assert "(command-contracts-promise-id)=" in page
    assert "`-8` for an unknown command" in page
    assert "```{doctest}\n>>> from otto.result import CommandResult" in page
    for word in ("**term**", "**session**", "**entry**", "**kind of host**", "**test bed**"):
        assert word in page, word
    assert "lab entry" not in page, "entry means only the call you made"
    assert "`expects` (patterns otto answers while" in pages["exec.md"]
    assert "**proxied** (otto logs in as one account" in pages["exec.md"]
    for text in pages.values():
        assert "draws a sample" not in text


def test_a_per_entry_table_names_no_entry_and_drops_a_note_its_only_list_rules_out():
    """An entry's table does not repeat its entry, nor a note its "only on" note covers.

    No entry is checked only on some hosts today, so the ruling-out is driven
    over a row built here: an entry checked only on SSH hosts does not carry
    the Zephyr note, true but already implied, that the other entry does.
    """
    pages = render_command_contracts()
    rows = contract_rows()
    for row in rows:
        for entry in _paged_entries(row):
            page = pages[f"{ENTRY_VOICE[entry].page}.md"]
            cell = _contract_row_line(page, row.surface_id, entry).split("|")[2]
            for other in _entry.ALL_ENTRIES:
                assert f"`{other}`" not in cell, (row.surface_id, entry, cell)
    timeout = next(row for row in rows if row.surface_id == "timeout")
    zephyr = next(note for note in timeout.notes if note.entry is None)
    assert zephyr.text.startswith("Not checked on a Zephyr board"), zephyr
    assert zephyr in timeout.notes_for("run")
    assert zephyr in timeout.notes_for("exec")
    only_ssh = NotChecked(
        short="only on some hosts",
        text="Checked only on SSH hosts.",
        entry="exec",
        hosts=frozenset({("bed-unix", "ssh")}),
        only=True,
    )
    built = dataclasses.replace(timeout, notes=[zephyr, only_ssh])
    assert built.notes_for("exec") == [only_ssh]
    assert built.notes_for("run") == [zephyr]


def test_every_exception_link_on_a_command_page_has_readable_text():
    from scripts.render_support_matrix import exception_label

    pages = render_command_contracts()
    for command in COMMAND_PAGES:
        section = pages[f"{command}.md"].split("## Declared exceptions and undefined", 1)[1]
        links = [line for line in section.splitlines() if line.startswith("- {ref}`")]
        assert links, command
        for item in declared_limitations():
            assert f"- {{ref}}`{exception_label(item)}`" not in section, (command, item.where)
        for link in links:
            text = link.removeprefix("- {ref}`").split(" <", 1)[0]
            assert text[0].isupper(), link
            assert " " in text, link
            assert "`" not in text, link


def test_the_timed_out_fields_on_the_overview_come_from_the_one_builder(monkeypatch):
    """The overview prints what ``timed_out_result`` builds, so changing it changes the page."""
    import dataclasses as _dc

    from otto.host import session

    page = _overview()
    real = session.timed_out_result
    example = real(cmd="x", timeout=5.0, output=session.ExecOutput())
    assert f"`Status.{example.status.name}`, `retcode` `{example.retcode}`" in page
    assert f"`{example.output.splitlines()[0]}`" in page
    monkeypatch.setattr(
        session, "timed_out_result", lambda **kw: _dc.replace(real(**kw), retcode=-7)
    )
    assert "`retcode` `-7`" in _overview()


def test_the_overview_names_the_containers_it_covers_and_their_break():
    """The page names each container the suite starts, and the known break checked there.

    The sentence is written by hand (``scripts/render_support_matrix.py``), so
    this holds it to the containers the suite declares
    (``tests/conformance/_container_cells.py``): one added or dropped reddens
    here until the sentence is reworded.
    """
    text = " ".join(_overview().split())
    for cell in CONTAINER_CELLS:
        distro = cell.image.partition(":")[0]
        assert distro in text.lower(), f"the overview does not name the {cell.image} container"
    assert "reach two containers" in text
    assert len(CONTAINER_CELLS) == 2


def test_an_exception_section_does_not_repeat_its_table_summary():
    page = _overview()
    for item in declared_limitations():
        if not item.limitation.summary:
            continue
        assert page.count(_escaped(item.limitation.summary)) == 1, item.where


def test_the_overview_names_every_term_each_kind_is_reached_over_and_glosses_its_words():
    from scripts.render_support_matrix import GLOSSARY

    page = _overview()
    for cell in _suite_cells():
        if cell.cell.term == "local" or cell.kind == "loopback-ssh":
            continue
        line = next(
            line
            for line in page.splitlines()
            if line.startswith(
                f"- **{HOST_KIND_VOICE[cell.kind][0].upper()}{HOST_KIND_VOICE[cell.kind][1:]}**"
            )
        )
        assert f"`{cell.cell.term}`" in line, (cell.kind, line)
    for word in GLOSSARY:
        assert f"- **{word}**: " in page, word


def test_a_known_gap_is_published_on_its_command_page_only():
    from scripts.render_support_matrix import KNOWN_GAPS, known_gaps_label

    pages = render_command_contracts()
    # A page carries the section only when it has a gap to list: `exec`'s is the
    # line-length record its long-command row is checked against.
    assert "### Known gaps" in pages["exec.md"]
    assert "run-command-line-length" in pages["exec.md"].split("### Known gaps", 1)[1]
    for command in KNOWN_GAPS:
        tail = pages[f"{command}.md"].split("## Declared exceptions and undefined", 1)[1]
        assert f"({known_gaps_label(command)})=" in tail
        assert "### Known gaps (not device limitations)" in tail
        for gap in KNOWN_GAPS.get(command, []):
            assert f"- {gap}" in tail
        # Only its own page carries a command's gaps.
        other = pages["exec.md" if command == "run" else "run.md"]
        assert not any(gap in other for gap in KNOWN_GAPS.get(command, [])), command


def test_the_sudo_forms_are_declared_on_the_exec_page_only_and_are_not_a_gap():
    from scripts.render_support_matrix import HOST_OPTION_FORMS, host_option_forms_label

    pages = render_command_contracts()
    tail = pages["exec.md"].split("## Declared exceptions and undefined", 1)[1]
    forms = tail.split("### Per-host forms", 1)
    assert f"({host_option_forms_label('exec')})=" in tail
    for form in HOST_OPTION_FORMS["exec"]:
        assert f"- {form}" in forms[1]
        assert form not in forms[0]
        assert form not in pages["run.md"]
    declared = "\n".join(HOST_OPTION_FORMS["exec"])
    for need in ("sudo_form", "`shell`", "`validate`", "login's shell", "timestamp_timeout=0"):
        assert need in declared, need


def test_per_host_forms_keyed_to_a_command_with_no_page_are_refused(monkeypatch):
    import scripts.render_support_matrix as rsm

    monkeypatch.setitem(rsm.HOST_OPTION_FORMS, "nonesuch", ["a form"])
    with pytest.raises(ValueError, match="per-host forms keyed to 'nonesuch'"):
        rsm._check_page_mapping()


def test_a_known_gap_keyed_to_a_command_with_no_page_is_refused(monkeypatch):
    import scripts.render_support_matrix as rsm

    monkeypatch.setitem(rsm.KNOWN_GAPS, "nonesuch", ["a gap"])
    with pytest.raises(ValueError, match="known gap keyed to 'nonesuch'"):
        rsm._check_page_mapping()


def test_a_host_every_entry_withholds_is_not_merged_into_the_domain_note():
    """An exec-only contract's domain note names only hosts an exec entry reaches.

    A BusyBox-artifact cell is ``run`` only, so ``exec-isolated`` (which declares
    exec entries alone) withholds it for the entry's reason, in a note of its
    own, never under the domain's narrowing.
    """
    from tests.conformance._entry import ENTRY_REASON, EXEC

    cells = _suite_cells()
    surface = next(s for s in SURFACES if s.id == "exec-isolated")
    assert "run" not in entries_declared(surface.contract)
    notes = not_checked_notes(
        surface.id, surface.contract, cells, applies=_domain_of(surface.contract)
    )
    artifact = HOST_KIND_VOICE["busybox-artifact"]
    domain_notes = [note for note in notes if note.entry is None]
    assert domain_notes, notes
    for note in domain_notes:
        assert artifact not in note.text, note.text
        assert all(kind != "busybox-artifact" for kind, _ in note.hosts), note.hosts
    assert any(
        note.entry == EXEC and artifact in note.text and ENTRY_REASON[EXEC] in note.text
        for note in notes
    ), notes


def test_the_long_exec_is_not_promised_on_the_bed_hosts_it_does_not_run_on(monkeypatch):
    """The long-``exec`` promise names the bed hosts outside its one bed cell, in either venue.

    Its domain is read off each cell, so the note is the same whether or not
    the bed is the venue of the process that renders the page.
    """
    surface = next(s for s in SURFACES if s.id == "failure-long-exec")
    named = []
    for bed in ("", "1"):
        monkeypatch.setenv("OTTO_CONFORMANCE_BED", bed)
        notes = not_checked_notes(
            surface.id, surface.contract, _suite_cells(), applies=_domain_of(surface.contract)
        )
        named.append({kind for note in notes if note.entry is None for kind, _ in note.hosts})
    assert named[0] == named[1]
    assert {"bed-unix", "bed-zephyr", "bed-busybox"} <= named[0], named[0]


def test_every_part_of_a_promise_no_device_proves_is_a_note_in_every_entry_s_table():
    """``exec-options``' arms that run on no device are qualified on the page, per entry."""
    from scripts.render_support_matrix import VOICE

    row = next(row for row in contract_rows() if row.surface_id == "exec-options")
    unproven = VOICE["exec-options"].unproven
    assert len(unproven) == 2
    everywhere = {u.text for u in unproven if not u.kinds}
    zephyr = next(u.text for u in unproven if u.kinds == ["bed-zephyr"])
    for entry in row.entries:
        assert everywhere <= {note.text for note in row.notes_for(entry)}, entry
    assert zephyr in {note.text for note in row.notes_for("run")}


@pytest.mark.parametrize("page", ["run.md", "exec.md"])
def test_a_not_checked_cell_lists_its_notes_in_page_order(page):
    """The committed pages, which ``render_support_matrix --check`` keeps generated."""
    from tests._fixtures.paths import TESTS_ROOT

    text = (TESTS_ROOT.parent / "docs" / "command-contracts" / page).read_text()
    for line in text.splitlines():
        numbers = [int(n) for n in re.findall(r"\(note (\d+)\)", line)]
        assert numbers == sorted(numbers), line


def test_a_command_page_lists_what_fails_through_its_own_entries_alone():
    """A defect of `exec` is not news to a reader of `run`, nor one of either to a session's."""
    listed = {
        entry: _rows_and_issues(known_failure_lines(list(VOICE), entry=entry))
        for entry in ("run", "exec", "session")
    }
    assert ("identity-command", "1823") in listed["run"] & listed["exec"]
    assert listed["session"] == {("answer-traced-prior", "1906"), ("answer-traced-at-open", "1986")}
    pages = render_command_contracts()
    for command in ("run", "exec"):
        known = pages[f"{command}.md"].partition("### Known gaps")[2].partition("\n### ")[0]
        assert ("failure-long-exec" in known) is (command == "exec")
        assert ("failure-container-stop" in known) is (command == "exec")
        for line in known_failure_lines([row.surface_id for row in contract_rows()], entry=command):
            assert known.count(f"- {line}\n") == 1, line


def _rows_and_issues(lines: "list[str]") -> "set[tuple[str, str]]":
    """The row and the issue each known failure's line names."""
    found = set()
    for line in lines:
        named = re.match(r"(?:- )?`([a-z-]+)`: .* \(issue #(\d+)(?:, \[.*\))?\)\.$", line)
        assert named is not None, line
        found.add((named[1], named[2]))
    return found


_EVERY_SHELL = {
    ("answer-traced-prior", "1906"),
    ("answer-traced-at-open", "1986"),
    ("answer-first-expect", "1890"),
    ("answer-backreference", "1683"),
    ("put-placement", "2290"),
    ("transfer-path-duplicate", "1670"),
    ("transfer-path-tilde", "1722"),
    ("transfer-path-named-home", "1722"),
}
_KNOWN_FAILURES = {
    "bed-unix": {
        *_EVERY_SHELL,
        ("identity-command", "1823"),
        ("identity-command", "2211"),
        ("identity-command-root-refused", "2211"),
        ("identity-login", "1823"),
        ("identity-login", "1995"),
        ("identity-login-library", "1823"),
        ("identity-login-library", "1995"),
        ("identity-login-library-as-user", "2320"),
        ("identity-transfer", "1823"),
        ("identity-transfer", "2275"),
        ("identity-transfer", "2283"),
        ("identity-transfer", "2284"),
        ("identity-transfer", "2306"),
        ("identity-transfer-console-refused", "2284"),
        ("identity-transfer-console-refused", "2306"),
        ("transfer-path-space", "1671"),
        ("transfer-path-semicolon", "1671"),
        ("transfer-path-relative-user", "1722"),
        ("transfer-path-relative-user", "2275"),
        ("transfer-path-relative-user", "2283"),
        ("transfer-path-relative-user", "2306"),
        ("transfer-path-relative-user-console-refused", "2306"),
    },
    "bed-busybox": {*_EVERY_SHELL, ("failure-long-exec", "1223")},
    "bed-zephyr": {
        ("transfer-path-space", "1907"),
        ("transfer-path-duplicate", "1670"),
        ("answer-first-expect", "1890"),
    },
    "bed-container": {("failure-container-stop", "1200")},
    "bed-ftp-jail": {("transfer-path-checksum", "2062"), ("transfer-path-space", "2062")},
}
"""What is known to fail on each kind of host, by row and issue, written out: a reader asks for
their own kind of host, so one of another's in its list is as wrong as one missing."""


def _known_failures_by_kind(page: str) -> "dict[str, set[tuple[str, str]]]":
    """The lists of *page*'s known failures, by the kind of host each is headed with."""
    section = page.partition("\n(known-failures)=\n")[2].partition("\n## Transfer progress")[0]
    found: "dict[str, set[tuple[str, str]]]" = {}
    for kind, words in HOST_KIND_VOICE.items():
        head = f"\n### Known failures on {words}\n"
        if head in section:
            own = section.partition(head)[2].partition("\n#")[0].partition("\nThis is refused")[0]
            own = own.partition("\nThis is not covered")[0]
            found[kind] = _rows_and_issues(re.findall(r"^- .*", own, re.MULTILINE))
    return found


def test_the_page_lists_what_is_known_to_fail_on_each_kind_of_host():
    """Of every route that is asked, whatever a run measured."""
    assert _known_failures_by_kind(_page()) == _KNOWN_FAILURES


def test_every_known_failure_of_an_entry_stands_where_that_entry_s_promises_do():
    """On its command's page, or under its heading on the overview where it has none: else the
    promise beside it is untrue on that device and nothing says so."""
    pages = render_command_contracts()
    seen = set()
    for failing, cell in failing_routes(BED):
        if not cell.entry:
            continue  # a transfer: the page of results has it, asserted above
        seen.add(cell.entry)
        if cell.entry in ENTRY_VOICE:
            page = pages[f"{ENTRY_VOICE[cell.entry].page}.md"]
            known = page.partition("### Known gaps")[2].partition("\n### ")[0]
        else:
            heading = UNPAGED_ENTRY_VOICE[cell.entry][0]
            known = pages["index.md"].partition(f"\n### {heading}\n")[2].partition("\n(")[0]
        said = f"- `{failing.behaviour}`: {failing.says[:1].upper()}{failing.says[1:]} (issue #"
        assert f"{said}{failing.issue}" in known, (cell.entry, failing.sentence)
    assert seen >= {"run", "exec", "session", "login"}


def test_the_page_links_the_registry_of_gaps_and_the_page_that_explains_them():
    page = _page()
    assert "{data}`~otto.host.userland.GAPS`" in page
    assert "{doc}`subsystems/busybox-support`" in page


def test_a_row_without_words_is_refused_and_no_page_is_written(tmp_path, monkeypatch):
    voice = {name: words for name, words in VOICE.items() if name != "transfer-mode"}
    monkeypatch.setattr("scripts.render_support_matrix.VOICE", voice)
    page = tmp_path / "support-matrix.md"
    assert render_main(["--page", str(page)]) == 1
    assert not page.exists()
    # Words that say nothing of an entry a command page prints are none.
    mute = dataclasses.replace(VOICE["exec-exit-code"], capability="")
    monkeypatch.setattr("scripts.render_support_matrix.VOICE", VOICE | {"exec-exit-code": mute})
    with pytest.raises(ValueError, match="'exec-exit-code' has no words"):
        render_command_contracts()


def test_the_known_failures_are_linked_from_the_top_of_the_page_and_from_the_contracts():
    page = _page()
    assert page.count("\n(known-failures)=\n\n## Known failures") == 1
    link = "{ref}`Known failures <known-failures>`"
    top = page.partition("\n(matrix-grid)=\n")[0]
    assert link in top
    for kind in _KNOWN_FAILURES:
        words, label = HOST_KIND_VOICE[kind], f"known-failures-{kind}"
        assert f"{{ref}}`{words} <{label}>`" in top
        assert page.count(f"\n({label})=\n\n### Known failures on {words}\n") == 1
    checked = _overview().partition("## How otto checks a contract")[2].partition("\n## ")[0]
    assert link in checked


def _expected_rows(page: str) -> "dict[tuple[str, str], str]":
    """The expected table: (promise, kind of host) -> its cell."""
    table = page.partition("\n## What is expected\n")[2].partition("\n- **works**")[0]
    rows = [
        [cell.strip() for cell in line.strip("|").split(" | ")]
        for line in table.splitlines()
        if line.startswith("| `")
    ]
    cells = {
        (row[0].split("`")[1], kind): cell
        for row in rows
        for kind, cell in zip(("bed-unix", "bed-busybox", "bed-zephyr"), row[1:], strict=True)
    }
    # A kind of host that few promises are asked of has a line under the table.
    for kind in ("bed-container", "bed-ftp-jail"):
        (line,) = re.findall(rf"^- On {HOST_KIND_VOICE[kind]}, (.*)$", table, re.MULTILINE)
        *facts, rest = line.split("; ")
        assert rest == "every other promise is not covered there."
        for fact in facts:
            names, _, word = fact.partition(": ")
            cells |= {(name, kind): word for name in re.findall(r"`([a-z-]+)`", names)}
    return cells


def test_every_known_failure_is_marked_in_the_table_and_told_with_its_issue():
    """A cell that hides one behind a neutral word would leave the reader with a promise that
    does not hold: each is "known to fail" or "differs by route", with a link to the sentence
    and the issue of each entry."""
    page = _page()
    rows = _expected_rows(page)
    told = re.sub(r"\s+", " ", page)
    for kind, known in _KNOWN_FAILURES.items():
        for surface, _ in known:
            link = f"<known-failures-{kind}>`"
            assert rows[surface, kind] in (
                f"{{ref}}`known to fail {link}",
                f"{{ref}}`differs by route {link}",
            ), (surface, kind)
    # An entry of a control says what the check's own control leaves behind, beside its contract's.
    failing = [
        one
        for found in entries().values()
        for one in found
        if one.kind == KNOWN_FAILURE and one.item == CONTRACT
    ]
    assert failing
    for entry in failing:
        assert entry.says[1:] in told, entry
        assert f"(issue #{entry.issue}" in told, entry


def test_each_word_of_the_expected_table_is_given_where_it_is_true():
    rows = _expected_rows(_page())
    assert rows["exec-exit-code", "bed-unix"] == "works"
    assert rows["exec-failure-in-sequence", "bed-zephyr"] == "works"
    assert rows["typed-input", "bed-zephyr"] == "not covered"
    assert rows["login-frame", "bed-container"] == "works"
    assert ("exec-exit-code", "bed-container") not in rows, "said of every other promise at once"
    assert rows["transfer-mode", "bed-zephyr"] == "{ref}`refused <known-failures-bed-zephyr>`"
    assert rows["answer-first-expect", "bed-zephyr"].startswith("{ref}`known to fail ")
    assert rows["terminal-switch", "bed-unix"].startswith("{ref}`differs by route ")
    assert rows["exec-options", "bed-zephyr"].startswith("{ref}`partly refused <")
    assert rows["exec-options", "bed-busybox"].startswith("{ref}`works, partly covered <")


def test_a_promise_that_is_narrower_somewhere_links_to_what_holds_there():
    table = _page().partition("\n## What is expected\n")[2].partition("\n- **works**")[0]
    rows = [line for line in table.splitlines() if line.startswith("| `")]
    linked = {row.split("`")[1] for row in rows if "<command-contracts-narrower>" in row}
    narrower = {surface for surface, voice in VOICE.items() if voice.branches}
    assert linked == narrower
    assert linked
    # The measured table too: in words where it is read outside the docs, as a job's summary is.
    for docs, said in ((True, "<command-contracts-narrower>"), (False, " (narrower on some hosts")):
        table = measured_table(_results(green=True), in_docs=docs)
        rows = [line for line in table if line.startswith("| `")]
        assert {row.split("`")[1] for row in rows if said in row} == narrower
        assert docs or not any("{ref}" in row for row in rows)


def _refused_lines(page: str) -> "dict[str, dict[str, str]]":
    """By kind of host, each promise whose refusal the page says is documented, with its line."""
    found = {}
    for kind in HOST_KIND_VOICE:
        own = page.partition(f"\n(known-failures-{kind})=\n")[2].partition("\n(known-failures-")[0]
        said = own.partition("\nThis is refused, as documented:\n")[2].partition("\nThis is ")[0]
        found[kind] = {
            line.split("`")[1]: line for line in re.findall(r"^- .*", said, re.MULTILINE)
        }
    return found


def test_a_refusal_that_is_known_to_fail_is_not_listed_as_one_that_holds():
    """Otto does not refuse it there today, whatever it is to do; and a line that holds on some
    routes only says so. A device whose refusal holds is never said to be able to."""
    refused = _refused_lines(_page())
    assert not any("transfer-path-named-home" in lines for lines in refused.values())
    some = refused["bed-unix"]["identity-transfer-console-refused"]
    assert some.endswith("Not on every route: the list above says where it fails.")
    for surface in ("transfer-mode", "transfer-recursive"):
        assert "Not on every route" not in refused["bed-zephyr"][surface]
        assert _expected_rows(_page())[surface, "bed-zephyr"].startswith("{ref}`refused <")


def test_a_page_with_no_known_failure_says_so_and_keeps_what_is_refused(monkeypatch):
    monkeypatch.setattr("scripts.render_support_matrix._bed_failures", list)
    page = _page()
    assert "\nNo failure is known on any kind of host.\n" in page
    assert "This is known to fail" not in page
    assert "### Known failures on" not in page
    assert "### Exceptions on a Zephyr board" in page
    assert "A directory cannot be moved to or from a Zephyr device." in page


def test_each_kind_of_host_names_the_versions_its_promises_are_tested_on():
    """A reader looks for the version they run; the lab data is the one list of them. The netcat
    checks have a page of their own, so a host that only they reach is not one."""
    page = _page()
    drawn = {
        (one.resolved.kind, profile_for(one.resolved.cell.element))
        for one in promised_items(BED)
        if one.promise.drawn and one.promise.behaviour != NETCAT
    }
    for kind, name in (("bed-busybox", "BusyBox"), ("bed-zephyr", "Zephyr")):
        own = page.partition(f"\n(known-failures-{kind})=\n")[2].partition("\n(known-failures-")[0]
        (versions,) = re.findall(rf"\. Tested on {name} ([\d., and]+)\.\n", own)
        listed = re.findall(r"\d+(?:\.\d+)+", versions)
        assert {(kind, f"{name.lower()}-{one}") for one in listed} == {
            one for one in drawn if one[0] == kind
        }
        assert listed == sorted(listed, key=lambda one: [int(part) for part in one.split(".")])
    assert page.count(" Tested on ") == 2, "no version is known of the other kinds"


def _results(*, green: bool) -> dict:
    """A run that measured five routes of one promise on GNU/Linux: one worked, one failed with
    other parts that worked, one refused a part, one refused all, and one worked while its control
    did not."""
    routes = [
        one.promise.route
        for one in promised_items(BED)
        if one.promise.behaviour == "identity-command" and one.resolved.kind == "bed-unix"
    ][:5]
    beside = [[], [], [], [], ["the control"]]
    parts = [
        {"a": "worked"},
        {"a": "worked", "b": "failed", "c": "not asked"},
        {"a": "worked", "b": "refused", "d": "not covered"},
        {"a": "refused", "b": "refused"},
        {"a": "worked"},
    ]
    return {
        "date": "2027-01-02",
        "commit": "0123456789abcdef",
        "green": green,
        "routes": [
            {"behaviour": "identity-command", "route": route, "parts": said, "beside": also}
            for route, said, also in zip(routes, parts, beside, strict=True)
        ],
    }


def test_a_route_with_a_known_failure_is_not_counted_as_worked():
    page = _page(_results(green=True))
    assert (
        "Measured on 2027-01-02 at commit `0123456789ab`, on every route a run draws: as expected."
        in page
    )
    measured = page.partition("\n(matrix-measured)=\n")[2].partition("\n(known-failures)=\n")[0]
    cell = "1 of 5 worked, 2 known to fail, 1 refused as documented, 1 partly refused"
    assert measured.count(f" | {cell} | not covered | not covered |") == 1
    assert "- On a docker container, every other promise" not in measured, "nothing is other"
    assert "- `identity-command` on a GNU/Linux machine: `c` and `d`" in measured


def test_a_red_run_does_not_call_a_failure_known():
    page = _page(_results(green=False))
    assert "**not as expected**" in page
    assert "1 of 5 worked, 2 failed, 1 refused as documented, 1 partly refused" in page


@pytest.mark.parametrize(
    ("stamp", "version", "says"),
    [
        (_A_BRANCH_BUILD, "0.24.0", "/releases/latest/download/conformance-results.json"),
        (
            BuildStamp(is_release=True, base_tag="v0.25.0", commit=None, commits_since=None),
            "0.25.0",
            "/releases/download/v0.25.0/conformance-results.json",
        ),
        (_A_BRANCH_BUILD, "0.23.1", "documentation of the release shows it as a table."),
    ],
    ids=["latest", "a tag", "before any release has one"],
)
def test_the_page_names_the_measured_results_of_its_own_release(stamp, version, says):
    page = _page(stamp=stamp, version=version)
    assert says in page
    assert ("/releases/" in page) is (version != "0.23.1")
    section = page.partition("\n(matrix-measured)=\n")[2].partition("\n(known-failures)=\n")[0]
    assert "this table" not in section, "there is none"
    assert "hosted page" in section


def test_the_page_shows_the_table_of_the_file_it_is_given(tmp_path, monkeypatch):
    results = tmp_path / "results.json"
    results.write_text(json.dumps(_results(green=True)), encoding="utf-8")
    monkeypatch.setenv("OTTO_CONFORMANCE_RESULTS", str(results))
    page, families = _rendered_into(tmp_path)
    contracts = tmp_path / "contracts"
    argv = ["--page", str(page), "--families-page", str(families), "--contracts-dir"]
    assert render_main([*argv, str(contracts)]) == 0
    assert "Measured on 2027-01-02" in page.read_text(encoding="utf-8")


def _branch_cells() -> "dict[tuple[str, int], list[ResolvedCell]]":
    """Each variant a page prints, with the cells of both venues it holds for."""
    held: "dict[tuple[str, int], list[ResolvedCell]]" = {
        (surface, number): []
        for surface, voice in VOICE.items()
        for number in range(len(voice.branches))
    }
    for venue in (BED, HERMETIC):
        for one in promised_items(venue):
            if (surface := one.promise.behaviour) == NETCAT:
                continue  # it has a page of its own
            holds = [n for n, arm in enumerate(VOICE[surface].branches) if arm.when(one.resolved)]
            assert len(holds) <= 1, (surface, holds, one.promise.route)
            for number in holds:
                held[surface, number].append(one.resolved)
    return held


def test_each_narrower_promise_holds_somewhere_and_no_two_hold_at_once():
    """And where one names its kinds of host, they are exactly those it holds on in the lab."""
    held = _branch_cells()
    assert len(held) == 12
    for (surface, number), cells in held.items():
        branch = VOICE[surface].branches[number]
        assert cells, (surface, branch.capability)
        if branch.kinds:
            kinds = {cell.kind for cell in cells} & {k for k, v in HOST_KIND_GLOSS.items() if v[1]}
            assert kinds == set(branch.kinds), (surface, branch.capability)


def test_the_two_refusals_of_a_terminal_are_the_ones_the_file_expects():
    refusing = [arm for arm in VOICE["terminal-switch"].branches if "refuse" in arm.capability]
    assert len(refusing) == 2
    asked = 0
    for venue in (BED, HERMETIC):
        for one in promised_items(venue):
            if one.promise.behaviour == "terminal-switch":
                said = any("refuses" in says for says in one.promise.parts.values())
                assert any(arm.when(one.resolved) for arm in refusing) is said, one.promise.route
                asked += said
    assert asked


def _defines(test: str) -> bool:
    """Whether *test* (``path::function``) names a function its file defines at top level."""
    path, _, name = test.partition("::")
    source = CHECKOUT_ROOT / path
    if not source.is_file():
        return False
    tree = ast.parse(source.read_text(encoding="utf-8"))
    return any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
        for node in tree.body
    )


def test_every_double_check_names_a_test_that_exists():
    from scripts.render_support_matrix import DOUBLE_CHECKS

    assert DOUBLE_CHECKS
    for check in DOUBLE_CHECKS:
        assert _defines(check.test), check.test


def test_control_a_double_check_naming_no_test_is_refused():
    assert not _defines("tests/unit/test_support_matrix.py::test_no_such_test")
    assert not _defines("tests/unit/no_such_file.py::test_x")
    assert _defines(
        "tests/unit/test_support_matrix.py::test_control_a_double_check_naming_no_test_is_refused"
    )


def _double_check_rows(page: str) -> "dict[tuple[str, str], str]":
    """The double-check table on *page*: (promise, test) -> its issue cell."""
    section = page.split("## Checked on a double, not on a host", 1)[1].split("\n## ", 1)[0]
    rows = {}
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip("|").split(" | ")]
        if len(cells) == 3 and cells[2].startswith("`tests/"):
            rows[(cells[0], cells[2].strip("`"))] = cells[1]
    return rows


def test_the_page_lists_every_double_check():
    from scripts.render_support_matrix import DOUBLE_CHECKS, _esc

    rows = _double_check_rows(_page())
    assert len(rows) == len(DOUBLE_CHECKS)
    for check in DOUBLE_CHECKS:
        cell = rows[(_esc(check.what), check.checked_by)]
        when = f" ({check.only_on} only)" if check.only_on else ""
        assert cell == (f"#{check.issue}{when}" if check.issue else "holds"), check.test


def _param_id(param: object) -> str:
    return param.id if param.id is not None else str(param.values[0])


def _xfail_marks(test: str, params: "tuple[str, ...]" = ()) -> "list[pytest.Mark]":
    """The expected-failure marks *test* carries: on itself, and on each parameter whose id
    is in *params* (every parameter where *params* is empty). A named parameter the test
    does not have fails."""
    import importlib

    path, name = test.split("::")
    module = importlib.import_module(path.removesuffix(".py").replace("/", "."))
    function = getattr(module, name)
    own = list(getattr(function, "pytestmark", []))
    marks = [m for m in own if m.name != "parametrize"]
    found = set()
    for mark in own:
        if mark.name == "parametrize":
            for param in mark.args[1]:
                pid = _param_id(param) if hasattr(param, "values") else str(param)
                if not params or pid in params:
                    found.add(pid)
                    marks += list(getattr(param, "marks", ()))
    missing = set(params) - found
    assert not missing, f"{test} has no parameter {sorted(missing)}"
    return [m for m in marks if m.name == "xfail"]


def double_check_pinned(check, break_issues: "set[int]") -> None:
    """A row with issue N is a strict expected failure naming (#N) on each parameter it
    names, or, where its test carries no expected failure, a break the record's table files
    under N; a row that holds has no expected failure. A row declared for some interpreters
    only is a conditional mark whose reason names them; a row declared for all is an
    unconditional one."""
    marks = _xfail_marks(check.test, check.params)
    reasons = [m.kwargs.get("reason", "") for m in marks]
    if check.issue is None:
        assert not reasons, f"{check.test} holds on the page, yet fails as expected: {reasons}"
        return
    if not marks and check.issue in break_issues:
        return
    for pid in check.params or (None,):
        on = _xfail_marks(check.test, (pid,)) if pid is not None else marks
        assert on, f"{check.checked_by}: {pid or 'the test'} names no (#{check.issue}): {reasons}"
        for mark in on:
            reason = mark.kwargs.get("reason", "")
            assert f"(#{check.issue})" in reason, (
                f"{check.checked_by}: {pid or 'the test'} names no (#{check.issue}): {reason}"
            )
            assert mark.kwargs.get("strict") is True, f"{check.checked_by}: not strict: {mark}"
            assert_scoped_as_declared(check, mark)


def marked_params(test: str) -> "set[str]":
    """The parameter ids of *test* that carry an expected failure."""
    import importlib

    path, name = test.split("::")
    module = importlib.import_module(path.removesuffix(".py").replace("/", "."))
    found = set()
    for mark in getattr(getattr(module, name), "pytestmark", []):
        if mark.name == "parametrize":
            for param in mark.args[1]:
                if any(m.name == "xfail" for m in getattr(param, "marks", ())):
                    found.add(_param_id(param))
    return found


def assert_rows_cover_marks(checks) -> None:
    """The rows naming one test together name every parameter of it that is marked to fail
    (a row naming none covers them all)."""
    by_test: dict[str, set[str] | None] = {}
    for check in checks:
        if check.issue is None:
            continue
        if not check.params:
            by_test[check.test] = None
        elif by_test.get(check.test, set()) is not None:
            by_test[check.test] = by_test.get(check.test, set()) | set(check.params)
    for test, named in by_test.items():
        missing = set() if named is None else marked_params(test) - named
        assert not missing, f"{test}: no row names the marked parameters {sorted(missing)}"


def test_the_double_check_rows_cover_every_marked_parameter():
    from scripts.render_support_matrix import DOUBLE_CHECKS

    assert_rows_cover_marks(DOUBLE_CHECKS)


def test_control_a_marked_parameter_no_row_names_is_refused():
    from scripts.render_support_matrix import DoubleCheck

    fails = "tests/unit/host_record/test_failure_lost_connection.py::"
    fails += "test_every_drop_is_told_one_way_on_the_route"
    with pytest.raises(AssertionError, match="command-line"):
        assert_rows_cover_marks([DoubleCheck("x", fails, 1284, params=("run", "exec"))])
    assert_rows_cover_marks(
        [
            DoubleCheck("x", fails, 1284, params=("run", "exec")),
            DoubleCheck("x", fails, 1285, params=("exec-or-unreachable", "command-line")),
        ]
    )


def test_control_a_second_mark_with_another_issue_is_refused(monkeypatch):
    from scripts.render_support_matrix import DoubleCheck

    marks = [
        pytest.mark.xfail(strict=True, reason="it fails (#9)").mark,
        pytest.mark.xfail(strict=True, reason="it fails (#8)").mark,
    ]
    monkeypatch.setattr(sys.modules[__name__], "_xfail_marks", lambda test, params=(): marks)
    with pytest.raises(AssertionError, match="names no"):
        double_check_pinned(DoubleCheck("x", "t::f", 9), set())


def assert_scoped_as_declared(check, mark: "pytest.Mark") -> None:
    """*mark* is conditional exactly where *check* is declared for some interpreters only,
    and then its reason names them."""
    if check.only_on is None:
        assert not mark.args, f"{check.test}: (#{check.issue}) is conditional: {mark}"
        return
    refused = f"{check.test}: (#{check.issue}) is not conditional on {check.only_on}"
    assert mark.args, f"{refused}: {mark}"
    assert check.only_on in mark.kwargs["reason"], f"{refused}: {mark}"


def _break_issues() -> "set[int]":
    from tests.unit.host_record._breaks import BREAKS

    return {b.issue for b in BREAKS.values() if b.issue is not None}


def test_every_double_check_issue_is_the_one_its_test_names():
    from scripts.render_support_matrix import DOUBLE_CHECKS

    for check in DOUBLE_CHECKS:
        double_check_pinned(check, _break_issues())


def test_control_a_double_check_with_the_wrong_issue_or_a_false_hold_is_refused():
    from scripts.render_support_matrix import DoubleCheck

    lost = "tests/unit/host_record/test_failure_lost_connection.py::"
    fails = lost + "test_every_drop_is_told_one_way_on_the_route"
    holds = lost + "test_each_drop_is_told_alike_by_run_and_exec"
    told = lost + "test_a_drop_is_never_told_as_the_commands_timeout"
    with pytest.raises(AssertionError, match="names no"):
        double_check_pinned(DoubleCheck("x", fails, 9, params=("run",)), set())
    with pytest.raises(AssertionError, match="names no"):
        double_check_pinned(DoubleCheck("x", fails, 1285, params=("run",)), set())
    with pytest.raises(AssertionError, match="names no"):
        double_check_pinned(DoubleCheck("x", fails, 1284, params=("run", "command-line")), set())
    with pytest.raises(AssertionError, match="has no parameter"):
        double_check_pinned(DoubleCheck("x", fails, 1284, params=("nowhere",)), set())
    with pytest.raises(AssertionError, match="holds on the page"):
        double_check_pinned(DoubleCheck("x", fails), set())
    with pytest.raises(AssertionError, match="names no"):
        double_check_pinned(DoubleCheck("x", fails, 9, params=("run",)), {9})
    double_check_pinned(DoubleCheck("x", holds), set())
    double_check_pinned(DoubleCheck("x", holds, 9), {9})
    double_check_pinned(DoubleCheck("x", fails, 1285, params=("command-line",)), set())
    with pytest.raises(AssertionError, match="is conditional"):
        double_check_pinned(DoubleCheck("x", told, 2190, params=("timed-out",)), set())
    with pytest.raises(AssertionError, match=r"not conditional on Python 3\.10"):
        double_check_pinned(DoubleCheck("x", told, 2190, "Python 3.10", ("timed-out",)), set())
    with pytest.raises(AssertionError, match="not conditional"):
        double_check_pinned(DoubleCheck("x", fails, 1284, "Python 3.11 and later", ("run",)), set())
    double_check_pinned(
        DoubleCheck("x", told, 2190, "Python 3.11 and later", ("timed-out",)), set()
    )
    unconditional = pytest.mark.xfail(reason="on Python 3.11 and later it fails (#9)").mark
    with pytest.raises(AssertionError, match="not conditional"):
        assert_scoped_as_declared(DoubleCheck("x", told, 9, "Python 3.11 and later"), unconditional)


def test_control_a_mark_that_is_not_strict_is_refused(monkeypatch):
    from scripts.render_support_matrix import DoubleCheck

    lenient = pytest.mark.xfail(strict=False, reason="it fails (#9)").mark
    monkeypatch.setattr(sys.modules[__name__], "_xfail_marks", lambda test, params=(): [lenient])
    with pytest.raises(AssertionError, match="not strict"):
        double_check_pinned(DoubleCheck("x", "t::f", 9), set())


def test_each_gap_a_surface_names_is_registered():
    from otto.host.userland import GAPS

    named = {gap for voice in VOICE.values() for gap in voice.gaps}
    assert named
    assert named <= {one.surface for one in GAPS}
