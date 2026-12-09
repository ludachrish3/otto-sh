"""The elevation recognisers: each one's effect on the model, and the step it records."""

import shlex
from dataclasses import replace

import pytest

from ._generate import name_world_secrets, run_call
from ._ledger import Ledger
from ._outcome import COMPLETED, FAILED, FAILED_AFTER_ATTEMPT
from ._record import Recorder
from ._shell import Shell, load_scripts, not_found, recognise
from .calls import calls_for
from .scenarios_ssh import (
    CHAIN,
    KINDS,
    LOGIN,
    NOBODY,
    RESTRICTED,
    ROOT,
    build_world,
    facts,
    scenarios,
)


def _shell(user: str = LOGIN) -> tuple[Shell, Recorder, Ledger]:
    load_scripts()
    world = build_world("base")
    ledger = Ledger()
    recorder = Recorder(ledger)
    name_world_secrets(recorder, world)
    return Shell(world, recorder, ledger, user=user, channel="c1.ch1"), recorder, ledger


def _steps(recorder: Recorder, name: str) -> list[dict]:
    return [s for s in recorder.outside if s["step"] == name]


TARGETS = sorted({k.account for k in KINDS if k.account is not None and k.account != LOGIN})


@pytest.mark.asyncio
@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("dash", [True, False], ids=["su -", "su"])
async def test_su_to_each_kind_of_user_challenged(target, dash):
    shell, recorder, ledger = _shell()
    shell.write(f"su{' -' if dash else ''} {target}\n")
    assert shell.read_available() == b"Password: "
    shell.write(shell.world.passwords[(target, "su")] + "\n")
    account = shell.world.accounts[target]
    assert shell.user == target
    named = target if dash or target != "root" else "alice"
    assert (shell.env["USER"], shell.env["LOGNAME"]) == (named, named)
    assert (shell.env["HOME"], shell.env["SHELL"]) == (account.home, account.shell)
    assert shell.cwd == (account.home if dash else "/home/alice")
    assert _steps(recorder, "prompt-answered") == [
        {
            "step": "prompt-answered",
            "channel": "c1.ch1",
            "credential": recorder.credential_of(shell.world.passwords[(target, "su")]),
        }
    ]
    assert _steps(recorder, "switched")[-1]["asked"] is True
    assert ledger.faults == []


@pytest.mark.asyncio
@pytest.mark.parametrize("target", [t for t in TARGETS if t != ROOT])
@pytest.mark.parametrize("dash", [True, False], ids=["su -", "su"])
async def test_su_from_root_is_not_challenged(target, dash):
    shell, recorder, ledger = _shell(ROOT)
    shell.write(f"su{' -' if dash else ''} {target}\n")
    assert shell.read_available() == b""
    assert shell.user == target
    assert shell.cwd == (shell.world.accounts[target].home if dash else "/root")
    assert _steps(recorder, "switched") == [
        {"step": "switched", "channel": "c1.ch1", "to": target, "asked": False}
    ]
    assert _steps(recorder, "prompt") == []
    assert ledger.faults == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("line", "home"), [("su -", "/root"), ("su", "/home/alice")])
async def test_su_with_no_user_is_root(line, home):
    shell, _recorder, ledger = _shell()
    shell.write(f"{line}\n")
    shell.write(shell.world.passwords[(ROOT, "su")] + "\n")
    assert (shell.user, shell.cwd) == (ROOT, home)
    assert ledger.faults == []


@pytest.mark.asyncio
async def test_sh_c_through_root_reaches_a_user_with_a_restricted_shell():
    shell, recorder, ledger = _shell(ROOT)
    inner = shlex.quote("sh -c " + shlex.quote("id -un"))
    script, holes = recognise(f"su -s /bin/sh {RESTRICTED} -c {inner}")
    output, status = script.apply(shell, holes)
    assert (output, status) == (f"{RESTRICTED}\n", 0)
    assert (shell.user, shell.stack) == (ROOT, [])
    assert _steps(recorder, "switched") == [
        {
            "step": "switched",
            "channel": "c1.ch1",
            "to": RESTRICTED,
            "form": "su -c",
            "stdin": "terminal",
        }
    ]
    ran = [s["command"] for s in recorder.outside if s["step"] == "ran"]
    assert ran == ["sh -c 'id -un'", "id -un"]
    assert ledger.faults == []


