"""``assert_host_conforms`` and ``assert_transfer_backend_conforms``.

The interesting half is the DECLARATION-against-BEHAVIOUR probe: every shipped
host family is built here the way otto's own host tests build it, and each of
its four ``user=``-taking verbs is called under a dry run and checked against
what :class:`~otto.host.capability_grid.HostCapabilities` promises for it. That
is the only place in the tree where the promise and the code meet, so a family
whose refusal drifts below its dry-run arm fails here rather than in a user's
``--dry-run``.

Every host built below is inert: no connection is opened, and the helper
installs a dry-run context around each probe. The container's parent is a mock
for the same reason otto's own docker tests use one.
"""

import contextlib
import inspect
from abc import abstractmethod
from dataclasses import dataclass, replace
from typing import Annotated
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import Field

from otto.context import try_get_context
from otto.host import Resolve
from otto.host.capability_grid import SessionIdentity, UserSupport, shipped_host_families
from otto.host.docker_host import DockerContainerHost
from otto.host.element import Element
from otto.host.embedded_host import ZephyrHost
from otto.host.host import is_dry_run
from otto.host.local_host import LocalHost
from otto.host.login_proxy import Cred
from otto.host.os_profile import HOST_CLASSES, OS_PROFILES, registered_host_specs
from otto.host.remote_host import RemoteHost
from otto.host.specs import HostSpec, _menu, _selection
from otto.host.transfer import TRANSFER_BACKENDS
from otto.host.transfer.base import BaseFileTransfer, ProgressGranularity
from otto.host.unix_host import UnixHost
from otto.logger.mode import LogMode
from otto.result import CommandNotRunError, Result
from otto.testing import (
    assert_host_conforms,
    assert_host_registrable,
    assert_transfer_backend_conforms,
)
from otto.testing.conformance_host import _probe_identity
from otto.utils import Status


def _mock_parent():
    """A stand-in for the lab host running the docker daemon.

    ``DockerContainerHost`` reaches its container THROUGH this object, so a
    mock is what keeps the container probes off the wire; the dry-run context
    stops the host before it calls any of these anyway.
    """
    parent = MagicMock()
    parent.id = "conformance-parent"
    parent.name = "conformance-parent"
    parent.term = "ssh"
    parent.exec = AsyncMock(return_value=None)
    parent.put = AsyncMock(return_value=Result(status=Status.Success, value={}))
    parent.get = AsyncMock(return_value=Result(status=Status.Success, value={}))
    return parent


def _unix(term: str = "ssh") -> UnixHost:
    """The default `term` is the one the `unix` row's declaration speaks for.

    See `TestTheDeclarationIsPerClassNotPerInstance` for the telnet half.
    """
    return UnixHost(
        ip="192.0.2.1",
        element=Element(name="conformance-unix"),
        creds=[Cred(login="u", password="p")],
        term=term,
        log=LogMode.QUIET,
    )


def _embedded(cls: "type[ZephyrHost]" = ZephyrHost) -> ZephyrHost:
    """``ZephyrHost``, not a bare ``EmbeddedHost``.

    ``EmbeddedHost`` requires a command frame; ``ZephyrHost`` supplies the
    built-in one and redeclares no capabilities, so it answers for the
    ``embedded`` row exactly as ``tests/unit/host`` builds it.

    *cls* lets a test build one of its own subclasses on the same inert
    arguments, so there is a single spelling of "an embedded host that never
    connects".
    """
    return cls(ip="192.0.2.2", element=Element(name="conformance-embedded"), log=LogMode.QUIET)


def _container() -> DockerContainerHost:
    return DockerContainerHost(
        parent=_mock_parent(),
        container_id="conformanceabc",
        project="conformance",
        service="api",
        compose_project="otto-conformance",
    )


INSTANCE_BUILDERS = {
    "unix": _unix,
    "embedded": _embedded,
    "zephyr": _embedded,
    "local": LocalHost,
    "container": _container,
}
"""How each shipped family is constructed for the behavioural probe.

Keyed by row name, so a family added to ``shipped_host_families`` with no
builder here fails the coverage test below rather than quietly going
structural-only.
"""


