"""Owner-scoped product lifecycle, ``cleanup``, and ``is_clean``.

The owner filter is what keeps one project's default actions off another project's
products on a shared host: every lifecycle verb takes ``owner=None`` (the
pre-owner behavior — all products) and narrows to ``Product.owner == owner``
when asked. ``is_installed``'s empty-list rule applies to the FILTERED list,
which is the one place vacuous truth would flip an answer.

``cleanup`` is strictly more than ``uninstall``: products first (with their
logs), then dev tools, then the toolchain's declared tools — each removed at
``dest/name``, the path ``install_toolchain_tools`` renames them to.
``is_clean`` is the matching question, and it asks the device rather than
inferring: under a dry run it refuses instead of reporting a host clean nobody
looked at.

Doubles come from ``tests/unit/host/conftest.py``; the products and tools here
are local scripts that record their phases into a shared list.
"""

from pathlib import Path

import pytest

from otto.host.dev_tool import DevTool
from otto.host.product import Product
from otto.host.toolchain import Toolchain, ToolchainTool
from otto.result import CommandNotRunError, Result
from otto.utils import Status
from tests.conftest import active_context


class _ScriptedProduct(Product):
    """Product recording ``name:phase`` into a shared list, with a fixed install state."""

    def __init__(self, name, owner=None, events=None, installed=False, fail_on=None):
        self.name = name
        self.owner = owner
        self.events = events if events is not None else []
        self.installed = installed
        self.fail_on = fail_on

    def _record(self, phase):
        self.events.append(f"{self.name}:{phase}")
        ok = self.fail_on != phase
        return Result(
            status=Status.Success if ok else Status.Failed, msg=f"{self.name} {phase} failed"
        )

    async def stage(self, host):
        del host
        return self._record("stage")

    async def install(self, host):
        del host
        return self._record("install")

    async def uninstall(self, host):
        del host
        return self._record("uninstall")

    async def is_installed(self, host):
        del host
        return self.installed


class _ScriptedTool(DevTool):
    """Dev tool recording ``name:phase``, with a fixed install state."""

    def __init__(self, name, owner=None, events=None, installed=False, fail_on=None):
        self.name = name
        self.owner = owner
        self.events = events if events is not None else []
        self.installed = installed
        self.fail_on = fail_on

    def _record(self, phase):
        self.events.append(f"{self.name}:{phase}")
        ok = self.fail_on != phase
        return Result(
            status=Status.Success if ok else Status.Failed, msg=f"{self.name} {phase} failed"
        )

    async def stage(self, host):
        del host
        return self._record("stage")

    async def install(self, host):
        del host
        return self._record("install")

    async def uninstall(self, host):
        del host
        return self._record("uninstall")

    async def is_installed(self, host):
        del host
        return self.installed


def _tool(name="gdb", source="/tc/bin/gdb", dest="/usr/local/bin"):
    return ToolchainTool(name=name, source=Path(source), dest=Path(dest))


# =========================================================================== #
# Owner filter on the product lifecycle
# =========================================================================== #


@pytest.mark.asyncio
async def test_install_owner_filter_touches_only_owned_products(recording_host):
    events = []
    recording_host.products = [
        _ScriptedProduct("a", owner="acme", events=events),
        _ScriptedProduct("b", owner="other", events=events),
    ]
    assert (await recording_host.install(owner="acme")).is_ok
    assert "a:install" in events
    assert "b:install" not in events
    # The stage half is filtered too, not just the install half.
    assert "b:stage" not in events


@pytest.mark.asyncio
async def test_stage_owner_filter_touches_only_owned_products(recording_host):
    events = []
    recording_host.products = [
        _ScriptedProduct("a", owner="acme", events=events),
        _ScriptedProduct("b", owner="other", events=events),
    ]
    assert (await recording_host.stage(owner="acme")).is_ok
    assert events == ["a:stage"]


@pytest.mark.asyncio
async def test_owner_none_keeps_the_pre_owner_behavior(recording_host):
    # Kills: a filter that treats None as a sentinel owner value and matches
    # only products with no owner — every existing caller would go silent.
    events = []
    recording_host.products = [
        _ScriptedProduct("a", owner="acme", events=events),
        _ScriptedProduct("b", owner=None, events=events),
    ]
    assert (await recording_host.stage()).is_ok
    assert events == ["a:stage", "b:stage"]


