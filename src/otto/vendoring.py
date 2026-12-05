"""Copy a package's shipped files into a user's directory, and compare a copy with them.

Two verbs hand a user sources that ship inside the wheel: ``otto cov kmodcov``
and ``otto cov embedded-gcov``. Both write the files verbatim, report only what
they changed, and compare by content and execute bits; what "the same as
shipped" means is :func:`_stale`, which export and compare both call.
"""

from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class FileComparison:
    """How a directory's copy of the shipped *names* stands against their source."""

    missing: list[str] = field(default_factory=list)
    differing: list[str] = field(default_factory=list)
    equal: list[str] = field(default_factory=list)

    @property
    def matches(self) -> bool:
        """Report whether every name is present and identical."""
        return not self.missing and not self.differing


def _stale(source: Path, target: Path) -> tuple[bool, bool]:
    """Report whether *target*'s content, and whether its execute bits, differ from *source*'s.

    A missing *target* differs in both. Only the EXECUTE bits count, because
    they are the only mode bits version control tracks: an installed wheel's
    0644 against a umask-002 checkout's 0664 is not a difference, and reporting
    it would name every file over a clean tree. A lost execute bit is one: the
    vendored ``build.sh`` is run directly.
    """
    if not target.is_file():
        return True, True
    content = target.read_bytes() != source.read_bytes()
    x_bits = (target.stat().st_mode & 0o111) != (source.stat().st_mode & 0o111)
    return content, x_bits


def export_files(source_dir: Path, names: list[str], dest: Path) -> list[str]:
    """Write *names* from *source_dir* into *dest*, overwriting; return the names that changed.

    A name changed when :func:`_stale` says its content or execute bits differ;
    the copy then gets the source's content and execute bits.
    """
    dest.mkdir(parents=True, exist_ok=True)
    changed = []
    for name in names:
        source = source_dir / name
        target = dest / name
        content_stale, x_stale = _stale(source, target)
        if content_stale:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read_bytes())
        if content_stale or x_stale:
            mode = target.stat().st_mode & 0o777
            target.chmod((mode & ~0o111) | (source.stat().st_mode & 0o111))
            changed.append(name)
    return changed


def compare_files(source_dir: Path, names: list[str], directory: Path) -> FileComparison:
    """Sort *names* into missing from, differing in and equal in *directory*.

    A name differs exactly when :func:`export_files` would rewrite it: its
    content or its execute bits (:func:`_stale`).
    """
    found = FileComparison()
    for name in names:
        target = directory / name
        if not target.is_file():
            found.missing.append(name)
        elif any(_stale(source_dir / name, target)):
            found.differing.append(name)
        else:
            found.equal.append(name)
    return found


@dataclass
class CheckResult:
    """What a ``check`` found; ``state`` is ``current``, ``differs`` or ``absent``."""

    directory: Path
    state: str
    differing: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)

    @property
    def exit_code(self) -> int:
        """Map :attr:`state` to the exit status every ``check`` verb leaves behind."""
        return {"current": 0, "differs": 1, "absent": 2}[self.state]

    @property
    def differences(self) -> str:
        """Render the ``differs: …; missing: …`` clause every ``check`` verb prints."""
        parts = []
        if self.differing:
            parts.append(f"differs: {', '.join(self.differing)}")
        if self.missing:
            parts.append(f"missing: {', '.join(self.missing)}")
        return "; ".join(parts)


def check_result(directory: Path, found: FileComparison, *, absent: bool) -> CheckResult:
    """Fold a :class:`FileComparison` into a result; *absent* is the caller's own rule.

    Each package decides what "nothing of ours is there" means (the kmodcov
    library keys on one header, the embedded-gcov patch on every file missing);
    everything else is ``current`` when :attr:`FileComparison.matches`, else
    ``differs``.
    """
    if absent:
        return CheckResult(directory, "absent", missing=found.missing)
    state = "current" if found.matches else "differs"
    return CheckResult(directory, state, found.differing, found.missing)
