"""A ``"<group> <name>"`` entry is judged wherever its group is resolved, the rebuild included.

``otto.cli.main._OttoGroup.get_command`` judges a group's two-word entries
(``otto.cli.main._judge_group_entries`` → ``otto.cli.registry.check_group_entries``)
at every real resolution: a dispatch or ``--help``, and the completion-cache
rebuild's walk, which resolves each top-level command through it. One rule for
every group, ``host`` and ``cov`` alike. Under a real command the rebuild
reports a bad entry as one ``warning:`` line, once per bootstrap result; under
a TAB it prints nothing, appends nothing, leaves the written cache untainted and
logs the message at DEBUG, and the next real parse of the group reports it.

Every rebuild here runs through ``entry()``, with the cache made writable and
stale and the write recorded (the pattern of
``test_option_candidates.py::test_the_writer_reads_no_selection``): ``cold`` is a
read that finds no ``names`` payload, ``warm-stale`` the shim's hand-over of a TAB
whose cache is stale (``entry(cache_stale=True)``).
"""

import contextvars
import logging
import os
import sys
from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

import otto
from otto.config.env import is_otto_env_var
from otto.params import register_options
from otto.registry import registering_project
from tests._fixtures import bootstrap_seam
from tests._fixtures.bootstrap_seam import fake_bootstrap_result, install_composed
from tests._fixtures.entry_runner import bash_tab, complete
from tests._fixtures.fake_project import fake_project
from tests._fixtures.host_dispatch import invoke_host
from tests.unit.cli.test_host import _make_host_with_session

ENTRIES = ["host nosuchverb", "cov nosuchcmd"]
"""One bad entry under each group: a host verb no registered host class has, a cov command."""

LATER = {"host nosuchverb": ["host", "r1", "ls"], "cov nosuchcmd": ["cov", "get"]}
"""A real dispatch beneath the entry's group, run after the rebuild."""


@otto.options
class Bad:
    bad_level: int = 0


@pytest.fixture
def project_a(tmp_path: Path) -> Any:
    return fake_project("a", root=tmp_path / "a")


@pytest.fixture
def result(monkeypatch: pytest.MonkeyPatch, project_a: Any) -> Any:
    """The published result every run here answers with, ``invoke_host``'s included."""
    for key in list(os.environ):
        if is_otto_env_var(key):
            monkeypatch.delenv(key)
    monkeypatch.setenv("COLUMNS", "200")
    published = install_composed(monkeypatch, fake_bootstrap_result([project_a]))
    monkeypatch.setattr(bootstrap_seam, "fake_bootstrap_result", lambda *a, **k: published)
    return published


@pytest.fixture
def writes(monkeypatch: pytest.MonkeyPatch) -> "list[dict[str, Any]]":
    """Make every cache-reading run rebuild; record each write's ``tainted`` and payloads."""
    stored: list[dict[str, Any]] = []
    monkeypatch.setattr("otto.cli.main._cache_is_writable", lambda projects: True)
    monkeypatch.setattr("otto.config.completion_cache.cache_is_stale", lambda *a, **k: True)
    monkeypatch.setattr("otto.cli.main._cached_names_payload", lambda projects: None)
    monkeypatch.setattr(
        "otto.config.completion_cache.write_sections",
        lambda projects, payloads, **k: stored.append({"tainted": k.get("tainted")}),
    )
    return stored


def _entry(
    monkeypatch: pytest.MonkeyPatch,
    argv: "list[str]",
    *,
    cache_stale: bool = False,
    env: "dict[str, str] | None" = None,
) -> Any:
    """Run ``otto <argv>`` through ``entry(cache_stale=...)`` in a fresh context."""
    wrapper = typer.Typer()

    @wrapper.command()
    def otto_entry() -> None:
        from otto.cli.main import entry

        entry(cache_stale=cache_stale)

    monkeypatch.setattr("sys.argv", ["otto", *argv])
    out = contextvars.Context().run(CliRunner().invoke, wrapper, [], env=env)
    if out.exception is not None and not isinstance(out.exception, SystemExit):
        raise out.exception
    return out


def _messages(result: Any, entry: str) -> "list[str]":
    return [str(e) for e in result.errors if f"{entry!r}" in str(e)]


def _register(entry: str) -> None:
    with registering_project("a"):
        register_options(Bad, verbs=[entry])


