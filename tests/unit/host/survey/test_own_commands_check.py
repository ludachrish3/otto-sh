"""The survey's own-command check: it proves the alias bypass works, and names shadowing functions.

Every run is scripted per command string over a fake host, as the engine's
tests script theirs; nothing is contacted.
"""

import asyncio
import re

import pytest

from otto.check import fingerprint
from otto.host import daemon, docker_cli
from otto.host.element import Element
from otto.host.errors import UnsupportedOnUserlandError
from otto.host.local_host import LocalHost
from otto.host.options import FtpOptions, SshOptions, TelnetOptions
from otto.host.session import ExecOutput, timed_out_result
from otto.host.survey import engine, own_commands
from otto.host.survey.inventory import Inventory
from otto.host.survey.login import LoginOutcome
from otto.host.survey.own_commands import (
    _CORE_OWN_TOOLS,
    ALIAS_CLEANUP,
    ALIAS_DEFINE,
    ALIAS_OWN,
    ALIAS_USE,
    ALIASED_MARK,
    CLEANUP_TIMEOUT_S,
    LINK_TOOLS,
    OWN_COMMAND_UTILITIES,
    RAN_MARK,
    TUNNEL_TOOLS,
    TYPE_QUERY,
    OwnCommandsCheck,
    shadowing_functions,
)
from otto.host.survey.report import own_command_lines
from otto.host.unix_host import UnixHost
from otto.logger.mode import LogMode
from otto.result import CommandResult, Results
from otto.tunnel._tunnel_rows import _ADD_TOOLS, _HANDSHAKE_TOOLS
from otto.utils import Status

_EVAL_BUILTIN = "eval is a shell builtin\n"
"""The function report's control line, as bash and zsh print it."""

_EXPANDS = {
    ALIAS_USE: "__otto_aliased",
    ALIAS_OWN: "__otto_ran",
    TYPE_QUERY: _EVAL_BUILTIN + "rm is /bin/rm",
}


class _Sleep:
    """A scripted answer that never comes back before the bound it runs under."""


class _TimedOut:
    """A scripted answer the session's own timeout gives: a result, returned, not raised."""


class _Host:
    """A host whose ``run`` answers each command from *script*; it records every call.

    An answer is the output text, an exception to raise, ``_Sleep`` to hang,
    ``_TimedOut`` for the result a run's own timeout returns, or a
    ``(status, text)`` pair. ``in_bounded`` is read from the
    recording ``_bounded``, when a test installs one.
    """

    name = "fake"

    def __init__(self, script: dict, *, in_bounded=None) -> None:
        self.script = script
        self.calls: list[tuple[str, bool, object]] = []
        self.unbounded: list[str] = []
        self.in_bounded = in_bounded

    async def run(self, cmds, *, timeout=None, log=None, sudo=False, _own=False):
        cmd = str(cmds)
        assert log is LogMode.NEVER
        self.calls.append((cmd, _own, timeout))
        if self.in_bounded is not None and not self.in_bounded[0]:
            self.unbounded.append(cmd)
        answer = self.script.get(cmd, "")
        if answer is _Sleep:
            await asyncio.sleep(60)
        if answer is _TimedOut:
            return Results.collect(
                items=[timed_out_result(cmd=cmd, timeout=timeout, output=ExecOutput())]
            )
        if isinstance(answer, BaseException):
            raise answer
        status, text = answer if isinstance(answer, tuple) else (Status.Success, answer)
        retcode = 0 if status is Status.Success else 1
        return Results.collect(items=[CommandResult(status=status, output=text, retcode=retcode)])

    def ran(self) -> list[str]:
        return [cmd for cmd, _own, _t in self.calls]


async def _check(host, budget: float = 60.0) -> OwnCommandsCheck:
    return await engine._check_own_commands(host, engine._Deadline(budget), vantage="session:ssh")


@pytest.mark.asyncio
async def test_a_shell_that_expands_aliases_and_bypasses_them_passes():
    host = _Host(dict(_EXPANDS))
    got = await _check(host)
    assert got.aliases == "passed"
    assert got.vantage == "session:ssh"
    owned = {cmd: own for cmd, own, _t in host.calls}
    assert owned == {
        ALIAS_DEFINE: False,
        ALIAS_USE: False,
        ALIAS_OWN: True,
        ALIAS_CLEANUP: False,
        TYPE_QUERY: True,
    }