@pytest.mark.asyncio
async def test_is_installed_with_owner_and_no_owned_products_is_false(recording_host):
    # Mirrors the empty-products rule: nothing that could be installed is not
    # "installed". Kills: all([]) vacuous truth on the FILTERED list, which
    # would report a project installed on every host it never deployed to.
    recording_host.products = [_ScriptedProduct("b", owner="other", installed=True)]
    assert await recording_host.is_installed(owner="acme") is False


@pytest.mark.asyncio
async def test_is_installed_ignores_another_projects_missing_product(recording_host):
    # Kills: the filter being dropped on the read verbs — project A would report
    # "not installed" because project B has not deployed here.
    recording_host.products = [
        _ScriptedProduct("a", owner="acme", installed=True),
        _ScriptedProduct("b", owner="other", installed=False),
    ]
    assert await recording_host.is_installed(owner="acme") is True
    assert await recording_host.is_installed() is False


@pytest.mark.asyncio
async def test_is_uninstalled_carries_the_owner_through(recording_host):
    recording_host.products = [
        _ScriptedProduct("a", owner="acme", installed=True),
        _ScriptedProduct("b", owner="other", installed=False),
    ]
    assert await recording_host.is_uninstalled(owner="acme") is False
    assert await recording_host.is_uninstalled(owner="other") is True


# =========================================================================== #
# Owner filter on the dev-tool lifecycle
#
# The twin of the product filter above, and it exists for the same reason: the
# per-project actions drive these two verbs owner-scoped, so the filter
# has to be IN the verb. It was a pair of module-level walkers in
# otto.project.actions until the verbs learned ``owner=``; the tests came with
# it, because the behaviour they pin is the behaviour, wherever it lives.
# =========================================================================== #


@pytest.mark.asyncio
async def test_install_dev_tools_owner_filter_touches_only_owned_tools(recording_host):
    # Kills: forgetting the filter — project A's install_tools would stage and
    # install project B's tooling, the cross-project bleed the owner scope forbids.
    events = []
    recording_host.dev_tools = [
        _ScriptedTool("mine", owner="acme", events=events),
        _ScriptedTool("theirs", owner="other", events=events),
    ]
    assert (await recording_host.install_dev_tools(owner="acme")).is_ok
    assert events == ["mine:stage", "mine:install"]


@pytest.mark.asyncio
async def test_install_dev_tools_owner_none_keeps_the_pre_owner_behavior(recording_host):
    # Kills: treating None as a sentinel owner value (matching only unowned
    # tools) — `otto host <id> install-tools` would go silent on every lab
    # whose tools are attached by a project.
    events = []
    recording_host.dev_tools = [
        _ScriptedTool("mine", owner="acme", events=events),
        _ScriptedTool("loose", owner=None, events=events),
    ]
    assert (await recording_host.install_dev_tools()).is_ok
    assert events == ["mine:stage", "mine:install", "loose:stage", "loose:install"]


@pytest.mark.asyncio
async def test_install_dev_tools_stops_the_walk_at_a_tool_that_cannot_install(recording_host):
    # A tool that staged but will not install stops the walk, so later tools
    # are not installed on top of a half-placed prerequisite. Kills:
    # best-effort continuation (the uninstall half's rule, which is NOT this
    # one), and kills staging everything before installing anything.
    events = []
    recording_host.dev_tools = [
        _ScriptedTool("first", owner="acme", events=events, fail_on="install"),
        _ScriptedTool("second", owner="acme", events=events),
    ]
    result = await recording_host.install_dev_tools(owner="acme")
    assert not result.is_ok
    assert result.msg == "first install failed"
    assert events == ["first:stage", "first:install"]


@pytest.mark.asyncio
async def test_uninstall_dev_tools_owner_filter_removes_only_owned_tools(recording_host):
    events = []
    recording_host.dev_tools = [
        _ScriptedTool("mine", owner="acme", events=events),
        _ScriptedTool("theirs", owner="other", events=events),
    ]
    assert (await recording_host.uninstall_dev_tools(owner="acme")).is_ok
    assert events == ["mine:uninstall"]


