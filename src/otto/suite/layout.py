"""Where a test's artifacts go: the pytest test ID, as directories (spec §5.3)."""

import dataclasses
import hashlib
import re
from pathlib import Path

import pytest

MAX_NODE_NAME_BYTES = 128
"""The longest a test's directory name may be, in UTF-8 bytes.

Well under the 255-byte name limit of common filesystems, so a long
parametrize id cannot make ``mkdir`` fail with ``ENAMETOOLONG``.
"""

_UNSAFE = re.compile(r'[\[\]/<>:"|?*\\]')
"""Characters that may not appear in a test's directory name."""

_READABLE = re.compile(r'[^\[\]/<>:"|?*\\]*(?:\[[^\[\]/<>:"|?*\\]*\])?')
"""A name whose only unsafe characters are one trailing ``[...]`` pair.

Replacing that pair with ``_`` loses nothing between the cases of one test:
two ids of that shape never map to the same result. A differently named
function can still meet one (``def test_x_a_`` and ``test_x[a]`` both give
``test_x_a_``); that needs a name spelled to match and is left alone.
"""

_HASH_HEX_DIGITS = 8


def sanitize_node_name(name: str) -> str:
    r"""Turn a pytest test name into a safe directory name, distinct for each case of a test.

    The unsafe characters ``[ ] / < > : " | ? * \`` become ``_``, so
    ``test_foo[router-True]`` becomes ``test_foo_router-True_``. When that
    alone could make two names alike (an unsafe character inside the
    parametrize id: ``test_x[a/b]`` and ``test_x[a:b]`` would both give
    ``test_x_a_b_``), or the result is longer than
    :data:`MAX_NODE_NAME_BYTES`, the readable form is cut to fit and
    ``-`` plus 8 hex digits of a hash of the original name is appended:
    ``test_x_a_b_-1f0c9e2a``. A name that keeps its plain form never ends
    in ``-<hex>`` (it ends in ``_`` or an identifier character), so the two
    shapes cannot collide.
    """
    safe = _UNSAFE.sub("_", name)
    if _READABLE.fullmatch(name) and len(safe.encode()) <= MAX_NODE_NAME_BYTES:
        return safe
    tag = "-" + hashlib.sha256(name.encode()).hexdigest()[:_HASH_HEX_DIGITS]
    budget = MAX_NODE_NAME_BYTES - len(tag)
    head = safe.encode()[:budget].decode(errors="ignore")
    return head + tag


@dataclasses.dataclass(frozen=True)
class ArtifactLayout:
    """Maps a test to its artifact directories under one run (or one project's part of it).

    ``root`` is the run's output directory, or ``<output dir>/<project name>``
    when more than one project takes part in the run (built once per pytest
    session in :mod:`otto.suite.run`). ``test_roots`` are that session's test
    directories (a project's ``Project.tests``); they disambiguate two modules that
    share a basename in different packaged test directories — see
    :meth:`module_dir`. Neither method below creates a directory — the
    ``module_dir``/``test_dir`` fixtures do that, on request, like pytest's
    own ``tmp_path``.
    """

    root: Path
    test_roots: list[Path] = dataclasses.field(default_factory=list)

    def module_dir(self, module_path: Path) -> Path:
        """``<root>/<module's path relative to its test root, suffix dropped>``.

        The module's test root is the DEEPEST directory in ``test_roots``
        that actually contains it — deepest so a root nested inside another
        (an unusual but legal ``Project.tests`` shape) wins over its ancestor.
        A module directly in that root keeps the flat ``<root>/<stem>``
        shape unchanged; one two-or-more levels down (``tests/a/b/test_x.py``
        under root ``tests``) becomes ``<root>/a/b/test_x``, which is what
        keeps two same-named modules in different packaged test directories
        (``pa/test_same.py`` and ``pb/test_same.py``) from landing on the
        same ``module_dir``. A module under no configured test root — or
        with ``test_roots`` empty — falls back to ``<root>/<stem>``.
        """
        containing = [
            candidate
            for candidate in self.test_roots
            if candidate.is_dir() and module_path.is_relative_to(candidate)
        ]
        if not containing:
            return self.root / module_path.stem
        deepest = max(containing, key=lambda candidate: len(candidate.parts))
        return self.root / module_path.relative_to(deepest).with_suffix("")

    def test_dir(self, item: pytest.Item) -> Path:
        """``<module_dir>/<Class>/.../<sanitized test name>``, classes outermost first.

        The last part is :func:`sanitize_node_name` of the test's name, so
        every parametrized case gets its own directory whatever its id holds.
        """
        classes = [node.name for node in item.listchain() if isinstance(node, pytest.Class)]
        return self.module_dir(item.path).joinpath(*classes, sanitize_node_name(item.name))