@pytest.mark.asyncio
async def test_no_alias_expansion_is_not_checked():
    host = _Host({**_EXPANDS, ALIAS_USE: ""})
    got = await _check(host)
    assert got.aliases == "not checked"
    assert got.aliases_detail == "this shell expands no aliases here"
    assert ALIAS_OWN not in host.ran()  # nothing the control did not prove is tested


@pytest.mark.asyncio
async def test_an_aliased_own_run_fails():
    host = _Host({**_EXPANDS, ALIAS_OWN: "__otto_aliased\n__otto_ran"})
    got = await _check(host)
    assert got.aliases == "failed"
    assert got.aliases_detail


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ("", "printed no ran-marker"),
        (OSError("link down"), "OSError: link down"),
        (_Sleep, "timed out"),
        (UnsupportedOnUserlandError("no such shell feature"), "no such shell feature"),
    ],
)
@pytest.mark.asyncio
async def test_a_missing_ran_marker_is_not_checked(monkeypatch, answer, reason):
    monkeypatch.setattr(engine, "INVENTORY_TIMEOUT_S", 0.05)
    monkeypatch.setattr(engine, "BOUND_MARGIN_S", 0.0)
    host = _Host({**_EXPANDS, ALIAS_OWN: answer})
    got = await _check(host)
    assert got.aliases == "not checked"
    assert reason in got.aliases_detail


@pytest.mark.parametrize(
    ("override", "what"),
    [
        ({ALIAS_DEFINE: _TimedOut}, "alias definition"),
        ({ALIAS_USE: _TimedOut}, "positive control"),
        ({ALIAS_OWN: _TimedOut}, "owned run"),
    ],
)
@pytest.mark.asyncio
async def test_a_run_its_own_timeout_answers_is_not_checked(override, what):
    """A run whose own timeout returned its result proves nothing, and the self-test stops there."""
    host = _Host({**_EXPANDS, **override})
    got = await _check(host)
    assert got.aliases == "not checked"
    assert got.aliases_detail == f"the {what} timed out after {engine.INVENTORY_TIMEOUT_S:g}s"
    ran = host.ran()
    (stopped_at,) = override
    assert ran.index(ALIAS_CLEANUP) == ran.index(stopped_at) + 1
    assert ran == [*ran[: ran.index(ALIAS_CLEANUP) + 1], TYPE_QUERY]


@pytest.mark.asyncio
async def test_a_type_run_its_own_timeout_answers_is_not_checked():
    host = _Host({**_EXPANDS, TYPE_QUERY: _TimedOut})
    got = await _check(host)
    assert got.aliases == "passed"
    assert got.functions == "not checked"
    assert got.functions_detail == f"the type run timed out after {engine.INVENTORY_TIMEOUT_S:g}s"
    assert got.shadowed == ()


@pytest.mark.asyncio
async def test_an_echoed_typed_line_never_matches_the_ran_marker():
    assert ALIAS_DEFINE == "alias __otto_t='echo __otto_aliased'"
    assert ALIAS_OWN == "__otto_t; echo __otto_r''an"
    assert ALIAS_OWN.replace("''", "").endswith(f"echo {RAN_MARK}")
    assert RAN_MARK not in ALIAS_OWN
    assert ALIASED_MARK not in ALIAS_OWN
    host = _Host({**_EXPANDS, ALIAS_OWN: ALIAS_OWN})
    got = await _check(host)
    assert got.aliases == "not checked"


_FAILING = [
    ({ALIAS_DEFINE: OSError("gone")}, ALIAS_DEFINE),
    ({ALIAS_USE: ""}, ALIAS_USE),
    ({ALIAS_USE: OSError("gone")}, ALIAS_USE),
    ({ALIAS_USE: _Sleep}, ALIAS_USE),
    ({ALIAS_OWN: ""}, ALIAS_OWN),
    ({ALIAS_OWN: "__otto_aliased\n__otto_ran"}, ALIAS_OWN),
    ({ALIAS_OWN: OSError("gone")}, ALIAS_OWN),
    ({ALIAS_OWN: _Sleep}, ALIAS_OWN),
]


