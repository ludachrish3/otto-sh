"""The values one ``otto init`` run scaffolds with, and the rules they obey."""

import dataclasses
import re
from pathlib import Path

from typing_extensions import final

from ..pre_lab_scope import normalize
from .area_dirs import DEFAULT_EMBEDDED_GCOV_DIR, DEFAULT_KMODCOV_DIR
from .errors import InitInputError
from .settings_file import existing_settings_name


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

    def __post_init__(self) -> None:
        if not self.root.is_dir():
            raise InitInputError(f"{self.root} is not a directory", field="root")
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
