"""The values one ``otto init`` run scaffolds with, and the rules they obey."""

import dataclasses
import re
from pathlib import Path

from typing_extensions import final

from ..models.settings import USER_LAB_SOURCE_NAME_PATTERN
from ..pre_lab_scope import normalize
from ..utils import anchor_path
from .area_dirs import DEFAULT_EMBEDDED_GCOV_DIR, DEFAULT_KMODCOV_DIR
from .errors import InitInputError
from .settings_file import existing_settings_name


@final
@dataclasses.dataclass(frozen=True)
class LabSourceArg:
    """``otto init --lab-source NAME=PATH``: the user lab source to reference, and what it reads."""

    name: str
    path: str
    """The PATH written to the user file; a relative one is anchored to where otto ran."""

    @classmethod
    def parse(cls, text: str, *, cwd: Path) -> "LabSourceArg":
        """Parse ``NAME=PATH``, refusing with :class:`~otto.init.errors.InitInputError`.

        PATH is read as typed at a shell: a relative one is anchored to *cwd*
        through :func:`~otto.utils.anchor_path`, keeping its symlink spelling
        (written as typed, it would anchor to otto's home). ``~`` and absolute
        values are kept as given. A PATH that does not exist is refused.
        """
        name, sep, path = text.partition("=")
        if not sep or not path:
            raise InitInputError(f"{text!r} is not NAME=PATH", field="lab_source")
        if re.fullmatch(USER_LAB_SOURCE_NAME_PATTERN, name) is None:
            raise InitInputError(
                f"{name!r} is not a lab source name: it must match {USER_LAB_SOURCE_NAME_PATTERN}",
                field="lab_source",
            )
        try:
            where = anchor_path(Path(path), cwd)
        except ValueError as e:
            raise InitInputError(str(e), field="lab_source") from e
        # Refused before anything is written: a mistyped PATH must not leave a
        # user entry behind that a retry would then keep.
        if not where.exists():
            raise InitInputError(f"{where} does not exist", field="lab_source")
        if not (path.startswith("~") or Path(path).is_absolute()):
            path = str(where)
        return cls(name=name, path=path)


