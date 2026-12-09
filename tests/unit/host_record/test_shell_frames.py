"""The open frame: a program in the foreground, a prompt inside it, a channel that ends under it."""

import dataclasses

import pytest

from otto.host.command_frame import BashFrame, SessionMarkers

from . import _shell
from ._ledger import HarnessFault, Ledger
from ._record import Recorder
from ._shell import ACCOUNT_NAME, Script, Shell, is_account_name, load_scripts
from ._world import AFTER_FIRST_LINE, Container, ProgramFacts
from .scenarios_ssh import LOGIN, build_world

MARKERS = SessionMarkers.for_session(session_id="0" * 12)
CALC = ProgramFacts(identity="calc", prompt="calc> ", commands={"1+1": ("2\n", 0)}, quit="bye")


def _shell_with(monkeypatch, *scripts, programs=None):
    load_scripts()
    world = build_world("base")
    if programs:
        world = dataclasses.replace(world, programs=programs)
    monkeypatch.setattr(_shell, "SCRIPTS", [*scripts, *_shell.SCRIPTS])
    ledger = Ledger()
    recorder = Recorder(ledger)
    return Shell(world, recorder, ledger, user=LOGIN, channel="c1.ch1"), recorder, ledger


def _framed(shell, command):
    shell.write(BashFrame().frame(command, m=MARKERS))


def _steps(recorder):
    return [step["step"] for step in recorder.outside]


def _holds(shell, holes):
    shell.foreground(lambda line: shell.exit_foreground(f"read {line}\n", 0))
    return "", 0


def test_a_channel_that_ends_under_a_foreground_program_cuts_the_entry_off(monkeypatch):
    shell, recorder, ledger = _shell_with(monkeypatch, Script("ran", "hold", _holds))
    _framed(shell, "hold")
    shell.end()
    assert ledger.faults == []
    assert _steps(recorder)[-1] == "ended-in-foreground"
    assert shell.ran[-1]["cut_off"] is True
    assert shell.ran[-1]["output"] == ""
    assert "status" not in shell.ran[-1]


def test_a_frame_still_open_as_the_call_ends_is_recorded_not_faulted(monkeypatch):
    shell, recorder, ledger = _shell_with(monkeypatch, Script("ran", "hold", _holds))
    _framed(shell, "hold")
    recorder.frames_left_open()
    assert ledger.faults == []
    assert _steps(recorder)[-1] == "call-ended-in-frame"
    shell.write("x\n")
    recorder.frames_left_open()
    assert _steps(recorder)[-1] == "call-ended-in-frame"
    assert len([s for s in _steps(recorder) if s == "call-ended-in-frame"]) == 1


def test_a_second_foreground_program_over_the_first_is_a_fault(monkeypatch):
    def twice(shell, holes):
        shell.foreground(lambda line: None)
        shell.foreground(lambda line: None)
        return "", 0

    shell, _recorder, ledger = _shell_with(monkeypatch, Script("ran", "twice", twice))
    with pytest.raises(HarnessFault, match="over another"):
        _framed(shell, "twice")
    assert len(ledger.faults) == 1


def test_a_prompt_before_the_foreground_stays_in_the_commands_output(monkeypatch):
    def asks_then_holds(shell, holes):
        shell.ask("pw: ", lambda password: _holds(shell, {}))
        return "", 1

    shell, _recorder, ledger = _shell_with(monkeypatch, Script("ran", "ask", asks_then_holds))
    _framed(shell, "ask")
    shell.write("secret\n")
    shell.write("x\n")
    assert ledger.faults == []
    assert shell.ran[-1]["output"] == "pw: \nread x\n"
    assert shell.ran[-1]["status"] == 0


def test_the_open_entry_is_the_running_commands_and_none_open_is_a_fault(monkeypatch):
    def asks(shell, holes):
        shell.ask("pw: ", lambda password: shell.open_entry().update(output="ok\n", status=0))
        return "", 1

    shell, _recorder, ledger = _shell_with(monkeypatch, Script("ran", "ask", asks))
    _framed(shell, "ask")
    shell.write("secret\n")
    assert shell.ran[-1]["output"] == "pw: \nok\n"
    with pytest.raises(HarnessFault, match="no framed command"):
        shell.open_entry()
    assert len(ledger.faults) == 1


def test_taking_a_next_line_while_one_is_waited_on_is_a_fault(monkeypatch):
    def takes_twice(shell, holes):
        shell.take_next_line(lambda line: None)
        shell.take_next_line(lambda line: None)
        return "", 0

    shell, _recorder, _ledger = _shell_with(monkeypatch, Script("typed", "twice", takes_twice))
    with pytest.raises(HarnessFault, match="another wait"):
        shell.write("twice\n")


def test_a_program_the_world_lists_starts_answers_and_quits(monkeypatch):
    shell, recorder, ledger = _shell_with(monkeypatch, programs={"calc-tool": CALC})
    _framed(shell, "calc-tool")
    assert shell.read_available().decode().endswith("calc> ")
    shell.write("1+1\n")
    assert shell.read_available().decode() == "2\ncalc> "
    shell.write("bye\n")
    assert ledger.faults == []
    assert _steps(recorder) == ["program-started", "program-command", "program-quit"]
    assert recorder.ran[-1]["command"] == "1+1"
    assert shell.ran[-1]["command"] == "calc-tool"
    assert shell.ran[-1]["status"] == 0


def test_a_line_a_program_does_not_answer_is_a_fault(monkeypatch):
    shell, _recorder, _ledger = _shell_with(monkeypatch, programs={"calc-tool": CALC})
    _framed(shell, "calc-tool")
    with pytest.raises(HarnessFault, match="does not answer"):
        shell.write("2+2\n")


def test_a_command_neither_a_program_nor_a_script_is_still_a_fault(monkeypatch):
    shell, _recorder, _ledger = _shell_with(monkeypatch, programs={"calc-tool": CALC})
    with pytest.raises(HarnessFault, match="no recogniser"):
        _framed(shell, "other-tool")


def test_a_declared_hole_matches_only_its_pattern():
    script = Script("typed", "be {user} now", lambda shell, holes: ("", 0), {"user": ACCOUNT_NAME})
    assert script.pattern.fullmatch("be alice now")
    assert script.pattern.fullmatch("be alice; rm now") is None
    assert is_account_name("svc-1_a")
    assert not is_account_name("Alice")
    assert not is_account_name("a b")
    assert not is_account_name("")


def test_a_hole_declared_that_the_text_lacks_is_refused():
    with pytest.raises(ValueError, match="declares holes"):
        Script("typed", "be {user}", lambda shell, holes: ("", 0), {"who": ACCOUNT_NAME})


def test_an_undeclared_hole_matches_any_text_as_before():
    script = Script("typed", "be {user}", lambda shell, holes: ("", 0))
    assert script.pattern.fullmatch("be anything at all; really")


def test_a_container_is_frozen_and_says_when_a_refusal_arrives():
    box = Container(id="c", service="s", declared_user=None, image_user="root")
    with pytest.raises(dataclasses.FrozenInstanceError):
        box.running = False  # type: ignore[misc]
    later = dataclasses.replace(box, refusal_arrives=AFTER_FIRST_LINE)
    assert later.refusal_arrives == AFTER_FIRST_LINE
    with pytest.raises(ValueError, match="refusal_arrives"):
        dataclasses.replace(box, refusal_arrives="sometime")


def test_a_programs_quit_line_is_not_also_a_command():
    with pytest.raises(ValueError, match="also a command"):
        ProgramFacts(identity="x", prompt="> ", commands={"q": ("", 0)}, quit="q")