def _call(scenario_id: str, call_id: str):
    scenario = scenarios_by_id()[scenario_id]
    calls = calls_for(scenario)
    by_id = {c.id: c for c in calls}
    return scenario, by_id[call_id], by_id


def scenarios_by_id():
    return {s.id: s for s in scenarios()}


async def _live(scenario_id: str, call_id: str) -> dict:
    scenario, call, by_id = _call(scenario_id, call_id)
    variant = scenario.kind(call.kind).variant if call.kind else "base"
    part, clock = await run_call(scenario, call, dry_run=False, variant=variant, by_id=by_id)
    assert clock.expired == []
    return part


def _typed(part: dict) -> list[str]:
    return [s.get("command") or s.get("line") for s in part["outside"] if s["step"] == "typed"]


@pytest.mark.asyncio
async def test_the_sudo_shell_form_answers_the_prompt_nonce_with_the_login_password():
    part = await _live("unix-ssh-sudo-asks-shell", "exec-sudo")
    typed = _typed(part)
    assert typed[-1].startswith("<&3 3<&- SUDO_PROMPT='<R")
    assert '-S "${SHELL:-/bin/sh}" -c ' in typed[-1]
    prompts = [s["prompt"] for s in part["outside"] if s["step"] == "prompt"]
    assert prompts
    assert all(p.startswith("<R") and p.endswith(">:") for p in prompts)
    answered = [s["credential"] for s in part["outside"] if s["step"] == "prompt-answered"]
    assert answered == [LOGIN]
    env = [s for s in part["outside"] if s["step"] == "environment"]
    assert (env[-1]["USER"], env[-1]["SUDO_USER"]) == (ROOT, LOGIN)
    assert part["outcome"]["outcome"] == COMPLETED
    assert part["outcome"]["commands"][0]["output"] == "agrees"


@pytest.mark.asyncio
async def test_the_sudo_validate_form_validates_then_runs_with_n():
    part = await _live("unix-ssh-sudo-asks-validate", "exec-sudo")
    typed = _typed(part)
    assert typed[-1].startswith("<&3 SUDO_PROMPT='<R")
    assert " -S -v || exit; exec 3<&-; sudo -n " in typed[-1]
    answered = [s["credential"] for s in part["outside"] if s["step"] == "prompt-answered"]
    assert answered == [LOGIN]
    assert [s["to"] for s in part["outside"] if s["step"] == "elevated"] == [ROOT]
    assert part["outcome"]["outcome"] == COMPLETED


@pytest.mark.asyncio
async def test_the_probe_finds_the_validate_form_where_sudoers_refuses_the_shell():
    part = await _live("unix-ssh-sudo-asks-probed", "exec-sudo")
    typed = _typed(part)
    assert any(" -S -l " in t and "(exit 100)" in t for t in typed)
    assert " -S -v || exit; exec 3<&-; sudo -n " in typed[-1]
    assert part["outcome"]["outcome"] == COMPLETED


@pytest.mark.asyncio
async def test_a_sudo_the_account_may_not_use_is_refused_by_the_host():
    part = await _live("unix-ssh", "run-sudo-user-own-credential")
    steps = [s["step"] for s in part["outside"]]
    # sudo authenticates first, then reads sudoers
    assert steps.index("prompt-answered") < steps.index("sudo-refused")
    answered = [s["credential"] for s in part["outside"] if s["step"] == "prompt-answered"]
    assert answered == ["bob@ssh+su+sudo"] * 2  # su - bob, then sudo as bob: one password
    refused = [s["why"] for s in part["outside"] if s["step"] == "sudo-refused"]
    assert refused == ["not in sudoers"]
    assert part["outcome"]["outcome"] == FAILED
    part = await _live("unix-ssh", "exec-sudo-user-own-credential")
    assert part["outcome"]["outcome"] == FAILED_AFTER_ATTEMPT
    assert part["outcome"]["error"]["type"] == "PasswordRefusedError"


