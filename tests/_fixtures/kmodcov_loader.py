"""What a versioned guest kernel's module loader does with each version control, as measured.

The version controls (``tests/e2e/cov/test_kmodcov_versions_e2e.py``) load modules
whose symbol versions are wrong on purpose, on a fresh boot of a plain image
(``CONFIG_MODVERSIONS=y``, no forced loading), and assert exactly what is written
here: which loads succeed, whether the forced-module taint is set, and every
kernel-log line the loader prints, nothing more. Each row was measured on the plain
images, one boot per case: 2.6.16 (both word sizes), 2.6.25 and 2.6.32 by hand, and
3.13, 4.4, 5.4, 5.15 (both word sizes) and 6.17 on the probe images
(``tests/unit/test_kmodcov_loader_table.py`` pins them).

The lines are templates: ``{M}`` the consumer, ``{S}`` the symbol whose entry the
control damaged, ``{L}`` the loader's layout symbol (``struct_module`` before 2.6.30,
``module_layout`` from it), ``{LIB}`` the library, and ``{T}`` each library export the
consumer takes, one line per symbol (:func:`expected_loads`).

Before 2.6.32 the loader prints a missing version once per boot and only while the
kernel is not yet tainted, which is why each control boots its own guest.
"""

import dataclasses
import re

NO_TABLE = "no-version-table"
"""The consumer with no ``__versions`` table (nor the extended ones) at all."""
ONE_ENTRY_MISSING = "one-entry-missing"
"""The consumer whose table lacks the entry for one library symbol."""
WRONG_CRC = "wrong-crc"
"""The consumer whose entry for one library symbol carries a CRC the library does not export."""
LIBRARY_WITHOUT_EXPORT_CRCS = "library-without-export-crcs"
"""The library with no export CRC table, then the cell's own consumer."""

CONTROLS = (NO_TABLE, ONE_ENTRY_MISSING, WRONG_CRC, LIBRARY_WITHOUT_EXPORT_CRCS)

CONSUMER = "{M}"
LIBRARY = "{LIB}"


@dataclasses.dataclass(frozen=True)
class Load:
    """One ``insmod`` a control makes, in order, and what the loader does with it."""

    module: str
    """:data:`CONSUMER` or :data:`LIBRARY`."""
    loads: bool
    lines: "tuple[str, ...]" = ()
    """Every kernel-log line the loader prints for this load, as templates."""


@dataclasses.dataclass(frozen=True)
class LoaderOutcome:
    """A control on one kernel: its loads, and whether the forced-module taint is set after."""

    loads: "tuple[Load, ...]"
    forced: bool


_REFUSED_FOR_A_WRONG_CRC = LoaderOutcome(
    (
        Load(
            CONSUMER,
            False,
            ("{M}: disagrees about version of symbol {S}", "{M}: Unknown symbol {S}"),
        ),
    ),
    forced=False,
)

_OLD = {
    NO_TABLE: LoaderOutcome(
        (Load(CONSUMER, True, ('{M}: no version for "{L}" found: kernel tainted.',)),),
        forced=True,
    ),
    ONE_ENTRY_MISSING: LoaderOutcome(
        (Load(CONSUMER, True, ('{M}: no version for "{S}" found: kernel tainted.',)),),
        forced=True,
    ),
    WRONG_CRC: _REFUSED_FOR_A_WRONG_CRC,
    LIBRARY_WITHOUT_EXPORT_CRCS: LoaderOutcome(
        (
            Load(LIBRARY, True, ("{LIB}: No versions for exported symbols. Tainting kernel.",)),
            Load(CONSUMER, True),
        ),
        forced=True,
    ),
}
"""2.6.16 and 2.6.25: what lacks a version loads, and the kernel is tainted."""

_REFUSED_WITHOUT_EXPORT_CRCS = LoaderOutcome(
    (Load(LIBRARY, False), Load(CONSUMER, False, ("{M}: Unknown symbol {T}",))),
    forced=False,
)

