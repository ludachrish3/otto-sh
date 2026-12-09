"""Containers and programs as world facts, a program in the foreground, and its answers checked."""

import dataclasses
import uuid

import pytest

from otto.host.command_frame import BashFrame, SessionMarkers
from otto.host.session import _APP_SHELL_PREFIX
from otto.result import ShellResult
from otto.utils import Status

from . import _shell
from ._ledger import HarnessFault, Ledger
from ._outcome import COMPLETED, check
from ._record import Recorder, symbolised
from ._shell import Script, Shell, load_scripts
from ._world import Container, DeviceFacts, ProgramFacts
from .scenarios_ssh import LOGIN, build_world

CALC = ProgramFacts(identity="calc", prompt="calc> ", commands={"2+2": ("4\n", 0)})


def test_a_device_and_a_program_share_one_type():
    assert DeviceFacts is ProgramFacts


def test_a_container_is_checked_against_its_own_world():
    inside = build_world("base")
    with pytest.raises(ValueError, match="no account 'ghost'"):
        Container("c1", "api", declared_user="ghost", image_user=LOGIN, inside=inside)
    with pytest.raises(ValueError, match="not absolute"):
        Container("c1", "api", None, LOGIN, workdir="srv", inside=inside)
    box = Container("c1", "api", None, LOGIN, running=False, workdir="/srv", inside=inside)
    assert (box.running, box.workdir) == (False, "/srv")
    world = dataclasses.replace(build_world("base"), programs={"calc": CALC})
    assert world.programs["calc"].commands["2+2"] == ("4\n", 0)


def test_an_app_shell_session_name_is_one_symbol_on_every_run():
    def named() -> dict:
        name = f"{_APP_SHELL_PREFIX}calc_{uuid.uuid4().hex[:6]}__"
        return symbolised({"internal": [{"note": "opened", "name": name}]})

    assert named() == named() == {"internal": [{"name": "<R0>", "note": "opened"}]}


def _calc(shell: Shell, holes: dict) -> tuple[str, int]:
    def line(text: str) -> None:
        if text == "quit":
            shell.exit_foreground("", 0)
            return
        if text not in CALC.commands:
            raise shell.fault(f"calc does not answer {text!r}")
        output, _status = CALC.commands[text]
        shell.recorder.ran.append({"command": text, "user": shell.user, "output": output})
        shell.print(output + CALC.prompt)

    shell.foreground(line)
    shell.print(CALC.prompt)
    return "", 0


def _shell_with(monkeypatch, script: Script) -> tuple[Shell, Ledger]:
    load_scripts()
    monkeypatch.setattr(_shell, "SCRIPTS", [script, *_shell.SCRIPTS])
    ledger = Ledger()
    # No programs of the world's own: the test's script is the only ``calc``.
    world = dataclasses.replace(build_world("base"), programs={})
    return Shell(world, Recorder(ledger), ledger, user=LOGIN, channel="c1.ch1"), ledger


def _frame(command: str) -> str:
    return BashFrame().frame(command, m=SessionMarkers.for_session(session_id="0" * 12))


def test_a_program_in_the_foreground_reads_lines_until_it_exits(monkeypatch):
    shell, ledger = _shell_with(monkeypatch, Script("ran", "calc", _calc))
    shell.write(_frame("calc"))
    assert "END" not in shell.read_available().decode()
    shell.write("2+2\n")
    assert shell.read_available().decode() == "4\ncalc> "
    shell.write("quit\n")
    assert "_END__0__" in shell.read_available().decode()
    assert ledger.faults == []
    shell.write(_frame("calc"))
    with pytest.raises(HarnessFault):
        shell.write("3+3\n")
    assert "calc does not answer '3+3'" in ledger.faults[0]


def test_a_refused_channel_takes_one_line_and_ends(monkeypatch):
    shell, _ledger = _shell_with(monkeypatch, Script("ran", "never", lambda s, h: ("", 0)))

    def ended(_line: str) -> None:
        shell.print("no such container\n")
        shell.end()

    shell.take_next_line(ended)
    shell.write("first line\n")
    assert shell.read_available() == b"no such container\n"
    assert shell.ended
    assert shell.recorder.outside == []


def test_an_application_answer_is_checked_on_its_own_terms():
    ledger = Ledger()
    recorder = Recorder(ledger)
    ran = [{"command": "2+2", "user": "app", "output": "4\n", "program": True}]
    result = ShellResult(status=Status.Success, command="2+2", output="4")
    assert check(result, ran, recorder, ledger) == {
        "outcome": COMPLETED,
        "commands": [{"line": "2+2", "ran_as": "app", "output": "agrees"}],
    }
    wrong = ShellResult(status=Status.Success, command="2+2", output="5")
    row = check(wrong, ran, recorder, ledger)["commands"][0]
    assert (row["output"], row["got"], row["model"]) == ("disagrees", "5", "4")
    assert ledger.faults == []


def test_a_note_name_with_a_dot_is_a_fault():
    ledger = Ledger()
    with pytest.raises(HarnessFault):
        Recorder(ledger).note("served.by")
    assert ledger.faults == ["recorder: a note name must be kebab-case: 'served.by'"]


def test_a_fault_while_a_password_is_answered_names_no_password(monkeypatch):
    secret = "pw-never-in-a-fault-9q"

    def asks(shell, holes):
        def answer(password):
            raise shell.fault("the answer broke")

        shell.ask("Password: ", answer)
        return "", 1

    shell, ledger = _shell_with(monkeypatch, Script("ran", "asks", asks))
    shell.write(_frame("asks"))
    with pytest.raises(HarnessFault):
        shell.write(secret + "\n")
    assert ledger.faults == [
        "shell c1.ch1: the answer broke (answering '<the answer to a prompt>')"
    ]
    assert secret not in ledger.faults[0]
