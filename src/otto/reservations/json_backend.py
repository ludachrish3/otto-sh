"""JSON-file reservation backend — reference implementation and test double.

Intended for two audiences:

1. **Small teams with no scheduler** who just want to hand-edit a JSON file
   committed to the project's git repository (or kept on a shared volume)
   that lists who holds which resources.
2. **Tests** — unit and integration tests construct fixture JSON files and
   point the ``"json"`` reservation backend at them.

File format (``version: 1``)::

    {
        "version": 1,
        "reservations": [
            {"user": "alice", "resources": ["rack3-psu"], "expires": "2035-01-01T00:00:00Z"},
            {"user": "bob", "resources": ["rack4-psu"]},
        ],
    }

* ``reservations`` is a list so one user may appear multiple times (useful
  when merging reservations from multiple sources).
* ``expires`` is optional; past-dated entries are silently ignored.
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import ConfigDict, ValidationError, ValidationInfo, field_validator
from typing_extensions import final, override

from ..models.base import OttoModel, compact_validation_error
from ..utils import anchor_path
from .base import ReservationBackendBase
from .check import ReservationBackendError
from .protocol import Reservation

# Deferred: these models live in otto.models.settings, which subclasses
# pydantic_settings.BaseSettings and so drags pydantic_settings + dotenv (26
# modules) onto `otto reservation --help`, where no reservation file is ever
# read (import budget). _load() imports them when it actually parses one.
if TYPE_CHECKING:
    from collections.abc import Collection, Iterable

    from ..models.settings import ReservationEntry, ReservationFile
    from ..registry import Configured
    from .registry import ReservationEnv


@final
class JsonReservationConfig(OttoModel):
    """The json backend's ``[reservations.json]`` sub-table: the reservation file."""

    model_config = ConfigDict(frozen=True)

    path: Path
    """The reservation file; a relative path anchors to the project root; ``~`` is expanded."""

    @field_validator("path", mode="before")
    @classmethod
    def _not_empty(cls, value: object) -> object:
        """Refuse an empty string, which would otherwise read as the project root."""
        if value == "":
            raise ValueError("must name the reservation file")
        return value

    @field_validator("path", mode="after")
    @classmethod
    def _anchor(cls, value: Path, info: ValidationInfo) -> Path:
        """Anchor a relative path to the env's ``project_root`` when prepared with one."""
        env = (info.context or {}).get("env")
        return anchor_path(value, env.project_root, quote=False) if env is not None else value


