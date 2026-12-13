"""THE project scaffold for suite code (review §7.5).

Every ``.otto/settings.toml`` the suite writes must come from here — the
drift guard in ``tests/unit/test_project_scaffold_policy.py`` enforces it
(writer-under-test sites carry a ``# scaffold-exempt: <reason>`` marker
instead).  Before this module existed the mkdir → write-literal → ``Project``
dance was re-typed at 46 sites across 28 files (by this wave's landed
guard; its first cut counted 43/25 before the local-binding arm existed),
so every new settings field meant two dozen edits and the copies drifted.

``extra`` is VERBATIM TOML appended after the generated header — the
dependency tables, coverage sections, and host preferences the sites write
today are carried byte-for-byte (preserve the computation; a renderer would
re-encode them).  Callers construct ``Project(root=...)`` themselves: this
module deliberately imports nothing from otto, so fixture import order can
never entangle with product import-time behavior.
"""

import re
import shutil
from pathlib import Path

import tomli

from tests._fixtures.paths import BED_LAB_DIR, CUSTOM_HOSTS_DIR

_TOP_LEVEL_LIBS_OR_INIT = re.compile(r"^(libs|init)\s*=", re.MULTILINE)

# The bed lab's directory named in a project's settings, absolute or relative to
# the checkout, and not a sibling whose name only starts with it (`tech1-inventory`).
_BED_LAB_REFERENCE = re.compile(
    rf"(?:{re.escape(str(BED_LAB_DIR))}|tests/_fixtures/lab_data/tech1)(?![\w-])"
)

_CUSTOM_HOSTS_INIT = "custom_hosts"


def _inits_custom_hosts(extra: str) -> bool:
    """Whether *extra*'s own top-level ``init`` lists the package, read as TOML.

    Parsed rather than matched, so an ``init`` array written over several lines,
    in either quoting, is read as otto reads it.
    """
    init = tomli.loads(extra).get("init", [])
    return isinstance(init, list) and _CUSTOM_HOSTS_INIT in init


def make_project(
    root: Path,
    *,
    name: str = "sut",
    version: str = "1.0.0",
    tests: list[str] | None = None,
    extra: str = "",
    files: dict[str, str] | None = None,
    known_hosts: Path | None = None,
    custom_hosts: bool = False,
) -> Path:
    """Create *root* as an otto project and return it.

    Writes ``root/.otto/settings.toml`` with ``name``/``version`` lines, a
    ``tests = [...]`` line when *tests* is given, then *extra* verbatim
    (separated by a blank line).  *files* are written under *root* (parents
    created) — test suites, conftests, source files.

    *known_hosts* is for a project whose otto subprocess dials a host over
    SSH: it adds ``[host_preferences.".*".ssh_options] known_hosts = ...``,
    so the keys that run records land in that file rather than the real
    ``~/.ssh/known_hosts`` (which the root conftest's ``_hermetic_known_hosts``
    keeps out of in-process tests, but cannot reach in a subprocess).

    *custom_hosts* is for a project that holds the bed lab's entries (it reads
    ``tests/_fixtures/lab_data/tech1`` or writes copies of its hosts): the
    lab names a frame and a login proxy that only the shared ``custom_hosts``
    package registers, so the project lists it in ``libs`` and ``init`` as
    ``tests/project1`` does, or its ``otto`` child refuses to load the lab.
    A caller whose *extra* sets ``libs`` or ``init`` itself lists the package
    there instead (:data:`CUSTOM_HOSTS_DIR`); passing both raises. An *extra*
    that names the bed lab's directory (:data:`BED_LAB_DIR`) with neither
    *custom_hosts* nor an ``init`` of its own naming the package raises too,
    here rather than in the ``otto`` child.
    """
    for field_name, value in (("name", name), ("version", version)):
        if '"' in value or "\\" in value:
            raise ValueError(
                f"{field_name}={value!r} needs TOML escaping the plain renderer "
                "does not do — pass simple values or write the file via `extra`"
            )
    if not custom_hosts and _BED_LAB_REFERENCE.search(extra) and not _inits_custom_hosts(extra):
        raise ValueError(
            "this extra reads the bed lab (tests/_fixtures/lab_data/tech1), whose hosts name "
            "a frame and a login proxy only custom_hosts registers: pass custom_hosts=True, "
            "or, where the extra sets its own libs and init, list CUSTOM_HOSTS_DIR in libs "
            "and 'custom_hosts' in init (an init module that imports it is not read)"
        )
    otto_dir = root / ".otto"
    otto_dir.mkdir(parents=True)
    header = f'name = "{name}"\nversion = "{version}"\n'
    if tests is not None:
        rendered = ", ".join(f'"{t}"' for t in tests)
        header += f"tests = [{rendered}]\n"
    if custom_hosts:
        if _TOP_LEVEL_LIBS_OR_INIT.search(extra):
            raise ValueError(
                "custom_hosts=True writes libs and init; this extra sets one of them, "
                "so list the package there instead (CUSTOM_HOSTS_DIR, 'custom_hosts')"
            )
        header += f'libs = ["{CUSTOM_HOSTS_DIR}"]\ninit = ["{_CUSTOM_HOSTS_INIT}"]\n'
    if known_hosts is not None:
        extra = (extra.rstrip("\n") + "\n\n" if extra else "") + (
            f'[host_preferences.".*".ssh_options]\nknown_hosts = "{known_hosts}"\n'
        )
    body = header + ("\n" + extra.rstrip("\n") + "\n" if extra else "")
    (otto_dir / "settings.toml").write_text(body)
    root_resolved = root.resolve()
    for rel, content in (files or {}).items():
        p = root / rel
        if not p.resolve().is_relative_to(root_resolved):
            raise ValueError(f"files key {rel!r} escapes the project root")
        if p.resolve() == (otto_dir / "settings.toml").resolve():
            raise ValueError("files= must not overwrite the settings the scaffold just wrote")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    return root