@pytest.mark.asyncio
async def test_uninstall_dev_tools_is_best_effort_and_reports_the_first_failure(recording_host):
    # Kills: returning at the first failure — a tool that refuses to go would
    # strand the rest of the project's tooling on the board.
    events = []
    recording_host.dev_tools = [
        _ScriptedTool("stuck", owner="acme", events=events, fail_on="uninstall"),
        _ScriptedTool("fine", owner="acme", events=events),
    ]
    result = await recording_host.uninstall_dev_tools(owner="acme")
    assert not result.is_ok
    assert result.msg == "stuck uninstall failed"
    assert events == ["stuck:uninstall", "fine:uninstall"]


@pytest.mark.asyncio
async def test_uninstall_dev_tools_owner_none_removes_every_tool(recording_host):
    events = []
    recording_host.dev_tools = [
        _ScriptedTool("mine", owner="acme", events=events),
        _ScriptedTool("loose", owner=None, events=events),
    ]
    assert (await recording_host.uninstall_dev_tools()).is_ok
    assert events == ["mine:uninstall", "loose:uninstall"]


# =========================================================================== #
# cleanup
# =========================================================================== #


@pytest.mark.asyncio
async def test_cleanup_uninstalls_then_removes_tools(recording_host, tmp_path):
    events = []
    recording_host.products = [_ScriptedProduct("app", events=events)]
    recording_host.dev_tools = [_ScriptedTool("gdbserver", events=events)]
    recording_host.toolchain = Toolchain(tools=[_tool(dest="/d")])
    with active_context(output_dir=tmp_path):
        result = await recording_host.cleanup()
    assert result.is_ok
    # Kills: removing tooling out from under a product that is still installed.
    assert events.index("app:uninstall") < events.index("gdbserver:uninstall")
    assert any("rm -f" in c and "/d/gdb" in c for c in recording_host.exec_calls)


@pytest.mark.asyncio
async def test_cleanup_removes_the_installed_name_not_the_source_basename(recording_host, tmp_path):
    """The installed path is ``dest/name`` — what ``install_toolchain_tools`` renamed to.

    Kills: removing ``dest/source.name``, which leaves the renamed artifact on
    the host forever and reports success doing it.
    """
    recording_host.toolchain = Toolchain(
        tools=[_tool(name="gdb", source="/tc/bin/arm-none-eabi-gdb", dest="/usr/local/bin")]
    )
    with active_context(output_dir=tmp_path):
        assert (await recording_host.cleanup()).is_ok
    assert recording_host.exec_calls == ["rm -f /usr/local/bin/gdb"]


@pytest.mark.asyncio
async def test_cleanup_is_best_effort_and_reports_the_first_failure(recording_host, tmp_path):
    """Kills: returning at the first failure, which strands everything after it."""
    events = []
    recording_host.products = [_ScriptedProduct("app", events=events, fail_on="uninstall")]
    recording_host.dev_tools = [_ScriptedTool("gdbserver", events=events)]
    recording_host.toolchain = Toolchain(tools=[_tool(dest="/d")])
    with active_context(output_dir=tmp_path):
        result = await recording_host.cleanup()
    assert not result.is_ok
    assert result.msg == "app uninstall failed"
    assert "gdbserver:uninstall" in events
    assert any("/d/gdb" in c for c in recording_host.exec_calls)


@pytest.mark.asyncio
async def test_cleanup_removes_dev_tools_through_the_extracted_verb(recording_host, tmp_path):
    # Kills: a re-inlined tool loop in cleanup. The per-project actions
    # call uninstall_dev_tools(owner=…) for their half of the same teardown, so
    # a second copy here drifts from it the moment either changes -- exactly
    # the reason remove_toolchain_tools was extracted below.
    calls = []

    async def _removal(owner=None):
        calls.append(owner)
        return Result(status=Status.Success)

    recording_host.uninstall_dev_tools = _removal
    events = []
    recording_host.dev_tools = [_ScriptedTool("gdbserver", events=events)]
    with active_context(output_dir=tmp_path):
        assert (await recording_host.cleanup()).is_ok
    # Unscoped: `otto host <id> cleanup` is the host-global verb, and every
    # tool on the host is its business.
    assert calls == [None]
    assert events == []  # nothing removed behind the verb's back


