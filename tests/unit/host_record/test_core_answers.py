"""What the core answers as the world would: a closed channel, a prompt, keys, secrets, timeouts."""

import dataclasses
import json

import pytest

from otto.host.command_frame import BashFrame, SessionMarkers
from otto.result import CommandResult
from otto.utils import Status, WaitTimeoutError

from . import _generate, _shell
from ._generate import check_all, check_steps, run_call, write_all
from ._install import installed
from ._ledger import Ledger
from ._marks import GENERATION
from ._outcome import FAILED, FAILED_AFTER_ATTEMPT, REFUSED, check_command, timed_out
from ._record import Recorder, canonical, record_file, step_id
from ._shell import Script, Shell, load_scripts
from .calls import Call, calls_for
from .double_ssh import CLOSED_FOR_SENDING, SshDouble
from .scenarios import scenarios
from .scenarios_ssh import LOGIN, build_world


async def _channel(world=None):
    world = world or build_world("base")
    load_scripts()  # the step names, which installed() would load, before connecting outside it
    ledger = Ledger()
    recorder = Recorder(ledger)
    double = SshDouble(world, recorder, ledger)
    conn = await double.connect(
        world.address, username=LOGIN, password=world.passwords[(LOGIN, "ssh")]
    )
    return double, conn, ledger


@pytest.mark.asyncio
async def test_a_write_or_read_on_a_closed_channel_is_what_asyncssh_answers():
    double, conn, ledger = await _channel()
    with installed(double.world, double.recorder, ledger):
        process = await conn.create_process(term_type="dumb")
        process.close()
        with pytest.raises(BrokenPipeError, match=CLOSED_FOR_SENDING):
            process.stdin.write(b"exit\n")
        # What the shell printed before the close (its prompt: a terminal) is still read.
        assert await process.stdout.read(4096) == b"alice@box:~$ "
        assert await process.stdout.read(4096) == b""
    assert ledger.faults == []
    assert double.recorder.outside[-1] == {"step": "channel-write-refused", "channel": "c1.ch1"}


def test_a_prompt_otto_answers_is_part_of_the_command_output(monkeypatch):
    load_scripts()
    world = build_world("base")

    def asks(shell, holes):
        def answer(password):
            shell.ran[-1]["output"] = "done\n"
            shell.ran[-1]["status"] = 0

        shell.ask("pw: ", answer)
        return "", 1

    monkeypatch.setattr(_shell, "SCRIPTS", [Script("ran", "ask me", asks), *_shell.SCRIPTS])
    ledger = Ledger()
    shell = Shell(world, Recorder(ledger), ledger, user=LOGIN, channel="c1.ch1")
    markers = SessionMarkers.for_session(session_id="0" * 12)
    shell.write(BashFrame().frame("ask me", m=markers))
    shell.write("secret\n")
    shown = shell.read_available().decode()
    assert shown.index("pw: ") < shown.index("done")
    assert shell.ran[-1]["output"] == "pw: \ndone\n"
    assert ledger.faults == []


def test_a_key_login_is_a_world_fact_and_the_connect_says_which_it_used():
    world = dataclasses.replace(build_world("base"), key_logins=frozenset({(LOGIN, "ssh")}))
    assert world.login_by(LOGIN, "ssh", None) == "key"
    assert world.login_by(LOGIN, "ssh", world.passwords[(LOGIN, "ssh")]) == "password"
    assert world.login_by("bob", "ssh", None) is None


@pytest.mark.asyncio
async def test_a_key_login_connect_records_the_key():
    load_scripts()  # registers the steps: the test passes run alone
    world = dataclasses.replace(build_world("base"), key_logins=frozenset({(LOGIN, "ssh")}))
    ledger = Ledger()
    double = SshDouble(world, Recorder(ledger), ledger)
    await double.connect(world.address, username=LOGIN, password=None)
    step = double.recorder.outside[-1]
    assert (step["by"], step["credential"]) == ("key", None)


@pytest.mark.asyncio
async def test_a_scenario_names_its_own_secrets():
    held = "held-but-refused-7t1q"
    base = scenarios()["unix-ssh"]

    async def echo(host, scenario, kind):
        return await host.run(f"echo {held}")

    scenario = dataclasses.replace(base, secrets=((held, "root-refused"),))
    part, _clock = await run_call(scenario, Call("echo", "run", None, "x", "", echo), dry_run=False)
    text = json.dumps(part)
    assert held not in text
    assert "<cred:root-refused>" in text


def _result(*, timed: bool) -> CommandResult:
    return CommandResult(status=Status.Error, command="x", timed_out=timed)


class LooksLikeATimeoutError(Exception):
    """A class whose name merely contains "Timeout"."""


def test_an_expired_timeout_is_an_outcome_only_when_otto_says_it_timed_out():
    after = {"outcome": FAILED_AFTER_ATTEMPT}
    failed = {"outcome": FAILED}
    assert timed_out(after, None, TimeoutError(), asked=True)
    assert timed_out(after, None, WaitTimeoutError("waited"), asked=True)
    assert timed_out(failed, _result(timed=True), None, asked=True)
    assert not timed_out(after, None, ValueError(), asked=True)
    assert not timed_out(after, None, LooksLikeATimeoutError(), asked=True)
    assert not timed_out({"outcome": REFUSED}, None, TimeoutError(), asked=False)
    assert not timed_out(failed, None, TimeoutError(), asked=True)
    assert not timed_out(failed, _result(timed=False), None, asked=True)
    assert not timed_out(failed, _result(timed=True), None, asked=False)
    assert not timed_out({"outcome": "completed"}, None, TimeoutError(), asked=True)


