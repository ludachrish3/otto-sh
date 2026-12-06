"""The committed in-project manual-capture store (spec §3)."""

import re
from pathlib import Path

from .model import Capture, content_digest

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slug(value: str) -> str:
    return _SLUG_RE.sub("-", value.lower()).strip("-") or "x"


def manual_store_dir(project_root: Path) -> Path:
    """Directory storing committed manual capture records."""
    return project_root / ".otto" / "coverage" / "manual"


def write_manual_capture(capture: Capture, project_root: Path) -> Path:
    """Write a capture to the manual store and return its path.

    The name leads with ``captured_at``, so the store lists in capture
    order, and ends in the first 8 hex digits of the capture's
    :func:`~otto.coverage.capture.model.content_digest`. ``captured_at`` has
    one-second resolution, so two captures of one board's product for one
    ticket (two ``otto cov get`` runs side by side) can share every other
    part of the name; the digest keeps the second from overwriting the
    first, while writing the same capture again still lands on its own file.
    """
    captured_at_slug = capture.captured_at.replace("-", "").replace(":", "")
    name = (
        f"{captured_at_slug}-{_slug(capture.ticket or 'no-ticket')}-{_slug(capture.board)}"
        f"-{_slug(capture.product)}-{content_digest(capture)[:8]}.json"
    )
    path = manual_store_dir(project_root) / name
    capture.save(path)
    return path


def load_manual_captures(project_root: Path) -> list[Capture]:
    """Load all manual captures from project_root, sorted by filename."""
    d = manual_store_dir(project_root)
    if not d.is_dir():
        return []
    captures: list[Capture] = []
    for p in sorted(d.glob("*.json")):
        try:
            captures.append(Capture.load(p))
        except ValueError as e:  # noqa: PERF203
            raise ValueError(f"malformed manual capture {p.name}: {e}") from e
    return captures