@pytest.mark.asyncio
async def test_cleanup_forwards_the_log_flags_to_uninstall(recording_host, tmp_path):
    # Kills: flags accepted at the cleanup seam and dropped one level down —
    # the per-project walk turns debug logs off exactly this way.
    seen = {}

    async def _uninstall(get_product_logs=True, get_debug_logs=True, owner=None):
        seen.update(product=get_product_logs, debug=get_debug_logs, owner=owner)
        return Result(status=Status.Success)

    recording_host.uninstall = _uninstall
    with active_context(output_dir=tmp_path):
        assert (await recording_host.cleanup(get_debug_logs=False)).is_ok
    assert seen == {"product": True, "debug": False, "owner": None}


@pytest.mark.asyncio
async def test_cleanup_declines_under_a_dry_run_instead_of_raising(recording_host, tmp_path):
    """The toolchain removal's result is reported WHOLE, never repacked.

    ``Result(removal.status, msg=removal.output)`` reads ``output`` on a
    ``NotRunResult``, which RAISES ``CommandNotRunError`` — a dry run would
    traceback out of cleanup instead of declining. Kills that repack.
    """
    recording_host.toolchain = Toolchain(tools=[_tool(dest="/d")])
    with active_context(dry_run=True, output_dir=tmp_path):
        result = await recording_host.cleanup(get_product_logs=False, get_debug_logs=False)
    assert result.status is Status.NotRun
    assert not result.is_ok


# =========================================================================== #
# is_clean
# =========================================================================== #


@pytest.mark.asyncio
async def test_is_clean_true_with_nothing_declared(recording_host):
    assert await recording_host.is_clean() is True


@pytest.mark.asyncio
async def test_is_clean_false_while_a_product_is_installed(recording_host):
    recording_host.products = [_ScriptedProduct("app", installed=True)]
    assert await recording_host.is_clean() is False


@pytest.mark.asyncio
async def test_is_clean_false_while_dev_tool_installed(recording_host):
    # Kills: is_clean = is_uninstalled alone (ignoring the tool lifecycles).
    recording_host.products = []
    recording_host.dev_tools = [_ScriptedTool("gdbserver", installed=True)]
    assert await recording_host.is_clean() is False


@pytest.mark.asyncio
async def test_is_clean_false_while_a_toolchain_tool_is_present(recording_host):
    recording_host.toolchain = Toolchain(tools=[_tool(dest="/d")])
    recording_host.script_exec(ok=True)  # `test -e /d/gdb` finds it
    assert await recording_host.is_clean() is False
    assert recording_host.exec_calls == ["test -e /d/gdb"]


@pytest.mark.asyncio
async def test_is_clean_true_when_the_toolchain_tool_is_gone(recording_host):
    recording_host.toolchain = Toolchain(tools=[_tool(dest="/d")])
    recording_host.script_exec(ok=False)  # `test -e /d/gdb` says no
    assert await recording_host.is_clean() is True


@pytest.mark.asyncio
async def test_is_clean_refuses_under_a_dry_run(recording_host):
    """A dry run asked the device nothing; "clean" would be a fabricated fact."""
    recording_host.toolchain = Toolchain(tools=[_tool(dest="/d")])
    with active_context(dry_run=True), pytest.raises(CommandNotRunError):
        await recording_host.is_clean()


# =========================================================================== #
# The host-global toolchain pair (remove_toolchain_tools / toolchain_tools_absent)
#
# Extracted from cleanup/is_clean because the orchestrator needs exactly these
# two steps ON THEIR OWN: one toolchain serves every owner on a host, so the
# per-project walk must not touch it and the lab-level verb sweeps it once. Two
# copies of "which path is the tool at" is the drift this extraction prevents,
# so the tests below pin BOTH the helpers and the fact that cleanup/is_clean
# go through them.
# =========================================================================== #