class TestEveryShippedFamilyConforms:
    @pytest.mark.parametrize("family", shipped_host_families(), ids=lambda f: f.name)
    def test_family_behaves_as_it_declares(self, family):
        """Structural rules plus the declaration-against-behaviour probe."""
        assert_host_conforms(family.cls, instance=INSTANCE_BUILDERS[family.name]())

    def test_every_family_has_a_builder(self):
        """A family with no builder would silently lose its behavioural probe."""
        missing = [f.name for f in shipped_host_families() if f.name not in INSTANCE_BUILDERS]
        assert not missing, f"no instance builder for {missing}; the probe would not run"

    def test_at_least_one_family_declares_each_answer_the_probe_distinguishes(self):
        """The probe has two arms; a suite exercising one of them proves half a rule."""
        declared = {
            getattr(family.capabilities, field)
            for family in shipped_host_families()
            for field in ("run_user", "exec_user", "put_user", "get_user")
        }
        assert UserSupport.refused in declared
        assert declared - {UserSupport.refused}


class TestTheStructuralRules:
    def test_a_class_that_is_not_a_host_is_refused(self):
        class NotAHost:
            pass

        with pytest.raises(
            AssertionError, match=r"must be a subclass of otto\.host\.host\.BaseHost"
        ):
            assert_host_conforms(NotAHost)

    def test_a_class_declaring_no_capabilities_is_refused(self):
        class Undeclared(UnixHost):
            capabilities = "everything"

        with pytest.raises(AssertionError, match="must declare a HostCapabilities"):
            assert_host_conforms(Undeclared)

    def test_a_verb_missing_a_keyword_production_passes_is_refused(self):
        """The expected set is read off the ``Host`` protocol, never retyped."""

        class NoUserOnPut(UnixHost):
            async def put(
                self,
                src_files,
                dest_dir,
                mode=None,
                show_progress=True,
                recursive=False,
                concurrent=True,
                expand=True,
            ):
                return None

        with pytest.raises(AssertionError, match=r"Host\.put: does not accept user by keyword"):
            assert_host_conforms(NoUserOnPut)

    def test_a_family_without_expand_still_conforms(self):
        """``expand`` is optional: a family written before it never expands, and is called so."""

        class NoExpandOnGet(UnixHost):
            async def get(
                self,
                src_files,
                dest_dir,
                user=None,
                show_progress=True,
                recursive=False,
                concurrent=True,
            ):
                return None

        assert_host_conforms(NoExpandOnGet)

    def test_a_verb_that_is_not_async_is_refused(self):
        class SyncLogin(UnixHost):
            def login(self, user=None):
                return None

        with pytest.raises(AssertionError, match=r"Host\.login: must be an async def"):
            assert_host_conforms(SyncLogin)

    def test_a_verb_whose_signature_cannot_be_read_is_refused(self):
        """A third party can bind anything to the name; the rule must survive it."""

        class PutIsNotCallable(UnixHost):
            put = 42

        with pytest.raises(AssertionError, match=r"Host\.put: signature is unreadable"):
            assert_host_conforms(PutIsNotCallable)

    def test_a_switch_user_that_is_not_async_is_refused(self):
        class SyncSwitch(UnixHost):
            def switch_user(self, user="", password=None):
                return None

        with pytest.raises(AssertionError, match=r"Host\.switch_user: must be an async def"):
            assert_host_conforms(SyncSwitch)

    @pytest.mark.parametrize("member", ["as_user"])
    def test_a_context_member_written_as_a_coroutine_is_refused(self, member):
        """``async with host.as_user(...)`` needs an async context manager, not a coroutine."""

        async def coroutine(self, *args, **kwargs):
            return None

        coroutine_member = type("CoroutineMember", (UnixHost,), {member: coroutine})
        with pytest.raises(
            AssertionError,
            match=rf"Host\.{member}: must return an async context manager",
        ):
            assert_host_conforms(coroutine_member)

    def test_an_undecorated_async_generator_is_refused(self):
        """The commonest slip: the generator without its ``@asynccontextmanager``."""

        class BareGenerator(UnixHost):
            async def as_user(self, user="root", password=None):
                yield None

        with pytest.raises(
            AssertionError, match=r"Host\.as_user: must return an async context manager"
        ):
            assert_host_conforms(BareGenerator)

    def test_an_as_user_missing_a_protocol_keyword_is_refused(self):
        class NoPassword(UnixHost):
            @contextlib.asynccontextmanager
            async def as_user(self, user="root"):
                yield self

        with pytest.raises(
            AssertionError, match=r"Host\.as_user: does not accept password by keyword"
        ):
            assert_host_conforms(NoPassword)

    def test_a_switch_user_missing_a_protocol_keyword_is_refused(self):
        class NoSwitchPassword(UnixHost):
            async def switch_user(self, user=""):
                return None

        with pytest.raises(
            AssertionError, match=r"Host\.switch_user: does not accept password by keyword"
        ):
            assert_host_conforms(NoSwitchPassword)

    def test_a_current_user_that_is_not_a_property_is_refused(self):
        class CallableUser(UnixHost):
            def current_user(self):
                return "root"

        with pytest.raises(AssertionError, match=r"Host\.current_user: must be a property"):
            assert_host_conforms(CallableUser)

    def test_a_hand_written_async_context_manager_is_accepted(self):
        """The positive control: any object with ``__aenter__``/``__aexit__`` will do.

        The rule refuses the two shapes ``async with`` can never enter (a
        coroutine function, a bare async generator function); it must not
        demand ``@asynccontextmanager`` in particular.
        """

        class _Scope:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

        class HandWritten(UnixHost):
            def as_user(self, user="root", password=None):
                return _Scope()

        assert_host_conforms(HandWritten)

    def test_attach_and_app_shell_are_gone(self):
        """An application shell is entered through its constructor only.

        No ``attach`` on the shell classes, no ``app_shell`` on the base host
        or in the protocol; the conformance check passes a host without one
        and ignores a leftover override.
        """
        from otto.examples.app_shell import PyRepl
        from otto.host.app_shell import AppShell
        from otto.host.host import BaseHost, Host

        assert not hasattr(AppShell, "attach")
        assert not hasattr(PyRepl, "attach")
        assert not hasattr(BaseHost, "app_shell")
        assert "app_shell" not in vars(Host)

        class Leftover(UnixHost):
            @contextlib.asynccontextmanager
            async def app_shell(self, shell_cls):
                yield None

        assert_host_conforms(UnixHost)
        assert_host_conforms(Leftover)

    def test_the_expected_keywords_come_from_the_protocol_itself(self):
        """Pin the derivation, not the list: a protocol parameter added later is asked for."""
        from otto.host.host import Host
        from otto.testing.conformance_host import _keyword_names

        assert _keyword_names(Host.put) == list(inspect.signature(Host.put).parameters)[1:]


