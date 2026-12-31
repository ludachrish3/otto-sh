"""The root of otto's exception hierarchy.

Every exception otto DEFINES subclasses :class:`OttoError` in addition to the
stdlib type it already carried, so an existing ``except ValueError`` /
``except RuntimeError`` handler keeps working unchanged while one ``except
OttoError`` clause catches all of them at once. Place ``except OttoError``
before any broad ``except ValueError`` / ``except RuntimeError`` clause in
the same ``try`` — the first lexical match wins.

DEFINES, not raises, and the difference is not small: otto also raises plain
stdlib exceptions at hundreds of sites — an argument otto validates and rejects is
usually a bare ``ValueError``, not a named class. ``except OttoError``
therefore means "one of otto's 168 NAMED failures", not "anything otto
raised".

There is no one clause that catches everything, and it is worth being exact
rather than offering a comforting near-miss:

* ``except Exception`` catches all but six raises. Four are ``SystemExit``,
  and two of THOSE are in public library API —
  :func:`otto.lifecycle.run_command` and :func:`otto.suite.run.run_tests`.
  A caller who wraps those and expects a broad guard to hold gets a process
  exit instead. The fifth is
  :class:`~otto.lifecycle.SyncPhaseInterrupt`, a ``KeyboardInterrupt`` on
  purpose (see below). The sixth is :class:`otto.errors.RefreshTimeout`, the completion
  refresher's build deadline, raised only inside the refresher process.
* ``except (ValueError, RuntimeError)`` covers most of those raise sites,
  and 100 of the 168 named classes. Of the other 68, forty-four are rooted at
  plain ``Exception`` (the bootstrap, project-activation,
  project-instruction, lab-repository, term-backend, transfer-backend,
  inventory, creds, templating, reservation, power-controller, field, monitor,
  review-source refusal, init, agent-skills install and gcov stamp-guard errors,
  and the session errors
  other than ``ProjectSelectionError`` and ``LoggingLevelsConflictError``,
  which are ``ValueError`` subclasses), nineteen sit under
  ``OSError`` (``AppShellTimeoutError``, ``ConsoleError``, ``ConsoleLoggedInError``,
  ``HostKeyChangedError``, ``HostKeyNotCertifiedError``, ``HostKeyRefusedError``,
  ``HostKeyRevokedError``, ``KnownHostsError``, ``KnownHostsUnwritableError``,
  ``LoginProxyError``,
  ``NcListenerAnswerError``, ``NcListenerExitedError``, ``NcListenerToolError``,
  ``NcPortSharedError``, ``ReadGateClosed``,
  ``RetryAttemptTimeoutError``, ``SessionSetupError``, ``UvNotFoundError``,
  ``WaitTimeoutError``), and
  five sit under ``LookupError``
  (``OptionsNotAvailableError``, for a read of option values that is not an
  options class or comes before the command read its flags,
  ``UnknownSessionError``, for a monitor write naming a session its
  source does not hold, ``HostOutOfScopeError``, a ``KeyError`` for a
  host lookup outside the run's scope, ``UnknownHostError``, a ``KeyError``
  for a host id no host has, and ``UnknownHopError``, a ``KeyError`` for a hop
  or console server that is no host of the lab) — 100 + 44 + 19 + 5 = 168,
  so the split accounts for every named class.

The class counts are measured, not maintained by arithmetic, and gated
(``tests/unit/test_error_base.py``). A *raise site* is a ``raise`` of a name
that is a BUILTIN exception type (so ``typer.Exit`` and otto's own classes
are not raise sites), and it is *covered* when that builtin is rooted at
``ValueError`` or ``RuntimeError``, which is why the ``NotImplementedError``
raises count as covered. How many raise sites there are is not stated
here: the number moves with every change, and nothing gates it. Turning a
bare raise into a named class moves it out of the raise sites and into the
named-class total, as the 2026-08-07 error-taxonomy wave did for the bare
``RuntimeError`` raises in link, tunnel, docker and transfer. That total is stated
once, above, and gated; it is not repeated here, because the second copy is
the one that goes stale.

So: catch by NAME what you intend to handle, use ``except OttoError`` when
"was this otto's own failure?" is the question, and treat ``except
Exception`` as the broad guard while knowing what passes through it. Which
stdlib root each named class carries — and which deliberately have none —
is declared, and gated, in ``tests/unit/test_error_base.py``.

The one deliberate exception is
:class:`~otto.lifecycle.SyncPhaseInterrupt`: it is a ``KeyboardInterrupt``,
and any ``Exception``-rooted base would make it catchable by ``except
Exception`` — which is exactly what its signal contract forbids.

That last point cuts both ways, and :data:`UNCONTAINABLE` below is the other
edge. A *containment seam* — code that runs user modules and turns one bad
file into a framed error rather than a crash — cannot filter on ``except
Exception``, because the most common way a user module declines to load does
not raise one. ``pytest.importorskip`` and ``pytest.skip(...,
allow_module_level=True)`` raise ``Skipped``; ``pytest.fail()`` raises
``Failed``; ``pytest.xfail()`` raises ``XFailed``. All three sit under
``OutcomeException``, which is rooted at ``BaseException`` rather than
``Exception`` — the ``pytrace`` argument has nothing to do with it. Only
``pytest.exit()``'s ``Exit`` is an ``Exception``, which is why the old seams
caught that one and nothing else: the boundary was an accident, not a design.
A seam that catches only ``Exception`` therefore lets a single
optional-dependency test file traceback out of every command that loads it. Such a
seam should catch ``BaseException`` and re-raise what :func:`is_containable`
rejects.
"""

