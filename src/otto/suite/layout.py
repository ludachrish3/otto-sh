"""Where a test's artifacts go: the pytest test ID, as directories (spec §5.3)."""

import dataclasses
import hashlib
import re
from pathlib import Path

import pytest

_UNSAFE = re.compile(r'[\[\]/<>:"|?*\\]')
"""The characters a test's directory name replaces with ``_``."""

_NAME_MAX_BYTES = 128
"""The longest directory name, in UTF-8 bytes, :func:`sanitize_node_name` returns.

Well inside the 255 bytes a Linux file name may take, so a long parametrize
id leaves room for whatever a test writes inside its directory.
"""

_TAG_CHARS = 10
"""How many hex digits of the name's SHA-256 a disambiguated name ends with."""


def _is_lossless(name: str) -> bool:
    """Whether replacing *name*'s unsafe characters keeps it apart from every other name.

    A test's name is its function's name (an identifier) and, when
    parametrized, ``[<id>]``. That one pair of brackets always maps to ``_``,
    so it loses nothing; any unsafe character inside the id could turn it
    into another id's name (``a/b``, ``a:b`` and ``a_b`` all read ``a_b``).
    """
    if name.endswith("]") and "[" in name:
        name = name[name.index("[") + 1 : -1]
    return _UNSAFE.search(name) is None


def sanitize_node_name(name: str) -> str:
    """Turn a test's name into a directory name of its own.

    ``test_foo[router-True]`` becomes ``test_foo_router-True_``: each unsafe
    character is replaced with ``_``. When that replacement could make two
    names alike (an unsafe character inside the parametrize id), or the result
    is longer than :data:`_NAME_MAX_BYTES`, the name is cut to fit and ends
    with ``_`` and 10 hex digits of the original name's SHA-256, the same in
    every run: ``test_x[a/b]`` becomes ``test_x_a_b__`` and its tag.
    """
    safe = _UNSAFE.sub("_", name)
    if _is_lossless(name) and len(safe.encode()) <= _NAME_MAX_BYTES:
        return safe
    tag = hashlib.sha256(name.encode()).hexdigest()[:_TAG_CHARS]
    head = safe.encode()[: _NAME_MAX_BYTES - _TAG_CHARS - 1].decode(errors="ignore")
    return f"{head}_{tag}"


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
        """``<module_dir>/<Class>/.../<sanitized test name>``, classes outermost first."""
        classes = [node.name for node in item.listchain() if isinstance(node, pytest.Class)]
        return self.module_dir(item.path).joinpath(*classes, sanitize_node_name(item.name))
