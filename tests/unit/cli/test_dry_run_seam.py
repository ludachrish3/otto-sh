"""The ``--dry-run`` seam: validate, print what would run, and stop before the body.

Spec: ``docs/superpowers/specs/2026-08-15-dry-run-contract-design.md`` §1-2.

Every "the body did not run" assertion in this file carries its POSITIVE
CONTROL in the same test — the same command, the same seam, without ``-n`` —
because a guard that only proves absence passes just as happily against a
command that does nothing at all.
"""

import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import typer

from otto.cli.expose import HostGroup
from otto.cli.invoke import LabReference, render_leaf_value
from otto.cli.registry import CommandSpec, cli_command, register_cli_command
from otto.host.element import Element
from otto.result import CommandResult, NotRunResult, Result
from otto.utils import DRY_RUN_HEADLINE, Status, cli_exposed
from tests._fixtures.dispatch import DispatchRunner
from tests.conftest import active_context

runner = DispatchRunner()


def _entry(cls: type) -> object:
    """A host-class record for a test double the CLI reads, never registered."""
    from otto.host.os_profile import HostClassEntry
    from otto.host.specs import UnixHostSpec

    return HostClassEntry(cls, UnixHostSpec)  # type: ignore[arg-type] — a double, not a RemoteHost


def flat(text: str) -> str:
    """Collapse rich's wrapping/padding so a line can be matched as one string."""
    return " ".join(text.split())


# ---------------------------------------------------------------------------
# The flag, threaded exactly the way `output_dir` is threaded
# ---------------------------------------------------------------------------


class TestRegistrationFlagThreading:
    """``dry_run_preview`` reaches the spec from all three registration seams."""

    def test_spec_defaults_to_the_safe_answer(self) -> None:
        assert CommandSpec(name="x", loader=None).dry_run_preview is False

    def test_register_cli_command_threads_the_flag(self) -> None:
        from otto.cli.registry import CLI_COMMANDS

        register_cli_command("_seam_optin", lambda: None, dry_run_preview=True)
        register_cli_command("_seam_default", lambda: None)
        try:
            assert CLI_COMMANDS.get("_seam_optin").dry_run_preview is True
            # positive control: the same call without the kwarg stays safe
            assert CLI_COMMANDS.get("_seam_default").dry_run_preview is False
        finally:
            CLI_COMMANDS.unregister(name="_seam_optin")
            CLI_COMMANDS.unregister(name="_seam_default")

    def test_cli_command_decorator_threads_the_flag(self) -> None:
        from otto.cli.registry import CLI_COMMANDS

        @cli_command(name="_seam_deco", lab_free=True, dry_run_preview=True)
        def _leaf() -> None: ...

        try:
            assert CLI_COMMANDS.get("_seam_deco").dry_run_preview is True
        finally:
            CLI_COMMANDS.unregister(name="_seam_deco")

    def test_cli_exposed_stamps_the_flag_and_defaults_false(self) -> None:
        from otto.cli.expose import verb_marks

        class _Host:
            @cli_exposed(dry_run_preview=True)
            async def previewing(self) -> None: ...

            @cli_exposed
            async def ordinary(self) -> None: ...

        previewing, ordinary = verb_marks(_Host, "previewing"), verb_marks(_Host, "ordinary")
        assert previewing is not None
        assert ordinary is not None
        assert previewing.dry_run_preview is True
        assert ordinary.dry_run_preview is False


# ---------------------------------------------------------------------------
# The SHIPPED registrations — not the harness's private copy of them
# ---------------------------------------------------------------------------


def _shipped(name: str) -> Any:
    """The production ``CommandSpec`` for *name*, from otto's own composition list."""
    from otto.cli.builtin_commands import register_builtin_commands
    from otto.cli.registry import CLI_COMMANDS

    register_builtin_commands()  # idempotent
    return CLI_COMMANDS.get(name)


class TestTheShippedRegistrationCarriesTheFlag:
    """Pin the registration `otto` actually installs, not one a test declared.

    `tests/_fixtures/dispatch.DispatchRunner` builds its OWN `CommandSpec`, so
    every `tests/unit/link/test_cli.py` and `tests/unit/tunnel/test_cli.py`
    assertion is made against a spec the HARNESS wrote. That is the
    mirrored-default drift this codebase keeps getting bitten by: drop
    `dry_run_preview=True` from `otto/cli/builtin_commands.py` and production
    `otto link impair -n` silently seam-stops, its whole deep preview replaced
    by the generic block, while the harness tests notice nothing.

    Two independent guards, because either alone is escapable:

    * this class, which reads the production registry directly, and
    * `DispatchRunner` reading the same registry (see
      `shipped_dry_run_preview`) so the link/tunnel CLI tests are DRIVEN by
      the shipped flag and go red as a set if it disappears.
    """

    @pytest.mark.parametrize("name", ["link", "tunnel"])
    def test_link_and_tunnel_ship_the_opt_in(self, name: str) -> None:
        assert _shipped(name).dry_run_preview is True, (
            f"`otto {name}` no longer declares dry_run_preview=True, so `otto {name} "
            f"... -n` now stops at the seam and prints the generic block instead of "
            f"the plan/refusals/gaps preview it ships"
        )

    @pytest.mark.parametrize("name", ["host", "test", "run", "cov", "docker"])
    def test_everything_else_keeps_the_safe_default(self, name: str) -> None:
        """POSITIVE CONTROL for the two above: the flag is not simply universal.

        `otto host <id> exec 'uptime' -n` does not opt in — the echoed
        command IS the whole announcement, so there is nothing a body run
        could add — and `test`'s opt-in lives on the `otto test` LEAF, not here.
        """
        assert _shipped(name).dry_run_preview is False

    def test_the_harness_reads_the_shipped_flag_instead_of_declaring_one(self) -> None:
        from tests._fixtures.dispatch import shipped_dry_run_preview

        assert shipped_dry_run_preview("link") is True
        assert shipped_dry_run_preview("tunnel") is True
        # POSITIVE CONTROLS: a registered command without the flag, and a name
        # that has no shipped registration at all (an app built inside a test),
        # both get the safe default rather than an inherited True.
        assert shipped_dry_run_preview("host") is False
        assert shipped_dry_run_preview("seamdemo") is False


