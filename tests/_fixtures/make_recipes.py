"""The Makefile's recipes, read one way by every test that needs a target's live lines."""

import functools
import re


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


def makefile_live_recipe(text: str, target: str) -> "list[str]":
    """Recipe lines of *target* that the shell would actually run.

    Commented (``\\t# ``) and ``$(SAY)`` lines are dropped: both are how a
    removed leg most plausibly leaves a trace that still contains its own
    name, which is the annotated-removal trap every scanner over the Makefile
    is built against.
    """
    return list(_live_recipes(text).get(target, ()))


def makefile_live_recipes(text: str) -> "dict[str, list[str]]":
    """Every target's live recipe lines, repeated rules appended in file order."""
    return {target: list(lines) for target, lines in _live_recipes(text).items()}


@functools.lru_cache(maxsize=8)
def _live_recipes(text: str) -> "dict[str, tuple[str, ...]]":
    """Read all targets of one Makefile text in one pass, once per text.

    A census asks for a target's recipe once per test module it walks; the
    text is the same every time. Callers get their own lists.
    """
    recipes: "dict[str, list[str]]" = {}
    lines: "list[str] | None" = None
    for line in text.splitlines():
        if line.startswith("\t"):
            if lines is not None and not is_commented_recipe(line) and not is_say_recipe(line):
                lines.append(line)
            continue
        matched = re.match(r"^([A-Za-z0-9_.-]+)\s*:", line)
        if matched:
            lines = recipes.setdefault(matched.group(1), [])
    return {target: tuple(found) for target, found in recipes.items()}