@pytest.mark.asyncio
async def test_run_with_sudo_elevates_the_first_command_of_a_list_only():
    part = await _live("unix-ssh", "run-sudo")
    ran = [(s["as"], s["command"]) for s in part["outside"] if s["step"] == "ran"]
    assert ran[0] == (ROOT, "id -un")
    assert ran[1][0] == LOGIN


@pytest.mark.asyncio
async def test_the_custom_proxy_is_handed_the_password_of_the_account_it_goes_through():
    assert facts("unix-ssh-custom-proxy").custom_proxy
    part = await _live("unix-ssh-custom-proxy", "run-user-chain")
    typed = _typed(part)
    assert "sudo -i -u carol" in typed
    # the session path hands the proxy the via account's credential, with its password:
    # the record names the credential that answered; the login bridge path is the login task's
    answered = [s["credential"] for s in part["outside"] if s["step"] == "prompt-answered"]
    assert answered == ["alice"]
    connected = [s["credential"] for s in part["outside"] if s["step"] == "ssh-connect"]
    assert connected == ["alice"]
    assert part["outcome"]["outcome"] == COMPLETED
    assert part["outcome"]["commands"][0]["ran_as"] == "carol"
    env = [s for s in part["outside"] if s["step"] == "environment"]
    assert env[-1]["SUDO_USER"] == LOGIN
    handed = [n for n in part["internal"] if n["note"] == "proxy-handed"]
    assert handed == [{"note": "proxy-handed", "via": "alice", "credential": "alice"}]


@pytest.mark.asyncio
async def test_a_user_with_no_credential_is_reached_with_the_password_a_call_supplies():
    part = await _live("unix-ssh", "handle-switch-user-no-credential-password")
    answered = [s["credential"] for s in part["outside"] if s["step"] == "prompt-answered"]
    assert answered == [f"{NOBODY}-supplied"]
    assert part["outcome"]["commands"][0]["ran_as"] == NOBODY


@pytest.mark.asyncio
async def test_sudo_n_refuses_where_a_password_is_needed_and_asks_nothing():
    shell, recorder, ledger = _shell()
    script, holes = recognise("sudo -n id -un </dev/null")
    assert script.apply(shell, holes) == ("sudo: a password is required\n", 1)
    assert _steps(recorder, "prompt") == []
    assert [s["why"] for s in _steps(recorder, "sudo-refused")] == ["a password is required"]
    assert ledger.faults == []


@pytest.mark.asyncio
@pytest.mark.parametrize("line", [f"su - {RESTRICTED}", f"su {RESTRICTED}"])
async def test_su_to_a_nologin_account_is_refused_as_the_host_refuses_it(line):
    shell, recorder, ledger = _shell(ROOT)
    shell.write(f"{line}\n")
    assert shell.read_available() == b"This account is currently not available.\n"
    assert _steps(recorder, "switch-refused")[-1]["why"] == "nologin shell"
    assert (shell.user, shell.stack) == (ROOT, [])
    assert ledger.faults == []


def test_su_with_two_words_where_a_user_goes_is_not_recognised():
    load_scripts()
    assert recognise("su bob carol") is None
    assert recognise("su - bob carol") is None


@pytest.mark.asyncio
async def test_su_on_a_host_without_it_is_the_shells_not_found():
    shell, _recorder, ledger = _shell()
    shell.world.tools = shell.world.tools - {"su"}
    shell.write("su - bob\n")
    text, _status = not_found(shell, "su")
    assert shell.read_available() == text.encode()
    assert shell.user == LOGIN
    assert ledger.faults == []


@pytest.mark.asyncio
async def test_an_exec_under_su_records_that_its_command_reads_end_of_file():
    shell, recorder, ledger = _shell(ROOT)
    script, holes = recognise(f"su -c {shlex.quote('exec </dev/null; id -un')}")
    assert script.apply(shell, holes) == ("root\n", 0)
    assert _steps(recorder, "switched")[-1]["stdin"] == "eof"
    assert ledger.faults == []


def test_a_typed_sh_c_line_is_left_to_other_recognisers():
    load_scripts()
    assert recognise("sh -c 'id -un'") is None
    assert recognise("su -s /bin/bash frank -c 'id -un'") is None


