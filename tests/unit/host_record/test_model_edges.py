"""Edges of the core models: unfinished frames, kinds of entry, the file model's errno, su's env."""

import contextlib
import dataclasses
import pathlib

import pytest

from otto.host.command_frame import BashFrame, ExecRestore, SessionMarkers
from otto.result import CommandResult, ShellResult
from otto.utils import Status

from . import _shell
from ._files import (
    READ,
    ROOT,
    WRITE,
    DeniedError,
    ExistsError,
    Files,
    InvalidError,
    IsDirectoryError,
    NotDirectoryError,
    NotEmptyError,
    NotPermittedError,
    Who,
)
from ._ledger import HarnessFault, Ledger
from ._outcome import COMPLETED, Typed, TypedLine, check, check_command, typed_answer
from ._record import Recorder
from ._shell import LineReader, Script, Shell, default_prompt, load_scripts, not_found
from ._world import ProgramFacts
from .scenarios_ssh import LOGIN, build_world

MARKERS = SessionMarkers.for_session(session_id="0" * 12)
ALICE, BOB = Who(1000, 1000), Who(1001, 1001)


def _shell_with(monkeypatch, *scripts, world=None, user=LOGIN):
    load_scripts()
    monkeypatch.setattr(_shell, "SCRIPTS", [*scripts, *_shell.SCRIPTS])
    ledger = Ledger()
    recorder = Recorder(ledger)
    shell = Shell(world or build_world("base"), recorder, ledger, user=user, channel="c1.ch1")
    return shell, recorder, ledger


def _asks(shell, holes):
    shell.ask("pw: ", lambda answer: None)
    return "", 1


# --- unfinished frames ---


def test_a_channel_that_ends_on_a_pending_prompt_cuts_the_entry_off(monkeypatch):
    shell, recorder, ledger = _shell_with(monkeypatch, Script("ran", "ask", _asks))
    shell.write(BashFrame().frame("ask", m=MARKERS))
    shell.end()
    assert ledger.faults == []
    assert recorder.outside[-1]["step"] == "ended-while-asking"
    assert shell.ran[-1]["cut_off"] is True
    assert "status" not in shell.ran[-1]
    assert shell.ran[-1]["output"] == "pw: "


def test_a_frame_open_as_the_call_ends_marks_its_entry(monkeypatch):
    shell, recorder, _ledger = _shell_with(monkeypatch, Script("ran", "ask", _asks))
    shell.write(BashFrame().frame("ask", m=MARKERS))
    recorder.frames_left_open()
    assert shell.ran[-1]["open_at_call_end"] is True


def test_the_entry_holds_all_a_foreground_program_printed(monkeypatch):
    calc = ProgramFacts(identity="calc", prompt="> ", commands={"1": ("one\n", 0)}, quit="q")
    world = dataclasses.replace(build_world("base"), programs={"calc-tool": calc})
    shell, _recorder, _ledger = _shell_with(monkeypatch, world=world)
    shell.write(BashFrame().frame("calc-tool", m=MARKERS))
    shell.write("1\n")
    shell.write("q\n")
    assert shell.ran[-1]["output"] == "> one\n> "


def test_a_world_program_a_script_matches_is_refused(monkeypatch):
    calc = ProgramFacts(identity="calc", prompt="> ", commands={})
    world = dataclasses.replace(build_world("base"), programs={"id -un": calc})
    with pytest.raises(HarnessFault, match="shadowed by the script"):
        _shell_with(monkeypatch, world=world)


def test_stdin_is_at_eof_in_an_exec_frame_and_after_the_channel_eof(monkeypatch):
    seen = []

    def reads(shell, holes):
        seen.append(shell.stdin_at_eof)
        return "", 0

    shell, _recorder, _ledger = _shell_with(monkeypatch, Script("ran", "reads", reads))
    shell.write(BashFrame().frame("reads", m=MARKERS))
    shell.write(
        BashFrame().frame_exec("reads", m=MARKERS, stdin_eof=True, restore=ExecRestore.BASELINE)
    )
    assert not shell.stdin_at_eof
    assert seen == [False, True]


# --- kinds of entry ---


def _entry(command, **marks):
    return {
        "command": command,
        "user": "alice",
        "cwd": "/",
        "umask": 0o022,
        "output": "x\n",
        "status": 0,
        **marks,
    }


