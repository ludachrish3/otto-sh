"""Conformance suites for otto's two host-side extension points.

Three of :mod:`otto.testing`'s seven helpers live here rather than beside the
other four in :mod:`otto.testing.conformance`, because a host class and a
transfer backend are the only two interfaces whose contract is a CALL SHAPE
plus a DECLARATION — :func:`assert_host_conforms` is the one surface in otto
that reads :class:`~otto.host.capability_grid.HostCapabilities` back against
the behaviour it promises. Everything they need (the ``Host`` protocol, the
capability grid, the dry-run context, the host-class registry) is host
machinery the other four never import. The third,
:func:`assert_host_registrable`, asks what
:func:`~otto.host.os_profile.register_host_class` asks beyond conformance.

All three collect every violation on one
:class:`~otto.suite.expect.ExpectCollector` and raise a single
``AssertionError``, exactly as the other four do.
"""

import asyncio
import dataclasses
import inspect
from collections.abc import Callable, Coroutine, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..host.capability_grid import HostCapabilities, RunOption, SessionIdentity, UserSupport
from ..host.construction import check_coverage
from ..host.errors import UnsupportedOptionError
from ..host.host import OPENS_AWAITABLE_CONTEXT, BaseHost, Host
from ..host.os_profile import _resolve_host_spec, _validate_host_class
from ..host.transfer.base import BaseFileTransfer, ProgressGranularity
from ..labs.loader import Lab
from ..result import CommandNotRunError
from ..suite.expect import ExpectCollector

if TYPE_CHECKING:
    from ..host.specs import HostSpec

_PROBE_USER = "__otto_conformance_probe_user__"
"""The ``user=`` every behavioural probe passes.

Non-empty and whitespace-free, so ``otto.host.host._validate_user`` accepts it
and the probe reaches the family's own answer rather than dying on the
argument. Obviously not a real login, so a family that somehow got as far as
using it fails loudly instead of touching an account.
"""

_PROBE_COMMAND = "true"
"""The command every ``run``/``exec`` probe carries. A dry run issues none."""

_PROBE_SRC = Path("__otto_conformance_probe_file__")
_PROBE_DEST = Path("__otto_conformance_probe_dir__")
"""Transfer probe paths. Neither is opened: a dry run computes destinations and
moves no bytes, and every ``refused`` family answers before even that."""

_USER_VERBS = {
    "run": "run_user",
    "exec": "exec_user",
    "put": "put_user",
    "get": "get_user",
}
"""The four verbs that take ``user=``, mapped to the field declaring how they
answer it. Anything absent from :class:`~otto.host.capability_grid.HostCapabilities`
has no promise to probe."""

_HOST_VERBS = ("run", "exec", "put", "get", "open_session", "login")
"""The verbs whose call shape production depends on, checked structurally."""

_CONTEXT_MEMBERS = ("as_user",)
"""The members production enters with ``async with``, so each must RETURN
an async context manager rather than be a coroutine function itself."""


@contextmanager
def _dry_run(*, dry_run: bool = True) -> "Generator[None, None, None]":
    """Install a dry-run :class:`~otto.context.OttoContext` for the block.

    ``dry_run=False`` installs the same context with a live policy, for the
    probes of a call that must be refused before anything is sent.

    A fresh context rather than a copy of whatever is active: the probe wants
    a dry-run policy and nothing else from the caller's environment, and the
    binding restores the previous context (including none) on the way out.
    The composition root is imported first: it installs the initiator the
    context composes its projects through, should a probe read them.
    """
    from .. import bootstrap

    del bootstrap
    from ..invocation import RunPolicy
    from ..run_context import OttoContext, reset_context, set_context

    token = set_context(
        OttoContext(lab=Lab(name="otto-conformance"), policy=RunPolicy(dry_run=dry_run))
    )
    try:
        yield
    finally:
        reset_context(token)