@pytest.mark.asyncio
async def test_remove_toolchain_tools_removes_each_declared_name(recording_host):
    recording_host.toolchain = Toolchain(
        tools=[
            _tool(name="gdb", source="/tc/bin/arm-none-eabi-gdb", dest="/usr/local/bin"),
            _tool(name="gcov", source="/tc/bin/gcov", dest="/opt/bin"),
        ]
    )
    assert (await recording_host.remove_toolchain_tools()).is_ok
    assert recording_host.exec_calls == ["rm -f /usr/local/bin/gdb", "rm -f /opt/bin/gcov"]


@pytest.mark.asyncio
async def test_remove_toolchain_tools_is_best_effort_and_reports_the_first_failure(recording_host):
    # Kills: returning at the first failure, which strands every later tool.
    recording_host.toolchain = Toolchain(
        tools=[_tool(name="gdb", dest="/d"), _tool(name="gcov", dest="/d")]
    )
    recording_host.script_exec(ok=False)  # the gdb removal refuses
    result = await recording_host.remove_toolchain_tools()
    assert not result.is_ok
    assert recording_host.exec_calls == ["rm -f /d/gdb", "rm -f /d/gcov"]


@pytest.mark.asyncio
async def test_remove_toolchain_tools_with_no_tools_is_a_noop_success(recording_host):
    assert (await recording_host.remove_toolchain_tools()).is_ok
    assert recording_host.exec_calls == []


@pytest.mark.asyncio
async def test_remove_toolchain_tools_declines_under_a_dry_run(recording_host):
    """The removal result is reported WHOLE — a repack reads ``value`` and raises."""
    recording_host.toolchain = Toolchain(tools=[_tool(dest="/d")])
    with active_context(dry_run=True):
        result = await recording_host.remove_toolchain_tools()
    assert result.status is Status.NotRun


@pytest.mark.asyncio
async def test_cleanup_removes_the_toolchain_through_the_extracted_helper(recording_host, tmp_path):
    # Kills: a re-inlined rm -f loop in cleanup. The orchestrator's host-global
    # sweep calls remove_toolchain_tools(), so a second copy here would drift
    # from it the moment either changes.
    calls = []

    async def _removal():
        calls.append("remove")
        return Result(status=Status.Success)

    recording_host.remove_toolchain_tools = _removal
    recording_host.toolchain = Toolchain(tools=[_tool(dest="/d")])
    with active_context(output_dir=tmp_path):
        assert (await recording_host.cleanup()).is_ok
    assert calls == ["remove"]
    assert recording_host.exec_calls == []  # nothing removed behind the helper's back


@pytest.mark.asyncio
async def test_toolchain_tools_absent_answers_the_device(recording_host):
    recording_host.toolchain = Toolchain(tools=[_tool(dest="/d")])
    recording_host.script_exec(ok=True)  # `test -e /d/gdb` finds it
    assert await recording_host.toolchain_tools_absent() is False
    assert recording_host.exec_calls == ["test -e /d/gdb"]

    recording_host.script_exec(ok=False)  # …and now it does not
    assert await recording_host.toolchain_tools_absent() is True


@pytest.mark.asyncio
async def test_toolchain_tools_absent_refuses_under_a_dry_run(recording_host):
    """Same refusal as ``is_clean``: a dry run asked the device nothing."""
    recording_host.toolchain = Toolchain(tools=[_tool(dest="/d")])
    with active_context(dry_run=True), pytest.raises(CommandNotRunError):
        await recording_host.toolchain_tools_absent()


@pytest.mark.asyncio
async def test_is_clean_asks_the_toolchain_question_through_the_extracted_helper(recording_host):
    # Kills: a re-inlined `test -e` loop — the orchestrator's host-global
    # cleanliness sweep asks toolchain_tools_absent(), and two copies of the
    # probe drift apart (which path, and whether a refusal raises).
    calls = []

    async def _absent():
        calls.append("absent")
        return False

    recording_host.toolchain_tools_absent = _absent
    recording_host.toolchain = Toolchain(tools=[_tool(dest="/d")])
    assert await recording_host.is_clean() is False
    assert calls == ["absent"]
    assert recording_host.exec_calls == []


# =========================================================================== #
# Coverage data (#777): cleanup removes it, is_clean asks about it
#
# The sweep itself (what is removed, what is kept, elevation) is pinned in
# tests/unit/host/test_cov_sweep.py; what these pin is that the host verbs
# go through it, scoped and ordered.
# =========================================================================== #