def test_a_result_matches_only_an_entry_of_its_own_kind_and_never_twice():
    ledger = Ledger()
    recorder = Recorder(ledger)
    typed = [_entry("ls", typed=True)]
    framed = CommandResult(status=Status.Success, command="ls", output="x", retcode=0)
    assert check_command(framed, list(typed), recorder, ledger) == {}
    assert len(ledger.faults) == 1
    got = check(Typed((TypedLine("ls", "x"),)), typed, recorder, ledger)
    assert got == {
        "outcome": COMPLETED,
        "commands": [
            {"command": "ls", "ran_as": "alice", "cwd": "/", "umask": "0022", "output": "agrees"}
        ],
    }
    line = ShellResult(status=Status.Success, command="ls", output="x")
    assert check(line, [_entry("ls")], recorder, ledger)["commands"] == [{}]
    ran = [_entry("ls")]
    check_command(framed, ran, recorder, ledger)
    assert ran == []


def test_the_first_entry_in_order_is_taken_and_an_unfinished_one_is_never_agrees():
    ledger = Ledger()
    recorder = Recorder(ledger)
    result = CommandResult(status=Status.Success, command="ls", output="x", retcode=0)
    ran = [_entry("ls", cut_off=True), _entry("ls")]
    assert check_command(result, ran, recorder, ledger)["output"] == "unfinished"
    assert ran == [_entry("ls")]  # the later finished run is not taken in its place


def test_the_entries_no_result_matched_are_listed_on_the_outcome():
    ledger = Ledger()
    recorder = Recorder(ledger)
    result = CommandResult(status=Status.Success, command="ls", output="x", retcode=0)
    got = check(result, [_entry("id -un"), _entry("ls")], recorder, ledger)
    assert got["unmatched"] == ["id -un"]
    own = {**_entry("command -v sudo"), "own": True}
    assert "unmatched" not in check(result, [own, _entry("ls")], recorder, ledger)


def test_the_status_is_compared_where_the_product_returns_one():
    ledger = Ledger()
    recorder = Recorder(ledger)
    ran = [_entry("ls")]
    wrong = CommandResult(status=Status.Failed, command="ls", output="x", retcode=2)
    row = check_command(wrong, ran, recorder, ledger)
    assert (row["status"], row["got_status"], row["model_status"]) == ("disagrees", 2, 0)
    never = CommandResult(status=Status.Failed, command="ls", output="x")
    assert check_command(never, [_entry("ls")], recorder, ledger)["status"] == "not returned"


# --- the file model ---


def _tree(protected: int = 2) -> Files:
    files = Files(protected_regular=protected)
    files.add("/tmp", "d", 0, 0, 0o1777)
    files.add("/tmp/bobs", "f", BOB.uid, BOB.gid, 0o666, b"b")
    files.add("/tmp/dir", "d", ALICE.uid, ALICE.gid, 0o755)
    files.add("/tmp/dir/in", "f", ALICE.uid, ALICE.gid, 0o644)
    files.add("/tmp/empty", "d", ALICE.uid, ALICE.gid, 0o755)
    files.add("/g", "d", 0, BOB.gid, 0o1770)
    files.add("/g/alices", "f", ALICE.uid, ALICE.gid, 0o666)
    return files


def test_listdir_and_may_are_the_public_reads():
    files = _tree()
    assert files.listdir(ALICE, "/tmp") == ["bobs", "dir", "empty"]
    assert files.may(ALICE, "/tmp/bobs", WRITE)
    assert files.may(ALICE, "/tmp/dir/in", WRITE)
    assert not files.may(BOB, "/tmp/dir/in", WRITE)
    assert files.may(BOB, "/tmp/dir/in", READ)
    with pytest.raises(NotDirectoryError):
        files.listdir(ALICE, "/tmp/bobs")


def test_a_write_onto_a_directory_and_a_mkdir_on_a_path_have_their_own_errors():
    files = _tree()
    with pytest.raises(IsDirectoryError):
        files.write(ALICE, "/tmp/dir", b"x", creat=True)
    with pytest.raises(ExistsError):
        files.mkdir(BOB, "/tmp/dir", 0o755)


def test_rename_answers_as_rename_2():
    files = _tree()
    with pytest.raises(IsDirectoryError):
        files.rename(ALICE, "/tmp/dir/in", "/tmp/empty")
    with pytest.raises(NotDirectoryError):
        files.rename(ALICE, "/tmp/empty", "/tmp/dir/in")
    with pytest.raises(NotEmptyError):
        files.rename(ALICE, "/tmp/empty", "/tmp/dir")
    with pytest.raises(InvalidError):
        files.rename(ALICE, "/tmp/dir", "/tmp/dir/sub")
    with pytest.raises(NotPermittedError):
        files.rename(ALICE, "/tmp/bobs", "/tmp/mine")  # sticky: not alice's entry
    files.write(ALICE, "/tmp/alices", b"a", creat=True)
    with pytest.raises(NotPermittedError):
        files.rename(ALICE, "/tmp/alices", "/tmp/bobs")  # sticky: replacing bob's entry
    with pytest.raises(NotPermittedError):
        files.unlink(ALICE, "/tmp/bobs")
    with pytest.raises(NotEmptyError):
        files.unlink(ALICE, "/tmp/dir")
    with pytest.raises(IsDirectoryError):
        files.read(ALICE, "/tmp/dir")
    with pytest.raises(NotDirectoryError):
        files.stat(ALICE, "/tmp/bobs/under")
    with pytest.raises(InvalidError):
        files.rename(BOB, "/tmp/dir", "/tmp/dir/sub")  # EINVAL before any permission
    files.rename(ROOT, "/tmp/bobs", "/tmp/roots")
    files.rename(ALICE, "/tmp/empty", "/tmp/moved")
    assert files.listdir(ROOT, "/tmp") == ["alices", "dir", "moved", "roots"]