@pytest.mark.parametrize(("override", "last_test_run"), _FAILING)
@pytest.mark.asyncio
async def test_cleanup_runs_after_any_outcome(monkeypatch, override, last_test_run):
    monkeypatch.setattr(engine, "INVENTORY_TIMEOUT_S", 0.05)
    monkeypatch.setattr(engine, "BOUND_MARGIN_S", 0.0)
    host = _Host({**_EXPANDS, **override})
    got = await _check(host)
    assert got.aliases != "passed"
    ran = host.ran()
    assert ran.index(ALIAS_CLEANUP) == ran.index(last_test_run) + 1
    assert ran[-1] == TYPE_QUERY  # the function report comes last, by design


@pytest.mark.asyncio
async def test_a_cleanup_that_fails_leaves_the_outcome_as_it_was():
    host = _Host({**_EXPANDS, ALIAS_CLEANUP: OSError("gone")})
    got = await _check(host)
    assert (got.aliases, got.functions) == ("passed", "passed")


@pytest.mark.asyncio
async def test_cleanup_runs_after_the_deadline_is_spent_midway():
    host = _Host({**_EXPANDS, ALIAS_USE: _Sleep})
    got = await _check(host, budget=0.05)
    assert got.aliases == "not checked"
    assert got.aliases_detail == "survey budget exhausted"
    assert ALIAS_OWN not in host.ran()
    cleanup = [t for cmd, _own, t in host.calls if cmd == ALIAS_CLEANUP]
    assert cleanup == [CLEANUP_TIMEOUT_S]  # its own bound, not the spent deadline
    assert got.functions == "not checked"


@pytest.mark.asyncio
async def test_every_run_is_bounded(monkeypatch):
    inside = [False]
    real = engine._bounded

    async def recording(deadline, timeout, coro):
        inside[0] = True
        try:
            return await real(deadline, timeout, coro)
        finally:
            inside[0] = False

    monkeypatch.setattr(engine, "_bounded", recording)
    host = _Host(dict(_EXPANDS), in_bounded=inside)
    await _check(host)
    assert host.ran() == [ALIAS_DEFINE, ALIAS_USE, ALIAS_OWN, ALIAS_CLEANUP, TYPE_QUERY]
    assert host.unbounded == []

    spent = _Host(dict(_EXPANDS), in_bounded=inside)
    got = await _check(spent, budget=0.0)
    assert spent.calls == []  # nothing was defined, so not even the cleanup runs
    assert (got.aliases, got.functions) == ("not checked", "not checked")


@pytest.mark.asyncio
async def test_each_bound_leaves_the_run_its_own_timeout_first(monkeypatch):
    """Each outer bound is the run's own timeout plus the survey's margin: the run answers first."""
    grants: list[float] = []
    real = engine._bounded

    async def recording(deadline, timeout, coro):
        grants.append(timeout)
        return await real(deadline, timeout, coro)

    monkeypatch.setattr(engine, "_bounded", recording)
    host = _Host(dict(_EXPANDS))
    await _check(host)
    run_timeouts = [t for _cmd, _own, t in host.calls]
    assert run_timeouts == [
        engine.INVENTORY_TIMEOUT_S,
        engine.INVENTORY_TIMEOUT_S,
        engine.INVENTORY_TIMEOUT_S,
        CLEANUP_TIMEOUT_S,
        engine.INVENTORY_TIMEOUT_S,
    ]
    assert engine.BOUND_MARGIN_S > 0
    assert grants == [t + engine.BOUND_MARGIN_S for t in run_timeouts]


@pytest.mark.asyncio
async def test_a_shadowing_function_is_reported_whatever_type_exits():
    output = (
        "rm is a function\n"
        "rm () \n"
        "{ \n"
        "    echo x\n"
        "}\n"
        "ls is a shell function\n"
        "cp is a shell function from /x\n"
        "insmod: not found\n"
        "grep is /usr/bin/grep\n"
        "frob is a function\n"  # not a name on the list
        "eval is a special shell builtin\n"
    )
    assert shadowing_functions(output, ["rm", "ls", "cp", "insmod", "grep"]) == ["rm", "ls", "cp"]
    assert shadowing_functions("rm is a function\r\n", ["rm"]) == ["rm"]

    host = _Host({**_EXPANDS, TYPE_QUERY: (Status.Failed, output)})
    got = await _check(host)
    assert got.functions == "failed"
    assert got.shadowed == ("rm", "ls", "cp")

    clean_output = _EVAL_BUILTIN + "insmod: not found\nrm is /bin/rm"
    clean = _Host({**_EXPANDS, TYPE_QUERY: (Status.Failed, clean_output)})
    got = await _check(clean)
    assert (got.functions, got.shadowed) == ("passed", ())

    broken = _Host({**_EXPANDS, TYPE_QUERY: OSError("gone")})
    got = await _check(broken)
    assert got.functions == "not checked"
    assert "OSError: gone" in got.functions_detail

    silent = _Host({**_EXPANDS, TYPE_QUERY: (Status.Failed, "")})
    got = await _check(silent)
    assert got.functions == "not checked"