_STRICT = {
    NO_TABLE: LoaderOutcome((Load(CONSUMER, False),), forced=False),
    ONE_ENTRY_MISSING: LoaderOutcome(
        (Load(CONSUMER, False, ("{M}: no symbol version for {S}", "{M}: Unknown symbol {S}")),),
        forced=False,
    ),
    WRONG_CRC: _REFUSED_FOR_A_WRONG_CRC,
    LIBRARY_WITHOUT_EXPORT_CRCS: _REFUSED_WITHOUT_EXPORT_CRCS,
}
"""2.6.32 to 4.4: every control is refused; no table and no export CRCs without a line."""

_LENIENT = {
    **_STRICT,
    ONE_ENTRY_MISSING: LoaderOutcome(
        (Load(CONSUMER, True, ("{M}: no symbol version for {S}",)),), forced=False
    ),
}
"""5.4 on: as 2.6.32, but a missing entry is warned about once and the module loads."""

LOADER_ON_VERSIONED: "dict[str, dict[str, LoaderOutcome]]" = {
    "2.6.16": _OLD,
    "2.6.25": _OLD,
    "2.6.32": _STRICT,
    "3.13": _STRICT,
    "4.4": _STRICT,
    "5.4": _LENIENT,
    "5.15": _LENIENT,
    "6.17": _LENIENT,
}
"""Each measured kernel series' loader, by control."""


def series_of(release: str) -> str:
    """The kernel series of *release*: ``2.6.16`` for 2.6, ``5.15`` after it."""
    return ".".join(release.split(".")[: 3 if release.startswith("2.") else 2])


def loader_outcome(release: str, control: str) -> LoaderOutcome:
    """What the loader of the kernel *release* measured for *control*; a KeyError if unmeasured."""
    series = series_of(release)
    if series not in LOADER_ON_VERSIONED:
        raise KeyError(
            f"no loader measured for {release} (series {series}); measured: "
            + ", ".join(LOADER_ON_VERSIONED)
        )
    return LOADER_ON_VERSIONED[series][control]


def expected_loads(
    outcome: LoaderOutcome,
    *,
    module: str,
    symbol: str,
    layout: str,
    library: str,
    taken: "tuple[str, ...] | list[str]",
) -> "list[tuple[str, bool, list[str]]]":
    """Each load of *outcome* as ``(module, loads, lines)``, the templates filled in.

    A line naming ``{T}`` becomes one line per symbol of *taken*, in the order given.
    """
    values = {"M": module, "S": symbol, "L": layout, "LIB": library}
    loads = []
    for load in outcome.loads:
        lines: "list[str]" = []
        for template in load.lines:
            if "{T}" in template:
                lines.extend(template.format(**values, T=t) for t in taken)
            else:
                lines.append(template.format(**values))
        loads.append((load.module.format(**values), load.loads, lines))
    return loads


FINIT_MODULE_FROM = (3, 8)
"""The first kernel with the ``finit_module`` system call."""

TRIES_FINIT_MODULE_FIRST = {
    # modutils/modutils.c bb_init_module: init_module only.
    "1.21.1": False,
    # modutils/modutils.c bb_init_module: finit_module first, then, on ANY failure
    # ("if (rc == 0) return rc;"), init_module with the file read into memory.
    "1.35.0": True,
}
"""Whether the guest's BusyBox ``insmod`` tries ``finit_module`` first, by BusyBox version."""


def insmod_attempts(busybox: str, release: str) -> int:
    """How many times a refused ``insmod`` asks the kernel to load the module.

    Each attempt prints the loader's lines again: twice where BusyBox tries
    ``finit_module`` first and the kernel has it (a kernel without it answers
    ENOSYS before the loader runs); once otherwise. A load that succeeds is one attempt.
    """
    if busybox not in TRIES_FINIT_MODULE_FIRST:
        raise KeyError(
            f"no recorded insmod for BusyBox {busybox}; recorded: {list(TRIES_FINIT_MODULE_FIRST)}"
        )
    major, minor = (int(x) for x in release.split(".")[:2])
    return 2 if TRIES_FINIT_MODULE_FIRST[busybox] and (major, minor) >= FINIT_MODULE_FROM else 1