def test_protected_regular_refuses_an_o_creat_open_as_proc_5_says():
    with pytest.raises(DeniedError):
        _tree(2).write(ALICE, "/tmp/bobs", b"x", creat=True)
    _tree(2).write(ALICE, "/tmp/bobs", b"x", creat=False)
    _tree(0).write(ALICE, "/tmp/bobs", b"x", creat=True)
    _tree(2).write(BOB, "/tmp/bobs", b"x", creat=True)  # the opener owns it
    with pytest.raises(DeniedError):
        _tree(2).write(ROOT, "/tmp/bobs", b"x", creat=True)  # root too
    with pytest.raises(DeniedError):
        _tree(2).write(BOB, "/g/alices", b"x", creat=True)  # group-writable sticky: value 2 only
    _tree(1).write(BOB, "/g/alices", b"x", creat=True)
    with pytest.raises(ValueError, match="protected_regular"):
        Files(protected_regular=3)


# --- su's environment and the not-found wording ---


def test_push_gives_su_s_environment():
    shell, _recorder, _ledger = _shell_with(pytest.MonkeyPatch())
    shell.push("bob", login=False)
    assert (shell.cwd, shell.env["HOME"], shell.env["USER"]) == ("/home/alice", "/home/bob", "bob")
    shell.push("root", login=False)
    assert (shell.env["HOME"], shell.env["SHELL"], shell.env["USER"]) == (
        "/root",
        "/bin/bash",
        "bob",
    )
    shell.push("bob", login=True)
    assert (shell.cwd, shell.env["LOGNAME"]) == ("/home/bob", "bob")


def test_not_found_is_worded_by_the_shell_that_reads_the_line(monkeypatch):
    seen = []

    def missing(shell, holes):
        seen.append(not_found(shell, "x")[0])
        with shell.read_by("sh"):
            seen.append(not_found(shell, "x")[0])
        return "", 127

    shell, _recorder, _ledger = _shell_with(monkeypatch, Script("ran", "missing", missing))
    shell.write("missing\n")
    shell.write("missing\n")
    shell.start_interactive()
    shell.write("missing\n")
    assert seen == [  # a session's first shell is a login shell: argv0 -bash
        "-bash: line 1: x: command not found\n",
        "sh: 1: x: not found\n",
        "-bash: line 2: x: command not found\n",
        "sh: 1: x: not found\n",
        "-bash: x: command not found\n",
        "sh: 1: x: not found\n",
    ]
    shell.push("root", login=False)
    seen.clear()
    shell.write("missing\n")
    shell.push("root", login=False, shell_path="/bin/sh")
    shell.write("missing\n")
    assert seen[0] == "bash: x: command not found\n"  # su without -: not a login shell
    assert seen[2] == "sh: 1: x: not found\n"  # a new process counts from 1
    assert shell.read_available().decode().endswith("# ")  # sh's own prompt, not bash's


def test_exit_says_logout_or_exit_as_an_interactive_bash_does(monkeypatch):
    shell, _recorder, _ledger = _shell_with(monkeypatch)
    shell.start_interactive()
    shell.push("root", login=False)
    shell.write("exit\n")
    shell.push("root", login=True)
    shell.write("exit\n")
    shell.write("exit\n")
    assert [e["output"] for e in shell.ran] == ["exit\n", "logout\n", "logout\n"]
    assert shell.ended


def test_a_terminal_channel_delivers_each_newline_as_cr_lf(monkeypatch):
    shell, _recorder, _ledger = _shell_with(monkeypatch)
    shell.print("a\nb\r\n")
    assert shell.read_available() == b"a\nb\r\n"
    shell.terminal = True
    shell.print("a\nb\r\n")
    assert shell.read_available() == b"a\r\nb\r\r\n"
    fresh, _recorder, _ledger = _shell_with(monkeypatch)
    with pytest.raises(HarnessFault, match="read no line yet"):
        not_found(fresh, "x")
    with fresh.read_by("zsh"), pytest.raises(HarnessFault, match="no not-found wording"):
        not_found(fresh, "x")


