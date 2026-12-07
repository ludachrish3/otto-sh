"""Copy otto's bundled agent skills into a project, and check a copy against them.

The wheel ships four skills under ``otto/.agents/skills/<name>/``. Installing
puts each into ``DIR/.agents/skills/<name>/`` and, for Claude Code, makes
``DIR/.claude/skills/<name>`` a relative symlink to it. One filesystem policy
serves both verbs:

- otto's own skill directory is a real directory, holding no symlink, whose
  ``SKILL.md`` front matter carries ``metadata.generator: otto``; otto's own
  ``.claude`` entry is exactly the relative symlink it makes;
- everything is inspected first, and anything that is not otto's is refused,
  naming it, before anything is written; nothing is written through a symlink;
- each skill is staged beside its destination and swapped in. No atomic
  directory exchange is available portably, so an interrupted install leaves
  each skill old, new, or absent with its old copy beside it, and the next
  install repairs that before it writes;
- a copy matches only when its file tree is exactly the bundled one.

Private: the ``otto skill install`` command is the supported surface. Standard
library and :mod:`otto.errors` (every otto error's root) at module level;
PyYAML is imported where front matter is read.
"""

import errno
import os
import shutil
import stat
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from .errors import OttoError

if TYPE_CHECKING:
    from importlib.abc import Traversable  # importlib.resources.abc from 3.11 on

SKILL_NAMES: tuple[str, ...] = ("otto-instructions", "otto-labs", "otto-projects", "otto-tests")
"""The skills otto ships, in the order every report lists them."""

_GENERATOR = "otto"
_SYMLINK_FIX = (
    "this system cannot make symbolic links, which --claude needs: enable Developer Mode "
    "(or grant the symlink privilege) on Windows, or install without --claude"
)


class SkillInstallError(OttoError):
    """An install or check that refuses; the message is one line naming the offending path."""


@dataclass(frozen=True)
class SkillReport:
    """What installing one skill did."""

    name: str
    outcome: Literal["installed", "upgraded", "unchanged"]


@dataclass(frozen=True)
class SkillProblem:
    """One way a project's copy of a skill differs from what installing would make."""

    name: str
    kind: Literal["missing", "stale", "foreign", "link-missing", "link-wrong"]
    path: Path


# The errors a probe reads as "not there": what pathlib's is_dir(), exists()
# and the rest swallowed before Python 3.14. From 3.14 on they swallow every
# OSError, so an unsearchable parent would read as a missing path. Anything
# else (EACCES, say) raises, and each verb refuses naming it.
_ABSENT_ERRNOS = frozenset({errno.ENOENT, errno.ENOTDIR, errno.EBADF, errno.ELOOP})


def _mode(path: Path, *, follow: bool) -> int | None:
    """Return *path*'s ``st_mode``, ``None`` when it is absent; raise any other OSError."""
    try:
        return (os.stat(path) if follow else os.lstat(path)).st_mode  # noqa: PTH116
    except OSError as error:
        if error.errno in _ABSENT_ERRNOS:
            return None
        raise


def _exists(path: Path) -> bool:
    return _mode(path, follow=True) is not None


def _is_dir(path: Path) -> bool:
    mode = _mode(path, follow=True)
    return mode is not None and stat.S_ISDIR(mode)


def _is_file(path: Path) -> bool:
    mode = _mode(path, follow=True)
    return mode is not None and stat.S_ISREG(mode)


def _is_symlink(path: Path) -> bool:
    mode = _mode(path, follow=False)
    return mode is not None and stat.S_ISLNK(mode)


def _bundled_root() -> "Traversable":
    """Return the directory of skills this otto ships."""
    return resources.files("otto") / ".agents" / "skills"


def _link_target(name: str) -> str:
    return f"../../.agents/skills/{name}"


def _front_matter(text: str) -> object:
    """Parse the leading ``---`` block of *text*; ``None`` when there is none or it is not YAML."""
    import yaml

    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != "---":
        return None
    for index, line in enumerate(lines[1:], start=1):
        if line.rstrip("\r\n") == "---":
            try:
                return yaml.safe_load("".join(lines[1:index]))
            except yaml.YAMLError:
                return None
    return None


def _holds_symlink(directory: Path) -> bool:
    for dirpath, dirnames, filenames in os.walk(directory):
        if any(_is_symlink(Path(dirpath) / name) for name in dirnames + filenames):
            return True
    return False