def test_a_name_or_a_prompt_hole_matches_only_its_shape_at_recognition():
    load_scripts()
    assert recognise("su bob carol") is None
    assert recognise("SUDO_PROMPT='Password:' sudo -S id -un") is None
    found = recognise("SUDO_PROMPT='otto-sudo-abcdefgh12345678:' sudo -S id -un")
    assert found is not None
    assert found[1]["cmd"] == "id -un"


UNKNOWN = "frobnicate --now"


@pytest.mark.asyncio
async def test_sudo_l_prints_the_callers_own_shell():
    shell, _recorder, ledger = _shell(ROOT)
    shell.env["SHELL"] = "/bin/zsh"
    text = (
        "SUDO_PROMPT='otto-sudo-abcdefgh12345678:' sudo -S -l \"${SHELL:-/bin/sh}\" || "
        "if sudo -n -v </dev/null 2>/dev/null; then (exit 100); else (exit 101); fi"
    )
    script, holes = recognise(text)
    assert script.apply(shell, holes) == ("/bin/zsh\n", 0)
    assert ledger.faults == []


@pytest.mark.asyncio
async def test_the_refused_root_password_is_named_root_refused():
    part = await _live("unix-ssh", "run-user-root-credential-refused")
    answered = [s["credential"] for s in part["outside"] if s["step"] == "prompt-answered"]
    assert answered == ["root-refused"]


EXPECTED_KINDS = {
    "unix-ssh-proxied-login": {
        "login": CHAIN,
        "login-transport": LOGIN,
        "chain": "dave",
        "no-credential": NOBODY,
    },
    "unix-ssh-login-is-root": {"login": ROOT, "chain": CHAIN, "no-credential": NOBODY},
}


def test_each_ssh_scenarios_kinds_are_what_its_facts_give_it():
    for scenario in scenarios():
        f = facts(scenario.id)
        by_kind = {k.kind: k.account for k in scenario.kinds}
        assert by_kind["login"] == (CHAIN if f.proxied_login else f.login), scenario.id
        assert by_kind["own-credential"] == "bob"
        assert by_kind["credential-scoped-to-telnet"] == "bob"
        if scenario.id in EXPECTED_KINDS:
            for kind, account in EXPECTED_KINDS[scenario.id].items():
                assert by_kind[kind] == account, (scenario.id, kind)
        else:
            assert by_kind == {k.kind: k.account for k in KINDS}, scenario.id
        roots = [kind for kind, account in by_kind.items() if account == ROOT]
        if f.login == ROOT:
            assert roots == ["login"]
        else:
            assert sorted(roots) == [
                "root-credential-accepted",
                "root-credential-refused",
                "root-no-credential",
            ]


def _wrappers() -> list:
    """Every registered script whose ``apply`` is marked as handing a command to ``run_inner``."""
    from . import _shell
    from .su_model import WRAPPERS

    load_scripts()
    return [s for s in _shell.SCRIPTS if s.apply in WRAPPERS]


def _module_of(apply) -> str:
    return getattr(apply, "func", apply).__module__


def test_a_command_hole_and_the_wrapper_mark_go_together():
    """Every script of the elevation modules with a ``{cmd}`` or ``{eof}`` hole is marked, and
    every mark is on a script with one."""
    from . import _shell
    from .su_model import WRAPPERS

    load_scripts()
    mine = {"su_model", "scripts_elevation"}
    scripts = [s for s in _shell.SCRIPTS if _module_of(s.apply).rsplit(".", 1)[-1] in mine]
    holed = {s.text for s in scripts if "{cmd}" in s.text or "{eof}" in s.text}
    marked = {s.text for s in scripts if s.apply in WRAPPERS}
    assert holed
    assert holed == marked
    registered = {s.apply for s in _shell.SCRIPTS}
    assert all(w in registered for w in WRAPPERS if _module_of(w).rsplit(".", 1)[-1] in mine)