def _keyword_names(func: object) -> list[str]:
    """Parameter names *func* accepts by keyword, ``self`` excluded.

    ``**kwargs`` is reported as the literal ``"**"`` so a caller can tell "this
    signature swallows anything" from "this signature names nothing".

    *func* is typed ``object`` because both call sites read it off a CLASS
    (``getattr(Host, verb)``, ``getattr(BaseFileTransfer, meth)``) rather than
    an instance, where nothing statically guarantees the attribute is
    callable. The ``callable()`` check below narrows it for
    :func:`inspect.signature` and gives a caller a clearer error than the
    ``TypeError`` ``inspect.signature`` would raise on a non-callable.
    """
    if not callable(func):
        raise TypeError(f"_keyword_names: {func!r} is not callable")
    names = []
    for name, param in inspect.signature(func).parameters.items():
        if name == "self":
            continue
        if param.kind is inspect.Parameter.VAR_KEYWORD:
            names.append("**")
        elif param.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        ):
            names.append(name)
    return names


_OPTIONAL_KEYWORDS: "dict[str, frozenset[str]]" = {
    "Host.get": frozenset({"expand"}),
    "Host.put": frozenset({"expand"}),
}
"""Keywords a family may leave out, per verb: production never passes them unasked.

``expand`` (:ref:`remote-path-expansion`) is the caller's choice; otto's own
transfers mark their paths with a context instead
(``otto.host.remote_path.literally``), so a family written before the
keyword, which never expands, is called exactly as it always was."""


def _check_signature(
    c: ExpectCollector,
    label: str,
    expected_on: object,
    actual_on: object,
    *,
    optional: "frozenset[str]" = frozenset(),
) -> None:
    """Expect every keyword *expected_on* names to be one *actual_on* accepts.

    The expected set is READ OFF the reference implementation rather than
    retyped here, so this rule cannot drift from the interface it guards: add a
    parameter to the protocol and every conforming class is asked for it on the
    next run. A name in *optional* may be left out: a keyword production
    passes only to some hosts (``open_session``'s ``user``, a transfer verb's
    ``_OPTIONAL_KEYWORDS``).
    """
    try:
        expected = _keyword_names(expected_on)
        actual = _keyword_names(actual_on)
    except (TypeError, ValueError) as e:
        c.expect(False, msg=f"{label}: signature is unreadable ({type(e).__name__}: {e})")
        return
    if "**" in actual:
        return
    missing = [name for name in expected if name not in actual and name not in optional]
    c.expect(
        not missing,
        msg=f"{label}: does not accept {', '.join(missing)} by keyword; "
        f"production passes {', '.join(expected)}",
    )


def _expect_open_session_user(
    c: ExpectCollector, capabilities: "HostCapabilities | None", actual: object
) -> None:
    """Check ``open_session``'s keywords; ``user`` only where the host chooses it at open.

    ``user`` came to the protocol after hosts of their own had overridden
    ``open_session``, and production passes it only to a host whose
    :attr:`~otto.host.capability_grid.HostCapabilities.session_identity` is
    ``bound_at_open`` (an application shell opens its session as its user
    there). So an override without it conforms on any other host, and one on
    such a host must take it.
    """
    _check_signature(
        c, "Host.open_session", Host.open_session, actual, optional=frozenset({"user"})
    )
    if capabilities is None or capabilities.session_identity is not SessionIdentity.bound_at_open:
        return
    try:
        names = _keyword_names(actual)
    except (TypeError, ValueError):
        return  # reported as unreadable by the check above
    c.expect(
        "user" in names or "**" in names,
        msg="Host.open_session: does not accept user by keyword; a host whose "
        "session_identity is bound_at_open must, because production opens its "
        "sessions as a user with open_session(name, user=...)",
    )