def test_a_missing_core_tool_in_an_sh_c_body_is_worded_by_sh(monkeypatch):
    from .scripts_core import _needs

    def body(shell, holes):
        with shell.read_by("sh"):
            return _needs("timeout", "")(shell, {})

    world = dataclasses.replace(build_world("base"), tools=frozenset())
    shell, _recorder, _ledger = _shell_with(monkeypatch, Script("ran", "body", body), world=world)
    shell.write("body\n")
    assert shell.ran[-1]["output"] == "sh: 1: timeout: not found\n"


# --- the ssh double's opening command, either form ---


@pytest.mark.asyncio
async def test_the_opening_command_is_taken_by_keyword_as_positionally():
    from ._install import installed
    from .double_ssh import SshDouble

    world = build_world("base")
    load_scripts()
    opening = 'OTTO_SESSION=m exec "${SHELL:-/bin/sh}" -l 2>&1'
    steps = []
    for form in ("positional", "keyword"):
        ledger = Ledger()
        recorder = Recorder(ledger)
        double = SshDouble(world, recorder, ledger)
        with installed(world, recorder, ledger):
            conn = await double.connect(
                world.address, username=LOGIN, password=world.passwords[(LOGIN, "ssh")]
            )
            if form == "positional":
                await conn.create_process(opening, term_type="dumb")
            else:
                await conn.create_process(command=opening, term_type="dumb")
        assert ledger.faults == []
        steps.append([s["step"] for s in recorder.outside])
    assert steps[0] == steps[1]
    assert steps[0][:2] == ["ssh-connect", "channel-open"]
    assert len(steps[0]) == 3  # the opening command's own step follows the channel's
    ledger = Ledger()
    recorder = Recorder(ledger)
    double = SshDouble(world, recorder, ledger)
    with installed(world, recorder, ledger):
        conn = await double.connect(
            world.address, username=LOGIN, password=world.passwords[(LOGIN, "ssh")]
        )
        with pytest.raises(HarnessFault):
            await conn.create_process(opening, command=opening)


def test_several_typed_lines_are_each_checked_in_order():
    ledger = Ledger()
    recorder = Recorder(ledger)
    ran = [_entry("ls", typed=True), _entry("pwd", typed=True), _entry("ls", typed=True)]
    lines = (TypedLine("ls", "x"), TypedLine("pwd", "y"), TypedLine("ls", "x"))
    rows = check(Typed(lines), ran, recorder, ledger)["commands"]
    assert [r["output"] for r in rows] == ["agrees", "disagrees", "agrees"]
    assert len(ran) == 3
    assert check(Typed((*lines, TypedLine("ls", "x"))), ran, recorder, ledger)["commands"][-1] == {}


def test_a_shell_that_exits_sends_the_last_status_and_otto_or_a_fault_sends_none(monkeypatch):
    def fails(shell, holes):
        return "", 3

    shell, recorder, _ledger = _shell_with(monkeypatch, Script("ran", "fails", fails))
    shell.write("fails\n")
    shell.write("exit\n")
    assert (shell.ended_by, shell.exit_status) == ("shell", 3)
    assert {"step": "channel-exit", "channel": "c1.ch1", "status": 3} in recorder.outside
    # After a frame, $? is its trailing echo's: 0, whatever the framed command gave.
    shell, recorder, _ledger = _shell_with(monkeypatch, Script("ran", "fails", fails))
    shell.write(BashFrame().frame("fails", m=MARKERS))
    shell.write("exit\n")
    assert shell.exit_status == 0
    # A channel's program can end it with its own status (docker exec's refusal).
    shell, recorder, _ledger = _shell_with(monkeypatch)
    shell.program_exited(1)
    assert (shell.ended_by, shell.exit_status) == ("shell", 1)

    shell, _recorder, _ledger = _shell_with(monkeypatch)
    shell.end()
    assert (shell.ended_by, shell.exit_status) == ("otto", None)

    shell, _recorder, _ledger = _shell_with(monkeypatch)
    with pytest.raises(HarnessFault):
        shell.write("no such line at all\n")
    assert (shell.ended_by, shell.exit_status) == ("harness", None)


def test_the_ssh_process_reports_the_shells_exit_status_only_when_it_exited():
    from .double_ssh import _Process

    load_scripts()
    ledger = Ledger()
    recorder = Recorder(ledger)
    shell = Shell(build_world("base"), recorder, ledger, user=LOGIN, channel="c1.ch1")
    process = _Process(shell, recorder)
    assert process.exit_status is None
    shell.write("exit\n")
    assert (process.exit_status, process.returncode) == (0, 0)


# --- the prompt ---