_FILL = {
    "prompt": "otto-sudo-abcdefgh12345678:",
    "user": "bob",
    "cmd": shlex.quote(UNKNOWN),
    "eof": UNKNOWN,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("script", _wrappers(), ids=lambda s: s.text)
async def test_every_wrapper_hole_faults_on_a_command_no_recogniser_knows(script):
    from ._ledger import HarnessFault

    text = script.text
    for name, value in _FILL.items():
        text = text.replace("{" + name + "}", value)
    shell, _recorder, ledger = _shell(ROOT)
    found = recognise(text)
    assert found is not None
    assert found[0].text == script.text
    with pytest.raises(HarnessFault):
        found[0].apply(shell, found[1])
    assert any(UNKNOWN in fault for fault in ledger.faults)


def test_every_ssh_variant_is_stored_against_unix_ssh():
    by_id = {s.id: s for s in scenarios()}
    assert by_id["unix-ssh"].base is None
    variants = [s for s in by_id.values() if s.id != "unix-ssh"]
    assert len(variants) == 12
    assert all(s.base == "unix-ssh" for s in variants)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("caller", "reached"), [(ROOT, True), (LOGIN, False)], ids=["root", "not root"]
)
async def test_su_s_overrides_a_restricted_shell_for_root_only(caller, reached):
    """man su, ``--shell``: ignored for a target with a shell not in /etc/shells, unless root."""
    from otto.host.command_frame import BashFrame, SessionMarkers

    command = f"su -s /bin/sh {RESTRICTED} -c {shlex.quote('id -un')}"
    markers = SessionMarkers.for_session(session_id="0" * 12)
    shell, recorder, ledger = _shell(caller)
    shell.write(BashFrame().frame(command, m=markers))
    if caller != ROOT:
        shell.write(shell.world.passwords[(RESTRICTED, "su")] + "\n")
    out = shell.read_available().decode()
    if reached:
        assert f"{RESTRICTED}\n" in out
        assert _steps(recorder, "switch-refused") == []
    else:
        assert "This account is currently not available." in out
        assert [s["why"] for s in _steps(recorder, "switch-refused")] == ["nologin shell"]
    assert (shell.user, shell.stack) == (caller, [])
    assert ledger.faults == []


_PROMPT = "otto-sudo-abcdefgh12345678:"
_SUDO_S = f"SUDO_PROMPT='{_PROMPT}' sudo -S id -un"
_SUDO_FD = f"<&3 3<&- SUDO_PROMPT='{_PROMPT}' sudo -S \"${{SHELL:-/bin/sh}}\" -c 'id -un'"


def _framed(shell: Shell, command: str, *, stdin_eof: bool) -> None:
    from otto.host.command_frame import BashFrame, ExecRestore, SessionMarkers

    markers = SessionMarkers.for_session(session_id="0" * 12)
    frame = BashFrame().frame_exec(
        command, m=markers, stdin_eof=stdin_eof, restore=ExecRestore.BASELINE
    )
    shell.write(frame)


@pytest.mark.asyncio
async def test_sudo_s_at_end_of_input_is_refused_at_once():
    from .scripts_elevation import NO_PASSWORD, PASSWORD_REQUIRED

    shell, recorder, ledger = _shell(LOGIN)
    _framed(shell, _SUDO_S, stdin_eof=True)
    assert shell.pending is None
    out = shell.read_available().decode()
    assert f"{_PROMPT}{NO_PASSWORD}\n{PASSWORD_REQUIRED}\n" in out
    assert [s["why"] for s in _steps(recorder, "sudo-refused")] == ["no password was provided"]
    assert _steps(recorder, "elevated") == []
    assert ledger.faults == []


@pytest.mark.asyncio
async def test_sudo_s_with_input_open_asks():
    shell, recorder, _ledger = _shell(LOGIN)
    _framed(shell, _SUDO_S, stdin_eof=False)
    assert shell.pending is not None
    assert _steps(recorder, "sudo-refused") == []


@pytest.mark.asyncio
async def test_sudo_s_reading_a_named_descriptor_asks_at_end_of_input():
    shell, recorder, _ledger = _shell(LOGIN)
    _framed(shell, _SUDO_FD, stdin_eof=True)
    assert shell.pending is not None
    assert _steps(recorder, "sudo-refused") == []


@pytest.mark.asyncio
async def test_sudo_missing_in_an_sh_c_body_is_sh_s_not_found():
    from .su_model import run_inner

    shell, _recorder, ledger = _shell(LOGIN)
    shell.world.tools = shell.world.tools - {"sudo"}
    with shell.read_by("sh"):
        expected = not_found(shell, "sudo")
    assert run_inner(shell, f"sh -c {shlex.quote(_SUDO_S)}") == expected
    assert ledger.faults == []