class TestTheHostVerbsThatOwnTheirDryRun:
    """Which `otto host` verbs opt out of the seam, pinned as a SET.

    A verb opts in exactly when its body already produces something the
    generic block cannot: `write_file` announces the action, byte count and
    destination without the payload; every transfer verb renders
    `_dry_run_transfer`'s per-file plan (and parses `--mode`, so a typo'd
    `--mode 789` is still caught). Each short-circuits on `is_dry_run()` above
    any device contact — that is the precondition for the flag, not a
    consequence of it.

    The negative half is the interesting one and is asserted in the same test:
    the command verb deliberately does NOT opt in (the echoed command IS the
    whole announcement, so a body run adds nothing and only widens the
    surface), and neither do `exists`/`ls`, which have no preview to give and
    now decline at the library layer instead. `UnixHost.load` is the third:
    its body would read a `put` decline and report `staging <file> failed`, a
    fabricated failure, so the seam stop is the honest answer there.

    `reboot`, `shutdown` and `power` are the fourth kind and the reason the
    rule is not simply "opt in when the preview is richer": they own a
    library-layer arm AND keep the stop, because they are the verbs that touch
    power. See the comment on the negative loop.

    (The verb is `exec`; `BaseHost.run` carries no `@cli_exposed` stamp and
    reaches no CLI surface.)
    """

    def test_the_opted_in_verbs_are_exactly_the_ones_with_a_shipped_preview(self) -> None:
        from otto.cli.expose import verb_marks
        from otto.host.docker_host import DockerContainerHost
        from otto.host.embedded_host import EmbeddedHost, ZephyrHost
        from otto.host.file_ops import PosixFileOps
        from otto.host.host import BaseHost
        from otto.host.local_host import LocalHost
        from otto.host.unix_host import UnixHost

        # EVERY class that overrides a transfer verb, not just the one the
        # brief named. `put`/`get` are re-stamped on all four host classes and
        # the seam reads the stamp on the class that RESOLVES, so a list that
        # covers three of them leaves the fourth free to lose its flag in
        # silence — which is the drift this whole class exists to catch.
        def preview_of(cls: type, attr: str) -> bool:
            marks = verb_marks(cls, attr)
            assert marks is not None, f"{cls.__name__}.{attr} is not a verb"
            return marks.dry_run_preview

        opted = [
            (PosixFileOps, "write_file"),
            (UnixHost, "get"),
            (UnixHost, "put"),
            (LocalHost, "get"),
            (LocalHost, "put"),
            (DockerContainerHost, "get"),
            (DockerContainerHost, "put"),
            (EmbeddedHost, "get"),
            (EmbeddedHost, "put"),
            (ZephyrHost, "load"),
            (ZephyrHost, "unload"),
        ]
        for cls, attr in opted:
            assert preview_of(cls, attr) is True, (
                f"{cls.__name__}.{attr} lost its opt-in, so `--dry-run` now stops "
                f"before the body and the preview it ships is gone"
            )

        # POSITIVE CONTROL — the same attribute on the verbs that must STAY at
        # the safe default. Without this the loop above passes just as happily
        # against a `cli_exposed` that stamps True unconditionally.
        #
        # THE THREE POWER VERBS ARE HERE ON PURPOSE, and `reboot` is the one
        # that argues for itself. All three now own a library-layer
        # `is_dry_run()` arm that announces and acts on nothing, and all three
        # still keep the seam default — a DELIBERATE DOUBLE GUARD rather than
        # an oversight. The stakes are asymmetric: a regressed transfer preview
        # mutates a file, a regressed reboot arm power-cycles hardware, on the
        # very flag that means "I am not sure". The two guards fail
        # independently (the seam reads the typed root options via
        # `dry_run_requested`, the arm reads the active context via
        # `is_dry_run`), so a context-plumbing regression takes out one and
        # leaves the other standing.
        #
        # What the stop costs, recorded so it is a trade and not an oversight:
        # `reboot`'s block loses the controller name and the resolved wait
        # bounds, and a controller-less `--hard` exits 0 printing "would run"
        # instead of raising. Both are reclaimable seam-side later (see
        # `todo/dry-run-followups-2026-08-15.md`).
        for cls, attr in (
            (UnixHost, "exec"),
            (PosixFileOps, "exists"),
            (PosixFileOps, "ls"),
            (UnixHost, "load"),
            (BaseHost, "reboot"),
            (UnixHost, "shutdown"),
            (BaseHost, "power"),
        ):
            assert preview_of(cls, attr) is False, (
                f"{cls.__name__}.{attr} opted into running its body under a dry run"
            )


# ---------------------------------------------------------------------------
# The default: the body never runs
# ---------------------------------------------------------------------------


def _recording_app(calls: list[str]) -> typer.Typer:
    """A two-leaf app whose body is observable, standing in for any command.

    Two commands, not one: Typer flattens a single-command, callback-free app
    into a bare leaf (``registry._typer_app_flattens``), which would make this
    stand in for ``otto monitor`` rather than for a group like ``otto link``.
    """
    app = typer.Typer(name="seamdemo")

    @app.command("go")
    async def go(  # ty: ignore[unused-function]
        target: str,
        delay: int = typer.Option(0, "--delay"),
    ) -> None:
        calls.append(f"{target}:{delay}")

    @app.command("idle")
    async def idle() -> None:  # ty: ignore[unused-function]
        calls.append("idle")

    return app


class TestSeamDefaultStopsTheBody:
    def test_body_does_not_run_under_n_but_does_without_it(self) -> None:
        calls: list[str] = []
        app = _recording_app(calls)

        with active_context(dry_run=True):
            dry = runner.invoke(app, ["go", "edge", "--delay", "50"])
        assert dry.exit_code == 0, dry.output
        assert dry.exception is None, dry.exception
        assert calls == [], f"the seam let the command body run under --dry-run: {calls}"

        # POSITIVE CONTROL, same command, same seam: without -n the body runs.
        # Without this the assertion above would pass against a leaf that never
        # does anything at all.
        real = runner.invoke(app, ["go", "edge", "--delay", "50"])
        assert real.exit_code == 0, real.output
        assert calls == ["edge:50"], "the body did not run even WITHOUT --dry-run"
        assert DRY_RUN_HEADLINE not in real.output

    def test_the_block_names_the_command_the_lab_and_says_nothing_ran(self) -> None:
        calls: list[str] = []
        app = _recording_app(calls)
        with active_context(dry_run=True):
            dry = runner.invoke(app, ["go", "edge", "--delay", "50"])
        out = flat(dry.output)
        assert DRY_RUN_HEADLINE in out
        assert "would run: seamdemo go edge --delay 50" in out
        assert "lab: " in out
        # SUPPRESS THE PAYLOAD, NEVER THE ANNOUNCEMENT: an empty dry run is a bug.
        # ast-grep-ignore: no-stripped-command-value -- CliRunner output, not a command's result
        assert dry.output.strip(), "the dry run printed nothing at all"

    def test_the_announcement_survives_a_silenced_logger(self) -> None:
        """The block is the product, so no log mode or level may fold it away."""
        calls: list[str] = []
        app = _recording_app(calls)
        logging.disable(logging.CRITICAL)
        try:
            with active_context(dry_run=True):
                dry = runner.invoke(app, ["go", "edge"])
        finally:
            logging.disable(logging.NOTSET)
        assert DRY_RUN_HEADLINE in dry.output, (
            "silencing logging silenced the dry run's only output"
        )
        assert calls == []


class TestTheRealRootFlagReachesTheSeam:
    """End to end through ``otto``'s own root callback, not an injected context.

    Everything above installs the dry-run state with ``active_context``. This
    drives the shipped root app so the path the USER takes —
    ``--dry-run`` → ``RootOptions`` on ``ctx.meta`` → the seam — is the one
    under test, and so a ``lab_free`` command (which loads no lab and so has
    no context to inherit a flag from) is covered rather than assumed.
    """

    def test_the_flag_stops_a_lab_free_command_and_it_writes_nothing(self, tmp_path: Any) -> None:
        from typer.testing import CliRunner

        from otto.cli.main import app

        cli = CliRunner()
        out = tmp_path / "schemas"
        args = ["schema", "export", "--out", str(out), "--builtins-only"]

        # prog_name: click derives the root context's own name from argv, which
        # under a runner is "root". Naming it here pins the shape the installed
        # console script actually prints.
        dry = cli.invoke(app, ["--dry-run", *args], env={"OTTO_LAB": ""}, prog_name="otto")
        assert dry.exit_code == 0, dry.output
        assert DRY_RUN_HEADLINE in flat(dry.output)
        assert "would run: otto schema export --out" in flat(dry.output)
        assert "--builtins-only" in flat(dry.output)
        assert not out.exists(), "the dry run wrote the schema files anyway"

        # POSITIVE CONTROL, same command, same seam: without -n the files land.
        real = cli.invoke(app, args, env={"OTTO_LAB": ""}, prog_name="otto")
        assert real.exit_code == 0, real.output
        assert (out / "lab.schema.json").is_file()
        assert DRY_RUN_HEADLINE not in real.output


# ---------------------------------------------------------------------------
# The opt-in: a declared preview runs its own body
# ---------------------------------------------------------------------------


class TestOptInRunsTheBody:
    def test_group_level_flag_lets_the_body_run_under_n(self) -> None:
        calls: list[str] = []
        app = _recording_app(calls)
        with active_context(dry_run=True):
            opted = runner.invoke(app, ["go", "edge"], dry_run_preview=True)
        assert opted.exit_code == 0, opted.output
        assert calls == ["edge:0"], "dry_run_preview=True did not reach the body"

        # POSITIVE CONTROL for the flag itself, same app, same seam: without it
        # the identical invocation is stopped.
        calls.clear()
        with active_context(dry_run=True):
            default = runner.invoke(app, ["go", "edge"])
        assert default.exit_code == 0, default.output
        assert calls == [], "the default registration ran the body"

    def test_leaf_level_stamp_lets_the_body_run_under_n(self) -> None:
        calls: list[str] = []

        def _app(stamp: bool) -> typer.Typer:
            app = typer.Typer(name="seamdemo")

            async def go(target: str) -> None:
                calls.append(target)

            if stamp:
                go.__cli_dry_run_preview__ = True
            app.command("go")(go)
            app.command("idle")(lambda: None)
            return app

        with active_context(dry_run=True):
            opted = runner.invoke(_app(stamp=True), ["go", "edge"])
        assert opted.exit_code == 0, opted.output
        assert calls == ["edge"], "the leaf stamp did not reach the seam"

        # POSITIVE CONTROL: the identical leaf without the stamp is stopped.
        calls.clear()
        with active_context(dry_run=True):
            stopped = runner.invoke(_app(stamp=False), ["go", "edge"])
        assert stopped.exit_code == 0, stopped.output
        assert calls == []