@final
@dataclasses.dataclass(frozen=True)
class InitConfig:
    """The project root and the values the settings template is filled with.

    Refuses, with :class:`~otto.init.errors.InitInputError` naming the field:

    * ``root`` — *root* is not a directory;
    * ``kmodcov_dir``, ``embedded_gcov_dir`` — the directory does not resolve
      strictly inside *root*. ``pathlib`` silently discards *root* when the directory is
      absolute (``root / "/etc"`` is ``/etc``), a ``../`` value climbs back
      out, and ``"."`` / ``""`` collapse onto *root* itself, which would
      export into the project root and drop the consumer starter beside the
      project root. All are refused before any file is written.
    * ``lab_source`` — given with ``inline_hosts``: a user lab source replaces the
      example lab area that ``inline_hosts`` shapes.

    A *name* with no letter or digit is accepted here, as it always was: its
    :attr:`option_prefix` is empty, which only the areas that write prefixed
    names refuse (:meth:`require_option_prefix`).

    Build one with :meth:`for_project` to get ``otto init``'s defaults.
    """

    root: Path
    name: str
    version: str
    kmodcov_dir: str = DEFAULT_KMODCOV_DIR
    """Where the kmodcov area vendors the otto_kmodcov library, relative to *root*."""
    embedded_gcov_dir: str = DEFAULT_EMBEDDED_GCOV_DIR
    """Where the embedded-gcov area writes the runtime patch, relative to *root*."""
    inline_hosts: bool = False
    """Write the lab area as one lab.json (mode 0o600) whose hosts are inline, and the
    settings' [inventory]/[creds] tables commented out. The default, False, is the
    three-file area."""
    lab_source: LabSourceArg | None = None
    """The user lab source the settings reference instead of the example ``lab_data`` source;
    ``None`` scaffolds the example."""

    def __post_init__(self) -> None:
        if not self.root.is_dir():
            raise InitInputError(f"{self.root} is not a directory", field="root")
        if self.lab_source is not None and self.inline_hosts:
            raise InitInputError(
                "a user lab source replaces the example lab area that inline hosts shape; "
                "give one or the other",
                field="lab_source",
            )
        self._require_inside_root("kmodcov_dir", self.kmodcov_dir)
        self._require_inside_root("embedded_gcov_dir", self.embedded_gcov_dir)

    def _require_inside_root(self, field: str, value: str) -> None:
        """Refuse *value*, held by directory field *field*, unless strictly inside *root*."""
        resolved = (self.root / value).resolve()
        if self.root.resolve() not in resolved.parents:
            raise InitInputError(
                f"{value!r} must be a relative path strictly inside the project root "
                f"({self.root}); it resolves to {resolved}",
                field=field,
            )

    @classmethod
    def for_project(
        cls,
        root: Path,
        *,
        name: str = "",
        version: str = "0.1.0",
        kmodcov_dir: str = DEFAULT_KMODCOV_DIR,
        embedded_gcov_dir: str = DEFAULT_EMBEDDED_GCOV_DIR,
        inline_hosts: bool = False,
        lab_source: LabSourceArg | None = None,
    ) -> "InitConfig":
        """Build the config ``otto init`` uses for *root* (resolved).

        An empty *name* defaults to the existing settings' ``name``, else the
        directory name.
        """
        resolved = Path(root).resolve()
        return cls(
            root=resolved,
            name=name or existing_settings_name(resolved) or resolved.name,
            version=version,
            kmodcov_dir=kmodcov_dir,
            embedded_gcov_dir=embedded_gcov_dir,
            inline_hosts=inline_hosts,
            lab_source=lab_source,
        )

    @property
    def kmodcov_path(self) -> Path:
        """The directory the kmodcov area exports the library into."""
        return self.root / self.kmodcov_dir

    @property
    def embedded_gcov_path(self) -> Path:
        """The directory the embedded-gcov area exports the patch into."""
        return self.root / self.embedded_gcov_dir

    @property
    def module_base(self) -> str:
        """``name`` sanitized into a valid module-name base (``my-project`` -> ``my_project``)."""
        base = re.sub(r"\W", "_", self.name)
        return f"_{base}" if base[:1].isdigit() else base

    @property
    def option_prefix(self) -> str:
        """The scaffold's flag and instruction prefix (``My_Proj 2.0`` -> ``my-proj-2-0``).

        :attr:`module_base` as otto normalises a project name
        (:func:`otto.pre_lab_scope.normalize`), so the scaffold's ``--acme-message``
        and ``acme-smoke`` never collide with another scaffolded project's on one
        ``OTTOPATH``.
        """
        return normalize(self.module_base).strip("-")

    def require_option_prefix(self) -> None:
        """Refuse a *name* whose :attr:`option_prefix` is empty, naming ``name``.

        The scaffolder asks it before it writes an area that spells the prefix
        (the init module, the sample tests): with an empty one every flag and
        instruction name would start with ``-``. Every other area takes such a
        name, as 0.20.0 did.

        Raises:
            InitInputError: *name* has no letter or digit (``field="name"``).
        """
        if not self.option_prefix:
            raise InitInputError(
                f"{self.name!r} has no letter or digit, so it names no flag or instruction",
                field="name",
            )

    @property
    def field_prefix(self) -> str:
        """:attr:`option_prefix` as the start of a Python identifier (``1x`` -> ``_1x``).

        The Python name only: the scaffold spells each field's flag from
        :attr:`option_prefix` (``_1x_message`` is ``--1x-message``).
        """
        field = self.option_prefix.replace("-", "_")
        return f"_{field}" if field[:1].isdigit() else field

    @property
    def init_module(self) -> str:
        """The init module the scaffold writes when the settings declare none."""
        return f"{self.module_base}_instructions"