@pytest.mark.asyncio
async def test_a_missing_core_tool_in_an_sh_c_body_is_sh_s_not_found():
    from .su_model import run_inner

    shell, _recorder, ledger = _shell(LOGIN)
    shell.world.tools = shell.world.tools - {"stat"}
    with shell.read_by("sh"):
        expected = not_found(shell, "stat")
    assert expected[0].startswith("sh: 1: stat: ")
    assert run_inner(shell, f"sh -c {shlex.quote(_STAT)}") == expected
    assert ledger.faults == []


@pytest.mark.asyncio
async def test_sudo_missing_on_a_typed_line_is_the_login_shells_not_found():
    shell, _recorder, ledger = _shell(LOGIN)
    shell.world.tools = shell.world.tools - {"sudo"}
    shell.write(f"{_SUDO_S}\n")
    out = shell.read_available()
    assert out.startswith(not_found(shell, "sudo")[0].encode())
    assert ledger.faults == []


_STAT = "stat -c %s /dev/null"
_RBASH = {"shell": "/bin/rbash"}  # a keyword named shell reads as subprocess to ruff


@pytest.mark.parametrize(
    ("command", "argv"),
    [
        (f"SUDO_PROMPT='{_PROMPT}' sudo -S {_STAT}", True),
        (f"sudo -n {_STAT} </dev/null", True),
        (
            f"SUDO_PROMPT='{_PROMPT}' sudo -S \"${{SHELL:-/bin/sh}}\" -c {shlex.quote(_STAT)}",
            False,
        ),  # see the CHAIN2 test below for a caller with sh,
    ],
    ids=["sudo -S argv", "sudo -n argv", "sudo -S shell"],
)
def test_a_missing_command_under_sudo_is_sudos_answer_for_an_argv_only(command, argv):
    import posixpath

    from .scripts_elevation import COMMAND_NOT_FOUND
    from .su_model import run_inner

    shell, recorder, ledger = _shell(ROOT)
    shell.world.tools = shell.world.tools - {"stat"}
    got = run_inner(shell, command)
    ran = [s["command"] for s in recorder.outside if s["step"] == "ran"]
    if argv:
        assert got == (f"{COMMAND_NOT_FOUND.format(tool='stat')}\n", 1)
        assert _STAT not in ran
        assert _steps(recorder, "elevated") == []
    else:
        with shell.read_by(posixpath.basename(shell.env["SHELL"])):
            assert got == not_found(shell, "stat")
    assert ledger.faults == []


def test_a_present_command_under_sudo_argv_runs():
    from .su_model import run_inner

    shell, _recorder, ledger = _shell(ROOT)
    assert run_inner(shell, f"sudo -n {_STAT} </dev/null") == ("0\n", 0)
    assert ledger.faults == []


@pytest.mark.asyncio
async def test_su_s_by_a_user_to_a_listed_shell_honours_it():
    """The other leg of man su ``--shell``: a target whose shell is listed takes ``-s``."""
    from otto.host.command_frame import BashFrame, SessionMarkers

    from .scenarios_ssh import CHAIN2

    command = f"su -s /bin/sh {CHAIN2} -c {shlex.quote('id -un')}"
    markers = SessionMarkers.for_session(session_id="0" * 12)
    shell, recorder, ledger = _shell(LOGIN)
    # rbash is listed, so -s is honoured; the model does not run rbash, so ignoring -s faults
    shell.world.accounts[CHAIN2] = replace(shell.world.accounts[CHAIN2], **_RBASH)
    shell.write(BashFrame().frame(command, m=markers))
    shell.write(shell.world.passwords[(CHAIN2, "su")] + "\n")
    assert f"{CHAIN2}\n" in shell.read_available().decode()
    assert _steps(recorder, "switch-refused") == []
    assert ledger.faults == []


def test_su_to_a_listed_shell_the_model_does_not_run_faults():
    from ._ledger import HarnessFault
    from .scenarios_ssh import CHAIN2
    from .su_model import su

    shell, _recorder, _ledger = _shell(ROOT)
    shell.world.accounts[CHAIN2] = replace(shell.world.accounts[CHAIN2], **_RBASH)
    with pytest.raises(HarnessFault, match="does not run"):
        su(shell, CHAIN2, login=True, framed=True)


