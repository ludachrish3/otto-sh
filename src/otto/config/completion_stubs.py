"""Rebuild tab-completable Typer commands from cached option schemas.

Paired with :mod:`otto.config.completion_cache`: the cache stores
option metadata for every registered instruction and suite, and this module
rebuilds a ``typer.Typer`` command whose callback has a signature equivalent
to the real one — enough to light up ``--<TAB>`` on the fast path without
importing user code.

The rebuilt callbacks are never invoked. Only their ``__signature__`` is
inspected by Click during completion.
"""

import enum
import inspect
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

import typer

from .completion_cache import _KIND_TO_TYPE

CompleterFor = Callable[["dict[str, Any] | None"], "Callable[..., list[str]] | None"]
"""Maps a cached row's ``source`` to the completer that answers it, or ``None``.

The CLI's ``otto.cli.completers.completer_for_source``, passed in by every
caller: ``otto.config`` never imports the CLI.
"""


def _kind_to_annotation(kind: str) -> Any:
    """Return the Python type for a cached kind tag.

    ``str_list`` maps to ``list[str]``; everything else uses the
    ``_KIND_TO_TYPE`` dict shared with the writer so the two halves can't
    drift apart.
    """
    if kind == "str_list":
        return list[str]
    return _KIND_TO_TYPE.get(kind, str)


def _default_for(kind: str, cached_default: Any) -> Any:
    """Coerce a JSON-decoded default back to the Python type the kind implies."""
    if cached_default is None:
        return None
    if kind == "path":
        return Path(cached_default)
    return cached_default


def stub_param_from_row(
    row: dict[str, Any],
    complete_from: "CompleterFor | None" = None,
    *,
    help: str = "",  # noqa: A002 — mirrors typer's own `help=` keyword
    default: Any = None,
) -> inspect.Parameter:
    """Rebuild one cached completion row as the parameter of a completion stub.

    *row* is a parameter's row as a tree node stores it
    (``otto.config.completion_tree``): its spellings (``flags``; none for an
    argument), whether it takes a value, ``multiple`` and ``nargs``. The
    stub parses a command line as the live parameter does: an option that
    takes no value is a flag, one that takes ``nargs`` words takes that many,
    a repeated one repeats (a flag too, so it is offered again once given)
    and an argument is positional (``nargs`` ``-1`` takes the rest). Every
    value is a plain ``str``. A value-taking parameter completes its values
    with *complete_from*'s completer for the row's ``source``, the source the
    shim answers from, so the warm Typer path suggests what the shim and a
    cold TAB do (#1504, #1385); without *complete_from*, or when it finds no
    completer, the stub suggests no value. A choice's row (a ``static``
    source with ``case_sensitive``, from a live choice type) is rebuilt as a
    choice of those values instead, so Typer completes it as it completes the
    live one, case-insensitive matching included. *help* and *default* are
    an option's help text and recorded default, which a row does not carry
    (a command record does): a
    value-taking parameter parses to the live one's default when the line
    omits it, so a completer that reads a sibling's value sees the same one.
    The one builder of a stub parameter from a row.
    """
    flags = list(row.get("flags") or ())
    nargs = int(row.get("nargs", 1))
    word: Any = tuple[tuple([str] * nargs)] if nargs > 1 else str  # ty: ignore[invalid-type-form] — a type built at runtime
    recorded, default = default, None
    extra: dict[str, Any] = {"help": help} if help else {}
    choice: Any = _choice_of(row)
    if choice is not None and nargs in (1, -1):
        word = choice
        sensitive = bool(row["source"]["case_sensitive"])
        extra["case_sensitive"] = sensitive
        recorded = _choice_default(choice, recorded, case_sensitive=sensitive)
    elif complete_from is not None:
        completer = complete_from(row.get("source"))
        if completer is not None:
            extra["autocompletion"] = completer
    if not flags:
        base: Any = list[word] if nargs == -1 else word
        info: Any = typer.Argument(**extra)
    elif not row.get("takes_value", True) and row.get("multiple"):
        # Typer repeats a switch only as a ``list[bool]`` declared with a
        # ``/``; a trailing one keeps every spelling a primary.
        base, info = list[bool], typer.Option(*flags[:-1], f"{flags[-1]}/")
    elif not row.get("takes_value", True):
        base, default, info = bool, False, typer.Option(*flags)
    else:
        base = list[word] if row.get("multiple") else word
        info = typer.Option(*flags, **extra)
        default = recorded
    return inspect.Parameter(
        row["name"],
        inspect.Parameter.KEYWORD_ONLY,
        default=default,
        annotation=Annotated[base, info],
    )


def _choice_of(row: dict[str, Any]) -> "type[enum.Enum] | None":
    """Return a ``str`` enum of a choice row's values, or ``None`` for any other row.

    A choice's row is a ``static`` source the tree serialiser wrote for a live
    choice type: it alone carries ``case_sensitive``
    (``otto.config.completion_tree``). A declared ``static`` completer's
    source does not, and keeps its completer.
    """
    source = row.get("source")
    if not isinstance(source, dict) or source.get("kind") != "static":
        return None
    values = source.get("values")
    if "case_sensitive" not in source or not isinstance(values, list) or not values:
        return None
    members = {f"v{index}": str(value) for index, value in enumerate(values)}
    return enum.Enum(f"Choice_{row.get('name', 'value')}", members, type=str)


def _choice_default(choice: "type[enum.Enum]", recorded: Any, *, case_sensitive: bool) -> Any:
    """Return *recorded* as *choice*'s member (each one, for a list), matched as the choice matches.

    A value no member matches is dropped, as the live choice would refuse it.
    """

    def member(value: object) -> "enum.Enum | None":
        if not isinstance(value, str):
            return None
        for item in choice:
            if item.value == value or (not case_sensitive and item.value.lower() == value.lower()):
                return item
        return None

    if isinstance(recorded, list):
        return [found for value in recorded if (found := member(value)) is not None]
    return member(recorded)