from collections.abc import Mapping

from typing_extensions import override

__all__ = ["EnsureStateError", "InvalidOptionError", "OttoError"]


class RefreshTimeout(BaseException):
    """The completion refresher's build of one sub-cache ran past its deadline.

    Raised from ``SIGALRM`` by the refresher (``otto.config.refresher``) when
    one sub-cache's check and build outlive
    ``otto.subcache_refresh.BUILD_TIMEOUT_SECONDS``, which may be in the
    middle of an init module's import. A ``BaseException``, and in
    :data:`UNCONTAINABLE`, so ``bootstrap()``'s containment seam re-raises it
    instead of framing it as a broken init module, and no ``except
    Exception`` in user code absorbs it; the refresher records the build as
    failed and goes on with the next sub-cache.
    """


#: Exceptions a containment seam must re-raise rather than frame.
#:
#: These mean "this process or task is being torn down", not "this user file is
#: broken", so absorbing them would be worse than the crash a seam prevents: a
#: user's Ctrl-C during bootstrap would become a framed ``failed to load`` line
#: and otto would carry on regardless.
#:
#: ``KeyboardInterrupt`` covers :class:`~otto.lifecycle.SyncPhaseInterrupt` by
#: subclassing — the signal contract holds here for free, which is precisely
#: why that class is rooted where it is.
#:
#: ``GeneratorExit`` is here for a specific reason, not for symmetry:
#: :func:`otto.context.open_context` is an ``@asynccontextmanager`` — an async
#: generator — with ``bootstrap()`` in its body. Swallowing a ``GeneratorExit``
#: raised while that generator is being closed would risk ``RuntimeError:
#: generator ignored GeneratorExit``.
#:
#: :class:`RefreshTimeout` is the completion refresher's per-build deadline: an
#: init module still importing when it fires is not broken, it was cut off, and
#: the refresher (not the seam) records that.
#:
#: ``asyncio.CancelledError`` is deliberately ABSENT, and the reason is NOT
#: "no event loop is running" — ``open_context`` and
#: ``otto.bootstrap.get_projects`` both reach ``bootstrap()`` from async callers.
#: It is that ``bootstrap()`` contains no ``await``: cancellation is delivered
#: at a suspension point, and this seam has none, so a ``CancelledError`` can
#: only get here by a user module body raising it explicitly — which is user
#: code failing, and is framed like any other. Listing it would also import
#: ``asyncio`` into the composition root, which ``otto.bootstrap`` does not do
#: today; ``test_composition_root_does_not_import_asyncio`` pins that, so if
#: the premise changes the decision gets revisited instead of rotting.
#:
#: :meta hide-value:
#:     Sphinx renders an attribute's repr as a Python literal block, and
#:     ``(<class 'KeyboardInterrupt'>, ...)`` does not lex as Python — under
#:     ``-W`` that highlighting failure is a build error. The names are in the
#:     prose above, so the repr adds nothing.
UNCONTAINABLE: tuple[type[BaseException], ...] = (
    KeyboardInterrupt,
    SystemExit,
    GeneratorExit,
    RefreshTimeout,
)


def describe_refused(value: object, *, secret: bool = False) -> str:
    """Say what a refused value is without repeating what it holds.

    A refusal that prints the value it refused prints whatever was written
    beside the mistake: a password in a host record, a token in a settings
    table. Every refusal of a value that may be a container reads this, so
    the rule is stated once:

    * a string, a number, a boolean or ``None`` is its ``repr`` (``7``, ``''``);
    * a mapping is its keys, never its values (``a table with keys 'key',
      'password'``), since a key is what names the mistake; a key that is
      not a string is its type alone;
    * anything else is its type alone (``list``).

    *secret* says the value itself may be a secret (an entry of a creds
    list, where a bare string is as likely a password as a login): a string
    or a number is then its type alone too.
    """
    if value is None or (not secret and isinstance(value, (str, int, float))):
        return repr(value)
    if isinstance(value, Mapping):
        if not value:
            return "an empty table"
        keys = sorted(repr(key) if isinstance(key, str) else type(key).__name__ for key in value)
        return f"a table with keys {', '.join(keys)}"
    return type(value).__name__