class TestTheBehaviouralRule:
    def test_a_verb_declared_refused_that_honours_the_call_is_refused(self, monkeypatch):
        """Flip ``local``'s ``put_user`` promise; the class keeps refusing, so it drifts."""
        monkeypatch.setattr(
            LocalHost, "capabilities", replace(LocalHost.capabilities, put_user=UserSupport.chown)
        )
        with pytest.raises(AssertionError, match=r"Host\.put: declared put_user='chown'"):
            assert_host_conforms(LocalHost, instance=LocalHost())

    def test_a_verb_declared_refused_that_declines_instead_is_refused(self, monkeypatch):
        """A refusal that sits BELOW the dry-run arm is the failure this rule exists for.

        Under ``--dry-run`` such a verb reports a decline for a call the family
        could never honour, which reads to a user as "it would have worked".
        """
        monkeypatch.setattr(ZephyrHost, "_refuse_option", lambda self, option: None)
        with pytest.raises(
            AssertionError,
            match=r"Host\.exec: declared exec_user='refused'.*above the dry-run arm",
        ):
            assert_host_conforms(ZephyrHost, instance=_embedded())

    def test_the_probe_reports_an_unexpected_exception_rather_than_swallowing_it(self, monkeypatch):
        def boom(self, option):
            raise RuntimeError("probe blew up")

        monkeypatch.setattr(ZephyrHost, "_refuse_option", boom)
        with pytest.raises(AssertionError, match=r"RuntimeError: probe blew up"):
            assert_host_conforms(ZephyrHost, instance=_embedded())

    def test_a_keyboard_interrupt_during_a_probe_propagates_rather_than_being_reported(
        self, monkeypatch
    ):
        """A probe's outcome is the measurement, but Ctrl-C is the caller asking

        the process to stop -- it must reach the caller as a KeyboardInterrupt,
        not be folded into an AssertionError violation string as if the class
        under test had done something wrong.
        """

        def stopped(self, option):
            raise KeyboardInterrupt

        monkeypatch.setattr(ZephyrHost, "_refuse_option", stopped)
        with pytest.raises(KeyboardInterrupt):
            assert_host_conforms(ZephyrHost, instance=_embedded())

    def test_an_honourable_verb_raising_something_else_is_reported_too(self):
        """The other arm of the same rule: a probe blowing up is a finding, not noise."""

        class PutBlowsUp(LocalHost):
            capabilities = replace(LocalHost.capabilities, put_user=UserSupport.chown)

            async def put(self, src_files, dest_dir, mode=None, user=None, show_progress=True):
                raise ValueError("probe blew up")

        with pytest.raises(
            AssertionError,
            match=r"but a dry-run put\(user=\.\.\.\) raised ValueError: probe blew up",
        ):
            assert_host_conforms(PutBlowsUp, instance=PutBlowsUp())

    def test_without_an_instance_only_the_structural_rules_run(self, monkeypatch):
        """The same drifted declaration passes when nothing is there to probe."""
        monkeypatch.setattr(ZephyrHost, "_refuse_option", lambda self, option: None)
        assert_host_conforms(ZephyrHost)