@final
class _JsonReservationBackend(ReservationBackendBase):
    """Read reservations from a JSON file on disk, and release them.

    Implements the optional
    :class:`~otto.reservations.protocol.SupportsResourceHolders` capability
    (``holders``) as well as the required contract: the whole file is on
    disk, so the inverted "who holds this resource?" query is a scan away.
    It also implements :class:`~otto.reservations.protocol.SupportsRelease`
    (``release``), rewriting the file without the released bookings.

    Parameters
    ----------
    url : str | None
        Kept on the base as ``self.url`` and otherwise ignored: the file is
        the whole backend.
    path : Path
        Location of the reservation file on disk.  Required.
    username : str | None
        The identity otto resolved for this invocation, forwarded to the base
        class so :attr:`~otto.reservations.ReservationBackendBase.reservations`
        has someone to query for.
    """

    def __init__(
        self,
        url: "str | None" = None,
        *,
        path: Path,
        username: "str | None" = None,
    ) -> None:
        super().__init__(url=url, username=username)
        self._path = Path(path)

    @override
    def backend_name(self) -> str:
        """Return the registry key for this backend (``"json"``)."""
        return "json"

    @override
    def fetch_reservations(
        self,
        username: str,
        *,
        start: "datetime | None" = None,
        end: "datetime | None" = None,
    ) -> "list[Reservation]":
        """Return *username*'s reservations overlapping the window.

        The JSON format records only ``expires``, so ``start`` is always
        ``None`` and an entry without ``expires`` yields ``end=None``.

        Raises
        ------
        ReservationBackendError
            If the file cannot be read or contains malformed data.
        """
        return [r for r in self._all_reservations(start, end) if r.user == username]

    def holders(self, resource: str) -> "list[Reservation]":
        """Return every reservation currently covering *resource*, any user.

        Raises
        ------
        ReservationBackendError
            If the file cannot be read or contains malformed data.
        """
        return [r for r in self._all_reservations(None, None) if r.resource == resource]

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _all_reservations(
        self,
        start: "datetime | None",
        end: "datetime | None",  # noqa: ARG002 — see below: a file entry has no start, so only the window's LOWER bound can exclude it
    ) -> "list[Reservation]":
        """Every entry in the file overlapping ``[start, end]``, flattened per resource."""
        window_start = start if start is not None else datetime.now(tz=timezone.utc)
        rows: list[Reservation] = []
        for entry in self._load().reservations:
            if _overlaps(entry, window_start):
                rows.extend(_rows(entry, entry.resources))
        return rows

    def release(
        self, username: str, *, resources: "Collection[str] | None" = None
    ) -> "list[Reservation]":
        """Remove *username*'s active bookings from the file; return the rows removed.

        Implements :class:`~otto.reservations.protocol.SupportsRelease`. An
        entry keeps the resources not released and is dropped once it has
        none; expired entries and other users' entries are kept. The edit
        reads the same validated model the queries read and writes it back
        under :func:`otto.utils.locked_beside`, held across the read and the
        write, so two releases at once both land. The file is replaced
        atomically at its real path (through a symlink, the shared target is
        edited), and not at all when nothing was released.

        Raises
        ------
        ReservationBackendError
            If the file cannot be read, is malformed, or cannot be written.
        """
        from ..utils import locked_beside

        try:
            with locked_beside(self._path):
                return self._release_locked(username, resources)
        except OSError as e:  # the lock file; read and write errors are mapped inside
            raise ReservationBackendError(
                f"Failed to lock reservation file {self._path}: {e}"
            ) from e

    def _release_locked(
        self, username: str, resources: "Collection[str] | None"
    ) -> "list[Reservation]":
        """:meth:`release`'s read-edit-write, called with the file's lock held."""
        parsed = self._load()
        now = datetime.now(tz=timezone.utc)
        wanted = None if resources is None else set(resources)
        released: list[Reservation] = []
        kept: list[ReservationEntry] = []
        for entry in parsed.reservations:
            gone = (
                [res for res in entry.resources if wanted is None or res in wanted]
                if entry.user == username and _overlaps(entry, now)
                else []
            )
            if not gone:
                kept.append(entry)
                continue
            released.extend(_rows(entry, gone))
            remaining = [res for res in entry.resources if res not in gone]
            if remaining:
                kept.append(entry.model_copy(update={"resources": remaining}))
        if released:
            self._write(parsed.model_copy(update={"reservations": kept}))
        return released

    def _load(self) -> "ReservationFile":
        """Read and validate the file: the one parse both the queries and release use."""
        from ..models.settings import ReservationFile

        try:
            text = self._path.read_text()
        except OSError as e:
            raise ReservationBackendError(
                f"Failed to read reservation file {self._path}: {e}"
            ) from e
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise ReservationBackendError(
                f"Malformed JSON in reservation file {self._path}: {e}"
            ) from e
        try:
            return ReservationFile.model_validate(data)
        except ValidationError as e:
            raise ReservationBackendError(
                f"Invalid reservation file {self._path}: {compact_validation_error(e)}"
            ) from e

    def _write(self, content: "ReservationFile") -> None:
        """Replace the file with *content* atomically, keeping its mode (at a symlink's target).

        Fields the file left out stay out (``exclude_unset``): an entry
        written without ``expires`` is written back without it.
        """
        from ..utils import atomic_write_bytes

        payload = json.dumps(content.model_dump(mode="json", exclude_unset=True), indent=2) + "\n"
        try:
            atomic_write_bytes(self._path, payload.encode(), preserve=self._path.stat())
        except OSError as e:
            raise ReservationBackendError(
                f"Failed to write reservation file {self._path}: {e}"
            ) from e


def _overlaps(entry: "ReservationEntry", window_start: datetime) -> bool:
    """Whether a file entry is still active at *window_start* — the file's one liveness rule.

    A file entry has no start, so it overlaps unless it ended before the
    window opened. ``expires is None`` is open-ended and always overlaps.
    This is the OVERLAP predicate, not containment: an entry expiring after
    *window_start* is active during the window however early it began. Both
    the queries and :meth:`_JsonReservationBackend.release` read it, so what
    ``release`` frees is exactly what ``fetch_reservations`` reported held.
    """
    return entry.expires is None or entry.expires > window_start


def _rows(entry: "ReservationEntry", resources: "Iterable[str]") -> "list[Reservation]":
    """One :class:`Reservation` per resource of a file entry."""
    return [
        Reservation(user=str(entry.user), resource=str(resource), start=None, end=entry.expires)
        for resource in resources
    ]


def _json_reservations(
    c: "Configured[JsonReservationConfig, ReservationEnv]",
) -> _JsonReservationBackend:
    """Build the json backend from its prepared sub-table."""
    return _JsonReservationBackend(c.env.url, path=c.config.path, username=c.env.username)
