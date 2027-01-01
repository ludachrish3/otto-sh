"""Which venue the host-contract conformance suite resolves cells in.

Not to be confused with ``otto.testing.conformance``, which asserts that
pluggable BACKEND INTERFACES conform. This tree is about HOST CONTRACTS.

Every knob is a declared harness opt-in, read through
:func:`tests._ambient_env.ambient`, per ``docs/contributing.md`` ("Adding a
harness environment knob"): undeclared, ``tests/conftest.py`` strips the
variable before any reader runs, so a straight ``os.environ`` read here
would return its own default and select the wrong venue in silence. That is
issue #192. ``ambient()`` raises on an undeclared name instead; the
declarations themselves are pinned by
``tests/unit/test_conformance_venue.py``.
"""

from typing import TYPE_CHECKING

from tests._ambient_env import ambient
from tests._fixtures.bed_parts import unix_lab_elements

if TYPE_CHECKING:
    from tests.conformance._resolved import ResolvedCell

HERMETIC = "hermetic"
BED = "bed"
VENUES = (BED, HERMETIC)

UNIX = "unix"
"""The part of the bed selection a bed with only the unix lab's hosts serves."""

GUESTS = "guests"
"""The part that reaches any other host: the Zephyr boards, the BusyBox guests, test4, ubu2404."""

PARTS: "tuple[str, ...]" = (UNIX, GUESTS)

#: The contract modules that run in the bed venue only. Each runs otto's command
#: line against a host of the bed's lab, or draws only the bed's container cells
#: (``tests/conformance/_container_cells.py``), which no hermetic cell is in, so in the
#: hermetic venue ``tests/conformance/conftest.py`` does not collect it at all: an
#: item there could only fail, and a domain excluding every hermetic cell would
#: trip the conftest's empty-domain refusal, which stays as it is for every other
#: module. The relative path contract for a named user is here because a hermetic
#: cell's users are stand-ins with no home of their own for a path to be taken from.
#: ``scripts/gate_scope.py`` routes each to the bed lane alone, and
#: ``tests/unit/scripts/test_gate_scope.py`` holds the two to each other.
BED_ONLY_MODULES: "tuple[str, ...]" = (
    "test_frame_login_contract.py",
    "test_identity_login_contract.py",
    "test_identity_login_library_contract.py",
    "test_identity_login_as_user_contract.py",
    "test_identity_root_refused_contract.py",
    "test_identity_transfer_contract.py",
    "test_identity_transfer_console_contract.py",
    "test_put_placement_contract.py",
    "test_path_home_user_contract.py",
    "test_path_home_user_console_contract.py",
    "test_failure_container_stop_contract.py",
)


def current_venue() -> str:
    """``bed`` when ``OTTO_CONFORMANCE_BED`` is set truthy, else ``hermetic``.

    Reads the environment at call time rather than at import: the root
    conftest's strip runs at import of ``tests/conftest.py``, and a module-level
    constant here would capture whatever survived that, which is a different
    question from what the caller set.
    """
    raw = ambient("OTTO_CONFORMANCE_BED", "")
    return BED if raw.strip().lower() in {"1", "true", "yes"} else HERMETIC


def cell_budget() -> int | None:
    """How many cells to sample. ``None`` means every resolvable cell.

    Default 8 (spec §4). ``all`` means None. Anything else that is not a
    positive integer RAISES -- a typo'd budget must not silently become the
    default, which would make a run that sampled 8 look like a run that
    sampled 200.
    """
    raw = ambient("OTTO_CONFORMANCE_CELLS", "").strip()
    if not raw:
        return 8
    if raw.lower() == "all":
        return None
    if not raw.isdigit() or int(raw) < 1:
        raise ValueError(f"OTTO_CONFORMANCE_CELLS must be a positive integer or 'all', got {raw!r}")
    return int(raw)


def current_part() -> "str | None":
    """The part of the bed selection this run takes: :data:`UNIX`, :data:`GUESTS`, or ``None``.

    ``None`` (``OTTO_CONFORMANCE_PART`` unset) is the whole selection. A part is a
    division of the bed's items, so it needs the bed venue; anything but a part's own name
    RAISES, for the reason :func:`cell_budget` does: a typo that selected everything would
    look like a part that ran the whole bed.
    """
    raw = ambient("OTTO_CONFORMANCE_PART", "").strip()
    if not raw:
        return None
    if raw not in PARTS:
        raise ValueError(f"OTTO_CONFORMANCE_PART must be one of {', '.join(PARTS)}, got {raw!r}")
    if current_venue() != BED:
        raise ValueError(
            f"OTTO_CONFORMANCE_PART={raw} divides the bed's items, and this run's venue is "
            f"{current_venue()}; set OTTO_CONFORMANCE_BED=1 or leave the part unset"
        )
    return raw


def part_of_element(element: str) -> str:
    """The part that owns *element*: :data:`UNIX` for a host of the lab file's unix lab.

    THE ONE DECISION of which part owns a host, read from the lab file by
    :func:`tests._fixtures.bed_parts.unix_lab_elements`, never typed: today test1, test2 and
    test3. Everything else is :data:`GUESTS`, test4 and ubu2404 included. The suite's own
    ownership of an item (``tests/conformance/conftest.py``) and the matrix judge's of an
    element (``scripts/collate_support_matrix.py``, the judge) both call it.

    A container's or the ftp jail's element is in no lab, so it reads as a guest here: a CELL
    is owned by its parent (:func:`part_of_cell`). The judge never meets one, because a record
    of such an element has no profile and the fold drops it, which a part allows.
    """
    return UNIX if element in unix_lab_elements() else GUESTS


def part_of_cell(resolved: "ResolvedCell") -> str:
    """The part that owns a cell: the one that owns the element whose host it reaches.

    A container cell is its parent's (``ResolvedCell.host_element``), and so is the chrooted
    ftp cell; every other cell is its own element's. A leg is its base cell's.
    """
    return part_of_element(resolved.host_element)