@pytest.mark.parametrize(
    "line",
    [
        "rm is an autoload shell function",  # zsh, a function not loaded yet
        "rm is an undefined function",  # ksh93, the same
        "rm is a shell function from /etc/zshrc",
    ],
)
def test_an_autoload_function_is_a_function(line):
    assert shadowing_functions(line, ["rm"]) == ["rm"]


@pytest.mark.asyncio
async def test_a_translated_type_output_is_not_checked():
    """bash's messages follow the locale, and no session sets it: unread output proves nothing.

    Mutation: drop the control and this German output reads as "passed".
    """
    german = (
        "rm ist eine Funktion.\n"
        "rm () \n"
        "{ \n"
        "    echo x\n"
        "}\n"
        "eval ist eine von der Shell mitgelieferte Funktion.\n"
        "insmod: nicht gefunden.\n"
    )
    host = _Host({**_EXPANDS, TYPE_QUERY: (Status.Failed, german)})
    got = await _check(host)
    assert got.functions == "not checked"
    assert got.shadowed == ()
    assert "eval" in got.functions_detail


@pytest.mark.asyncio
async def test_a_function_named_eval_is_read_and_reported():
    """The control is ``type``'s answer for eval in either form: a function there is a finding."""
    host = _Host({**_EXPANDS, TYPE_QUERY: "eval is a function\nrm is /bin/rm"})
    got = await _check(host)
    assert (got.functions, got.shadowed) == ("failed", ("eval",))


def test_the_utility_list_holds_every_existing_list_once():
    union = set(OWN_COMMAND_UTILITIES)
    for listed in (LINK_TOOLS, TUNNEL_TOOLS, _ADD_TOOLS, _HANDSHAKE_TOOLS):
        assert set(listed) <= union
    assert len(OWN_COMMAND_UTILITIES) == len(union)
    assert set(_CORE_OWN_TOOLS).isdisjoint(LINK_TOOLS + TUNNEL_TOOLS)
    assert len(_CORE_OWN_TOOLS) == len(set(_CORE_OWN_TOOLS))
    assert {"eval", "unalias"} <= union
    assert fingerprint.LINK_TOOLS is own_commands.LINK_TOOLS
    assert fingerprint.TUNNEL_TOOLS is own_commands.TUNNEL_TOOLS
    assert " ".join(OWN_COMMAND_UTILITIES) == TYPE_QUERY.removeprefix("LC_ALL=C type ")


_COMMAND_POSITION = re.compile(
    r"(?:^|\|\||&&|[|;&(`{!]|\$\(|\b(?:then|do|else|elif|if|while|until)\b)\s*"
)
_NOT_UTILITIES = frozenset(
    {"if", "then", "else", "fi", "for", "do", "done", "while", "until", "elif", "case", "esac"}
    | {"break", "continue", "eval", "exec", "exit", "export", "return", "set", "shift", "trap"}
    | {"unset", "readonly", "times", "coproc"}
)
"""Shell keywords and special builtins: no function can take their place."""
_PREFIXES = frozenset({"sudo", "setsid", "timeout", "command", "nohup"})