class TestTheOptionRule:
    """``sudo=`` and ``expects=`` on ``run`` and ``exec``, against their declaration."""

    def test_a_declared_refusal_that_is_not_raised_is_reported(self, monkeypatch):
        """Drop the refusal; ``sudo`` then reaches the base ``_elevate``, which is
        not the named error, so the probe reports both verbs."""
        monkeypatch.setattr(ZephyrHost, "_refuse_option", lambda self, option: None)
        with pytest.raises(AssertionError) as raised:
            assert_host_conforms(ZephyrHost, instance=_embedded())
        for verb in ("run", "exec"):
            assert f"Host.{verb}: declared sudo refused" in str(raised.value)

    def test_a_refusal_after_a_command_was_sent_is_reported(self):
        """The live probe replaces the two send seams; a refusal behind them is a send."""

        class Late(ZephyrHost):
            """Sends a sudo command first, then refuses it as declared."""

            async def _exec_in_turn(self, cmd, **kwargs):
                if kwargs["sudo"] and not is_dry_run():
                    await self._exec_one(cmd, timeout=1.0)
                return await super()._exec_in_turn(cmd, **kwargs)

            async def _run_in_turn(self, cmds, **kwargs):
                if kwargs["sudo"] and not is_dry_run():
                    await self._run_one(cmds, timeout=1.0)
                return await super()._run_in_turn(cmds, **kwargs)

        with pytest.raises(AssertionError, match=r"got AssertionError: sent \['true'\]"):
            assert_host_conforms(Late, instance=_embedded(Late))

    def test_a_declared_honour_that_is_refused_is_reported(self):
        """``expects`` is declared honoured; a family refusing it anyway drifts."""

        class RefusesExpects(ZephyrHost):
            def _refuse_option(self, option):
                if option == "expects":
                    raise NotImplementedError("no prompts here")
                super()._refuse_option(option)

        with pytest.raises(
            AssertionError, match=r"declared expects honoured, but a dry-run run\(expects=\.\.\.\)"
        ):
            assert_host_conforms(RefusesExpects, instance=_embedded(RefusesExpects))

    def test_a_declared_honour_that_raises_anything_is_reported(self):
        """Honoured means a dry run completes: any exception, not only a refusal, drifts."""

        class BreaksOnExpects(ZephyrHost):
            def _refuse_option(self, option):
                if option == "expects":
                    raise RuntimeError("prompts break this host")
                super()._refuse_option(option)

        with pytest.raises(
            AssertionError,
            match=r"declared expects honoured, but a dry-run run\(expects=\.\.\.\) "
            r"did not complete: RuntimeError: prompts break this host",
        ):
            assert_host_conforms(BreaksOnExpects, instance=_embedded(BreaksOnExpects))