def load_plan(
    loads: "list[tuple[str, bool, list[str]]]", *, library: str, attempts: int
) -> "list[tuple[str, bool, list[str]]]":
    """The ``insmod``s a control makes, in order, with every line each prints.

    A consumer control loads the cell's own library first, which loads cleanly; a
    refused load prints its lines once per attempt (:func:`insmod_attempts`).
    """
    # Decided by the outcome's own first load: the no-export-CRC control loads its own bare library.
    plan = [] if loads and loads[0][0] == library else [(library, True, [])]
    for module, loads_cleanly, lines in loads:
        plan.append((module, loads_cleanly, lines if loads_cleanly else lines * attempts))
    return plan


INSMOD_REFUSAL_WORDING: "dict[str, dict[str, str]]" = {
    # Measured on the plain guests (bed runs of the version controls and the
    # other-family control), as insmod printed them after "can't insert '<file>': ".
    "1.35.0": {
        "ENOEXEC": "invalid module format",
        "ENOENT": "unknown symbol in module, or unknown parameter",
        "EINVAL": "Invalid argument",
    },
    "1.21.1": {
        "ENOEXEC": "invalid module format",
        "ENOENT": "unknown symbol in module or invalid parameter",
        "EINVAL": "invalid parameter",
    },
}
"""How the guest's BusyBox ``insmod`` names a refusal, by BusyBox version and errno."""


def insmod_refusal_wording(busybox: str, errno: str) -> str:
    """What ``insmod`` prints for a refusal with *errno*; a KeyError for an unmeasured pair."""
    wordings = INSMOD_REFUSAL_WORDING.get(busybox)
    if wordings is None or errno not in wordings:
        raise KeyError(f"no measured insmod wording for BusyBox {busybox} and {errno}")
    return wordings[errno]


_INSMOD_REFUSAL = re.compile(r"^insmod: can't insert '[^']*': (.*)$", re.MULTILINE)


def insmod_refusal_reason(output: str) -> str:
    """The whole reason BusyBox's ``insmod`` gave, after ``insmod: can't insert '<path>': ``."""
    match = _INSMOD_REFUSAL.search(output)
    assert match is not None, f"no \"insmod: can't insert '<path>': <reason>\" line in {output!r}"
    return match.group(1).rstrip()


def insmod_refused_with(output: str, busybox: str, errno: str) -> bool:
    """Whether *output* gives exactly the reason *busybox* prints for *errno*.

    Compared whole: 1.21.1's EINVAL reason is the end of its ENOENT one.
    """
    return insmod_refusal_reason(output) == insmod_refusal_wording(busybox, errno)


def refusal_errno(release: str, lines: "list[str] | tuple[str, ...]") -> str:
    """The errno the loader refuses a version control with, from the kernel and its lines.

    A refusal with no line of its own is the module's format (no version table, no
    export CRCs): ENOEXEC. Up to 2.6.32 any unresolved symbol is ENOENT, a version
    fault included; from 3.13 a version fault (``disagrees``, ``no symbol version``) is
    EINVAL and a symbol nothing exports ENOENT.

    For the version controls only, whose refusals never mix the two: the kernel
    returns the errno of the last symbol that failed, so a refusal for both kinds
    (the other compiler family's control) may be either.
    """
    if not lines:
        return "ENOEXEC"
    major, minor = (int(x) for x in release.split(".")[:2])
    version_fault = any(
        "disagrees about version of symbol" in line or "no symbol version for" in line
        for line in lines
    )
    return "EINVAL" if (major, minor) >= (3, 0) and version_fault else "ENOENT"


def positive_loads(
    plan: "list[tuple[str, bool, list[str]]]", *, library: str, consumer: str, forced: bool
) -> "tuple[str, ...]":
    """The cell's undamaged modules to load after the control, on the same boot, in order.

    Only where the control ended in a refusal on an untainted kernel: then they must
    load with no line, which shows the refusal was the damage's and not the module's or
    the guest's. The consumer alone where the cell's own library is resident; the
    library first where the control's bare one was refused. Nothing where the
    defective module loaded or the kernel is force-tainted.
    """
    if forced or not plan or plan[-1][1]:
        return ()
    library_resident = any(module == library and loaded for module, loaded, _ in plan)
    return (consumer,) if library_resident else (library, consumer)