class _InstrumentedProduct(_ScriptedProduct):
    """A scripted product whose build is known to be instrumented: the sweep may touch it."""

    def __init__(self, name, owner=None, **kwargs):
        super().__init__(name, owner=owner, **kwargs)
        self.cov_dir = f"/var/cov/{name}"

    def instrumented(self):
        return True


@pytest.mark.asyncio
async def test_host_cleanup_sweeps_every_owner_after_uninstall(recording_host, tmp_path):
    events = []

    async def _sweep(owner=None):
        events.append(("sweep", owner))
        return Result(status=Status.Success)

    async def _tools(owner=None):
        events.append(("tools", owner))
        return Result(status=Status.Success)

    recording_host.remove_coverage_dirs = _sweep
    recording_host.uninstall_dev_tools = _tools
    recording_host.products = [_ScriptedProduct("app", events=events)]
    with active_context(output_dir=tmp_path):
        assert (await recording_host.cleanup()).is_ok
    assert events == ["app:uninstall", ("sweep", None), ("tools", None)]


@pytest.mark.asyncio
async def test_host_cleanup_removes_staged_files_after_the_tools_and_before_the_toolchain(
    recording_host, tmp_path
):
    """Kills: the step before the tools (their files still there), or after the toolchain."""
    events = []

    def _step(label):
        async def _run(owner=None):
            events.append((label, owner))
            return Result(status=Status.Success)

        return _run

    recording_host.remove_coverage_dirs = _step("coverage")
    recording_host.uninstall_dev_tools = _step("tools")
    recording_host.remove_staged_files = _step("staged")
    recording_host.remove_toolchain_tools = _step("toolchain")
    recording_host.products = [_ScriptedProduct("app", events=events)]
    with active_context(output_dir=tmp_path):
        assert (await recording_host.cleanup()).is_ok
    assert events == [
        "app:uninstall",
        ("coverage", None),
        ("tools", None),
        ("staged", None),
        ("toolchain", None),
    ]


@pytest.mark.asyncio
async def test_host_cleanup_reports_a_failed_staged_removal_and_still_removes_the_toolchain(
    recording_host, tmp_path
):
    removed = []

    async def _staged(owner=None):
        return Result(status=Status.Error, msg="h1: cleanup left staged files: /x/a.bin: busy")

    async def _toolchain():
        removed.append("toolchain")
        return Result(status=Status.Success)

    recording_host.remove_staged_files = _staged
    recording_host.remove_toolchain_tools = _toolchain
    with active_context(output_dir=tmp_path):
        result = await recording_host.cleanup()
    assert result.msg == "h1: cleanup left staged files: /x/a.bin: busy"
    assert removed == ["toolchain"]


@pytest.mark.asyncio
async def test_host_is_clean_asks_the_staged_file_question_after_coverage(recording_host):
    asked = []

    async def _absent(owner=None):
        asked.append(("staged", owner))
        return False

    recording_host.staged_files_absent = _absent
    recording_host.toolchain = Toolchain(tools=[_tool(dest="/d")])
    assert await recording_host.is_clean() is False
    assert asked == [("staged", None)]
    assert recording_host.exec_calls == []  # answered before the toolchain probe


@pytest.mark.asyncio
async def test_host_cleanup_reports_a_failed_sweep_and_still_removes_the_tooling(
    recording_host, tmp_path
):
    tools = []

    async def _sweep(owner=None):
        return Result(
            status=Status.Failed, msg="h1: cleanup left coverage data: app: left /x/a.gcda"
        )

    async def _tools(owner=None):
        tools.append(owner)
        return Result(status=Status.Success)

    recording_host.remove_coverage_dirs = _sweep
    recording_host.uninstall_dev_tools = _tools
    with active_context(output_dir=tmp_path):
        result = await recording_host.cleanup()
    assert not result.is_ok
    assert "cleanup left coverage data" in result.msg
    assert tools == [None]


@pytest.mark.asyncio
async def test_host_is_clean_asks_the_coverage_question(recording_host):
    asked = []

    async def _clean(owner=None):
        asked.append(owner)
        return False

    recording_host.coverage_dirs_clean = _clean
    recording_host.toolchain = Toolchain(tools=[_tool(dest="/d")])
    assert await recording_host.is_clean() is False
    assert asked == [None]
    assert recording_host.exec_calls == []  # answered before the toolchain probe