def test_each_fact_is_stored_once():
    step = {"step": "typed", "channel": "c1.ch1", "line": "exit"}
    part = {"outside": [step, step], "cleanup": [], "internal": [], "outcome": {"outcome": "x"}}
    record = record_file({"id": "s"}, [{"id": "a", "live": part}, {"id": "b", "live": part}])
    assert len(record["steps"]) == 1
    assert len(record["outcomes"]) == 1
    assert len(record["sequences"]) == 2
    rows = [c["live"] for c in record["calls"]]
    assert rows[0] == rows[1]
    assert json.loads(canonical(record)) == record


def _only_calls(monkeypatch, *ids):
    """Generation makes only the calls *ids*: a small record, quickly."""
    monkeypatch.setattr(
        _generate, "calls_for", lambda scenario: [c for c in calls_for(scenario) if c.id in ids]
    )


@GENERATION
@pytest.mark.asyncio
async def test_one_scenario_regenerates_beside_the_shared_steps_table(tmp_path, monkeypatch):
    base = scenarios()["unix-ssh"]
    _only_calls(monkeypatch, "run", "exec")
    monkeypatch.setattr(_generate, "scenarios", lambda: {"unix-ssh": base})
    await write_all(tmp_path)
    assert await check_all(tmp_path, "unix-ssh") == []
    assert check_steps(tmp_path) == ([], [])
    table = json.loads((tmp_path / "_steps.json").read_text())
    orphan = {"step": "typed", "channel": "c9", "line": "never"}
    (tmp_path / "_steps.json").write_text(canonical({**table, "sorphan": orphan}))
    assert check_steps(tmp_path)[0] == ["sorphan"]
    await write_all(tmp_path, only="unix-ssh")
    assert check_steps(tmp_path)[0] == ["sorphan"]
    (tmp_path / "_steps.json").write_text(canonical({"sorphan": orphan}))
    assert check_steps(tmp_path)[1] != []
    assert await check_all(tmp_path, "unix-ssh") == ["unix-ssh", "_steps.json"]


@GENERATION
@pytest.mark.asyncio
async def test_check_all_fails_on_an_orphan_and_a_full_write_drops_it(tmp_path, monkeypatch):
    base = scenarios()["unix-ssh"]
    _only_calls(monkeypatch, "run")
    monkeypatch.setattr(_generate, "scenarios", lambda: {"unix-ssh": base})
    await write_all(tmp_path)
    table = json.loads((tmp_path / "_steps.json").read_text())
    orphan = {"step": "typed", "channel": "c9", "line": "never"}
    (tmp_path / "_steps.json").write_text(canonical({**table, "typed.00000000": orphan}))
    assert await check_all(tmp_path) == ["_steps.json"]
    await write_all(tmp_path)
    assert check_steps(tmp_path) == ([], [])
    assert await check_all(tmp_path) == []


def test_a_step_id_reads_as_the_step():
    step = {"step": "ssh-connect", "channel": "c1", "account": "alice"}
    assert step_id(step).startswith("ssh-connect.")
    assert len(step_id(step).split(".")[1]) == 8
    assert step_id({"note": "served", "by": "x"}).startswith("note-served.")


def test_a_key_login_is_ssh_only():
    with pytest.raises(ValueError, match="ssh only"):
        dataclasses.replace(build_world("base"), key_logins=frozenset({(LOGIN, "sudo")}))


@pytest.mark.asyncio
async def test_a_refused_password_beside_a_key_login_is_recorded():
    load_scripts()  # registers the steps: the test passes run alone
    world = dataclasses.replace(build_world("base"), key_logins=frozenset({(LOGIN, "ssh")}))
    ledger = Ledger()
    recorder = Recorder(ledger)
    recorder.name_secret("wrong-pw-1x", "supplied")
    double = SshDouble(world, recorder, ledger)
    await double.connect(world.address, username=LOGIN, password="wrong-pw-1x")
    step = recorder.outside[-1]
    assert (step["credential"], step["by"]) == ("supplied", "key")


def _ran(**entry) -> list[dict]:
    return [{"command": "x", "user": "u", "output": "out\n", "status": 0, **entry}]


def test_a_device_entry_has_no_cwd_or_umask_and_a_unix_entry_must():
    result = CommandResult(status=Status.Success, command="x", output="out")
    ledger = Ledger()
    recorder = Recorder(ledger)
    device = check_command(result, _ran(cwd=None, umask=None, device=True), recorder, ledger)
    assert (device["cwd"], device["umask"], device["output"]) == (None, None, "agrees")
    unix = check_command(result, _ran(cwd="/home/u", umask=0o022), recorder, ledger)
    assert (unix["cwd"], unix["umask"]) == ("/home/u", "0022")
    assert ledger.faults == []
    assert check_command(result, _ran(cwd=None, umask=None), recorder, ledger) == {}
    assert ledger.faults == ["outcome: the model ran 'x' with no working directory or umask"]