def test_the_default_prompt_is_the_distributions():
    world = build_world("base")
    assert default_prompt(world, "alice", "/home/alice") == "alice@box:~$ "
    assert default_prompt(world, "alice", "/home/alice/src") == "alice@box:~/src$ "
    assert default_prompt(world, "alice", "/tmp") == "alice@box:/tmp$ "
    assert default_prompt(world, "root", "/root") == "root@box:~# "
    sh = dataclasses.replace(
        world,
        accounts={
            **world.accounts,
            "alice": dataclasses.replace(world.accounts["alice"], shell="/bin/sh"),  # noqa: S604 -- a login shell
        },
    )
    assert default_prompt(sh, "alice", "/home/alice") == "$ "


def test_an_interactive_shell_prompts_when_ready_and_never_inside_a_frame(monkeypatch):
    shell, _recorder, _ledger = _shell_with(monkeypatch, Script("ran", "ask", _asks))
    shell.start_interactive()
    assert shell.read_available().decode() == "alice@box:~$ "
    shell.write("id -un\n")
    assert shell.read_available().decode() == "alice\nalice@box:~$ "
    shell.write(BashFrame().frame("ask", m=MARKERS))
    assert not shell.read_available().decode().endswith("alice@box:~$ ")
    shell.write("pw\n")
    assert shell.read_available().decode().endswith("alice@box:~$ ")
    assert shell.ran[0]["prompt_after"] == "alice@box:~$ "


def test_a_shell_with_no_terminal_never_prompts(monkeypatch):
    shell, _recorder, _ledger = _shell_with(monkeypatch)
    shell.write("id -un\n")
    assert shell.read_available().decode() == "alice\n"


def test_a_typed_lines_answer_is_between_its_prompts_or_up_to_the_shells_end():
    entry = {"output": "alice\n", "prompt_before": "a@b:~$ ", "prompt_after": "a@b:~$ "}
    assert typed_answer("a@b:~$ alice\na@b:~$", entry) == "alice"
    ended = {"output": "logout\n", "prompt_before": "a@b:~$ ", "ended_shell": True}
    assert typed_answer("a@b:~$ logout\r\n\r\nbox login:", ended) == "logout"
    assert typed_answer("a@b:~$ \r\nbox login:", ended) != "logout"  # compared, not assumed
    silent = {**ended, "output": ""}  # dash says nothing: the whole rest is compared
    assert typed_answer("a@b:~$ \r\nbox login:", silent) == "box login:"
    assert typed_answer("a@b:~$ ", silent) == ""


def test_every_tool_a_recogniser_asks_about_is_one_the_world_speaks_about():
    from otto.host.userland import PROBED_APPLETS

    from ._shell import BUILTINS
    from ._world import GATED_TOOLS
    from .scenarios import scenarios
    from .scripts_core import USERLAND_PROBES

    spoken = set(GATED_TOOLS) | BUILTINS
    asked = {
        dict(zip(script.apply.__code__.co_freevars, cells, strict=True))["tool"].cell_contents
        for script in USERLAND_PROBES
        if (cells := getattr(script.apply, "__closure__", None))
        and "tool" in script.apply.__code__.co_freevars
    }
    assert asked, "the probes' tool names were not found"
    assert asked <= spoken, asked - spoken
    assert set(PROBED_APPLETS) <= spoken, set(PROBED_APPLETS) - spoken
    for scenario_id, scenario in scenarios().items():
        for variant in {"base", *(k.variant for k in scenario.kinds)}:
            world = scenario.build_world(variant)
            assert world.tools <= spoken, (scenario_id, variant, world.tools - spoken)


def test_a_named_file_says_what_is_there_against_what_was_asked_and_planted():
    from ._outcome import Planted, file_now

    asked = Planted(b"new", "alice", 0o644)
    planted = Planted(b"old", "bob", 0o600)
    assert file_now(Planted(b"new", "alice", 0o644), asked, planted, ok=True) == "as asked"
    assert file_now(planted, asked, planted, ok=False) == "unchanged"
    assert file_now(planted, asked, planted, ok=True) == "unchanged though otto reported success"
    assert (
        file_now(Planted(b"new", "bob", 0o600), asked, planted, ok=True)
        == "changed, differs from what was asked in owner, mode"
    )
    assert file_now(None, asked, planted, ok=False) == "removed"  # the plant is gone
    assert file_now(None, asked, None, ok=False) == "absent"
    assert file_now(None, asked, None, ok=True) == "absent though otto reported success"
    assert file_now(Planted(b"", "alice", 0o755, "d"), asked, None, ok=True) == "not a file"
    assert (
        file_now(Planted(b"x", "alice", 0o644), asked, None, ok=True)
        == "changed, differs from what was asked in bytes"
    )
    # the plant already was what the call asked: as asked, and said so
    assert file_now(asked, asked, asked, ok=True) == "as asked, as it was before the call"
    # a plant with no owner or mode stated: unchanged says what it compared
    loose = Planted(b"old")
    assert (
        file_now(planted, asked, loose, ok=False)
        == "unchanged (bytes compared; owner, mode not stated)"
    )