# ---------------------------------------------------------------------------
# `otto host` — real validation, and the verb coroutine that is never awaited
# ---------------------------------------------------------------------------


class SpyHost:
    """A host class whose verbs record that they were actually awaited."""

    def __init__(self, host_id: str = "dut1") -> None:
        self.id = host_id
        self.awaited: list[str] = []
        self.closed = 0

    @cli_exposed
    async def probe(self, deep: bool = False) -> Result:
        self.awaited.append("probe")
        return Result(status=Status.Success, value="probed", msg="")

    @cli_exposed(name="preview-verb", dry_run_preview=True)
    async def preview_verb(self) -> Result:
        self.awaited.append("preview-verb")
        return NotRunResult(status=Status.NotRun, command="uptime", retcode=-1, host_name=self.id)

    async def close(self) -> None:
        self.closed += 1


def _host_app(monkeypatch: pytest.MonkeyPatch, host: SpyHost) -> typer.Typer:
    """An ``otto host``-shaped group over *host*, resolved the production way.

    Only the LAB is faked (``get_host``): the group class, verb synthesis and
    :func:`otto.cli.host.resolve_cli_host` are the shipped ones, so the seam's
    reference resolution is exercised rather than imitated.
    """
    import otto.host.os_profile as op
    from otto.host.targeting import unknown_host_error

    known = {host.id: host}

    def fake_get_host(host_id: str, **_kw: Any) -> SpyHost:
        if host_id in known:
            return known[host_id]
        # The lookup's own miss: `otto host` lists the ids it carries.
        raise unknown_host_error(host_id, lab_name="test", available=list(known))

    # Not a RemoteHost, so not registrable: the table is replaced by a
    # mapping of the one record the CLI reads.
    monkeypatch.setattr(op, "HOST_CLASSES", {"spy": _entry(SpyHost)})
    monkeypatch.setattr("otto.cli.expose.host_class_for_id", lambda _hid: SpyHost)
    monkeypatch.setattr("otto.fleet.get_host", fake_get_host)
    # The run context is stubbed with an empty lab: these tests install no
    # context of their own, and what the seam reads off one is not what they
    # are about.
    empty_lab = SimpleNamespace(lab=SimpleNamespace(hosts={}))
    monkeypatch.setattr("otto.run_context.get_context", lambda: empty_lab)

    app = typer.Typer(name="host", cls=HostGroup)

    @app.callback(invoke_without_command=True)
    def main(  # ty: ignore[unused-function]
        ctx: typer.Context,
        host_id: str = typer.Argument(""),
    ) -> None:
        if ctx.resilient_parsing:
            return
        ctx.meta["_otto_host_request"] = {
            "host_id": host_id,
            "hop": "",
            "term": None,
            "transfer": None,
        }

    return app