class TestTheSessionIdentityRule:
    """The same declaration-against-behaviour rule, over ``session_identity``.

    ``as_user``/``switch_user`` are the two verbs that change the persistent
    session's identity, so the column that says where that identity comes from
    is the one they answer to (spec 2026-09-09 host-field-single-home §3.8).
    """

    def test_a_family_declaring_none_must_refuse_both_identity_verbs(self):
        """``embedded`` promises nothing switches identity; the probe holds it to that."""
        assert ZephyrHost.capabilities.session_identity.value == "none"
        assert_host_conforms(ZephyrHost, instance=_embedded())

    def test_a_none_family_whose_as_user_works_is_reported(self):
        """Mutate-and-observe-red: a ``none`` family whose ``as_user`` does NOT refuse."""

        @contextlib.asynccontextmanager
        async def permissive(self, user="root", password=None):
            yield self

        class Lying(ZephyrHost):
            pass

        Lying.as_user = permissive  # type: ignore[method-assign]
        with pytest.raises(
            AssertionError, match=r"Host\.as_user: declared session_identity='none'"
        ):
            assert_host_conforms(Lying, instance=_embedded(Lying))

    def test_a_none_family_whose_switch_user_works_is_reported(self):
        """The other identity verb, so neither arm of the loop rests on the other."""

        class AlsoLying(ZephyrHost):
            async def switch_user(self, user="", password=None):
                return None

        with pytest.raises(
            AssertionError, match=r"Host\.switch_user: declared session_identity='none'"
        ):
            assert_host_conforms(AlsoLying, instance=_embedded(AlsoLying))

    def test_a_family_declaring_as_user_scoped_must_not_refuse(self):
        """The other arm: ``local`` declines the dry run rather than refusing outright."""
        assert LocalHost.capabilities.session_identity.value == "as_user scoped"
        assert_host_conforms(LocalHost, instance=LocalHost())

    def test_a_scoped_family_that_refuses_is_reported(self):
        """Mutate-and-observe-red for the scoped arm."""

        class Refusing(LocalHost):
            async def switch_user(self, user="", password=None):
                raise NotImplementedError("nope")

        with pytest.raises(
            AssertionError,
            match=r"Host\.switch_user: declared session_identity='as_user scoped'",
        ):
            assert_host_conforms(Refusing, instance=Refusing())

    def test_a_scoped_family_whose_identity_verbs_are_the_wrong_shape_is_reported(self):
        """The scoped arm has positive content: only completion or the decline passes.

        Neither method refuses here, so the ``NotImplementedError`` arm above
        would let both through; what is wrong is the SHAPE -- an ``as_user``
        that is not a context manager, a ``switch_user`` that is not awaitable.
        A family declaring it can change identity is the one family for which
        these verbs are meant to work, so this is where shape matters most.
        """

        class BrokenScoped(LocalHost):
            def as_user(self, user="root", password=None):
                return object()  # not a context manager

            def switch_user(self, user="", password=None):
                return None  # not awaitable

        with pytest.raises(AssertionError) as caught:
            assert_host_conforms(BrokenScoped, instance=BrokenScoped())
        reported = str(caught.value)
        assert "Host.as_user: declared session_identity='as_user scoped'" in reported
        # The EXCEPTION CLASS is the interpreter's business and it changed:
        # ``async with object()`` raises ``AttributeError: __aenter__`` up to
        # 3.10 and ``TypeError: 'object' object does not support the
        # asynchronous context manager protocol (missed __aexit__ method)``
        # from 3.11 on. What this test owns is that the shape failure is
        # REPORTED and names the missing protocol, not which class carried it.
        assert "__aenter__" in reported or "asynchronous context manager" in reported, reported
        assert "Host.switch_user: declared session_identity='as_user scoped'" in reported
        assert "TypeError" in reported, reported

    def test_a_scoped_family_that_declines_the_dry_run_is_accepted(self):
        """The control for the test above: the decline is the expected outcome.

        Without it, an arm that accepted nothing at all would look just as green.
        """
        raised = _probe_identity(LocalHost(), "as_user")
        assert isinstance(raised, CommandNotRunError), raised

    def test_bound_at_open_is_not_probed_at_all(self):
        """The container exemption (spec §3.8), proven by a container that refuses.

        ``bound at open`` speaks about ``run``'s channel, not about ``as_user``;
        a container refusing both identity verbs is its own business, so the
        probe must not report it.
        """

        class RefusingContainer(DockerContainerHost):
            async def switch_user(self, user="", password=None):
                raise NotImplementedError("nope")

        assert DockerContainerHost.capabilities.session_identity.value == "bound at open"
        assert_host_conforms(
            RefusingContainer,
            instance=RefusingContainer(
                parent=_mock_parent(),
                container_id="conformanceabc",
                project="conformance",
                service="api",
                compose_project="otto-conformance",
            ),
        )