def _kind_says_it_all(opt: dict[str, Any]) -> bool:
    """Whether a record's ``kind`` rebuilds it, its row kept only for how its values complete.

    A named kind, an option, one word per use (a ``bool`` switch takes
    none): the record's type, help and default rebuild it as they did before
    rows existed, and its row adds only the completer.
    """
    row = opt["row"]
    kind = opt.get("kind")
    if kind not in _KIND_TO_TYPE and kind != "str_list":
        return False
    if not row.get("flags") or int(row.get("nargs", 1)) != 1:
        return False
    return kind == "bool" or bool(row.get("takes_value", True))


def stub_params(
    options: list[dict[str, Any]], complete_from: "CompleterFor | None" = None
) -> list[inspect.Parameter]:
    """Rebuild keyword-only stub parameters from cached option dicts.

    A record that carries a ``"row"`` (an argument, or an option whose
    ``kind`` cannot say how it parses) is rebuilt from that row
    (:func:`stub_param_from_row`, a ``typer.Argument`` for an argument);
    every other record is a ``typer.Option`` over the plain type of its
    ``kind``, with its flags, help and default. A record whose kind says it
    all but which carries a row for its completer (:func:`_kind_says_it_all`)
    is rebuilt from its kind, with *complete_from*'s completer for its row's
    source.
    """
    params: list[inspect.Parameter] = []
    for opt in options:
        row = opt.get("row")
        if isinstance(row, dict) and not _kind_says_it_all(opt):
            params.append(
                stub_param_from_row(
                    opt["row"],
                    complete_from,
                    help=opt.get("help") or "",
                    default=_default_for(opt.get("kind", ""), opt.get("default")),
                )
            )
            continue
        kind = opt["kind"]
        base = _kind_to_annotation(kind)
        flags = list(opt.get("flags") or ())
        help_text = opt.get("help") or ""
        extra: dict[str, Any] = {}
        if isinstance(row, dict) and complete_from is not None and kind != "bool":
            completer = complete_from(row.get("source"))
            if completer is not None:
                extra["autocompletion"] = completer

        if flags:
            option_info = typer.Option(*flags, help=help_text, **extra)
        else:
            option_info = typer.Option(help=help_text, **extra)

        annotation = Annotated[base, option_info]  # ty: ignore[invalid-type-form] — runtime type construction from a value, not an annotation
        default = _default_for(kind, opt.get("default"))
        params.append(
            inspect.Parameter(
                opt["name"],
                inspect.Parameter.KEYWORD_ONLY,
                default=default,
                annotation=annotation,
            )
        )
    return params


def _build_callback(
    options: list[dict[str, Any]], complete_from: "CompleterFor | None" = None
) -> Any:
    """Build a no-op callback whose ``__signature__`` mirrors the cached options.

    Typer walks the signature for completion; it never calls the function.
    The returned callback intentionally raises if invoked — hitting it would
    mean the fast-path stub leaked into a non-completion code path.
    """
    params = stub_params(options, complete_from)

    def _stub(**_kw: Any) -> None:  # pragma: no cover — never invoked
        raise RuntimeError(
            "completion-stub callback was invoked; this should only happen "
            "if a fast-path Typer leaked into real execution.",
        )

    _stub.__signature__ = inspect.Signature(params)  # ty: ignore[missing-attribute]
    return _stub


def build_stub_command(
    name: str,
    options: list[dict[str, Any]],
    *,
    help: str | None = None,  # noqa: A002 — mirrors typer's own `help=` keyword
    complete_from: "CompleterFor | None" = None,
) -> typer.Typer:
    """Return a single-command ``typer.Typer`` named ``name``, ready to attach.

    Mirrors the shape ``@instruction`` produces on the slow path: a sub-Typer
    with exactly one registered command whose callback carries the option
    signature.
    """
    sub = typer.Typer()
    callback = _build_callback(options, complete_from)
    # Python identifiers can't contain '-'; instruction/suite names like
    # "test-instruction" must be sanitized before use as __name__.
    callback.__name__ = name.replace("-", "_")
    sub.command(name=name, help=help)(callback)
    return sub


def build_stub_group(
    name: str,
    help: str | None,  # noqa: A002 — mirrors typer's own `help=` keyword
    children: list[dict[str, Any]],
    options: "list[dict[str, Any]] | None" = None,
    complete_from: "CompleterFor | None" = None,
) -> typer.Typer:
    """Rebuild a cached third-party GROUP as a nested stub Typer.

    Leaf children come back through :func:`build_stub_command` (the same
    shape as suite/instruction stubs); a child that itself carries
    ``"commands"`` recurses, with its own ``"options"``. *options* are the
    group's own parameters (its callback's), rebuilt by :func:`stub_params`
    on the group's callback. Only names/helps/option signatures exist —
    stubs are never dispatched (the callback raises if invoked).
    """
    grp = typer.Typer(
        name=name,
        help=help,
        callback=_build_callback(options, complete_from) if options else None,
    )
    for child in children:
        cname = child.get("name")
        if not cname:
            continue
        if child.get("commands") is not None:
            grp.add_typer(
                build_stub_group(
                    cname, child.get("help"), child["commands"], child.get("options"), complete_from
                ),
                name=cname,
            )
        else:
            grp.add_typer(
                build_stub_command(
                    cname,
                    child.get("options") or [],
                    help=child.get("help"),
                    complete_from=complete_from,
                )
            )
    return grp
