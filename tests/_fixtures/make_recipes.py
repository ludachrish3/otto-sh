"""The Makefile's recipes, read one way by every test that needs a target's live lines."""

import functools
import re
from collections.abc import Callable

from tests._fixtures import kmodcov_nightly_plan


def is_commented_recipe(line: str) -> bool:
    """A recipe line make hands to the shell as a no-op comment.

    ``\\t# ...`` and ``\\t@# ...`` both execute as a shell comment — the leg
    "exists" textually but never runs. The review probe that motivated this:
    prefixing the real coverage-python serial leg with ``\\t# `` left the
    scanner green while the discriminators silently left the gate.
    """
    body = line.lstrip("\t").lstrip()
    if body.startswith("@"):
        body = body[1:].lstrip()
    return body.startswith("#")


def is_say_recipe(line: str) -> bool:
    """A recipe line that only PRINTS — the banner above a leg, not the leg."""
    body = line.lstrip("\t").lstrip()
    if body.startswith("@"):
        body = body[1:].lstrip()
    return body.startswith("$(SAY)")


RECIPE_MACROS = ("conformance_run", "kmodcov_leg")
"""The Makefile macros that hold a lane's pytest command, so a target that only CALLS one
(`@$(call conformance_run,unix,all,)`) has no pytest line of its own for a reader to find."""


def macro_definition(text: str, name: str) -> "re.Match[str] | None":
    """Return the match of macro *name*'s definition in *text*: group 1 is its body.

    THE ONE READER of a recipe macro's definition (`NAME = body`, its continuation lines
    included), which `expand_macro_calls` and the tier guards both go through.
    """
    return re.search(rf"^{name} = (.*?)(?=\n[^\t])", text, re.MULTILINE | re.DOTALL)


_PLANNED_LEG = "$(call kmodcov_leg,$$leg,$$limit,$$markers,$$modules)"
"""The one call that takes its arguments from the plan of the old-kernel jobs, in a shell loop."""


def _with_the_plans_legs(text: str) -> str:
    """*text* with :data:`_PLANNED_LEG` written as a call for each leg the plan can give it.

    So a reader of the Makefile sees the commands that run, with real markers and modules, and not
    the names of shell variables.
    """
    calls = [
        f"$(call kmodcov_leg,{leg},1,{markers},"
        + " ".join(m.path for m in kmodcov_nightly_plan.MODULES.values() if m.leg == leg)
        + ")"
        for leg, markers in kmodcov_nightly_plan.LEGS.items()
    ]
    return text.replace(_PLANNED_LEG, "; \\\n\t    ".join(calls))


def expand_macro_calls(text: str, names: "tuple[str, ...]" = RECIPE_MACROS) -> str:
    """*text* with each `$(call NAME,ARGS)` of the macros *names* replaced by NAME's body.

    THE ONE READER of a call to a recipe macro: `makefile_live_recipe` and the census's
    pytest-invocation reader both go through it, so a lane written as a call is read as the
    command it runs. `$(1)` becomes the first argument, and so on, and the definition itself
    is dropped from the text (its body would otherwise read as a lane of its own). Calls to
    any other macro, such as `junitxml`, are left for the readers that already skip a make function.
    """
    text = _with_the_plans_legs(text)
    for name in names:
        found = macro_definition(text, name)
        if found is None:
            continue
        text = text.replace(found.group(0) + "\n", "", 1)
        text = re.sub(rf"\$\(call {name},((?:\$\(\w+\)|[^()])*)\)", _filled(found.group(1)), text)
    return text


def _filled(body: str) -> "Callable[[re.Match[str]], str]":
    """The substitution that puts *body* where a call stood, with the call's arguments in it."""
    return lambda call: functools.reduce(
        lambda made, one: made.replace(f"$({one[0]})", one[1]),
        enumerate(call.group(1).split(","), start=1),
        body,
    )


def makefile_live_recipe(text: str, target: str) -> "list[str]":
    """Recipe lines of *target* that the shell would actually run.

    A call to a recipe macro (:data:`RECIPE_MACROS`) is read as the macro's body.

    Commented (``\\t# ``) and ``$(SAY)`` lines are dropped: both are how a
    removed leg most plausibly leaves a trace that still contains its own
    name, which is the annotated-removal trap every scanner over the Makefile
    is built against.
    """
    lines: "list[str]" = []
    in_target = False
    for line in expand_macro_calls(text).splitlines():
        if line.startswith("\t"):
            if in_target and not is_commented_recipe(line) and not is_say_recipe(line):
                lines.append(line)
            continue
        matched = re.match(r"^([A-Za-z0-9_.-]+)\s*:", line)
        if matched:
            in_target = matched.group(1) == target
    return lines