class TestHostVerbsAtTheSeam:
    def test_verb_coroutine_is_never_awaited_under_n_but_is_without_it(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        host = SpyHost()
        app = _host_app(monkeypatch, host)

        with active_context(dry_run=True):
            dry = runner.invoke(app, ["dut1", "probe"])
        assert dry.exit_code == 0, dry.output
        assert host.awaited == [], "the host verb ran under --dry-run"
        assert DRY_RUN_HEADLINE in dry.output

        # POSITIVE CONTROL, same verb, same seam: without -n it is awaited.
        real = runner.invoke(app, ["dut1", "probe"])
        assert real.exit_code == 0, real.output
        assert host.awaited == ["probe"], "the verb did not run even WITHOUT --dry-run"

    def test_a_default_host_verb_exits_0_and_does_not_traceback(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The class Task 2's review flagged: a NotRunResult at the renderer.

        Before the seam, an ordinary ``otto host <id> <verb> -n`` reached
        ``render_leaf_value`` with a ``NotRunResult`` — whose ``.value`` raises
        and whose ``exit_code`` is 255 — so the whole default host surface
        either tracebacked or exited non-zero. The seam eliminates the class
        rather than hiding it: the body never runs, so nothing is produced to
        misrender.
        """
        host = SpyHost()
        app = _host_app(monkeypatch, host)
        with active_context(dry_run=True):
            dry = runner.invoke(app, ["dut1", "probe"])
        assert dry.exception is None, f"the dry run tracebacked: {dry.exception!r}"
        assert dry.exit_code == 0, dry.output
        assert "Traceback" not in dry.output

    def test_an_unknown_host_still_fails_under_n(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Validation is REAL, not print-and-exit."""
        host = SpyHost()
        app = _host_app(monkeypatch, host)

        with active_context(dry_run=True):
            bad = runner.invoke(app, ["nosuchbox", "probe"])
        assert bad.exit_code != 0, bad.output
        assert "nosuchbox" in bad.output
        assert DRY_RUN_HEADLINE not in bad.output, (
            "the seam claimed a command would run against a host that does not exist"
        )

        # POSITIVE CONTROL, same seam: the resolvable host DOES reach the block
        # and is named in it. Without this, a seam that refused everything
        # would satisfy the assertion above.
        with active_context(dry_run=True):
            good = runner.invoke(app, ["dut1", "probe"])
        assert good.exit_code == 0, good.output
        assert "references resolve: host 'dut1'" in flat(good.output)

    def test_the_resolved_reference_carries_the_host_ids_probe_will_dial(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``--probe`` (spec §3) dials the reference set the seam resolved."""
        from otto.cli.expose import host_dry_run_references

        monkeypatch.setattr("otto.fleet.get_host", lambda _hid, **_kw: SpyHost())

        class _Ctx:
            obj = None
            meta = {  # noqa: RUF012 — a throwaway ctx stand-in, not a model
                "_otto_host_request": {
                    "host_id": "dut1",
                    "hop": "",
                    "term": None,
                    "transfer": None,
                }
            }

        assert host_dry_run_references(_Ctx()) == [
            LabReference(kind="host", name="dut1", host_ids=["dut1"])
        ]

    def test_an_opted_in_verb_runs_and_its_decline_renders_at_exit_0(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        host = SpyHost()
        app = _host_app(monkeypatch, host)
        with active_context(dry_run=True):
            res = runner.invoke(app, ["dut1", "preview-verb"])
        assert res.exception is None, f"a rendered decline tracebacked: {res.exception!r}"
        assert res.exit_code == 0, res.output
        assert host.awaited == ["preview-verb"], "the opt-in did not reach the verb"


# ---------------------------------------------------------------------------
# The renderer: a decline is announced, never parsed, and never exit 255
# ---------------------------------------------------------------------------


class TestRendererHandlesADecline:
    def test_a_not_run_result_neither_raises_nor_exits_nonzero(self) -> None:
        declined = NotRunResult(status=Status.NotRun, command="uptime", retcode=-1, host_name="box")
        # The fact that makes this test necessary, pinned here rather than
        # assumed: the library-facing exit code of a decline is 255.
        assert declined.exit_code == 255

        render_leaf_value(declined)  # must not raise CommandNotRunError, must not Exit

        # POSITIVE CONTROL, same renderer: a real failure still exits with its
        # own code, so the branch above cannot have swallowed failures wholesale.
        with pytest.raises(typer.Exit) as exc:
            render_leaf_value(
                CommandResult(status=Status.Failed, output="", command="false", retcode=3)
            )
        assert exc.value.exit_code == 3

    def test_a_declines_message_is_what_gets_printed(self, capsys: Any) -> None:
        render_leaf_value(Result(status=Status.NotRun, msg="[DRY RUN] WRITE: 38 bytes -> /tmp/x"))
        assert "[DRY RUN] WRITE: 38 bytes -> /tmp/x" in capsys.readouterr().out

    def test_a_msgless_decline_makes_no_claim_about_device_contact(self, capsys: Any) -> None:
        """A per-RESULT announcement may not speak for the whole invocation.

        This printer is reached on the PREVIEW path, which under
        ``--dry-run --probe`` runs after the probe may have dialed. Reusing the
        run-level headline here would print "no device was contacted" over a
        connection that was just opened — the unsafe direction of the one lie
        this contract exists to remove.
        """
        from otto.cli.invoke import DRY_RUN_DECLINE

        render_leaf_value(
            NotRunResult(status=Status.NotRun, command="uptime", retcode=-1, host_name="box")
        )
        out = flat(capsys.readouterr().out)
        assert DRY_RUN_HEADLINE not in out, (
            "a single declined result claimed no device was contacted"
        )
        assert DRY_RUN_DECLINE in out
        assert "uptime" in out, "the decline stopped naming the command it declined"


# ---------------------------------------------------------------------------
# `otto test` — the verb's options bind, the static tree prints, no pytest runs
# ---------------------------------------------------------------------------


class TestTestPreview:
    """``otto -n test NAMES`` previews on its leaf; the ``test`` spec keeps the default.

    The opt-in is stamped on the ``otto test`` LEAF (``otto/cli/test.py``),
    which also finishes its own dry run: it binds the ``test`` verb's options
    exactly as a run would, then prints the shared block and the static tree.
    """

    def test_dry_run_lists_the_static_tests_and_never_reaches_run_tests(
        self, otto_test_cli: Any, one_project: Any
    ) -> None:
        one_project(files={"tests/test_p.py": "def test_alpha(): pass\ndef test_beta(): pass\n"})
        ran: list[Any] = []

        def spy_run_tests(names: Any, **kw: Any) -> Any:
            ran.append(names)
            raise AssertionError("run_tests must not be reached under --dry-run")

        with patch("otto.suite.run.run_tests", spy_run_tests):
            dry = otto_test_cli(["-n", "test", "test_alpha"])
        assert dry.exit_code == 0, dry.output
        out = flat(dry.output)
        assert DRY_RUN_HEADLINE in out
        assert "would run: otto test test_alpha" in out
        assert "test_alpha" in out
        assert "test_beta" not in out
        assert ran == []

        # POSITIVE CONTROL, same command, same harness: without -n the run happens.
        from pathlib import Path

        from otto.suite.run import SuiteRunResult

        def real_run_tests(names: Any, **kw: Any) -> SuiteRunResult:
            ran.append(names)
            return SuiteRunResult(
                exit_code=0,
                junit_paths=[],
                stability_report=None,
                stability_unstable=False,
                output_dir=Path(),
            )

        with patch("otto.suite.run.run_tests", real_run_tests):
            real = otto_test_cli(["test", "test_alpha"])
        assert real.exit_code == 0, real.output
        assert ran == [["test_alpha"]], "the tests did not run even WITHOUT --dry-run"
        assert DRY_RUN_HEADLINE not in real.output

    def test_the_opt_in_is_on_the_leaf_and_not_on_the_test_command_spec(self) -> None:
        """The structural half, pinned so the drift is named and not inferred."""
        from otto.cli import test as cli_test
        from otto.cli.invoke import DRY_RUN_PREVIEW_ATTR, OWN_OPTIONS_ATTR

        assert _shipped("test").dry_run_preview is False
        # POSITIVE CONTROL: the opt-in DOES exist — one level down, on the leaf.
        # Without it, "the spec says False" would be satisfied by an `otto test`
        # with no preview at all.
        leaf = cli_test.test_app.registered_commands[0].callback
        assert getattr(leaf, DRY_RUN_PREVIEW_ATTR) is True
        assert getattr(leaf, OWN_OPTIONS_ATTR).finishes_dry_run is True


# ---------------------------------------------------------------------------
# `--probe`: THE FLAG PERMITS A CONNECTION, NEVER A COMMAND (spec §3)
# ---------------------------------------------------------------------------


def _root_options(*, dry_run: bool, probe: bool) -> Any:
    """The real ``RootOptions`` the root callback stashes, not a stand-in.

    The production type in the production ``ctx.meta`` slot: a rename of
    either field turns these tests red instead of silently answering "no
    probe" through ``getattr``'s default.
    """
    from tests._fixtures.rootoptions import make_root_options

    return make_root_options(dry_run=dry_run, probe=probe)


def _dialable_host(element: str = "dut1", ip: str = "198.51.100.1") -> Any:
    """A REAL ``UnixHost`` — the family whose ``is_reachable`` is under test.

    Belt and braces on the address, because this file's whole subject is
    dialing: every transport primitive is spied out so no socket is ever
    created, AND the ip is TEST-NET-2 (198.51.100.0/24, RFC 5737 — reserved for
    documentation, guaranteed unroutable) rather than anything that could be a
    real machine. Nothing here may touch the 10.10.200.0/24 lab.
    """
    from otto.host.login_proxy import Cred
    from otto.host.unix_host import UnixHost

    return UnixHost(ip=ip, creds=[Cred(login="root", password="x")], element=Element(name=element))


def _lab_with(*hosts: Any) -> Any:
    from otto.labs.loader import Lab

    lab = Lab(name="probelab")
    for host in hosts:
        lab.add_host(host)
    return lab


def _probe_app(host_ids: "list[str]", *, probe: bool, calls: "list[str]") -> typer.Typer:
    """A leaf that lends the seam a reference set, driven under root options.

    The refs hook is stamped exactly the way ``otto host`` stamps it
    (``__otto_dry_run_refs__`` on the callback), so the seam derives its host
    set the production way rather than through a test-only door.
    """
    from otto.cli.invoke import DRY_RUN_REFS_ATTR

    app = typer.Typer(name="probedemo")

    @app.callback()
    def _root(ctx: typer.Context) -> None:  # ty: ignore[unused-function]
        if ctx.resilient_parsing:
            return
        ctx.meta["_otto_root_options"] = _root_options(dry_run=True, probe=probe)

    async def go() -> None:
        calls.append("go")

    setattr(
        go,
        DRY_RUN_REFS_ATTR,
        lambda _ctx: [LabReference(kind="host", name=host_ids[0], host_ids=list(host_ids))],
    )
    app.command("go")(go)
    app.command("idle")(lambda: None)
    return app


class _TransportSpy:
    """Counts every attempt to OPEN a transport, at the real ``ssh_connect`` seam."""

    def __init__(self, *, fail: bool = False) -> None:
        self.opens: list[Any] = []
        self.fail = fail

    async def __call__(self, *args: Any, **kwargs: Any) -> Any:
        from unittest.mock import MagicMock

        from asyncssh import SSHClientConnection

        self.opens.append(args)
        if self.fail:
            raise OSError("[Errno 111] Connection refused")
        return MagicMock(spec=SSHClientConnection)


def _spy_transport_and_commands(
    monkeypatch: pytest.MonkeyPatch, *, fail: bool = False
) -> "tuple[_TransportSpy, list[str]]":
    """Spy BOTH seams: the transport open, and every command entrypoint.

    ``exec``/``run`` are REPLACED (not wrapped) so a test can fire them
    directly as its own positive control — proving the recorder is wired to
    the attributes the probe would have had to use, rather than asserting an
    empty list against a spy that could never have filled.

    ``functools.wraps`` is load-bearing, not tidiness: ``exec`` is a
    ``@cli_exposed`` verb, and a bare replacement drops the marker so
    ``HostGroup`` stops offering ``otto host <id> exec`` at all — the spy would
    silently change the surface it is supposed to be watching.
    """
    import functools

    from otto.host.unix_host import UnixHost

    opened = _TransportSpy(fail=fail)
    ran: list[str] = []
    monkeypatch.setattr("otto.host.connections.ssh_connect", opened)

    @functools.wraps(UnixHost.exec)
    async def _rec_exec(self: Any, cmd: Any = "", *a: Any, **kw: Any) -> Any:
        ran.append(f"exec:{cmd}")
        return CommandResult(status=Status.Success, output="", command=str(cmd), retcode=0)

    @functools.wraps(UnixHost.run)
    async def _rec_run(self: Any, cmd: Any = "", *a: Any, **kw: Any) -> Any:
        ran.append(f"run:{cmd}")
        return CommandResult(status=Status.Success, output="", command=str(cmd), retcode=0)

    monkeypatch.setattr(UnixHost, "exec", _rec_exec, raising=True)
    monkeypatch.setattr(UnixHost, "run", _rec_run, raising=True)
    return opened, ran


class TestProbeDialsAndNeverCommands:
    def test_probe_opens_one_transport_and_issues_no_command(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The flag's whole promise, both halves, at the real seams.

        ``-n --probe`` on a command naming one host: exactly one transport
        open, and ZERO commands. Both spies carry their positive control in
        this test — the transport spy's is the ``--probe``-off invocation
        below (which must open nothing), and the command spy's is the direct
        call at the end (which must record).
        """
        import asyncio

        host = _dialable_host()
        lab = _lab_with(host)
        opened, ran = _spy_transport_and_commands(monkeypatch)
        calls: list[str] = []

        with active_context(lab=lab, dry_run=True):
            probed = runner.invoke(_probe_app(["dut1"], probe=True, calls=calls), ["go"])

        assert probed.exit_code == 0, probed.output
        assert probed.exception is None, f"the probe tracebacked: {probed.exception!r}"
        assert len(opened.opens) == 1, (
            f"--probe opened {len(opened.opens)} transports, expected exactly one"
        )
        assert ran == [], f"--probe RAN A COMMAND: {ran} — the flag permits a connection only"
        assert calls == [], "the seam let the body run under --dry-run --probe"
        assert "dut1: reachable" in flat(probed.output)

        # POSITIVE CONTROL for the transport spy, same command, same seam:
        # without --probe the identical invocation dials nothing at all. This
        # is the half that keeps every "a dry run contacts no device" guard
        # Tasks 5-5c added true by default.
        opened.opens.clear()
        with active_context(lab=lab, dry_run=True):
            unprobed = runner.invoke(_probe_app(["dut1"], probe=False, calls=calls), ["go"])
        assert unprobed.exit_code == 0, unprobed.output
        assert opened.opens == [], (
            f"a dry run WITHOUT --probe opened {len(opened.opens)} transports"
        )
        assert "probe:" not in flat(unprobed.output)

        # POSITIVE CONTROL for the command spy, on the same attributes the
        # probe would have had to go through: they DO record when a command is
        # issued. Without this, `ran == []` above would pass against a spy
        # wired to nothing.
        asyncio.run(host.exec("uptime"))
        asyncio.run(host.run("uname -a"))
        assert ran == ["exec:uptime", "run:uname -a"], (
            "the command spy cannot observe a command, so proving none ran proves nothing"
        )

    def test_an_unreachable_host_is_reported_and_the_dry_run_still_exits_0(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Reachability is information, not a gate."""
        host = _dialable_host()
        lab = _lab_with(host)
        opened, ran = _spy_transport_and_commands(monkeypatch, fail=True)
        calls: list[str] = []

        with active_context(lab=lab, dry_run=True):
            down = runner.invoke(_probe_app(["dut1"], probe=True, calls=calls), ["go"])

        assert down.exit_code == 0, f"an unreachable host failed the dry run: {down.output}"
        assert "dut1: unreachable" in flat(down.output)
        assert len(opened.opens) == 1, "the unreachable host was never dialed"
        assert ran == [], f"a failed probe fell back to a command: {ran}"

        # POSITIVE CONTROL, same host, same seam: when the dial succeeds the
        # same table says `reachable`. Without it, a probe hard-coded to report
        # every host down would satisfy the assertion above.
        opened.fail = False
        opened.opens.clear()
        with active_context(lab=lab, dry_run=True):
            up = runner.invoke(_probe_app(["dut1"], probe=True, calls=calls), ["go"])
        assert up.exit_code == 0, up.output
        assert "dut1: reachable" in flat(up.output)

    def test_the_probe_is_bounded_by_the_hosts_own_probe_timeout(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``--probe`` bounds its dial the way ``reboot``'s waits do (#451).

        One helper, ``probe_bound``, lifts the bound to what the term needs
        (a console waits out its ``login_timeout``); ``is_reachable`` itself
        treats its ``timeout`` as hard.
        """
        from otto.host.host import PROBE_TIMEOUT_S
        from otto.host.unix_host import UnixHost

        host = _dialable_host()
        lab = _lab_with(host)
        _spy_transport_and_commands(monkeypatch)
        asked: list[float] = []
        bounds: list[float] = []

        def probe_timeout(self: Any, timeout: float = PROBE_TIMEOUT_S) -> float:
            asked.append(timeout)
            return 42.0

        async def reachable(self: Any, *, timeout: float = 10.0, fresh: bool = False) -> bool:
            bounds.append(timeout)
            return True

        monkeypatch.setattr(UnixHost, "probe_bound", probe_timeout, raising=True)
        monkeypatch.setattr(UnixHost, "is_reachable", reachable, raising=True)
        calls: list[str] = []
        with active_context(lab=lab, dry_run=True):
            res = runner.invoke(_probe_app(["dut1"], probe=True, calls=calls), ["go"])

        assert res.exit_code == 0, res.output
        assert asked == [PROBE_TIMEOUT_S]
        assert bounds == [42.0]

    def test_a_family_with_no_connection_probe_is_not_called_unreachable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """ "We could not ask" and "we asked and it said no" are different facts.

        ``DockerContainerHost`` reaches its shell through its parent and has no
        transport of its own, so ``BaseHost.is_reachable`` raises. Reporting
        that as ``unreachable`` would be a measurement nobody took.
        """
        from otto.host.unix_host import UnixHost

        host = _dialable_host()
        lab = _lab_with(host)
        _spy_transport_and_commands(monkeypatch)

        async def _no_probe(self: Any, timeout: float = 10.0) -> bool:
            raise NotImplementedError("is_reachable is not supported on 'DockerContainerHost'")

        monkeypatch.setattr(UnixHost, "is_reachable", _no_probe, raising=True)
        calls: list[str] = []
        with active_context(lab=lab, dry_run=True):
            res = runner.invoke(_probe_app(["dut1"], probe=True, calls=calls), ["go"])

        assert res.exit_code == 0, res.output
        out = flat(res.output)
        assert "dut1: not probed" in out
        assert "dut1: unreachable" not in out, "a family with no probe was reported down"
        assert "DockerContainerHost" in out, "the table did not say WHY it could not ask"

    def test_the_block_stops_claiming_no_contact_once_probe_dialed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The headline is a claim about device contact, so --probe must change it."""
        from otto.utils import DRY_RUN_HEADLINE_PROBED

        host = _dialable_host()
        lab = _lab_with(host)
        _spy_transport_and_commands(monkeypatch)
        calls: list[str] = []

        with active_context(lab=lab, dry_run=True):
            probed = runner.invoke(_probe_app(["dut1"], probe=True, calls=calls), ["go"])
        assert DRY_RUN_HEADLINE not in flat(probed.output), (
            "the block said no device was contacted immediately after dialing one"
        )
        assert DRY_RUN_HEADLINE_PROBED in flat(probed.output)

        # POSITIVE CONTROL, same app, same seam: without --probe the default
        # headline — the one that DOES claim no contact — is what prints.
        with active_context(lab=lab, dry_run=True):
            plain = runner.invoke(_probe_app(["dut1"], probe=False, calls=calls), ["go"])
        assert DRY_RUN_HEADLINE in flat(plain.output)
        assert DRY_RUN_HEADLINE_PROBED not in flat(plain.output)

    def test_a_previewing_command_gets_the_table_and_still_previews(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The table prints ahead of the seam block AND ahead of a preview.

        ``link``/``tunnel`` opt out of the seam stop and run their own body, so
        the probe has to sit above that fork or the whole previewing half of
        the CLI would silently ignore ``--probe``.
        """
        host = _dialable_host()
        lab = _lab_with(host)
        opened, ran = _spy_transport_and_commands(monkeypatch)
        calls: list[str] = []

        with active_context(lab=lab, dry_run=True):
            res = runner.invoke(
                _probe_app(["dut1"], probe=True, calls=calls), ["go"], dry_run_preview=True
            )
        assert res.exit_code == 0, res.output
        assert "dut1: reachable" in flat(res.output), "a previewing command ignored --probe"
        assert calls == ["go"], "the probe swallowed the preview body"
        assert len(opened.opens) == 1
        assert ran == [], f"the previewing path issued a command under --probe: {ran}"

        # POSITIVE CONTROL, same previewing app, same seam: without --probe the
        # body still runs and nothing is dialed — so the assertions above are
        # about the flag, not about the opt-in.
        calls.clear()
        opened.opens.clear()
        with active_context(lab=lab, dry_run=True):
            plain = runner.invoke(
                _probe_app(["dut1"], probe=False, calls=calls), ["go"], dry_run_preview=True
            )
        assert plain.exit_code == 0, plain.output
        assert calls == ["go"]
        assert opened.opens == []

    def test_a_previewing_body_that_stops_keeps_the_seams_probe_outcome(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``stop_dry_run``: a previewing body that has nothing to preview ends as the seam would.

        ``otto -n init`` (no ``--migrate-declared``) is the shipped case. The
        seam already ran ``--probe``; the body's stop must not dial again, and
        its block must still say the probe dialed.
        """
        from otto.cli.invoke import DRY_RUN_REFS_ATTR, stop_dry_run
        from otto.utils import DRY_RUN_HEADLINE_PROBED

        def _app(probe: bool, calls: list[str]) -> typer.Typer:
            app = typer.Typer(name="stopdemo")

            @app.callback()
            def _root(ctx: typer.Context) -> None:  # ty: ignore[unused-function]
                if not ctx.resilient_parsing:
                    ctx.meta["_otto_root_options"] = _root_options(dry_run=True, probe=probe)

            async def go(ctx: typer.Context) -> None:
                calls.append("go")
                stop_dry_run(ctx)

            setattr(
                go,
                DRY_RUN_REFS_ATTR,
                lambda _ctx: [LabReference(kind="host", name="dut1", host_ids=["dut1"])],
            )
            app.command("go")(go)
            app.command("idle")(lambda: None)
            return app

        lab = _lab_with(_dialable_host())
        opened, ran = _spy_transport_and_commands(monkeypatch)
        calls: list[str] = []
        with active_context(lab=lab, dry_run=True):
            res = runner.invoke(_app(True, calls), ["go"], dry_run_preview=True)
        assert res.exit_code == 0, res.output
        assert calls == ["go"]
        assert len(opened.opens) == 1, f"the stop dialed again: {len(opened.opens)} opens"
        assert flat(res.output).count("dut1: reachable") == 1
        assert DRY_RUN_HEADLINE_PROBED in flat(res.output), "the seam's probe outcome was lost"
        assert ran == []

        # POSITIVE CONTROL: without --probe nothing is dialed and the plain headline prints.
        calls.clear()
        opened.opens.clear()
        with active_context(lab=lab, dry_run=True):
            plain = runner.invoke(_app(False, calls), ["go"], dry_run_preview=True)
        assert plain.exit_code == 0, plain.output
        assert calls == ["go"]
        assert opened.opens == []
        assert DRY_RUN_HEADLINE in flat(plain.output)
        assert DRY_RUN_HEADLINE_PROBED not in flat(plain.output)

    def test_a_host_answered_without_a_socket_does_not_license_a_contact_claim(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``local`` is reachable, and reaching it contacted no device.

        ``LocalHost.is_reachable`` returns ``True`` unconditionally with no
        transport. Deriving the headline from "there are results" would print
        "--probe opened a connection" for a run that opened no socket at all.
        """
        from otto.host.local_host import LocalHost
        from otto.utils import DRY_RUN_HEADLINE_PROBED

        local = LocalHost()
        lab = _lab_with(local)
        opened, _ran = _spy_transport_and_commands(monkeypatch)
        calls: list[str] = []

        with active_context(lab=lab, dry_run=True):
            res = runner.invoke(_probe_app([local.id], probe=True, calls=calls), ["go"])

        assert res.exit_code == 0, res.output
        out = flat(res.output)
        assert f"{local.id}: reachable -- no transport to open" in out, (
            "the row hid that this answer cost no connection"
        )
        assert opened.opens == [], "probing the local host opened a transport"
        assert DRY_RUN_HEADLINE_PROBED not in out, (
            "the block claimed --probe opened a connection when no socket was opened"
        )
        assert DRY_RUN_HEADLINE in out

        # POSITIVE CONTROL, same seam, same block: add a host that IS dialed and
        # the headline does flip — so the assertion above is about the socket,
        # not about --probe being inert.
        remote = _dialable_host()
        both = _lab_with(LocalHost(), remote)
        with active_context(lab=both, dry_run=True):
            mixed = runner.invoke(_probe_app([local.id, "dut1"], probe=True, calls=calls), ["go"])
        assert mixed.exit_code == 0, mixed.output
        assert DRY_RUN_HEADLINE_PROBED in flat(mixed.output)
        assert len(opened.opens) == 1

    def test_a_family_with_no_probe_alone_does_not_license_a_contact_claim(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An all-``not probed`` set attempted nothing, so nothing was contacted."""
        from otto.host.unix_host import UnixHost
        from otto.utils import DRY_RUN_HEADLINE_PROBED

        lab = _lab_with(_dialable_host())
        _spy_transport_and_commands(monkeypatch)

        async def _no_probe(self: Any, timeout: float = 10.0) -> bool:
            raise NotImplementedError("is_reachable is not supported on 'DockerContainerHost'")

        monkeypatch.setattr(UnixHost, "is_reachable", _no_probe, raising=True)
        calls: list[str] = []
        with active_context(lab=lab, dry_run=True):
            res = runner.invoke(_probe_app(["dut1"], probe=True, calls=calls), ["go"])

        assert res.exit_code == 0, res.output
        assert "dut1: not probed" in flat(res.output)
        assert DRY_RUN_HEADLINE_PROBED not in flat(res.output), (
            "an all-'not probed' set claimed a connection was opened"
        )

        # POSITIVE CONTROL, same app, same seam: with the family's probe
        # restored the identical run DOES flip the headline.
        monkeypatch.undo()
        opened, _ran = _spy_transport_and_commands(monkeypatch)
        with active_context(lab=_lab_with(_dialable_host()), dry_run=True):
            ok = runner.invoke(_probe_app(["dut1"], probe=True, calls=calls), ["go"])
        assert DRY_RUN_HEADLINE_PROBED in flat(ok.output)
        assert len(opened.opens) == 1

    def test_the_probe_dials_the_transport_the_invocation_chose(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``--term telnet`` must probe TELNET, not the host's configured ssh.

        The override is applied by ``resolve_cli_host`` as a COPY on ``ctx.obj``
        and never reaches the lab, so a probe that re-fetched the bare id would
        dial ssh and report a reachability this invocation would never get.
        """
        import otto.host.os_profile as op
        from otto.host.unix_host import UnixHost

        host = _dialable_host()
        lab = _lab_with(host)
        opened, ran = _spy_transport_and_commands(monkeypatch)
        telnet_opens: list[str] = []

        class _FakeTelnet:
            alive = True

            def __init__(self, hostname: str, **_kw: Any) -> None:
                self.hostname = hostname

            async def connect(self, interactive: bool = False) -> None:
                telnet_opens.append(self.hostname)

            async def close(self) -> None:
                return None

        monkeypatch.setattr("otto.host.connections.TelnetClient", _FakeTelnet)
        op.register_host_class("unix", UnixHost, overwrite=True)
        monkeypatch.setattr("otto.cli.expose.host_class_for_id", lambda _hid: UnixHost)

        def _app(term: "str | None") -> typer.Typer:
            app = typer.Typer(name="host", cls=HostGroup)

            @app.callback(invoke_without_command=True)
            def main(ctx: typer.Context, host_id: str = typer.Argument("")) -> None:  # ty: ignore[unused-function]
                if ctx.resilient_parsing:
                    return
                ctx.meta["_otto_root_options"] = _root_options(dry_run=True, probe=True)
                ctx.meta["_otto_host_request"] = {
                    "host_id": host_id,
                    "hop": "",
                    "term": term,
                    "transfer": None,
                }

            return app

        with active_context(lab=lab, dry_run=True):
            overridden = runner.invoke(_app("telnet"), ["dut1", "exec", "uptime"])
        assert overridden.exit_code == 0, overridden.output
        assert telnet_opens == [host.ip], f"--term telnet did not dial telnet: {telnet_opens}"
        assert opened.opens == [], "--term telnet dialed SSH — the override was dropped"
        assert "dut1: reachable" in flat(overridden.output)
        assert ran == []

        # POSITIVE CONTROL, same host, same seam: with no override the SAME
        # invocation dials the host's configured ssh. Without this, an
        # implementation that always dialed telnet would pass the assertions
        # above.
        telnet_opens.clear()
        with active_context(lab=lab, dry_run=True):
            plain = runner.invoke(_app(None), ["dut1", "exec", "uptime"])
        assert plain.exit_code == 0, plain.output
        assert len(opened.opens) == 1, "the un-overridden probe did not dial ssh"
        assert telnet_opens == [], "the un-overridden probe dialed telnet"

    def test_otto_host_derives_the_dialed_set_from_its_own_shipped_resolver(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """End to end through ``otto host``: one resolver, not a parallel one.

        The other tests in this class lend the seam a reference from a
        synthetic leaf. This one drives the SHIPPED group — ``HostGroup``, verb
        synthesis, ``host_dry_run_references`` → ``resolve_cli_host`` — so the
        host set ``--probe`` dials is the one the verb body would have used,
        rather than a lookalike derived a second way.
        """
        import otto.host.os_profile as op
        from otto.host.unix_host import UnixHost

        host = _dialable_host()
        lab = _lab_with(host)
        opened, ran = _spy_transport_and_commands(monkeypatch)

        op.register_host_class("unix", UnixHost, overwrite=True)
        monkeypatch.setattr("otto.cli.expose.host_class_for_id", lambda _hid: UnixHost)

        def _app(probe: bool) -> typer.Typer:
            app = typer.Typer(name="host", cls=HostGroup)

            @app.callback(invoke_without_command=True)
            def main(ctx: typer.Context, host_id: str = typer.Argument("")) -> None:  # ty: ignore[unused-function]
                if ctx.resilient_parsing:
                    return
                ctx.meta["_otto_root_options"] = _root_options(dry_run=True, probe=probe)
                ctx.meta["_otto_host_request"] = {
                    "host_id": host_id,
                    "hop": "",
                    "term": None,
                    "transfer": None,
                }

            return app

        with active_context(lab=lab, dry_run=True):
            probed = runner.invoke(_app(probe=True), ["dut1", "exec", "uptime"])
        assert probed.exit_code == 0, probed.output
        assert "dut1: reachable" in flat(probed.output), (
            "otto host's own reference did not reach the probe"
        )
        assert len(opened.opens) == 1
        assert ran == [], f"the shipped host path issued a command under --probe: {ran}"

        # POSITIVE CONTROL, same shipped group, same verb: without --probe the
        # identical invocation dials nothing.
        opened.opens.clear()
        with active_context(lab=lab, dry_run=True):
            plain = runner.invoke(_app(probe=False), ["dut1", "exec", "uptime"])
        assert plain.exit_code == 0, plain.output
        assert opened.opens == []


class TestSeamStaysLoopFreeWithoutProbe:
    """Round-3 fix: the seam's OWN tail must never pay for a loop it doesn't need.

    Before this fix ``stop_at_dry_run_seam`` bridged its ENTIRE tail through
    ``run_command(finish_dry_run(...))`` unconditionally — signal handlers,
    a cleanup boundary, and a teardown-deadline lookup, all to print a few
    lines and raise ``typer.Exit(0)``. Patching ``otto.lifecycle.run_command``
    and asserting it went untouched is the only way to prove the loop truly
    never starts; asserting on output alone could not tell this fix apart
    from one that still spins a loop it happens to tear down cleanly.
    """

    def test_a_plain_dry_run_stop_starts_no_event_loop(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        run_command_spy = MagicMock(name="run_command")
        monkeypatch.setattr("otto.lifecycle.run_command", run_command_spy)
        host = _dialable_host()
        lab = _lab_with(host)
        calls: list[str] = []

        with active_context(lab=lab, dry_run=True):
            result = runner.invoke(_probe_app(["dut1"], probe=False, calls=calls), ["go"])

        assert result.exit_code == 0, result.output
        assert calls == [], "the seam let the body run under --dry-run"
        run_command_spy.assert_not_called()

    def test_with_probe_the_seam_still_reports_reachability_unchanged(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Regression guard: routing the probe step through the sync
        ``run_probe`` wrapper directly (rather than through ``finish_dry_run``'s
        own ``run_command`` bridge) must not change a byte of what
        ``-n --probe`` prints — same headline, same transport count, same
        zero commands issued.
        """
        host = _dialable_host()
        lab = _lab_with(host)
        opened, ran = _spy_transport_and_commands(monkeypatch)
        calls: list[str] = []

        with active_context(lab=lab, dry_run=True):
            probed = runner.invoke(_probe_app(["dut1"], probe=True, calls=calls), ["go"])

        assert probed.exit_code == 0, probed.output
        assert len(opened.opens) == 1, (
            f"--probe opened {len(opened.opens)} transports, expected exactly one"
        )
        assert ran == [], f"--probe RAN A COMMAND: {ran}"
        assert calls == [], "the seam let the body run under --dry-run --probe"
        assert "dut1: reachable" in flat(probed.output)


class TestProbeRequiresDryRun:
    def test_bare_probe_is_a_usage_error_naming_the_dependency(self, tmp_path: Any) -> None:
        """Driven through the shipped root app: this is a ROOT-option contract."""
        from typer.testing import CliRunner

        from otto.cli.main import app

        cli = CliRunner()
        out = tmp_path / "schemas"
        args = ["schema", "export", "--out", str(out), "--builtins-only"]

        bare = cli.invoke(app, ["--probe", *args], env={"OTTO_LAB": ""}, prog_name="otto")
        assert bare.exit_code == 2, f"bare --probe was not a usage error: {bare.output}"
        assert "--dry-run" in flat(bare.output), (
            "the usage error did not name the option --probe depends on"
        )
        assert not out.exists(), "the refused invocation ran the command anyway"

        # POSITIVE CONTROL, same flag, same root app: WITH -n it is accepted,
        # exits 0, and announces the probe. Without this the assertion above
        # would pass against a --probe that is simply always rejected.
        paired = cli.invoke(
            app, ["--dry-run", "--probe", *args], env={"OTTO_LAB": ""}, prog_name="otto"
        )
        assert paired.exit_code == 0, paired.output
        assert "probe:" in flat(paired.output), "the accepted --probe announced nothing"
        assert not out.exists(), "the dry run wrote the schema files anyway"


class TestProbeHostSetAndTable:
    def test_the_dial_list_is_every_reference_kind_deduplicated_in_order(self) -> None:
        """Host args directly, a link's endpoints, a tunnel's chain — one rule."""
        from otto.cli.probe import ProbeTarget, probe_targets

        assert probe_targets(
            [
                LabReference(kind="host", name="dut1", host_ids=["dut1"]),
                LabReference(kind="link", name="lan", host_ids=["dut1", "dut2"]),
                LabReference(kind="tunnel", name="t1", host_ids=["dut2", "hop1"]),
                LabReference(kind="host", name="nohosts"),
            ]
        ) == [ProbeTarget("dut1"), ProbeTarget("dut2"), ProbeTarget("hop1")]

    def test_the_dial_list_carries_the_invocations_protocol_overrides(self) -> None:
        """``--term``/``--transfer`` ride the reference through to the dial."""
        from otto.cli.probe import ProbeTarget, probe_targets

        assert probe_targets(
            [
                LabReference(
                    kind="host", name="dut1", host_ids=["dut1"], term="telnet", transfer="ftp"
                )
            ]
        ) == [ProbeTarget("dut1", term="telnet", transfer="ftp")]

    def test_the_table_reports_each_state_without_consulting_a_clock(self) -> None:
        """The renderer is pure, so no assertion here is wall-clock bound."""
        from otto.cli.probe import (
            NO_TRANSPORT,
            NOT_PROBED,
            REACHABLE,
            UNREACHABLE,
            ProbeResult,
            probe_report_lines,
        )

        assert probe_report_lines(
            [
                ProbeResult("dut1", REACHABLE, connect_ms=12.4, dialed=True),
                ProbeResult("dut2", UNREACHABLE, dialed=True),
                ProbeResult("cont1", NOT_PROBED, detail="no probe for 'DockerContainerHost'"),
                ProbeResult("local", REACHABLE, detail=NO_TRANSPORT),
            ]
        ) == [
            "dut1: reachable (connect 12 ms)",
            "dut2: unreachable",
            "cont1: not probed -- no probe for 'DockerContainerHost'",
            "local: reachable -- no transport to open",
        ]

    def test_only_a_real_dial_counts_as_device_contact(self) -> None:
        """The headline predicate counts SOCKETS, not rows.

        The two ways a row can exist without a socket — a family with no probe,
        and a host answered without one — must not license the block to claim a
        connection was opened.
        """
        from otto.cli.probe import (
            NO_TRANSPORT,
            NOT_PROBED,
            REACHABLE,
            UNREACHABLE,
            ProbeResult,
            probe_contacted,
        )

        assert probe_contacted([]) is False
        assert probe_contacted([ProbeResult("cont1", NOT_PROBED, detail="no probe")]) is False
        assert probe_contacted([ProbeResult("local", REACHABLE, detail=NO_TRANSPORT)]) is False

        # POSITIVE CONTROL, same predicate: a host that WAS dialed flips it —
        # reachable or not, because a refused connection is still contact.
        assert probe_contacted([ProbeResult("dut1", REACHABLE, dialed=True)]) is True
        assert probe_contacted([ProbeResult("dut1", UNREACHABLE, dialed=True)]) is True
        assert (
            probe_contacted(
                [
                    ProbeResult("local", REACHABLE, detail=NO_TRANSPORT),
                    ProbeResult("dut1", REACHABLE, dialed=True),
                ]
            )
            is True
        )

    def test_a_command_naming_no_host_says_so_rather_than_printing_nothing(self) -> None:
        """SUPPRESS THE PAYLOAD, NEVER THE ANNOUNCEMENT."""
        from otto.cli.probe import PROBE_NO_HOSTS, print_probe_report

        with patch("rich.print") as rprint:
            print_probe_report([])
        assert rprint.call_count == 1
        assert PROBE_NO_HOSTS in rprint.call_args[0][0]


# ---------------------------------------------------------------------------
# Task 4b fix round 2, item 1: one shared probe/resolve/print/exit tail, and
# `--probe` must never be dropped for a SELF-FINISHING leaf (options=...).
# ---------------------------------------------------------------------------


def _options_leaf_app(
    *, probe: bool, preview: bool, names_host: bool, calls: "list[str]"
) -> typer.Typer:
    """A self-finishing leaf (``options=`` via ``prepare_command_target``), root-stashed.

    Mirrors :func:`_probe_app`'s shape (its own root callback stashes
    ``_otto_root_options``, its own leaf lends the seam/tail a reference
    resolver) but for a leaf that carries options, so it validates and shows
    them itself instead of the generic seam doing it.

    *preview* stamps the leaf's OWN ``DRY_RUN_PREVIEW_ATTR`` (the
    per-leaf escape hatch, not a group-level ``CommandSpec``), so this is
    drivable through a bare ``runner.invoke`` with no synthetic
    ``dry_run_preview=`` needed. *names_host* stamps ``DRY_RUN_REFS_ATTR``
    naming ``dut1``, or leaves it unset (a leaf that names no host).
    """
    from otto import options
    from otto.cli.invoke import DRY_RUN_PREVIEW_ATTR, DRY_RUN_REFS_ATTR, prepare_command_target

    @options
    class Opts:
        k: int = 1

        def __post_init__(self) -> None:
            if self.k < 1:
                raise ValueError("k must be >= 1")

    async def go(opts: Opts) -> None:
        calls.append(f"go k={opts.k}")

    if names_host:
        setattr(
            go,
            DRY_RUN_REFS_ATTR,
            lambda _ctx: [LabReference(kind="host", name="dut1", host_ids=["dut1"])],
        )
    if preview:
        setattr(go, DRY_RUN_PREVIEW_ATTR, True)

    target = prepare_command_target(go, Opts)
    app = typer.Typer(name="optsdemo")

    @app.callback()
    def _root(ctx: typer.Context) -> None:  # ty: ignore[unused-function]
        if ctx.resilient_parsing:
            return
        ctx.meta["_otto_root_options"] = _root_options(dry_run=True, probe=probe)

    app.command("go")(target)
    return app


class TestSelfFinishingLeafSharesTheProbeTail:
    """A leaf with ``options=`` gets the SAME ``--probe`` treatment a plain leaf does."""

    def test_a_previewing_leaf_with_options_still_gets_probed_under_probe(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Regression: a ``dry_run_preview`` leaf WITH options used to drop ``--probe``.

        The wrapper's dry-run branch used to gate the ENTIRE tail (probe
        included) on ``not preview``, so an options-bearing preview leaf
        printed nothing and dialed nothing under ``-n --probe`` — silently
        different from a plain (no-options) preview leaf, which the seam
        already probed. ``finish_dry_run`` now runs the probe step first
        regardless of *preview*, matching that shape.
        """
        host = _dialable_host()
        lab = _lab_with(host)
        opened, _ran = _spy_transport_and_commands(monkeypatch)
        calls: list[str] = []

        with active_context(lab=lab, dry_run=True):
            res = runner.invoke(
                _options_leaf_app(probe=True, preview=True, names_host=True, calls=calls),
                ["go", "--k", "3"],
                async_leaves=True,
            )
        assert res.exit_code == 0, res.output
        assert res.exception is None, repr(res.exception)
        assert "dut1: reachable" in flat(res.output), (
            "an options-bearing preview leaf ignored --probe"
        )
        assert calls == ["go k=3"], "the probe swallowed the preview body"
        assert len(opened.opens) == 1

        # POSITIVE CONTROL: without --probe, options still validate, the body
        # still runs, and nothing is dialed -- so the assertions above are
        # about the flag, not about the opt-in.
        calls.clear()
        opened.opens.clear()
        with active_context(lab=lab, dry_run=True):
            plain = runner.invoke(
                _options_leaf_app(probe=False, preview=True, names_host=True, calls=calls),
                ["go", "--k", "3"],
                async_leaves=True,
            )
        assert plain.exit_code == 0, plain.output
        assert calls == ["go k=3"]
        assert opened.opens == []

        # And a bad value still fails validation before anything else --
        # preview never buys a leaf out of its own options check.
        calls.clear()
        with active_context(lab=lab, dry_run=True):
            bad = runner.invoke(
                _options_leaf_app(probe=False, preview=True, names_host=True, calls=calls),
                ["go", "--k", "0"],
                async_leaves=True,
            )
        assert bad.exit_code == 2, bad.output
        assert calls == []

    def test_a_self_finishing_leaf_naming_a_host_probes_with_no_nested_asyncio_run(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Regression: probing used to nest ``asyncio.run`` inside the leaf's own loop.

        ``finish_dry_run``'s probe step used to call ``run_probe``, which
        bridges into :func:`~otto.lifecycle.run_command` (a bare
        ``asyncio.run``) — safe from the SEAM's sync context, but a
        self-finishing leaf calls ``finish_dry_run`` from INSIDE its own
        body, which is already running under otto's OWN outer
        ``run_command``. The first self-finishing leaf whose references
        named a host raised ``RuntimeError: asyncio.run() cannot be called
        from a running event loop``. The probe step now awaits
        ``probe_references`` directly instead.
        """
        host = _dialable_host()
        lab = _lab_with(host)
        opened, _ran = _spy_transport_and_commands(monkeypatch)
        calls: list[str] = []

        with active_context(lab=lab, dry_run=True):
            res = runner.invoke(
                _options_leaf_app(probe=True, preview=False, names_host=True, calls=calls),
                ["go", "--k", "3"],
                async_leaves=True,
            )
        assert res.exception is None, repr(res.exception)
        assert res.exit_code == 0, res.output
        assert "dut1: reachable" in flat(res.output)
        assert calls == [], "a non-previewing self-finishing leaf ran its body"
        assert len(opened.opens) == 1


class TestTheBlockPrintsResolvedValuesLiterally:
    """#785: a resolved value is user data, so the block prints it through ``print_literal``.

    ``escape()`` alone kept the brackets but let ``:smile:`` become an emoji;
    every line now prints exactly as written, on one line, whatever the width.
    """

    def test_the_would_run_and_options_lines_hold_hostile_text_verbatim(
        self, monkeypatch: pytest.MonkeyPatch, capsys: Any
    ) -> None:
        import dataclasses

        import click

        from otto.cli.invoke import _options_line, print_dry_run_block, would_run_line
        from tests._fixtures.literal_text import HOSTILE, assert_one_verbatim_line

        @dataclasses.dataclass
        class GoOptions:
            name: str

        monkeypatch.setenv("COLUMNS", "40")
        root = click.Context(click.Group("seamdemo"))
        leaf = click.Command("go", params=[click.Option(["--name"])])
        ctx = leaf.make_context("go", ["--name", HOSTILE], parent=root)
        instance = GoOptions(name=HOSTILE)
        print_dry_run_block(ctx, options=[instance])
        out = capsys.readouterr().out
        would_run = f"  would run: {would_run_line(ctx)}"
        assert HOSTILE in would_run
        assert_one_verbatim_line(out, would_run)
        assert_one_verbatim_line(out, f"    {_options_line(instance)}")
        assert_one_verbatim_line(out, DRY_RUN_HEADLINE)