def is_containable(exc: BaseException) -> bool:
    """Return True when a containment seam may frame *exc* instead of re-raising.

    The inverse of membership in :data:`UNCONTAINABLE`. Use as::

        try:
            run_user_code()
        except BaseException as e:
            if not is_containable(e):
                raise
            errors.append(FramedError(..., e))
    """
    return not isinstance(exc, UNCONTAINABLE)


#: The builtin bases whose state lives in C slots outside ``__dict__``, and
#: the slot names their own ``__reduce__`` carries. ``winerror`` exists on
#: Windows only, so a slot the instance lacks is skipped.
_NATIVE_SLOTS: tuple[tuple[type[BaseException], tuple[str, ...]], ...] = (
    (OSError, ("errno", "strerror", "filename", "filename2", "winerror")),
)


def _native_state(exc: BaseException) -> dict[str, object]:
    """Return the C-slot attributes of *exc*'s builtin bases that are set, by name.

    An unset slot is left out: assigning ``None`` to one is not the same as
    leaving it unset (``OSError.__str__`` tests the slot, not its value).
    """
    return {
        name: getattr(exc, name)
        for base, names in _NATIVE_SLOTS
        if isinstance(exc, base)
        for name in names
        if getattr(exc, name, None) is not None
    }


def _restore_error(
    cls: "type[OttoError]",
    args: tuple[object, ...],
    state: dict[str, object],
    native: "dict[str, object] | None" = None,
) -> "OttoError":
    """Rebuild a pickled :class:`OttoError` without calling its ``__init__``."""
    exc = cls.__new__(cls, *args)
    exc.args = args
    for name, value in (native or {}).items():
        setattr(exc, name, value)
    exc.__dict__.update(state)
    return exc


class OttoError(Exception):
    """Base class for every exception otto defines (not every one it raises).

    Every otto error pickles, whatever its constructor's shape. The stdlib's
    ``BaseException.__reduce__`` rebuilds by calling ``cls(*self.args)``, which
    fails for a constructor with keyword-only or extra required parameters
    (most of otto's). ``__reduce__`` instead restores ``args`` and the
    instance attributes onto a fresh instance without calling ``__init__``, so
    an error raised in a worker process (``otto.coverage``, pytest-xdist)
    arrives with the same type, message and attributes. The state a builtin
    base keeps outside ``__dict__`` (an ``OSError``'s ``errno``, ``strerror``,
    ``filename``, ``filename2``) is carried too. A subclass's attributes must
    themselves be picklable.
    """

    @override
    def __reduce__(self) -> tuple[object, ...]:
        state = dict(self.__dict__)
        return (_restore_error, (type(self), self.args, state, _native_state(self)))


class FieldError(OttoError):
    """An input refusal that names the offending field; its message is never rewritten.

    ``field`` is the library parameter at fault, or ``None`` for a refusal
    about the inputs as a whole. A CLI spells it in its own flags at one
    site (:func:`otto.cli.invoke.usage_error_from`) by naming the flag as the
    hint, never by rewriting the message, which may embed text the user
    typed.
    """

    def __init__(self, message: str, *, field: "str | None") -> None:
        super().__init__(message)
        self.field = field


class InvalidOptionError(OttoError, ValueError):
    """The arguments given to a call are refused, by value or by combination.

    A value that does not parse, or a combination that is not allowed. It
    says nothing about what the call had already sent to a host.

    An exposed host verb that raises it (``otto host <id> <verb>``) prints the
    message without a traceback and exits 2, as a usage error does. An ordinary
    ``ValueError`` out of a verb does not.
    """


class _UnquotedKeyError(OttoError, KeyError):
    """An otto ``KeyError`` whose ``str()`` is its message, without the quotes.

    ``KeyError.__str__`` renders its argument as a repr, so a lookup error's
    sentence would print wrapped in quotes at every boundary that shows an
    ``OttoError``. This base is the one place that is undone; the host lookup
    errors (``HostOutOfScopeError``, ``UnknownHostError`` and
    ``UnknownHopError``) derive from it, and stay ``KeyError`` to an existing
    ``except KeyError``.
    """

    @override
    def __str__(self) -> str:
        """Return the message unquoted (:class:`KeyError` would quote it)."""
        return str(self.args[0]) if self.args else ""


class EnsureStateError(OttoError, RuntimeError):
    """A converge could not reach the lab state it was asked to guarantee.

    Raised by a suite's ``@pytest.mark.ensure`` converge steps (``installed``
    / ``uninstalled`` / ``clean``) when :mod:`otto.project`'s converge layer
    answers non-ok. It is an ERROR and never a skip, by house rule: a host
    that cannot be brought to the state a test requires fails that test with
    the host named, rather than quietly removing the test from the run.

    ``RuntimeError``, like the host errors whose message it usually carries,
    so the ``except (ValueError, RuntimeError)`` clauses that already bracket
    lab work keep catching it.

    It lives here rather than in ``otto.suite`` because the state it reports
    on is the PROJECT's, not the suite's; ``otto.errors`` is the zero-import
    leaf both layers already depend on, so neither has to import the other to
    name this failure.
    """
