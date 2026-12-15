"""Which sources a tree-wide scan has to parse: only those that spell what it looks for.

Parsing every module of ``src/otto`` costs seconds, and most guards look for a
handful of names that most modules never use. Python reads every identifier
(a name, an attribute, a ``def``/``class`` name, an imported name)
NFKC-normalised, and each is spelled in its source, so a source whose
normalised text holds none of the names cannot use one, and the scan skips it
unparsed. The one home of that rule, for every guard that filters this way.
"""

import re
import unicodedata
from collections.abc import Iterable

_BETWEEN_TOKENS = r"(?:[\s)]|\\\n|#[^\n]*(?![^\n]))*"
"""What may sit between a callee's name and its call's ``(``: whitespace, line
breaks, continuations, comments, and the ``)`` of a parenthesised name
(``(given)(...)``). A comment runs to its line's end and no shorter, so a line
of ``#`` and spaces is matched one way, not exponentially many."""


def _normal(text: str) -> str:
    return unicodedata.normalize("NFKC", text)


def spells_any(text: str, words: Iterable[str]) -> bool:
    """Whether *text* may use one of *words* as an identifier.

    ``False`` is final: no identifier of *text* is among *words*. ``True`` is
    no finding: the word may sit in a comment, a string or a longer name, and
    the scan that parses *text* decides.
    """
    normal = _normal(text)
    return any(word in normal for word in words)


def calls_any(text: str, names: Iterable[str]) -> bool:
    """Whether *text* may call one of *names*, bare or as an attribute.

    A call spells the callee's name and then its ``(``, with only what may sit
    between two tokens in between. ``False`` is final; ``True`` is no finding,
    as for :func:`spells_any`.
    """
    normal = _normal(text)
    return any(
        re.search(rf"\b{re.escape(name)}\b{_BETWEEN_TOKENS}\(", normal) is not None
        for name in names
    )