def _command_words(cmd: str) -> set[str]:
    """Each simple command's first word in *cmd*, and the command behind a ``sudo``-like prefix.

    Arithmetic (``$(( ))``) is dropped first, and a name the script defines
    as a function of its own is not a utility.
    """
    cmd = re.sub(r"\$\(\([^)]*\)\)", " ", cmd)
    defined = set(re.findall(r"\b([A-Za-z_]\w*)\(\)", cmd))
    words = set()
    for match in _COMMAND_POSITION.finditer(cmd):
        # An argument that a command gives: its own words have a position of their own.
        toks = re.sub(r"\$\([^()]*\)", " ", cmd[match.end() :]).split()
        while toks:
            if re.fullmatch(r"[A-Za-z_]\w*=\S*", toks[0]):
                toks = toks[1:]
            elif toks[0] in _PREFIXES:
                words.add(toks[0])
                toks = toks[1:]
                while toks and re.fullmatch(r"-\S+|\d+(?:\.\d+)?", toks[0]):
                    toks = toks[1:]
            else:
                break
        word = toks[0].lstrip("\\") if toks else ""
        if re.fullmatch(r"\[|[a-z][a-z0-9_-]*", word) and word not in _NOT_UTILITIES:
            words.add(word)
    return words - defined


def _builder_commands() -> dict[str, str]:
    """Commands otto sends as its own, each from the builder that writes it."""
    from otto.host.process_stop import reap_marked_script
    from otto.host.product import gcda_delete_cmd
    from otto.tunnel.check_probes import bulk_script, handshake_script, trips_script

    return {
        "clock": docker_cli._CLOCK_COMMAND,
        "launcher": daemon.launch_command("s", ["a"]),
        "ps scan": daemon.ps_scan_command("p"),
        "gcda delete": gcda_delete_cmd("/c"),
        "reap": reap_marked_script("V"),
        "tunnel handshake": handshake_script("10.0.0.1", 5),
        "tunnel trips": trips_script("tcp", "10.0.0.1", 5, 8),
        "tunnel bulk": bulk_script("tcp", "10.0.0.1", 5, 8),
    }


def test_the_type_query_reads_the_c_locale_and_fits_an_ash_line():
    """bash's ``type`` answers in the locale; the C locale keeps every answer readable.

    The query is an own command, so it is sized as the session types it: the
    wrapper and the ash frame included, on the echoing ash terminal's ceiling.
    """
    from otto.host.command_frame import AshFrame
    from otto.host.session import refuse_if_typed_line_would_be_cut, typed_line_room

    assert TYPE_QUERY.startswith("LC_ALL=C type ")
    refuse_if_typed_line_would_be_cut(AshFrame(), TYPE_QUERY, echoes=True, owned=True)
    assert typed_line_room(AshFrame(), TYPE_QUERY, echoes=True, owned=True) > 0


def test_the_command_word_reader_reads_words():
    """The census test's reader is not vacuous: it finds the words a known line holds."""
    words = _command_words("{ LC_ALL=C sort -ru || while IFS= read -r _; do :; done; } | cd /x")
    assert words == {"sort", "read", "cd"}
    assert _command_words("timeout $(test -t 0 && echo -f) 5 sort") == {
        "timeout",
        "test",
        "echo",
        "sort",
    }
    assert {"sort", "read", "find"} <= _command_words(_builder_commands()["gcda delete"])
    assert _command_words(TYPE_QUERY) == {"type"}


def test_the_census_names_the_commands_otto_sends():
    for what, cmd in _builder_commands().items():
        missing = _command_words(cmd) - set(OWN_COMMAND_UTILITIES)
        assert not missing, f"{what}: {sorted(missing)}"
    assert {"command", "docker"} <= set(OWN_COMMAND_UTILITIES)  # `command -v docker`


@pytest.mark.parametrize(
    ("builder", "word"),
    [
        ("gcda delete", "sort"),
        ("gcda delete", "read"),
        ("reap", "cd"),
        ("tunnel handshake", "wait"),
        ("launcher", "loginctl"),
        ("launcher", "setsid"),
        ("launcher", "systemd-run"),
    ],
)
def test_a_builtin_or_utility_a_builder_writes_is_on_the_list(builder, word):
    """Each word is read from its builder's command, never restated from the list."""
    assert word in _command_words(_builder_commands()[builder])
    assert word in OWN_COMMAND_UTILITIES


def _unix() -> UnixHost:
    return UnixHost(
        element=Element(name="u1"),
        name="u1",
        ip="127.0.0.1",
        log=LogMode.QUIET,
        ssh_options=SshOptions(port=1),
        telnet_options=TelnetOptions(port=1),
        ftp_options=FtpOptions(port=1),
        valid_terms=["ssh"],
        valid_transfers=["scp", "shell"],
        transfer="scp",
    )