def is_otto_skill(skill_dir: Path) -> bool:
    """Report whether *skill_dir* is otto's own: a real directory, no symlink inside, otto's marker.

    The marker is ``metadata.generator: otto`` in ``SKILL.md``'s leading front
    matter. A directory that holds a symlink is never otto's, because
    replacing or reading it could reach outside the project.
    """
    if _is_symlink(skill_dir) or not _is_dir(skill_dir) or _holds_symlink(skill_dir):
        return False
    skill_md = skill_dir / "SKILL.md"
    if not _is_file(skill_md):
        return False
    try:
        front = _front_matter(skill_md.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return False
    if not isinstance(front, dict):
        return False
    metadata = front.get("metadata")
    return isinstance(metadata, dict) and metadata.get("generator") == _GENERATOR


def _bundled_tree(source: "Traversable", prefix: str = "") -> dict[str, bytes | None]:
    """Return the bundled skill's tree: relative path to bytes, ``None`` for a directory."""
    tree: dict[str, bytes | None] = {}
    for entry in source.iterdir():
        rel = f"{prefix}{entry.name}"
        if entry.is_dir():
            tree[rel] = None
            tree.update(_bundled_tree(entry, f"{rel}/"))
        else:
            tree[rel] = entry.read_bytes()
    return tree


def _disk_tree(directory: Path) -> dict[str, bytes | None]:
    """Return *directory*'s tree in :func:`_bundled_tree`'s shape (it holds no symlink)."""
    tree: dict[str, bytes | None] = {}
    for dirpath, dirnames, filenames in os.walk(directory):
        base = Path(dirpath)
        for name in dirnames:
            tree[(base / name).relative_to(directory).as_posix()] = None
        for name in filenames:
            tree[(base / name).relative_to(directory).as_posix()] = (base / name).read_bytes()
    return tree


@contextmanager
def _refusing_os_errors(path: Path) -> Generator[None, None, None]:
    """Turn an OSError (an unsearchable directory, an unreadable file) into one refusal line."""
    try:
        yield
    except OSError as error:
        raise SkillInstallError(f"{error.filename or path}: {error.strerror or error}") from error


def _resolve_project(path: Path) -> Path:
    """Return *path* made absolute, refusing one that is not an existing directory.

    Absolute, not resolved: every message then names the path as given.
    """
    if not _is_dir(path):
        raise SkillInstallError(f"{path} is not an existing directory")
    return path.absolute()


def _chains(root: Path, *, claude: bool) -> list[list[Path]]:
    """Return each chain of directories the skills (and links) live in, outermost first."""
    chains = [[root / ".agents", root / ".agents" / "skills"]]
    if claude:
        chains.append([root / ".claude", root / ".claude" / "skills"])
    return chains


def _refuse_bad_parents(root: Path, *, claude: bool) -> None:
    """Refuse a parent directory that is a symlink, or that exists and is not a directory."""
    for chain in _chains(root, claude=claude):
        for parent in chain:
            if _is_symlink(parent):
                raise SkillInstallError(
                    f"{parent} is a symbolic link; otto writes nothing through one"
                )
            if _exists(parent) and not _is_dir(parent):
                raise SkillInstallError(f"{parent} exists and is not a directory")


def _deepest_existing(root: Path, chain: list[Path]) -> Path:
    existing = root
    for parent in chain:
        if not _is_dir(parent):
            break
        existing = parent
    return existing


def _link_is_otto(link: Path, name: str) -> bool:
    # The exact link text: Path.readlink() would normalise a trailing slash away.
    return _is_symlink(link) and os.readlink(link) == _link_target(name)  # noqa: PTH115


def _probe_symlinks(directory: Path) -> None:
    """Refuse, before anything is written, when *directory* cannot hold a symbolic link."""
    import tempfile

    try:
        probe_dir = Path(tempfile.mkdtemp(prefix=".otto-skill-probe-", dir=directory))
    except OSError as error:
        raise SkillInstallError(f"{directory} is not writable: {error.strerror}") from error
    try:
        os.symlink("target", probe_dir / "link", target_is_directory=True)  # noqa: PTH211
    except (OSError, NotImplementedError) as error:
        raise SkillInstallError(f"{directory}: {_SYMLINK_FIX}") from error
    finally:
        shutil.rmtree(probe_dir, ignore_errors=True)


def _leftovers(skills: Path, name: str, kind: str) -> list[Path]:
    if not _is_dir(skills):
        return []
    return sorted(skills.glob(f".{name}.{kind}-*"))


def _remove(path: Path) -> None:
    """Remove *path* without following a symlink: a link is unlinked, never its target emptied."""
    if _is_symlink(path) or not _is_dir(path):
        path.unlink()
    else:
        shutil.rmtree(path)


def _recover(skills: Path, name: str) -> None:
    """Repair what an interrupted install left.

    An old copy is restored when its skill is absent and dropped otherwise; a
    staged copy is always dropped.
    """
    for staged in _leftovers(skills, name, "tmp"):
        _remove(staged)
    destination = skills / name
    for old in _leftovers(skills, name, "old"):
        if not is_otto_skill(old):
            continue
        if not _exists(destination) and not _is_symlink(destination):
            os.replace(old, destination)  # noqa: PTH105
        else:
            shutil.rmtree(old)


def _stage(source: "Traversable", destination: Path) -> None:
    destination.mkdir()
    for entry in source.iterdir():
        target = destination / entry.name
        if entry.is_dir():
            _stage(entry, target)
        else:
            target.write_bytes(entry.read_bytes())


def _swap_in(source: "Traversable", skills: Path, name: str) -> None:
    """Stage *source* beside ``skills/name`` and swap it in, keeping the old copy until it is.

    The renames are ``os.replace`` rather than ``Path.replace``: Python 3.10's
    pathlib binds its os functions at import, so a test could not interrupt it.
    """
    pid = os.getpid()
    staged = skills / f".{name}.tmp-{pid}"
    destination = skills / name
    _stage(source, staged)
    if _exists(destination):
        old = skills / f".{name}.old-{pid}"
        os.replace(destination, old)  # noqa: PTH105
        os.replace(staged, destination)  # noqa: PTH105
        shutil.rmtree(old)
    else:
        os.replace(staged, destination)  # noqa: PTH105


def install_skills(path: Path, *, claude: bool = False) -> list[SkillReport]:
    """Install otto's skills into *path*'s ``.agents/skills``; with *claude*, link them too.

    The links are ``.claude/skills/<name>``, relative. Every destination is
    inspected, and every refusal raised as :class:`SkillInstallError`, before
    anything is written.
    """
    with _refusing_os_errors(path):
        root = _preflight(path, claude=claude)
    skills = root / ".agents" / "skills"
    links = root / ".claude" / "skills"
    bundled = _bundled_root()
    reports: list[SkillReport] = []
    for name in SKILL_NAMES:
        destination = skills / name
        try:
            skills.mkdir(parents=True, exist_ok=True)
            _recover(skills, name)
            source = bundled / name
            if not _exists(destination):
                outcome: Literal["installed", "upgraded", "unchanged"] = "installed"
            elif _disk_tree(destination) == _bundled_tree(source):
                outcome = "unchanged"
            else:
                outcome = "upgraded"
            if outcome != "unchanged":
                _swap_in(source, skills, name)
            if claude and not _is_symlink(links / name):
                links.mkdir(parents=True, exist_ok=True)
                os.symlink(  # noqa: PTH211
                    _link_target(name), links / name, target_is_directory=True
                )
        except OSError as error:
            raise SkillInstallError(f"{destination}: {error.strerror or error}") from error
        reports.append(SkillReport(name, outcome))
    return reports


def _preflight(path: Path, *, claude: bool) -> Path:
    """Run every install refusal, writing nothing but the symlink probe; return the project root."""
    root = _resolve_project(path)
    _refuse_bad_parents(root, claude=claude)
    for chain in _chains(root, claude=claude):
        writable = _deepest_existing(root, chain)
        if not os.access(writable, os.W_OK | os.X_OK):
            raise SkillInstallError(f"{writable} is not writable")
    skills = root / ".agents" / "skills"
    links = root / ".claude" / "skills"
    for name in SKILL_NAMES:
        destination = skills / name
        if (_exists(destination) or _is_symlink(destination)) and not is_otto_skill(destination):
            raise SkillInstallError(
                f"{destination} is not otto's skill; move it aside to install otto's"
            )
        if claude:
            link = links / name
            if (_exists(link) or _is_symlink(link)) and not _link_is_otto(link, name):
                raise SkillInstallError(
                    f"{link} is not otto's link to {_link_target(name)}; "
                    "move it aside to install otto's"
                )
    if claude:
        _probe_symlinks(_deepest_existing(root, _chains(root, claude=True)[1]))
    return root


def check_skills(path: Path, *, claude: bool = False) -> list[SkillProblem]:
    """Report each way *path*'s skills differ from what :func:`install_skills` makes.

    Writes nothing. Refuses, as :class:`SkillInstallError`, what installing
    refuses before it inspects (a missing *path* or a symlinked parent), and
    a directory or file it cannot read.
    """
    with _refusing_os_errors(path):
        return _problems(path, claude=claude)


def _problems(path: Path, *, claude: bool) -> list[SkillProblem]:
    root = _resolve_project(path)
    _refuse_bad_parents(root, claude=claude)
    skills = root / ".agents" / "skills"
    links = root / ".claude" / "skills"
    bundled = _bundled_root()
    problems: list[SkillProblem] = []
    for name in SKILL_NAMES:
        destination = skills / name
        if not _exists(destination) and not _is_symlink(destination):
            problems.append(SkillProblem(name, "missing", destination))
        elif not is_otto_skill(destination):
            problems.append(SkillProblem(name, "foreign", destination))
        elif _disk_tree(destination) != _bundled_tree(bundled / name):
            problems.append(SkillProblem(name, "stale", destination))
        if claude:
            link = links / name
            if not _exists(link) and not _is_symlink(link):
                problems.append(SkillProblem(name, "link-missing", link))
            elif not _link_is_otto(link, name):
                problems.append(SkillProblem(name, "link-wrong", link))
    return problems