def test_a_gets_local_file_is_judged_in_the_same_vocabulary(tmp_path):
    from ._outcome import Planted, check_fetched, file_now

    local = tmp_path / "f"
    world = build_world("base")
    assert check_fetched(local, world.files, "/etc/hostname-missing") == (
        "the remote file is not there"
    )
    world.files.write(Who(0, 0), "/tmp/remote", b"r", creat=True)
    assert check_fetched(local, world.files, "/tmp/remote") == "the local file was not fetched"
    assert file_now(None, Planted(b"r"), None, ok=True) == "absent though otto reported success"
    assert file_now(Planted(b"r"), Planted(b"r"), None, ok=True) == "as asked"
    assert file_now(Planted(b"old"), Planted(b"r"), Planted(b"old"), ok=False) == (
        "unchanged (bytes compared; owner, mode not stated)"
    )


@pytest.mark.asyncio
async def test_a_refused_put_onto_anothers_file_reports_it_unchanged():
    from otto.utils import Status

    from ._outcome import FAILED, Planted, Transfer, check_transfer

    world = build_world("base")
    owner = next(n for n in world.accounts if n not in ("root", LOGIN))
    them = Who(world.accounts[owner].uid, world.accounts[owner].uid)
    world.files.write(them, "/tmp/theirs", b"old", creat=True)
    node = world.files.stat(Who(0, 0), "/tmp/theirs")
    planted = Planted(b"old", owner, node.mode & 0o7777)

    class Refused:
        status = Status.Failed
        is_ok = False
        msg = "denied"
        value = None

    ledger = Ledger()
    transfer = Transfer(
        Refused(),
        world,
        pathlib.Path("/l"),
        put={"/tmp/theirs": (b"new", LOGIN)},
        before={"/tmp/theirs": planted},
    )
    got = check_transfer(transfer, Recorder(ledger), ledger)
    assert got["outcome"] == FAILED
    assert got["files"][0]["now"] == "unchanged"
    assert got["files"][0]["check"] != "agrees"


def _recipe_helper(world):
    return world.accounts["nobody-here"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raising", "fault"),
    [("in-the-recipe", True), ("in-a-helper-of-its-module", True), ("inside-a-library", False)],
)
async def test_an_exception_a_recipe_raises_itself_is_a_harness_fault(monkeypatch, raising, fault):
    import json

    from . import _generate, calls
    from ._outcome import HARNESS_FAULT
    from .calls import Call
    from .scenarios import scenarios

    here = str(pathlib.Path(__file__).resolve())
    monkeypatch.setattr(calls, "recipe_files", lambda: frozenset({here}))

    async def recipe(host, scenario, kind):
        world = build_world("base")
        if raising == "in-the-recipe":
            return world.accounts["nobody-here"]
        if raising == "in-a-helper-of-its-module":
            return _recipe_helper(world)
        return json.loads("not json")  # raises inside a library: its answer

    call = Call("x", "run", None, "baseline", "", recipe)
    part, _clock = await _generate.run_call(scenarios()["unix-ssh"], call, dry_run=False)
    got = part["outcome"]
    if fault:
        assert got["outcome"] == HARNESS_FAULT
        assert any(
            "x raised KeyError: 'nobody-here' at test_model_edges.py" in f for f in got["faults"]
        )
    else:
        assert got["outcome"] != HARNESS_FAULT


def test_pop_restores_the_outer_prompt_reader_and_line_count(monkeypatch):
    seen = []

    def missing(shell, holes):
        seen.append(not_found(shell, "x")[0])
        return "", 127

    shell, _recorder, _ledger = _shell_with(monkeypatch, Script("ran", "missing", missing))
    shell.start_interactive()
    outer = shell.prompt
    shell.write("missing\n")
    shell.push("root", login=False, shell_path="/bin/sh")
    shell.write("missing\n")
    shell.write("exit\n")
    assert shell.prompt == outer
    shell.write("missing\n")
    assert seen == [
        "-bash: x: command not found\n",
        "sh: 1: x: not found\n",
        "-bash: x: command not found\n",
    ]
    assert shell.line_reader() == LineReader("bash", "interactive", 2, True)