class _Userland:
    elevation = "none"

    async def resolve(self):
        return None

    def is_settled(self, *, name):
        return True

    def has_applet(self, *, applet):
        return "present"


def _scripted_run(script: dict, calls: list):
    async def run(self, cmds, *, timeout=None, log=None, sudo=False, _own=False):
        calls.append((str(cmds), _own))
        text = script.get(str(cmds), "")
        return Results.collect(items=[CommandResult(status=Status.Success, output=text, retcode=0)])

    return run


def _names_the_check(survey) -> bool:
    return any("own" in v.protocol or "alias" in v.protocol for v in survey.verdicts) or any(
        "own" in s or "alias" in s for s in survey.supported
    )


@pytest.mark.asyncio
async def test_the_check_stays_out_of_the_verdicts(monkeypatch):
    calls: list = []
    monkeypatch.setattr(UnixHost, "run", _scripted_run(dict(_EXPANDS), calls))
    monkeypatch.setattr(UnixHost, "userland", lambda self: _Userland())

    async def sftp(connections, *, host, attempted):
        return object()

    monkeypatch.setattr(engine, "open_sftp_or_attribute", sftp)
    unix = engine._UnixSurvey(_unix(), user=None, extra_ports=[])
    await unix.session_tier()
    got = unix.survey.own_commands
    assert got is not None
    assert got.aliases == "passed"
    assert got.vantage.startswith("session:ssh, as ")
    assert got.vantage.endswith(", a terminal")
    assert all(v.protocol in {c.protocol for c in unix.cands} for v in unix.rows)
    assert (ALIAS_OWN, True) in calls

    async def own(host, timeout, *, who=None, login=None):
        return LoginOutcome("supported", "login <local>: session opened")

    async def inventory(run, *, elevate):
        return Inventory(tool="ss", elevated=False, listeners=[], loopback_dropped=0)

    local_calls: list = []
    monkeypatch.setattr(engine, "_open_own_session", own)
    monkeypatch.setattr(engine, "run_inventory", inventory)
    monkeypatch.setattr(LocalHost, "run", _scripted_run(dict(_EXPANDS), local_calls))
    survey = await engine._survey_local(LocalHost())
    assert survey.own_commands is not None
    assert survey.own_commands.vantage.startswith("local, as ")
    assert survey.own_commands.vantage.endswith(", a pipe")
    assert [v.protocol for v in survey.verdicts] == ["shell"]
    assert survey.supported == ["shell"]
    assert not _names_the_check(survey)


def test_the_report_names_the_vantage_and_keeps_not_checked_apart():
    survey = engine.Survey()
    assert own_command_lines(survey) == []
    survey.own_commands = OwnCommandsCheck(
        vantage="session:ssh, as admin, a terminal",
        aliases="passed",
        aliases_detail="",
        functions="failed",
        shadowed=("rm",),
        functions_detail="",
    )
    passed = [str(t) for t in own_command_lines(survey)]
    assert all("session:ssh, as admin, a terminal" in line for line in passed[:2])
    assert any(line.endswith("aliases passed") for line in passed)
    assert (
        "function shadows rm: otto's own commands run it;"
        " rename it, put a wrapper on PATH, or log in as a plain account" in passed
    )
    survey.own_commands = OwnCommandsCheck(
        vantage="local, as me, a pipe",
        aliases="not checked",
        aliases_detail="this shell expands no aliases here",
        functions="passed",
        shadowed=(),
        functions_detail="",
    )
    unchecked = [str(t) for t in own_command_lines(survey)]
    assert any(
        line.endswith("aliases not checked: this shell expands no aliases here")
        for line in unchecked
    )
    assert not any("aliases passed" in line for line in unchecked)
    assert not any(line.startswith("function shadows") for line in unchecked)


@pytest.mark.asyncio
async def test_survey_runs_are_owned():
    host = _Host({"x": "out"})
    got = await engine._run_only(host, "x")
    assert got.output == "out"
    assert host.calls[-1][:2] == ("x", True)
    await engine._hop_run(host, 1.0, "x")
    assert host.calls[-1] == ("x", True, 3.0)