def _await_probe(
    coro_fn: "Callable[[], Coroutine[Any, Any, object]]", *, dry_run: bool = True
) -> "Exception | None":
    """Run one probe under dry-run (or live) and return what it raised, or ``None``.

    ``asyncio.run`` needs a thread with no running loop, which is why both
    helpers are documented as synchronous-test helpers. Catches
    ``Exception``, not ``BaseException`` -- a probe's outcome is the
    measurement, but ``KeyboardInterrupt``/``SystemExit`` are the caller
    asking the process to stop, not something a conforming class can be
    blamed for; folding them into a violation string would swallow the
    interrupt instead of propagating it.
    """

    async def _run() -> None:
        await coro_fn()

    try:
        with _dry_run(dry_run=dry_run):
            asyncio.run(_run())
    except Exception as e:  # noqa: BLE001 — the probe's outcome IS the measurement
        return e
    return None


def _refuse_inside_a_running_loop() -> None:
    """Raise before any probe when this thread already has a running event loop.

    ``asyncio.run`` refuses to nest, and the resulting ``RuntimeError`` would
    otherwise be caught per verb by :func:`_await_probe` and reported four times
    over as a violation of the caller's class — blaming their host for the way
    their test is declared. Named here instead, once, as what it is.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    raise RuntimeError(
        "assert_host_conforms(instance=...) must be called from a SYNCHRONOUS "
        "test: its probes drive their own event loop, and this thread already "
        "has one running (an `async def` test, e.g. under "
        "`@pytest.mark.asyncio`). Call it from a plain `def test_...`; nothing "
        "about it needs to await."
    )


def _probe(instance: object, verb: str) -> "Exception | None":
    """Call *verb* on *instance* with ``user=`` set, under a dry run."""
    call = getattr(instance, verb)
    if verb in ("run", "exec"):
        return _await_probe(lambda: call(_PROBE_COMMAND, user=_PROBE_USER))
    return _await_probe(lambda: call([_PROBE_SRC], _PROBE_DEST, user=_PROBE_USER))


def _probe_identity(instance: object, verb: str) -> "Exception | None":
    """Call the identity *verb* (``as_user`` / ``switch_user``) under a dry run.

    ``user=`` goes by KEYWORD, as it does in :func:`_probe`, so these two
    members are held to the protocol's parameter NAMES like every other verb;
    a family that renamed the parameter fails here rather than probing green.

    What comes back is the family's ANSWER, not its call shape: a plain method
    raising synchronously and an ``@asynccontextmanager`` refusing on
    ``__aenter__`` are indistinguishable from here, because ``async with`` runs
    the call expression too. The shape is pinned on ``BaseHost`` itself, in
    ``tests/unit/host/test_host_protocol_widening.py``.
    """
    call = getattr(instance, verb)
    if verb == "as_user":

        async def enter() -> None:
            async with call(user=_PROBE_USER):
                pass

        return _await_probe(enter)
    return _await_probe(lambda: call(user=_PROBE_USER))


_OPTION_PROBES: "dict[RunOption, dict[str, object]]" = {
    "sudo": {"sudo": True},
    "expects": {"expects": [("__otto_conformance_probe_prompt__", "\\n")]},
}
"""The keyword each declared option is probed with, on ``run`` and ``exec``."""

_UNTYPED_SEAMS = ("_run_one", "_exec_one")
"""The two :class:`~otto.host.host.BaseHost` methods every ``run`` and ``exec``
sends a command through. A live probe of a refused option replaces them on the
instance, so a refusal that came after a command was sent is reported."""


def _probe_option(
    instance: object, verb: str, kwargs: "dict[str, object]", *, live: bool
) -> "Exception | None":
    """Call *verb* with *kwargs*, live or under a dry run; report a command it sent."""
    call = getattr(instance, verb)
    if not live:
        return _await_probe(lambda: call(_PROBE_COMMAND, **kwargs))
    sent: "list[str]" = []

    async def _sent(cmd: str, *_a: object, **_k: object) -> None:
        sent.append(cmd)
        raise AssertionError(f"{verb}: sent {cmd!r} before refusing")

    overridden = [name for name in _UNTYPED_SEAMS if name in vars(instance)]
    saved = {name: vars(instance)[name] for name in overridden}
    for name in _UNTYPED_SEAMS:
        setattr(instance, name, _sent)
    try:
        raised = _await_probe(lambda: call(_PROBE_COMMAND, **kwargs), dry_run=False)
    finally:
        for name in _UNTYPED_SEAMS:
            if name in saved:
                setattr(instance, name, saved[name])
            else:
                delattr(instance, name)
    if sent:
        return AssertionError(f"sent {sent!r} before refusing")
    return raised


def _expect_options_hold(
    c: ExpectCollector, capabilities: HostCapabilities, instance: object
) -> None:
    """Probe ``sudo`` and ``expects`` on ``run`` and ``exec`` against their declaration.

    A refused option must raise :exc:`~otto.host.errors.UnsupportedOptionError`
    live and under a dry run, with no command sent; a dry run of an honoured
    one must complete, raising nothing (it is never called live: honouring it
    would reach the target).
    """
    for option, kwargs in _OPTION_PROBES.items():
        for verb in ("run", "exec"):
            if capabilities.option_limitation(option=option) is None:
                raised = _probe_option(instance, verb, kwargs, live=False)
                c.expect(
                    raised is None,
                    msg=f"Host.{verb}: declared {option} honoured, but a dry-run "
                    f"{verb}({option}=...) did not complete: {_outcome(raised)}",
                )
                continue
            for live in (True, False):
                raised = _probe_option(instance, verb, kwargs, live=live)
                mode = "live" if live else "under a dry run"
                c.expect(
                    isinstance(raised, UnsupportedOptionError) and raised.option == option,
                    msg=f"Host.{verb}: declared {option} refused, so {verb}({option}=...) "
                    f"must raise UnsupportedOptionError {mode}, before sending anything; "
                    f"got {_outcome(raised)}",
                )


_IDENTITY_VERBS = ("as_user", "switch_user")
"""The two verbs that change the persistent session's identity, probed against
:attr:`~otto.host.capability_grid.HostCapabilities.session_identity`."""


def assert_host_conforms(cls: type, *, instance: "Host | None" = None) -> None:
    """Assert *cls* satisfies the :class:`~otto.host.host.Host` contract it declares.

    Structural rules always run: *cls* is a
    :class:`~otto.host.host.BaseHost` subclass carrying a
    :class:`~otto.host.capability_grid.HostCapabilities` declaration (which
    :func:`~otto.host.os_profile.register_host_class` also demands), its
    ``run``/``exec``/``put``/``get``/``login`` are async, its ``open_session``
    returns an :class:`~otto.utils.AwaitableContext` (which
    :class:`~otto.host.host.BaseHost` arranges for an override that is a plain
    function, ``async def`` or not), and all six
    accept, by keyword, every parameter the ``Host`` protocol names — read off
    the protocol's own signatures at call time, so adding a parameter there
    asks every conforming class for it rather than silently exempting them.
    The protocol's other three members are checked by their own shapes:
    ``switch_user`` is async; ``as_user`` is neither a coroutine function nor
    an undecorated async generator, the two shapes ``async with`` can never
    enter; the same keyword rule applies to both; and ``current_user`` is a
    property.

    Behavioural rules run when *instance* is supplied, and they are the point:
    they check the DECLARATION against what the class does. Each verb is called
    once with ``user=`` set, inside a dry-run
    :class:`~otto.context.OttoContext`, so nothing connects and no bytes move.
    A verb declared :attr:`~otto.host.capability_grid.UserSupport.refused` must
    raise :exc:`NotImplementedError` — under a dry run too, which is what
    forces the refusal above the dry-run arm rather than behind it; on ``run``
    and ``exec`` it must be :exc:`~otto.host.errors.UnsupportedOptionError`.
    A verb declared anything else must not. ``sudo=`` and ``expects=`` are
    probed on ``run`` and ``exec`` against
    :attr:`~otto.host.capability_grid.HostCapabilities.sudo` and
    :attr:`~otto.host.capability_grid.HostCapabilities.expects`: a refused
    option must raise :exc:`~otto.host.errors.UnsupportedOptionError` live and
    under a dry run, with no command sent (the probe replaces the instance's
    ``_run_one`` and ``_exec_one`` for the call); an honoured one must not be
    refused under a dry run. ``as_user``/``switch_user`` are probed the
    same way against
    :attr:`~otto.host.capability_grid.HostCapabilities.session_identity`:
    ``none`` must refuse; ``as_user scoped`` must either complete or decline the
    dry run, so a method that is not the shape the protocol names is reported
    too; ``bound at open`` is not probed.

    THE DECLARATION IS PER CLASS; BEHAVIOUR CAN BE PER INSTANCE.
    :class:`~otto.host.capability_grid.HostCapabilities` has one row per family
    and no dimension for a host's own configuration, so a class whose answer
    depends on how the instance is configured will conform on one instance and
    report a violation on another — both truthfully. A shipped example: before
    otto's ``unix`` row declared ``exec_user=switch``, it declared
    ``exec_user=authenticate``, which held over ``term="ssh"`` while a
    ``term="telnet"`` ``UnixHost`` refused (telnet has no stateless exec
    channel to authenticate on) — exactly the shape this rule exists to catch,
    pinned by ``tests/unit/testing/test_conformance_host.py``. A violation on
    such a class is a statement about THAT INSTANCE's configuration, not a
    defect in the class; probe the configuration your declaration speaks for,
    and read the note on your family's row for the conditions it carries.

    Construct *instance* the way otto's own suite does: a host is built from
    lab data or directly (``UnixHost(ip=..., element=..., creds=[...])``,
    ``ZephyrHost(ip=..., element=...)``, ``LocalHost()``,
    ``DockerContainerHost(parent=..., container_id=..., ...)``), and the
    dry-run context this helper installs keeps every probe off the wire. Closing
    the instance afterwards is the caller's job.

    Raises:
        AssertionError: once, listing every violation found.
        RuntimeError: called with an *instance* from an ``async def`` test. The
            probes drive their own event loop, so call this from a plain
            synchronous test.
    """
    c = ExpectCollector()
    c.expect(
        isinstance(cls, type) and issubclass(cls, BaseHost),
        msg=f"Host: {cls!r} must be a subclass of otto.host.host.BaseHost",
    )
    capabilities = getattr(cls, "capabilities", None)
    declared = isinstance(capabilities, HostCapabilities)
    c.expect(
        declared,
        msg=f"Host: {getattr(cls, '__name__', cls)!r} must declare a HostCapabilities in "
        f"`capabilities` saying what its verbs promise, got {capabilities!r}",
    )
    for verb in _HOST_VERBS:
        actual = getattr(cls, verb, None)
        if actual is None:
            c.expect(False, msg=f"Host.{verb}: missing")
            continue
        if verb == "open_session":
            c.expect(
                getattr(actual, OPENS_AWAITABLE_CONTEXT, False),
                msg="Host.open_session: must return an AwaitableContext, which production "
                "awaits or enters with `async with` — BaseHost wraps an override that is "
                f"a plain function, so define it as one (got {actual!r})",
            )
        else:
            c.expect(
                inspect.iscoroutinefunction(actual),
                msg=f"Host.{verb}: must be an async def — production awaits it",
            )
        if verb == "open_session":
            _expect_open_session_user(c, capabilities if declared else None, actual)
            continue
        _check_signature(
            c,
            f"Host.{verb}",
            getattr(Host, verb),
            actual,
            optional=_OPTIONAL_KEYWORDS.get(f"Host.{verb}", frozenset()),
        )
    _expect_identity_members(c, cls)
    if instance is not None and declared:
        _expect_declaration_holds(c, capabilities, instance)
    c.raise_if_failures()


def assert_host_registrable(cls: type, *, spec: "type[HostSpec] | None" = None) -> None:
    """Assert :func:`~otto.host.os_profile.register_host_class` would accept *cls*.

    Registration asks more than :func:`assert_host_conforms` does. Conformance
    holds for any :class:`~otto.host.host.BaseHost`; ``LocalHost`` and
    ``DockerContainerHost`` conform without being selectable from lab data.
    Registration additionally demands:

    * a :class:`~otto.host.remote_host.RemoteHost` subclass carrying a
      :class:`~otto.host.capability_grid.HostCapabilities` declaration;
    * a boundary :class:`~otto.host.specs.HostSpec` — *spec* when given (it
      must be a ``HostSpec`` subclass), otherwise the spec registered for the
      nearest base of *cls*. A class that adds fields passes the ``HostSpec``
      subclass declaring them as *spec*, exactly as it would to
      ``register_host_class``.
    * a class and spec that cover each other
      (:func:`~otto.host.construction.check_coverage`): every spec field the
      constructor receives is a constructor field, and every public
      constructor field is a spec field or marked ``RuntimeOnly``.

    All three are the registry's own checks, called here without
    registering anything: no host class, spec or ``os_type`` profile is
    written. Pass the *spec* you will pass to ``register_host_class``.

    Raises:
        AssertionError: once, listing every refusal ``register_host_class``
            would raise.
    """
    c = ExpectCollector()
    label = f"<{getattr(cls, '__name__', repr(cls))}>"
    try:
        _validate_host_class(label, cls)
    except ValueError as e:
        c.expect(False, msg=f"Host registration: {e}")
    if isinstance(cls, type):
        try:
            resolved_spec = _resolve_host_spec(label, cls, spec)
        except ValueError as e:
            c.expect(False, msg=f"Host registration: {e}")
        else:
            if isinstance(resolved_spec, type) and dataclasses.is_dataclass(cls):
                try:
                    check_coverage(label, cls, resolved_spec)
                except ValueError as e:
                    c.expect(False, msg=f"Host registration: {e}")
    c.raise_if_failures()


def _expect_identity_members(c: ExpectCollector, cls: type) -> None:
    """Check ``switch_user``, ``as_user`` and ``current_user`` by shape.

    Each has its own shape, so none joins the coroutine loop over
    :data:`_HOST_VERBS`: ``switch_user`` is awaited; ``as_user`` is entered
    with ``async with``; ``current_user`` is read as an attribute.

    For the context member only the shapes ``async with`` can never enter
    are refused — a coroutine function and an undecorated async generator
    function. Whether a plain method's return value is a context manager is
    not knowable without calling it, so any plain callable passes here; the
    behavioural probe, when it runs, enters ``as_user`` for real.
    """
    switch = getattr(cls, "switch_user", None)
    if switch is None:
        c.expect(False, msg="Host.switch_user: missing")
    else:
        c.expect(
            inspect.iscoroutinefunction(switch),
            msg="Host.switch_user: must be an async def — production awaits it",
        )
        _check_signature(c, "Host.switch_user", Host.switch_user, switch)
    for name in _CONTEXT_MEMBERS:
        actual = getattr(cls, name, None)
        if actual is None:
            c.expect(False, msg=f"Host.{name}: missing")
            continue
        c.expect(
            callable(actual)
            and not inspect.iscoroutinefunction(actual)
            and not inspect.isasyncgenfunction(actual),
            msg=f"Host.{name}: must return an async context manager (an "
            f"@asynccontextmanager method, say) — production enters it with "
            f"`async with`, which a coroutine or a bare async generator cannot serve",
        )
        _check_signature(c, f"Host.{name}", getattr(Host, name), actual)
    current_user = inspect.getattr_static(cls, "current_user", None)
    c.expect(
        isinstance(current_user, property),
        msg=f"Host.current_user: must be a property — production reads "
        f"`host.current_user` as an attribute, got {current_user!r}",
    )


def _expect_declaration_holds(
    c: ExpectCollector,
    capabilities: HostCapabilities,
    instance: object,
) -> None:
    """Probe each promise in *capabilities* against what *instance* does.

    The four ``user=``-taking verbs answer to their own ``*_user`` field; the
    two identity verbs answer to ``session_identity``.
    """
    _refuse_inside_a_running_loop()
    for verb, field_name in _USER_VERBS.items():
        support = getattr(capabilities, field_name)
        raised = _probe(instance, verb)
        if support is UserSupport.refused:
            wanted = UnsupportedOptionError if verb in ("run", "exec") else NotImplementedError
            c.expect(
                isinstance(raised, wanted),
                msg=f"Host.{verb}: declared {field_name}={support.value!r}, so "
                f"{verb}(user=...) must raise {wanted.__name__} under a dry run "
                f"too — the refusal has to sit above the dry-run arm; got "
                f"{_outcome(raised)}",
            )
        elif isinstance(raised, NotImplementedError):
            c.expect(
                False,
                msg=f"Host.{verb}: declared {field_name}={support.value!r}, but "
                f"{verb}(user=...) raised NotImplementedError: {raised}",
            )
        else:
            c.expect(
                raised is None,
                msg=f"Host.{verb}: declared {field_name}={support.value!r}, but a dry-run "
                f"{verb}(user=...) raised {_outcome(raised)}",
            )
    _expect_options_hold(c, capabilities, instance)
    identity = capabilities.session_identity
    if identity is SessionIdentity.bound_at_open:
        # The enum speaks about run's channel, not about as_user; a container's
        # as_user answer is its own until a row says otherwise (spec 2026-09-09
        # host-field-single-home §3.8).
        return
    for verb in _IDENTITY_VERBS:
        raised = _probe_identity(instance, verb)
        if identity is SessionIdentity.none:
            c.expect(
                isinstance(raised, NotImplementedError),
                msg=f"Host.{verb}: declared session_identity={identity.value!r}, so "
                f"{verb}(...) must raise NotImplementedError under a dry run too; "
                f"got {_outcome(raised)}",
            )
        elif isinstance(raised, NotImplementedError):
            c.expect(
                False,
                msg=f"Host.{verb}: declared session_identity={identity.value!r}, but "
                f"{verb}(...) raised NotImplementedError: {raised}",
            )
        else:
            # Not merely "did not refuse": a family that declares an identity it
            # can change is the one family for which these two verbs are meant
            # to WORK, so the only other outcome a dry run may produce is the
            # decline itself. Anything else -- an as_user that is not a context
            # manager, a switch_user that is not awaitable -- is the shape
            # drifting from the protocol, and is reported by name.
            c.expect(
                raised is None or isinstance(raised, CommandNotRunError),
                msg=f"Host.{verb}: declared session_identity={identity.value!r}, so a dry-run "
                f"{verb}(...) must either complete or decline the dry run; got "
                f"{_outcome(raised)}",
            )


def _outcome(raised: "Exception | None") -> str:
    """Render a probe's outcome for a failure message."""
    if raised is None:
        return "no exception"
    return f"{type(raised).__name__}: {raised}"