@pytest.mark.asyncio
async def test_the_sudo_shell_form_is_read_by_the_callers_shell():
    """CHAIN2's login shell is /bin/sh, root's is bash: the body is read by the caller's $SHELL."""
    from ._world import SudoRule
    from .scenarios_ssh import CHAIN2
    from .su_model import run_inner

    shell, _recorder, ledger = _shell(CHAIN2)
    shell.world.sudoers[CHAIN2] = SudoRule(may=True, asks=False, form="shell")
    shell.world.tools = shell.world.tools - {"stat"}
    assert shell.env["SHELL"] == "/bin/sh"
    command = f"SUDO_PROMPT='{_PROMPT}' sudo -S \"${{SHELL:-/bin/sh}}\" -c {shlex.quote(_STAT)}"
    out, status = run_inner(shell, command)
    assert out.startswith("sh: 1: stat: ")
    assert status == 127
    assert ledger.faults == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("caller", "admitted"), [(LOGIN, True), (NOBODY, False)])
async def test_sudo_asks_before_it_finds_the_command_missing(caller, admitted):
    """The model's order (answer not verified): authenticate, sudoers, then the command."""
    from .scripts_elevation import COMMAND_NOT_FOUND, NOT_IN_SUDOERS

    shell, recorder, ledger = _shell(caller)
    shell.world.tools = shell.world.tools - {"stat"}
    _framed(shell, f"SUDO_PROMPT='{_PROMPT}' sudo -S {_STAT}", stdin_eof=False)
    assert shell.pending is not None
    assert _steps(recorder, "sudo-refused") == []
    shell.write(shell.world.passwords[(caller, "sudo")] + "\n")
    out = shell.read_available().decode()
    missing = COMMAND_NOT_FOUND.format(tool="stat")
    if admitted:
        assert missing in out
        assert [s["why"] for s in _steps(recorder, "sudo-refused")] == ["command not found"]
    else:
        assert missing not in out
        assert NOT_IN_SUDOERS.format(user=caller) in out
    assert len(_steps(recorder, "prompt-answered")) == 1
    assert ledger.faults == []


@pytest.mark.asyncio
async def test_a_nologin_account_is_refused_alike_by_sshd_su_and_sudo_login():
    """One rule decides how an account's session starts: the same account, three ways in."""
    from .double_ssh import SshDouble

    world = build_world("base")
    world.passwords[(RESTRICTED, "ssh")] = "frank-ssh-pw-5t2q"
    ledger = Ledger()
    recorder = Recorder(ledger)
    name_world_secrets(recorder, world)
    double = SshDouble(world, recorder, ledger)
    conn = await double.connect(world.address, username=RESTRICTED, password="frank-ssh-pw-5t2q")
    process = await conn.create_process("id -un")
    assert await process.stdout.read() == b"This account is currently not available.\n"
    assert process.exit_status == 1

    shell, recorder, ledger = _shell(ROOT)
    shell.write(f"su - {RESTRICTED}\n")
    assert shell.read_available() == b"This account is currently not available.\n"
    shell.write(f"sudo -i -u {RESTRICTED}\n")
    assert shell.read_available() == b"This account is currently not available.\n"
    assert [s["why"] for s in _steps(recorder, "switch-refused")] == ["nologin shell"] * 2
    assert (shell.user, shell.stack) == (ROOT, [])
    assert ledger.faults == []


@pytest.mark.asyncio
async def test_a_nested_shell_names_the_shell_it_runs_in_shell():
    """``su -s /bin/sh`` passes its shell to ``push``: what runs is what ``SHELL`` says."""
    shell, _recorder, ledger = _shell(ROOT)
    shell.push("bob", login=False, shell_path="/bin/sh")
    assert (shell.user, shell.shell_name, shell.env["SHELL"]) == ("bob", "sh", "/bin/sh")
    shell.push("carol", login=True, shell_path="/bin/sh")
    assert (shell.shell_name, shell.env["SHELL"]) == ("sh", "/bin/sh")
    assert ledger.faults == []