@pytest.mark.asyncio
async def test_remove_coverage_dirs_sweeps_only_the_owners_eligible_products(
    recording_host, monkeypatch
):
    swept = []

    async def _spy(host, products):
        swept.append([p.name for p in products])
        return Result(status=Status.Success)

    monkeypatch.setattr("otto.host.cov_sweep.remove_coverage", _spy)
    recording_host.products = [
        _InstrumentedProduct("a1", owner="A"),
        _InstrumentedProduct("b1", owner="B"),
        _ScriptedProduct("a2", owner="A"),  # instrumented() is None: never swept
    ]
    assert (await recording_host.remove_coverage_dirs(owner="A")).is_ok
    assert (await recording_host.remove_coverage_dirs()).is_ok
    assert swept == [["a1"], ["a1", "b1"]]


@pytest.mark.asyncio
async def test_coverage_dirs_clean_is_false_while_something_is_left(recording_host, monkeypatch):
    seen = []

    async def _left(host, products):
        seen.append([p.name for p in products])
        return {"a1": ["/var/cov/a1/x.gcda"]}

    monkeypatch.setattr("otto.host.cov_sweep.coverage_left", _left)
    recording_host.products = [_InstrumentedProduct("a1", owner="A")]
    assert await recording_host.coverage_dirs_clean(owner="A") is False
    assert await recording_host.coverage_dirs_clean(owner="B") is False
    assert seen == [["a1"], []]


@pytest.mark.asyncio
async def test_remove_coverage_dirs_on_an_embedded_host_sends_nothing():
    from otto.host.command_frame import ZephyrFrame
    from otto.host.element import Element
    from otto.host.embedded_host import EmbeddedHost
    from otto.logger.mode import LogMode

    board = EmbeddedHost(
        ip="192.0.2.1",
        element=Element(name="zephyr37_fat"),
        log=LogMode.QUIET,
        command_frame=ZephyrFrame(),
    )
    board.products = [_InstrumentedProduct("ext")]

    async def _refuse(*args, **kwargs):
        raise AssertionError("an embedded board has no cov_dir to sweep or probe")

    board.exec = _refuse
    board.run = _refuse
    assert (await board.remove_coverage_dirs()).is_ok
    assert await board.coverage_dirs_clean() is True


# =========================================================================== #
# One meaning at every level (#1056)
# =========================================================================== #


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("flags", "installed", "uninstalled"),
    [
        ([True, True], True, False),
        ([True, False], False, False),  # partly installed: neither
        ([False, False], False, True),
    ],
)
async def test_host_project_and_lab_agree_on_installed_and_uninstalled(
    monkeypatch, recording_host, flags, installed, uninstalled
):
    """Host, project and lab answer the same two questions the same way, on one two-product host.

    The host used to answer ``is_uninstalled`` as ``not is_installed``, so a host
    with one of two products on read as uninstalled -- and as clean -- while the
    project and the lab, which count products, said "partial".
    """
    from otto.project import actions_for, orchestrator
    from otto.project.actions import ProjectActions
    from tests.unit.project.test_orchestrator import _FakeCtx, _register_actions, _wire_lab

    recording_host.products = [
        _ScriptedProduct(f"p{i}", owner="acme", installed=on) for i, on in enumerate(flags)
    ]
    ctx = _FakeCtx([recording_host])
    _register_actions("acme", ProjectActions)
    (acme,) = _wire_lab(monkeypatch, ["acme"], ctx)
    project_actions = actions_for(project=acme, ctx=ctx)

    # The host, whole and owner-scoped.
    for owner in (None, "acme"):
        assert await recording_host.is_installed(owner=owner) is installed
        assert await recording_host.is_uninstalled(owner=owner) is uninstalled
    # The project and the lab reduce the same products.
    assert await project_actions.is_uninstalled() is uninstalled
    assert await orchestrator.is_uninstalled() is uninstalled
    # Anything installed is not clean, at the host and at the project.
    if any(flags):
        assert await recording_host.is_clean() is False
        assert await project_actions.is_clean() is False