def assert_transfer_backend_conforms(cls: "type[BaseFileTransfer]") -> None:
    """Assert *cls* satisfies the :class:`~otto.host.transfer.BaseFileTransfer` contract.

    Structural throughout — a transfer backend is constructed only through
    ``create(ctx)`` with a live host's context, so there is nothing to probe
    without a lab. The rules are the ones
    :func:`~otto.host.transfer.register_transfer_backend` enforces at
    registration plus the call shape the host relies on afterwards:

    * a non-empty ``frozenset[str]`` in
      :attr:`~otto.host.transfer.BaseFileTransfer.host_families` — a backend
      applicable to no family can never validate against a host;
    * a :class:`~otto.host.transfer.base.ProgressGranularity` in
      :attr:`~otto.host.transfer.BaseFileTransfer.progress_granularity`;
    * a ``bool`` in
      :attr:`~otto.host.transfer.BaseFileTransfer.authenticates` — the
      inherited ``False`` counts;
    * ``apply_mode`` overridden, as an ``async def``, when
      :attr:`~otto.host.transfer.BaseFileTransfer.supports_mode` is true —
      the base's raises, so a backend promising modes without one fails every
      ``put`` that asks for a mode. A backend that does not support modes may
      leave it alone, or override it unused;
    * ``put_files``/``get_files`` (what the host calls) and
      ``run_put``/``run_get`` (what the base class calls) accepting every
      keyword ``BaseFileTransfer``'s own definitions name, read off those
      definitions rather than retyped here;
    * an overriding ``create`` classmethod — the base's raises, so a backend
      that inherits it cannot be built from a
      :class:`~otto.host.transfer.TransferContext`;
    * nothing left abstract, so the class can be instantiated at all.

    Raises:
        AssertionError: once, listing every violation found.
    """
    c = ExpectCollector()
    c.expect(
        isinstance(cls, type) and issubclass(cls, BaseFileTransfer),
        msg=f"BaseFileTransfer: {cls!r} must be a subclass of otto.host.transfer.BaseFileTransfer",
    )
    families = getattr(cls, "host_families", None)
    c.expect(
        isinstance(families, frozenset)
        and bool(families)
        and all(isinstance(f, str) for f in families),
        msg=f"BaseFileTransfer: host_families must be a non-empty frozenset[str] naming the "
        f"host families this backend serves, got {families!r}",
    )
    granularity = getattr(cls, "progress_granularity", None)
    c.expect(
        isinstance(granularity, ProgressGranularity),
        msg=f"BaseFileTransfer: progress_granularity must be a ProgressGranularity saying what "
        f"this backend promises the progress bar, got {granularity!r}",
    )
    authenticates = getattr(cls, "authenticates", None)
    c.expect(
        isinstance(authenticates, bool),
        msg=f"BaseFileTransfer: authenticates must be a bool saying whether this backend "
        f"performs its own login, got {authenticates!r}",
    )
    if getattr(cls, "supports_mode", False):
        # Static lookups on both sides: the question is WHICH class defines
        # the attribute, not what binding it produces.
        apply_mode = inspect.getattr_static(cls, "apply_mode", None)
        overridden = apply_mode is not vars(BaseFileTransfer)["apply_mode"]
        c.expect(
            overridden,
            msg="BaseFileTransfer.apply_mode: supports_mode is True, so apply_mode must be "
            "overridden — the base implementation raises NotImplementedError, so every "
            "put given a mode would fail after its bytes landed",
        )
        if overridden:
            c.expect(
                inspect.iscoroutinefunction(apply_mode),
                msg="BaseFileTransfer.apply_mode: must be an async def — the base class awaits it",
            )
    for meth in ("put_files", "get_files", "run_put", "run_get"):
        actual = getattr(cls, meth, None)
        if actual is None:
            c.expect(False, msg=f"BaseFileTransfer.{meth}: missing")
            continue
        c.expect(
            inspect.iscoroutinefunction(actual),
            msg=f"BaseFileTransfer.{meth}: must be an async def — the base class awaits it",
        )
        _check_signature(c, f"BaseFileTransfer.{meth}", getattr(BaseFileTransfer, meth), actual)
    create = getattr(cls, "create", None)
    c.expect(
        inspect.ismethod(create),
        msg=(
            "BaseFileTransfer.create: must be a classmethod taking a TransferContext, "
            f"got {create!r}"
        ),
    )
    c.expect(
        inspect.ismethod(create) and create.__func__ is not BaseFileTransfer.create.__func__,
        msg="BaseFileTransfer.create: must be overridden — the base implementation raises "
        "NotImplementedError, so a host could never build this backend",
    )
    left_abstract = sorted(getattr(cls, "__abstractmethods__", ()))
    c.expect(
        not left_abstract,
        msg=f"BaseFileTransfer: leaves {', '.join(left_abstract)} abstract, so it cannot be "
        f"instantiated",
    )
    c.raise_if_failures()