def touch_settings(root: Path) -> Path:
    """An EMPTY ``.otto/settings.toml`` under *root*, for project STAND-INS.

    The completion-cache tests hash the settings file as a fingerprint source
    on ``MagicMock``/``SimpleNamespace`` projects that are never parsed by
    ``Project`` — they need a file to hash, not a project.  Centralized so the
    ``.otto/settings.toml`` layout is spelled in exactly one module.
    """
    otto_dir = root / ".otto"
    otto_dir.mkdir(parents=True, exist_ok=True)
    settings = otto_dir / "settings.toml"
    settings.write_text("")
    return settings


_INSTALL_ARTIFACTS = ("*.egg-info", "*.dist-info", "__pycache__", "*.pyc")
"""What an editable install and a run of the interpreter leave behind."""


_PATH_LEAVING_THE_PROJECT = re.compile(r'"(\.\./[^"\n]*)"')
"""A quoted settings value that names a path outside the project (``"../custom_hosts"``)."""


def copy_sample_project(src: Path, dst: Path, *, absolute_outside_paths: bool = False) -> Path:
    """Copy the checked-in sample project at *src* to *dst* and return *dst*.

    FOR ANY TEST THAT BUILDS IN A SAMPLE REPO TOO.  A build writes its outputs
    beside the sources, and every xdist worker reads the one checked-in tree:
    a rebuild in place is seen half done by another worker (#1924;
    :func:`tests._fixtures.product_tree.private_product_project` is the copy
    of ``tests/project1`` that its product is built in).

    *absolute_outside_paths* is for a project whose settings name a sibling
    of the project by relative path (``tests/project1`` reads
    ``"../custom_hosts"`` and ``"../_fixtures/lab_data/tech1"``): each quoted
    ``"../..."`` value in the copy's ``settings.toml`` is rewritten to the
    absolute path it names from *src*, so the copy reads the same library and
    lab from wherever it lands.  A value that names nothing on disk raises.

    FOR ANY TEST THAT INSTALLS A SAMPLE REPO.  ``pip install -e`` /
    ``uv pip install -e`` writes an ``.egg-info`` into the directory it
    installs, so pointing one at ``tests/project4`` mutates the suite's own
    corpus — and since otto puts each project's declared ``libs`` on ``sys.path``,
    that directory then reads as an INSTALLED DISTRIBUTION to
    ``importlib.metadata``.  Anything asking metadata a question about the project
    (the dependency preflight does) then answers differently on a machine that
    has run the install suite than on a clean clone, and ``.egg-info`` is
    gitignored so ``git status`` shows nothing.
    ``tests/unit/test_sample_projects_hygiene.py`` fails when it happens.

    Artifacts are stripped on the way through: a copy that carried the previous
    run's ``.egg-info`` would reproduce the bug inside ``tmp_path``, which is
    harder to see, not easier.

    ``copytree`` copies via ``copy2``, so MTIMES ARE PRESERVED — the env
    staleness comparison reads the copy's ``pyproject.toml`` mtime and gets the
    same answer it would from the original.
    """
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns(*_INSTALL_ARTIFACTS))
    if absolute_outside_paths:
        settings = dst / ".otto" / "settings.toml"
        settings.write_text(_with_absolute_outside_paths(settings.read_text(), src))
    return dst


def _with_absolute_outside_paths(settings_text: str, src: Path) -> str:
    """*settings_text* with each quoted ``"../..."`` value made absolute from *src*."""

    def absolute(match: re.Match[str]) -> str:
        target = (src / match.group(1)).resolve()
        if not target.exists():
            raise ValueError(f"{src}'s settings name {match.group(1)!r}, which is not on disk")
        return f'"{target}"'

    return _PATH_LEAVING_THE_PROJECT.sub(absolute, settings_text)