class TestTheDeclarationIsPerClassNotPerInstance:
    """`HostCapabilities` has one row per family and no term dimension.

    A class whose answer depended on the instance's own configuration would
    conform on one instance and report a violation on another, both
    truthfully -- `unix` used to be exactly such a class: `exec_user` held
    over `term="ssh"` while a `term="telnet"` host refused. Task 4 (spec
    2026-09-21 §4.2) closed that gap by declaring `exec_user=switch`, which
    both terms honour, so both instances below now conform; this class keeps
    a regression pin on that rather than leaving the possibility untested.
    """

    def test_a_telnet_unix_host_conforms_same_as_ssh(self):
        """`unix` declares `exec_user=switch`, which both `term="ssh"` and
        `term="telnet"` honour -- telnet on a pooled shell switched to the
        named user, ssh on its own connection or the same pooled switch."""
        assert_host_conforms(UnixHost, instance=_unix(term="telnet"))

    def test_the_ssh_instance_the_row_speaks_for_still_conforms(self):
        """The control: without it the test above would pass on a broken asserter."""
        assert_host_conforms(UnixHost, instance=_unix())


class TestCalledFromTheWrongKindOfTest:
    @pytest.mark.asyncio
    async def test_an_async_test_is_told_what_is_actually_wrong(self):
        """`asyncio.run` cannot nest; the caller's class must not be blamed for it.

        Without the up-front check the four probes each catch the same
        "cannot be called from a running event loop" and report it as four
        violations of a class that is perfectly fine.
        """
        with pytest.raises(RuntimeError, match="must be called from a SYNCHRONOUS test"):
            assert_host_conforms(LocalHost, instance=LocalHost())

    @pytest.mark.asyncio
    async def test_the_structural_rules_still_run_from_an_async_test(self):
        """Only the probes need a loop of their own, so `instance=None` is fine."""
        assert_host_conforms(LocalHost)


@dataclass(slots=True, kw_only=True)
class _AddsAField(RemoteHost):
    """A ``RemoteHost`` subclass with a field of its own and no registered ancestor."""

    capabilities = UnixHost.capabilities
    widget: str = "sprocket"


class _AddsAFieldSpec(HostSpec):
    """The boundary spec that declares ``_AddsAField``'s fields: RemoteHost's menus plus its own."""

    valid_terms: Annotated[list[str], Resolve(fn=_menu("valid_terms"))] = Field(
        default_factory=lambda: ["ssh"]
    )
    valid_transfers: Annotated[list[str], Resolve(fn=_menu("valid_transfers"))] = Field(
        default_factory=lambda: ["scp"]
    )
    term: Annotated[str | None, Resolve(fn=_selection("term"))] = None
    transfer: Annotated[str | None, Resolve(fn=_selection("transfer"))] = None
    widget: str = "sprocket"


def _registry_snapshot() -> "list[object]":
    """Everything ``register_host_class`` writes, read through the registries' own API."""
    return [
        HOST_CLASSES.items(),
        [(name, HOST_CLASSES.origin(name=name)) for name in HOST_CLASSES.names()],
        registered_host_specs(),
        OS_PROFILES.items(),
        [(name, OS_PROFILES.origin(name=name)) for name in OS_PROFILES.names()],
    ]


class TestHostRegistrability:
    """``assert_host_registrable`` asks what ``register_host_class`` asks, and registers nothing.

    Conformance and registrability differ on purpose: ``LocalHost`` conforms
    to the ``Host`` contract, but only a ``RemoteHost`` with a resolvable
    ``HostSpec`` can be selected from lab data.
    """

    def test_a_remote_host_subclass_with_an_inherited_spec_is_registrable(self):
        class MyUnix(UnixHost):
            pass

        assert_host_registrable(MyUnix)

    def test_an_added_field_with_its_own_spec_is_registrable(self):
        assert_host_registrable(_AddsAField, spec=_AddsAFieldSpec)

    def test_a_conforming_local_host_is_not_registrable(self):
        """The two checks part ways exactly here."""
        assert_host_conforms(LocalHost)
        with pytest.raises(AssertionError, match=r"cls must be a RemoteHost subclass"):
            assert_host_registrable(LocalHost)

    def test_an_added_field_without_a_resolvable_spec_is_refused(self):
        with pytest.raises(AssertionError, match=r"no spec given .* Pass spec="):
            assert_host_registrable(_AddsAField)

    def test_a_spec_that_is_not_a_host_spec_is_refused(self):
        with pytest.raises(AssertionError, match=r"spec must be a HostSpec subclass"):
            assert_host_registrable(_AddsAField, spec=dict)  # type: ignore[arg-type]

    def test_a_class_declaring_no_capabilities_is_refused(self):
        class Undeclared(UnixHost):
            capabilities = "everything"

        with pytest.raises(AssertionError, match=r"cls\.capabilities is missing"):
            assert_host_registrable(Undeclared)

    def test_every_refusal_is_reported_at_once(self):
        """Not a RemoteHost AND no spec: both, in one AssertionError, like its siblings."""
        with pytest.raises(AssertionError) as caught:
            assert_host_registrable(LocalHost)
        assert "cls must be a RemoteHost subclass" in str(caught.value)
        assert "Pass spec=" in str(caught.value)

    def test_the_check_registers_nothing(self):
        before = _registry_snapshot()
        assert_host_registrable(_AddsAField, spec=_AddsAFieldSpec)
        with pytest.raises(AssertionError):
            assert_host_registrable(_AddsAField)
        assert _registry_snapshot() == before
        assert _AddsAField not in dict(HOST_CLASSES.items()).values()
        assert _AddsAFieldSpec not in registered_host_specs().values()