def _hosts() -> "dict[str, Any]":
    r1 = _make_host_with_session([("", 0)], name="r1")

    async def ls(*args: Any, **kwargs: Any) -> None:  # pragma: no cover — the gate stops it
        pass

    r1.ls = ls  # type: ignore[method-assign]
    return {"r1": r1}


def _later(monkeypatch: pytest.MonkeyPatch, entry: str, project_a: Any) -> Any:
    argv = LATER[entry]
    if argv[0] == "host":
        return invoke_host(monkeypatch, _hosts(), argv, projects=[project_a], entry=True)
    return _entry(monkeypatch, argv)


@pytest.mark.parametrize("entry", ENTRIES)
def test_a_rebuild_under_a_real_command_reports_an_entry_naming_no_leaf(
    entry, monkeypatch, result, writes, project_a
):
    _register(entry)
    shown = _entry(monkeypatch, ["--help"])
    assert shown.exit_code == 0, shown.output
    assert writes, "root help did not rebuild the cache"
    warnings = [line for line in shown.stderr.splitlines() if line.startswith("warning:")]
    [warning] = [line for line in warnings if f"{entry!r}" in line]
    assert "project 'a'" in warning
    assert len(_messages(result, entry)) == 1

    # The same result in a later run: its startup printer shows the error it
    # holds, and the group's resolution adds no second one.
    later = _later(monkeypatch, entry, project_a)
    [message] = _messages(result, entry)
    assert later.stderr.count(f"warning: {message}") == 1, later.stderr


@pytest.mark.parametrize("how", ["cold", "warm-stale"])
@pytest.mark.parametrize("entry", ENTRIES)
def test_a_rebuild_under_a_tab_prints_nothing_and_fails_nothing(
    entry, how, monkeypatch, result, writes, project_a, capfd, caplog
):
    line = "otto host r1 --"
    unregistered = complete(line)  # what otto's app offers there, before the registration
    assert "--hop" in unregistered, unregistered
    tab = bash_tab(line)
    stale = how == "warm-stale"

    _register(entry)
    errors = list(result.errors)
    with caplog.at_level(logging.DEBUG, logger="otto.cli.registry"):
        answered = _entry(monkeypatch, [], cache_stale=stale, env=tab)
    words, said = capfd.readouterr()
    assert answered.exit_code == 0, answered.output
    assert words.split() == unregistered, words
    assert said == ""
    assert answered.stderr == ""
    assert result.errors == errors
    assert writes == [{"tainted": False}]
    assert any(f"{entry!r}" in r.getMessage() for r in caplog.records), caplog.text

    later = _later(monkeypatch, entry, project_a)
    [message] = _messages(result, entry)
    assert f"warning: {message}" in later.stderr


def test_a_rebuild_judges_only_groups_it_resolved_and_imports_nothing_more(
    monkeypatch, result, writes
):
    """The judgement imports nothing the rebuild does not import without it.

    The baseline is the same rebuild with the judgement switched off, run
    first in this process: it loads what the walk itself needs (every host
    verb, so ``otto.cli.param_synth`` and the host classes it resolves), so
    whatever the judged rebuild then loads inside the judgement is the
    judgement's own cost, whatever ran before this test.
    """
    from otto.cli import main, registry

    with registering_project("a"):
        register_options(Bad, verbs=ENTRIES)
    check = registry.check_group_entries

    monkeypatch.setattr(registry, "check_group_entries", lambda *a, **k: None)
    assert _entry(monkeypatch, ["--help"]).exit_code == 0
    assert writes, "root help did not rebuild the cache"
    assert result.errors == []  # nothing was judged: the baseline is the walk alone

    resolved: list[str] = []
    real = main._OttoGroup._real

    def recorded(self: Any, spec: Any) -> Any:
        resolved.append(spec.name)
        return real(self, spec)

    judged: list[str] = []
    imported: list[str] = []

    def watched(result: Any, spec: Any, group: Any, **kwargs: Any) -> None:
        before = set(sys.modules)
        check(result, spec, group, **kwargs)
        judged.append(spec.name)
        imported.extend(sorted(set(sys.modules) - before))

    monkeypatch.setattr(main._OttoGroup, "_real", recorded)
    monkeypatch.setattr(registry, "check_group_entries", watched)
    writes.clear()
    assert _entry(monkeypatch, ["--help"]).exit_code == 0
    assert writes, "root help did not rebuild the cache"
    assert {"host", "cov"} <= set(judged)
    assert set(judged) <= set(resolved)
    for entry in ENTRIES:  # each entry was really judged, not skipped as judged before
        assert _messages(result, entry), entry
    assert imported == []