def test_a_not_found_in_a_frame_names_the_line_its_command_is_read_on(monkeypatch):
    def missing(shell, holes):
        return not_found(shell, "x")

    shell, _recorder, _ledger = _shell_with(monkeypatch, Script("ran", "missing", missing))
    frame = BashFrame().frame("missing", m=MARKERS)
    shell.write("missing\n")  # line 1
    shell.write(frame)  # its command on its first line: 2
    shell.write(frame)  # after the first frame's lines: 2 + its line count
    second = 2 + frame.count("\n")
    assert [e["output"] for e in shell.ran] == [
        "-bash: line 1: x: command not found\n",
        "-bash: line 2: x: command not found\n",
        f"-bash: line {second}: x: command not found\n",
    ]


def test_a_silent_shells_exit_on_a_console_is_cut_at_getty():
    from ._outcome import typed_answer

    entry = {
        "output": "",
        "prompt_before": "$ ",
        "ended_shell": True,
        "followed_by": "box login: ",
    }
    assert typed_answer("$ \r\n\r\nbox login: ", entry) == ""


@pytest.mark.asyncio
async def test_an_ssh_connect_to_another_address_than_the_hosts_is_a_fault():
    from ._install import installed
    from .double_ssh import SshDouble

    world = dataclasses.replace(build_world("base"), address="10.9.9.9")
    password = world.passwords[(LOGIN, "ssh")]
    ledger = Ledger()
    recorder = Recorder(ledger)
    double = SshDouble(world, recorder, ledger)
    with installed(world, recorder, ledger):
        with pytest.raises(HarnessFault, match="not the host's address"):
            await double.connect("10.0.0.1", username=LOGIN, password=password)
        await double.connect("10.9.9.9", username=LOGIN, password=password)


async def _telnet_open(world, host: str, port: int) -> list[str]:
    """Open *host*:*port* through the telnet double; the faults it recorded."""
    import telnetlib3

    from otto.host.nvt import nvt_client_factory

    from ._install import installed

    ledger = Ledger()
    with installed(world, Recorder(ledger), ledger), contextlib.suppress(HarnessFault):
        await telnetlib3.open_connection(host, port=port, client_factory=nvt_client_factory())
    return list(ledger.faults)


@pytest.mark.asyncio
async def test_a_telnet_open_is_checked_against_the_lines_address_then_the_hosts():
    from .scenarios_line import (
        CONSOLE_PORT,
        CONSOLE_SERVER_ADDRESS,
        TELNET_PORT,
        build_console_world,
        build_telnet_world,
    )

    telnet = build_telnet_world("base")
    assert not await _telnet_open(telnet, telnet.address, TELNET_PORT)
    wrong = await _telnet_open(telnet, "10.0.0.1", TELNET_PORT)
    assert any("not the line's address" in f for f in wrong)
    console = build_console_world("base")
    assert not await _telnet_open(console, CONSOLE_SERVER_ADDRESS, CONSOLE_PORT)  # line wins
    host_not_line = await _telnet_open(console, console.address, CONSOLE_PORT)
    assert any("not the line's address" in f for f in host_not_line)
    nowhere = dataclasses.replace(telnet, address=None)
    assert await _telnet_open(nowhere, "10.9.9.10", TELNET_PORT)  # nothing to dial: a fault


def test_nothing_asked_and_the_plants_unstated_fields_are_said():
    from ._outcome import Planted, file_now, typed_answer

    assert file_now(Planted(b"x"), None, None, ok=False) == (
        "present, though the call had nothing to give"
    )
    assert file_now(Planted(b"x"), None, None, ok=True) == (
        "present, though the call had nothing to give though otto reported success"
    )
    assert file_now(None, Planted(b"x"), Planted(b"old"), ok=True) == (
        "removed though otto reported success"
    )
    assert file_now(Planted(b"x", "a", 0o600), Planted(b"x"), Planted(b"x"), ok=True) == (
        "as asked, as it was before the call (bytes compared; owner, mode not stated)"
    )
    entry = {"output": "", "prompt_before": "$ ", "ended_shell": True, "followed_by": "box login: "}
    assert typed_answer("$ box login: \r\nbox login: ", entry) == "box login:"


def test_a_harness_fault_a_recipe_raises_is_not_recorded_again():
    from . import calls
    from .calls import raised_by_recipe, recipe_files

    # Raised from a frame of a recipe file (calls.py): without the guard it would be
    # reported at that frame.
    namespace: dict = {}
    source = (
        "def deliberate(ledger, kind):\n"
        "    if kind:\n"
        "        raise ledger.fault('recipe', 'deliberate')\n"
        "    {}['k']\n"
    )
    exec(compile(source, calls.__file__, "exec"), namespace)  # noqa: S102
    ledger = Ledger()
    with pytest.raises(HarnessFault) as caught:
        namespace["deliberate"](ledger, True)
    assert raised_by_recipe(caught.value) is None
    assert ledger.faults == ["recipe: deliberate"]
    with pytest.raises(KeyError) as other:
        namespace["deliberate"](ledger, False)
    assert raised_by_recipe(other.value) == "calls.py:4"
    names = {pathlib.Path(f).name for f in recipe_files()}
    assert {"calls.py", "_generate.py", "calls_command.py"} <= names
    assert not {"scenarios_ssh.py", "double_ssh.py", "_files.py"} & names


