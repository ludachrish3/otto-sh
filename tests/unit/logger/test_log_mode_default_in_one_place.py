"""The default log mode of a host's command I/O is decided in one place.

Every parameter or field that takes a :class:`~otto.logger.mode.LogMode` and
has a default leaves it unset (``None``): an unset mode inherits the next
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
        "a LogMode.NORMAL default restates the run's default; default to None "
        "(inherit) and let the fold resolve it:\n" + "\n".join(offenders)
    )
