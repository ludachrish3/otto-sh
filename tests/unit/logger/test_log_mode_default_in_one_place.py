"""The default log mode of a host's command I/O is decided in one place.

Every parameter or field that takes a :class:`~otto.logger.mode.LogMode` and
has a default leaves it at ``LogMode.DEFAULT``, which inherits the next
layer out, and with none set the run's default
(:func:`otto.host.host.run_default_log_mode`). A ``NORMAL`` written as a
default would restate that decision, and, since a mode a caller *sets* is
never overridden by the run default, would put its I/O on the console
whatever the run asked for.

A ``QUIET`` or ``NEVER`` default is not a restatement: it is a site saying its
own I/O is chatter (a reachability probe) or a secret, which it keeps off the
console even in a run that shows commands.
"""

import ast
import re
from pathlib import Path

import otto

_SRC = Path(otto.__file__).parent


def _is_log_mode_member(node: ast.expr | None) -> bool:
    """Whether *node* spells ``LogMode.NORMAL``."""
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "NORMAL"
        and isinstance(node.value, ast.Name)
        and node.value.id == "LogMode"
    )


def _field_default(node: ast.expr | None) -> ast.expr | None:
    """The default inside ``field(default=...)``, else *node* itself."""
    if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "field":
        return next((kw.value for kw in node.keywords if kw.arg == "default"), None)
    return node


def _defaults_written_as_a_member(tree: ast.AST) -> list[int]:
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defaults = [*node.args.defaults, *node.args.kw_defaults]
            lines += [d.lineno for d in defaults if d is not None and _is_log_mode_member(d)]
        elif isinstance(node, ast.ClassDef):
            for stmt in node.body:
                if isinstance(stmt, ast.AnnAssign) and _is_log_mode_member(
                    _field_default(stmt.value)
                ):
                    lines.append(stmt.lineno)
    return lines


def test_no_log_mode_parameter_or_field_defaults_to_normal():
    offenders = [
        f"{path.relative_to(_SRC.parent)}:{line}"
        for path in sorted(_SRC.rglob("*.py"))
        for line in _defaults_written_as_a_member(ast.parse(path.read_text(), str(path)))
    ]
    assert offenders == [], (
        "a LogMode.NORMAL default restates the run's default; default to LogMode.DEFAULT "
        "(inherit) and let the fold resolve it:\n" + "\n".join(offenders)
    )


_OPTIONAL_LOG_MODE = re.compile(
    r"^(Annotated\[)?(LogMode \| None|None \| LogMode|Optional\[LogMode\])\b"
)


def _log_modes_spelled_optional(tree: ast.AST) -> list[int]:
    """Lines whose parameter or field is annotated ``LogMode | None``: ``None`` is not "inherit"."""
    annotated: list[tuple[int, ast.expr]] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
            annotated += [(a.lineno, a.annotation) for a in args if a.annotation is not None]
        elif isinstance(node, ast.AnnAssign):
            annotated.append((node.lineno, node.annotation))
    lines = []
    for line, annotation in annotated:
        text = ast.unparse(annotation)
        if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
            text = annotation.value
        if _OPTIONAL_LOG_MODE.match(text):
            lines.append(line)
    return lines


def test_an_unset_log_mode_is_log_mode_default_never_none():
    offenders = [
        f"{path.relative_to(_SRC.parent)}:{line}"
        for path in sorted(_SRC.rglob("*.py"))
        for line in _log_modes_spelled_optional(ast.parse(path.read_text(), str(path)))
    ]
    assert offenders == [], (
        "a LogMode that may be None has two spellings of 'inherit'; annotate it LogMode "
        "and default it to LogMode.DEFAULT:\n" + "\n".join(offenders)
    )