def _device_transfer(ok: bool, put: dict, mode=None, before=None):
    from otto.utils import Status

    from ._outcome import Transfer
    from .scenarios_line import build_device_world

    world = dataclasses.replace(build_device_world("base"), owners=False, mount="/lfs")
    world.files.write(Who(0, 0), "/lfs/file.bin", b"old", creat=True)

    class Result:
        status = Status.Success if ok else Status.Failed
        is_ok = ok
        msg = "" if ok else "failed"
        value = None

    return Transfer(Result(), world, pathlib.Path("/l"), put=put, mode=mode, before=before or {})


def test_a_device_file_is_checked_by_its_bytes_alone():
    from ._outcome import Planted, check_transfer

    ledger = Ledger()
    transfer = _device_transfer(
        False, {"/lfs/file.bin": (b"new", None)}, before={"/lfs/file.bin": Planted(b"old")}
    )
    got = check_transfer(transfer, Recorder(ledger), ledger)
    row = got["files"][0]
    assert ledger.faults == []
    assert row["check"] == "differs in bytes"  # no "(owner not checked)": there is none
    assert row["now"] == "unchanged"  # bytes are all there is: nothing unstated
    assert "owner" not in row
    assert "mode" not in row


def test_a_recipe_asking_an_owner_or_mode_on_a_world_without_them_is_a_fault():
    from ._outcome import check_transfer

    ledger = Ledger()
    transfer = _device_transfer(True, {"/lfs/file.bin": (b"old", "alice")}, mode=0o640)
    check_transfer(transfer, Recorder(ledger), ledger)
    assert ledger.faults == [
        "outcome: the recipe asks mode 640 on a world with no modes",
        "outcome: the recipe asks owner 'alice' of /lfs/file.bin on a world with no owners",
    ]


def _fetched_from(tmp_path, local_bytes, elsewhere_bytes):
    """A get of /tmp/asked whose local copy holds *local_bytes*; /home/x/asked holds others."""
    from otto.utils import Status

    from ._outcome import Transfer, check_transfer

    world = build_world("base")
    world.files.write(Who(0, 0), "/tmp/asked", b"asked", creat=True)
    if elsewhere_bytes is not None:
        world.files.write(Who(0, 0), "/tmp/other", elsewhere_bytes, creat=True)
    local = tmp_path / "asked"
    local.write_bytes(local_bytes)

    class Done:
        status = Status.Success
        is_ok = True
        msg = ""
        value = None

    ledger = Ledger()
    transfer = Transfer(
        Done(),
        world,
        tmp_path,
        fetched={local: "/tmp/asked"},
        elsewhere={"/tmp/asked": "/tmp/other"},
    )
    row = check_transfer(transfer, Recorder(ledger), ledger)["files"][0]
    return row["check"], ledger.faults


@pytest.mark.parametrize(
    ("local_bytes", "check"),
    [
        (b"asked", "agrees"),
        (b"other", "fetched, but not the file asked for: the one at /tmp/other"),
        (b"neither", "differs in bytes"),
    ],
)
def test_a_fetch_of_the_recipes_other_file_is_named(tmp_path, local_bytes, check):
    assert _fetched_from(tmp_path, local_bytes, b"other") == (check, [])


@pytest.mark.parametrize(
    ("elsewhere_bytes", "fault"),
    [
        (None, "outcome: the recipe's elsewhere '/tmp/other' holds no file"),
        (
            b"asked",
            "outcome: the recipe's elsewhere '/tmp/other' holds the same bytes as '/tmp/asked'",
        ),
    ],
)
def test_an_elsewhere_with_no_file_or_the_asked_bytes_is_a_fault(tmp_path, elsewhere_bytes, fault):
    assert _fetched_from(tmp_path, b"asked", elsewhere_bytes)[1] == [fault]


def test_a_fetch_check_whose_other_file_is_gone_is_a_fault_naming_it(tmp_path):
    from ._outcome import check_fetched

    world = build_world("base")
    local = tmp_path / "hostname"
    local.write_bytes(b"x")
    world.files.write(Who(0, 0), "/tmp/remote", b"r", creat=True)
    ledger = Ledger()
    with pytest.raises(HarnessFault, match="/tmp/decoy-gone"):
        check_fetched(local, world.files, "/tmp/remote", "/tmp/decoy-gone", ledger=ledger)