class TestEveryRegisteredTransferBackendConforms:
    @pytest.mark.parametrize("name", sorted(TRANSFER_BACKENDS.names()))
    def test_backend_conforms(self, name):
        assert_transfer_backend_conforms(TRANSFER_BACKENDS.get(name).cls)


class _Conforming(BaseFileTransfer):
    """The positive control every deficient subclass below varies one thing from."""

    host_families = frozenset({"unix"})
    progress_granularity = ProgressGranularity(put=4096, get=4096)

    @classmethod
    def create(cls, ctx):
        return cls("probe")

    async def run_put(self, src_files, dest_dir, progress_factory, *, concurrent=True):
        return {}

    async def run_get(self, src_files, dest_dir, progress_factory, *, concurrent=True):
        return {}


class TestTheTransferBackendRules:
    def test_the_positive_control_conforms(self):
        """Without it, a rule that refuses everything would pass every test below."""
        assert_transfer_backend_conforms(_Conforming)

    def test_a_backend_applicable_to_no_family_is_refused(self):
        class NoFamilies(_Conforming):
            host_families = frozenset()

        with pytest.raises(AssertionError, match="host_families must be a non-empty"):
            assert_transfer_backend_conforms(NoFamilies)

    def test_a_backend_promising_the_progress_bar_nothing_is_refused(self):
        class NoPromise(_Conforming):
            progress_granularity = 4096

        with pytest.raises(AssertionError, match="progress_granularity must be a"):
            assert_transfer_backend_conforms(NoPromise)

    def test_a_backend_missing_a_keyword_the_base_class_passes_is_refused(self):
        class NoProgressFactory(_Conforming):
            async def run_put(self, src_files, dest_dir, *, concurrent=True):
                return {}

        with pytest.raises(
            AssertionError,
            match=r"BaseFileTransfer\.run_put: does not accept progress_factory by keyword",
        ):
            assert_transfer_backend_conforms(NoProgressFactory)

    def test_a_backend_missing_a_keyword_the_host_passes_is_refused(self):
        class NoMode(_Conforming):
            async def put_files(self, *, src_files, dest_dir, show_progress=True, concurrent=True):
                return None

        with pytest.raises(
            AssertionError,
            match=r"BaseFileTransfer\.put_files: does not accept mode by keyword",
        ):
            assert_transfer_backend_conforms(NoMode)

    def test_a_backend_that_never_overrode_create_is_refused(self):
        class InheritedCreate(_Conforming):
            create = BaseFileTransfer.create

        with pytest.raises(AssertionError, match="create: must be overridden"):
            assert_transfer_backend_conforms(InheritedCreate)

    def test_a_backend_leaving_a_method_abstract_is_refused(self):
        class StillAbstract(_Conforming):
            @abstractmethod
            async def run_get(self, src_files, dest_dir, progress_factory, *, concurrent=True):
                """Reopened, so the class cannot be instantiated."""

        with pytest.raises(AssertionError, match=r"leaves run_get abstract"):
            assert_transfer_backend_conforms(StillAbstract)

    def test_an_authenticates_that_is_not_a_bool_is_refused(self):
        class Truthy(_Conforming):
            authenticates = "yes"  # type: ignore[assignment]

        with pytest.raises(AssertionError, match="authenticates must be a bool"):
            assert_transfer_backend_conforms(Truthy)

    def test_a_backend_that_logs_in_itself_conforms(self):
        """``True`` is a declaration like ``False``; only a non-bool is refused."""

        class LogsIn(_Conforming):
            authenticates = True

        assert_transfer_backend_conforms(LogsIn)

    def test_supports_mode_without_an_apply_mode_is_refused(self):
        """The base's ``apply_mode`` raises, so the promise could never be kept."""

        class PromisesModes(_Conforming):
            supports_mode = True

        with pytest.raises(
            AssertionError,
            match=r"supports_mode is True, so apply_mode must be overridden",
        ):
            assert_transfer_backend_conforms(PromisesModes)

    def test_supports_mode_with_an_apply_mode_conforms(self):
        class AppliesModes(_Conforming):
            supports_mode = True

            async def apply_mode(self, dest_paths, mode):
                return Result(status=Status.Success)

        assert_transfer_backend_conforms(AppliesModes)

    def test_supports_mode_with_a_synchronous_apply_mode_is_refused(self):
        class SyncApply(_Conforming):
            supports_mode = True

            def apply_mode(self, dest_paths, mode):
                return Result(status=Status.Success)

        with pytest.raises(
            AssertionError, match=r"BaseFileTransfer\.apply_mode: must be an async def"
        ):
            assert_transfer_backend_conforms(SyncApply)

    def test_an_apply_mode_without_supports_mode_is_not_refused(self):
        """One direction only: an unused override promises nothing and breaks nothing."""

        class UnusedApply(_Conforming):
            async def apply_mode(self, dest_paths, mode):
                return Result(status=Status.Success)

        assert not UnusedApply.supports_mode
        assert_transfer_backend_conforms(UnusedApply)

    def test_a_backend_that_swallows_every_keyword_is_accepted(self):
        """``**kwargs`` genuinely accepts what production passes; the rule must not cry wolf."""

        class Kwargs(_Conforming):
            async def run_put(self, *args, **kwargs):
                return {}

        assert_transfer_backend_conforms(Kwargs)


_PROBED_UNDER: "list[bool]" = []
"""What ``is_dry_run()`` answered inside the probe, recorded by the host below."""


class _RecordsItsProbe(LocalHost):
    """Declares ``put`` honourable and records the mode its probe ran under.

    Every other verb keeps ``local``'s refusal, so exactly one entry lands.
    """

    capabilities = replace(LocalHost.capabilities, put_user=UserSupport.chown)

    async def put(
        self,
        src_files,
        dest_dir,
        mode=None,
        user=None,
        show_progress=True,
        recursive=False,
        concurrent=True,
        expand=True,
    ):
        _PROBED_UNDER.append(is_dry_run())


def test_the_probe_runs_under_a_dry_run_and_leaves_the_context_as_it_found_it():
    """Nothing may reach a real target, and the caller's own context must survive."""
    _PROBED_UNDER.clear()
    before = try_get_context()
    assert_host_conforms(_RecordsItsProbe, instance=_RecordsItsProbe())
    assert _PROBED_UNDER == [True]
    assert try_get_context() is before


class TestTheOpenSessionUserRule:
    """``open_session``'s ``user`` is asked only of a host that chooses the user at open.

    A project's override written before the keyword existed keeps conforming
    on any other host; a ``bound_at_open`` host must take it, because an
    application shell opens its session with ``open_session(name, user=...)``.
    """

    def test_an_override_without_user_conforms_on_a_host_that_switches(self):
        class Older(LocalHost):
            async def open_session(self, name, *, terminal=None):
                return None

        assert Older.capabilities.session_identity is not SessionIdentity.bound_at_open
        assert_host_conforms(Older)

    def test_a_bound_at_open_host_whose_override_lacks_user_is_reported(self):
        class Bound(LocalHost):
            capabilities = replace(
                LocalHost.capabilities, session_identity=SessionIdentity.bound_at_open
            )

            async def open_session(self, name, *, terminal=None):
                return None

        with pytest.raises(
            AssertionError,
            match=r"Host\.open_session: does not accept user by keyword; a host whose "
            r"session_identity is bound_at_open must",
        ):
            assert_host_conforms(Bound)

    def test_a_bound_at_open_host_whose_override_takes_user_conforms(self):
        class Bound(LocalHost):
            capabilities = replace(
                LocalHost.capabilities, session_identity=SessionIdentity.bound_at_open
            )

            async def open_session(self, name, *, user=None, terminal=None):
                return None

        assert_host_conforms(Bound)

    def test_an_override_missing_another_keyword_is_still_reported(self):
        class NoTerminal(LocalHost):
            async def open_session(self, name):
                return None

        with pytest.raises(
            AssertionError, match=r"Host\.open_session: does not accept terminal by keyword"
        ):
            assert_host_conforms(NoTerminal)
