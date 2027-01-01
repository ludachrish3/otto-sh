"""Guards on the committed ``{surface} x {profile}`` support matrix (spec §5).

TWO JOBS. The first is that the committed artifact agrees with the tree: every
conformance contract has a row, every ``userland`` the bed labs resolve to has
a column, and the grid names nothing the tree does not declare.

The second is the one the item exists for, and it is asserted by INJECTION
rather than by inspection: a ``measured-ok`` cell that omits its positive
control, a ``not-observable`` cell that omits its probe, a ``measured-ok``
that hides the elements it could not measure -- each is written into a copy of
the real artifact and the SCHEMA is required to reject it. The rejection has
to come from the schema and not from Python, because §5 wants a hand-edit of
the JSON to fail, and a hand-editor does not run this file.

**EVERY REJECTION TEST NAMES THE CONSTRAINT IT MEANS.** A bare "some error was
raised" would pass on an unrelated defect in the injected fixture -- the same
reason ``.ruff.toml``'s ``raises-extend-require-match-for`` forces a ``match=``
on every ``*ValidationError``. And the rejections are backed by
:func:`test_a_fully_evidenced_measured_ok_cell_is_accepted` and its
``not-observable`` twin: a schema that rejected EVERYTHING would satisfy every
negative test in this file and nothing else here would notice.
"""

import ast
import asyncio
import contextlib
import copy
import dataclasses
import datetime as dt
import errno
import itertools
import json
import logging
import os
import re
import shlex
import subprocess
import sys
import uuid
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from jsonschema import Draft202012Validator

from otto.host.command_frame import BashFrame, SessionMarkers
from otto.host.embedded_host import EmbeddedHost
from otto.host.errors import UnsupportedOptionError, UntypableCommandError, terminal_refusal
from otto.host.host import BaseHost, ShellCommand, output_log_prefix
from otto.host.limitation import Limitation
from otto.host.session import _SESSION_ID_LEN, ShellSession
from otto.host.transfer import (
    TRANSFER_BACKENDS,
    ProgressGranularity,
    aggregate_transfer,
)
from otto.host.unix_host import UnixHost
from otto.logger.mode import LogMode
from otto.logger.relay import log_lines
from otto.result import CommandResult, Result, Results
from otto.utils import Status
from scripts import collate_support_matrix as _collator
from scripts.check_matrix_downgrades import (
    BLOCKING,
    lost_elements,
    new_broken,
    transitions,
)
from scripts.check_matrix_downgrades import main as gate_main
from scripts.collate_support_matrix import (
    BED,
    FAILURE_SUMMARY_LIMIT,
    collate,
    part_blockers,
    report,
)
from scripts.collate_support_matrix import main as collate_main
from scripts.render_support_matrix import (
    _UNINTERPRETED,
    _UNWATCHED_STATES,
    AXIS_PHRASE,
    COMMAND_CONTRACTS_DIR,
    COMMAND_PAGES,
    ENTRY_VOICE,
    FAMILIES_PAGE_PATH,
    FAMILY_BLURB,
    HOST_KIND_GLOSS,
    HOST_KIND_VOICE,
    KNOWN_GAPS_HEADING,
    PAGE_PATH,
    VOICE,
    NotChecked,
    Promise,
    _arm_matching,
    _domain_of,
    _domain_rule,
    _failure_words,
    _predicted_words,
    _suite_cells,
    _through_a_proxied_login,
    axes_mismatch,
    branch_capability,
    code_spans,
    collected_cells,
    contract_rows,
    declared_limitations,
    defect_mark,
    entry_capability,
    has_command_pages,
    meaning,
    narrowing_mismatch,
    not_checked,
    not_checked_notes,
    profile_family,
    promise_mismatch,
    promise_of,
    reader_narrowed,
    render,
    render_command_contracts,
    render_families,
    split_of,
)
from scripts.render_support_matrix import main as render_main
from tests._ambient_env import ambient_opt_ins
from tests._fixtures.app_shells import RunAnsweredShell
from tests._fixtures.conformance_child import conformance_child_env
from tests._fixtures.docs_conf import assert_conf_renders
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.profiles import Cell
from tests._fixtures.support_matrix import (
    CELL_FIXTURE,
    CONFORMANCE_ROOT,
    MATRIX_PATH,
    SCHEMA_PATH,
    SURFACES,
    CellCoverage,
    acceptable_controls,
    build_matrix,
    cell_coverage,
    cell_outcome_errors,
    collect_conformance_nodeids,
    discover_contracts,
    discover_profiles,
    element_accounting_errors,
    positive_control_errors,
)
from tests._fixtures.witness_shell import RUNNING, STARTED_TOKEN, STOPPED, without_ignoring
from tests.conformance import _entry, _obligations, _options, _output_cases, _terminals
from tests.conformance import conftest as conformance_conftest
from tests.conformance import test_answer_backreference_contract as _answer_backreference_contract
from tests.conformance import test_answer_contract as _answer_contract
from tests.conformance import test_answer_expect_contract as _answer_expect_contract
from tests.conformance import test_answer_traced_at_open_contract as _answer_traced_at_open_contract
from tests.conformance import test_answer_traced_contract as _answer_traced_contract
from tests.conformance import test_cancel_contract as _cancel_contract
from tests.conformance import test_concurrency_contract as _concurrency_contract
from tests.conformance import test_dry_run_contract as _dry_run_contract
from tests.conformance import test_exec_contract as _exec_contract
from tests.conformance import test_failure_container_stop_contract as _container_stop_contract
from tests.conformance import test_failure_long_exec_contract as _long_exec_contract
from tests.conformance import test_frame_app_shell_contract as _frame_app_shell_contract
from tests.conformance import test_frame_contract as _frame_contract
from tests.conformance import test_frame_identity_contract as _frame_identity_contract
from tests.conformance import test_frame_session_contract as _frame_session_contract
from tests.conformance import test_identity_command_contract as _identity_command_contract
from tests.conformance import test_identity_root_refused_contract as _identity_root_refused_contract
from tests.conformance import test_input_contract as _input_contract
from tests.conformance import test_log_contract as _log_contract
from tests.conformance import test_options_contract as _options_contract
from tests.conformance import test_output_contract as _output_contract
from tests.conformance import test_path_contract as _path_contract
from tests.conformance import test_path_home_contract as _path_home_contract
from tests.conformance import test_progress_contract as _progress_contract
from tests.conformance import test_signal_contract as _signal_contract
from tests.conformance import test_state_contract as _state_contract
from tests.conformance import test_stdin_contract as _stdin_contract
from tests.conformance import test_terminal_contract as _terminal_contract
from tests.conformance import test_timeout_contract as _timeout_contract
from tests.conformance import test_transfer_contract as _transfer_contract
from tests.conformance._bed import bed_space
from tests.conformance._container_cells import CONTAINER_CELLS
from tests.conformance._controls import (
    CONTROL_MARK,
    discover_controls,
    positive_control_for,
    remove_command,
    remove_landed,
)
from tests.conformance._entry import (
    CONTAINER,
    DECLARABLE_ENTRIES,
    EXEC,
    LOCAL_FAMILY,
    LOGIN,
    RUN,
    entries_declared,
    space_for,
    with_entry,
)
from tests.conformance._evidence import (
    evidence_errors,
    header_errors,
    manifest_header,
    planned_entry,
    read_manifest,
    record_errors,
    write_manifest,
)
from tests.conformance._halves import md5_of as md5_of_bytes
from tests.conformance._log import logged_lines
from tests.conformance._obligations import items_of, row_of
from tests.conformance._observable import (
    OBSERVABLE_MARK,
    discover_observables,
    render_observable,
)
from tests.conformance._observation import (
    CONTROL,
    DOMAIN_EXCLUSION,
    ERROR,
    FAILED,
    NOT_RUN,
    OBSERVATIONS_ENV_VAR,
    PASSED,
    RECORD_SUMMARY_LIMIT,
    RUN_ENV_VAR,
    SKIPPED,
    XFAILED,
    XPASSED,
    exclusion_record,
    failure_summary,
    is_evidential,
    observation_record,
    observations_dir,
    outcome_of,
    profile_for,
    read_records,
    record_filename,
    surface_for,
    write_record,
)
from tests.conformance._parts import parts_failed
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label, kind_of_label
from tests.conformance._spaces import space_of
from tests.conformance._venue import BED_ONLY_MODULES, part_of_element
from tests.conformance._vocabulary import POSIX, vocabulary_for
from tests.conformance._witness import fake_witnesses
from tests.conformance.test_transfer_contract import _MODE as _TRANSFER_MODE
from tests.conformance.test_transfer_contract import _PAYLOAD

pytestmark = pytest.mark.interpreter_agnostic


def _fabricated_cell(element: str, term: str, transfer: str, *, kind: str) -> ResolvedCell:
    """A cell that names an element without standing anything up.

    Every guard below is about what a record SAYS, so a real host would add
    minutes of machinery to prove nothing extra. The opener is deliberately
    inert: any test that called it would be testing the venue, not the record.
    """
    return ResolvedCell(
        cell=Cell(element, term, transfer),
        kind=kind,
        open_host=lambda: None,
        remote_scratch=None,
        vocabulary=POSIX,
    )


COLLATOR_PATH = CHECKOUT_ROOT / "scripts" / "collate_support_matrix.py"
DOWNGRADE_GATE_PATH = CHECKOUT_ROOT / "scripts" / "check_matrix_downgrades.py"
RENDERER_PATH = CHECKOUT_ROOT / "scripts" / "render_support_matrix.py"
"""The collate step: the ONLY writer of a ``measured-*`` verdict (spec §5)."""

GAP_REGISTRY_PATH = CHECKOUT_ROOT / "src" / "otto" / "host" / "userland.py"
"""The ONE other file spelling ``measured-broken``, for a DIFFERENT artifact.

otto's gap registry has its own two-state vocabulary rendered into
``docs/architecture/subsystems/busybox-support.md``. Allow-listed by name
rather than excluded by scope, so the collision stays visible -- see
``test_the_gap_registry_uses_the_same_two_status_words_for_a_different_artifact``.
"""

KMODCOV_FIXTURE_PATH = CHECKOUT_ROOT / "tests" / "_fixtures" / "kmodcov_matrix.py"
KMODCOV_COLLATOR_PATH = CHECKOUT_ROOT / "scripts" / "collate_kmodcov_matrix.py"
KMODCOV_RENDERER_PATH = CHECKOUT_ROOT / "scripts" / "render_kmodcov_matrix.py"
"""The kmodcov compatibility matrix's own three files, sharing this vocabulary.

Its axes fixture, its collate step and its renderer. See the guard below for
why all three are allow-listed.
"""

_VERDICT_LITERALS = ('"measured-ok"', "'measured-ok'", '"measured-broken"', "'measured-broken'")
"""How a verdict is MINTED in python. Shape-only, and that is the point: this
is a guard on the CODE, and it cannot see a hand-edit of the JSON."""

_REGENERATE = (
    "regenerate with: PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -c "
    "'from tests._fixtures.support_matrix import rewrite_matrix_axes; print(rewrite_matrix_axes())'"
)

#: WHERE each fixture below is injected. Not an arbitrary cell: these are the
#: two real non-uniform cells this item was designed around, so the fixtures
#: are the measured splits rather than plausible-looking stand-ins, and the
#: per-element guards below have real element lists to check against.
TRANSFER_X_ZEPHYR37 = ("transfer-roundtrip", "zephyr-3.7")
TIMEOUT_X_ZEPHYR27 = ("timeout", "zephyr-2.7")

#: The third non-uniform cell the fixtures below were designed around, and the
#: one the PER-TRANSPORT breakdown exists for. `bb1161` has exactly two bed
#: cells, and until 2026-08-26 they disagreed: the roundtrip passed over `shell`
#: and xfailed over `nc`, against otto's then-open `nc-transfer` gap. The
#: universal `nc -l -p PORT` listener spelling closed that gap and the re-measure
#: flipped the cell to `measured-ok`, so THIS PAIR NO LONGER NAMES A LIVE SPLIT
#: -- the fixtures keyed on it inject their own, which is what they always did.
#: The profile has one element, so `observed_on` and `not_observable` would say
#: nothing at all about a split; only `observed_cells` can, which is the reason
#: the breakdown exists and is unchanged by the cell going green.
TRANSFER_X_BUSYBOX1161 = ("transfer-roundtrip", "busybox-1.16.1")

#: A cell carrying every field ``measured-ok`` demands, holding the split
#: MEASURED 2026-08-24 from ``test_transfer_contract.applicable_cell`` over the
#: bed space: observable on ``zephyr37_fat``/``zephyr37_lfs``, not on
#: ``zephyr37_nofs``/``zephyr37_llext``. The negative tests below each take
#: this apart in exactly one place, so what they prove is that the removed
#: field is what the schema refused -- not that the shape was unacceptable all
#: along.
COMPLETE_MEASURED_OK = {
    "status": "measured-ok",
    "nodeid": (
        "tests/conformance/test_transfer_contract.py::test_put_get_roundtrip_preserves_content"
    ),
    "venue": "bed",
    "as_of": "2026-08-24",
    "observable": "the bytes read back by get() after put() of a known payload",
    # A REAL control nodeid, parametrized on a cell of an element this fixture
    # says it observed. Every one of those three properties is checked below
    # -- right surface, right element, really collected -- so a plausible
    # stand-in here would make the positive-control guards prove nothing.
    "positive_control": (
        "tests/conformance/test_transfer_contract.py"
        "::test_control_the_roundtrip_comparison_rejects_a_corrupted_byte"
        "[bed-zephyr[zephyr37_fat:telnet:console]]"
    ),
    "observed_on": ["zephyr37_fat", "zephyr37_lfs"],
    # REAL bed cell labels, and the guards below resolve them against the bed
    # space rather than accepting the spelling: an invented label is the same
    # class of defect as the invented positive control this item's own Task 1
    # fixture once carried. Each Zephyr element draws exactly one cell.
    # EVERY PASSING ROUTE CARRIES ITS OWN CONTROL, on its own cell -- the
    # schema requires it there, and the guards below resolve each one against
    # `positive_control_for` joined to that entry's own label. A citation
    # copied from the cell-level field above would name the `fat` control on
    # the `lfs` route, which is the per-element weakening the split retires.
    "observed_cells": [
        {
            "cell_label": "bed-zephyr[zephyr37_fat:telnet:console]",
            "element": "zephyr37_fat",
            "term": "telnet",
            "transfer": "console",
            "outcome": "passed",
            "observable": "the bytes read back by get() after put() of a known payload",
            "positive_control": (
                "tests/conformance/test_transfer_contract.py"
                "::test_control_the_roundtrip_comparison_rejects_a_corrupted_byte"
                "[bed-zephyr[zephyr37_fat:telnet:console]]"
            ),
        },
        {
            "cell_label": "bed-zephyr[zephyr37_lfs:telnet:console]",
            "element": "zephyr37_lfs",
            "term": "telnet",
            "transfer": "console",
            "outcome": "passed",
            "observable": "the bytes read back by get() after put() of a known payload",
            "positive_control": (
                "tests/conformance/test_transfer_contract.py"
                "::test_control_the_roundtrip_comparison_rejects_a_corrupted_byte"
                "[bed-zephyr[zephyr37_lfs:telnet:console]]"
            ),
        },
    ],
    "not_observable": [
        {
            "element": "zephyr37_nofs",
            "probed": "ResolvedCell.remote_scratch",
            "probe_result": "None -- EmbeddedFileSystem reports supports_transfer False",
        },
        {
            "element": "zephyr37_llext",
            "probed": "ResolvedCell.remote_scratch",
            "probe_result": "None -- EmbeddedFileSystem reports supports_transfer False",
        },
    ],
}

#: The ``not-observable`` twin: a whole profile outside a contract's domain.
COMPLETE_NOT_OBSERVABLE = {
    "status": "not-observable",
    "venue": "bed",
    "as_of": "2026-08-24",
    "probed": "test_timeout_contract.applicable_cell over this profile's cells",
    "probe_result": "no cell is in the domain -- no zephyr command can be made to outlive a budget",
    "observed_on": [],
    "observed_cells": [],
    "not_observable": [
        {
            "element": "zephyr27_fat",
            "probed": "test_timeout_contract.applicable_cell",
            "probe_result": "False",
        }
    ],
}


#: The ``measured-broken`` twin, and the case the per-transport breakdown was
#: added for. MEASURED on the bed 2026-08-25: ``bb1161`` moves files fine over
#: ``shell`` and xfails over ``nc``. The aggregate is honestly ``broken`` --
#: an element is ok only if every cell of it passed -- and this fixture is the
#: proof that "broken" is not the same as "cannot transfer at all", which is
#: what a reader takes from the scalar alone.
COMPLETE_MEASURED_BROKEN = {
    "status": "measured-broken",
    "nodeid": (
        "tests/conformance/test_transfer_contract.py::test_put_get_roundtrip_preserves_content"
    ),
    "venue": "bed",
    "as_of": "2026-08-25",
    "observable": "the bytes get() reads back after put() of a known payload",
    "failure_summary": "bed-busybox[bb1161:telnet:nc]: call: expected failure -- otto's gap",
    "observed_on": ["bb1161"],
    # ★ THE ASYMMETRY THAT MAKES THIS FIXTURE THE ONE THAT MATTERS. The `shell`
    # route PASSED, so the page says "you can do this over `shell`" and the
    # entry must name the control that proved the check could go red there.
    # The `nc` route xfailed and names nothing: it claims nothing positive, and
    # it has no passing control record to cite. The pair is what makes the
    # citation field's rule visible: cited where a route passed, absent where not.
    "observed_cells": [
        {
            "cell_label": "bed-busybox[bb1161:telnet:nc]",
            "element": "bb1161",
            "term": "telnet",
            "transfer": "nc",
            "outcome": "xfailed",
            "observable": "the bytes get() reads back over `nc` after put() of a known payload",
        },
        {
            "cell_label": "bed-busybox[bb1161:telnet:shell]",
            "element": "bb1161",
            "term": "telnet",
            "transfer": "shell",
            "outcome": "passed",
            "observable": "the bytes get() reads back over `shell` after put() of a known payload",
            "positive_control": (
                "tests/conformance/test_transfer_contract.py"
                "::test_control_the_roundtrip_comparison_rejects_a_corrupted_byte"
                "[bed-busybox[bb1161:telnet:shell]]"
            ),
        },
    ],
    "not_observable": [],
}


@pytest.fixture(scope="module")
def validator() -> Draft202012Validator:
    """The schema, checked for well-formedness before it is trusted to judge."""
    schema = json.loads(SCHEMA_PATH.read_text())
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


@pytest.fixture(scope="module")
def committed() -> dict:
    """The committed artifact, as it stands on disk."""
    return json.loads(MATRIX_PATH.read_text())


@pytest.fixture(autouse=True)
def no_test_writes_the_committed_families_page():
    """Fail any test in this file that rewrites ``docs/cli/host/families.md``.

    THE TRIPWIRE FOR A DEFECT THIS FILE ALREADY SHIPPED ONCE. ``render_main``
    writes BOTH pages, so a call site that redirects ``--page`` into ``tmp_path``
    and forgets ``--families-page`` regenerates the committed page in the
    developer's working tree — silently erasing the staleness
    :func:`test_the_committed_families_page_is_what_the_tree_would_generate`
    exists to catch, and racing that test across xdist workers.

    Placed here rather than fixed only at the call site because the failure is
    invisible: the guilty test still passes, and the test it disarms passes for
    the wrong reason. The page is RESTORED as well as reported, so one mistake
    does not leave a dirty tree behind it.
    """
    before = FAMILIES_PAGE_PATH.read_bytes()
    yield
    after = FAMILIES_PAGE_PATH.read_bytes()
    if after != before:
        FAMILIES_PAGE_PATH.write_bytes(before)
        pytest.fail(
            f"this test rewrote the committed {FAMILIES_PAGE_PATH.name}; a "
            f"render_main call must redirect --families-page into tmp_path as "
            f"well as --page (the page has been restored)"
        )


def _with_cell(committed: dict, cell: dict, at: "tuple[str, str]") -> "tuple[dict, tuple]":
    """*committed* with the cell at *at* replaced by *cell* -- a real hand-edit.

    Injected into the genuine artifact rather than into a minimal stub, so the
    rejection is proved on the document the guard actually reads.

    Returns the JSON POINTER of the edit alongside it, and every assertion
    below is scoped to that pointer. MEASURED, and it is why the scoping was
    added: with an unscoped check, writing an unrelated bad cell into the real
    artifact turned :func:`test_a_fully_evidenced_measured_ok_cell_is_accepted`
    RED -- a positive control that can fail for a reason it is not about
    invites someone to "fix" it by weakening the schema. The artifact's own
    validity is :func:`test_the_committed_matrix_validates_against_its_schema`'s
    job, and only its.
    """
    edited = copy.deepcopy(committed)
    surface, profile = at
    assert profile in edited["cells"][surface], f"no such cell: {at}"
    edited["cells"][surface][profile] = cell
    return edited, ("cells", surface, profile)


def _messages(validator: Draft202012Validator, document: dict, under: "tuple" = ()) -> "list[str]":
    """Validation messages, optionally only those raised at or below *under*."""
    return [
        error.message
        for error in validator.iter_errors(document)
        if tuple(error.absolute_path)[: len(under)] == under
    ]


def _accepts(validator: Draft202012Validator, injected: "tuple[dict, tuple]") -> None:
    """Assert the injected cell raises nothing. The control for every ``_rejects``."""
    document, under = injected
    assert _messages(validator, document, under) == []


def _rejects(validator: Draft202012Validator, injected: "tuple[dict, tuple]", needle: str) -> None:
    """Assert the injected cell is rejected, and rejected FOR THE STATED REASON."""
    document, under = injected
    messages = _messages(validator, document, under)
    assert messages, "the schema accepted a cell it must reject"
    assert any(needle in message for message in messages), (
        f"rejected, but not for {needle!r}: {messages}"
    )


def _at(errors: "list[str]", at: "tuple[str, str]") -> "list[str]":
    """Only the accounting errors raised AGAINST the injected cell.

    THE SAME SCOPING `_rejects` USES, and for the reason task 1 measured: an
    unscoped assertion turns the positive controls red for an unrelated defect
    elsewhere in the artifact, and a control that can fail for a reason it is
    not about invites someone to "fix" it by weakening the check. The artifact's
    own cleanliness is a separate guard's job, and only its.
    """
    surface, profile = at
    return [error for error in errors if error.startswith(f"cells.{surface}.{profile}:")]


# --------------------------------------------------------------------------
# The artifact agrees with the tree
# --------------------------------------------------------------------------


def test_the_committed_matrix_validates_against_its_schema(validator, committed):
    assert _messages(validator, committed) == []


def test_every_contract_the_tree_declares_has_a_surface_row():
    """Both directions: a contract added, renamed or deleted fails here."""
    declared = set(discover_contracts())
    tabulated = {surface.contract for surface in SURFACES}
    assert declared == tabulated, (
        f"tests/conformance declares {sorted(declared - tabulated)} with no matrix row, "
        f"and the matrix names {sorted(tabulated - declared)} that no longer exists"
    )


def test_no_conformance_contract_declares_its_cell_via_usefixtures():
    """The blind spot in :func:`discover_contracts`, refused rather than risked.

    Discovery reads function SIGNATURES for ``resolved_cell``. A contract that
    requested it through ``@pytest.mark.usefixtures`` would be invisible, and
    an invisible contract is a missing matrix row that looks like a complete
    matrix. Measured 2026-08-24: no module under ``tests/conformance`` contains
    the string at all, so this refuses a spelling nothing uses rather than
    breaking one that does.
    """
    offenders = [
        path.name
        for path in sorted(CONFORMANCE_ROOT.glob("*.py"))
        if "usefixtures" in path.read_text(encoding="utf-8")
    ]
    assert offenders == [], (
        f"{offenders} use `usefixtures`; tests/_fixtures/support_matrix.py discovers "
        f"contracts by their `{CELL_FIXTURE}` PARAMETER and would not see one declared "
        f"that way. Take the fixture as an argument, or teach discovery to read marks."
    )


def test_every_profile_the_tree_resolves_has_a_column(committed):
    declared = {profile.id for profile in discover_profiles()}
    published = {profile["id"] for profile in committed["profiles"]}
    assert declared == published, f"profile axis drifted from the tree; {_REGENERATE}"


def test_each_profile_column_lists_the_elements_it_stands_for(committed):
    """The plural is load-bearing -- a cell aggregates over these."""
    declared = {profile.id: list(profile.elements) for profile in discover_profiles()}
    published = {profile["id"]: profile["elements"] for profile in committed["profiles"]}
    assert declared == published, f"profile membership drifted from the tree; {_REGENERATE}"


def test_the_grid_is_complete_and_names_nothing_undeclared(committed):
    """Every (surface, profile) pair has exactly one cell, and no pair is invented."""
    expected = {
        (surface["id"], profile["id"])
        for surface in committed["surfaces"]
        for profile in committed["profiles"]
    }
    actual = {
        (surface_id, profile_id)
        for surface_id, row in committed["cells"].items()
        for profile_id in row
    }
    assert actual == expected, (
        f"missing cells {sorted(expected - actual)}, "
        f"undeclared cells {sorted(actual - expected)}; {_REGENERATE}"
    )


def test_the_committed_artifact_is_what_the_tree_would_generate(committed):
    """The whole document, axes and grid keys alike, re-derived and compared.

    Verdicts are NOT compared: collation writes those, and re-deriving them
    here would make the guard a copy of the collator.
    """
    rebuilt = build_matrix(existing=committed)
    assert rebuilt == committed, f"the artifact no longer matches the tree; {_REGENERATE}"


def test_the_committed_families_page_is_what_the_tree_would_generate():
    """The host-families page, re-rendered from the tree and compared byte for byte.

    The sibling above pins the JSON artifact, which is written by a run. This
    pins a PAGE, which is written by the declarations on the host classes —
    committed precisely so a reader of the repository sees the promises without
    building the docs, which only works while the two agree. Mirrors what
    ``render_support_matrix --check`` reports, so the failure a developer sees
    here is the failure CI sees there.
    """
    assert FAMILIES_PAGE_PATH.read_text(encoding="utf-8") == render_families(), (
        f"{FAMILIES_PAGE_PATH} is stale; re-run "
        f"`uv run python -m scripts.render_support_matrix` and commit the page"
    )


def _rendered_into(tmp_path, committed) -> "tuple[Path, Path, Path]":
    """A matrix, a matrix page and a families page, all under *tmp_path*."""
    matrix = tmp_path / "support_matrix.json"
    matrix.write_text(json.dumps(committed, indent=2) + "\n", encoding="utf-8")
    return matrix, tmp_path / "support-matrix.md", tmp_path / "families.md"


def test_main_writes_the_families_page_it_was_pointed_at(tmp_path, committed):
    """``main`` writes BOTH pages, and writes the families page where it was told.

    The second half is the part with teeth: a families page that ignored
    ``--families-page`` would land on the committed one instead, which is how a
    test run comes to regenerate the artifact another test is checking. The
    command contract pages are pointed away from the committed ones too: left
    at their default, this test rewrote them whenever they were stale, and the
    guard comparing them with the renderer then passed by running after it.
    """
    matrix, page, families = _rendered_into(tmp_path, committed)
    contracts = tmp_path / "command-contracts"
    argv = [
        "--matrix", str(matrix), "--page", str(page), "--families-page", str(families),
        "--contracts-dir", str(contracts),
    ]  # fmt: skip
    assert render_main(argv) == 0
    assert families.read_text(encoding="utf-8") == render_families()
    assert sorted(path.name for path in contracts.glob("*.md")) == sorted(
        render_command_contracts()
    )


def test_check_reports_a_stale_families_page(tmp_path, committed, capsys):
    """``--check`` is what CI runs, so it must SEE a page the tree no longer backs."""
    matrix, page, families = _rendered_into(tmp_path, committed)
    families.write_text("# Host families\n\nsomething a person typed\n", encoding="utf-8")
    argv = ["--matrix", str(matrix), "--page", str(page), "--families-page", str(families)]
    assert render_main([*argv, "--check"]) == 1
    assert "is not what the tree would generate" in capsys.readouterr().err
    assert page.exists() is False, "--check must write nothing"


def test_check_accepts_a_current_families_page(tmp_path, committed, capsys):
    """The positive control: a ``--check`` that failed on ANY page would pass above."""
    matrix, page, families = _rendered_into(tmp_path, committed)
    families.write_text(render_families(), encoding="utf-8")
    argv = ["--matrix", str(matrix), "--page", str(page), "--families-page", str(families)]
    assert render_main([*argv, "--check"]) == 0
    assert capsys.readouterr().err == ""


def test_check_reports_a_stale_or_orphaned_command_contract_page(tmp_path, committed, capsys):
    """``--check`` sees every command contract page: a stale one, and one nothing generates."""
    matrix, page, families = _rendered_into(tmp_path, committed)
    families.write_text(render_families(), encoding="utf-8")
    contracts = tmp_path / "command-contracts"
    contracts.mkdir()
    pages = render_command_contracts()
    argv = [
        "--matrix", str(matrix), "--page", str(page), "--families-page", str(families),
        "--contracts-dir", str(contracts), "--check",
    ]  # fmt: skip
    for name, text in pages.items():
        (contracts / name).write_text(text, encoding="utf-8")
    assert render_main(argv) == 0, "the positive control: current pages pass"
    capsys.readouterr()
    (contracts / "exec.md").write_text("# `exec`\n\nsomething a person typed\n", encoding="utf-8")
    assert render_main(argv) == 1
    assert "exec.md is not what the tree would generate" in capsys.readouterr().err
    (contracts / "exec.md").write_text(pages["exec.md"], encoding="utf-8")
    (contracts / "removed.md").write_text("# a command no longer covered\n", encoding="utf-8")
    assert render_main(argv) == 1
    assert "removed.md is not what the tree would generate" in capsys.readouterr().err
    assert page.exists() is False, "--check must write nothing"


# --------------------------------------------------------------------------
# The schema can go green -- the positive controls for every rejection below
# --------------------------------------------------------------------------


def test_a_fully_evidenced_measured_ok_cell_is_accepted(validator, committed):
    """Without this, a schema that rejected everything would pass every test below."""
    _accepts(validator, _with_cell(committed, COMPLETE_MEASURED_OK, TRANSFER_X_ZEPHYR37))


def test_a_fully_evidenced_not_observable_cell_is_accepted(validator, committed):
    _accepts(validator, _with_cell(committed, COMPLETE_NOT_OBSERVABLE, TIMEOUT_X_ZEPHYR27))


def test_a_fully_evidenced_measured_broken_cell_is_accepted(validator, committed):
    """The control for every per-transport rejection below.

    Without it, a schema whose ``observed_cells`` rules rejected any breakdown
    at all would satisfy the four negative tests that follow and nothing here
    would notice -- the same reason the two fixtures above have controls.
    """
    _accepts(validator, _with_cell(committed, COMPLETE_MEASURED_BROKEN, TRANSFER_X_BUSYBOX1161))


# --------------------------------------------------------------------------
# ...and cannot go green on incomplete evidence
# --------------------------------------------------------------------------


def test_measured_ok_without_a_positive_control_is_rejected(validator, committed):
    """THE CENTRAL GUARANTEE (§5). A hand-edit that claims a verdict the

    observable was never shown able to contradict must not validate.
    """
    cell = {k: v for k, v in COMPLETE_MEASURED_OK.items() if k != "positive_control"}
    _rejects(
        validator,
        _with_cell(committed, cell, TRANSFER_X_ZEPHYR37),
        "'positive_control' is a required property",
    )


def test_measured_ok_without_an_observable_is_rejected(validator, committed):
    cell = {k: v for k, v in COMPLETE_MEASURED_OK.items() if k != "observable"}
    _rejects(
        validator,
        _with_cell(committed, cell, TRANSFER_X_ZEPHYR37),
        "'observable' is a required property",
    )


def test_measured_ok_without_a_date_is_rejected(validator, committed):
    cell = {k: v for k, v in COMPLETE_MEASURED_OK.items() if k != "as_of"}
    _rejects(
        validator,
        _with_cell(committed, cell, TRANSFER_X_ZEPHYR37),
        "'as_of' is a required property",
    )


def test_measured_ok_hiding_the_per_element_breakdown_is_rejected(validator, committed):
    """Chris's ruling, 2026-08-24: a cell may not publish ``measured-ok`` while

    silently omitting that some of its elements could not be measured. Absence
    of the key is not the same statement as ``not_observable: []``.
    """
    cell = {k: v for k, v in COMPLETE_MEASURED_OK.items() if k != "not_observable"}
    _rejects(
        validator,
        _with_cell(committed, cell, TRANSFER_X_ZEPHYR37),
        "'not_observable' is a required property",
    )


def test_measured_ok_naming_no_element_it_was_observed_on_is_rejected(validator, committed):
    """An empty ``observed_on`` is a verdict resting on nothing at all."""
    cell = COMPLETE_MEASURED_OK | {"observed_on": []}
    _rejects(validator, _with_cell(committed, cell, TRANSFER_X_ZEPHYR37), "should be non-empty")


def test_measured_ok_carrying_a_failure_summary_is_rejected(validator, committed):
    """Evidence from another state, which would render as a contradiction."""
    cell = COMPLETE_MEASURED_OK | {"failure_summary": "it broke"}
    _rejects(
        validator,
        _with_cell(committed, cell, TRANSFER_X_ZEPHYR37),
        "'failure_summary' is not one of",
    )


def test_measured_broken_without_a_failure_summary_is_rejected(validator, committed):
    """Taken apart from the BROKEN fixture, so this proves what it says.

    It used to be built by restatusing ``COMPLETE_MEASURED_OK``, which was
    fine while the two states differed only in this field. It is not fine now:
    such a cell also violates the per-transport rule (its breakdown says
    everything passed), so the test would have been rejected for two reasons
    and would still pass if the ``failure_summary`` requirement were dropped
    -- `_rejects` only needs SOME message to match, and the needle would have
    to compete with a second, unrelated failure.
    """
    cell = {k: v for k, v in COMPLETE_MEASURED_BROKEN.items() if k != "failure_summary"}
    _rejects(
        validator,
        _with_cell(committed, cell, TRANSFER_X_BUSYBOX1161),
        "'failure_summary' is a required property",
    )


def test_measured_ok_hiding_the_per_transport_breakdown_is_rejected(validator, committed):
    """The ruling of 2026-08-24, one level below Chris's per-element one.

    The matrix's axis is the profile, but the bed measures an
    (element, term, transfer) CELL. A cell that omits ``observed_cells``
    publishes a scalar over a space that is not uniform, and a renderer would
    have no way back to the split except by parsing the ``observable``'s pipes
    and the ``failure_summary``'s English. A field that CAN be omitted is a
    field a future collator will omit, so the omission fails here.
    """
    cell = {k: v for k, v in COMPLETE_MEASURED_OK.items() if k != "observed_cells"}
    _rejects(
        validator,
        _with_cell(committed, cell, TRANSFER_X_ZEPHYR37),
        "'observed_cells' is a required property",
    )


def test_measured_broken_hiding_the_per_transport_breakdown_is_rejected(validator, committed):
    """★ THE CASE THE RULING NAMES. ``measured-broken`` must say WHICH cells broke.

    "transfer roundtrip is broken on BusyBox 1.16.1" is the reading a scalar
    invites and it is FALSE -- ``shell`` works and only ``nc`` fails. A broken
    cell that cannot name its failing transports is the misleading row this
    field exists to retire, so it is refused rather than rendered.
    """
    cell = {k: v for k, v in COMPLETE_MEASURED_BROKEN.items() if k != "observed_cells"}
    _rejects(
        validator,
        _with_cell(committed, cell, TRANSFER_X_BUSYBOX1161),
        "'observed_cells' is a required property",
    )


def test_measured_broken_whose_breakdown_says_everything_passed_is_rejected(validator, committed):
    """The status and the breakdown cannot disagree -- direction one.

    A ``measured-broken`` cell whose every entry passed names no failing cell
    at all, which is the omission above wearing the field's own clothes: the
    key is present, and it still cannot tell a reader what broke.
    """
    cell = COMPLETE_MEASURED_BROKEN | {
        "observed_cells": [
            entry | {"outcome": "passed"} for entry in COMPLETE_MEASURED_BROKEN["observed_cells"]
        ]
    }
    _rejects(
        validator,
        _with_cell(committed, cell, TRANSFER_X_BUSYBOX1161),
        "does not contain items matching the given schema",
    )


def test_measured_ok_whose_breakdown_holds_a_failing_cell_is_rejected(validator, committed):
    """The status and the breakdown cannot disagree -- direction two.

    Written because the first direction alone would be satisfied by a schema
    that simply demanded a failing entry everywhere. ``measured-ok`` beside a
    cell that did not pass is the uniform-reading defect inverted: the
    aggregate would be flattering the one transport that broke.
    """
    entries = copy.deepcopy(COMPLETE_MEASURED_OK["observed_cells"])
    entries[0]["outcome"] = "failed"
    cell = COMPLETE_MEASURED_OK | {"observed_cells": entries}
    _rejects(validator, _with_cell(committed, cell, TRANSFER_X_ZEPHYR37), "'passed' was expected")


def test_a_cell_outcome_that_does_not_name_its_transport_is_rejected(validator, committed):
    """The transport is the axis the scalar hid, so an entry without it is inert.

    A renderer could split it back out of ``cell_label``, and that is exactly
    what must not be necessary: the label's spelling belongs to
    ``tests/conformance/_sample.py::cell_label``, and a parser aimed at it
    would keep succeeding against the wrong fields the day it changes.
    """
    entries = copy.deepcopy(COMPLETE_MEASURED_OK["observed_cells"])
    del entries[0]["transfer"]
    cell = COMPLETE_MEASURED_OK | {"observed_cells": entries}
    _rejects(
        validator,
        _with_cell(committed, cell, TRANSFER_X_ZEPHYR37),
        "'transfer' is a required property",
    )


def test_a_cell_outcome_carrying_a_non_evidential_outcome_is_rejected(validator, committed):
    """A skip is not a measurement, and the artifact may not hold one as evidence.

    The collate step already discards a non-evidential record with a reason.
    Enumerating the three evidential outcomes HERE is the second half: one
    that reached the artifact by another route fails validation instead of
    rendering beside three real results as though it were a fourth.
    """
    entries = copy.deepcopy(COMPLETE_MEASURED_OK["observed_cells"])
    entries[0]["outcome"] = "skipped"
    cell = COMPLETE_MEASURED_OK | {"observed_cells": entries}
    _rejects(validator, _with_cell(committed, cell, TRANSFER_X_ZEPHYR37), "is not one of")


def test_a_route_that_passed_may_not_omit_its_positive_control(validator, committed):
    """★ THE CLAIM FOLLOWS THE ROUTE, AND SO MUST THE CONTROL.

    ``observed_cells`` exists so a mixed cell can say *works over ``shell``,
    broken over ``nc``* -- and MEASURED 2026-08-25, the first half of that
    sentence is what all ten real broken cells published while citing no
    control at all. A ``measured-ok`` cell may not exist without naming the
    test that proved its observable can go red; a passing ROUTE makes an
    equally positive claim, so the same requirement is enforced one level down
    rather than left to a renderer to notice.
    """
    entries = copy.deepcopy(COMPLETE_MEASURED_OK["observed_cells"])
    del entries[0]["positive_control"]
    cell = COMPLETE_MEASURED_OK | {"observed_cells": entries}
    _rejects(
        validator,
        _with_cell(committed, cell, TRANSFER_X_ZEPHYR37),
        "'positive_control' is a required property",
    )


def test_a_route_that_failed_need_not_name_a_control(validator, committed):
    """★ THE CONTROL FOR THE RULE ABOVE, and the reason it is conditional.

    ``COMPLETE_MEASURED_BROKEN``'s ``nc`` route xfailed and cites nothing. It
    claims nothing positive, and a strict xfail xfails the CONTROL beside the
    contract -- MEASURED on the bed, the ten ``nc`` control records are
    ``xfailed`` too -- so no passing record exists to name. A schema that
    required the field on every entry would make an honest broken cell
    unwritable, and this row is what stops the requirement above being
    tightened into that.
    """
    assert not any(
        entry.get("positive_control")
        for entry in COMPLETE_MEASURED_BROKEN["observed_cells"]
        if entry["outcome"] != "passed"
    ), "this guard is vacuous unless the fixture really has an uncited failing route"
    _accepts(validator, _with_cell(committed, COMPLETE_MEASURED_BROKEN, TRANSFER_X_BUSYBOX1161))


def test_a_route_may_cite_a_control_even_where_it_failed(validator, committed):
    """PERMITTED, never required. A failing route with a PASSING control is a real state.

    It says the instrument worked on that route and the contract failed
    anyway, which is a stronger statement than "everything failed here" -- so
    the schema permits the citation rather than whitelisting it out of the
    failing case. Refusing it would make the field's presence mean "this route
    passed", which is what ``outcome`` already says.
    """
    entries = copy.deepcopy(COMPLETE_MEASURED_BROKEN["observed_cells"])
    entries[0]["positive_control"] = (
        "tests/conformance/test_transfer_contract.py"
        "::test_control_the_roundtrip_comparison_rejects_a_corrupted_byte"
        "[bed-busybox[bb1161:telnet:nc]]"
    )
    cell = COMPLETE_MEASURED_BROKEN | {"observed_cells": entries}
    _accepts(validator, _with_cell(committed, cell, TRANSFER_X_BUSYBOX1161))


def test_a_routes_positive_control_that_is_not_a_nodeid_is_rejected(validator, committed):
    """Shape, checked at the route the same way it is checked at the cell.

    Nowhere near sufficient -- a well-formed string naming a test that never
    ran is this item's signature defect, and
    :func:`~tests._fixtures.support_matrix.positive_control_errors` is what
    resolves it. But a field that accepted any string at all would let the
    resolution guard be the only thing standing between a hand-edit and a
    published citation, and this artifact is documentation.
    """
    entries = copy.deepcopy(COMPLETE_MEASURED_OK["observed_cells"])
    entries[0]["positive_control"] = "the shell control, obviously"
    cell = COMPLETE_MEASURED_OK | {"observed_cells": entries}
    _rejects(validator, _with_cell(committed, cell, TRANSFER_X_ZEPHYR37), "does not match")


def test_not_observable_claiming_a_measured_cell_is_rejected(validator, committed):
    """``observed_cells: []`` is a STATEMENT, and it has to stay true.

    ``not-observable`` means no cell of this profile produced a result. A
    breakdown holding one contradicts the verdict beside it in the same way a
    non-empty ``observed_on`` does, and the twin rules are required so that
    neither half can drift.
    """
    cell = COMPLETE_NOT_OBSERVABLE | {"observed_cells": COMPLETE_MEASURED_OK["observed_cells"][:1]}
    _rejects(validator, _with_cell(committed, cell, TIMEOUT_X_ZEPHYR27), "is expected to be empty")


def test_not_observable_without_what_was_probed_is_rejected(validator, committed):
    cell = {k: v for k, v in COMPLETE_NOT_OBSERVABLE.items() if k != "probed"}
    _rejects(
        validator,
        _with_cell(committed, cell, TIMEOUT_X_ZEPHYR27),
        "'probed' is a required property",
    )


def test_not_observable_without_the_probe_result_is_rejected(validator, committed):
    cell = {k: v for k, v in COMPLETE_NOT_OBSERVABLE.items() if k != "probe_result"}
    _rejects(
        validator,
        _with_cell(committed, cell, TIMEOUT_X_ZEPHYR27),
        "'probe_result' is a required property",
    )


def test_not_observable_without_the_per_element_probes_is_rejected(validator, committed):
    cell = COMPLETE_NOT_OBSERVABLE | {"not_observable": []}
    _rejects(validator, _with_cell(committed, cell, TIMEOUT_X_ZEPHYR27), "should be non-empty")


def test_not_observable_claiming_an_observation_is_rejected(validator, committed):
    """If any element expressed the observable, the cell is not un-observable."""
    cell = COMPLETE_NOT_OBSERVABLE | {"observed_on": ["zephyr27_fat"]}
    _rejects(validator, _with_cell(committed, cell, TIMEOUT_X_ZEPHYR27), "is expected to be empty")


def test_an_element_probe_without_its_result_is_rejected(validator, committed):
    cell = COMPLETE_NOT_OBSERVABLE | {
        "not_observable": [{"element": "zephyr27_fat", "probed": "applicable_cell"}]
    }
    _rejects(
        validator,
        _with_cell(committed, cell, TIMEOUT_X_ZEPHYR27),
        "'probe_result' is a required property",
    )


def test_untested_carrying_stale_evidence_is_rejected(validator, committed):
    """Downgrading a verdict must take its evidence with it."""
    cell = {"status": "untested", "as_of": "2026-08-24", "nodeid": COMPLETE_MEASURED_OK["nodeid"]}
    _rejects(
        validator, _with_cell(committed, cell, TRANSFER_X_ZEPHYR37), "is not one of ['status']"
    )


def test_a_positive_control_that_is_not_a_nodeid_is_rejected(validator, committed):
    """Shape only, but it is the difference between a nodeid and a sentence."""
    cell = COMPLETE_MEASURED_OK | {"positive_control": "we checked it by hand, it was fine"}
    _rejects(validator, _with_cell(committed, cell, TRANSFER_X_ZEPHYR37), "does not match")


def test_an_unknown_status_is_rejected(validator, committed):
    """A fifth state would slip past every conditional above -- none would fire."""
    cell = {"status": "supported"}
    _rejects(validator, _with_cell(committed, cell, TRANSFER_X_ZEPHYR37), "is not one of")


def test_an_unknown_venue_is_rejected(validator, committed):
    cell = COMPLETE_MEASURED_OK | {"venue": "somebody's laptop"}
    _rejects(validator, _with_cell(committed, cell, TRANSFER_X_ZEPHYR37), "is not one of")


def test_a_non_iso_date_is_rejected(validator, committed):
    """`format: date` is an annotation; the `pattern` beside it is the assertion."""
    cell = COMPLETE_MEASURED_OK | {"as_of": "August 2026"}
    _rejects(validator, _with_cell(committed, cell, TRANSFER_X_ZEPHYR37), "does not match")


def test_an_unversioned_document_is_rejected(validator, committed):
    document = {k: v for k, v in copy.deepcopy(committed).items() if k != "format"}
    _rejects(validator, (document, ()), "'format' is a required property")


def test_an_unknown_top_level_key_is_rejected(validator, committed):
    document = copy.deepcopy(committed) | {"verdicts": []}
    _rejects(validator, (document, ()), "Additional properties are not allowed")


# --------------------------------------------------------------------------
# Per-element evidence: what the rendered page has to be able to say
# --------------------------------------------------------------------------
#
# The page is a LOOKUP REFERENCE, so its plain-language column is DERIVED from
# (status, surface, observed_on, not_observable) rather than stored -- a
# hand-written sentence beside a machine-written verdict is the fabrication
# path §5's guards close. These tests are what make that derivation safe: the
# JSON Schema refuses a cell that omits the breakdown, and the checks below
# refuse a breakdown that contradicts the profile it sits under. A schema
# cannot do the second: it is a cross-reference from a cell to its `profiles`
# entry, and JSON Schema cannot follow that pointer.


def test_the_committed_matrix_holds_no_element_accounting_contradiction(committed):
    """LIVE since task 4, and it was honestly declared vacuous before that.

    This shipped with task 1 saying it searched an empty set -- every cell was
    ``untested`` and carried no element lists at all. Collation populated all
    54, so it now really reads two lists per cell. The docstring is corrected
    here rather than left: a guard that describes itself as weaker than it is
    invites being deleted, and one that describes itself as stronger is worse.
    The INJECTION tests below are still what prove it can go red.
    """
    assert element_accounting_errors(committed) == []


def test_a_cell_naming_an_element_from_another_profile_is_caught(committed):
    """A rendered sentence naming `test1` under `zephyr-3.7` would be FALSE."""
    document, _ = _with_cell(
        committed,
        COMPLETE_MEASURED_OK | {"observed_on": ["zephyr37_fat", "test1"]},
        TRANSFER_X_ZEPHYR37,
    )
    errors = element_accounting_errors(document)
    assert any("observed_on names 'test1'" in error for error in errors), errors


def test_an_element_filed_as_both_observed_and_not_observable_is_caught(committed):
    """Whichever half a renderer reached first would contradict the other."""
    document, _ = _with_cell(
        committed,
        COMPLETE_MEASURED_OK
        | {
            "not_observable": [
                {"element": "zephyr37_fat", "probed": "remote_scratch", "probe_result": "None"}
            ]
        },
        TRANSFER_X_ZEPHYR37,
    )
    errors = element_accounting_errors(document)
    assert any("BOTH observed and not-observable" in error for error in errors), errors


def test_an_element_listed_twice_as_not_observable_is_caught(committed):
    """A duplicate would double-count in any "N of M" the page renders."""
    probe = {"element": "zephyr37_nofs", "probed": "remote_scratch", "probe_result": "None"}
    document, _ = _with_cell(
        committed,
        COMPLETE_MEASURED_OK | {"not_observable": [probe, probe]},
        TRANSFER_X_ZEPHYR37,
    )
    errors = element_accounting_errors(document)
    assert any("more than once" in error for error in errors), errors


# --------------------------------------------------------------------------
# ...and per-CELL evidence, because the element is not the measurement unit
# --------------------------------------------------------------------------
#
# The bed measures an (element, term, transfer) cell. `observed_cells` records
# each one and what it answered, and the SCHEMA ties those outcomes to the
# status in both directions. Below are the three cross-references it cannot
# make -- each is a pointer from a cell to something outside it (its own
# `observed_on`, or the cell space the bed venue draws), and JSON Schema cannot
# follow a pointer.


def test_the_committed_matrix_holds_no_per_cell_contradiction(committed):
    """LIVE, not vacuous: all 54 committed cells carry a breakdown.

    Stated because task 1 shipped this section's element twin as an honestly
    declared vacuous guard, and the difference matters when reading which of
    these has teeth today.
    """
    assert cell_outcome_errors(committed) == []


def test_a_breakdown_naming_an_element_the_cell_did_not_observe_is_caught(committed):
    """A transport result attributed to a device the verdict does not rest on.

    The rendered sentence would say "on ``zephyr37_nofs`` it works over
    ``console``" about an element this cell filed as un-observable.
    """
    entries = copy.deepcopy(COMPLETE_MEASURED_OK["observed_cells"])
    entries[0] = entries[0] | {
        "element": "zephyr37_nofs",
        "cell_label": "bed-zephyr[zephyr37_nofs:telnet:console]",
    }
    document, _ = _with_cell(
        committed, COMPLETE_MEASURED_OK | {"observed_cells": entries}, TRANSFER_X_ZEPHYR37
    )
    errors = _at(cell_outcome_errors(document), TRANSFER_X_ZEPHYR37)
    assert any("not in observed_on" in error for error in errors), errors


def test_a_breakdown_that_omits_an_observed_element_is_caught(committed):
    """★ THE ONE A SCHEMA CAN NEVER SEE, and the one that matters most.

    A breakdown holding one entry for a two-element cell validates perfectly:
    the key is there, it is non-empty, and every entry passed. It is also the
    uniform reading this field exists to retire, wearing the field's own
    clothes -- a reader would take the one transport shown as the whole story.
    ``observed_on`` and ``observed_cells`` must name the SAME element set.
    """
    document, _ = _with_cell(
        committed,
        COMPLETE_MEASURED_OK | {"observed_cells": COMPLETE_MEASURED_OK["observed_cells"][:1]},
        TRANSFER_X_ZEPHYR37,
    )
    errors = _at(cell_outcome_errors(document), TRANSFER_X_ZEPHYR37)
    assert any("which observed_cells does not break down" in error for error in errors), errors


def test_a_breakdown_naming_a_cell_the_bed_never_draws_is_caught(committed):
    """A plausible-looking label is exactly what this artifact must not accept.

    ``bed-zephyr[zephyr37_fat:ssh:scp]`` is well-formed, names a real element
    and a real transport pair, and is not a cell the bed venue draws for that
    guest. Resolved against ``bed_space()`` for the same reason a
    ``positive_control`` is resolved against real collection: this item's own
    task 1 fixture cited a control that could never resolve, and it satisfied
    every shape check in this file.
    """
    entries = copy.deepcopy(COMPLETE_MEASURED_OK["observed_cells"])
    entries[0] = entries[0] | {
        "cell_label": "bed-zephyr[zephyr37_fat:ssh:scp]",
        "term": "ssh",
        "transfer": "scp",
    }
    document, _ = _with_cell(
        committed, COMPLETE_MEASURED_OK | {"observed_cells": entries}, TRANSFER_X_ZEPHYR37
    )
    errors = _at(cell_outcome_errors(document), TRANSFER_X_ZEPHYR37)
    assert any("not a cell the bed venue draws" in error for error in errors), errors


def test_a_breakdown_whose_axes_disagree_with_its_own_label_is_caught(committed):
    """The label and the axes beside it are two spellings of one fact.

    A renderer reads the axes; a person reproducing the measurement reads the
    label. If they disagree, one of the two readers is being lied to, and
    which one depends on which field they happened to trust.
    """
    entries = copy.deepcopy(COMPLETE_MEASURED_OK["observed_cells"])
    entries[0]["transfer"] = "nc"
    document, _ = _with_cell(
        committed, COMPLETE_MEASURED_OK | {"observed_cells": entries}, TRANSFER_X_ZEPHYR37
    )
    errors = _at(cell_outcome_errors(document), TRANSFER_X_ZEPHYR37)
    assert any("disagrees with the axes beside it" in error for error in errors), errors


def _marks_with_entries(monkeypatch, contract: str, entries: "list[str]") -> None:
    """Make *contract* AND its positive control declare *entries*, for one test.

    Both, because a control runs on exactly the cells its contract runs on.
    Patched on :mod:`tests.conformance._entry` -- the one reader of the marker
    -- and on the collator's own import of it, so every site that asks
    ``entries_declared`` hears the same answer. No committed contract carries
    the marker yet, so without this the entry-bearing shape has no live case.
    """
    real = _entry.entries_declared
    surface = next(s.id for s in SURFACES if s.contract == contract)
    marked = {contract, positive_control_for(surface)}

    def declared(asked: str) -> "list[str]":
        return list(entries) if asked.split("[", 1)[0] in marked else real(asked)

    monkeypatch.setattr(_entry, "entries_declared", declared)
    monkeypatch.setattr(_collator, "entries_declared", declared)


def test_an_entry_label_must_agree_with_its_entry_field(committed, monkeypatch):
    """The :func:`test_a_breakdown_whose_axes_disagree_with_its_own_label_is_caught`
    pin, extended to the fourth field: a label ``[element:term:transfer:entry]``
    and the ``entry`` beside it are two spellings of one fact as well.

    Both rows: the agreeing entry raises nothing (a guard that refused every
    entry label would otherwise pass), the disagreeing one is named.
    """
    _marks_with_entries(monkeypatch, _TRANSFER_CONTRACT, ["run", "exec"])
    entries = copy.deepcopy(COMPLETE_MEASURED_OK["observed_cells"])
    for entry in entries:
        entry["cell_label"] = entry["cell_label"][:-1] + ":run]"
        entry["entry"] = "run"
    agreeing, _ = _with_cell(
        committed, COMPLETE_MEASURED_OK | {"observed_cells": entries}, TRANSFER_X_ZEPHYR37
    )
    assert _at(cell_outcome_errors(agreeing), TRANSFER_X_ZEPHYR37) == []
    entries[0]["entry"] = "exec"
    disagreeing, _ = _with_cell(
        committed, COMPLETE_MEASURED_OK | {"observed_cells": entries}, TRANSFER_X_ZEPHYR37
    )
    errors = _at(cell_outcome_errors(disagreeing), TRANSFER_X_ZEPHYR37)
    assert any("disagrees with the axes beside it" in error for error in errors), errors


def test_an_entryless_label_is_refused_for_a_command_contract(committed, monkeypatch):
    """A command contract's cells are reached by an entry, so a three-field
    label names no cell it draws -- the per-contract space, not one map for all."""
    _marks_with_entries(monkeypatch, _TRANSFER_CONTRACT, ["run", "exec"])
    document, _ = _with_cell(committed, COMPLETE_MEASURED_OK, TRANSFER_X_ZEPHYR37)
    errors = _at(cell_outcome_errors(document), TRANSFER_X_ZEPHYR37)
    assert any("not a cell the bed venue draws" in error for error in errors), errors


def test_a_breakdown_listing_one_cell_twice_is_caught(committed):
    """A duplicate would double-count in any "N transports" the page renders."""
    entry = COMPLETE_MEASURED_OK["observed_cells"][0]
    document, _ = _with_cell(
        committed,
        COMPLETE_MEASURED_OK
        | {"observed_cells": [entry, entry, *COMPLETE_MEASURED_OK["observed_cells"][1:]]},
        TRANSFER_X_ZEPHYR37,
    )
    errors = _at(cell_outcome_errors(document), TRANSFER_X_ZEPHYR37)
    assert any("more than once" in error for error in errors), errors


def test_the_committed_breakdown_can_go_green_on_a_real_cell(committed):
    """The control for the five injections above: an untouched cell raises nothing.

    Scoped to the artifact as committed, so a guard that flagged EVERY cell
    would satisfy all five negative tests and be caught only here.
    """
    document, _ = _with_cell(committed, COMPLETE_MEASURED_OK, TRANSFER_X_ZEPHYR37)
    assert _at(cell_outcome_errors(document), TRANSFER_X_ZEPHYR37) == []


def test_a_measured_ok_cell_reports_which_elements_it_did_not_cover(committed):
    """The arithmetic a "what it means for you" column needs, without a lookup.

    ``zephyr-3.7`` holds four elements and the transfer contract is observable
    on two of them (measured 2026-08-24 against
    ``test_transfer_contract.applicable_cell``). A cell that measured only one
    of the two must not be renderable as covering the profile: the element it
    did not reach is neither observed nor un-observable, and `unaccounted` is
    where a renderer finds it.
    """
    document, _ = _with_cell(
        committed, COMPLETE_MEASURED_OK | {"observed_on": ["zephyr37_fat"]}, TRANSFER_X_ZEPHYR37
    )
    coverage = cell_coverage(document, *TRANSFER_X_ZEPHYR37)
    assert coverage.elements == ["zephyr37_fat", "zephyr37_lfs", "zephyr37_nofs", "zephyr37_llext"]
    assert coverage.observed_on == ["zephyr37_fat"]
    assert coverage.not_observable == ["zephyr37_nofs", "zephyr37_llext"]
    assert coverage.unaccounted == ["zephyr37_lfs"], (
        "an element in neither list is not covered by the verdict, and a page that "
        "renders the cell as covering its whole profile would mislead a reader"
    )


def test_a_fully_accounted_cell_reports_nothing_unaccounted(committed):
    """The control: `unaccounted` is not simply always non-empty."""
    coverage = cell_coverage(
        _with_cell(committed, COMPLETE_MEASURED_OK, TRANSFER_X_ZEPHYR37)[0], *TRANSFER_X_ZEPHYR37
    )
    assert coverage.unaccounted == []


# --------------------------------------------------------------------------
# Observation records: what a run leaves behind, and why it cannot flatter
# --------------------------------------------------------------------------

# THE ONLY PATH BY WHICH A CELL MAY BECOME `measured-*` (spec §5), so the
# question these guards answer is not "does it write a file" but "can the file
# it writes disagree with what the run did". The two that matter are the
# INJECTION pair below: a contract made to FAIL must produce a `failed` record,
# and one made to SKIP must not produce a passing one -- a skip inside a drawn
# cell "reports success for a contract nobody ran", which is the failure the
# whole venue is built against (tests/conformance/conftest.py).
#
# Both run a REAL conformance session in a subprocess. In-process would be
# cheaper and would prove less: the emitter is a pytest hook, and a hook's
# behaviour is a property of a session, not of a function call.


def _report(when: str, outcome: str, *, wasxfail: "str | None" = None, longrepr=None):
    """A real :class:`pytest.TestReport`, not a stand-in.

    ``outcome_of`` reads ``.failed`` / ``.skipped`` and ``hasattr(...,
    'wasxfail')``; a hand-rolled double would be free to disagree with pytest
    about what those mean, which is precisely the disagreement these tests
    exist to rule out.
    """
    report = pytest.TestReport(
        nodeid="tests/conformance/test_exec_contract.py::test_x[cell]",
        location=("tests/conformance/test_exec_contract.py", 1, "test_x"),
        keywords={},
        outcome=outcome,
        longrepr=longrepr,
        when=when,
    )
    if wasxfail is not None:
        report.wasxfail = wasxfail
    return report


@pytest.mark.parametrize(
    ("reports", "expected"),
    [
        pytest.param(
            {"setup": ("passed",), "call": ("passed",), "teardown": ("passed",)},
            PASSED,
            id="clean-pass",
        ),
        pytest.param(
            {"setup": ("passed",), "call": ("failed",), "teardown": ("passed",)},
            FAILED,
            id="contract-failed",
        ),
        pytest.param({"setup": ("failed",)}, ERROR, id="setup-error"),
        pytest.param(
            {"setup": ("passed",), "call": ("passed",), "teardown": ("failed",)},
            ERROR,
            id="teardown-error",
        ),
        pytest.param({"setup": ("skipped",)}, SKIPPED, id="skipped-at-setup"),
        pytest.param(
            {"setup": ("passed",), "call": ("skipped",), "teardown": ("passed",)},
            SKIPPED,
            id="skipped-in-body",
        ),
        pytest.param(
            {"setup": ("passed",), "call": ("skipped", "known nc gap"), "teardown": ("passed",)},
            XFAILED,
            id="strict-xfail-fired",
        ),
        pytest.param(
            {"setup": ("passed",), "call": ("failed", "known nc gap"), "teardown": ("passed",)},
            XPASSED,
            id="strict-xfail-xpassed",
        ),
        pytest.param({"setup": ("passed",)}, NOT_RUN, id="call-never-happened"),
    ],
)
def test_the_outcome_is_read_from_every_phase(reports, expected):
    """Each phase can veto a pass, and a skip is never one of the passing words."""
    built = {
        when: _report(when, spec[0], wasxfail=spec[1] if len(spec) > 1 else None)
        for when, spec in reports.items()
    }
    assert outcome_of(built) == expected


def test_only_a_real_contract_result_counts_as_evidence():
    """A run-level outcome must not be foldable into a verdict.

    ``xfailed`` IS evidence -- a strict xfail is an assertion about a known
    product defect, which is what ``measured-broken`` records. A skip, a setup
    error and an item whose body never ran are statements about the RUN.
    """
    assert [o for o in (PASSED, FAILED, XFAILED) if not is_evidential(o)] == []
    assert [o for o in (SKIPPED, ERROR, NOT_RUN, XPASSED) if is_evidential(o)] == []


def test_a_record_names_the_element_and_not_only_the_profile():
    """``observed_on`` is per-ELEMENT, so a record that named only a column
    could never populate it -- and the page could not say "2 of 4" honestly."""
    resolved = _fabricated_cell("bb1161", "telnet", "shell", kind="bed-busybox")
    record = observation_record(
        resolved=resolved,
        venue="bed",
        contract=SURFACES[0].contract,
        nodeid=f"{SURFACES[0].contract}[bed-busybox[bb1161:telnet:shell]]",
        outcome=PASSED,
    )
    assert record["element"] == "bb1161"
    assert record["profile"] == "busybox-1.16.1"
    assert record["surface"] == SURFACES[0].id


def test_the_venue_is_recorded_as_given_and_never_inferred_from_the_cells():
    """A bed run that drew only hermetic-resolvable cells must still say ``bed``.

    The label is what the collate step writes into the evidence, so inferring
    it from which cells appeared would mislabel exactly the run whose cells
    were unrepresentative -- and nothing downstream could ever notice.
    """
    hermetic_shaped = _fabricated_cell("local", "local", "local", kind="local")
    record = observation_record(
        resolved=hermetic_shaped,
        venue="bed",
        contract=SURFACES[0].contract,
        nodeid=f"{SURFACES[0].contract}[local[local:local:local]]",
        outcome=PASSED,
    )
    assert record["venue"] == "bed"


def test_the_hook_reads_the_venue_from_the_knob_the_venue_itself_reads():
    """Pinned on the hook's own code, because no hermetic test can observe a
    ``bed`` label being produced -- the only way to make ``current_venue()``
    answer ``bed`` is to run against the real lab."""
    names = conformance_conftest.pytest_runtest_makereport.__code__.co_names
    assert "current_venue" in names, (
        "tests/conformance/conftest.py's report hook must call current_venue() "
        "(tests/conformance/_venue.py) rather than deriving the venue itself"
    )


def test_hermetic_elements_belong_to_no_profile_column():
    """MEASURED, and it is a finding rather than a detail.

    The profile axis is built from the BED labs' elements; the HERMETIC
    venue's cells carry element names that are in no lab at all. So a
    hermetic observation names an element no column holds, and the record
    says ``profile: null`` rather than guessing one from its spelling. Spec
    §5 expects hermetic rows to carry CI-measured dates, so COLLATION needs a
    ruling on this -- this test is what makes the gap fail loudly the day
    someone closes it by hand instead.
    """
    assert profile_for("bb1161") == "busybox-1.16.1"
    assert profile_for("zephyr37_nofs") == "zephyr-3.7"
    unplaceable = {name: profile_for(name) for name in ("local", "loopback", "busybox-1.16.1")}
    assert set(unplaceable.values()) == {None}, (
        f"a hermetic element now resolves to a matrix column: {unplaceable}. That is the "
        "gap this test records; closing it is a collation decision, so update Task 4 and "
        "this test together."
    )


def test_the_observations_directory_is_anchored_at_the_project_root(monkeypatch):
    """Never CWD-relative. A lane invoked from a subdirectory would otherwise
    scatter records where the collate step does not look."""
    monkeypatch.delenv(OBSERVATIONS_ENV_VAR, raising=False)
    assert observations_dir() == CHECKOUT_ROOT / "reports" / "conformance-observations"
    monkeypatch.setenv(OBSERVATIONS_ENV_VAR, "/tmp/elsewhere")
    assert observations_dir() == Path("/tmp/elsewhere")


def test_the_observations_knob_survives_the_ambient_env_strip():
    """Undeclared, ``tests/conftest.py`` would strip it and a redirected run
    would write into the checkout's real directory in silence -- issue #192."""
    assert OBSERVATIONS_ENV_VAR in ambient_opt_ins()


def test_two_cells_of_one_contract_do_not_share_a_record_file():
    """The default lane is ``-n auto``; two workers writing one path would
    leave one cell's verdict on top of another's."""
    contract = SURFACES[0].contract
    names = {
        record_filename(
            observation_record(
                resolved=_fabricated_cell(element, "telnet", "shell", kind="bed-busybox"),
                venue="bed",
                contract=contract,
                nodeid=f"{contract}[bed-busybox[{element}:telnet:shell]]",
                outcome=PASSED,
            )
        )
        for element in ("bb1161", "bb1211")
    }
    assert len(names) == 2


def test_re_measuring_one_cell_replaces_its_record_rather_than_adding_one():
    """Identity is (kind, contract, venue, cell); the outcome and the date are
    what a re-run is meant to overwrite."""
    contract = SURFACES[0].contract
    both = {
        record_filename(
            observation_record(
                resolved=_fabricated_cell("bb1161", "telnet", "shell", kind="bed-busybox"),
                venue="bed",
                contract=contract,
                nodeid=f"{contract}[bed-busybox[bb1161:telnet:shell]]",
                outcome=outcome,
            )
        )
        for outcome in (PASSED, FAILED)
    }
    assert len(both) == 1


@pytest.fixture
def cell_records(monkeypatch) -> "dict[str, dict]":
    """One drawn cell's observation and its domain exclusion, by kind, of a run with no id."""
    monkeypatch.delenv(RUN_ENV_VAR, raising=False)
    contract = SURFACES[0].contract
    cell = _fabricated_cell("bb1161", "telnet", "shell", kind="bed-busybox")
    observed = observation_record(
        resolved=cell,
        venue="bed",
        contract=contract,
        nodeid=f"{contract}[{cell_label(cell)}]",
        outcome=PASSED,
    )
    excluded = exclusion_record(resolved=cell, venue="bed", contract=contract)
    return {record["kind"]: record for record in (observed, excluded)}


@pytest.mark.parametrize("last", ["observation", "domain-exclusion"])
def test_a_cell_that_moved_across_the_domain_keeps_only_the_later_record(
    tmp_path, cell_records, last
):
    """A whole run adds to a directory it does not empty. A cell the last run evaluated is
    in the contract's domain and one it excluded is not, so what an earlier run left of the
    other kind says nothing of the cell any more, and the fold would refuse the two."""
    (earlier,) = set(cell_records) - {last}
    write_record(tmp_path, cell_records[earlier])
    write_record(tmp_path, cell_records[last])
    assert read_records(tmp_path) == [cell_records[last]]


@pytest.mark.parametrize("last", ["observation", "domain-exclusion"])
@pytest.mark.parametrize("earlier", ["observation", "domain-exclusion"])
def test_a_later_record_that_cannot_be_written_leaves_the_earlier_one(
    tmp_path, cell_records, monkeypatch, earlier, last
):
    """A disk that fills with the later record half written must not cost the cell the
    evidence it had, whether that is of the same kind or the other."""
    write_record(tmp_path, cell_records[earlier])

    def full(_fd: int) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("otto.utils.os.fsync", full)
    with pytest.raises(OSError, match="No space left"):
        write_record(tmp_path, cell_records[last] | {"as_of": "later"})
    assert read_records(tmp_path) == [cell_records[earlier]]


def test_moving_one_cell_leaves_every_other_record(tmp_path, cell_records):
    """Only the same contract, venue, cell and entry is replaced: a cell the run did not
    draw keeps its evidence."""
    others = [
        cell_records["domain-exclusion"] | {field: "another"}
        for field in ("contract", "venue", "cell_label", "element", "entry")
    ]
    for record in others:
        write_record(tmp_path, record)
    write_record(tmp_path, cell_records["observation"])
    assert len(read_records(tmp_path)) == len(others) + 1


def test_one_run_that_says_both_of_a_cell_keeps_both(tmp_path, cell_records):
    """A run with an id writes a directory of its own, so both kinds of one cell there are
    one run contradicting itself, which the fold must see and refuse."""
    for record in cell_records.values():
        write_record(tmp_path, _stamped(record))
    assert {record["kind"] for record in read_records(tmp_path)} == set(cell_records)


def test_two_entries_of_one_cell_write_two_records():
    """Two entries of one cell are two measurements; neither may overwrite the other."""
    contract = SURFACES[0].contract
    cell = _fabricated_cell("test1", "ssh", "scp", kind="bed-unix")
    records = [
        observation_record(
            resolved=with_entry(cell, entry),
            venue="bed",
            contract=contract,
            nodeid=f"{contract}[{cell_label(with_entry(cell, entry))}]",
            outcome=PASSED,
        )
        for entry in ("run", "exec")
    ]
    assert [record["entry"] for record in records] == ["run", "exec"]
    assert len({record_filename(record) for record in records}) == 2


def test_an_entryless_record_still_names_its_entry_as_empty():
    """Every record carries ``entry``; an unmarked contract's is ``""``, never absent."""
    contract = SURFACES[0].contract
    record = observation_record(
        resolved=_fabricated_cell("test1", "ssh", "scp", kind="bed-unix"),
        venue="bed",
        contract=contract,
        nodeid=f"{contract}[bed-unix[test1:ssh:scp]]",
        outcome=PASSED,
    )
    assert record["entry"] == ""
    assert record["format"] == 2


def test_the_schema_accepts_an_entry_nodeid(validator):
    """The :func:`test_the_schema_holds_a_parametrized_conformance_nodeid` pin, with
    the fourth, entry field a command contract's cell label carries."""
    pattern = re.compile(validator.schema["$defs"]["NodeId"]["pattern"])
    contract = SURFACES[0].contract
    for label in ("bed-unix[test1:ssh:scp:exec]", "bed-busybox[bb1161:telnet:nc:run]"):
        assert pattern.match(f"{contract}[{label}]"), label


def test_the_schema_holds_a_parametrized_conformance_nodeid():
    """THE POSITIVE TWIN of a limitation Task 2 pinned and Task 3 removed.

    Task 1's ``NodeId`` pattern ended ``(\\[[^\\]]*\\])?$``, and MEASURED it
    could not match a single parametrized nodeid this tree produces:
    ``cell_label`` is ``kind[element:term:transfer]`` and pytest wraps it in
    brackets again, so the inner ``]`` closed the character class early. Task 2
    left a test asserting that limitation, with instructions to delete it and
    pin the positive; this is that pin. It BLOCKED this task outright -- a
    ``positive_control`` is a parametrized nodeid by construction, because a
    control is only ever evidence about the cell it ran on.

    Both directions, and the negative half is the one that keeps the widening
    honest: a pattern relaxed to ``.*`` would satisfy the first assertion and
    accept anything.
    """
    pattern = re.compile(json.loads(SCHEMA_PATH.read_text())["$defs"]["NodeId"]["pattern"])
    contract = SURFACES[0].contract
    assert pattern.match(contract), "the unparametrized contract nodeid must validate"
    for label in ("local[local:local:local]", "bed-busybox[bb1161:telnet:nc]"):
        assert pattern.match(f"{contract}[{label}]"), (
            f"the schema still cannot hold a nodeid parametrized on {label!r}, which is "
            f"every nodeid this suite produces"
        )
    for junk in (f"{contract}[a[b[c]]]", f"{contract}[a]b]", "src/otto/x.py::test_x"):
        assert not pattern.match(junk), (
            f"the widened pattern accepts {junk!r}, so it no longer says anything"
        )


# --------------------------------------------------------------------------
# ...and the same thing proved against a real session
# --------------------------------------------------------------------------

_EXEC_CONTRACT = (
    "tests/conformance/test_exec_contract.py::test_exec_reports_the_documented_exit_code"
)
_TRANSFER_CONTRACT = (
    "tests/conformance/test_transfer_contract.py::test_put_get_roundtrip_preserves_content"
)

#: Injected into ONE real run: four drawn cells are made to end four different
#: ways -- fail, skip in the body, skip before the body, and pass the contract
#: but fail TEARDOWN. Every condition is INJECTED rather than found: a guard
#: that inherits a condition already true passes either way and proves nothing.
#: The last two are what make "read the outcome at teardown" a claim with teeth
#: -- MEASURED, an emitter reading the CALL phase instead reports the
#: teardown-error cell as ``passed`` and emits no record at all for the cell
#: whose setup skipped.
_INJECT_FOUR_ENDINGS = """
import pytest

FAILS = "busybox-1.16.1"
SKIPS_IN_BODY = "busybox-1.21.1"
FAILS_AT_TEARDOWN = "busybox-1.28.1"
SKIPS_AT_SETUP = "busybox-1.31.0"


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    if FAILS in item.nodeid:
        yield
        raise AssertionError("INJECTED: this cell's contract is made to fail")
    if SKIPS_IN_BODY in item.nodeid:
        yield
        pytest.skip("INJECTED: this cell's contract is made to skip")
    return (yield)


def pytest_runtest_setup(item):
    if SKIPS_AT_SETUP in item.nodeid:
        pytest.skip("INJECTED: this cell never reaches its contract")


@pytest.fixture(autouse=True)
def _inject_teardown_failure(request):
    yield
    if FAILS_AT_TEARDOWN in request.node.nodeid:
        raise RuntimeError("INJECTED: this cell's teardown fails")
"""

#: Injected into a real run: the transfer contract's applicable domain is
#: narrowed to exclude the BusyBox cells, which generates NO items for them --
#: the shape the bed's real Zephyr narrowings have.
_INJECT_DOMAIN_NARROWING = """
import pytest


@pytest.hookimpl(tryfirst=True)
def pytest_generate_tests(metafunc):
    if metafunc.module.__name__.endswith("test_transfer_contract"):
        metafunc.module.applicable_cell = lambda resolved: "busybox" not in resolved.cell.element
"""


#: Rides along in every inner run and writes down exactly which items that
#: session SELECTED. The alternative -- counting words in pytest's summary
#: line, or reading its JUnit XML -- answers "how many" when the question is
#: "which", and an emitter that recorded the right NUMBER of the wrong cells
#: would satisfy the first and not the second.
_CENSUS = """
import json
import os


def pytest_collection_finish(session):
    with open(os.environ["_CONFORMANCE_CENSUS"], "w", encoding="utf-8") as handle:
        json.dump([item.nodeid for item in session.items], handle)
"""

_CENSUS_ENV_VAR = "_CONFORMANCE_CENSUS"
"""Deliberately not ``OTTO_``-prefixed: ``tests/conftest.py`` would strip it."""


def _run_conformance(
    tmp_path: Path,
    contract: str,
    plugin: str = "",
    *,
    also: "tuple[str, ...]" = (),
    env: "dict[str, str] | None" = None,
    workers: int = 0,
) -> "tuple[list[str], list]":
    """Run one hermetic contract over EVERY cell; answer (selected nodeids, records).

    *also* names further node targets for the SAME session, which is what lets
    a contract and its positive control be observed in one run -- the only
    place the emitter's treatment of the two can be compared without a second
    session's differences confounding it. *env* adds to the inner run's environment, and
    *workers* runs it under that many xdist workers (none: in the one process).
    """
    observations = tmp_path / "observations"
    census = tmp_path / "census.json"
    (tmp_path / "injected_plugin.py").write_text(_CENSUS + plugin, encoding="utf-8")
    settings = {
        "PYTHONDONTWRITEBYTECODE": "1",
        "OTTO_CONFORMANCE_OBSERVATIONS": str(observations),
        # `all`, so the record set is the whole hermetic space rather than a
        # seeded sample -- an assertion over a random draw would be a
        # different assertion on every run.
        "OTTO_CONFORMANCE_CELLS": "all",
        _CENSUS_ENV_VAR: str(census),
        "PYTHONPATH": os.pathsep.join([str(tmp_path), os.environ.get("PYTHONPATH", "")]),
        **(env or {}),
    }
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            contract,
            *also,
            "-m",
            "conformance and not conformance_bed",
            "--no-cov",
            "-p",
            "no:randomly",
            f"-n{workers}",
            "-q",
            "--tb=no",
            "-p",
            "no:cacheprovider",
            "-p",
            "injected_plugin",
        ],
        env=conformance_child_env(**settings),
        cwd=str(CHECKOUT_ROOT),
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    assert census.exists(), f"the inner run never collected:\n{result.stdout}\n{result.stderr}"
    selected = json.loads(census.read_text(encoding="utf-8"))
    assert selected, f"the inner run selected nothing:\n{result.stdout}\n{result.stderr}"
    return selected, read_records(observations)


def _not_passed(records: list) -> str:
    """Every record that did not pass, one per line, with how it failed.

    The inner run is ``-q --tb=no`` with its output captured, so a set
    comparison over outcomes is the only trace a failing cell leaves in the
    outer log. Each record already names its cell (in the nodeid) and carries
    its ``failure_summary``; this puts them in the assertion message so a red
    run says WHICH cell went red and WHY, rather than only that one did.
    """
    return "\n".join(
        f"{record['nodeid']}: {record['outcome']}: {record.get('failure_summary')}"
        for record in records
        if record["outcome"] != PASSED
    )


def test_a_real_run_leaves_one_record_per_cell_it_exercised(tmp_path):
    """The base claim, against a real session: every item, one well-formed record."""
    selected, records = _run_conformance(tmp_path, _EXEC_CONTRACT)
    observations = [r for r in records if r["kind"] == "observation"]
    assert {r["nodeid"] for r in observations} == set(selected)
    assert {r["outcome"] for r in observations} == {PASSED}, _not_passed(observations)
    assert {r["venue"] for r in observations} == {"hermetic"}
    assert {r["surface"] for r in observations} == {"exec-exit-code"}
    assert all(r["contract"] == _EXEC_CONTRACT for r in observations)
    assert all(r["nodeid"].startswith(f"{_EXEC_CONTRACT}[") for r in observations)
    assert all(r["element"] for r in observations), "every record must name its element"
    # One file per cell, not one file overwritten by the last cell.
    assert len({r["cell_label"] for r in observations}) == len(observations)


def test_a_failing_cell_cannot_leave_a_passing_record(tmp_path):
    """★ THE MUTATION THAT MATTERS. A record written from inside a contract,
    before its assertions run, would say ``passed`` here -- a green record
    vouching for a red test, which is the fabrication the matrix exists to
    prevent.

    Scoped to the injected cell in both directions: the failure must appear on
    exactly that cell, and the untouched cells must still read ``passed``. An
    assertion that merely counted failures would also pass if the emitter had
    turned every cell red.
    """
    selected, records = _run_conformance(tmp_path, _EXEC_CONTRACT, plugin=_INJECT_FOUR_ENDINGS)
    by_cell = {r["cell_label"]: r for r in records if r["kind"] == "observation"}
    assert len(by_cell) == len(selected)
    failed = [label for label, r in by_cell.items() if r["outcome"] == FAILED]
    assert len(failed) == 1, f"the injected failure did not land on exactly one cell: {failed}"
    assert "busybox-1.16.1" in failed[0], f"it landed on the wrong cell: {failed}"
    assert "INJECTED" in by_cell[failed[0]]["failure_summary"]
    assert by_cell[failed[0]]["evidential"] is True
    injected = ("busybox-1.16.1", "busybox-1.21.1", "busybox-1.28.1", "busybox-1.31.0")
    untouched = {
        label: r["outcome"]
        for label, r in by_cell.items()
        if not any(marker in label for marker in injected)
    }
    assert set(untouched.values()) == {PASSED}, f"unrelated cells moved too: {untouched}"


def test_a_skipped_cell_cannot_leave_a_passing_record(tmp_path):
    """A skip inside a drawn cell reports success for a contract nobody ran.

    Same session as the failure injection above -- one subprocess, two
    injected conditions -- so this costs a dictionary lookup rather than
    another real run.
    """
    _, records = _run_conformance(tmp_path, _EXEC_CONTRACT, plugin=_INJECT_FOUR_ENDINGS)
    by_cell = {r["cell_label"]: r for r in records if r["kind"] == "observation"}
    in_body = next(label for label in by_cell if "busybox-1.21.1" in label)
    assert by_cell[in_body]["outcome"] == SKIPPED, (
        f"the injected skip did not reach its own cell: {by_cell[in_body]}"
    )
    assert by_cell[in_body]["evidential"] is False, (
        "a skipped cell must not be foldable into a verdict"
    )
    # Scoped: the injection must not have skipped anything it was not aimed at.
    untouched = {label: r["outcome"] for label, r in by_cell.items() if "busybox-" not in label}
    assert set(untouched.values()) == {PASSED}, f"unrelated cells moved too: {untouched}"


def test_a_cell_that_passed_its_body_and_failed_teardown_is_not_a_pass(tmp_path):
    """WHY THE RECORD IS WRITTEN AT TEARDOWN AND NOT AT CALL.

    This cell's contract ran and its assertions held; its teardown then
    raised, so the cell was not left as it was found. An emitter reading the
    CALL phase sees ``passed`` and has no way to learn otherwise -- MEASURED,
    that mutation turns this test red and nothing else in this file notices.
    """
    _, records = _run_conformance(tmp_path, _EXEC_CONTRACT, plugin=_INJECT_FOUR_ENDINGS)
    by_cell = {r["cell_label"]: r for r in records if r["kind"] == "observation"}
    errored = [label for label, r in by_cell.items() if r["outcome"] == ERROR]
    assert len(errored) == 1, f"the injected teardown failure hit {errored}, not one cell"
    assert "busybox-1.28.1" in errored[0], f"it landed on the wrong cell: {errored}"
    assert by_cell[errored[0]]["evidential"] is False


def test_a_cell_skipped_before_its_body_still_leaves_a_record(tmp_path):
    """Silence would be indistinguishable from "never drawn".

    A cell skipped at setup was DRAWN and then not measured, which is a
    different sentence from one the run never reached -- and the second is
    what the collate step must be told, or an undrawn cell and a suppressed
    one fold identically.
    """
    selected, records = _run_conformance(tmp_path, _EXEC_CONTRACT, plugin=_INJECT_FOUR_ENDINGS)
    by_cell = {r["cell_label"]: r for r in records if r["kind"] == "observation"}
    assert {r["nodeid"] for r in by_cell.values()} == set(selected), (
        "a cell that never reached its body left no record at all; "
        f"{len(selected)} items ran and {len(by_cell)} were recorded"
    )
    at_setup = next(label for label in by_cell if "busybox-1.31.0" in label)
    assert by_cell[at_setup]["outcome"] == SKIPPED
    assert by_cell[at_setup]["evidential"] is False


def test_a_cell_a_contract_excludes_leaves_an_exclusion_record_not_silence(tmp_path):
    """The only source the artifact's ``not_observable`` list can have.

    An excluded cell generates no item, so no report hook can ever see it --
    and RE-MEASURED 2026-08-24 over ``bed_space()``'s 49 cells, the bed's real
    narrowings put 3 cells outside transfer and 7 outside timeout, the latter
    covering every element of all three Zephyr profiles. Those rows therefore
    need an EMPTY ``observed_on``, a state only ``not-observable`` permits.
    """
    selected, records = _run_conformance(
        tmp_path, _TRANSFER_CONTRACT, plugin=_INJECT_DOMAIN_NARROWING
    )
    observations = [r for r in records if r["kind"] == "observation"]
    exclusions = [r for r in records if r["kind"] == DOMAIN_EXCLUSION]
    assert {r["nodeid"] for r in observations} == set(selected)
    assert exclusions, "the narrowed-away cells left no trace at all"
    assert all("busybox" in r["element"] for r in exclusions)
    assert all("busybox" not in r["element"] for r in observations)
    assert all(r["contract"] == _TRANSFER_CONTRACT for r in exclusions)
    assert all("applicable_cell" in r["probed"] for r in exclusions)
    assert all(r["probe_result"].startswith("False") for r in exclusions)


def test_a_run_that_exercises_no_contract_writes_nothing(tmp_path):
    """``make coverage``'s path-less legs collect this tree and deselect every
    item of it. An emitter that wrote exclusion records regardless would have
    every unit lane in the suite depositing conformance evidence.

    THE DOMAIN NARROWING IS INJECTED HERE TOO, and that is what gives this
    test teeth. Collection happens before mark filtering, so the excluded
    cells ARE captured even in a run that then executes nothing -- but the
    hermetic venue narrows nothing of its own, so without the injection there
    would be no exclusion to withhold and the test would pass whether the gate
    existed or not. MEASURED: dropping the gate leaves this green without the
    injection and red with it.
    """
    observations = tmp_path / "observations"
    (tmp_path / "injected_plugin.py").write_text(_INJECT_DOMAIN_NARROWING, encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/conformance",
            "-m",
            "not conformance",
            "--no-cov",
            "-n0",
            "-q",
            "-p",
            "no:cacheprovider",
            "-p",
            "injected_plugin",
        ],
        env=conformance_child_env(
            PYTHONDONTWRITEBYTECODE="1",
            OTTO_CONFORMANCE_OBSERVATIONS=str(observations),
            OTTO_CONFORMANCE_CELLS="all",
            PYTHONPATH=os.pathsep.join([str(tmp_path), os.environ.get("PYTHONPATH", "")]),
        ),
        cwd=str(CHECKOUT_ROOT),
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    assert "deselected" in result.stdout, f"the shape under test did not occur:\n{result.stdout}"
    assert read_records(observations) == []


# --------------------------------------------------------------------------
# THE POSITIVE CONTROLS -- §5's central requirement
# --------------------------------------------------------------------------
#
# "A `measured-ok` cell whose positive control is missing is a defect in the
# same class the matrix exists to expose." The schema already refuses a cell
# that OMITS the field and refuses a value that is not nodeid-shaped; what it
# structurally cannot do is follow the pointer. These do, and the last of the
# three checks is the one the item exists for: the named nodeid is resolved
# against a REAL collection, because a string that merely looks well formed is
# precisely the failure this artifact must not accept on trust.

_EXEC_CONTROL = (
    "tests/conformance/test_exec_contract.py"
    "::test_control_the_exit_code_channel_reports_more_than_one_code"
)


@pytest.fixture(scope="module")
def bed_nodeids() -> "set[str]":
    """Every nodeid the BED venue really collects -- the resolution target.

    BED and not hermetic, per the ruling of 2026-08-24: hermetic cells carry
    elements no lab declares (``axes_for('busybox-1.16.1')`` raises), so they
    populate no matrix cell and can never be a cell's evidence. Module-scoped
    because it is a subprocess collection; measured at ~1s wall for all 565
    items, and it opens nothing.
    """
    return set(collect_conformance_nodeids(bed=True))


def test_every_surface_has_exactly_one_positive_control():
    """Both directions, so a control deleted, renamed or misfiled fails HERE.

    A surface with no control could never carry a ``measured-ok`` cell at all
    (``positive_control_for`` raises), which is the right outcome but a
    confusing place to discover it; a surface with two would make "the
    control" ambiguous and let collation pick the weaker one.
    """
    by_surface: "dict[str, list[str]]" = {}
    for control in discover_controls():
        by_surface.setdefault(control.surface, []).append(control.nodeid)
    assert sorted(by_surface) == sorted(surface.id for surface in SURFACES), (
        f"controls name surfaces {sorted(by_surface)}, the matrix declares "
        f"{sorted(s.id for s in SURFACES)}"
    )
    assert {s: ids for s, ids in by_surface.items() if len(ids) != 1} == {}


def _walked(path: Path) -> list[str]:
    from tests.conformance._controls import walk_test_functions

    return [nodeid for nodeid, _node in walk_test_functions(path)]


def test_the_conformance_walk_sees_an_edit_that_keeps_the_size_and_the_mtime(tmp_path, monkeypatch):
    """The parse is memoised on the file's TEXT, so no rewrite can be served a stale tree.

    The rewrite keeps the byte count and is stamped back to the first write's
    mtime: exactly what a key on ``(mtime, size)`` cannot tell apart.
    """
    from tests.conformance import _controls

    monkeypatch.setattr(_controls, "CHECKOUT_ROOT", tmp_path)
    path = tmp_path / "test_walked.py"
    path.write_text("def test_aa():\n    pass\n", encoding="utf-8")
    first = path.stat()
    assert _walked(path) == ["test_walked.py::test_aa"]
    path.write_text("def test_bb():\n    pass\n", encoding="utf-8")
    os.utime(path, ns=(first.st_atime_ns, first.st_mtime_ns))
    assert (path.stat().st_size, path.stat().st_mtime_ns) == (first.st_size, first.st_mtime_ns)
    assert _walked(path) == ["test_walked.py::test_bb"]


def test_the_conformance_walk_parses_each_content_once(tmp_path, monkeypatch):
    """``discover_controls`` runs thousands of times per file; unchanged text is parsed once."""
    import ast

    from tests.conformance import _controls

    monkeypatch.setattr(_controls, "CHECKOUT_ROOT", tmp_path)
    path = tmp_path / "test_walked_once.py"
    # The cache is process-wide, so the text is unique to this run.
    path.write_text(f"# {tmp_path}\ndef test_once():\n    pass\n", encoding="utf-8")
    parses: list[str] = []
    real_parse = ast.parse

    def counting_parse(source, *args, **kwargs):
        parses.append(kwargs.get("filename", ""))
        return real_parse(source, *args, **kwargs)

    monkeypatch.setattr(ast, "parse", counting_parse)
    assert _walked(path) == _walked(path) == ["test_walked_once.py::test_once"]
    assert parses == [str(path)]


def test_a_positive_control_is_never_counted_as_a_contract():
    """The exclusion that keeps a control out of the matrix's ROWS.

    Both take ``resolved_cell``, so without the marker every control would
    arrive as a new surface -- and the artifact would then grow seven rows
    whose "contract" is a test about an instrument. Asserted as a disjointness
    AND as the unchanged contract set, because a discovery bug that dropped
    every control by dropping every test would satisfy the first alone.
    """
    contracts = set(discover_contracts())
    controls = {control.nodeid for control in discover_controls()}
    assert contracts.isdisjoint(controls), f"counted as contracts: {sorted(contracts & controls)}"
    assert contracts == {surface.contract for surface in SURFACES}


def test_no_positive_control_declares_a_surface_the_matrix_does_not_have():
    """A marker whose argument this cannot read is a loud failure, not a demotion.

    ``control_surface_of`` answers ``""`` for a marker it cannot resolve to a
    single string literal, which lands here rather than silently reclassifying
    the test as a contract.
    """
    known = {surface.id for surface in SURFACES}
    stray = [c.nodeid for c in discover_controls() if c.surface not in known]
    assert stray == [], f"controls declaring an unknown surface: {stray}"


def test_every_control_runs_on_exactly_the_cells_its_contract_runs_on(bed_nodeids):
    """§5's "a control passing on ``gnu`` says nothing about ``busybox-1.16.1``".

    Asserted against a REAL bed collection and not by reading the source: what
    decides a control's cells is ``tests/conformance/conftest.py``'s
    ``pytest_generate_tests``, through the module-level ``applicable_cell``
    the control inherits, and only collection knows what that produced. So a
    control moved to a module with a different domain -- or a domain narrowed
    for the contract and not for its control -- fails here.

    Compares the PARAMETRIZATIONS rather than the counts. A control that ran
    on the right NUMBER of the wrong cells satisfies a count and is exactly
    the thing this item is about.
    """
    for surface in SURFACES:
        control = positive_control_for(surface.id)
        contract_cells = {
            nodeid[len(surface.contract) :]
            for nodeid in bed_nodeids
            if nodeid.startswith(f"{surface.contract}[")
        }
        control_cells = {
            nodeid[len(control) :] for nodeid in bed_nodeids if nodeid.startswith(f"{control}[")
        }
        assert contract_cells, f"{surface.id}: the contract itself collected no cells"
        assert control_cells == contract_cells, (
            f"{surface.id}: its control runs on {sorted(control_cells - contract_cells)} "
            f"that the contract does not, and misses "
            f"{sorted(contract_cells - control_cells)} that it does"
        )


def test_the_committed_matrix_names_only_controls_that_resolve(committed, bed_nodeids):
    """The live guard over the artifact, at the cell AND at every route.

    ★ THIS DOCSTRING USED TO SAY IT WAS VACUOUS -- "every committed cell is
    ``untested``, so this searches an empty set". That was written when the
    artifact was empty and has been FALSE since the collate step first ran:
    the committed matrix holds 41 ``measured-ok`` cells, each citing a
    control, and every passing route now cites one of its own. The identical
    stale claim was found in a neighbouring guard while the per-cell breakdown
    was added, and the reason it matters both times is that a guard describing
    itself as weaker than it is invites being deleted.
    """
    assert positive_control_errors(committed, collected=bed_nodeids) == []


def _measured_ok_at(committed: dict, control: "str | None", **overrides) -> "tuple[dict, tuple]":
    """The complete ``measured-ok`` fixture with its control replaced, injected."""
    cell = {**COMPLETE_MEASURED_OK, **overrides}
    if control is None:
        cell.pop("positive_control", None)
    else:
        cell["positive_control"] = control
    return _with_cell(committed, cell, TRANSFER_X_ZEPHYR37)


def _control_errors(injected: "tuple[dict, tuple]", collected: "set[str] | None") -> "list[str]":
    """Errors raised AT the injected cell, and nowhere else.

    Scoped exactly as ``_rejects`` is, and for the reason Task 1 measured: an
    unscoped assertion goes red for a cell the injection was not aimed at, and
    a guard that can fail for a reason it is not about invites someone to
    "fix" it by weakening the thing it guards.
    """
    document, under = injected
    where = ".".join(str(part) for part in under)
    return [
        error for error in positive_control_errors(document, collected) if error.startswith(where)
    ]


def test_a_fully_evidenced_measured_ok_cell_passes_the_control_guard(committed, bed_nodeids):
    """THE CONTROL FOR EVERY REJECTION BELOW.

    A guard that rejected everything would satisfy each negative test in this
    section and nothing else here would notice -- which is the very defect the
    section is about, one level up.
    """
    assert _control_errors(_measured_ok_at(committed, None), bed_nodeids) == []
    assert (
        _control_errors(
            _measured_ok_at(committed, COMPLETE_MEASURED_OK["positive_control"]), bed_nodeids
        )
        == []
    )


def test_a_measured_ok_cell_naming_another_surfaces_control_is_rejected(committed, bed_nodeids):
    """Right shape, real test, really collected -- and still not evidence for THIS row.

    The framing control run on this cell's own element: everything a shape
    check or a collection lookup can see is correct, and it proves nothing
    about the transfer roundtrip.
    """
    other = positive_control_for("exec-framing")
    # A command control's cells carry their entry (`tests/conformance/_entry.py`).
    named = f"{other}[bed-zephyr[zephyr37_fat:telnet:console:run]]"
    assert named in bed_nodeids, "the fixture must name a control that really is collected"
    errors = _control_errors(_measured_ok_at(committed, named), bed_nodeids)
    assert errors, "a cell citing another surface's control was accepted"
    assert "is not this surface's control" in errors[0], errors


def test_a_measured_ok_cell_whose_control_ran_on_an_unobserved_element_is_rejected(
    committed, bed_nodeids
):
    """The right control, really collected, on an element this verdict does NOT rest on.

    ``zephyr37_lfs`` is in this fixture's ``observed_on`` and ``bb1161`` is not
    in the profile at all, so the second is the honest hostile case: evidence
    gathered on a BusyBox guest cited by a Zephyr cell. Nothing about the
    string says so.
    """
    named = f"{positive_control_for('transfer-roundtrip')}[bed-busybox[bb1161:telnet:shell]]"
    assert named in bed_nodeids, "the fixture must name a control that really is collected"
    errors = _control_errors(_measured_ok_at(committed, named), bed_nodeids)
    assert errors, "a cell citing a control run on another profile's element was accepted"
    assert "is not this surface's control" in errors[0], errors


def _route_at(committed: dict, control: "str | None", index: int = 0) -> "tuple[dict, tuple]":
    """The ``measured-ok`` fixture with ONE route's own citation replaced, injected.

    The cell-level ``positive_control`` is left alone, so what the assertions
    below prove is that the ROUTE's citation was judged -- not that the cell
    was rejected for something else it was carrying.
    """
    entries = copy.deepcopy(COMPLETE_MEASURED_OK["observed_cells"])
    if control is None:
        entries[index].pop("positive_control", None)
    else:
        entries[index]["positive_control"] = control
    return _with_cell(
        committed, COMPLETE_MEASURED_OK | {"observed_cells": entries}, TRANSFER_X_ZEPHYR37
    )


def test_a_routes_control_run_on_another_route_of_the_same_device_is_rejected(
    committed, bed_nodeids
):
    """★ PER CELL, NOT PER ELEMENT -- and TWO weaker rules would pass this guard's
    first draft.

    ★ I WROTE THIS ON ``zephyr37_fat`` FIRST, AND IT WAS A GUARD THAT COULD NOT
    FAIL. That element draws exactly ONE bed cell, so "the control ran on this
    cell" and "the control ran somewhere on this device" are the SAME
    STATEMENT there -- the check weakened from per-cell to per-element stayed
    GREEN under mutation, which is the one thing this whole item is about. The
    hostile condition has to be a device with more than one route, and
    ``bb1161`` has exactly two.

    So the injected citation is this surface's control, really collected, on a
    route of the very device the verdict rests on:
    :func:`acceptable_controls` accepts it, an element-scoped route rule would
    accept it, and it is still not evidence -- it proves the roundtrip
    comparison could go red over ``nc`` and it is cited under ``shell``, which
    is where the page's whole positive claim about this row lives. otto's
    ``nc`` gap is a per-cell defect; ``test1`` draws eight cells over four
    transfer backends. "Somewhere on this device" is the weakening
    ``observed_cells`` exists to retire, restored at the level below.
    """
    control = positive_control_for("transfer-roundtrip")
    neighbour = f"{control}[bed-busybox[bb1161:telnet:nc]]"
    assert neighbour in bed_nodeids, "the fixture must name a control that really is collected"
    assert neighbour in acceptable_controls(
        "transfer-roundtrip", list(COMPLETE_MEASURED_BROKEN["observed_on"])
    ), "this guard is pointless unless the CELL-level rule would have accepted it"
    entries = copy.deepcopy(COMPLETE_MEASURED_BROKEN["observed_cells"])
    survivor = next(entry for entry in entries if entry["outcome"] == "passed")
    assert survivor["cell_label"] != "bed-busybox[bb1161:telnet:nc]"
    assert survivor["element"] == "bb1161", (
        "the injected citation must come from ANOTHER CELL OF THE SAME DEVICE, or a "
        "rule scoped to the element would refuse it too and this guard proves nothing"
    )
    survivor["positive_control"] = neighbour
    injected = _with_cell(
        committed,
        COMPLETE_MEASURED_BROKEN | {"observed_cells": entries},
        TRANSFER_X_BUSYBOX1161,
    )
    errors = _control_errors(injected, bed_nodeids)
    assert errors, "a route citing the control from another route of the same device passed"
    assert "does not back THIS route" in errors[0], errors
    assert "bed-busybox[bb1161:telnet:shell]" in errors[0], errors


def test_a_routes_control_from_another_surface_is_rejected(committed, bed_nodeids):
    """The framing control, on exactly the right cell, backing the roundtrip's route.

    Everything a shape check can see is right and it says nothing about
    whether the roundtrip comparison could reject a corrupted byte there.
    """
    named = f"{positive_control_for('exec-framing')}[bed-zephyr[zephyr37_fat:telnet:console:run]]"
    assert named in bed_nodeids, "the fixture must name a control that really is collected"
    errors = _control_errors(_route_at(committed, named), bed_nodeids)
    assert errors, "a route citing another surface's control was accepted"
    assert "does not back THIS route" in errors[0], errors


def test_a_routes_control_that_collection_never_produces_is_rejected(committed, bed_nodeids):
    """Resolution against COLLECTION, at the route.

    The citation is derivable, correct and aimed at its own cell -- the only
    thing wrong with it is that nothing collects that id. INJECTED on the
    collection side, because the tree and its collection agree today, and both
    rows are asserted so this cannot pass by rejecting either way.
    """
    named = COMPLETE_MEASURED_OK["observed_cells"][0]["positive_control"]
    assert named in bed_nodeids, "the fixture's route control must really be collected"
    assert _control_errors(_route_at(committed, named), bed_nodeids) == []
    errors = _control_errors(_route_at(committed, named), bed_nodeids - {named})
    assert errors, "a route naming a nodeid nothing collects was accepted"
    assert "NO collected test has that id" in errors[0], errors


def test_a_control_the_tree_promises_but_collection_never_produces_is_rejected(
    committed, bed_nodeids
):
    """THE CHECK THIS ITEM EXISTS FOR: resolution against COLLECTION, not against a string.

    The injected nodeid passes every derivable test -- it is the right
    surface's control, parametrized on a cell of an element the verdict rests
    on, and built by the very function ``conftest.py`` passes as ``ids=``. The
    only thing wrong with it is that no collected test has that id, and the
    hostile condition is INJECTED on the collection side rather than inherited
    (the tree and its collection agree today, which is why the honest way to
    exercise the disagreement is to withhold the id).

    Both rows, so this cannot pass by rejecting either way.
    """
    named = COMPLETE_MEASURED_OK["positive_control"]
    assert named in bed_nodeids, "the fixture's control must really be collected"
    injected = _measured_ok_at(committed, named)
    assert _control_errors(injected, bed_nodeids) == []
    errors = _control_errors(injected, bed_nodeids - {named})
    assert errors, "a cell naming a nodeid nothing collects was accepted"
    assert "NO collected test has that id" in errors[0], errors


def test_an_unparametrized_control_is_not_accepted_as_evidence(committed, bed_nodeids):
    """A control that ran SOMEWHERE is not a control that ran on this cell.

    The unparametrized nodeid is a real test function and would resolve
    against a naive substring check; it names no cell, so it cannot be
    evidence about one.
    """
    errors = _control_errors(
        _measured_ok_at(committed, positive_control_for("transfer-roundtrip")), bed_nodeids
    )
    assert errors, "a cell citing an unparametrized control was accepted"
    assert "is not this surface's control" in errors[0], errors


def test_a_control_is_cited_per_contract_space(monkeypatch):
    """The acceptable citations are the control joined to the labels of THIS
    contract's space (``space_for``), not one label map shared by every contract.

    Marked with entries, the roundtrip contract draws one cell per
    ``(element, term)`` crossed with its entries, so ``bb1161`` -- two cells over
    ``telnet`` entry-less -- is cited by the projected cell under each entry,
    and the entry-less spelling is no longer acceptable.
    """
    control = positive_control_for("transfer-roundtrip")
    before = acceptable_controls("transfer-roundtrip", ["bb1161"])
    assert f"{control}[bed-busybox[bb1161:telnet:nc]]" in before
    _marks_with_entries(monkeypatch, _TRANSFER_CONTRACT, ["run", "exec"])
    expected = {
        f"{control}[{cell_label(resolved)}]"
        for resolved in space_for(_TRANSFER_CONTRACT, bed_space())
        if resolved.cell.element == "bb1161"
    }
    assert len(expected) == 2
    assert all(nodeid.endswith((":run]]", ":exec]]")) for nodeid in expected), expected
    assert acceptable_controls("transfer-roundtrip", ["bb1161"]) == expected


def test_a_positive_control_leaves_a_control_record_and_never_an_observation(tmp_path):
    """A control's outcome is evidence about the INSTRUMENT, never about the host.

    One real session running a contract AND its control over every hermetic
    cell, so the two are compared under identical conditions. Three claims,
    and the third is the one Task 4 added:

    1. the contract's eight items each leave an OBSERVATION;
    2. the control's eight leave NONE -- which is what stops a control's green
       from ever becoming a cell's verdict, or from arriving at the collator as
       an observation whose ``surface`` is ``null``;
    3. the control's eight each leave a ``control`` record instead, naming the
       surface its MARKER declares. Without that record the collator could only
       CONSTRUCT a positive-control nodeid, which publishes "a test with this
       name is collected" -- wiring, not evidence. A control that ran and
       FAILED would then still be cited by a ``measured-ok`` cell.

    Scoped in both directions: a bug that stopped the emitter writing anything
    would satisfy claim 2 on its own, and claim 3 refuses it.
    """
    selected, records = _run_conformance(tmp_path, _EXEC_CONTRACT, also=(_EXEC_CONTROL,))
    assert any(nodeid.startswith(_EXEC_CONTROL) for nodeid in selected), (
        f"the inner run never selected the control: {selected}"
    )
    observations = [record for record in records if record["kind"] == "observation"]
    assert {record["nodeid"] for record in observations} == {
        nodeid for nodeid in selected if nodeid.startswith(_EXEC_CONTRACT)
    }
    assert [r for r in observations if r["contract"] == _EXEC_CONTROL] == [], (
        "a control's result must never arrive as an observation about the host"
    )
    controls = [record for record in records if record["kind"] == CONTROL]
    assert {record["nodeid"] for record in controls} == {
        nodeid for nodeid in selected if nodeid.startswith(_EXEC_CONTROL)
    }, "every control item must leave a control record naming the cell it ran on"
    assert {record["surface"] for record in controls} == {"exec-exit-code"}
    assert {record["outcome"] for record in controls} == {PASSED}, _not_passed(records)
    assert all(record["surface"] is not None for record in records), (
        f"a record carries surface: null, which only a non-contract can produce: {records}"
    )


_FRAMING_CONTRACT = (
    "tests/conformance/test_exec_contract.py::test_exec_frames_output_without_prompt_noise"
)
_FRAMING_CONTROL = (
    "tests/conformance/test_exec_contract.py::test_control_the_framing_check_sees_planted_pollution"
)
#: The command contract that narrows its observable from its own body.
_OUTPUT_CONTRACT = (
    "tests/conformance/test_output_contract.py::test_a_commands_value_is_its_exact_output"
)


def test_a_control_record_names_the_surface_its_own_marker_declares(tmp_path):
    """★ AND NOT THE ONE ITS MODULE OR ITS NAME SUGGESTS. MEASURED, after a green mutation.

    A collator writing ``measured-ok`` asks whether the instrument for THIS
    surface proved itself on this cell, so a control record that named the
    wrong surface would let the framing control vouch for the exit-code row.

    The cell chosen is the one an inference gets WRONG. Three of this tree's
    seven controls live in ``test_exec_contract.py``, so any rule keyed on the
    MODULE (or on ``"exec" in nodeid``) answers one surface for all three -- and
    a guard that ran only the exit-code control would agree with that rule by
    coincidence and prove nothing. This runs the FRAMING one and requires
    ``exec-framing``. Recorded because the first version of this file used the
    exit-code control and stayed GREEN when the marker read was replaced with
    exactly that inference.
    """
    _, records = _run_conformance(tmp_path, _FRAMING_CONTRACT, also=(_FRAMING_CONTROL,))
    controls = [record for record in records if record["kind"] == CONTROL]
    assert controls, "the inner run left no control record"
    assert {record["surface"] for record in controls} == {"exec-framing"}, (
        f"a control record named {sorted({r['surface'] for r in controls})}, not the surface "
        f"its @pytest.mark.positive_control marker declares"
    )
    assert all(record["contract"] == _FRAMING_CONTROL for record in controls)


def test_the_observable_a_contract_notes_is_the_one_that_reaches_the_record(tmp_path):
    """★ THE REFINEMENT'S WHOLE PATH, end to end. MEASURED, after a green mutation.

    The marker's template is the floor; :func:`~tests.conformance._observable.note_observable`
    is what makes an observable genuinely per-cell, and it is the half §5 asks
    the field for -- shell-history is provable on bash and not at all on the
    BusyBox guests. Nothing proved that a noted observable ever REACHED a
    record: with the note discarded and the template used instead, every guard
    in this file and in ``tests/unit/test_conformance_bed.py`` stayed green,
    because the only guard that had ever seen a note called the contract
    directly and never went near the emitter.

    So this asserts BOTH halves against a real session: the record carries what
    the body noted, AND it is NOT the bare template. The second is what the
    mutation defeats; without it, a template that happened to contain the same
    words would satisfy the first.
    """
    _, records = _run_conformance(tmp_path, _OUTPUT_CONTRACT)
    observations = [record for record in records if record["kind"] == "observation"]
    assert observations, "the inner run left no observation"
    template = next(
        entry.template for entry in discover_observables() if entry.contract == _OUTPUT_CONTRACT
    )
    for record in observations:
        observable = record["observable"]
        assert "every row of the table `otto.testing.EXACT_OUTPUT_CASES`" in observable, (
            f"{record['cell_label']}: the record carries {observable!r}, which is not what "
            f"the contract's body noted -- the refinement never reached the emitter"
        )
        assert not template.startswith(observable[:80]), (
            f"{record['cell_label']}: the record carries the marker's TEMPLATE, so a "
            f"contract's per-cell narrowing is being discarded"
        )


def test_the_observable_marker_is_registered():
    """An unregistered marker is a WARNING, and this repository turns warnings into errors."""
    registered = [
        line
        for line in (CHECKOUT_ROOT / "pyproject.toml").read_text().splitlines()
        if line.strip().startswith(f'"{OBSERVABLE_MARK}(')
    ]
    assert len(registered) == 1, f"`{OBSERVABLE_MARK}` is registered {len(registered)} times"


def test_the_control_marker_is_registered(committed):
    """An unregistered marker is a WARNING, and this repository turns warnings into errors.

    Pinned rather than trusted to the run: ``filterwarnings = ["error"]``
    means a missing registration fails the conformance lane and not this one,
    which is a long way from the edit that caused it.
    """
    registered = [
        line
        for line in (CHECKOUT_ROOT / "pyproject.toml").read_text().splitlines()
        if line.strip().startswith(f'"{CONTROL_MARK}(')
    ]
    assert len(registered) == 1, f"`{CONTROL_MARK}` is registered {len(registered)} times"


# --------------------------------------------------------------------------
# THE CONTROLS' OWN CONTROL -- a host whose observable CANNOT MOVE
# --------------------------------------------------------------------------
#
# The guards above establish that each surface HAS a control, that it runs on
# the right cells, and that a cell may only cite it as evidence. None of them
# can see whether the control's BODY asserts anything, and that is the exact
# defect this whole item exists to prevent, one level up: a control made
# VACUOUS -- `assert True`, or an assertion already true of every host --
# would satisfy every one of them while proving nothing, and the matrix would
# then publish `measured-ok` cells backed by a nodeid that vouches for
# nothing.
#
# So each control is driven twice against a fake host, in the two directions
# that together pin it:
#
#   * against a host whose observable MOVES, it must PASS -- without this
#     half, a control mutated to `assert False` would satisfy the other one;
#   * against a host whose observable CANNOT MOVE, it must FAIL -- and this
#     is the half a vacuous control cannot survive.
#
# NOT `tests/unit/test_conformance_bed.py`'s `_ScriptedHost`, and the
# difference is the question rather than the machinery. That harness asks
# *does this CONTRACT catch a LYING product?* and drives the seven contracts
# against nine lies. This one asks *does this CONTROL catch an IMMOVABLE
# observable?*, which needs a host that also puts and gets files, and needs
# each control's own particular kind of inertness. Two questions, two
# fixtures, each named for the one it answers.


def _printf(command: str) -> str:
    """What the POSIX vocabulary's two ``printf`` spellings print.

    A real (tiny) implementation rather than a lookup keyed by the exact
    command string: the stimuli are built from tokens in
    ``tests/conformance/_vocabulary.py``, and a table here would have to
    restate them and could then disagree. Both spellings this suite uses are
    ``%s\\n`` repeated, so the arguments joined by newlines is the answer.
    """
    parts = shlex.split(command)
    return "\n".join(parts[2:])


def _after(command: str, template: "str | None") -> "str | None":
    """The ``{path}`` *command* fills into *template* (a trailing ``{path}``), or ``None``.

    The path comes back unquoted, as the host's shell would read the word.
    """
    if template is None:
        return None
    head = template.format(path="")
    return _unquoted(command[len(head) :]) if command.startswith(head) else None


def _unquoted(word: str) -> str:
    """The one word a shell reads *word* as."""
    return " ".join(shlex.split(word))


def _filled(command: str, template: str) -> "dict[str, str] | None":
    """The fields *command* fills into *template*, the path unquoted; ``None`` on no match."""
    pattern = re.escape(template)
    for field in ("path", "octal", "hex"):
        pattern = pattern.replace(re.escape(f"{{{field}}}"), f"(?P<{field}>.+?)")
    found = re.fullmatch(pattern, command)
    if found is None:
        return None
    fields = found.groupdict()
    fields["path"] = _unquoted(fields["path"])
    return fields


def _from_octal(octal: str) -> bytes:
    """The bytes a ``printf`` octal string (``\\NNN`` per byte) prints."""
    return bytes(int(digits, 8) for digits in re.findall(r"\\(\d{3})", octal))


#: The stride ``_FakeHost`` promises the progress bar. Small on purpose: the
#: progress contract sizes its payload as ``3 * stride + 17``, so 16 keeps this
#: harness's files at 65 bytes.
_FAKE_STRIDE = 16


class _FakeTransfer:
    """Just enough of a transfer backend for the contracts' readers to ask.

    Answers ``effective_progress_granularity`` as a real backend does -- from
    the INSTANCE, which is what ``test_progress_contract`` asks and what
    ``ScpFileTransfer`` overrides.

    AND IT ANSWERS A CAP, AND OWNS THE PER-FILE DISPATCHER. The batch control
    reads ``concurrency_limit`` to size its batch and WRAPS
    ``dispatch_per_file`` to count what is in flight, so a fake that carried
    neither would make that control watch nothing at all -- its peak would
    stay 0 and the row that must pass would go red for the harness's reason
    rather than the control's. One is the honest answer for a backend with no
    fan-out story (the base class answers the same), and the dispatcher is a
    PASSTHROUGH: it runs each file in turn, which is what a cap of one means,
    and it is deliberately not a copy of the real bounded implementation --
    ``tests/unit/host/test_transfer_dispatch.py`` measures that; what a control
    needs here is the seam.
    """

    def __init__(self, supports_mode: bool) -> None:
        self.supports_mode = supports_mode
        self.concurrency_limit = 1

    def effective_progress_granularity(self) -> ProgressGranularity:
        return ProgressGranularity(put=_FAKE_STRIDE, get=_FAKE_STRIDE)

    async def dispatch_per_file(self, src_files, transfer_one, *, concurrent):
        """Run *transfer_one* per source, keyed by source exactly as passed."""
        return {src: await transfer_one(src) for src in src_files}


class _FakeSession:
    """A named session of a :class:`_FakeHost`, answering as the user it was switched to."""

    def __init__(self, host: "_FakeHost") -> None:
        self._host = host
        self._user: "str | None" = None

    async def switch_user(self, user: str) -> None:
        self._user = user

    async def run(self, command, **options):
        if self._user is not None:
            options.setdefault("user", self._user)
        return await self._host.run(command, **options)


class _FakeHost:
    """A POSIX cell in memory, honest by default and IMMOVABLE on request.

    Answers only the commands the POSIX vocabulary names, plus the two the
    controls build (``stat -c %a`` and the removal). Anything else RAISES,
    for the reason ``_ScriptedHost`` gives: a permissive default would let a
    control that drifted onto a hard-coded spelling pass here and fail on the
    bed.

    Each *twist* freezes one observable, and each is named for the property it
    removes rather than for the control it defeats -- a twist is a claim about
    a HOST, and which control catches it is what the table below asserts.

    *watches_progress* is NOT a twist and is deliberately spelled as its own
    flag: it removes no observable and defeats no control, it says whether this
    row's control looks at a progress bar at all. Off by default, so the rows
    that do not (roundtrip, mode) build no Rich ``Progress`` -- see
    :meth:`_report_progress`.
    """

    def __init__(
        self, *twists: str, mode_support: bool = True, watches_progress: bool = False
    ) -> None:
        self._twists = frozenset(twists)
        self._watches_progress = watches_progress
        self._files: "dict[str, bytes]" = {}
        # The directories a recursive put created, tracked separately because an
        # EMPTY one is invisible in `_files` and is exactly what the recursive
        # surface is about.
        self._dirs: "set[str]" = set()
        self._modes: "dict[str, int]" = {}
        self._file_transfer = _FakeTransfer(mode_support)
        # The run session's shell state, the fields `state_read_command` prints.
        # An `exec` starts from a copy and leaves this as it was.
        self._state = {"cwd": "/home/fake", "run": "unset", "exec": "unset", "opts": ""}
        self._witnesses = fake_witnesses(POSIX)
        # The one checksum a host whose checksum never moves answers, once read.
        self._stuck_checksum: "str | None" = None
        # What a caching get answered first, by remote path.
        self._got_first: "dict[str, bytes]" = {}
        # Where a relative remote path starts: the login's home, or a put's
        # `default_dest_dir` when that is set, as a remote host resolves it.
        self.home = "/home/fake"
        self.default_dest_dir = Path()
        # Where the twisted host lands a relative put, when the harness names it.
        self.scratch: "Path | None" = None
        self.put_dirs_made: "list[str]" = []
        # Every destination a one-file or batch put was asked for, as given.
        self.put_dirs: "list[Path]" = []
        # What a server whose root is not the host's landed, under that root.
        self.server_root_files: "dict[str, bytes]" = {}
        # The value the last `printf` printed, for a host that answers a call late.
        self._previous_printf: "str | None" = None
        # Whether the shell traces each command, once asked to.
        self._traced = False
        # The `terminal` value this host refuses by name, as a container's entry does.
        self.refuses: "bool | None" = None
        # What a `send` left to read, one round per entry, and the prompt the
        # login left waiting.
        self._sent: "list[str]" = []
        self._waiting = "fake@fake:~$ "

    #: Which shell answers ``session_pid_command``: a cancel closes the session it ran on.
    session = 4242

    name = "fake"

    @contextlib.asynccontextmanager
    async def open_session(self, name: str, *, terminal: "bool | None" = None):
        """A named session whose commands this host answers as its own ``run`` does."""
        self._refuse(terminal)
        yield _FakeSession(self)

    #: What the options contract reads to pick its arms: a unix host's, which honours all three.
    capabilities = UnixHost.capabilities

    async def run(
        self,
        command,
        timeout=None,
        log=LogMode.NORMAL,
        expects=None,
        terminal=None,
        user=None,
        sudo=False,
    ):
        self._refuse(terminal)
        commands = [command] if isinstance(command, (str, ShellCommand)) else list(command)
        for one in commands:
            self._refuse_untypable(one)
            await self._stop_if_witnessed(one, timeout)
        return Results.collect(
            items=[
                self._logged(
                    self._who(one, user, sudo)
                    or self._prompted(one, expects)
                    or self._terminal_read(one, terminal, default=None)
                    or self._answer(one, timeout, self._state),
                    one.log if isinstance(one, ShellCommand) and one.log is not None else log,
                )
                for one in commands
            ]
        )

    async def exec(
        self,
        command,
        timeout=None,
        log=LogMode.NORMAL,
        expects=None,
        terminal=None,
        user=None,
        sudo=False,
    ) -> CommandResult:
        self._refuse(terminal)
        self._refuse_untypable(command)
        if isinstance(command, ShellCommand) and command.log is not None:
            log = command.log
        command = _without_padding(command)
        if (who := self._who(command, user, sudo)) is not None:
            return self._logged(who, log)
        if (read := self._terminal_read(command, terminal, default=True)) is not None:
            return self._logged(read, log)
        if (prompted := self._prompted(command, expects)) is not None:
            # A call that answers a prompt needs a shell, as on a real ssh cell.
            return self._logged(prompted, log)
        witnessed = self._witnesses.long_running_path(_outside_subshell(command))
        if witnessed is not None and timeout is None:
            await self._run_until_cancelled(witnessed)
        await self._stop_if_witnessed(command, timeout)
        return self._logged(self._answer(command, timeout, dict(self._state)), log)

    def _refuse(self, terminal: "bool | None") -> None:
        """Refuse the value this host was told to, by name."""
        if terminal is not None and terminal is self.refuses:
            raise terminal_refusal(host=self.name, terminal=terminal, reason="is refused here")

    def _refuse_untypable(self, command) -> None:
        """Refuse a command holding BEL whole, as otto does on a session with a terminal.

        The twisted hosts type it, or refuse it once its first half has run.
        """
        if not isinstance(command, str) or "\x07" not in command:
            return
        if "types-a-control-character" in self._twists:
            return
        if "types-half-of-a-refused-command" in self._twists:
            self._checksum_answer(command)
        raise UntypableCommandError(f"{self.name}: a BEL cannot be typed")

    def _who(self, command, user: "str | None", sudo: bool) -> "CommandResult | None":
        """The who-am-I command's answer as the *user* or ``sudo`` a call named, else as the
        login; ``None`` for another command.

        The call is framed with markers minted for it, as :meth:`_answer`'s is.
        """
        if command != POSIX.whoami_command:
            return None
        SessionMarkers.for_session(session_id=uuid.uuid4().hex[:_SESSION_ID_LEN])
        who = "root" if sudo else user or "fake"
        if "ignores-the-user-named" in self._twists:
            who = "fake"
        return CommandResult(status=Status.Success, output=who, command=command, retcode=0)

    def _terminal_read(
        self, command, terminal: "bool | None", *, default: "bool | None"
    ) -> "CommandResult | None":
        """The bare terminal read's answer under *terminal*, or ``None`` for any other call.

        This is an ``ssh`` cell whose login is not proxied: ``run``'s session has
        a terminal and is left to :meth:`_state_answer` (``None`` *default*, the
        state contract changes its settings); an unset ``exec``'s has one too
        (``True``), as a user's unset ``exec`` does; ``terminal=`` asks for
        either. The twisted host reads the run session's baseline whatever was
        asked.
        """
        if command != POSIX.terminal_read_command:
            return None
        mode = default if terminal is None else terminal
        if mode is None:
            return None
        value = (
            POSIX.terminal_baseline_answer
            if mode or "the-terminal-read-answers-one-value" in self._twists
            else _terminal_contract.UNREAD
        )
        return CommandResult(status=Status.Success, output=value, command=command, retcode=0)

    def _read_twice(self, command, expects) -> "CommandResult | None":
        """A command that offers ``aa`` once or twice and reads twice, answered by *expects*.

        Each offer the pattern matches is answered, as a tuple ``expects``
        answers repeatedly. The twisted hosts refuse a backreference as otto's
        composed pattern does, or answer the first offer only.
        """
        offers = {POSIX.expects_read_twice_command: 1, POSIX.expects_offered_twice_command: 2}
        if command not in offers or not expects:
            return None
        pattern, response = expects[0]
        if "expects-refuses-backreference" in self._twists and "\\1" in pattern:
            raise re.error("cannot refer to an open group", pattern, 19)
        answered = offers[command] if re.search(pattern, "aa") else 0
        if "expects-answers-once-only" in self._twists:
            answered = min(answered, 1)
        typed = response.rstrip("\n")
        first = typed if answered >= 1 else ""
        second = typed if answered >= 2 else ""
        again = "aa\n" * (offers[command] - 1)
        value = f"aa\nr1:{first}\n{again}r2:{second}"
        return CommandResult(status=Status.Success, output=value, command=command, retcode=0)

    async def send(self, text: str) -> None:
        """Type *text*: a line the vocabulary names is answered into the read buffer."""
        command = text.rstrip("\n")
        self._sent.append(f"{_printf(command)}\r\nfake@fake:~$ ")

    async def expect(self, pattern, timeout=None) -> str:
        """The read up to the prompt: every answer typed since the last, or one round behind.

        The twisted hosts read the round before (the waiting prompt first),
        or only the latest round.
        """
        if "expect-one-round-behind" in self._twists:
            self._sent.insert(0, self._waiting)
            self._waiting = self._sent.pop()
        if "expect-drops-earlier-rounds" in self._twists:
            self._sent = self._sent[-1:]
        text = "".join(self._sent)
        self._sent = []
        assert re.compile(pattern).search(text), text
        return text

    def _prompted(self, command, expects) -> "CommandResult | None":
        """The prompting command's answer: its prompt, then the line *expects* typed.

        ``None`` for any other command. The twisted host prints one value
        whatever was typed.
        """
        if isinstance(command, ShellCommand):
            expects = command.expects or expects
            command = command.cmd
        if (read := self._read_twice(command, expects)) is not None:
            return read
        if command != POSIX.prompting_command or not expects:
            return None
        typed = expects[0][1].rstrip("\n")
        if "every-prompt-answers-one-value" in self._twists:
            typed = "otto-cf-one-value"
        value = f"{POSIX.prompt_text}{typed}"
        return CommandResult(status=Status.Success, output=value, command=command, retcode=0)

    def _log_output(self, output: str, mode: LogMode = LogMode.NORMAL) -> None:
        """The real host's output seam, looked up on ``BaseHost`` at call time.

        At call time so a control that patches the seam on the class reaches
        this host as it reaches a real one.
        """
        BaseHost._log_output(self, output, mode)  # type: ignore[arg-type]

    def _logged(self, result: CommandResult, mode: LogMode) -> CommandResult:
        """Log *result*'s lines as a host does, through its seam unless a twist bypasses it."""
        for line in log_lines(result.output):
            if "the-log-bypasses-its-seam" in self._twists:
                if mode is not LogMode.NEVER:
                    _fake_output_logger.info(
                        f"{output_log_prefix(self.name)}{line}",
                        extra={"host": self, "relayed": line},
                    )
            else:
                self._log_output(line, mode)
        return result

    async def _run_until_cancelled(self, witnessed: str) -> None:
        """A witnessed command with no budget: relays its start token, then runs until cancelled.

        A cancel stops it through the real seam the cancel contract's control
        disables, read at call time: ``ShellSession``'s stop, which records
        the witnessed process as stopped when it runs. The session it ran on
        is then closed, so the next one is another shell.
        """
        self._witnesses.record(witnessed, RUNNING)
        self._log_output(STARTED_TOKEN)
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await self._stop_through_the_seam(witnessed)
            raise

    async def _stop_if_witnessed(self, command, timeout) -> None:
        """A witnessed command under a budget outlives it: stop it (:meth:`_stopped_at_budget`)."""
        if timeout is None or not isinstance(command, str):
            return
        witnessed = self._witnesses.long_running_path(_outside_subshell(command))
        if witnessed is not None:
            await self._stopped_at_budget(witnessed)

    async def _stopped_at_budget(self, witnessed: str) -> None:
        """A witnessed command that outlives its budget: stopped through the seam.

        The same seam a cancel takes (:meth:`_run_until_cancelled`), so a control
        that disables it sees the command running after the timeout too.
        """
        self._witnesses.record(witnessed, RUNNING)
        await self._stop_through_the_seam(witnessed)

    async def _stop_through_the_seam(self, witnessed: str) -> None:
        """Stop *witnessed* as a pooled ``exec``'s session is stopped, then close that session.

        ``ShellSession``'s stop, read at call time, on a session the pool
        disposes of; it records the witnessed process stopped when it runs.
        """

        def stopped() -> None:
            self._witnesses.record(witnessed, STOPPED)

        await ShellSession._stop_interrupted_command(
            _FakeShell(stopped), restore=None, disposable=True
        )
        self.session += 1

    def _answer(self, command: str, timeout, state: "dict[str, str]") -> CommandResult:
        # A real session frames the command with markers it minted; the framing
        # control needs an id of this host's to splice its scaffolding from.
        SessionMarkers.for_session(session_id=uuid.uuid4().hex[:_SESSION_ID_LEN])
        if "always-times-out" in self._twists:
            return CommandResult(
                status=Status.Error,
                output=f"Command timed out after {timeout}s; partial output discarded",
                command=command,
                retcode=-1,
                timed_out=True,
            )
        if timeout is not None and (
            command in {POSIX.long_running_command, POSIX.detached_long_running_command}
            or self._witnesses.long_running_path(_outside_subshell(command)) is not None
        ):
            return CommandResult(
                status=Status.Error,
                output=f"Command timed out after {timeout}s",
                command=command,
                retcode=-1,
                timed_out=True,
            )
        if (printed := self._witnesses.answer(command)) is not None:
            if printed and "every-process-reads-stopped" in self._twists:
                printed = STOPPED
            if printed == STOPPED and "every-process-reads-running" in self._twists:
                printed = RUNNING
            return CommandResult(status=Status.Success, output=printed, command=command, retcode=0)
        if "one-exit-code" in self._twists:
            return CommandResult(status=Status.Failed, output="", command=command, retcode=7)
        if "every-command-fails" in self._twists:
            return CommandResult(status=Status.Failed, output="", command=command, retcode=3)
        if "every-command-exits-143" in self._twists:
            return CommandResult(status=Status.Failed, output="", command=command, retcode=143)
        if command == POSIX.signal_lookalike_command:
            # The twisted host reads any status above 128 as a signal death.
            retcode = 15 if "rewrites-a-genuine-143" in self._twists else 143
            return CommandResult(status=Status.Failed, output="", command=command, retcode=retcode)
        case = next((one for one in POSIX.output_cases if one.command == command), None)
        if case is None and _is_state_command(command):
            return CommandResult(
                status=Status.Success,
                output=self._state_answer(command, state),
                command=command,
                retcode=0,
            )
        retcode, value = (
            (case.retcode, case.value)
            if case
            else (self._shell_option(command) or self._honest(command))
        )
        status = Status.Success if retcode == 0 else Status.Failed
        return CommandResult(status=status, output=value, command=command, retcode=retcode)

    def _state_answer(self, command: str, state: "dict[str, str]") -> str:
        """Apply the state words *command* chains, in order, to *state*; return the last read.

        *state* is the run session's own for a ``run`` and a copy for an
        ``exec``. The twisted host answers every read with the state the host
        started in, whatever was set.
        """
        read = ""
        for word in _state_words(command) or []:
            if word == POSIX.run_state_set_command:
                state.update(cwd="/dev", run="run", opts=state["opts"] + "f")
            elif word == POSIX.exec_state_set_command:
                state.update(cwd="/", exec="exec", opts=state["opts"] + "C")
            elif word == POSIX.terminal_change_command:
                state["tty"] = "echo noicanon"
            elif word == POSIX.terminal_read_command:
                read = (
                    POSIX.terminal_baseline_answer
                    if "the-state-read-answers-one-value" in self._twists
                    else state.get("tty", POSIX.terminal_baseline_answer)
                ) or ""
            else:
                shown = (
                    {"cwd": "/home/fake", "run": "unset", "exec": "unset", "opts": ""}
                    if "the-state-read-answers-one-value" in self._twists
                    else state
                )
                read = f"{shown['cwd']}|{shown['run']}|{shown['exec']}|unset|{shown['opts']}|fake"
        return read

    def _stdin_answer(self, command: str) -> "str | None":
        """The value of the stdin words, or ``None`` for any other command.

        The twisted host's command never reads what it is given.
        """
        words = POSIX.stdin_eof_command
        if words is None or command not in (words, _stdin_contract.piped(words)):
            return None
        reads = command != words and "the-command-reads-no-stdin" not in self._twists
        given = "x\n" if reads else ""
        return f"{given}otto-cf-eof"

    def _checksum_answer(self, command: str) -> "str | None":
        """``md5sum``'s answer for the typed checksum command, or ``None`` for any other.

        The twisted host answers one checksum whatever its argument was. A command that
        leaves a mark first (``typed-input-bel``'s) leaves it.
        """
        first, chained, rest = command.partition("; ")
        if chained and (mark := _after(first, POSIX.leave_mark_template)) is not None:
            if "leaves-no-mark" not in self._twists:
                self._files[mark] = b""
            command = rest
        template = POSIX.typed_checksum_template
        assert template is not None
        before, after = template.split("{arg}")
        if not (command.startswith(before) and command.endswith(after)):
            return None
        (argument,) = shlex.split(command[len(before) : len(command) - len(after)])
        if "every-checksum-answers-one-value" in self._twists:
            argument = ""
        return f"{_input_contract.md5_of(argument)}  -"

    def _file_read_answer(self, command: str) -> "tuple[int, str] | None":
        """The two reads of whether a file is at a path, or ``None`` for any other command.

        ``mark_left_template`` (the dry-run mark) and ``regular_file_at_template``
        (the missing-directory instrument). The twisted host answers "no regular
        file" for every path, the host on which the missing-directory control's
        planted file is invisible.
        """
        if (mark := _after(command, POSIX.mark_left_template)) is not None:
            return (0 if mark in self._files else 1), ""
        if (path := _after(command, POSIX.regular_file_at_template)) is not None:
            return (0 if self._reads_present(path) else 1), ""
        return None

    def _reads_present(self, path: str) -> bool:
        """Whether a regular file reads as there; each twist hides one kind of file."""
        if "every-name-reads-absent" in self._twists or path not in self._files:
            return False
        if "an-empty-file-reads-absent" in self._twists and not self._files[path]:
            return False
        return not (
            "a-name-with-no-underscore-reads-absent" in self._twists and "_" not in Path(path).name
        )

    def _path_answer(self, command: str) -> "tuple[int, str] | None":
        """The checksum, place, overwrite and make-dir commands' answers; ``None`` for any other.

        The checksum twist answers the first checksum it read for every file
        that is there.
        """
        if (path := _after(command, POSIX.file_checksum_template)) is not None:
            if path not in self._files:
                return 1, f"md5sum: {path}: No such file or directory"
            checksum = md5_of_bytes(self._files[path])
            if "the-checksum-answers-one-value" in self._twists:
                self._stuck_checksum = self._stuck_checksum or checksum
                checksum = self._stuck_checksum
            return 0, f"{checksum}  {path}"
        if (placed := _filled(command, POSIX.place_file_template)) is not None:
            self._files[placed["path"]] = _from_octal(placed["octal"])
            return 0, ""
        if (changed := _filled(command, POSIX.overwrite_first_byte_template)) is not None:
            held = self._files.get(changed["path"])
            if held is None:
                return 1, ""
            self._files[changed["path"]] = _from_octal(changed["octal"]) + held[1:]
            return 0, ""
        if (made := _after(command, POSIX.make_dir_template)) is not None:
            self._dirs.add(made)
            return 0, ""
        if command == POSIX.login_home_command:
            return 0, self.home
        return self._dir_answer(command)

    def _dir_answer(self, command: str) -> "tuple[int, str] | None":
        """The empty-file, directory-read and directory-removal answers; ``None`` for any other."""
        if (empty := _after(command, POSIX.place_empty_file_template)) is not None:
            self._files[empty] = b""
            return 0, ""
        if (seen := _after(command, POSIX.dir_at_template)) is not None:
            return (0 if seen in (self.home, *self._dirs) else 1), ""
        if (seen := _after(command, POSIX.anything_at_template)) is not None:
            return (0 if seen in (self.home, *self._dirs, *self._files) else 1), ""
        if (gone := _after(command, POSIX.remove_dir_template)) is not None:
            inside = any(key.startswith(f"{gone}/") for key in (*self._files, *self._dirs))
            if "rmdir-succeeds-and-removes-nothing" in self._twists:
                return 0, ""
            if gone not in self._dirs or inside:
                return 1, f"rmdir: failed to remove '{gone}'"
            self._dirs.discard(gone)
            return 0, ""
        return None

    def _printed(self, command: str) -> str:
        """What a ``printf`` prints: its text, one value whatever it is, or the call before's."""
        if "every-printf-answers-one-value" in self._twists:
            return "otto-cf-one-value"
        printed = _printf(command)
        if "answers-the-previous-call" not in self._twists:
            return printed
        late, self._previous_printf = self._previous_printf, printed
        return printed if late is None else late

    def _shell_option(self, command: str) -> "tuple[int, str] | None":
        """The trace's switch and the option letters' read; ``None`` for any other command.

        The twisted host takes the switch and never traces.
        """
        if command == POSIX.trace_on_command:
            self._traced = "set-x-is-ignored" not in self._twists
            return 0, ""
        if command == POSIX.shell_flags_command:
            return 0, "hBx" if self._traced else "hB"
        return None

    def _honest(self, command: str) -> "tuple[int, str]":  # noqa: PLR0911 — one arm per command the vocabulary names
        if command == POSIX.succeeding_command:
            return 0, ""
        if "a-mark-check-gives-no-answer" in self._twists and (
            _after(command, POSIX.mark_left_template) is not None
        ):
            return 2, ""
        if command == POSIX.session_pid_command:
            return 0, str(self.session)
        if (checksum := self._checksum_answer(command)) is not None:
            return 0, checksum
        if (path_answer := self._path_answer(command)) is not None:
            return path_answer
        if command == POSIX.whoami_command:
            return 0, "fake"
        if (stdin := self._stdin_answer(command)) is not None:
            return 0, stdin
        if command == POSIX.failing_command:
            return POSIX.failing_code, ""
        if command == POSIX.sequence_failing_command:
            return POSIX.sequence_failing_code, ""
        if command == POSIX.sentinel_plant_command:
            # The immovable framing host is one whose output never carries a
            # sentinel -- exactly the host on which the framing contract's
            # `leak is None` cannot go red.
            return 0, (
                "clean" if "output-never-carries-a-sentinel" in self._twists else _printf(command)
            )
        if command.startswith("printf "):
            printed, coded, code = command.partition("; (exit ")
            return (int(code.rstrip(")")) if coded else 0), self._printed(printed)
        if command.startswith("stat -c %a "):
            path = command[len("stat -c %a ") :]
            if "the-landed-mode-never-moves" in self._twists:
                return 0, f"{_TRANSFER_MODE:o}"
            if path not in self._files:
                return 1, f"stat: cannot stat '{path}'"
            return 0, f"{self._modes.get(path, 0o644):o}"
        if (mark := _after(command, POSIX.leave_mark_template)) is not None:
            if "the-mark-is-never-left" not in self._twists:
                self._files[mark] = b""
            return 0, ""
        if (read := self._file_read_answer(command)) is not None:
            return read
        if command.startswith("rm "):
            path = _unquoted(command[len("rm ") :])
            if path not in self._files:
                return 1, f"rm: cannot remove '{path}': No such file or directory"
            del self._files[path]
            self._modes.pop(path, None)
            return 0, ""
        raise AssertionError(
            f"a control issued {command!r}, which the POSIX vocabulary does not name -- "
            f"a hard-coded spelling has crept into a control body"
        )

    async def put(
        self,
        src: "list[Path] | Path",
        dest_dir: Path,
        mode=None,
        recursive=False,
        concurrent=True,
    ):
        """Store one file, or a batch of them, through the backend's dispatcher.

        A LIST OR A SINGLE PATH, the way the host protocol takes it, so the
        one-file controls and the batch control drive the same method rather
        than two that could drift apart.

        ROUTED THROUGH ``_file_transfer.dispatch_per_file`` even though this
        fake could just loop: that call IS the seam the batch control wraps,
        and a fake that bypassed it would leave that control's fan-out probe
        measuring nothing while still passing.
        """
        if recursive:
            return self._put_tree(src, dest_dir)
        srcs = list(src) if isinstance(src, list) else [src]
        self.put_dirs.append(dest_dir)
        if (elsewhere := self._a_server_root_put(srcs, dest_dir)) is not None:
            return elsewhere
        resolved_dir = self._remote_dir(dest_dir, put=True)
        if resolved_dir is None:
            if "a-named-home-lands-in-the-scratch-directory" in self._twists:
                for one in srcs:
                    self._files[f"{self.scratch}/{one.name}"] = one.read_bytes()
            return self._a_named_home(srcs, dest_dir)
        dest_dir = resolved_dir
        if "a-put-makes-its-directory" in self._twists and not self._is_a_directory(dest_dir):
            self._dirs.add(str(dest_dir))
            self.put_dirs_made.append(str(dest_dir))
        if mode is not None and not self._file_transfer.supports_mode:
            msg = (
                "this backend refuses every put"
                if "the-refusal-says-one-thing" in self._twists
                else (
                    f"host 'fake': _FakeTransfer has no permission model; cannot apply "
                    f"mode 0o{mode:o}."
                )
            )
            return Result(
                status=Status.Error,
                value={one: Result(status=Status.Error, msg=msg) for one in srcs},
                msg=msg,
            )
        if not self._is_a_directory(dest_dir):
            return self._into_a_missing_dir(srcs, dest_dir)
        first_payload: "bytes | None" = None
        sent: "set[str]" = set()

        async def _store(one: Path) -> Result:
            nonlocal first_payload
            # A REAL SUSPENSION POINT, and it is load-bearing rather than
            # decoration: a real per-file transfer awaits I/O, and the batch
            # control's fan-out probe counts what is IN FLIGHT. A callable that
            # never yields runs start-to-finish the moment it is scheduled, so
            # a dispatcher that ignored its cap entirely would still show a
            # peak of one here and the control's upper bound would be proved by
            # nothing.
            await asyncio.sleep(0)
            landed = str(dest_dir / one.name)
            if (refused := self._a_later_source(landed, sent)) is not None:
                return refused
            payload = one.read_bytes()
            # The twist, and it is deliberately the QUIETEST version of itself:
            # every name of the batch lands, and every one of them carries the
            # FIRST file's bytes -- so only one file really made it across,
            # under a pile of other files' names. The put succeeds, the get
            # succeeds, every name comes back, and the count is right --
            # nothing but reading EACH landed name and comparing it to what was
            # sent under that name can catch it, which is exactly the claim the
            # batch control exists to keep honest. A twist that dropped the
            # later files outright would be caught by `get` reporting an error,
            # and the per-name comparison would then be proved by nothing.
            if "the-first-files-bytes-land-under-every-name" in self._twists:
                payload = first_payload if first_payload is not None else payload
            if first_payload is None:
                first_payload = payload
            self._files[landed] = payload
            if mode is not None:
                self._modes[landed] = mode
            self._report_progress(one, landed, len(payload))
            return Result(status=Status.Success)

        return self._transfer_answer(
            await self._file_transfer.dispatch_per_file(
                srcs, transfer_one=_store, concurrent=concurrent
            )
        )

    def _a_server_root_put(self, srcs: "list[Path]", dest_dir: Path) -> "Result | None":
        """A put to a server whose root is not the host's; ``None`` on any other host.

        One twisted server lands the files under its own root, where no host
        path names them, and reports success; the other refuses the host path,
        which it does not have.
        """
        if "the-server-lands-a-put-under-its-own-root" in self._twists:
            for one in srcs:
                self.server_root_files[f"/server-root{dest_dir}/{one.name}"] = one.read_bytes()
            return aggregate_transfer(per_file={one: Result(status=Status.Success) for one in srcs})
        if "the-server-refuses-every-host-path" in self._twists:
            return self._server_refuses(srcs, dest_dir)
        return None

    @staticmethod
    def _refuse_each(srcs: "list[Path]", msg: str) -> Result:
        """A transfer that refuses every one of *srcs* with *msg*."""
        return aggregate_transfer(
            per_file={one: Result(status=Status.Error, msg=msg) for one in srcs}
        )

    @classmethod
    def _server_refuses(cls, srcs: "list[Path]", where: Path) -> Result:
        """Every one of *srcs* refused, as a server refuses a path it does not have."""
        return cls._refuse_each(srcs, f"550 {where}: No such file or directory")

    def _a_later_source(self, landed: str, sent: "set[str]") -> "Result | None":
        """A refusal for a source whose name an earlier source of the call already took.

        The twisted host lets the later one through, so it replaces the earlier;
        another refuses the earlier and lets the later land.
        """
        if "the-earlier-is-refused-and-the-later-lands" in self._twists:
            if landed in sent:
                return None
            sent.add(landed)
            return Result(status=Status.Error, msg=f"{landed}: refused")
        if landed in sent and "a-later-source-replaces-the-earlier" not in self._twists:
            return Result(status=Status.Error, msg=f"{landed}: a source of that name was sent")
        sent.add(landed)
        return None

    def _remote_dir(self, path: Path, *, put: bool) -> "Path | None":
        """Where a remote *path* is on this host; ``None`` for a ``~name`` it refuses.

        ``~`` is the home. Any other relative path starts from the home, or for
        a put from ``default_dest_dir`` when that is set. The twisted hosts take
        ``~`` as a literal name, or land a relative put in the scratch directory.
        """
        if path.is_absolute():
            return path
        head, *rest = path.parts or (".",)
        if head.startswith("~") and "a-tilde-is-a-literal-directory" not in self._twists:
            return Path(self.home, *rest) if head == "~" else None
        base = Path(self.home)
        if put and str(self.default_dest_dir) not in ("", "."):
            base = base / self.default_dest_dir
        elif put and "relative-lands-in-the-scratch-directory" in self._twists:
            base = self.scratch or base
        return base / path

    @classmethod
    def _a_named_home(cls, srcs: "list[Path]", path: Path) -> Result:
        """The refusal of a remote path that names another login's home."""
        return cls._refuse_each(srcs, f"{path}: a named home is not taken")

    def _is_a_directory(self, dest_dir: Path) -> bool:
        """Whether a put may land in *dest_dir*: a directory this host holds.

        The harness's scratch directory is a real one on the runner (see
        ``test_a_control_passes_when_its_observable_moves_and_fails_when_it_cannot``),
        so it is read off the disk; a directory a recursive put created is in
        ``_dirs``. A path this host holds as a FILE is not a directory.
        """
        key = str(dest_dir)
        return key not in self._files and (
            key in (self.home, *self._dirs) or Path(dest_dir).is_dir()
        )

    def _into_a_missing_dir(self, srcs: "list[Path]", dest_dir: Path) -> Result:
        """A put into a directory that is not there: refused per file -- or, twisted, scp's answer.

        The twist is the defect #1842 found in the scp backend, reproduced: with
        one source and a missing target, scp makes the TARGET the file. So the
        payload lands as a regular file at *dest_dir* itself, and the result
        reports success at ``dest_dir/<name>``, a path that does not exist.
        """
        if "a-put-into-a-missing-dir-lands-as-the-dir" in self._twists:
            per_file = {}
            for one in srcs:
                self._files[str(dest_dir)] = one.read_bytes()
                per_file[one] = Result(status=Status.Success, value=dest_dir / one.name)
            return aggregate_transfer(per_file=per_file)
        return self._refuse_each(srcs, f"{dest_dir}: No such file or directory")

    def _report_progress(self, src: Path, landed: str, total: int) -> None:
        """Drive the progress handler the way ``BaseFileTransfer.put_files`` does.

        ONLY FOR THE ROWS THAT WATCH THE BAR. The real ``put_files`` decides
        this on ``show_progress``; this fake's ``put`` carries no such argument,
        so it takes the decision from its own ``watches_progress`` flag. Without
        the gate the roundtrip and mode rows -- which never read a progress
        event -- each built a real Rich ``Progress`` and a real handler on every
        ``put``. Inert (an unstarted ``Progress`` no-ops in ``refresh``, so
        nothing rendered and no ``Live`` opened) but paid for unconditionally.

        The factory is read from :mod:`otto.host.transfer.progress` AT CALL
        TIME, which is the seam ``test_progress_contract`` patches -- a factory
        captured at import would hand this harness the real Rich handler and the
        control would record nothing.
        """
        if not self._watches_progress or total == 0:
            return
        from otto.host.transfer import progress as _progress

        handler = _progress.make_rich_progress_factory(
            progress=_progress.make_transfer_progress(), host_name="fake"
        )()
        if "progress-jumps-to-the-total" in self._twists:
            # The bug the surface exists for: one 0 -> 100% event, whatever the
            # backend promised.
            handler(str(src), landed, total, total)
            return
        done = 0
        while done < total:
            done = min(done + _FAKE_STRIDE, total)
            handler(str(src), landed, done, total)

    async def get(self, src: "list[Path] | Path", dest_dir: Path, recursive=False, concurrent=True):
        """Write back one landed file, or a batch of them, through the dispatcher."""
        if recursive:
            return self._get_tree(src, dest_dir)
        srcs = list(src) if isinstance(src, list) else [src]
        if self._twists & {
            "the-server-lands-a-put-under-its-own-root",
            "the-server-refuses-every-host-path",
        }:
            return self._server_refuses(srcs, Path(srcs[0]).parent)
        if not dest_dir.is_dir():
            return self._get_into_a_missing_dir(srcs, dest_dir)
        sent: "set[str]" = set()

        async def _fetch(one: Path) -> Result:
            await asyncio.sleep(0)  # see `_store`: the probe counts what is in flight
            if "a-spaced-get-fails" in self._twists and " " in Path(one).name:
                return Result(status=Status.Error, msg=f"no such file: {Path(one).name}")
            if (refused := self._a_later_source(str(dest_dir / Path(one).name), sent)) is not None:
                return refused
            where = self._remote_dir(Path(one), put=False)
            if where is None:
                return Result(status=Status.Error, msg=f"{one}: a named home is not taken")
            if "a-semicolon-runs" in self._twists and ";>" in where.name:
                self._files[f"{self.home}/{where.name.split(';>', 1)[1]}"] = b""
                return Result(status=Status.Error, msg=f"no such file: {where.name}")
            data = self._fetched(where)
            if data is None:
                return Result(status=Status.Error, msg=f"no such file: {one}")
            (dest_dir / Path(one).name).write_bytes(data)
            return Result(status=Status.Success)

        return self._transfer_answer(
            await self._file_transfer.dispatch_per_file(
                srcs, transfer_one=_fetch, concurrent=concurrent
            )
        )

    def _transfer_answer(self, per_file: "dict[Path, Result]") -> Result:
        """The transfer's answer; the twisted host answers the status alone, with no entries."""
        answer = aggregate_transfer(per_file=per_file)
        if "a-transfer-answers-no-entries" in self._twists:
            return Result(status=answer.status, msg=answer.msg)
        return answer

    def _fetched(self, one: Path) -> "bytes | None":
        """The bytes a get of *one* brings; the caching host brings what it brought first."""
        if "get-answers-the-contracts-payload" in self._twists:
            return _PAYLOAD
        data = self._files.get(str(one))
        if "get-answers-the-first-bytes" in self._twists and data is not None:
            data = self._got_first.setdefault(str(one), data)
        return data

    def _get_into_a_missing_dir(self, srcs: "list[Path]", dest_dir: Path) -> Result:
        """The runner's side of :meth:`_into_a_missing_dir`: refused, or the file AS the dir."""
        if "a-put-into-a-missing-dir-lands-as-the-dir" in self._twists:
            per_file = {}
            for one in srcs:
                data = self._files.get(str(one))
                if data is None:
                    per_file[one] = Result(status=Status.Error, msg=f"no such file: {one}")
                    continue
                dest_dir.write_bytes(data)
                per_file[one] = Result(status=Status.Success, value=dest_dir / Path(one).name)
            return aggregate_transfer(per_file=per_file)
        return self._refuse_each(srcs, f"{dest_dir}: No such file or directory")

    def _put_tree(self, src: Path, dest_dir: Path):
        """Store every file AND every directory under *src*, keyed by its landed path."""
        root = dest_dir / src.name
        self._dirs.add(str(root))
        for path in sorted(src.rglob("*")):
            landed = str(root / path.relative_to(src))
            if path.is_dir():
                self._dirs.add(landed)
            else:
                self._files[landed] = path.read_bytes()
        return Result(status=Status.Success, value={src: Result(status=Status.Success)})

    def _get_tree(self, src: Path, dest_dir: Path):
        """Write back what a recursive put stored -- or, twisted, the contract's own tree.

        The twist is the tree-shaped sibling of ``get-answers-the-contracts-payload``:
        a ``get`` that answers the shape the contract asserts against however the
        far side got it, which is the host on which every one of the contract's
        three claims is true whatever was sent.
        """
        back = dest_dir / Path(src).name
        back.mkdir(parents=True, exist_ok=True)
        if "get-answers-the-contracts-tree" in self._twists:
            (back / "sub").mkdir()
            (back / "empty").mkdir()
            (back / "a.bin").write_bytes(_PAYLOAD)
            (back / "sub" / "b.bin").write_bytes(bytes(range(256)))
            return Result(status=Status.Success, value={src: Result(status=Status.Success)})
        prefix = f"{src}/"
        stored = [path for path in self._dirs if path.startswith(prefix)]
        if not (stored or any(path.startswith(prefix) for path in self._files)):
            return Result(status=Status.Error, msg=f"no such directory: {src}")
        for path in sorted(stored):
            (back / path[len(prefix) :]).mkdir(parents=True, exist_ok=True)
        for path, data in sorted(self._files.items()):
            if path.startswith(prefix):
                landed = back / path[len(prefix) :]
                landed.parent.mkdir(parents=True, exist_ok=True)
                landed.write_bytes(data)
        return Result(status=Status.Success, value={src: Result(status=Status.Success)})

    async def rm(self, path: Path, recursive=False, force=False):
        """Remove a landed tree, or the one file at *path*: the recursive cleanups.

        Unasserted by its caller, so it answers Success without claiming
        anything was there -- the file spelling's own "the removal is its
        verification" rule lives in ``rm`` the COMMAND, above, which is what
        the other controls read.
        """
        prefix = f"{path}/"
        for landed in [key for key in self._files if key == str(path) or key.startswith(prefix)]:
            del self._files[landed]
        self._dirs -= {key for key in self._dirs if key == str(path) or key.startswith(prefix)}
        return Result(status=Status.Success)


_fake_output_logger = logging.getLogger("otto.host.host")
"""Where :class:`_FakeHost` relays a command's output, as a host's ``_log_output`` does."""


def _outside_subshell(command: str) -> str:
    """*command* without the cancel contract's form around it (``CANCEL_FORMS``)."""
    for form in _cancel_contract.CANCEL_FORMS.values():
        before, after = form.around.split("{command}")
        if (before or after) and command.startswith(before) and command.endswith(after):
            return without_ignoring(command[len(before) : len(command) - len(after)])
    return command


_PADDING = re.compile(r": a+; (?P<rest>.+)", re.DOTALL)
"""A no-op padded command (the long ``exec`` contract's): what it runs after the padding."""


def _without_padding(command):
    """*command* without a leading padded no-op, which a shell runs as nothing."""
    if isinstance(command, str) and (padded := _PADDING.fullmatch(command)) is not None:
        return padded.group("rest")
    return command


class _FakeShell:
    """What ``ShellSession._stop_interrupted_command`` reads of a session: its recovery."""

    def __init__(self, stopped: "Callable[[], None]") -> None:
        self._stopped = stopped
        self._alive = True
        self._needs_recovery = True

    async def _recover_session(self) -> None:
        self._stopped()


def _state_words(command: str) -> "list[str] | None":
    """The POSIX vocabulary's state words *command* chains with ``; ``, in order; ``None`` if not.

    Matched as whole words from the front, since the state read itself holds ``; ``.
    """
    words = [
        POSIX.run_state_set_command,
        POSIX.exec_state_set_command,
        POSIX.state_read_command,
        POSIX.terminal_change_command,
        POSIX.terminal_read_command,
    ]
    found: list[str] = []
    rest = command
    while rest:
        word = next((one for one in words if one is not None and rest.startswith(one)), None)
        if word is None:
            return None
        found.append(word)
        rest = rest[len(word) :].removeprefix("; ")
    return found


def _is_state_command(command: str) -> bool:
    """Whether *command* is made only of the POSIX vocabulary's state words."""
    return _state_words(command) is not None


def _fake_cell(host: _FakeHost, entry: str = "") -> ResolvedCell:
    """A resolved cell whose host is *host*, whose vocabulary is POSIX, reached by *entry*.

    A unix ``ssh`` cell without a proxied login, which admits every entry; both
    its openers yield *host*.
    """

    @contextlib.asynccontextmanager
    async def opener():
        yield host

    return ResolvedCell(
        cell=Cell("fake", "ssh", "transfer"),
        kind="fake",
        open_host=opener,
        remote_scratch=lambda tmp: tmp,
        vocabulary=POSIX,
        entry=entry,
        family="unix",
        open_shell_host=opener,
    )


#: The second user the identity control's fake cell declares: its ``user=`` road.
_FAKE_OTHER_USER = "fake-other"


def _fake_cell_for(
    surface: str, host: "_FakeHost", entry: str, monkeypatch: pytest.MonkeyPatch
) -> ResolvedCell:
    """:func:`_fake_cell`, with what *surface*'s control needs of the cell beyond it.

    The identity control needs a second user to reach; the application-shell
    control a shell on the fake host
    (:class:`~tests._fixtures.app_shells.RunAnsweredShell`), put where the
    contract module builds its shell.
    """
    resolved = _fake_cell(host, entry)
    if surface == "frame-identity":
        return dataclasses.replace(resolved, switch_user=_FAKE_OTHER_USER)
    if surface == "identity-command":
        # A stand-in second user, as on the runner: the who-am-I judges alone run.
        return dataclasses.replace(
            resolved, switch_user=_FAKE_OTHER_USER, switch_user_stand_in=True
        )
    if surface in ("frame-app-shell", "frame-app-shell-borrowed", "answer-follow-up"):
        monkeypatch.setattr(_frame_app_shell_contract, "shell_on", RunAnsweredShell)
    if surface == "answer-traced-at-open":
        monkeypatch.setattr(_answer_traced_at_open_contract, "traced_opener", _fake_traced_opener)
    return resolved


def _fake_traced_opener(resolved: ResolvedCell):
    """The fake cell's opener, turning the trace on as the real setup hook does."""

    @contextlib.asynccontextmanager
    async def opener():
        async with resolved.open_host() as host:
            await host.run(POSIX.trace_on_command)
            yield host

    return opener


#: The controls this harness drives, by surface. NAMED rather than walked, for
#: the reason ``test_conformance_bed.py``'s ``CONTRACTS`` is: a control that
#: stopped being driven here would be a silent hole, and a hole in the thing
#: that catches vacuous controls is the worst one in this file.
#: ``test_the_harness_drives_every_control_the_tree_declares`` closes it.
CONTROLS = {
    "exec-exit-code": _exec_contract.test_control_the_exit_code_channel_reports_more_than_one_code,
    "exec-framing": _exec_contract.test_control_the_framing_check_sees_planted_pollution,
    "exec-output-exact": _output_contract.test_the_output_comparison_sees_one_added_space,
    "frame-output": (
        _frame_contract.test_control_a_frame_in_output_is_refused_and_seen_in_every_sink
    ),
    "frame-session": (
        _frame_session_contract.test_control_a_frame_in_a_named_session_is_refused_and_seen_in_every_sink
    ),
    "frame-identity": (
        _frame_identity_contract.test_control_a_frame_printed_as_another_user_is_refused_and_seen_in_every_sink
    ),
    "frame-app-shell": (
        _frame_app_shell_contract.test_control_a_frame_in_an_application_shell_is_refused_and_seen_in_every_sink
    ),
    "frame-app-shell-borrowed": (
        _frame_app_shell_contract.test_control_a_frame_in_a_borrowed_sessions_shell_is_refused_and_seen_in_every_sink
    ),
    "exec-failure-in-sequence": (
        _exec_contract.test_control_a_succeeding_sequence_is_not_reported_as_failed
    ),
    "exec-signal-exit": (
        _signal_contract.test_control_143_is_reported_as_143_and_an_ordinary_command_as_success
    ),
    "exec-isolated": _state_contract.test_control_state_set_inside_one_exec_is_seen_by_that_exec,
    "run-after-exec": _state_contract.test_control_a_run_whose_state_moved_is_refused,
    "run-keeps-state": (
        _state_contract.test_control_a_run_that_sets_nothing_reads_the_same_and_one_that_sets_reads_it
    ),
    "exec-stdin": _stdin_contract.test_control_input_given_to_the_command_is_read,
    "exec-concurrent": _concurrency_contract.test_control_swapped_results_are_reported,
    "exec-cancel": _cancel_contract.test_control_with_the_stop_disabled_the_command_is_seen_running,
    "exec-log": _log_contract.test_control_a_log_that_drops_blank_lines_is_refused,
    "exec-dry-run": _dry_run_contract.test_control_a_command_issued_live_leaves_its_mark,
    "exec-options": _options_contract.test_control_an_answer_otto_did_not_type_is_refused,
    "typed-input": _input_contract.test_control_the_checksum_comparison_sees_one_changed_byte,
    "typed-input-bel": _input_contract.test_control_a_command_that_was_typed_in_part_is_seen,
    "terminal-switch": (
        _terminal_contract.test_control_the_mode_reading_tells_a_terminal_from_none
    ),
    "terminal-switch-keeps-default": (
        _terminal_contract.test_control_a_default_session_that_changed_is_refused
    ),
    "transfer-roundtrip": (
        _transfer_contract.test_control_the_roundtrip_comparison_rejects_a_corrupted_byte
    ),
    "transfer-mode": (
        _transfer_contract.test_control_the_landed_mode_follows_the_mode_that_was_asked_for
    ),
    "transfer-progress": (_progress_contract.test_control_the_instrument_refuses_a_bar_that_jumps),
    "transfer-recursive": (
        _transfer_contract.test_control_the_tree_that_comes_back_is_the_tree_that_was_sent
    ),
    "transfer-concurrent": (
        _transfer_contract.test_control_the_batch_that_comes_back_is_the_batch_that_was_sent
    ),
    "transfer-missing-dir": (
        _transfer_contract.test_control_a_file_landed_as_the_directory_is_refused
    ),
    "transfer-path-checksum": _path_contract.test_control_a_byte_changed_on_one_side_is_refused,
    "transfer-path-space": _path_contract.test_control_a_file_of_half_the_name_is_refused,
    "transfer-path-duplicate": _path_contract.test_control_the_first_file_replaced_is_refused,
    "transfer-path-relative": (
        _path_home_contract.test_control_a_file_in_another_directory_is_refused
    ),
    "transfer-path-tilde": (
        _path_home_contract.test_control_a_tilde_file_in_another_directory_is_refused
    ),
    "transfer-path-named-home": _path_home_contract.test_control_a_named_home_that_lands_is_refused,
    "transfer-path-semicolon": _path_home_contract.test_control_a_canary_created_is_refused,
    "timeout": (
        _timeout_contract.test_control_a_command_inside_its_budget_is_not_reported_as_timed_out
    ),
    "answer-follow-up": _answer_contract.test_control_an_earlier_answer_is_refused,
    "failure-long-exec": _long_exec_contract.test_control_a_lost_connection_is_refused,
    "identity-command": (
        _identity_command_contract.test_control_a_wrong_user_or_a_readable_file_is_refused
    ),
    "failure-container-stop": (
        _container_stop_contract.test_control_with_the_stop_disabled_the_command_is_seen_running
    ),
    "answer-traced-prior": (
        _answer_traced_contract.test_control_a_wrong_code_a_missing_token_or_a_frame_line_is_refused
    ),
    "answer-traced-at-open": (
        _answer_traced_at_open_contract.test_control_a_shell_traced_through_the_hook_is_seen
    ),
    "answer-first-expect": _answer_expect_contract.test_control_a_round_behind_is_refused,
    "answer-backreference": (
        _answer_backreference_contract.test_control_an_answer_sent_twice_is_refused
    ),
}

#: ``(case name, surface, twists, mode support, must pass)``. Every surface
#: appears at least once in each direction; ``transfer-mode`` appears twice in
#: each, because its two arms are different observables -- a landed mode on a
#: backend that carries one, and a REFUSAL on a backend that does not.
#:
#: DATA AND NEVER A CALLABLE, the rule ``tests/conformance/_vocabulary.py``
#: states for its own table: a row that could build its own host could quietly
#: build a different one from the one it is named for, and the name is what a
#: reader trusts when a row goes red.
HOST_CASES = [
    ("exit-code moves", "exec-exit-code", (), True, True),
    ("exit-code frozen", "exec-exit-code", ("one-exit-code",), True, False),
    ("sentinel survives", "exec-framing", (), True, True),
    (
        "sentinel never arrives",
        "exec-framing",
        ("output-never-carries-a-sentinel",),
        True,
        False,
    ),
    ("a printed minted marker is refused", "frame-output", (), True, True),
    (
        "the output plant never prints the marker",
        "frame-output",
        ("every-printf-answers-one-value",),
        True,
        False,
    ),
    ("a session's printed minted marker is refused", "frame-session", (), True, True),
    (
        "the session plant never prints the marker",
        "frame-session",
        ("every-printf-answers-one-value",),
        True,
        False,
    ),
    ("a marker printed as another user is refused", "frame-identity", (), True, True),
    (
        "the plant as another user never prints the marker",
        "frame-identity",
        ("every-printf-answers-one-value",),
        True,
        False,
    ),
    ("an application shell's printed marker is refused", "frame-app-shell", (), True, True),
    (
        "the application shell's plant never prints the marker",
        "frame-app-shell",
        ("every-printf-answers-one-value",),
        True,
        False,
    ),
    ("a borrowed session's shell is judged alike", "frame-app-shell-borrowed", (), True, True),
    (
        "the borrowed shell's plant never prints the marker",
        "frame-app-shell-borrowed",
        ("every-printf-answers-one-value",),
        True,
        False,
    ),
    ("the honest output matches", "exec-output-exact", (), True, True),
    ("no command answers honestly", "exec-output-exact", ("every-command-fails",), True, False),
    ("aggregate discriminates", "exec-failure-in-sequence", (), True, True),
    (
        "aggregate always fails",
        "exec-failure-in-sequence",
        ("every-command-fails",),
        True,
        False,
    ),
    ("143 and 0 both reach the caller", "exec-signal-exit", (), True, True),
    ("every command exits 143", "exec-signal-exit", ("every-command-exits-143",), True, False),
    ("a genuine 143 is rewritten", "exec-signal-exit", ("rewrites-a-genuine-143",), True, False),
    ("an exec reads the state it set", "exec-isolated", (), True, True),
    (
        "the state read never moves, for exec",
        "exec-isolated",
        ("the-state-read-answers-one-value",),
        True,
        False,
    ),
    ("a run whose state moved is refused", "run-after-exec", (), True, True),
    (
        "the state read never moves, after an exec",
        "run-after-exec",
        ("the-state-read-answers-one-value",),
        True,
        False,
    ),
    ("a run reads the state it set", "run-keeps-state", (), True, True),
    (
        "the state read never moves, for run",
        "run-keeps-state",
        ("the-state-read-answers-one-value",),
        True,
        False,
    ),
    ("a command reads the input it is given", "exec-stdin", (), True, True),
    (
        "the command reads nothing it is given",
        "exec-stdin",
        ("the-command-reads-no-stdin",),
        True,
        False,
    ),
    ("each call reads its own answer", "exec-concurrent", (), True, True),
    (
        "every command answers one value",
        "exec-concurrent",
        ("every-printf-answers-one-value",),
        True,
        False,
    ),
    ("a cancel with the stop disabled leaves the command running", "exec-cancel", (), True, True),
    (
        "every process reads stopped, also after a cancel",
        "exec-cancel",
        ("every-process-reads-stopped",),
        True,
        False,
    ),
    ("a log that drops blank lines is refused", "exec-log", (), True, True),
    (
        "the log bypasses the output seam",
        "exec-log",
        ("the-log-bypasses-its-seam",),
        True,
        False,
    ),
    ("a command issued live leaves its mark", "exec-dry-run", (), True, True),
    (
        "no command leaves a mark",
        "exec-dry-run",
        ("the-mark-is-never-left",),
        True,
        False,
    ),
    ("the prompt is answered with what otto typed", "exec-options", (), True, True),
    (
        "every prompt answers one value",
        "exec-options",
        ("every-prompt-answers-one-value",),
        True,
        False,
    ),
    ("the checksum follows the bytes typed", "typed-input", (), True, True),
    (
        "every checksum answers one value",
        "typed-input",
        ("every-checksum-answers-one-value",),
        True,
        False,
    ),
    ("a marked command that ran is seen", "typed-input-bel", (), True, True),
    ("the mark never shows", "typed-input-bel", ("leaves-no-mark",), True, False),
    (
        "no mark check gives an answer",
        "typed-input-bel",
        ("a-mark-check-gives-no-answer",),
        True,
        False,
    ),
    ("the terminal read follows the mode asked for", "terminal-switch", (), True, True),
    (
        "every terminal read answers one value",
        "terminal-switch",
        ("the-terminal-read-answers-one-value",),
        True,
        False,
    ),
    ("the default session is read again", "terminal-switch-keeps-default", (), True, True),
    (
        "the default session's read never moves",
        "terminal-switch-keeps-default",
        ("the-terminal-read-answers-one-value",),
        True,
        False,
    ),
    ("get reads the far side", "transfer-roundtrip", (), True, True),
    (
        "get answers a constant",
        "transfer-roundtrip",
        ("get-answers-the-contracts-payload",),
        True,
        False,
    ),
    ("mode follows the request", "transfer-mode", (), True, True),
    ("mode never moves", "transfer-mode", ("the-landed-mode-never-moves",), True, False),
    ("refusal reads the mode", "transfer-mode", (), False, True),
    ("refusal is a constant", "transfer-mode", ("the-refusal-says-one-thing",), False, False),
    ("the bar tracks the bytes", "transfer-progress", (), True, True),
    (
        "the bar jumps to 100%",
        "transfer-progress",
        ("progress-jumps-to-the-total",),
        True,
        False,
    ),
    ("get -r reads the far side", "transfer-recursive", (), True, True),
    (
        "get -r answers a constant tree",
        "transfer-recursive",
        ("get-answers-the-contracts-tree",),
        True,
        False,
    ),
    ("every file of a batch lands", "transfer-concurrent", (), True, True),
    (
        "the first file's bytes under every name",
        "transfer-concurrent",
        ("the-first-files-bytes-land-under-every-name",),
        True,
        False,
    ),
    ("a file planted as the directory is refused", "transfer-missing-dir", (), True, True),
    (
        "no path ever reads as a regular file",
        "transfer-missing-dir",
        ("every-name-reads-absent",),
        True,
        False,
    ),
    (
        "the read-back finds the payload at any path",
        "transfer-missing-dir",
        ("get-answers-the-contracts-payload",),
        True,
        False,
    ),
    (
        "a put into a missing dir lands as the dir",
        "transfer-missing-dir",
        ("a-put-into-a-missing-dir-lands-as-the-dir",),
        True,
        True,
    ),
    ("each half reads its own side", "transfer-path-checksum", (), True, True),
    (
        "the host's checksum never moves",
        "transfer-path-checksum",
        ("the-checksum-answers-one-value",),
        True,
        False,
    ),
    (
        "a get answers a cached copy",
        "transfer-path-checksum",
        ("get-answers-the-first-bytes",),
        True,
        False,
    ),
    ("a file at half the name is refused", "transfer-path-space", (), True, True),
    ("the half is never seen", "transfer-path-space", ("every-name-reads-absent",), True, False),
    (
        "the second half is never seen",
        "transfer-path-space",
        ("a-name-with-no-underscore-reads-absent",),
        True,
        False,
    ),
    ("a replaced first file is refused", "transfer-path-duplicate", (), True, True),
    (
        "the replaced file is never seen",
        "transfer-path-duplicate",
        ("the-checksum-answers-one-value",),
        True,
        False,
    ),
    ("a file only in the home is taken", "transfer-path-relative", (), True, True),
    (
        "the other directory is never seen",
        "transfer-path-relative",
        ("every-name-reads-absent",),
        True,
        False,
    ),
    ("a file only in the home is taken, for a tilde", "transfer-path-tilde", (), True, True),
    (
        "the other directory is never seen, for a tilde",
        "transfer-path-tilde",
        ("every-name-reads-absent",),
        True,
        False,
    ),
    ("a refusal that left nothing is taken", "transfer-path-named-home", (), True, True),
    (
        "a landed file is never seen",
        "transfer-path-named-home",
        ("every-name-reads-absent",),
        True,
        False,
    ),
    ("no canary is taken", "transfer-path-semicolon", (), True, True),
    (
        "an empty canary is never seen",
        "transfer-path-semicolon",
        ("an-empty-file-reads-absent",),
        True,
        False,
    ),
    (
        "a canary is never seen",
        "transfer-path-semicolon",
        ("every-name-reads-absent",),
        True,
        False,
    ),
    ("the long-exec judges refuse each planted fault", "failure-long-exec", (), True, True),
    ("a command named for a user answers that user", "identity-command", (), True, True),
    (
        "every call answers as the login",
        "identity-command",
        ("ignores-the-user-named",),
        True,
        False,
    ),
    (
        "the long-exec host answers the previous call",
        "failure-long-exec",
        ("answers-the-previous-call",),
        True,
        False,
    ),
    (
        "a container stop disabled leaves the command running",
        "failure-container-stop",
        (),
        True,
        True,
    ),
    (
        "every container process reads stopped",
        "failure-container-stop",
        ("every-process-reads-stopped",),
        True,
        False,
    ),
    (
        "every container process reads running",
        "failure-container-stop",
        ("every-process-reads-running",),
        True,
        False,
    ),
    ("a follow-up reads its own call", "answer-follow-up", (), True, True),
    (
        "the host answers the previous call",
        "answer-follow-up",
        ("answers-the-previous-call",),
        True,
        False,
    ),
    ("the traced judges refuse each planted fault", "answer-traced-prior", (), True, True),
    (
        "no call answers its own token",
        "answer-traced-prior",
        ("every-printf-answers-one-value",),
        True,
        False,
    ),
    ("the hook traces the shell", "answer-traced-at-open", (), True, True),
    ("the shell ignores the trace", "answer-traced-at-open", ("set-x-is-ignored",), True, False),
    ("a round holding the one before is refused", "answer-first-expect", (), True, True),
    (
        "every read holds only the latest round",
        "answer-first-expect",
        ("expect-drops-earlier-rounds",),
        True,
        False,
    ),
    ("an answer sent twice is refused", "answer-backreference", (), True, True),
    (
        "every offer is answered once at most",
        "answer-backreference",
        ("expects-answers-once-only",),
        True,
        False,
    ),
    ("budget is respected", "timeout", (), True, True),
    ("everything times out", "timeout", ("always-times-out",), True, False),
    ("every process reads stopped", "timeout", ("every-process-reads-stopped",), True, False),
]


@pytest.mark.parametrize("line", ["[x]", "a [/b] c", "\\[y]", ""])
def test_the_log_reader_returns_a_line_as_the_program_wrote_it(line):
    """A bracket the logger escaped comes back from ``logged_lines`` as the program wrote it."""
    host = _FakeHost()
    with logged_lines(host) as logged:  # type: ignore[arg-type]
        host._log_output(line)
        host._log_output(line, LogMode.NEVER)
    assert logged == [line]


def test_every_output_arm_holds_a_case_with_a_blank_line_for_the_log_control():
    """The log control's stimulus exists on every arm ``arm_cases`` can select, hostless.

    The POSIX table (as written, and as a console that does not escape 0xFF
    carries it) and every recorded Zephyr guest's cases (``help`` on each, and
    ``devmem`` too on the 3.7 guests).
    """
    from otto.host.options import UNESCAPED_IAC
    from tests.conformance._vocabulary import ZEPHYR_SHELLS, OutputArm

    class _UnescapingConsole:
        term = "console"
        console_options = type("O", (), {"exact_output": UNESCAPED_IAC})()

    selections = {
        "posix": _output_cases.arm_cases(POSIX, object()),
        "posix-unescaped-iac": _output_cases.arm_cases(POSIX, _UnescapingConsole()),
        **{el: _output_cases.arm_cases(ZEPHYR_SHELLS[el], object()) for el in ZEPHYR_SHELLS},
    }
    assert len(selections) > 2
    assert selections["posix-unescaped-iac"].arm is OutputArm.UNESCAPED_IAC
    for name, chosen in selections.items():
        assert any(_log_contract._has_blank_line(case) for case in chosen.cases), name


#: The controls this harness cannot drive on a fake host, each with where both of
#: its directions are proved instead. A ``login``'s control runs otto in a child
#: process on a pseudo-terminal and passes only by the item's frame verdict
#: finding its marker on that terminal and in that ``session.log``; no fake host
#: stands in for either. Its failing direction is also driven through the real
#: capture, on a child that records a planted id and never prints it.
#: A transfer identity control needs a device whose put and get obey file permissions,
#: which the fake host here does not model; its own unit file models one. A put placement
#: control needs one with inodes, links and running programs; so does its own unit file.
#: A named user's relative path control needs one with accounts and their homes; so does
#: its own.
NOT_DRIVEN_HERE = {
    "identity-login": (
        "tests/unit/test_conformance_identity_login.py",
        (
            "test_the_honest_login_passes_every_judge",
            "test_an_honest_prompt_passes",
            "test_each_judge_refuses_a_wrong_value",
        ),
    ),
    "identity-login-library": (
        "tests/unit/test_conformance_identity_login_library.py",
        (
            "test_each_item_s_control_passes_on_an_honest_login",
            "test_each_judge_made_lax_lets_its_wrong_offers_through_the_control",
        ),
    ),
    "identity-login-library-as-user": (
        "tests/unit/test_conformance_identity_login_library.py",
        (
            "test_each_item_s_control_passes_on_an_honest_login",
            "test_each_judge_made_lax_lets_its_wrong_offers_through_the_control",
        ),
    ),
    "identity-command-root-refused": (
        "tests/unit/test_conformance_bed.py",
        (
            "test_the_control_of_root_s_refusal_passes_where_otto_refuses_root",
            "test_the_control_catches_a_refusal_judge_that_reads_the_class_alone",
        ),
    ),
    "identity-transfer": (
        "tests/unit/test_conformance_identity_transfer.py",
        (
            "test_the_control_passes_on_an_honest_device",
            "test_each_judge_made_lax_lets_its_wrong_offers_through_the_control",
        ),
    ),
    "identity-transfer-console-refused": (
        "tests/unit/test_conformance_identity_transfer.py",
        (
            "test_the_console_control_passes_whether_the_block_is_broken_or_not",
            "test_each_judge_made_lax_lets_its_wrong_offers_through_the_control",
        ),
    ),
    "put-placement": (
        "tests/unit/test_conformance_put_placement.py",
        (
            "test_the_control_passes_on_each_honest_device",
            "test_each_wrong_offer_is_refused_by_the_judge_it_names",
        ),
    ),
    "transfer-path-relative-user": (
        "tests/unit/test_conformance_path_home_user.py",
        (
            "test_the_control_passes_on_an_honest_device",
            "test_each_judge_made_lax_lets_its_wrong_offers_through_the_control",
        ),
    ),
    "transfer-path-relative-user-console-refused": (
        "tests/unit/test_conformance_path_home_user.py",
        (
            "test_on_a_console_a_refusal_inside_as_user_passes",
            "test_the_control_plants_the_refused_form_on_a_console",
        ),
    ),
    "login-frame": (
        "tests/unit/test_conformance_frame_protocol.py",
        (
            "test_a_login_control_passes_when_its_marker_is_in_both_login_places",
            "test_a_login_control_missing_a_login_place_fails_naming_it",
            "test_a_login_control_whose_child_never_printed_its_marker_fails_naming_both_places",
        ),
    ),
}


def test_every_control_not_driven_here_names_tests_that_exist():
    """Each :data:`NOT_DRIVEN_HERE` entry's file holds the tests that prove its two directions."""
    for surface, (path, names) in NOT_DRIVEN_HERE.items():
        tree = ast.parse((CHECKOUT_ROOT / path).read_text())
        defined = {
            node.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        missing = [name for name in names if name not in defined]
        assert not missing, f"{surface}: {path} has no {missing}"


def test_the_harness_drives_every_control_the_tree_declares():
    """A control missing from :data:`CONTROLS` is a control nothing proves meaningful.

    Unless :data:`NOT_DRIVEN_HERE` names it and where it is proved instead.
    """
    assert not set(CONTROLS) & set(NOT_DRIVEN_HERE)
    assert sorted([*CONTROLS, *NOT_DRIVEN_HERE]) == sorted(
        control.surface for control in discover_controls()
    )
    named = {f"{fn.__module__.replace('.', '/')}.py::{fn.__name__}" for fn in CONTROLS.values()}
    named |= {positive_control_for(surface) for surface in NOT_DRIVEN_HERE}
    assert named == {control.nodeid for control in discover_controls()}
    assert sorted({surface for _, surface, _, _, _ in HOST_CASES}) == sorted(CONTROLS)
    for surface in CONTROLS:
        directions = {passes for _, named, _, _, passes in HOST_CASES if named == surface}
        assert directions == {True, False}, (
            f"{surface} is driven only in the {directions} direction, so its case proves "
            f"either that the control can pass or that it can fail, never both"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "surface", "twists", "mode_support", "must_pass"),
    HOST_CASES,
    ids=[case for case, _, _, _, _ in HOST_CASES],
)
async def test_a_control_passes_when_its_observable_moves_and_fails_when_it_cannot(
    case, surface, twists, mode_support, must_pass, tmp_path, monkeypatch
):
    """Each control, driven both ways. THE VACUOUS-CONTROL CATCHER.

    A control edited to ``assert True`` passes the immovable row, which is
    what turns that row red; a control edited to ``assert False`` fails the
    moving row. Neither mutation is caught by any guard above, because both
    leave a well-formed, correctly-parametrized, really-collected nodeid.
    """
    remote = tmp_path / "remote"
    remote.mkdir()
    control = CONTROLS[surface]
    # A command control runs once per entry its own marker declares, as it does
    # in a real run; a transfer control is entry-less.
    for entry in entries_declared(positive_control_for(surface)) or [""]:
        # `watches_progress` is read off the row's own surface rather than added as
        # a sixth column: every `transfer-progress` row watches the bar and no
        # other row does, so a column would be a restatement of `surface` that can
        # drift from it. Same derivation as the `kwargs` branch below.
        resolved = _fake_cell_for(
            surface,
            _FakeHost(
                *twists, mode_support=mode_support, watches_progress=surface == "transfer-progress"
            ),
            entry,
            monkeypatch,
        )
        kwargs = {"resolved_cell": resolved}
        if surface.startswith("transfer-"):
            kwargs |= {"remote_scratch": remote, "tmp_path": tmp_path, "worker_id": "master"}
        elif surface == "identity-command":
            kwargs["remote_scratch"] = remote

        if must_pass:
            await control(**kwargs)
            continue
        with pytest.raises(AssertionError):
            await control(**kwargs)


#: The controls whose item asks for one ``terminal`` value, and the entries a container has.
_REFUSED_VALUES = [
    ("frame-output", RUN, False),
    ("frame-output", EXEC, True),
    ("frame-session", "session", False),
    ("terminal-switch", RUN, False),
    ("terminal-switch", EXEC, True),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("surface", "entry", "value"), _REFUSED_VALUES)
@pytest.mark.parametrize(
    "judge", ["honest", "takes-any-answer", "takes-any-error", "takes-any-refusal"]
)
async def test_the_control_of_a_refused_value_fails_when_the_refusals_judge_is_lax(
    surface, entry, value, judge, monkeypatch
):
    """Where a value is owed a refusal, the control proves the refusal's judge, not a mode's.

    With the judge made to pass whatever came back, the control must fail: it handed the
    judge a call the host accepted, and a refusal that names the other value. A judge that
    fails for another reason is no proof either.
    """

    async def lax(call, resolved):
        try:
            await call
        except UnsupportedOptionError:
            return
        if judge == "takes-any-refusal":
            raise AssertionError("it was not refused")
        if judge == "takes-any-error":
            raise AssertionError("something else")

    if judge != "honest":
        monkeypatch.setattr(_terminals, "assert_refused_by_name", lax)
    host = _FakeHost()
    host.refuses = value
    resolved = dataclasses.replace(
        _fake_cell(host, entry), family=CONTAINER, terminal=value, open_shell_host=None
    )
    if judge == "honest":
        await CONTROLS[surface](resolved_cell=resolved)
        return
    with pytest.raises(AssertionError, match="should have refused"):
        await CONTROLS[surface](resolved_cell=resolved)


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", [RUN, EXEC])
@pytest.mark.parametrize("value", [True, False])
async def test_the_terminal_control_proves_each_explicit_value(entry, value):
    """Each value's own item: the other mode's answer is refused, and a read that never moves."""
    control = CONTROLS["terminal-switch"]
    for twists, passes in (((), True), (("the-terminal-read-answers-one-value",), False)):
        resolved = dataclasses.replace(_fake_cell(_FakeHost(*twists), entry), terminal=value)
        if passes:
            await control(resolved_cell=resolved)
            continue
        with pytest.raises(AssertionError):
            await control(resolved_cell=resolved)


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", [RUN, EXEC])
@pytest.mark.parametrize(
    ("twists", "terminal", "seen"),
    [
        ((), True, None),
        (("types-a-control-character",), True, "was not refused"),
        (("types-half-of-a-refused-command",), True, "part of the refused command was typed"),
        (("a-mark-check-gives-no-answer",), True, "gave no answer"),
        (("types-a-control-character",), False, None),
        ((), False, "cannot be typed"),
        (
            ("types-a-control-character", "every-checksum-answers-one-value"),
            False,
            "did not arrive intact",
        ),
    ],
)
async def test_a_bel_is_refused_whole_on_a_terminal_and_arrives_without_one(
    entry, twists, terminal, seen
):
    """The contract on each kind of session, on an honest host and on each wrong one."""
    resolved = _fake_cell(_FakeHost(*twists), entry)
    if not terminal:
        resolved = dataclasses.replace(resolved, family=LOCAL_FAMILY)
    contract = (
        _input_contract.test_a_command_holding_a_control_character_arrives_or_is_refused_whole
    )
    notes: "list[str]" = []
    if seen is None:
        await contract(resolved, notes.append)
        assert ("refused" in notes[0]) is terminal
        return
    with pytest.raises((AssertionError, UntypableCommandError), match=seen):
        await contract(resolved, notes.append)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("surface", "module"),
    [
        ("frame-output", _frame_contract),
        ("frame-session", _frame_session_contract),
        ("frame-identity", _frame_identity_contract),
        ("frame-app-shell", _frame_app_shell_contract),
        ("frame-app-shell-borrowed", _frame_app_shell_contract),
    ],
)
async def test_a_frame_control_whose_value_check_accepts_a_splice_fails(
    surface, module, monkeypatch
):
    """Each frame control's spliced-marker half is what fails when its judgment stops refusing.

    ``refusal_of`` (``clean``'s judgment, keeping nothing) is replaced in the frame
    helpers alone, so the control's other
    halves (its exact one-line answer and its printed marker, judged through
    ``issue``) still pass; only the splice can turn it red.
    """
    from tests.conformance import _frame_stimuli

    monkeypatch.setattr(_frame_stimuli, "refusal_of", lambda result, resolved, command: None)
    control = CONTROLS[surface]
    for entry in entries_declared(positive_control_for(surface)):
        with pytest.raises(AssertionError, match="spliced in was accepted"):
            await control(resolved_cell=_fake_cell_for(surface, _FakeHost(), entry, monkeypatch))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("twists", "must_pass"),
    [((), True), (("a-put-into-a-missing-dir-lands-as-the-dir",), False)],
    ids=["a refusing host", "scp's defect"],
)
async def test_the_missing_dir_contract_fails_on_the_scp_defect_and_passes_a_refusal(
    twists, must_pass, tmp_path
):
    """The ``transfer-missing-dir`` CONTRACT, driven on the fake both ways (#1842).

    The control table above proves the instrument can go red; this proves the
    contract goes red on the very defect it was written for, hermetically --
    the twisted host lands the payload AS the missing directory and reports
    success at ``dir/<name>``, the way the scp backend did on both sides --
    and stays green on a host that refuses the transfer.
    """
    remote = tmp_path / "remote"
    remote.mkdir()
    local = tmp_path / "local"
    local.mkdir()
    kwargs = {
        "resolved_cell": _fake_cell(_FakeHost(*twists)),
        "remote_scratch": remote,
        "tmp_path": local,
        "worker_id": "master",
    }
    contract = _transfer_contract.test_put_and_get_into_a_missing_directory_tell_the_truth
    if must_pass:
        await contract(**kwargs)
        return
    with pytest.raises(AssertionError, match="landing"):
        await contract(**kwargs)


_PATH_CONTRACTS = {
    "checksum": _path_contract.test_each_half_of_a_transfer_is_the_source,
    "space": _path_contract.test_a_name_with_a_space_is_one_file,
    "duplicate": _path_contract.test_two_sources_with_one_name_do_not_replace_each_other,
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("contract", "twists", "failed"),
    [
        ("checksum", (), None),
        ("space", (), None),
        ("duplicate", (), None),
        ("space", ("a-spaced-get-fails",), ("get",)),
        ("duplicate", ("a-later-source-replaces-the-earlier",), _path_contract._DUPLICATE_PARTS),
        (
            "duplicate",
            ("a-transfer-answers-no-entries",),
            (
                "put-concurrent-entries",
                "put-serial-entries",
                "get-concurrent-entries",
                "get-serial-entries",
            ),
        ),
        ("duplicate", ("rmdir-succeeds-and-removes-nothing",), ("left-clean",)),
        (
            "duplicate",
            ("the-earlier-is-refused-and-the-later-lands",),
            (
                "put-concurrent",
                "put-serial-later-refused",
                "put-serial-bytes",
                "get-concurrent",
                "get-serial-later-refused",
                "get-serial-bytes",
            ),
        ),
    ],
    ids=[
        "checksum on an honest host",
        "space on an honest host",
        "duplicate on an honest host",
        "space where a spaced get fails",
        "duplicate where a later source replaces the earlier",
        "duplicate where a transfer answers no entries",
        "duplicate where a directory removal removes nothing",
        "duplicate where the earlier is refused and the later lands",
    ],
)
async def test_a_path_contract_fails_as_exactly_the_parts_a_break_reaches(
    contract, twists, failed, tmp_path
):
    """Each path contract passes an honest host and fails a broken one with the exact parts' class.

    The class is what an expected failure is bounded by, so a break of one
    part must not raise the class of another set.
    """
    remote = tmp_path / "remote"
    remote.mkdir()
    local = tmp_path / "local"
    local.mkdir()
    host = _FakeHost(*twists)
    kwargs = {
        "resolved_cell": _fake_cell(host),
        "remote_scratch": remote,
        "tmp_path": local,
        "worker_id": "gw10",
    }
    if failed is None:
        await _PATH_CONTRACTS[contract](**kwargs)
    else:
        with pytest.raises(AssertionError) as caught:
            await _PATH_CONTRACTS[contract](**kwargs)
        assert type(caught.value) is parts_failed(*failed), caught.value
        if set(twists) & {"a-transfer-answers-no-entries", "rmdir-succeeds-and-removes-nothing"}:
            assert not set(failed) & set(_path_contract._DUPLICATE_PARTS), (
                f"{twists} fails a part of the known break"
            )
        if "the-earlier-is-refused-and-the-later-lands" in twists:
            assert type(caught.value) is not parts_failed(*_path_contract._DUPLICATE_PARTS)
    assert host._files == {}, sorted(host._files)
    if "rmdir-succeeds-and-removes-nothing" not in twists:
        assert host._dirs == set(), sorted(host._dirs)


@pytest.mark.asyncio
@pytest.mark.parametrize("module", ["prior", "at-open"])
@pytest.mark.parametrize("entry", ["run", "session"])
@pytest.mark.parametrize(
    ("twists", "failed"),
    [((), None), (("answers-the-previous-call",), ("answers",))],
    ids=["an honest host", "a host that answers a call late"],
)
async def test_a_traced_answer_fails_as_exactly_its_forms_parts(
    module, entry, twists, failed, monkeypatch
):
    """Each traced item passes an honest host and fails a late one with its forms' answer parts."""
    monkeypatch.setattr(_answer_traced_at_open_contract, "traced_opener", _fake_traced_opener)
    contract = (
        _answer_traced_contract.test_a_prior_set_x_leaves_each_answer_its_own
        if module == "prior"
        else _answer_traced_at_open_contract.test_a_shell_traced_at_open_leaves_each_answer_its_own
    )
    resolved = _fake_cell(_FakeHost(*twists), entry)
    if failed is None:
        await contract(resolved_cell=resolved)
        return
    with pytest.raises(AssertionError) as caught:
        await contract(resolved_cell=resolved)
    assert type(caught.value) is parts_failed(*(f"{entry}-{part}" for part in failed)), caught.value


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("twists", "failed"),
    [((), None), (("expect-one-round-behind",), ("round-1",))],
    ids=["an honest host", "a host one round behind"],
)
async def test_the_first_expect_fails_as_its_first_round(twists, failed):
    """The rounds item passes an honest host and fails one round behind as round 1 alone."""
    contract = _answer_expect_contract.test_each_expect_returns_its_own_round
    notes: "list[str]" = []
    kwargs = {"resolved_cell": _fake_cell(_FakeHost(*twists)), "note_observable": notes.append}
    if failed is None:
        await contract(**kwargs)
        assert notes == []
        return
    with pytest.raises(AssertionError) as caught:
        await contract(**kwargs)
    assert type(caught.value) is parts_failed(*failed), caught.value
    assert notes
    assert "not judged" in notes[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["run", "exec"])
@pytest.mark.parametrize(
    ("twists", "failed"),
    [((), None), (("expects-refuses-backreference",), "compiles")],
    ids=["an honest host", "a host that refuses the backreference"],
)
async def test_a_backreference_fails_as_exactly_its_forms_compiles_part(entry, twists, failed):
    """The backreference item passes an honest host and a refusal fails only the compiles part."""
    contract = (
        _answer_backreference_contract.test_a_backreference_in_expects_compiles_and_answers_once
    )
    resolved = _fake_cell(_FakeHost(*twists), entry)
    if failed is None:
        await contract(resolved_cell=resolved)
        return
    with pytest.raises(AssertionError) as caught:
        await contract(resolved_cell=resolved)
    assert type(caught.value) is parts_failed(f"{entry}-{failed}"), caught.value


_MISLANDED_PARTS = {
    "checksum": ("put", "get"),
    "space": ("put", "get"),
    "duplicate": ("put-concurrent", "put-serial-later-refused", "put-serial-bytes"),
}
"""The parts each path contract fails when the server lands a put under its own root."""


@pytest.mark.asyncio
@pytest.mark.parametrize("contract", sorted(_PATH_CONTRACTS))
@pytest.mark.parametrize(
    "twist", ["the-server-refuses-every-host-path", "the-server-lands-a-put-under-its-own-root"]
)
async def test_a_path_contract_fails_on_a_server_whose_root_is_not_the_host_s(
    contract, twist, tmp_path
):
    """A server that refuses the host path fails each contract as the chrooted cell declares.

    It fails no part of the duplicate contract, whose judges take a clean
    refusal. One that lands a put under its own root fails every put the host
    reads back, and its gets as the refusing server's do. Neither leaves a
    file at a host path.
    """
    remote = tmp_path / "remote"
    remote.mkdir()
    local = tmp_path / "local"
    local.mkdir()
    host = _FakeHost(twist)
    failed = (
        _path_contract._JAIL_PARTS[_PATH_CONTRACTS[contract].__name__]
        if twist == "the-server-refuses-every-host-path"
        else _MISLANDED_PARTS[contract]
    )
    kwargs = {
        "resolved_cell": _fake_cell(host),
        "remote_scratch": remote,
        "tmp_path": local,
        "worker_id": "gw10",
    }
    if not failed:
        await _PATH_CONTRACTS[contract](**kwargs)
    else:
        with pytest.raises(AssertionError) as caught:
            await _PATH_CONTRACTS[contract](**kwargs)
        assert type(caught.value) is parts_failed(*failed), caught.value
    assert host._files == {}, sorted(host._files)
    assert host._dirs == set(), sorted(host._dirs)
    assert bool(host.server_root_files) is (twist == "the-server-lands-a-put-under-its-own-root")


@pytest.mark.asyncio
async def test_the_duplicate_control_fails_when_the_earlier_kept_judge_is_blind(
    tmp_path, monkeypatch
):
    """With the earlier-kept judge reading the first answer it ever read, the control fails.

    The judge first reads the first source's bytes, so a blind judge reads them
    for every later destination too and takes the later source's bytes.
    """
    judge = _path_contract.assert_earlier_kept
    first_answer: "list[str | None]" = []

    async def blind(result, *, read, **kwargs):
        async def stuck():
            if not first_answer:
                first_answer.append(await read())
            return first_answer[0]

        await judge(result, read=stuck, **kwargs)

    monkeypatch.setattr(_path_contract, "assert_earlier_kept", blind)
    remote = tmp_path / "remote"
    remote.mkdir()
    host = _FakeHost()
    with pytest.raises(AssertionError, match="earlier kept"):
        await CONTROLS["transfer-path-duplicate"](
            resolved_cell=_fake_cell(host),
            remote_scratch=remote,
            tmp_path=tmp_path,
            worker_id="master",
        )
    assert host._files == {}, sorted(host._files)


_PATH_HOME_CONTRACTS = {
    "relative": _path_home_contract.test_a_relative_path_is_taken_from_the_home,
    "tilde": _path_home_contract.test_a_tilde_is_the_home,
    "named home": _path_home_contract.test_a_named_home_is_refused,
    "semicolon": _path_home_contract.test_a_semicolon_is_part_of_the_name,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_id", ["master", "gw10"])
@pytest.mark.parametrize(
    ("contract", "twists", "failed"),
    [
        ("relative", (), None),
        ("tilde", (), None),
        ("named home", (), None),
        ("semicolon", (), None),
        ("relative", ("relative-lands-in-the-scratch-directory",), ("put",)),
        (
            "tilde",
            ("a-tilde-is-a-literal-directory",),
            ("put", "get", "put-default-dir", "get-default-dir"),
        ),
        ("named home", ("a-tilde-is-a-literal-directory",), ("name-put", "name-get")),
        ("semicolon", ("a-semicolon-runs",), ("get", "get-canary")),
        ("named home", ("a-named-home-lands-in-the-scratch-directory",), ("name-put",)),
    ],
    ids=[
        "relative on an honest host",
        "tilde on an honest host",
        "named home on an honest host",
        "semicolon on an honest host",
        "relative where a relative put lands in the scratch directory",
        "tilde where a tilde is a literal directory",
        "named home where a tilde is a literal directory",
        "semicolon where the text after a semicolon runs",
        "named home where a refused named home lands in the scratch directory",
    ],
)
async def test_a_home_path_contract_fails_as_exactly_the_parts_a_break_reaches(
    contract, twists, failed, worker_id, tmp_path
):
    """Each home path contract passes an honest host and fails a broken one with the exact class.

    The fake host's ``default_dest_dir`` is restored after the item.
    """
    remote = tmp_path / "remote"
    remote.mkdir()
    local = tmp_path / "local"
    local.mkdir()
    host = _FakeHost(*twists)
    host.scratch = remote
    kwargs = {
        "resolved_cell": _fake_cell(host),
        "remote_scratch": remote,
        "tmp_path": local,
        "worker_id": worker_id,
    }
    if failed is None:
        await _PATH_HOME_CONTRACTS[contract](**kwargs)
    else:
        with pytest.raises(AssertionError) as caught:
            await _PATH_HOME_CONTRACTS[contract](**kwargs)
        assert type(caught.value) is parts_failed(*failed), caught.value
    if "a-tilde-is-a-literal-directory" in twists and contract == "tilde":
        tilde_subs = [one for one in host.put_dirs if len(one.parts) == 2 and one.parts[0] == "~"]
        assert tilde_subs, f"no put to ~/<sub> was attempted: {host.put_dirs}"
    assert host.default_dest_dir == Path()
    assert host._files == {}, sorted(host._files)
    assert host._dirs == set(), sorted(host._dirs)


@pytest.mark.asyncio
@pytest.mark.parametrize("tilde_before", [False, True], ids=["no ~ before", "a ~ before"])
async def test_a_home_path_contract_removes_what_it_made_under_a_literal_tilde(
    tilde_before, tmp_path
):
    """Every token-named path under a literal ``~`` goes; a ``~`` that was there before stays.

    The host takes ``~`` literally and makes a put's missing directory, so the
    item's puts make ``~`` and ``~/<sub>`` in the home and the scratch directory.
    """
    remote = tmp_path / "remote"
    remote.mkdir()
    local = tmp_path / "local"
    local.mkdir()
    host = _FakeHost("a-tilde-is-a-literal-directory", "a-put-makes-its-directory")
    host.scratch = remote
    before = {f"{host.home}/~"} if tilde_before else set()
    host._dirs |= before
    with pytest.raises(AssertionError) as caught:
        await _path_home_contract.test_a_tilde_is_the_home(
            resolved_cell=_fake_cell(host), remote_scratch=remote, tmp_path=local, worker_id="gw10"
        )
    assert "left-clean" not in str(caught.value), caught.value
    assert any("/~/" in one for one in host.put_dirs_made), host.put_dirs_made
    assert host._files == {}, sorted(host._files)
    assert host._dirs == before, sorted(host._dirs)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["a b.bin", "a;touch canary.bin"])
async def test_a_removal_takes_a_spaced_or_semicolon_name_as_one_word(name, tmp_path):
    """The cleanup quotes its path: the whole name is removed and nothing after a ``;`` runs."""
    host = _FakeHost()
    path = tmp_path / name
    host._files[str(path)] = b"x"
    assert shlex.split(remove_command(POSIX, path)) == ["rm", str(path)]
    removed = await remove_landed(host, POSIX, path)  # type: ignore[arg-type]
    assert removed.is_ok, removed.output
    assert host._files == {}, sorted(host._files)


@pytest.mark.parametrize("surface", [surface.id for surface in SURFACES])
def test_every_control_is_reached_through_exactly_its_contracts_entries(surface):
    """The collator judges a control's cells by the CONTROL's own marker, so they must agree."""
    contract = next(one.contract for one in SURFACES if one.id == surface)
    assert entries_declared(positive_control_for(surface)) == entries_declared(contract), surface


def test_the_schemas_entry_enum_is_every_entry_the_suite_knows():
    """``CellOutcome.entry`` admits exactly the entries the suite knows."""
    schema = json.loads(SCHEMA_PATH.read_text())
    assert schema["$defs"]["CellOutcome"]["properties"]["entry"]["enum"] == DECLARABLE_ENTRIES


# --------------------------------------------------------------------------
# THE OBSERVABLE EACH CONTRACT DECLARES
# --------------------------------------------------------------------------
#
# §5 requires a `measured-ok` cell to name its `observable`, and the ruling of
# 2026-08-24 refuses to let it be DERIVED from the surface id: a field that
# cannot disagree with the cell's own key satisfies the schema while proving
# nothing. So each contract declares one, and these guards keep the
# declarations honest the way the control guards keep the controls honest.


def test_every_surface_declares_exactly_one_observable():
    """A surface with no declared observable can never be marked ``measured-ok``.

    Both directions, like the control guard beside it. A contract that lost its
    marker would quietly become a row no run can ever move off ``untested`` --
    a matrix that goes stale in one cell and looks like it was simply never
    drawn -- and an observable declared for a surface the tree no longer has is
    a declaration nothing reads.
    """
    declared = {entry.contract: entry.template for entry in discover_observables()}
    assert set(declared) == {surface.contract for surface in SURFACES}, (
        f"the contracts declaring an observable are not the matrix's surfaces: "
        f"{sorted(set(declared) ^ {surface.contract for surface in SURFACES})}"
    )
    unreadable = sorted(contract for contract, template in declared.items() if not template)
    assert unreadable == [], (
        f"{unreadable} carry an @pytest.mark.observable whose argument this cannot read "
        f"from source -- a computed marker puts the declaration where no guard can follow"
    )


def test_a_positive_control_declares_no_observable_of_its_own():
    """The declaration belongs to the CONTRACT; a control vouches for it.

    Without this, a control carrying the marker would arrive in
    :func:`discover_observables` as an eighth declaration and the both-ways
    check above would fail for a confusing reason. Stated as its own claim so
    the failure names the real mistake.
    """
    controls = {control.nodeid for control in discover_controls()}
    overlap = sorted(controls & {entry.contract for entry in discover_observables()})
    assert overlap == [], f"{overlap} are positive controls carrying a contract's marker"


@pytest.mark.parametrize(
    ("userland", "element"),
    [("gnu", "test1"), ("busybox-1.35.0", "bb1350"), ("zephyr-3.7", "zephyr37_fat")],
)
def test_every_declared_observable_renders_against_every_vocabulary(userland, element):
    """A template naming a field that does not exist must fail HERE, not in a run.

    An unrenderable template reaches a reporting hook, where it either raises
    inside `pytest_runtest_makereport` (an INTERNALERROR far from the edit) or,
    worse under a laxer renderer, reaches the artifact as a literal
    ``{words.typo}`` that the docs page then publishes.

    The timeout contract is excluded on Zephyr rather than expected to render:
    its ``applicable_cell`` keeps it off every Zephyr cell precisely because
    that userland has no command that outlives a budget, so its template
    interpolates a ``None`` there and no run can ever produce it.
    """
    words = vocabulary_for(userland=userland, element=element)
    resolved = _fabricated_cell(element, "telnet", "console", kind="bed-zephyr")
    resolved = ResolvedCell(
        cell=resolved.cell,
        kind=resolved.kind,
        open_host=resolved.open_host,
        remote_scratch=None,
        vocabulary=words,
    )
    for entry in discover_observables():
        if "timeout" in entry.contract and words.long_running_command is None:
            continue
        rendered = render_observable(entry.template, resolved)
        assert rendered.strip(), entry.contract
        # A placeholder is `{name}` or `{name.field}`; a vocabulary word's own
        # braces (`${OTTO_CF_RUN-unset}` in the state read) are not one.
        assert re.search(r"\{[A-Za-z_][\w.]*\}", rendered) is None, (
            f"{entry.contract}: unrendered placeholder in {rendered!r}"
        )


def test_no_declared_observable_is_a_restatement_of_its_surface(committed):
    """★ THE RULING'S CENTRAL POINT, made checkable.

    "Deriving it from the surface id would make the field a restatement of the
    cell's own key, which is worse than absent." So no rendered observable may
    BE its surface's id or title -- and each must name something the surface's
    name does not: a command, a result attribute, a transport.

    Weak on its own, and it is here because the strong form is elsewhere:
    ``test_the_output_observable_differs_between_the_two_vocabularies`` in
    ``tests/unit/test_conformance_bed.py`` measures that one surface's
    observable really DIFFERS between two userlands, which no derivation from a
    surface id could do.
    """
    words = vocabulary_for(userland="gnu", element="test1")
    base = _fabricated_cell("test1", "ssh", "scp", kind="bed-unix")
    resolved = ResolvedCell(
        cell=base.cell,
        kind=base.kind,
        open_host=base.open_host,
        remote_scratch=None,
        vocabulary=words,
    )
    by_contract = {surface.contract: surface for surface in SURFACES}
    for entry in discover_observables():
        surface = by_contract[entry.contract]
        rendered = render_observable(entry.template, resolved)
        assert rendered != surface.id
        assert rendered != surface.title
        assert len(rendered) > len(surface.title), (
            f"{surface.id}: the declared observable {rendered!r} is no more specific "
            f"than the row's own title, so it carries no information"
        )


def test_every_observed_cell_names_its_observable(committed):
    """★ WHY `CellOutcome` NOW STORES ITS OWN `observable`.

    It once did not, on a measurement: every drawn cell of a profile watched the
    same thing up to the transport token its ``transfer`` field already names,
    so a per-cell string would only have repeated a sentence. That stops being
    true the day a limitation applies to ONE term or ONE entry of a device --
    ``run`` and ``exec`` of a command contract can watch different things on the
    same cell, and the page must be able to say which. The cell-level
    ``observable`` stays as the join a uniform surface renders; the per-cell
    field is what lets a non-uniform one be published per cell rather than
    hidden inside that join.

    So every entry of every committed ``observed_cells`` names its observable,
    and the schema requires it there.
    """
    entries = [
        (f"{surface}.{profile}", entry)
        for surface, row in committed["cells"].items()
        for profile, cell in row.items()
        for entry in cell.get("observed_cells", [])
    ]
    assert entries, "no committed cell has a breakdown, so this examined nothing"
    missing = sorted({where for where, entry in entries if not entry.get("observable")})
    assert not missing, f"observed_cells entries with no observable of their own: {missing}"


# --------------------------------------------------------------------------
# COLLATION -- the only writer of a `measured-*` verdict
# --------------------------------------------------------------------------
#
# `scripts/collate_support_matrix.py` folds a run's observation records into
# the committed artifact. Everything below drives its PURE half (`collate`),
# which reads no clock, no filesystem and no environment, so a synthetic record
# set produces an exactly assertable cell.
#
# ★ WHAT THESE GUARDS CANNOT SEE, stated because Task 3's deepest finding was
# that existence and wiring guards are blind to vacuity, and the same class of
# blindness applies here at a different level. These prove that the COLLATOR
# refuses to mint a verdict without its evidence. They cannot prove that a cell
# already in the committed JSON was minted by the collator rather than typed by
# hand: the records are run output and git-ignored, so a hand-edit that picks a
# real element, a real control nodeid on a real cell of that element, and an
# invented `observable` satisfies the schema, `positive_control_errors` and
# every check in this file. `test_the_committed_verdicts_are_reproducible_from_the_records`
# is the one guard that closes it, and it can only run where the records are --
# this dev VM after a bed lane. It is INERT in CI and says so out loud.


def _unchanged(committed: dict, result, at: "tuple[str, str]") -> bool:
    """Whether the cell at *at* came through a collation untouched.

    REFUSED IS NOT DOWNGRADED, and this is how the difference is asserted. The
    naive spelling -- compare against ``{"status": "untested"}`` -- was written
    first and is WRONG the moment the committed artifact holds real verdicts,
    which it does the moment `make conformance-bed` has ever run here. It would
    then fail for having a verdict rather than for having been rewritten, and a
    guard that fails for the wrong reason invites being "fixed" by weakening it.
    """
    surface, profile = at
    return result.matrix["cells"][surface][profile] == committed["cells"][surface][profile]


#: userland prefix -> the venue kind that stands a host of it up. The mapping
#: ``tests/conformance/_bed.py::_kind_for_userland`` makes, restated here from
#: the PROFILE rather than from the element's name -- an
#: ``element.startswith("zephyr")`` sniff is a guess about a naming convention,
#: and that module's own docstring rejects it.
_BED_KINDS = (("zephyr-", "bed-zephyr"), ("busybox-", "bed-busybox"), ("gnu", "bed-unix"))


def _bed_label(element: str, term: str = "telnet", transfer: str = "console") -> str:
    """A bed cell label, spelled the way ``cell_label`` spells it.

    ★ THIS USED TO ANSWER ``bed-unix`` FOR EVERY BUSYBOX GUEST, which is a
    label the bed venue never draws -- the five BusyBox cells are
    ``bed-busybox[...]``. MEASURED against ``bed_space()`` while adding the
    per-cell breakdown. It went unnoticed because nothing resolved a label
    until then: the only guard that resolves anything, the positive-control
    one, is driven from the Zephyr fixture. It mattered most in
    ``test_one_failing_cell_makes_the_whole_element_broken``, the guard for
    otto's ``nc`` gap and the exact case this breakdown exists for.
    """
    profile = profile_for(element)
    assert profile is not None, f"{element} is in no profile column, so this fixture is wrong"
    kind = next(kind for prefix, kind in _BED_KINDS if profile.startswith(prefix))
    return f"{kind}[{element}:{term}:{transfer}]"


_TRANSFER_CONTROL = (
    "tests/conformance/test_transfer_contract.py"
    "::test_control_the_roundtrip_comparison_rejects_a_corrupted_byte"
)
_OBSERVABLE = "the bytes get() reads back over `console` after put() of a known payload"


def _record(kind: str, surface: str, contract: str, element: str, label: str, **extra) -> dict:
    """One well-formed BED record, with only the fields the collator reads.

    ★ ``term`` AND ``transfer`` ARE DERIVED FROM THE LABEL, not fixed. They
    used to be the literals ``telnet`` / ``console`` whatever label the caller
    passed, so every fixture that varied the transport -- including
    ``test_one_failing_cell_makes_the_whole_element_broken``, the guard for
    otto's ``nc`` gap -- produced records whose axes contradicted their own
    cell id. Nothing read those two fields until the per-cell breakdown did,
    so nothing noticed. A real record reads all three off one ``ResolvedCell``
    (``tests/conformance/_observation.py::cell_facts``) and they cannot
    disagree there; this keeps the fixture in the same shape.
    """
    profile = profile_for(element)
    assert profile is not None, f"{element} is in no profile column, so this fixture is wrong"
    kind_prefix, axes = label.split("[", 1)
    label_element, term, transfer, *entry = axes.rstrip("]").split(":")
    assert label_element == element, f"{label} is not a cell of {element}"
    return {
        "format": 2,
        "kind": kind,
        "surface": surface,
        "contract": contract,
        "venue": "bed",
        "as_of": "2026-08-24",
        "element": element,
        "profile": profile,
        "term": term,
        "transfer": transfer,
        "cell_kind": kind_prefix,
        "cell_label": label,
        "entry": entry[0] if entry else "",
    } | extra


def _observation(element, *, surface="transfer-roundtrip", label=None, outcome=PASSED, **extra):
    """A contract's result on one cell, evidential by default."""
    contract = next(s.contract for s in SURFACES if s.id == surface)
    label = label or _bed_label(element)
    return _record(
        "observation",
        surface,
        contract,
        element,
        label,
        nodeid=f"{contract}[{label}]",
        outcome=outcome,
        evidential=is_evidential(outcome),
        observable=extra.pop("observable", _OBSERVABLE),
        **extra,
    )


def _control(element, *, surface="transfer-roundtrip", label=None, outcome=PASSED):
    """The matching positive control's result on that same cell."""
    control = positive_control_for(surface)
    label = label or _bed_label(element)
    return _record(
        CONTROL,
        surface,
        control,
        element,
        label,
        nodeid=f"{control}[{label}]",
        outcome=outcome,
        evidential=is_evidential(outcome),
    )


def _exclusion(element, *, surface="transfer-roundtrip", label=None):
    """A drawn cell a contract declared outside its domain."""
    contract = next(s.contract for s in SURFACES if s.id == surface)
    label = label or _bed_label(element)
    module = contract.split("::", 1)[0]
    return _record(
        DOMAIN_EXCLUSION,
        surface,
        contract,
        element,
        label,
        probed=f"{module}::applicable_cell({label})",
        probe_result="False -- ResolvedCell.remote_scratch is None",
    )


#: The real mixed case, and the reason Chris ruled for per-element evidence:
#: `zephyr-3.7` x transfer is measurable on two of its four elements and not on
#: the other two, so the cell cannot hold one honest scalar verdict.
_ZEPHYR37_OBSERVED = ("zephyr37_fat", "zephyr37_lfs")
_ZEPHYR37_NOT_OBSERVABLE = ("zephyr37_nofs", "zephyr37_llext")


def _mixed_records() -> "list[dict]":
    """The record set a real bed lane leaves for ``zephyr-3.7`` x transfer."""
    records = []
    for element in _ZEPHYR37_OBSERVED:
        records += [_observation(element), _control(element)]
    records += [_exclusion(element) for element in _ZEPHYR37_NOT_OBSERVABLE]
    return records


def test_a_format_1_record_is_discarded_and_counted(committed):
    """A record from before entries existed cannot say which entry it measured.

    It goes through the one discard path every unreadable record takes, and the
    report counts it -- never read as an entry-less modern record.
    """
    format_1_record = _observation("zephyr37_fat") | {"format": 1}
    format_1_record.pop("entry")
    format_2_record = _observation("zephyr37_lfs")
    result = collate(committed, [format_1_record, format_2_record])
    assert len(result.discarded) == 1
    assert result.discarded[0].records == [format_1_record]
    reason = result.discarded[0].reason
    assert reason.startswith("not format "), reason
    lines = report(result, records_dir=Path("records"), writing=False)
    assert any(f"   1  {reason}" in line for line in lines), lines


def test_an_observed_cell_stores_its_own_observable(committed):
    """Each breakdown entry carries the observable ITS record declared, not the join."""
    records = []
    for element, observable in zip(
        _ZEPHYR37_OBSERVED, ("watched one way", "watched another"), strict=True
    ):
        records += [_observation(element, observable=observable), _control(element)]
    cell = collate(committed, records).matrix["cells"]["transfer-roundtrip"]["zephyr-3.7"]
    assert [entry["observable"] for entry in cell["observed_cells"]] == [
        "watched one way",
        "watched another",
    ], cell["observed_cells"]
    assert all("entry" not in entry for entry in cell["observed_cells"]), (
        "an entry-less contract's breakdown must not carry an entry key"
    )


def test_an_observed_cell_of_a_command_contract_names_its_entry(committed, monkeypatch):
    """Present exactly when the contract declares entries: here it does."""
    _marks_with_entries(monkeypatch, _TRANSFER_CONTRACT, ["run", "exec"])
    label = "bed-zephyr[zephyr37_fat:telnet:console:run]"
    records = [_observation("zephyr37_fat", label=label), _control("zephyr37_fat", label=label)]
    result = collate(committed, records)
    assert result.ok, result.refused
    cell = result.matrix["cells"]["transfer-roundtrip"]["zephyr-3.7"]
    assert [entry.get("entry") for entry in cell["observed_cells"]] == ["run"]


def test_a_command_record_without_an_entry_is_refused(committed, monkeypatch):
    """A record that disagrees with ``entries_declared(contract)`` is refused, both ways.

    A command contract's record with no entry cannot say how its command was
    issued; an unmarked contract's record naming one claims a measurement its
    contract never makes. Either is an emitter defect, and the cell is left as
    it was.
    """
    unmarked = [_observation("zephyr37_fat", label="bed-zephyr[zephyr37_fat:telnet:console:run]")]
    result = collate(committed, unmarked)
    assert not result.ok
    assert "entries" in result.refused[0], result.refused
    assert _unchanged(committed, result, TRANSFER_X_ZEPHYR37)
    _marks_with_entries(monkeypatch, _TRANSFER_CONTRACT, ["run", "exec"])
    result = collate(committed, [_observation("zephyr37_fat"), _control("zephyr37_fat")])
    assert not result.ok
    assert "entries" in result.refused[0], result.refused
    assert _unchanged(committed, result, TRANSFER_X_ZEPHYR37)


def test_a_rebuilt_matrix_is_format_2(committed):
    """``build_matrix`` writes the current format, and so does the collator --
    the format it was built with, never the one the artifact it read carried."""
    assert build_matrix(committed)["format"] == 2
    assert collate(committed | {"format": 1}, []).matrix["format"] == 2


def test_the_mixed_zephyr37_transfer_cell_collates_to_a_mixed_cell(committed):
    """★ THE CASE CHRIS'S RULING EXISTS FOR. If this is wrong, nothing else matters.

    `zephyr-3.7` x transfer must come out ``measured-ok`` on the two elements
    that have a filesystem AND record, per element, what was probed on the two
    that do not. A cell that published ``measured-ok`` while hiding the other
    two would mislead exactly the reader it exists to inform: someone pointing
    otto at a no-filesystem 3.7 board.

    Every field is asserted, not just the status. A collapse to a scalar
    verdict is the mutation this is written against, and a collator that
    dropped `not_observable` would still leave the status right.
    """
    result = collate(committed, _mixed_records())
    assert result.refused == []
    cell = result.matrix["cells"]["transfer-roundtrip"]["zephyr-3.7"]
    assert cell["status"] == "measured-ok"
    assert cell["observed_on"] == list(_ZEPHYR37_OBSERVED)
    assert [entry["element"] for entry in cell["not_observable"]] == list(_ZEPHYR37_NOT_OBSERVABLE)
    assert all(entry["probed"] and entry["probe_result"] for entry in cell["not_observable"])
    assert cell["observable"] == _OBSERVABLE
    assert cell["positive_control"] == f"{_TRANSFER_CONTROL}[{_bed_label('zephyr37_fat')}]"
    assert cell["venue"] == "bed"
    assert cell["as_of"] == "2026-08-24"
    # DERIVED, never stored: two of four elements are accounted for by a
    # verdict and two by a probe, so nothing is left unaccounted here.
    coverage = cell_coverage(result.matrix, "transfer-roundtrip", "zephyr-3.7")
    assert coverage.unaccounted == []


def test_a_mixed_cell_is_not_collapsed_to_a_scalar_verdict(committed):
    """The same records, minus the exclusions: the cell must NARROW, not lie.

    ★ MUTATION (d). A collator that dropped the per-element breakdown would
    produce an identical `status` and an identical `observed_on` here, and only
    the two lists tell the two runs apart -- so this asserts the DIFFERENCE
    between a cell that knows why two elements are missing and one that does
    not. The second is a legitimate state (nobody has drawn them), and it is
    `unaccounted`, which the renderer must show and the artifact must not store.
    """
    only_observed = [r for r in _mixed_records() if r["kind"] != DOMAIN_EXCLUSION]
    cell = collate(committed, only_observed).matrix["cells"]["transfer-roundtrip"]["zephyr-3.7"]
    assert cell["status"] == "measured-ok"
    assert cell["observed_on"] == list(_ZEPHYR37_OBSERVED)
    assert cell["not_observable"] == [], (
        "with no exclusion records, the two remaining elements are NOT-YET-DRAWN and the "
        "cell must not claim their environment cannot express the observable"
    )
    matrix = collate(committed, only_observed).matrix
    assert cell_coverage(matrix, "transfer-roundtrip", "zephyr-3.7").unaccounted == list(
        _ZEPHYR37_NOT_OBSERVABLE
    )


def test_collating_nothing_leaves_the_matrix_byte_identical(committed):
    """★ MUTATION (b), in its purest form: absence must change NOTHING.

    A collator that reset undrawn cells to ``untested`` would destroy the
    matrix on every sampled run -- the bed lane at its default budget draws a
    fraction of the space -- and the destruction would look like ordinary
    churn. Compared as SERIALISED JSON rather than as objects, because "byte
    identical" is the claim: a re-ordered key list is a diff Chris would have
    to review.
    """
    measured = collate(committed, _mixed_records()).matrix
    again = collate(measured, [])
    assert json.dumps(again.matrix, indent=2) == json.dumps(measured, indent=2)
    assert again.changed == {}
    assert again.refused == []


def test_a_run_that_drew_one_cell_leaves_every_other_verdict_untouched(committed):
    """★ MUTATION (b) with the hostile condition INJECTED rather than inherited.

    The previous guard passes trivially against a collator that writes nothing
    at all. This one starts from a matrix that already holds SIX measured
    cells, collates a run that drew exactly ONE of them, and requires the other
    five to survive byte for byte -- so a collator that rebuilt the grid from
    the records it happened to see reddens here and not there.
    """
    populated = collate(committed, _mixed_records()).matrix
    for surface in ("exec-exit-code", "exec-framing", "timeout"):
        for element in ("test1", "test2"):
            label = _bed_label(element, "ssh", "scp")
            populated = collate(
                populated,
                [
                    _observation(element, surface=surface, label=label),
                    _control(element, surface=surface, label=label),
                ],
            ).matrix
    before = {
        (surface, profile): json.dumps(cell, sort_keys=True)
        for surface, row in populated["cells"].items()
        for profile, cell in row.items()
        if cell["status"] != "untested"
    }
    assert len(before) >= 4, f"the fixture must populate several cells, not {len(before)}"

    redrawn = collate(populated, _mixed_records())
    after = {
        (surface, profile): json.dumps(cell, sort_keys=True)
        for surface, row in redrawn.matrix["cells"].items()
        for profile, cell in row.items()
        if cell["status"] != "untested"
    }
    assert after == before, "a run that drew ONE cell rewrote or dropped another"
    assert redrawn.changed == {}


def test_hermetic_records_are_discarded_loudly_and_populate_nothing(committed):
    """★ MUTATION (c) — the ruling of 2026-08-24, and its LOUDNESS half.

    Hermetic cells have no lab entry, so `axes_for('busybox-1.16.1')` raises and
    every hermetic record's `profile` is null: it can populate NO column. The
    collator drops them -- and SAYS how many and why, because a collator that
    silently discarded 48 records would look exactly like a broken one and the
    next person could not tell which.

    Both halves are asserted. A collator that dropped them silently satisfies
    "populates nothing"; one that reported them and folded them in anyway
    satisfies "says how many".
    """
    hermetic = [
        {**_observation("zephyr37_fat"), "venue": "hermetic", "profile": None, "element": "local"}
        for _ in range(3)
    ]
    result = collate(committed, [*hermetic, *_mixed_records()])
    assert result.matrix["cells"]["transfer-roundtrip"]["zephyr-3.7"]["status"] == "measured-ok"
    for surface, row in result.matrix["cells"].items():
        for profile, cell in row.items():
            assert "local" not in cell.get("observed_on", []), f"{surface} x {profile}"
    lines = "\n".join(report(result, records_dir=Path("nowhere"), writing=False))
    assert "DISCARDED 3 record(s)" in lines, lines
    assert "hermetic cells have no lab entry" in lines, lines
    assert "ci-hermetic" in lines, "the report must name the spec deviation it embodies"


def test_a_cell_whose_positive_control_did_not_pass_is_refused(committed):
    """★ MUTATION (a). A contract's pass is evidence only if the instrument could say no.

    The contract passes on both elements; the control FAILS on one. A collator
    that only CONSTRUCTED the positive-control nodeid would write ``measured-ok``
    here -- the nodeid is well formed, names the right surface and really
    collects -- and the cell would cite a test that had just proved it could not
    tell a wrong answer from a right one.

    Refused, not downgraded: the cell keeps whatever it had, and the collation
    reports non-`ok` so a person sees it.
    """
    records = [r for r in _mixed_records() if r["kind"] != CONTROL]
    records += [_control("zephyr37_fat"), _control("zephyr37_lfs", outcome=FAILED)]
    result = collate(committed, records)
    assert _unchanged(committed, result, ("transfer-roundtrip", "zephyr-3.7"))
    assert not result.ok
    assert any("no positive control PASSED" in why for why in result.refused), result.refused
    assert any("zephyr37_lfs" in why for why in result.refused), result.refused


def test_a_cell_with_no_positive_control_record_at_all_is_refused(committed):
    """The same refusal when the control never RAN, which is the commoner case.

    A run that selected only the contracts leaves no control record, and the
    honest answer is that nothing showed the observable could go red -- not
    that the control is assumed to have passed because it exists in the tree.
    """
    result = collate(committed, [r for r in _mixed_records() if r["kind"] != CONTROL])
    assert _unchanged(committed, result, ("transfer-roundtrip", "zephyr-3.7"))
    assert any("no positive control PASSED" in why for why in result.refused), result.refused


def test_a_broken_cells_passing_route_must_have_its_own_passing_control(committed):
    """★ THE DEFECT THIS TASK EXISTS FOR, as the collator's refusal.

    ``bb1161`` moves files over ``shell`` and not over ``nc``, so the cell is
    honestly ``measured-broken`` and the page says *"Only over ``shell``. You
    can put a file on the device and get the same bytes back over ``shell``"*.
    That is a ``measured-ok``-strength claim about one route. Here the
    ``shell`` CONTROL fails while the ``shell`` contract passes -- so nothing
    showed the roundtrip comparison could reject a wrong answer there, and the
    contract's pass beside it proves nothing.

    THE OLD COLLATOR WROTE THIS CELL. It reached the citation check only for a
    whole-cell ``positive_control``, found the ``nc`` route uncontrolled,
    omitted the field and published the row anyway -- with its positive
    sentence intact and no control named. Refused now, not downgraded: the
    cell keeps whatever it had and the collation reports non-``ok``.

    The ``nc`` half is left exactly as a real lane leaves it (contract and
    control both xfailed), so the refusal can only be about the ``shell``
    route.
    """
    records = []
    for transfer, obs, ctl in (("shell", PASSED, FAILED), ("nc", XFAILED, XFAILED)):
        label = _bed_label("bb1161", "telnet", transfer)
        records += [
            _observation("bb1161", label=label, outcome=obs),
            _control("bb1161", label=label, outcome=ctl),
        ]
    result = collate(committed, records)
    assert _unchanged(committed, result, TRANSFER_X_BUSYBOX1161)
    assert not result.ok
    assert any("no positive control PASSED" in why for why in result.refused), result.refused
    assert any("bed-busybox[bb1161:telnet:shell]" in why for why in result.refused), result.refused
    assert not any("bed-busybox[bb1161:telnet:nc]" in why for why in result.refused), (
        "the refusal named the FAILING route, which never claims anything positive -- "
        "requiring a control there would make an honest broken cell unwritable"
    )


def test_a_mixed_cell_cites_the_control_for_the_route_it_still_claims(committed):
    """★ THE OTHER HALF, and the one a refusal guard alone cannot prove.

    A collator that refused every mixed cell would satisfy the row above and
    publish nothing. This is the real bed shape -- contract and control both
    pass over ``shell``, both xfail over ``nc`` -- and the cell must come out
    ``measured-broken`` with the ``shell`` route naming its own control and
    the ``nc`` route naming none.

    The expected nodeid is written OUT IN FULL rather than rebuilt from
    ``positive_control_for`` and the label, for task 4b's reason: comparing
    the output against the helper that built its input is a guard that agrees
    with itself even when both are wrong.
    """
    records = []
    for transfer, outcome in (("shell", PASSED), ("nc", XFAILED)):
        label = _bed_label("bb1161", "telnet", transfer)
        records += [
            _observation("bb1161", label=label, outcome=outcome),
            _control("bb1161", label=label, outcome=outcome),
        ]
    matrix = collate(committed, records).matrix
    cell = matrix["cells"]["transfer-roundtrip"]["busybox-1.16.1"]
    assert cell["status"] == "measured-broken"
    cited = {entry["transfer"]: entry.get("positive_control") for entry in cell["observed_cells"]}
    assert cited == {
        "shell": (
            "tests/conformance/test_transfer_contract.py"
            "::test_control_the_roundtrip_comparison_rejects_a_corrupted_byte"
            "[bed-busybox[bb1161:telnet:shell]]"
        ),
        "nc": None,
    }, cell["observed_cells"]
    # AND THE CELL STILL CANNOT MAKE THE WHOLE-CELL CLAIM. The cell-level field
    # means "every contributing route was controlled", which is false here; the
    # per-route field is what carries the half that IS backed.
    assert "positive_control" not in cell
    assert _at(positive_control_errors(matrix), TRANSFER_X_BUSYBOX1161) == []


def test_a_routes_citation_is_the_controls_nodeid_and_not_the_contracts(committed):
    """READ off the control record, never taken from the observation beside it.

    The two records share a cell and differ in exactly one field that matters
    here, and a collator reaching for ``record["nodeid"]`` on the wrong one
    would produce a citation that is well formed, really collected and names
    the test whose pass is the thing being vouched FOR.
    """
    label = _bed_label("bb1161", "telnet", "shell")
    records = [_observation("bb1161", label=label), _control("bb1161", label=label)]
    cell = collate(committed, records).matrix["cells"]["transfer-roundtrip"]["busybox-1.16.1"]
    entry = cell["observed_cells"][0]
    assert (
        "test_control_the_roundtrip_comparison_rejects_a_corrupted_byte"
        in (entry["positive_control"])
    )
    assert entry["positive_control"] != cell["nodeid"]
    assert not entry["positive_control"].startswith(f"{cell['nodeid']}[")


def test_a_failing_route_whose_control_passed_still_cites_it(committed):
    """★ THE COLLATOR REPORTS THE RECORD, IT DOES NOT DECIDE WHAT THE PAGE NEEDS.

    I first wrote this guard the other way round -- a route the contract did
    not pass on makes no positive claim, so a citation there "would be evidence
    attached to nothing" -- and the implementation disagreed with me. The
    implementation is right. ``_observed_cells``' whole discipline is that
    every value is LIFTED FROM THE RECORD; withholding a control record that
    really passed, because of a judgement about what a renderer will say, is
    the collator editorialising over its own evidence.

    And the state it reports is worth reporting. A contract that failed beside
    a control that PASSED says the instrument could tell a wrong answer from a
    right one on that very route -- so the failure is the product's, not the
    check's blindness. That is a stronger broken claim than "everything here
    failed", and the schema permits the field on a failing entry for exactly
    this reason.

    INJECTED rather than inherited, which is what makes this about the rule
    instead of about whatever the committed artifact holds.
    """
    records = []
    for transfer, obs in (("shell", PASSED), ("nc", XFAILED)):
        label = _bed_label("bb1161", "telnet", transfer)
        records += [
            _observation("bb1161", label=label, outcome=obs),
            _control("bb1161", label=label, outcome=PASSED),
        ]
    matrix = collate(committed, records).matrix
    cell = matrix["cells"]["transfer-roundtrip"]["busybox-1.16.1"]
    cited = {entry["transfer"]: entry.get("positive_control") for entry in cell["observed_cells"]}
    assert cited["nc"] is not None, cited
    assert cited["nc"].endswith("[bed-busybox[bb1161:telnet:nc]]"), cited
    assert cited["shell"] is not None, cited
    assert cited["shell"].endswith("[bed-busybox[bb1161:telnet:shell]]"), cited
    assert _at(positive_control_errors(matrix), TRANSFER_X_BUSYBOX1161) == []
    # EVERY contributing route IS controlled here, so the whole-cell claim is
    # available even though the cell is broken -- the state the schema permits
    # and the collator had no way to reach before.
    assert "positive_control" in cell
    # AND THE PAGE MUST NOT DROP IT. The row claims nothing about `nc`, so a
    # renderer keyed on "routes the page promises" would silently lose a piece
    # of evidence the artifact holds -- which is this page's own subject.
    block = _evidence_block(
        _page(_with_cell(committed, cell, TRANSFER_X_BUSYBOX1161)[0]),
        "transfer-roundtrip",
        "busybox-1.16.1",
    )
    assert f"*Positive control over `nc`:* `{cited['nc']}`" in block, block


def test_a_control_from_another_surface_cannot_stand_in(committed):
    """A control is evidence about ITS OWN surface, and the collator checks which.

    The framing control passing on a cell says nothing about whether the
    roundtrip comparison could reject a corrupted byte there. Here the control
    record is FILED under the transfer surface -- so the surface filter alone
    lets it through -- and only the nodeid gives it away.
    """
    framing_control = positive_control_for("exec-framing")
    records = [r for r in _mixed_records() if r["kind"] != CONTROL]
    records += [
        {
            **_control(element),
            "nodeid": f"{framing_control}[{_bed_label(element)}]",
        }
        for element in _ZEPHYR37_OBSERVED
    ]
    result = collate(committed, records)
    assert _unchanged(committed, result, ("transfer-roundtrip", "zephyr-3.7"))
    assert any("is not this surface's control" in why for why in result.refused), result.refused


def test_a_control_must_have_passed_on_that_very_cell_not_merely_that_element(committed):
    """★ THE PAIRING IS PER CELL. "Somewhere on this element" is not evidence either.

    ``test1`` has eight cells, one per ``(term, transfer)`` pair, and they run
    different transports behind different backends -- otto's ``nc`` gap on
    BusyBox is exactly a per-CELL defect. So a control that proved the
    observable can move over ``ssh:scp`` says nothing about ``ssh:nc``, and a
    collator pairing per element would cite the first as evidence for the
    second.

    The hostile condition is INJECTED: the contract passes on BOTH cells and
    the control only on one, so a per-element pairing writes ``measured-ok``
    here and a per-cell pairing refuses. Its companion below requires the
    fully-controlled version to be ACCEPTED, without which this row would be
    satisfied by a collator that refuses everything.
    """
    records = []
    for transfer in ("scp", "nc"):
        label = _bed_label("test1", "ssh", transfer)
        records.append(_observation("test1", label=label))
    records.append(_control("test1", label=_bed_label("test1", "ssh", "scp")))

    result = collate(committed, records)
    assert _unchanged(committed, result, ("transfer-roundtrip", "gnu"))
    assert any("ssh:nc" in why for why in result.refused), result.refused

    records.append(_control("test1", label=_bed_label("test1", "ssh", "nc")))
    accepted = collate(committed, records)
    assert accepted.refused == []
    assert accepted.matrix["cells"]["transfer-roundtrip"]["gnu"]["status"] == "measured-ok"


def test_control_records_alone_cannot_move_a_verdict(committed):
    """A control's outcome is about the INSTRUMENT, never about the host.

    A run that somehow produced only controls for a cell has measured nothing
    about that cell, and the collator says so rather than reading a green
    instrument as a green host.
    """
    controls = [_control(element) for element in _ZEPHYR37_OBSERVED]
    result = collate(committed, controls)
    assert _unchanged(committed, result, ("transfer-roundtrip", "zephyr-3.7"))
    assert any("only positive-control records" in why for why in result.refused), result.refused


def test_a_cell_with_no_declared_observable_is_refused(committed):
    """A surface whose contract declares no observable can never be ``measured-ok``.

    The ruling of 2026-08-24: deriving the observable from the surface id would
    make the field a restatement of the cell's own key, which is worse than
    absent -- §5 asks for it precisely because a surface's observable differs by
    environment. So a record carrying ``observable: null`` (the emitter's honest
    answer for an undeclared contract) refuses the whole cell rather than
    letting it publish a verdict that cannot say what was watched.
    """
    records = [
        {**record, "observable": None} if record["kind"] == "observation" else record
        for record in _mixed_records()
    ]
    result = collate(committed, records)
    assert _unchanged(committed, result, ("transfer-roundtrip", "zephyr-3.7"))
    assert any("no observable was declared" in why for why in result.refused), result.refused


def test_two_cells_of_one_element_watching_different_things_both_reach_the_verdict(committed):
    """An element has SEVERAL cells, and they can watch genuinely different things.

    ``test1`` alone has eight, one per ``(term, transfer)`` pair, and
    ``put(mode=...)`` is read back with ``stat -c %a`` where the backend carries
    a permission model and is a pre-flight REFUSAL where it does not. Taking
    whichever record came first would publish one cell's observable as the whole
    profile's, so both are carried and attributed.
    """
    records = []
    for element, transfer, observable in (
        ("test1", "scp", "the landed mode"),
        ("test1", "sftp", "the landed mode"),
        ("test2", "nc", "the refusal"),
    ):
        label = _bed_label(element, "ssh", transfer)
        records += [
            _observation(element, surface="transfer-mode", label=label, observable=observable),
            _control(element, surface="transfer-mode", label=label),
        ]
    cell = collate(committed, records).matrix["cells"]["transfer-mode"]["gnu"]
    assert cell["status"] == "measured-ok"
    assert cell["observed_on"] == ["test1", "test2"]
    assert "the landed mode (on test1)" in cell["observable"], cell["observable"]
    assert "the refusal (on test2)" in cell["observable"], cell["observable"]


_SIGNAL = "exec-signal-exit"


def _signal_label(element: str, term: str, entry: str) -> str:
    """A cell of the signal contract, spelled the way the bed draws it."""
    return _bed_label(element, term, "scp")[:-1] + f":{entry}]"


def _signal_records(element: str = "test1") -> "list[dict]":
    """What the lab left for ``gnu`` x ``exec-signal-exit`` on one element.

    MEASURED 2026-11-14: the contract's domain depends on the ENTRY and the
    route -- ``run`` is in it on every POSIX cell, ``exec`` only where it takes
    a process route -- so ``test1`` honestly has observations on its ssh cells
    and its telnet ``run`` cell, and a domain exclusion on its telnet ``exec``
    cell.
    """
    records = []
    for term, entry in (("ssh", "run"), ("ssh", "exec"), ("telnet", "run")):
        label = _signal_label(element, term, entry)
        records += [
            _observation(element, surface=_SIGNAL, label=label),
            _control(element, surface=_SIGNAL, label=label),
        ]
    return [
        *records,
        _exclusion(element, surface=_SIGNAL, label=_signal_label(element, "telnet", "exec")),
    ]


def test_an_element_in_the_domain_on_some_cells_only_is_observed(committed):
    """Different cells of one element disagreeing about the domain is no contradiction.

    The contradiction is ONE drawn cell carrying both kinds; an entry-dependent
    domain makes an element's cells differ honestly. The element is observed --
    it has observations -- and is not filed as not-observable, because the
    schema forbids naming one element both ways and the entry-level note
    already says where ``exec`` is not checked.
    """
    result = collate(committed, _signal_records())
    assert result.refused == [], result.refused
    cell = result.matrix["cells"][_SIGNAL]["gnu"]
    assert cell["status"] == "measured-ok"
    assert cell["observed_on"] == ["test1"]
    assert cell["not_observable"] == []
    assert element_accounting_errors(result.matrix) == []


def test_one_drawn_cell_with_an_observation_and_an_exclusion_is_still_refused(committed):
    """The check the per-cell key keeps: the SAME cell evaluated and not evaluated."""
    label = _signal_label("test1", "telnet", "exec")
    records = [
        *_signal_records(),
        _observation("test1", surface=_SIGNAL, label=label),
        _control("test1", surface=_SIGNAL, label=label),
    ]
    result = collate(committed, records)
    assert not result.ok
    assert any("carry BOTH" in why and label in why for why in result.refused), result.refused
    assert _unchanged(committed, result, (_SIGNAL, "gnu"))


def test_an_element_whose_every_record_is_an_exclusion_is_not_observable(committed):
    """Not-observable is still what an element with no observation at all is."""
    records = [
        *_signal_records("test1"),
        _exclusion("test2", surface=_SIGNAL, label=_signal_label("test2", "telnet", "exec")),
    ]
    cell = collate(committed, records).matrix["cells"][_SIGNAL]["gnu"]
    assert cell["observed_on"] == ["test1"]
    assert [entry["element"] for entry in cell["not_observable"]] == ["test2"]


def test_one_observable_seen_everywhere_carries_no_pointless_attribution(committed):
    """An attribution that names every observed element adds nothing, so it is dropped.

    MEASURED on the first real bed collation, which is the only reason this
    rule exists: ``gnu`` x transfer-mode watches four observables, one per
    transfer backend, and each was seen on all four elements -- so attributing
    every one of them produced a 900-character field listing 32 cell labels
    that said nothing the observables did not already say. The
    ``(on ...)`` clause is for the case a reader CANNOT reconstruct.
    """
    records = []
    for element in ("test1", "test2"):
        for transfer in ("scp", "nc"):
            label = _bed_label(element, "ssh", transfer)
            observable = f"the mode read back over `{transfer}`"
            records += [
                _observation(element, surface="transfer-mode", label=label, observable=observable),
                _control(element, surface="transfer-mode", label=label),
            ]
    cell = collate(committed, records).matrix["cells"]["transfer-mode"]["gnu"]
    assert "the mode read back over `scp`" in cell["observable"]
    assert "the mode read back over `nc`" in cell["observable"]
    assert "(on " not in cell["observable"], (
        f"both observables were seen on every observed element, so neither needs an "
        f"attribution: {cell['observable']!r}"
    )


def test_one_failing_cell_makes_the_whole_element_broken(committed):
    """otto's ``nc-transfer`` gap, in the artifact's own terms.

    ``bb1161`` transfers fine over ``shell`` and fails over ``nc``. An element
    is ``ok`` only if EVERY evidential record for it passed, so this cell is
    ``measured-broken`` -- a collator that took the passing half would publish
    ``measured-ok`` for a profile whose transfer is measurably broken.

    THE SCENARIO IS SYNTHETIC AND STAYS; only its provenance is dated. The
    records are built here, not read, and the collator rule they prove -- one
    failing route makes the element broken -- is timeless. The LIVE gap this
    scenario was measured from closed 2026-08-25 (the universal ``nc -l -p
    PORT`` listener spelling) and the 2026-08-26 re-measure flipped the cell to
    ``measured-ok``, so the artifact no longer shows the split. That is a fact
    about the bed, not about the rule.
    """
    records = []
    for transfer, outcome in (("shell", PASSED), ("nc", XFAILED)):
        label = _bed_label("bb1161", "telnet", transfer)
        records += [
            _observation("bb1161", label=label, outcome=outcome),
            _control("bb1161", label=label, outcome=outcome),
        ]
    cell = collate(committed, records).matrix["cells"]["transfer-roundtrip"]["busybox-1.16.1"]
    assert cell["status"] == "measured-broken"
    assert cell["observed_on"] == ["bb1161"]
    assert "telnet:nc" in cell["failure_summary"], cell["failure_summary"]
    assert "positive_control" not in cell, (
        "the control xfailed on the nc cell too, so this cell may not cite one"
    )


def test_the_collate_step_really_does_cut_at_the_cap_the_page_names(committed):
    """The other half of the page's cut marker, and it was unguarded.

    `scripts/render_support_matrix.py` prints "cut short by the collate step at N
    characters" from a LENGTH COMPARISON against `FAILURE_SUMMARY_LIMIT`. That
    sentence is only true if the collate step is what did the cutting -- a collator
    that stopped truncating would publish a longer summary and the page would announce
    a cut that never happened, with no guard the wiser: today's real summaries are
    780 characters, comfortably under the cap, so nothing inherits the condition.

    So it is INJECTED: a record whose reason is far longer than the cap, and the cell
    the collator writes must be exactly the cap, not the whole text.
    """
    label = _bed_label("bb1161", "telnet", "nc")
    long_reason = "call: expected failure -- " + "a very long reason. " * (
        FAILURE_SUMMARY_LIMIT // 10
    )
    records = [
        _observation("bb1161", label=label, outcome=XFAILED, failure_summary=long_reason),
        _control("bb1161", label=label, outcome=XFAILED),
    ]
    cell = collate(committed, records).matrix["cells"]["transfer-roundtrip"]["busybox-1.16.1"]
    assert cell["status"] == "measured-broken"
    assert len(cell["failure_summary"]) == FAILURE_SUMMARY_LIMIT, (
        f"the collate step wrote {len(cell['failure_summary'])} characters while the "
        f"page tells a reader it cuts at {FAILURE_SUMMARY_LIMIT}"
    )
    assert "cut short by the collate step" in _evidence_block(
        _page(collate(committed, records).matrix), "transfer-roundtrip", "busybox-1.16.1"
    )


def test_the_broken_busybox_cell_says_which_transport_broke_and_which_did_not(committed):
    """★ THE RULING OF 2026-08-24, and the row it was measured on.

    In the ruling's own scenario ``busybox-1.16.1`` x transfer-roundtrip is
    honestly ``measured-broken``, and a reader scanning that alone concludes
    otto cannot move files to a BusyBox 1.16.1 device. It can: over ``shell``
    the roundtrip passes, and only ``nc`` fails, against the gap otto
    registered on 2026-08-13. Before this field the split lived in the cell
    only as prose -- a pipe-joined ``observable`` and an English
    ``failure_summary`` -- and a renderer that recovers structure by parsing
    English is one that will silently stop.

    THE SCENARIO IS SYNTHETIC AND STAYS; the live claim is dated. These records
    are built here, and the rule -- a structured per-transport breakdown, not
    English to be parsed back -- is what a mixed cell will be read by whenever
    the next one appears. The gap this was measured from closed 2026-08-25 and
    the 2026-08-26 re-measure flipped the cell to ``measured-ok``, so the
    artifact holds no mixed cell today.

    Asserted as the PAIR, not as "an entry exists": the claim is that the two
    transports carry DIFFERENT outcomes, which is what a collator inferring an
    outcome from the cell's own verdict cannot produce.
    """
    records = []
    for transfer, outcome in (("shell", PASSED), ("nc", XFAILED)):
        label = _bed_label("bb1161", "telnet", transfer)
        records += [
            _observation("bb1161", label=label, outcome=outcome),
            _control("bb1161", label=label, outcome=outcome),
        ]
    matrix = collate(committed, records).matrix
    cell = matrix["cells"]["transfer-roundtrip"]["busybox-1.16.1"]
    assert cell["status"] == "measured-broken"
    assert {entry["transfer"]: entry["outcome"] for entry in cell["observed_cells"]} == {
        "shell": PASSED,
        "nc": XFAILED,
    }, cell["observed_cells"]
    # LITERAL LABELS, not `_bed_label(...)` again. Comparing the output against
    # the same helper that built the input is a guard that cannot fail: it
    # would agree with itself even while both spelled a cell the bed never
    # draws -- which is precisely what that helper used to do for every BusyBox
    # guest. `cell_outcome_errors` resolves them against the real bed space.
    assert [entry["cell_label"] for entry in cell["observed_cells"]] == [
        "bed-busybox[bb1161:telnet:nc]",
        "bed-busybox[bb1161:telnet:shell]",
    ]
    assert _at(cell_outcome_errors(matrix), TRANSFER_X_BUSYBOX1161) == []


def test_the_breakdown_names_only_the_cells_a_run_actually_drew(committed):
    """★ READ, NEVER RECONSTRUCTED. The mutation this is written against.

    ``bb1161`` has exactly two bed cells. A collator that built the breakdown
    from the bed SPACE -- element in ``observed_on``, therefore every label
    that element draws -- would satisfy the schema, the accounting and the
    per-cell cross-references, while publishing a result for a transport no
    run touched. That is task 4's constructed-``positive_control`` finding in
    a new field, and the only thing that separates the two collators is a run
    that drew ONE of the two cells.
    """
    label = "bed-busybox[bb1161:telnet:shell]"
    records = [_observation("bb1161", label=label), _control("bb1161", label=label)]
    cell = collate(committed, records).matrix["cells"]["transfer-roundtrip"]["busybox-1.16.1"]
    assert cell["status"] == "measured-ok"
    assert [entry["cell_label"] for entry in cell["observed_cells"]] == [label], (
        "the nc cell was never drawn, so nothing may be published about it -- "
        "not a pass, and not a placeholder"
    )


def test_the_breakdown_carries_each_cells_own_axes_and_not_the_first_cells(committed):
    """``test1`` alone draws eight cells over four transfer backends.

    A breakdown that collapsed them -- or that took the first cell's transport
    for the element -- would restore exactly the uniform reading the field
    exists to retire, this time inside one device rather than across a
    profile.
    """
    records = []
    for transfer in ("scp", "sftp", "nc"):
        label = _bed_label("test1", "ssh", transfer)
        records += [
            _observation("test1", surface="transfer-mode", label=label),
            _control("test1", surface="transfer-mode", label=label),
        ]
    cell = collate(committed, records).matrix["cells"]["transfer-mode"]["gnu"]
    assert [entry["transfer"] for entry in cell["observed_cells"]] == ["nc", "scp", "sftp"]
    assert {entry["term"] for entry in cell["observed_cells"]} == {"ssh"}
    assert {entry["element"] for entry in cell["observed_cells"]} == {"test1"}


def test_a_not_observable_cell_states_an_empty_breakdown_rather_than_omitting_it(committed):
    """An absent key and an empty list are different statements.

    The whole-profile exclusion below has no observations at all, so the honest
    breakdown is empty -- and the schema requires the key so that saying "no
    cell produced a result here" is not spelled the same way as silence.
    """
    records = [_exclusion(element, surface="timeout") for element in ("zephyr37_fat",)]
    cell = collate(committed, records).matrix["cells"]["timeout"]["zephyr-3.7"]
    assert cell["status"] == "not-observable"
    assert cell["observed_cells"] == []


def test_a_whole_profile_outside_a_contracts_domain_becomes_not_observable(committed):
    """All three Zephyr profiles are outside the TIMEOUT contract's domain.

    ``observed_on`` is empty and ``not_observable`` names every element with
    what was probed -- the one state the schema permits an empty ``observed_on``
    for, and the state §5 refuses to let collapse into ``untested``.
    """
    records = [
        _exclusion(element, surface="timeout")
        for element in ("zephyr37_fat", "zephyr37_lfs", "zephyr37_nofs", "zephyr37_llext")
    ]
    cell = collate(committed, records).matrix["cells"]["timeout"]["zephyr-3.7"]
    assert cell["status"] == "not-observable"
    assert cell["observed_on"] == []
    assert len(cell["not_observable"]) == 4
    assert cell["probed"]
    assert cell["probe_result"]


def test_a_skipped_observation_is_not_evidence(committed):
    """A skip inside a drawn cell reports success for a contract nobody ran.

    That is this suite's own rule, and the collator carries it: a non-evidential
    outcome is discarded with a reason, and a cell left with no evidence is left
    alone rather than downgraded.
    """
    records = [
        {**record, "outcome": SKIPPED, "evidential": False}
        if record["kind"] == "observation"
        else record
        for record in _mixed_records()
    ]
    result = collate(committed, records)
    assert result.matrix["cells"]["transfer-roundtrip"]["zephyr-3.7"]["status"] == "not-observable"
    assert any("statement about the RUN" in bucket.reason for bucket in result.discarded)


def test_a_collated_artifact_passes_every_offline_guard(validator, committed):
    """The end-to-end claim: what collation writes survives the guards, together.

    Not a restatement of the per-field tests above. Those inject one defect at a
    time into a HAND-WRITTEN cell; this asserts that a cell the collator really
    produced satisfies the schema, the element accounting AND the positive-control
    resolution at once -- including the resolution against a real collection,
    which is what a plausible-looking nodeid fails.
    """
    matrix = collate(committed, _mixed_records()).matrix
    assert _messages(validator, matrix) == []
    assert element_accounting_errors(matrix) == []
    assert cell_outcome_errors(matrix) == []
    assert positive_control_errors(matrix, set(collect_conformance_nodeids(bed=True))) == []


# --------------------------------------------------------------------------
# ...and collation is the ONLY writer of a verdict
# --------------------------------------------------------------------------


def test_the_collator_never_commits():
    """CI never commits the matrix, and neither does this script: a person does.

    Spec §5 puts a human in front of every verdict. The strongest form of that
    is a script with no way to commit at all, so this refuses the whole
    vocabulary rather than one spelling -- ``git``, ``subprocess`` and
    ``os.system`` are each absent, and adding any of them fails here rather than
    in review.
    """
    source = COLLATOR_PATH.read_text(encoding="utf-8")
    body = "\n".join(
        line for line in source.splitlines() if not line.lstrip().startswith(("#", '"', "*"))
    )
    for forbidden in ("subprocess", "os.system", "os.exec", '"git"', "'git'"):
        assert forbidden not in body, (
            f"{COLLATOR_PATH.name} reaches for {forbidden!r}; the collate step writes a "
            f"file and stops -- Chris commits every update and CI never commits"
        )


def test_the_collate_step_writes_nothing_without_being_asked(tmp_path, committed):
    """The default is a REPORT. A run meant only to look cannot move a verdict."""
    matrix = tmp_path / "support_matrix.json"
    matrix.write_text(json.dumps(committed, indent=2) + "\n", encoding="utf-8")
    records = tmp_path / "records"
    records.mkdir()
    for index, record in enumerate(_mixed_records()):
        (records / f"{index}.json").write_text(json.dumps(record), encoding="utf-8")

    before = matrix.read_text(encoding="utf-8")
    assert collate_main(["--records", str(records), "--matrix", str(matrix)]) == 0
    assert matrix.read_text(encoding="utf-8") == before, "a report-only run WROTE"

    assert collate_main(["--records", str(records), "--matrix", str(matrix), "--write"]) == 0
    written = json.loads(matrix.read_text(encoding="utf-8"))
    assert written["cells"]["transfer-roundtrip"]["zephyr-3.7"]["status"] == "measured-ok"


def test_the_collate_step_refuses_to_write_over_a_self_contradicting_artifact(tmp_path, committed):
    """★ THE WIRING GUARD for the per-CELL check `main` runs before writing.

    It is a cross-reference the schema cannot make, so if `main` stopped
    calling it the collator would happily write a file whose own per-transport
    evidence contradicts the elements beside it, and a reader would meet the
    contradiction before any guard did.

    THE HOSTILE CONDITION IS INJECTED, not inherited, and it is injected
    NARROWLY. Today's collator cannot produce a contradiction, so one is
    hand-written into a cell the collation does not touch (there are no
    `timeout` records here, and rule 2 leaves an undrawn cell byte-identical).
    The first draft of this poison also put a Zephyr element in the `gnu`
    column, which `element_accounting_errors` catches -- so the guard would
    have stayed GREEN with the per-cell check removed from `main`, passing on
    evidence it is not about. This poison violates ONLY the per-cell check:
    real gnu element, real control on a real cell of it, and a breakdown
    naming a DIFFERENT device.

    The run must exit 2 and write NOTHING -- not the good cells either,
    because a partial write would put half a refused artifact on disk.
    """
    poisoned = copy.deepcopy(committed)
    poisoned["cells"]["timeout"]["gnu"] = {
        "status": "measured-ok",
        "nodeid": next(s.contract for s in SURFACES if s.id == "timeout"),
        "venue": "bed",
        "as_of": "2026-08-25",
        "observable": "how long a command that outlives its budget takes to come back",
        "positive_control": f"{positive_control_for('timeout')}[bed-unix[test1:ssh:scp:run]]",
        "observed_on": ["test1"],
        "observed_cells": [
            {
                "cell_label": "bed-unix[test2:ssh:scp:run]",
                "entry": "run",
                "element": "test2",
                "term": "ssh",
                "transfer": "scp",
                "outcome": "passed",
            }
        ],
        "not_observable": [],
    }
    matrix = tmp_path / "support_matrix.json"
    matrix.write_text(json.dumps(poisoned, indent=2) + "\n", encoding="utf-8")
    records = tmp_path / "records"
    records.mkdir()
    for index, record in enumerate(_mixed_records()):
        (records / f"{index}.json").write_text(json.dumps(record), encoding="utf-8")

    before = matrix.read_text(encoding="utf-8")
    assert collate_main(["--records", str(records), "--matrix", str(matrix), "--write"]) == 2
    assert matrix.read_text(encoding="utf-8") == before, "a REFUSED collation wrote anyway"


def test_the_collate_step_refuses_an_artifact_that_double_counts_a_device(tmp_path, committed):
    """★ THE WIRING GUARD for the per-ELEMENT check `main` runs before writing.

    MEASURED as M19 during task 4b and reported GREEN: dropping
    `element_accounting_errors` from `scripts/collate_support_matrix.py`'s `main` left
    the whole suite passing. The function was exercised directly by several guards and
    ran in production, and NOTHING asserted that `main` still called it -- a guard that
    cannot fail, in its purest form. This is that measurement closed.

    THE HOSTILE CONDITION IS INJECTED, and it is injected so that it violates ONLY the
    per-element check -- the sibling guard above records what happens when a poison is
    caught by the wrong checker, and this one is narrowed the same way:

    * `observed_on` and `observed_cells` name the SAME real gnu device on a real drawn
      cell, so `cell_outcome_errors` is satisfied;
    * `positive_control` is this surface's real control parametrized on a real cell of
      that same device, so `positive_control_errors` is satisfied;
    * the device is ALSO filed under `not_observable`, which only
      `element_accounting_errors` can see -- it is a cross-reference between a cell and
      the `profiles` entry it sits under, and no schema can follow that pointer.

    Why double-counting is the right poison rather than a foreign element: it is the one
    that makes a RENDERED SENTENCE false. `docs/architecture/support-matrix.md` derives
    "measured on 2 of 4 devices, 2 could not be measured" from exactly these two lists,
    and a device in both is counted twice -- the page would then account for more
    devices than the profile has.

    `timeout` x `gnu` again, for the sibling's reason: `_mixed_records()` holds no
    timeout record, and rule 2 leaves an undrawn cell byte-identical, so the poison
    survives collation to be met by the check.
    """
    poisoned = copy.deepcopy(committed)
    poisoned["cells"]["timeout"]["gnu"] = {
        "status": "measured-ok",
        "nodeid": next(s.contract for s in SURFACES if s.id == "timeout"),
        "venue": "bed",
        "as_of": "2026-08-25",
        "observable": "how long a command that outlives its budget takes to come back",
        "positive_control": f"{positive_control_for('timeout')}[bed-unix[test1:ssh:scp:run]]",
        "observed_on": ["test1"],
        "observed_cells": [
            {
                "cell_label": "bed-unix[test1:ssh:scp:run]",
                "entry": "run",
                "element": "test1",
                "term": "ssh",
                "transfer": "scp",
                "outcome": "passed",
            }
        ],
        "not_observable": [
            {
                "element": "test1",
                "probed": "tests/conformance/test_timeout_contract.py::applicable_cell"
                "(bed-unix[test1:ssh:scp:run])",
                "probe_result": "False -- invented, and contradicting observed_on above",
            }
        ],
    }
    matrix = tmp_path / "support_matrix.json"
    matrix.write_text(json.dumps(poisoned, indent=2) + "\n", encoding="utf-8")
    records = tmp_path / "records"
    records.mkdir()
    for index, record in enumerate(_mixed_records()):
        (records / f"{index}.json").write_text(json.dumps(record), encoding="utf-8")

    # The poison is invisible to the other two checkers -- so if `main` stops calling
    # this one, nothing else catches it and the refusal below never happens.
    assert cell_outcome_errors(poisoned) == []
    assert positive_control_errors(poisoned) == []
    assert element_accounting_errors(poisoned) != []

    before = matrix.read_text(encoding="utf-8")
    assert collate_main(["--records", str(records), "--matrix", str(matrix), "--write"]) == 2
    assert matrix.read_text(encoding="utf-8") == before, "a REFUSED collation wrote anyway"


def test_the_collate_step_refuses_an_artifact_whose_route_cites_the_wrong_cell(tmp_path, committed):
    """★ THE WIRING GUARD for the POSITIVE-CONTROL check `main` runs before writing.

    MEASURED GREEN and closed here. Task 4b found ``element_accounting_errors``
    unwired in ``main`` with nothing to notice (M19) and task 5 closed it; task
    4b's own ``cell_outcome_errors`` got a wiring guard when it was added. THE
    THIRD CHECKER NEVER DID. Dropping ``positive_control_errors`` from
    ``main`` left all 189 guards passing -- it is task 4's line, it has run in
    production since, and nothing asserted that ``main`` still called it. The
    per-route check added on 2026-08-25 rides the same call, so its production
    wiring was unguarded from the moment it existed.

    THE POISON VIOLATES ONLY THIS CHECKER, narrowed the way both siblings
    record: a real gnu device, a real drawn cell of it in ``observed_cells``,
    no double-counting -- and the ROUTE cites this surface's real control
    parametrized on ANOTHER CELL OF THAT SAME DEVICE. ``test1`` draws eight,
    so the citation is well formed, really collected, and about a different
    transport than the route it backs. That is invisible to the other two.
    """
    control = positive_control_for("timeout")
    poisoned = copy.deepcopy(committed)
    poisoned["cells"]["timeout"]["gnu"] = {
        "status": "measured-ok",
        "nodeid": next(s.contract for s in SURFACES if s.id == "timeout"),
        "venue": "bed",
        "as_of": "2026-08-25",
        "observable": "how long a command that outlives its budget takes to come back",
        "positive_control": f"{control}[bed-unix[test1:ssh:scp:run]]",
        "observed_on": ["test1"],
        "observed_cells": [
            {
                "cell_label": "bed-unix[test1:ssh:scp:run]",
                "entry": "run",
                "element": "test1",
                "term": "ssh",
                "transfer": "scp",
                "outcome": "passed",
                # THE ONE THING WRONG: the `exec` entry's control, cited under `run`.
                "positive_control": f"{control}[bed-unix[test1:ssh:scp:exec]]",
            }
        ],
        "not_observable": [],
    }
    matrix = tmp_path / "support_matrix.json"
    matrix.write_text(json.dumps(poisoned, indent=2) + "\n", encoding="utf-8")
    records = tmp_path / "records"
    records.mkdir()
    for index, record in enumerate(_mixed_records()):
        (records / f"{index}.json").write_text(json.dumps(record), encoding="utf-8")

    # Invisible to the other two, so only the check this guard names can refuse it.
    assert cell_outcome_errors(poisoned) == []
    assert element_accounting_errors(poisoned) == []
    assert positive_control_errors(poisoned) != []

    before = matrix.read_text(encoding="utf-8")
    assert collate_main(["--records", str(records), "--matrix", str(matrix), "--write"]) == 2
    assert matrix.read_text(encoding="utf-8") == before, "a REFUSED collation wrote anyway"


def test_the_same_records_over_a_clean_artifact_do_write(tmp_path, committed):
    """The control for the refusal above: the records themselves are fine.

    Without it, a `main` that exited 2 on every run would satisfy the guard it
    controls, and the refusal would be proving nothing about the contradiction
    it names.
    """
    matrix = tmp_path / "support_matrix.json"
    matrix.write_text(json.dumps(committed, indent=2) + "\n", encoding="utf-8")
    records = tmp_path / "records"
    records.mkdir()
    for index, record in enumerate(_mixed_records()):
        (records / f"{index}.json").write_text(json.dumps(record), encoding="utf-8")
    assert collate_main(["--records", str(records), "--matrix", str(matrix), "--write"]) == 0


def test_no_ci_workflow_runs_the_collate_step():
    """The collate step hangs off `make conformance-bed`, which no workflow invokes.

    CI has no lab, so every record it could produce is hermetic and discarded --
    running the step there would print a 48-record discard and change nothing,
    while implying to a reader that CI collates. Checked over every workflow
    rather than the one nightly job, so a future workflow cannot pick it up
    quietly.
    """
    workflows = sorted((CHECKOUT_ROOT / ".github" / "workflows").glob("*.yml"))
    assert workflows, "no workflows found, so this guard would pass vacuously"
    for path in workflows:
        # COMMENTS ARE STRIPPED, and that is not a loophole: nightly.yml
        # explains at length why the bed lane is not and cannot be run in CI,
        # naming `make conformance-bed` to do it. A guard that could not tell a
        # prose mention from an invocation would force that explanation out of
        # the file it belongs in.
        commands = [
            line
            for line in path.read_text(encoding="utf-8").splitlines()
            if not line.lstrip().startswith("#")
        ]
        if path.name == "bed.yml":
            # The one workflow that runs a bed lane, and only the parts that collate nothing
            # (`conformance-bed-unix` and `conformance-bed-guests`, each judged on its own,
            # read-only): `tests/unit/test_ci_bed_workflow.py` pins that this file runs exactly
            # the lanes it names, and that no other workflow names one.
            commands = [
                line.replace("conformance-bed-unix", "").replace("conformance-bed-guests", "")
                for line in commands
            ]
        for forbidden in (
            "collate_support_matrix",
            "support-matrix",
            "conformance-bed",
            "release-matrix",
        ):
            offending = [line.strip() for line in commands if forbidden in line]
            assert offending == [], f"{path.name} runs the collate step: {offending}"


def test_the_downgrade_gate_reads_the_artifact_and_never_writes_it(tmp_path):
    """What stops the gate's allow-listing above from being a hole.

    It is exempted from the `measured-*` literal scan because classifying a
    transition means naming the states -- so the exemption has to be paid for
    behaviourally. Both halves are checked: the source reaches for no way to
    write, and a real run over the committed artifact leaves it byte-identical.
    A gate that could write would be a second minter with an exemption already
    granted, which is the worst of both.
    """
    source = DOWNGRADE_GATE_PATH.read_text(encoding="utf-8")
    body = "\n".join(
        line for line in source.splitlines() if not line.lstrip().startswith(("#", '"', "*"))
    )
    for forbidden in ("write_text", "write_bytes", "json.dump", "open(", "shutil"):
        assert forbidden not in body, (
            f"{DOWNGRADE_GATE_PATH.name} reaches for {forbidden!r}; the gate classifies "
            f"and prints -- only the collate step may write a verdict"
        )

    before = MATRIX_PATH.read_bytes()
    # No split: a row a split made stays owed what its old row held until a run measures it.
    unsplit = tmp_path / "changes.json"
    unsplit.write_text('{"splits": []}', encoding="utf-8")
    same = ["--baseline", str(MATRIX_PATH), "--candidate", str(MATRIX_PATH)]
    assert gate_main([*same, "--changes", str(unsplit)]) == 0
    assert MATRIX_PATH.read_bytes() == before, "running the gate rewrote the committed matrix"


def test_the_release_refreshes_the_matrix_before_it_builds_the_docs():
    """Ordering is load-bearing, not taste.

    `SPHINX_SRCS` lists `schemas/support_matrix.json`, so `make docs` renders the
    support-matrix page FROM that file. A release that re-measured AFTER building
    its docs would publish a page disagreeing with the artifact it commits in the
    same release, and nothing else would notice: both halves would be internally
    consistent and the page would simply be one release stale.
    """
    body = (
        (CHECKOUT_ROOT / "Makefile")
        .read_text(encoding="utf-8")
        .split("\nrelease:", 1)[1]
        .split("\n\n", 1)[0]
    )
    stages = re.findall(r"\$\(MAKE\) ([a-z-]+)", body)
    assert "release-matrix" in stages, (
        f"the release no longer refreshes the support matrix; stages: {stages}"
    )
    # The LAST docs build: an early one runs before the test stages to fail fast,
    # and only the final one is the release's published site.
    last_docs = len(stages) - 1 - stages[::-1].index("docs")
    assert stages.index("release-matrix") < last_docs, (
        f"the release must refresh the matrix BEFORE building the docs that render it; "
        f"stages: {stages}"
    )


def test_only_the_collator_ever_writes_a_measured_verdict():
    """No second writer of ``measured-*``, anywhere the artifact can be reached.

    Half of "collation is the only writer", and the half that IS checkable
    offline: ``tests/_fixtures/support_matrix.py``'s ``rewrite_matrix_axes``
    adds and removes CELLS as the tree changes and copies existing verdicts
    across, but it cannot mint one -- its only literal is ``untested``. A second
    minter added anywhere under ``src/``, ``scripts/`` or ``tests/_fixtures/``
    reddens here.

    ★ WHAT THIS DOES NOT CATCH, and the file's banner says it louder: a
    hand-edit of the JSON itself. This is a guard on the CODE.

    ★ THE RENDERER IS ALLOW-LISTED BY NAME, like the gap registry beside it, because
    the scan is by LITERAL and a page that renders four states has to name all four.
    Allow-listing by name rather than narrowing the scan keeps the collision visible;
    what stops the exemption from being a hole is the guard directly below, which
    proves behaviourally that rendering leaves the artifact byte-identical.

    ★ THE DOWNGRADE GATE IS ALLOW-LISTED FOR THE SAME REASON. It decides which
    transitions the release may auto-commit, so it must name the states it
    classifies. Its exemption is backed the same way, by the guard below it:
    the gate reads two files and prints, and running it leaves the artifact
    byte-identical.

    ★ THE KMODCOV MATRIX'S OWN FILES ARE ALLOW-LISTED FOR THE SAME REASON, and
    THIS ONE for a fourth: it is a SIBLING artifact with its own collator
    (spec 2026-09-18, kmodcov compatibility matrix, §3), not a second writer of
    THIS matrix -- it shares this vocabulary, not this document. Allow-listed
    by name rather than excluded by scope, same as the gap registry, and
    backed the same way: ``tests/unit/test_kmodcov_matrix.py``'s
    verdict-preservation guard proves its ``build_matrix`` never mints a
    ``measured-*`` verdict of its own either.
    """
    roots = (
        CHECKOUT_ROOT / "src",
        CHECKOUT_ROOT / "scripts",
        CHECKOUT_ROOT / "tests" / "_fixtures",
    )
    exempt = (
        COLLATOR_PATH,
        GAP_REGISTRY_PATH,
        RENDERER_PATH,
        DOWNGRADE_GATE_PATH,
        KMODCOV_FIXTURE_PATH,
        KMODCOV_COLLATOR_PATH,
        KMODCOV_RENDERER_PATH,
    )
    offenders = [
        path.relative_to(CHECKOUT_ROOT).as_posix()
        for root in roots
        for path in root.rglob("*.py")
        if path not in exempt
        and any(literal in path.read_text(encoding="utf-8") for literal in _VERDICT_LITERALS)
    ]
    assert offenders == [], (
        f"{offenders} construct a `measured-*` verdict; only "
        f"{COLLATOR_PATH.relative_to(CHECKOUT_ROOT)} may"
    )


def test_the_gap_registry_uses_the_same_two_status_words_for_a_different_artifact():
    """★ A COLLISION WORTH KNOWING ABOUT, pinned rather than worked around.

    ``otto.host.userland`` already spells ``measured-broken`` and ``untested``
    -- they are the GAP REGISTRY's two statuses, rendered into
    ``docs/architecture/subsystems/busybox-support.md``. That is a different
    artifact with a different schema, and it is the reason the guard above
    allow-lists one file rather than narrowing its scope: an allow-list keeps
    the collision visible, and a narrowed scope would hide it.

    The two vocabularies AGREE in spirit -- "ran it, watched it fail, recorded
    what it said" is what a ``measured-broken`` matrix cell means too, and
    "untested, NOT unsupported" is the stance both take. What they do NOT share
    is the other two states: the matrix has ``measured-ok`` and
    ``not-observable`` and the registry has neither. A reader meeting both pages
    must be told which is which, which is why the rendered matrix page owes a
    division-of-labour note.
    """
    from otto.host import userland

    assert userland.MEASURED_BROKEN == "measured-broken"
    assert userland.UNTESTED == "untested"
    assert not hasattr(userland, "MEASURED_OK"), (
        "the gap registry has grown a third status; the matrix page's "
        "division-of-labour note needs revisiting"
    )


def _contradiction_report(
    committed: dict, reproduced: dict, contradicted: "list[tuple[str, str]]"
) -> str:
    """Say which of the TWO causes this is, and what to do about it.

    The disagreement has two readings and they call for opposite responses, so
    a message that names only one sends the reader the wrong way. The
    discriminator is the DATE: a cell whose local evidence is OLDER than the
    verdict it contradicts is superseded evidence -- someone re-measured the
    bed in another checkout and committed the result, which is the ordinary
    case and needs no defence of the matrix. A cell whose evidence is as new as
    the verdict, or newer, is the serious one: what this machine measured
    disagrees with what the repository claims, and the matrix is what must answer.

    The remedy is NOT symmetrical either, so both are spelled out at the site
    rather than left to be rediscovered. Note what is deliberately absent:
    editing the committed verdict to match old records. That is a downgrade
    fabricated from stale evidence, and `check_matrix_downgrades.py` refuses it
    anyway.
    """
    superseded, current = [], []
    for surface, profile in contradicted:
        mine, theirs = reproduced[surface][profile], committed[surface][profile]
        where = superseded if str(mine.get("as_of")) < str(theirs.get("as_of")) else current
        where.append(
            f"{surface} x {profile}: committed {theirs.get('status')} (as_of "
            f"{theirs.get('as_of')}) vs this machine's {mine.get('status')} (as_of "
            f"{mine.get('as_of')})"
        )
    lines = [
        (
            f"{len(contradicted)} committed verdict(s) are NOT what collating this "
            f"machine's records produces."
        )
    ]
    if superseded:
        lines += [
            "",
            f"  {len(superseded)} of them rest on evidence OLDER than the verdict -- the",
            "  ordinary case: the bed was re-measured in another checkout and the result",
            "  committed, while this checkout's records still describe the older code.",
            "  Refresh the evidence, do not touch the matrix:",
            "      make conformance-bed      # re-measure here; the only writer of a verdict",
            "  or retire the stale evidence -- `reports/conformance-observations/` is",
            "  git-ignored run output, `make clean` empties it, and with no records for a",
            "  cell this guard is vacuous BY DESIGN (see this test's docstring).",
            *(f"      {line}" for line in superseded[:5]),
            *([f"      ... and {len(superseded) - 5} more"] if len(superseded) > 5 else []),
        ]
    if current:
        lines += [
            "",
            f"  {len(current)} of them are contradicted by evidence AS NEW AS the verdict or",
            "  newer. This is the case this guard exists for: a verdict typed by hand passes",
            "  every other check in this file, and only the records can tell it from a",
            "  collated one. Do NOT re-measure to make it agree -- read the records first,",
            "  then either fix what regressed or correct the matrix in a reviewed commit",
            "  that says which run measured it.",
            *(f"      {line}" for line in current[:5]),
            *([f"      ... and {len(current) - 5} more"] if len(current) > 5 else []),
        ]
    return "\n".join(lines)


def _contradicted_cells(
    committed: dict, reproduced: dict, spoken_for: "set[tuple[str, str]]"
) -> "list[tuple[str, str]]":
    """The cells the records speak about whose committed form they do not reproduce.

    A reproduced cell that differs only by a LATER `as_of` confirms the verdict:
    a re-measurement moves the date and nothing else (#702).
    """

    def confirms(mine: dict, theirs: dict) -> bool:
        if mine == theirs:
            return True
        return (
            str(mine.get("as_of")) > str(theirs.get("as_of"))
            and {
                **mine,
                "as_of": theirs.get("as_of"),
            }
            == theirs
        )

    return [
        (surface, profile)
        for surface, profile in sorted(spoken_for)
        if surface in committed
        and profile in committed[surface]
        and not confirms(reproduced[surface][profile], committed[surface][profile])
    ]


def test_no_committed_verdict_contradicts_this_machine_s_records():
    """★ THE ONLY GUARD THAT CAN CATCH A FABRICATED HAND-EDIT -- and it is CONDITIONAL.

    A `measured-ok` typed by hand -- a real element, a real control nodeid on a
    real cell of that element, an invented `observable` and today's date --
    satisfies the schema, `element_accounting_errors`, `positive_control_errors`
    and every other check in this file. The only thing that can tell it from a
    collated one is the EVIDENCE, so this re-collates this machine's records and
    requires the committed cell to be exactly what they produce -- save a later
    `as_of`, which is a re-measurement confirming the verdict.

    **DECLARED VACUITY.** The records are run output under a git-ignored
    `reports/` directory, so on a fresh checkout and in CI there are none and
    this asserts nothing. Committing them is the only way to make it
    unconditional, and a few hundred JSON files regenerated by every bed lane
    do not belong in git. It is NOT written as a skip -- a skip reports success
    for a check nobody ran, which is this suite's own rule -- so it makes the
    weaker claim it can always make and this docstring says which claim that is.

    Scoped to cells the present records actually SPEAK about. The directory is
    not cleared between runs but `make clean` empties it, so a verdict can
    legitimately outlive its evidence; only a cell the records DISAGREE with is
    a failure.
    """
    matrix = json.loads(MATRIX_PATH.read_text())
    records = [record for record in read_records(observations_dir()) if record.get("venue") == BED]
    reproduced = collate(matrix, records).matrix["cells"]
    contradicted = _contradicted_cells(matrix["cells"], reproduced, _spoken_for(records))
    assert contradicted == [], _contradiction_report(matrix["cells"], reproduced, contradicted)


def _spoken_for(records):
    """The matrix cells *records* speak about: one per (surface, profile) they name.

    A record that names no profile column (an element the matrix does not
    publish) speaks about no cell: the collator discards it, so there is no
    verdict it could contradict.
    """
    return {
        (record["surface"], record["profile"])
        for record in records
        if record.get("profile") is not None
    }


def test_a_record_that_names_no_profile_speaks_for_no_cell():
    """An unpublished element's records cannot contradict a committed verdict."""
    records = [
        {"surface": "frame-output", "profile": None},
        {"surface": "frame-output", "profile": "busybox-1.16.1"},
    ]
    assert _spoken_for(records) == {("frame-output", "busybox-1.16.1")}


def test_newer_evidence_for_the_same_verdict_is_no_contradiction():
    """A bed run dated after the verdict, reproducing it field for field, confirms it.

    A lane that runs past UTC midnight dates its records the next day, so the
    collated cell differs from the committed one in `as_of` alone. Counting
    that as a contradiction turned every local `make coverage` red until a
    date-only matrix refresh was committed (#702).
    """
    verdict = {"status": "measured-ok", "observable": "exit 42 reads 42", "as_of": "2026-10-22"}
    committed = {"exec-exit-code": {"busybox-1.16.1": verdict}}
    reproduced = {"exec-exit-code": {"busybox-1.16.1": {**verdict, "as_of": "2026-10-23"}}}
    spoken_for = {("exec-exit-code", "busybox-1.16.1")}
    assert _contradicted_cells(committed, reproduced, spoken_for) == []


@pytest.mark.parametrize(
    "reproduced_cell",
    [
        pytest.param(
            {"status": "measured-broken", "observable": "exit 42 reads 42", "as_of": "2026-10-23"},
            id="newer-evidence-other-status",
        ),
        pytest.param(
            {"status": "measured-ok", "observable": "exit 42 reads 0", "as_of": "2026-10-23"},
            id="newer-evidence-other-observable",
        ),
        pytest.param(
            {"status": "measured-ok", "observable": "exit 42 reads 42", "as_of": "2026-10-21"},
            id="older-evidence-same-verdict",
        ),
    ],
)
def test_only_a_later_date_is_forgiven(reproduced_cell):
    """Negative control: any other difference still contradicts the verdict.

    The date is the only field a re-measurement may move. A different verdict
    field is the fabricated hand-edit this guard exists for, and evidence OLDER
    than the verdict cannot vouch for a date it predates.
    """
    verdict = {"status": "measured-ok", "observable": "exit 42 reads 42", "as_of": "2026-10-22"}
    committed = {"exec-exit-code": {"busybox-1.16.1": verdict}}
    reproduced = {"exec-exit-code": {"busybox-1.16.1": reproduced_cell}}
    spoken_for = {("exec-exit-code", "busybox-1.16.1")}
    assert _contradicted_cells(committed, reproduced, spoken_for) == [
        ("exec-exit-code", "busybox-1.16.1")
    ]


def test_the_contradiction_report_tells_the_two_causes_apart():
    """Positive control: stale evidence and a suspect verdict must not read alike.

    The message is the whole value of a guard that fires rarely, so its two
    branches are exercised here rather than trusted. A reader who is sent to
    `make conformance-bed` when their own fresh measurement disagrees with the
    repository has been told to overwrite the finding.
    """
    committed = {
        "transfer-roundtrip": {
            "busybox-1.16.1": {"status": "measured-ok", "as_of": "2026-08-26"},
            "busybox-1.21.1": {"status": "measured-ok", "as_of": "2026-08-20"},
        }
    }
    reproduced = {
        "transfer-roundtrip": {
            # Older than the verdict: superseded evidence.
            "busybox-1.16.1": {"status": "measured-broken", "as_of": "2026-08-25"},
            # Newer than the verdict: this machine's measurement disagrees.
            "busybox-1.21.1": {"status": "measured-broken", "as_of": "2026-08-26"},
        }
    }
    stale_only = _contradiction_report(
        committed, reproduced, [("transfer-roundtrip", "busybox-1.16.1")]
    )
    assert "OLDER than the verdict" in stale_only
    assert "make conformance-bed" in stale_only, "the stale branch must name the refresh"
    assert "AS NEW AS the verdict" not in stale_only, "it must not raise the serious cause"

    suspect_only = _contradiction_report(
        committed, reproduced, [("transfer-roundtrip", "busybox-1.21.1")]
    )
    assert "AS NEW AS the verdict" in suspect_only
    assert "Do NOT re-measure to make it agree" in suspect_only, (
        "the serious branch must NOT send the reader to overwrite their own finding"
    )
    assert "OLDER than the verdict" not in suspect_only

    both = _contradiction_report(
        committed,
        reproduced,
        [("transfer-roundtrip", "busybox-1.16.1"), ("transfer-roundtrip", "busybox-1.21.1")],
    )
    assert "OLDER than the verdict" in both
    assert "AS NEW AS the verdict" in both
    assert both.startswith("2 committed verdict(s)")
    # Every branch names the cell, both statuses and both dates -- a count alone
    # cannot be acted on.
    assert "committed measured-ok (as_of 2026-08-26) vs this machine's" in both


# --------------------------------------------------------------------------
# The rendered page: a LOOKUP REFERENCE, and the five ways it could mislead
# --------------------------------------------------------------------------
#
# `docs/architecture/support-matrix.md` is generated at Sphinx `builder-inited`
# from the committed artifact. Chris asked for it as something to LOOK THINGS UP
# IN, so the failure modes these guards are about are all failures of READING,
# not of bookkeeping: a reader who takes a row at face value and points otto at
# the device it describes must not have been misled by it.
#
# Every guard below either INJECTS its hostile condition into a copy of the real
# artifact, or asserts a property over every cell that HAS it and refuses to run
# vacuously when no such cell exists. The distinction matters here more than
# usual, and 2026-08-26 is why: THE BED CAME BACK ALL GREEN. The artifact held a
# transport split and a `measured-broken` cell until that re-measure, the
# universal `nc -l -p PORT` listener spelling closed otto's `nc-transfer` gap,
# and every guard that had merely INHERITED that split went red the moment the
# product got better. EIGHT of them: six on their own vacuity assertions ("no
# cell in the artifact has disagreeing drawn cells", "no measured-broken cell in
# the artifact", "the base cell is no longer mixed", "no cell carries a failure
# summary"), one on a row that stopped saying what it used to, and one on a
# `StopIteration` hunting an `xfailed` entry that no longer exists. None of them
# passed quietly, which is what those assertions were written for. What each
# checks is a property of the RENDERER, which outlives the measurement, so they
# now inject the split from :func:`_with_the_nc_split` below, and the sweeps
# that can still re-arm keep reading the artifact as well.

_RENDERED_ON = dt.date(2026, 9, 30)
"""A fixed render date, so a page compared against another page differs only
where the ARTIFACT differs. The real renderer stamps today's UTC date."""


def _page(matrix: dict) -> str:
    """Render *matrix* at a fixed date."""
    return render(matrix, rendered_on=_RENDERED_ON)


def _profile_block(page: str, profile_id: str) -> str:
    """Everything under one profile's ``###`` heading."""
    heading = f"\n### {profile_id}\n"
    assert page.count(heading) == 1, f"no single section for {profile_id!r}"
    rest = page[page.index(heading) + 1 :]
    following = rest.find("\n### ")
    return rest if following < 0 else rest[:following]


def _row(page: str, surface_id: str, profile_id: str) -> str:
    """The one table row a reader scanning *profile_id* meets for *surface_id*."""
    title = next(surface.title for surface in SURFACES if surface.id == surface_id)
    rows = [
        line
        for line in _profile_block(page, profile_id).splitlines()
        if line.startswith(f"| {title} |")
    ]
    assert len(rows) == 1, f"{len(rows)} rows for {surface_id} x {profile_id}"
    return rows[0]


def _grid_token(page: str, surface_id: str, profile_id: str) -> str:
    """The one at-a-glance word a hurried reader meets for *surface_id* x *profile_id*.

    Read out of the RENDERED page rather than by calling :func:`grid_token`, so the
    assertion is about what reaches a reader and not about what a function returned.
    """
    grid = page[page.index("## Conformance table") : page.index("## The profiles")]
    rows = [
        line
        for line in grid.splitlines()
        if line.startswith("| {ref}`") and f"`{profile_id} <" in line.split("|")[1]
    ]
    assert len(rows) == 1, f"{len(rows)} grid rows for {profile_id!r}"
    column = 2 + [surface.id for surface in SURFACES].index(surface_id)
    return rows[0].split("|")[column].strip()


def _watch(cell: dict, observable: str) -> None:
    """Make *cell* say it watched *observable*, at the cell AND on every drawn cell.

    The arm is chosen per drawn cell (each ``observed_cells`` entry carries its
    own ``observable``), so an injection that rewrote only the cell-level join
    would leave every drawn cell on the arm it had.
    """
    cell["observable"] = observable
    for entry in cell.get("observed_cells", []):
        entry["observable"] = observable


def _evidence_block(page: str, surface_id: str, profile_id: str) -> str:
    """The provenance bullets under a profile's table for one surface."""
    title = next(surface.title for surface in SURFACES if surface.id == surface_id)
    block = _profile_block(page, profile_id)
    start = block.index(f"- **{title}** -- ")
    rest = block[start + 1 :]
    following = rest.find("\n- **")
    return rest if following < 0 else rest[:following]


def _cells(matrix: dict):
    """Every ``(surface_id, profile_id, cell, coverage)`` in the artifact."""
    for surface in SURFACES:
        for profile in matrix["profiles"]:
            yield (
                surface.id,
                profile["id"],
                matrix["cells"][surface.id][profile["id"]],
                cell_coverage(matrix, surface.id, profile["id"]),
            )


#: The evidence the collate step wrote for the split below, LIFTED VERBATIM from
#: the artifact at commit ``e9cef75a`` -- the last one that held it. Quoted
#: rather than invented for the reason the fixtures at the top of this file give
#: for theirs: an injected cell should be the measured thing and not a
#: plausible-looking stand-in, because the guards reading it are about how the
#: page renders what a real collate step really wrote.
_HISTORIC_NC_FAILURE = (
    "bed-busybox[bb1161:telnet:nc]: call: expected failure -- otto's `nc-transfer` gap, PUT "
    "direction: `NcFileTransfer._put_files_nc` is a GapPath with state PATH_OPEN in "
    "`src/otto/host/userland.py` -- it spells the device-side listener `nc -l -w <secs> <port>`, "
    "which the BusyBox applet does not accept (it wants `-l -p PORT`), and reads nothing from "
    "that record, so the put fails into `Remote nc listener on port <port> not ready` instead of "
    "the refusal the GET direction raises. A registered open path, not a test or lab-data "
    "problem: `shell` transfer passes on these same five guests, and `nc` passes on every "
    "`bed-unix` cell that uses it (test1-test4 over both ssh and telnet, 8 cells, 16/16 items, "
    "measured on the first full `make conformance-bed` run). See this module's banner."
)

#: The default cell to put that split back into: the one it was measured on.
_NC_SPLIT_AT = ("transfer-roundtrip", "busybox-1.16.1")


def _with_the_nc_split(matrix: dict, *at: "tuple[str, str]") -> dict:
    """*matrix* with the split the bed drew until 2026-08-26 put back into each cell in *at*.

    THE STATE THE ARTIFACT HELD, field for field, from commit ``e9cef75a``: a
    BusyBox guest whose transfer passed over ``shell`` and was a strict ``xfail``
    over ``nc``, against otto's registered ``nc-transfer`` gap -- so the cell is
    ``measured-broken``, the ``nc`` entry cites no control (its control xfailed
    beside the contract), and the cell cites none either, because the cell-level
    field needs every contributing route controlled.

    A HELPER AND NOT A FIXTURE FILE, because the guards that use it are about the
    RENDERER: the artifact is the real one in every other respect, so what they
    prove is still about the document the page is built from. The universal
    listener spelling closed that gap and the 2026-08-26 re-measure flipped all
    ten cells to ``measured-ok``; the renderer's mixed-cell branches are no less
    live for it -- ``schemas/support-matrix.schema.json`` still admits the shape,
    the collate step still writes it the day a contract fails on one route, and
    the renderer runs from ``docs/conf.py`` over whatever the artifact holds.
    """
    injected = copy.deepcopy(matrix)
    for surface_id, profile_id in at or (_NC_SPLIT_AT,):
        cell = injected["cells"][surface_id][profile_id]
        assert {entry["outcome"] for entry in cell["observed_cells"]} == {"passed"}, (
            f"{surface_id} x {profile_id} is not the uniform cell this injects into"
        )
        entry = next(e for e in cell["observed_cells"] if e["transfer"] == "nc")
        entry["outcome"] = "xfailed"
        entry.pop("positive_control")
        cell.pop("positive_control")
        cell["status"] = "measured-broken"
        cell["failure_summary"] = _HISTORIC_NC_FAILURE
    return injected


def _distinguishing(group: "list[dict]", other: "list[dict]") -> "set[str]":
    """Axis values that belong to *group* and to no cell in *other*.

    ``cell_label`` counts as an axis too. When two axes vary at once no single value
    can separate the groups -- `bb1350`'s ssh `shell` against its three other routes,
    since 2026-09-24 -- and the renderer names each drawn cell by label instead, which
    is exact; a label is unique to its entry, so it always belongs to one group only.
    """
    values: "set[str]" = set()
    for axis in ("element", "term", "transfer", "cell_label"):
        values |= {entry[axis] for entry in group} - {entry[axis] for entry in other}
    return values


def test_the_renderer_agrees_with_the_committed_artifact():
    """The control for every refusal below: today's tree and artifact DO agree.

    Without it, an :func:`axes_mismatch` that reported a problem unconditionally
    would satisfy all four refusal guards and prove nothing about the
    disagreements they name.
    """
    assert axes_mismatch(json.loads(MATRIX_PATH.read_text())) == []


def test_a_cell_whose_drawn_cells_disagreed_never_renders_as_one_answer(committed):
    """★ THE TRANSPORT SPLIT, which a scalar status cannot say and this page must.

    A `measured-broken` cell whose contract WORKS over `shell` and fails only over
    `nc`, rendered as a bare red row, tells a reader transfer is broken on that device
    -- which is false, and false in the expensive direction: they would go and build
    something else. `busybox-1.16.1` x `transfer-roundtrip` was that cell until
    2026-08-26, against a gap otto had registered.

    Asserted as a PROPERTY over every cell whose drawn cells disagreed, and the
    property is that the row names something UNIQUE to each outcome group -- so a
    renderer that printed only the winners, or only the losers, or a single word for
    both, fails.

    RUN OVER BOTH MATRICES, which is the 2026-08-26 change. `assert mixed` used to
    refuse to run vacuously "if the bed ever comes back uniform"; it came back uniform
    and the assertion fired, exactly as intended. The sweep still reads the committed
    artifact, so it RE-ARMS itself the day a run draws a real split without an edit
    here -- and it also reads a copy with :func:`_with_the_nc_split`'s split put back,
    so the renderer property is checked today rather than merely watched for.
    """
    checked = 0
    for matrix in (committed, _with_the_nc_split(committed)):
        page = _page(matrix)
        mixed = [
            (surface_id, profile_id, cell)
            for surface_id, profile_id, cell, _ in _cells(matrix)
            if len({entry["outcome"] for entry in cell.get("observed_cells", [])}) > 1
        ]
        grid = {
            line.split("|")[1].strip(): line
            for line in page[
                page.index("## Conformance table") : page.index("## The profiles")
            ].splitlines()
            if line.startswith("| {ref}`")
        }
        for surface_id, profile_id, cell in mixed:
            row = _row(page, surface_id, profile_id)
            # THE GRID IS READ FIRST, so it is held to the same rule. A grid saying
            # "broken" over a section saying "works over `shell`" misleads exactly the
            # reader who was in a hurry.
            grid_row = next(line for key, line in grid.items() if f"`{profile_id} <" in key)
            column = 2 + [surface.id for surface in SURFACES].index(surface_id)
            token = grid_row.split("|")[column].strip()
            passing = [e for e in cell["observed_cells"] if e["outcome"] == "passed"]
            others = [e for e in cell["observed_cells"] if e["outcome"] != "passed"]
            if passing and others:
                assert token not in ("broken", "works"), (
                    f"{surface_id} x {profile_id}: the grid says {token!r} for a cell whose "
                    f"drawn cells disagreed -- one word for two answers"
                )
            groups: "dict[str, list[dict]]" = {}
            for entry in cell["observed_cells"]:
                groups.setdefault(entry["outcome"], []).append(entry)
            for outcome, group in groups.items():
                others = [e for o, g in groups.items() if o != outcome for e in g]
                unique = _distinguishing(group, others)
                assert unique, f"{surface_id} x {profile_id}: {outcome} has no distinguishing axis"
                assert any(f"`{value}`" in row for value in unique), (
                    f"{surface_id} x {profile_id}: the row does not name where {outcome!r} "
                    f"was seen (any of {sorted(unique)}) -- a reader takes the status as "
                    f"covering every route. Row was: {row}"
                )
            checked += 1
    # NO `assert checked` TRIPWIRE ANY MORE. It was the vacuity guard for a sweep that
    # INHERITED its subject; the injected copy above now supplies a mixed cell
    # unconditionally (`_with_the_nc_split` asserts its target is uniform, then splits
    # it), so the tripwire could not fail -- the very shape every other guard in this
    # file was just rewritten to avoid. The injection is the guarantee.


def _uniform_two_route_cell(matrix: dict, surface_id: str) -> "tuple[str, str, str]":
    """Pick, BY PROPERTY, a uniformly passing *surface_id* cell of exactly two drawn cells.

    Returns ``(profile_id, axis, broken_value)``: the one axis the two drawn cells
    differ on, and the value of the drawn cell the caller will turn red. Selected
    from the real artifact rather than named, because which axis a cell's drawn
    cells differ on is the bed's business -- a refill that replaced the
    ``shell``/``nc`` pair with a ``run``/``exec`` pair left a fixed selection
    pointing at a shape the artifact no longer has.
    """
    for profile_id, cell in matrix["cells"][surface_id].items():
        drawn = cell.get("observed_cells") or []
        if cell.get("status") != "measured-ok" or len(drawn) != 2:
            continue
        if {entry["outcome"] for entry in drawn} != {"passed"}:
            continue
        axes = [
            axis
            for axis in ("element", "term", "transfer", "entry")
            if drawn[0].get(axis) != drawn[1].get(axis)
        ]
        if len(axes) == 1 and all(entry.get("positive_control") for entry in drawn):
            return profile_id, axes[0], drawn[1][axes[0]]
    raise AssertionError(f"no uniform two-route {surface_id} cell to inject a split into")


def test_a_split_injected_where_there_was_none_is_still_named(committed):
    """The guard above reads real splits; this one MAKES one where the tree has none.

    `exec-exit-code` x `busybox-1.16.1` is green on both of its drawn cells today, so
    turning one red is a hostile condition that is INJECTED rather than inherited --
    which is what keeps the property from quietly going vacuous the day the bed comes
    back uniform, on a surface that has never had a split.
    """
    injected = copy.deepcopy(committed)
    profile_id, axis, broken_value = _uniform_two_route_cell(injected, "exec-exit-code")
    cell = injected["cells"]["exec-exit-code"][profile_id]
    broken = next(entry for entry in cell["observed_cells"] if entry[axis] == broken_value)
    survivor = next(entry for entry in cell["observed_cells"] if entry is not broken)
    cell["status"] = "measured-broken"
    cell["failure_summary"] = f"{broken['cell_label']}: injected, for this guard"
    del cell["positive_control"]
    broken["outcome"] = "failed"

    row = _row(_page(injected), "exec-exit-code", profile_id)
    kept = f"`{survivor[axis]}`"
    assert kept in row, f"the injected split does not name what still works: {row}"
    assert f"`{broken_value}`" in row, f"the injected split does not name what broke: {row}"
    assert "nothing predicted" in row, f"an injected surprise reads as routine: {row}"
    assert f"**Only {AXIS_PHRASE[axis].format(kept)}.**" in row, row


def test_the_page_cites_the_control_behind_a_route_it_claims_positively(committed):
    """★ THE DEFECT, AS THE PAGE READS IT. Ten rows made a promise and named nothing.

    Every mixed row says *"Only over ``shell``. You can put a file on the
    device and get the same bytes back over ``shell``"* -- a claim of the same
    strength as a ``measured-ok`` verdict, about one route. MEASURED
    2026-08-25, all ten of them cited NO control, because the cell-level field
    needs every contributing route controlled and a mixed cell's failing route
    never is: the ``shell`` control had run and PASSED, its record was
    collected, and it was thrown away at citation time.

    Asserted as a property over every mixed cell, and its injecting twin below
    makes the same claim on a surface that has never had a split.

    RUN OVER BOTH MATRICES since 2026-08-26, for the reason
    :func:`test_a_cell_whose_drawn_cells_disagreed_never_renders_as_one_answer`
    gives: ``assert mixed`` fired the day the bed came back uniform, so the
    sweep keeps reading the committed artifact -- where it re-arms itself the
    day a run draws a real split -- and also reads a copy carrying
    :func:`_with_the_nc_split`'s split, which is the shape of the ten rows this
    guard was written against.
    """
    checked = 0
    for matrix in (committed, _with_the_nc_split(committed)):
        page = _page(matrix)
        mixed = [
            (surface_id, profile_id, cell)
            for surface_id, profile_id, cell, _ in _cells(matrix)
            if len({entry["outcome"] for entry in cell.get("observed_cells", [])}) > 1
        ]
        for surface_id, profile_id, cell in mixed:
            block = _evidence_block(page, surface_id, profile_id)
            varying = split_of(cell).varying
            for entry in cell["observed_cells"]:
                if entry["outcome"] != "passed":
                    continue
                named = entry.get("positive_control")
                assert named, (
                    f"{surface_id} x {profile_id}: the row claims {entry['transfer']!r} works "
                    f"and the artifact backs it with nothing"
                )
                assert f"`{named}`" in block, (
                    f"{surface_id} x {profile_id}: the page claims {entry['transfer']!r} works "
                    f"and never cites the control that proved the check could fail there. "
                    f"Evidence was: {block}"
                )
                # The route by the name the page gives it, mirroring the renderer's
                # `_where`: the one varying axis's value, else the cell label. Not
                # `_where` itself: the page is built from it, so that would be circular.
                route = entry[varying[0]] if len(varying) == 1 else entry["cell_label"]
                assert f"`{route}`" in block, (surface_id, profile_id, route)
                checked += 1
    # No `assert checked` here either, and for the reason given in the sweep above: the
    # injected copy always carries a mixed cell with a cited passing route, so a
    # tripwire on the count could not fail.


def test_a_positive_route_claim_the_page_cannot_cite_is_not_made(committed):
    """★ THE OTHER DIRECTION, INJECTED: take the citation away and the promise must go.

    The artifact cannot produce this state -- the schema requires a passing
    route to name its control, and the collate step refuses a cell that cannot
    -- so the hostile condition is MADE rather than inherited. It is still a
    live path: the renderer runs from ``docs/conf.py`` over whatever
    ``schemas/support_matrix.json`` holds and validates nothing, so a
    hand-edit reaches this branch at ``make docs`` time.

    Both rows. Without the first, a renderer that never made the positive
    claim at all would satisfy the second.

    THE SPLIT IS NOW INJECTED TOO. Until 2026-08-26 the base row came off the
    committed artifact and only the missing citation was made; the re-measure
    flipped that cell to ``measured-ok``, the route-level claim went with it,
    and this guard fell over on the first row rather than on anything it is
    about. Both halves of the hostile condition are made here now.
    """
    matrix = _with_the_nc_split(committed)
    row = _row(_page(matrix), "transfer-roundtrip", "busybox-1.16.1")
    assert "**Only over `shell`.** You can put a file" in row, row

    injected = copy.deepcopy(matrix)
    cell = injected["cells"]["transfer-roundtrip"]["busybox-1.16.1"]
    stripped = next(e for e in cell["observed_cells"] if e["outcome"] == "passed")
    assert stripped.pop("positive_control", None), "nothing was taken away; the guard is vacuous"
    page = _page(injected)
    row = _row(page, "transfer-roundtrip", "busybox-1.16.1")
    assert "You can put a file" not in row, (
        f"the page promises a route it cannot cite -- the `measured-ok` requirement "
        f"evaded by making the same claim one level down. Row was: {row}"
    )
    assert "nothing proved it could fail there" in row, row
    assert "`shell`" in row, row
    assert "`nc`" in row, row
    block = _evidence_block(page, "transfer-roundtrip", "busybox-1.16.1")
    assert "*Positive control:* **none** over `shell`" in block, (
        f"the evidence hides why the sentence above it changed: {block}"
    )


def test_a_compact_citation_says_how_many_other_routes_carry_one(committed):
    """★ THE COMPACT LINE MAKES A CLAIM ABOUT ROUTES IT DOES NOT NAME, so it is checked.

    A ``measured-ok`` cell prints ONE nodeid, and the collate step guarantees
    the rest: the cell-level field cannot be written unless every contributing
    route had a control of its own pass on it. The clause beside it -- *"and
    each of the other 31 drawn cells carries a control of its own"* -- is how
    a reader learns that a single citation is not standing in for 32
    unchecked routes. It is a positive claim about routes, so it may not be
    decorative.

    FOUND AS A GREEN MUTATION: deleting the clause left all 189 guards
    passing. The count varies across the artifact (1, 3 and 31 today), so a
    constant cannot satisfy this and neither can silence.
    """
    matrix = json.loads(MATRIX_PATH.read_text())
    page = _page(matrix)
    checked = 0
    for surface_id, profile_id, cell, _ in _cells(matrix):
        entries = cell.get("observed_cells", [])
        if cell["status"] != "measured-ok" or len(entries) < 2:
            continue
        assert all(entry.get("positive_control") for entry in entries), (
            f"{surface_id} x {profile_id}: a `measured-ok` cell has an uncited route"
        )
        block = _evidence_block(page, surface_id, profile_id)
        others = len(entries) - 1
        expected = (
            "and the other drawn cell carries a control of its own."
            if others == 1
            else f"and each of the other {others} drawn cells carries a control of its own,"
        )
        assert expected in block, (
            f"{surface_id} x {profile_id}: one nodeid stands for {len(entries)} routes and "
            f"the page does not say so. Expected {expected!r} in: {block}"
        )
        checked += 1
    assert checked > 1, "this guard saw fewer than two multi-route cells; it proves little"
    assert len({len(cell.get("observed_cells", [])) for _, _, cell, _ in _cells(matrix)}) > 2, (
        "every cell has the same number of routes, so a hardcoded count would pass"
    )


def test_a_cell_whose_every_route_failed_still_cites_a_control_that_worked(committed):
    """The strongest broken claim there is, and the renderer must not swallow it.

    Every route's CONTRACT failed while every route's CONTROL passed: the
    instrument could tell a wrong answer from a right one everywhere, and the
    product failed anyway. The collate step can write the cell-level citation
    there -- every contributing route is controlled -- and the page prints it,
    because "the check worked and it still said no" is a materially different
    reading from "we could not tell".

    It is INJECTED, so the rule is held whatever the committed artifact
    holds. This guard is what keeps that renderer branch alive under mutation.
    """
    records = []
    for transfer in ("shell", "nc"):
        label = _bed_label("bb1161", "telnet", transfer)
        records += [
            _observation("bb1161", label=label, outcome=FAILED),
            _control("bb1161", label=label, outcome=PASSED),
        ]
    matrix = collate(committed, records).matrix
    cell = matrix["cells"]["transfer-roundtrip"]["busybox-1.16.1"]
    assert cell["status"] == "measured-broken"
    assert not any(entry["outcome"] == "passed" for entry in cell["observed_cells"])
    assert "positive_control" in cell, "every route was controlled, so the cell may cite one"

    block = _evidence_block(_page(matrix), "transfer-roundtrip", "busybox-1.16.1")
    assert f"*Positive control:* `{cell['positive_control']}`" in block, block
    assert _row(_page(matrix), "transfer-roundtrip", "busybox-1.16.1").count("**No.**") == 1

    # ★ AND THE SAME CELL WITH ITS ROUTE CITATIONS REMOVED. MEASURED: the
    # assertions above reach the COMPACT branch, because every route here is
    # cited, so deleting the renderer's cell-level fallback for a cell with no
    # passing route left them green. That fallback cannot be produced by the
    # collate step -- it writes the cell-level field only when every route is
    # cited -- but the SCHEMA permits the shape, so a hand-edit reaches it at
    # `make docs` time, and dropping the branch would silently lose the only
    # citation such a cell has.
    stripped = copy.deepcopy(matrix)
    victim = stripped["cells"]["transfer-roundtrip"]["busybox-1.16.1"]
    for entry in victim["observed_cells"]:
        assert entry.pop("positive_control", None), "the fixture had no route citation to remove"
    block = _evidence_block(_page(stripped), "transfer-roundtrip", "busybox-1.16.1")
    assert f"*Positive control:* `{victim['positive_control']}`" in block, block


def test_the_evidence_and_the_verdict_never_disagree_about_a_missing_control(committed):
    """★ THE TWO HALVES OF THE PAGE READ THE SAME FIELD AND MUST NOT SAY DIFFERENT THINGS.

    ★ FOUND AS A GREEN MUTATION IN MY OWN NEW GUARDS. A renderer that marked
    EVERY passing route as uncited ("*Positive control:* **none** over
    ``shell``") stayed green across all fourteen: the verdict sentence is
    derived in :func:`meaning` and the marker in ``_control_lines``, and
    nothing required them to agree. The page could publish *"You can put a
    file on the device and get the same bytes back over ``shell``"* directly
    above *"positive control: none over ``shell``"* -- a contradiction in one
    section, from the artifact this item exists to keep honest.

    So the assertion is EQUALITY, over the real artifact and over an injected
    copy that has the state the real one cannot: a marker with no downgrade
    fails, and a downgrade with no marker fails.
    """
    stripped = copy.deepcopy(committed)
    victim = stripped["cells"]["transfer-roundtrip"]["busybox-1.16.1"]
    entry = next(e for e in victim["observed_cells"] if e["outcome"] == "passed")
    assert entry.pop("positive_control", None), "nothing was taken away; the guard is vacuous"
    seen = {True: 0, False: 0}
    for matrix in (committed, stripped):
        page = _page(matrix)
        for surface_id, profile_id, _cell, _ in _cells(matrix):
            block = _evidence_block(page, surface_id, profile_id)
            row = _row(page, surface_id, profile_id)
            marked = "*Positive control:* **none**" in block
            downgraded = "nothing proved it could fail there" in row
            assert marked == downgraded, (
                f"{surface_id} x {profile_id}: the evidence says the route is "
                f"{'un' if marked else ''}cited and the verdict above it says the "
                f"opposite.\nRow: {row}\nEvidence: {block}"
            )
            seen[marked] += 1
    assert seen[True] == 1, f"the injection produced {seen[True]} markers, not exactly one"
    assert seen[False] > 1, "no cell reached this guard with a control it could cite"


def test_a_cited_split_injected_where_there_was_none_is_still_cited(committed):
    """The injecting twin of the property guard, on a surface that has never split.

    ``exec-exit-code`` x ``busybox-1.16.1`` passes on both of its drawn cells
    today, so a renderer could satisfy the property guard above by citing only
    the two transfer surfaces it happens to have been written against. Turning
    one route red here makes a mixed cell where the tree has none, and the
    surviving route's own control must still reach the page.
    """
    injected = copy.deepcopy(committed)
    profile_id, axis, broken_value = _uniform_two_route_cell(injected, "exec-exit-code")
    cell = injected["cells"]["exec-exit-code"][profile_id]
    broken = next(entry for entry in cell["observed_cells"] if entry[axis] == broken_value)
    survivor = next(entry for entry in cell["observed_cells"] if entry is not broken)
    cell["status"] = "measured-broken"
    cell["failure_summary"] = f"{broken['cell_label']}: injected, for this guard"
    del cell["positive_control"]
    broken["outcome"] = "failed"

    page = _page(injected)
    row = _row(page, "exec-exit-code", profile_id)
    where = AXIS_PHRASE[axis].format(f"`{survivor[axis]}`")
    assert f"**Only {where}.** You can run a command" in row, row
    block = _evidence_block(page, "exec-exit-code", profile_id)
    assert f"*Positive control {where}:* `{survivor['positive_control']}`" in block, block


@pytest.mark.parametrize("surface_id", ["identity-transfer", "transfer-path-relative-user"])
def test_a_mixed_row_asked_in_parts_promises_no_route_the_whole(committed, surface_id):
    """A passing route of such a row was asked some parts of the promise: a login behind two
    accounts only what its own login may do, a console only root. "You can <all of it> there"
    would promise what nobody asked there."""
    row = _row(_page(committed), surface_id, "gnu")
    capability = VOICE[surface_id].capability
    assert "the parts of this promise that it can show" in row, row
    assert f"The whole promise is that you can {capability}." in row, row
    assert f"** You can {capability}" not in row, row


def test_a_mixed_row_promises_an_entry_what_that_entry_is_asked(committed):
    """Where only the session items pass, the row promises what they ask: `switch_user`, and not
    the `user=`, `as_user()` and `sudo=True` that the failing `run` and `exec` items ask."""
    cell = committed["cells"]["identity-command"]["gnu"]
    passed = {e["entry"] for e in cell["observed_cells"] if e["outcome"] == "passed"}
    row = _row(_page(committed), "identity-command", "gnu")
    assert passed == {"session"}, "premise: the run and exec items fail on a known defect"
    assert f"You can {entry_capability('identity-command', 'session')}" in row, row
    assert "sudo=True" not in row, row


def test_a_mixed_row_with_entries_asked_different_things_is_asked_in_parts(committed):
    """One passing `run` item beside the session items: no single entry's promise covers both."""
    injected = copy.deepcopy(committed)
    cell = injected["cells"]["identity-command"]["gnu"]
    run = next(e for e in cell["observed_cells"] if e["entry"] == "run")
    run["outcome"] = "passed"
    run["positive_control"] = "tests/conformance/test_identity_command_contract.py::injected"
    row = _row(_page(injected), "identity-command", "gnu")
    assert "the parts of this promise that it can show" in row, row


def test_a_partial_verdict_injected_where_there_was_none_still_names_its_remainder(committed):
    """The same, for the per-device axis: `gnu` rests on all four devices today.

    Taking two of them away must change what the row says about the other two, and the
    row must name them -- a reader with a `test3`-shaped device is exactly who a
    whole-profile reading would mislead.
    """
    injected = copy.deepcopy(committed)
    cell = injected["cells"]["exec-exit-code"]["gnu"]
    assert cell["observed_on"] == ["test1", "test2", "test3", "test4"]
    cell["observed_on"] = ["test1", "test2"]
    cell["observed_cells"] = [
        entry for entry in cell["observed_cells"] if entry["element"] in ("test1", "test2")
    ]
    cell["not_observable"] = [
        {
            "element": "test3",
            "probed": "tests/conformance/test_exec_contract.py::applicable_cell"
            "(bed-unix[test3:ssh:scp])",
            "probe_result": "False -- injected, for this guard",
        }
    ]

    row = _row(_page(injected), "exec-exit-code", "gnu")
    assert "2 of 4 devices" in row, f"a partial verdict still reads as whole-profile: {row}"
    assert "`test3` could not be measured" in row, f"the probed device is unnamed: {row}"
    assert "`test4` has never been drawn" in row, f"the undrawn device is unnamed: {row}"
    assert "all 4 devices" not in row


def test_a_verdict_resting_on_some_devices_never_reads_as_all_of_them():
    """★ THE MIXED PROFILE. `zephyr-3.7` x transfer is `measured-ok` on 2 of 4 devices.

    A reader who takes that as uniform and deploys to a no-filesystem 3.7 board has
    been misled by the artifact built to inform them -- which is why Chris ruled for
    per-element evidence rather than a scalar verdict. The row must therefore carry the
    count AND name every device the verdict does not rest on.
    """
    matrix = json.loads(MATRIX_PATH.read_text())
    page = _page(matrix)
    partial = [
        (surface_id, profile_id, cell, coverage)
        for surface_id, profile_id, cell, coverage in _cells(matrix)
        if cell["status"].startswith("measured-")
        and len(coverage.observed_on) != len(coverage.elements)
    ]
    assert partial, "no partially covered cell in the artifact; this guard is vacuous"
    for surface_id, profile_id, _cell, coverage in partial:
        row = _row(page, surface_id, profile_id)
        where = f"{surface_id} x {profile_id}"
        assert f"{len(coverage.observed_on)} of {len(coverage.elements)} devices" in row, (
            f"{where}: the verdict rests on {len(coverage.observed_on)} of "
            f"{len(coverage.elements)} devices and the row does not say so: {row}"
        )
        assert "all " not in row.split("|")[2], f"{where}: reads as whole-profile: {row}"
        for element in coverage.not_observable + coverage.unaccounted:
            assert f"`{element}`" in row, f"{where}: the row never names {element!r}: {row}"


def test_not_observable_never_renders_like_untested(committed):
    """★ COLLAPSING THESE TWO IS THE ERROR §5 IS EXPLICIT ABOUT, in both directions.

    `not-observable` is a MEASUREMENT: something was probed and answered. `untested` is
    the absence of one, and it must never read as a refusal. The hostile condition is
    INJECTED -- the committed artifact has no `untested` cell at all today, so a guard
    that only read it would be asserting about a state the page never renders.

    Four properties, because "the two strings differ" is satisfied by a renderer that
    prints two different words and means the same thing by both.
    """
    matrix = copy.deepcopy(committed)
    matrix["cells"]["timeout"]["gnu"] = {"status": "untested"}
    page = _page(matrix)
    untested = _row(page, "timeout", "gnu")
    unobservable = _row(page, "timeout", "zephyr-3.7")
    assert committed["cells"]["timeout"]["zephyr-3.7"]["status"] == "not-observable"

    assert "not unsupported" in untested, f"untested must say what it is NOT: {untested}"
    assert "`untested`" in untested
    assert "not the same as broken" in unobservable
    assert "not unsupported" not in unobservable, (
        f"the not-observable row is wearing untested's sentence: {unobservable}"
    )
    assert committed["cells"]["timeout"]["zephyr-3.7"]["as_of"] in unobservable, (
        "a not-observable cell was MEASURED, so its row carries the date it was measured"
    )
    assert not any(char.isdigit() for char in untested.split("|")[2]), (
        f"the untested row carries a date, as though something had been run: {untested}"
    )
    assert "probed" in _evidence_block(page, "timeout", "zephyr-3.7")
    assert "probed" not in _evidence_block(page, "timeout", "gnu")


def test_a_device_no_run_has_drawn_is_not_rendered_as_one_that_cannot_be_measured(committed):
    """★ "NOT YET DRAWN" IS A THIRD THING, and it is DERIVED rather than stored.

    `unaccounted` = profile elements - `observed_on` - `not_observable`. Today every
    cell accounts for its whole profile, because the last bed lane ran at `CELLS=all`
    -- so the hostile condition is INJECTED by deleting one `not_observable` entry,
    which is exactly the shape a `CONFORMANCE_CELLS=8` run leaves behind.

    "Measured on 2 of 4, one has no filesystem, one has never been drawn" and "2 of 4,
    two have no filesystem" are different claims about somebody's hardware. The page
    must not merge them, and this asserts the sentences are BOTH present and DIFFERENT
    -- a renderer that folded the remainder into one bucket satisfies neither half.
    """
    both = copy.deepcopy(committed)
    cell = both["cells"]["transfer-roundtrip"]["zephyr-3.7"]
    assert [entry["element"] for entry in cell["not_observable"]] == [
        "zephyr37_nofs",
        "zephyr37_llext",
    ]
    cell["not_observable"] = [cell["not_observable"][0]]
    page = _page(both)
    row = _row(page, "transfer-roundtrip", "zephyr-3.7")

    assert "`zephyr37_nofs` could not be measured" in row, (
        f"the probed device lost its measurement sentence: {row}"
    )
    assert "never been drawn" in row, (
        f"`zephyr37_llext` is in no bucket now, and the row does not say so: {row}"
    )
    assert "`zephyr37_llext` has never been drawn" in row
    assert "`zephyr37_llext` could not be measured" not in row, (
        f"a device nobody looked at is being reported as one that cannot be measured: {row}"
    )
    assert "*Never drawn:* `zephyr37_llext`" in _evidence_block(
        page, "transfer-roundtrip", "zephyr-3.7"
    )

    # ...and the unmutated cell must say the opposite, or the two sentences are
    # interchangeable and the guard above proves nothing about the distinction.
    # ...and the same on a `not-observable` cell, where the two buckets are easiest to
    # confuse: `not_observable` need not exhaust the profile there either, so a device
    # nobody drew must still be reported as undrawn rather than absorbed into the
    # measurement the cell is named for.
    unobservable = copy.deepcopy(committed)
    probed = unobservable["cells"]["timeout"]["zephyr-3.7"]["not_observable"]
    assert len(probed) == 4
    unobservable["cells"]["timeout"]["zephyr-3.7"]["not_observable"] = probed[:3]
    undrawn = probed[3]["element"]
    unobservable_row = _row(_page(unobservable), "timeout", "zephyr-3.7")
    assert f"`{undrawn}` has never been drawn" in unobservable_row, (
        f"a not-observable cell absorbed an undrawn device into its probe: {unobservable_row}"
    )
    assert "never been drawn" not in _row(_page(committed), "timeout", "zephyr-3.7")

    untouched = _row(_page(committed), "transfer-roundtrip", "zephyr-3.7")
    assert "never been drawn" not in untouched, (
        "the untouched cell accounts for its whole profile, so nothing there is undrawn"
    )
    assert "`zephyr37_nofs` and `zephyr37_llext` could not be measured" in untouched, (
        "with both devices probed, both belong in the SAME sentence -- and it is the "
        "measurement sentence, not the never-drawn one"
    )


def test_an_unexpected_failure_is_not_rendered_as_a_registered_gap(committed):
    """A strict `xfail` and a surprise are different news, and the page must not merge them.

    A cell that failed when nothing predicted it is a fresh defect, and rendering it
    with the reassuring "otto already knows about this" sentence would be the worst
    error this page could make. Every `measured-broken` cell the artifact ever held
    failed the way the suite PREDICTED, so the surprise was always INJECTED.

    ★ AND SO IS THE PREDICTED ROW. What it asserts is a CONTRAST, so both rows are
    made from :func:`_with_the_nc_split`'s split and differ by exactly one outcome,
    whatever the committed artifact holds. The predicted row carries the
    attribution its surface really has (:func:`_predicted_words`; `transfer-roundtrip`
    names no registry gap and no defect, so the words claiming neither), and the
    registry's own wording and pointer are pinned on a surface that names a gap in
    `test_a_predicted_failure_is_attributed_to_what_the_surface_really_carries`.
    """
    predicted = _with_the_nc_split(committed)
    surprise = copy.deepcopy(predicted)
    entries = surprise["cells"]["transfer-roundtrip"]["busybox-1.16.1"]["observed_cells"]
    xfailed = next(entry for entry in entries if entry["outcome"] == "xfailed")
    xfailed["outcome"] = "failed"

    predicted_row = _row(_page(predicted), "transfer-roundtrip", "busybox-1.16.1")
    surprise_row = _row(_page(surprise), "transfer-roundtrip", "busybox-1.16.1")

    assert _predicted_words(VOICE["transfer-roundtrip"]) in predicted_row, predicted_row
    assert "registered gap" not in predicted_row, (
        f"a surface naming no registry gap must not claim one: {predicted_row}"
    )
    assert "nothing predicted" in surprise_row, f"a surprise reads as routine: {surprise_row}"
    assert "registered gap ({doc}" not in surprise_row
    assert "already carries this as a registered gap" not in surprise_row


def test_evidence_the_collate_step_cut_short_is_marked_as_cut(committed):
    """★ FOUND BY LOOKING AT THE RENDERED PAGE, and invisible to every guard before it.

    The collate step caps `failure_summary` at `FAILURE_SUMMARY_LIMIT`, and a reader
    meeting a reason that trails off mid-sentence cannot tell truncated evidence from
    careless writing -- the difference decides whether they go looking for the rest.

    ★ IT INJECTS ITS OWN HOSTILE CONDITION, AND HAS NOW HAD TO TWICE. Task 5 wrote this
    guard against the ten cells that WERE at the cap and asserted the list was
    non-empty, which made the whole check inherited: raising the cap in Task 6 so the
    real reasons fit whole left it with nothing to look at, and it failed on its own
    vacuity assertion rather than on anything about the page. The cut moved here. Then
    the 2026-08-26 re-measure took the last `failure_summary` out of the artifact
    altogether -- there are no broken cells to carry one -- and the SUBJECT had to move
    here too: the base cell is :func:`_with_the_nc_split`'s, whose summary is the real
    one the collate step wrote for that cell, lifted verbatim from the artifact that
    held it. Both times the good outcome (a cap that stopped biting, then a gap that
    closed) is what broke the inherited half.

    The marker is a LENGTH COMPARISON against the collate step's own constant, never a
    reading of the text -- the summary itself is reproduced verbatim, because it is
    evidence. Both directions are asserted: a shortened summary must NOT be marked, or
    the marker would be decoration rather than a fact about this cell.
    """
    # `_with_the_nc_split` writes the `failure_summary` this cuts, so there is no
    # precondition to assert here -- that would be a check on the helper, not on the page.
    base = _with_the_nc_split(committed)
    surface_id, profile_id = _NC_SPLIT_AT

    at_the_cap = copy.deepcopy(base)
    cell = at_the_cap["cells"][surface_id][profile_id]
    cell["failure_summary"] = (cell["failure_summary"] + " ")[:1] * FAILURE_SUMMARY_LIMIT
    block = _evidence_block(_page(at_the_cap), surface_id, profile_id)
    assert "cut short by the collate step" in block, (
        f"{surface_id} x {profile_id}: a reason that stops mid-sentence at the cap and "
        f"the page does not say it was cut"
    )
    assert str(FAILURE_SUMMARY_LIMIT) in block, "the page does not say where it was cut"

    intact = copy.deepcopy(base)
    intact["cells"][surface_id][profile_id]["failure_summary"] = "it fell over. That is all."
    assert "cut short" not in _evidence_block(_page(intact), surface_id, profile_id), (
        "a summary that ENDED is being reported as one that was CUT"
    )


def test_a_record_can_never_be_clipped_below_the_cap_the_page_reports(committed):
    """★ TWO CAPS, AND THE PAGE CAN ONLY SEE ONE. MEASURED 2026-08-25.

    A run's own record caps its summary at `RECORD_SUMMARY_LIMIT` before the collate
    step ever joins one; the page marks a cut by comparing the JOINED length against
    `FAILURE_SUMMARY_LIMIT`. So a cut made at the record, below the join's cap, would
    reach a reader with nothing saying it had been cut -- and that is exactly what was
    happening: every record summary in the artifact was EXACTLY 500 characters, the
    record cap, while the page named the collate step's 500 as the reason.

    The ordering is what closes it. A joined segment carries `"<cell label>: "` on top
    of the record's text, so a record clipped at the larger cap necessarily overflows
    the smaller one and the page announces it. Raising either constant without the
    other reopens the hole silently, which is why this is a guard and not a comment.

    ★ THE WATCH BELOW WAS A TAUTOLOGY FOR ONE COMMIT, and it is the shape this same
    change wrote a paragraph condemning in `tests/unit/test_conformance_bed.py`. After
    the 2026-08-26 re-measure no cell is broken, so no cell carries a
    `failure_summary`, `longest` fell to its `default=0`, and
    `0 < FAILURE_SUMMARY_LIMIT` cannot fail --
    while a `_cells()` that yielded NOTHING would read exactly like a clean artifact.
    Both halves of that are fixed here, and they are the two halves the bed file's note
    names:

    - THE ENUMERATOR IS GUARDED. `_cells(committed)` must yield the whole grid before
      the filtered set is allowed to be empty, so an empty result is the ARTIFACT's
      answer about its evidence and never the enumerator's about itself.
    - THE WATCH IS GIVEN A SUBJECT. `longest` is taken over the artifact AND over
      :func:`_with_the_nc_split`'s copy, whose `failure_summary` is 780 characters of
      REAL published evidence quoted verbatim from `e9cef75a`. That is not a length
      this test made up -- it is the longest reason a run has ever published here -- so
      `780 < FAILURE_SUMMARY_LIMIT` is a live check that re-fires the day anybody lowers either cap.
    """
    assert RECORD_SUMMARY_LIMIT > FAILURE_SUMMARY_LIMIT, (
        f"a record clipped at {RECORD_SUMMARY_LIMIT} can join to under "
        f"{FAILURE_SUMMARY_LIMIT} characters and reach the page unmarked as cut"
    )
    cut = failure_summary(
        {
            "call": _report(
                "call", "skipped", wasxfail="a reason without an end. " * RECORD_SUMMARY_LIMIT
            )
        }
    )
    assert cut is not None, "no summary at all came back from a fired xfail"
    assert len(cut) == RECORD_SUMMARY_LIMIT, (
        "the record cap above is not applied, so the ordering it states pins nothing"
    )
    published = [cell for _, _, cell, _ in _cells(committed)]
    whole_grid = len(SURFACES) * len(committed["profiles"])
    assert len(published) == whole_grid, (
        f"the cell enumerator yielded {len(published)} of the artifact's {whole_grid} "
        f"cells ({len(SURFACES)} surfaces x {len(committed['profiles'])} profiles), so "
        f"an empty set of published evidence below would be ITS answer rather than the "
        f"artifact's -- and a grid clipped to any non-empty prefix would read as clean"
    )
    historic = [cell for _, _, cell, _ in _cells(_with_the_nc_split(committed))]
    longest = max(
        (
            len(cell["failure_summary"])
            for cell in published + historic
            if "failure_summary" in cell
        ),
        default=0,
    )
    # No `assert longest` tripwire: `_with_the_nc_split` always writes a summary, so a
    # non-empty `longest` is the helper's guarantee and not a fact worth asserting. The
    # enumerator guard above is what keeps the empty case honest.
    assert longest < FAILURE_SUMMARY_LIMIT, (
        f"the published evidence is truncated again ({longest} characters): either "
        f"raise both caps, keeping the ordering above, or accept the page's cut marker"
    )


def test_the_page_still_names_the_registry_and_the_division_of_labour(committed):
    """★ THE HALF OF THE OLD BROKEN-ROW GUARD THAT SURVIVES ZERO BROKEN CELLS.

    The per-row attribution is asserted, injected, elsewhere:
    `test_an_unexpected_failure_is_not_rendered_as_a_registered_gap` makes a predicted
    failure and asserts its row's attribution, and
    `test_a_predicted_failure_is_attributed_to_what_the_surface_really_carries` pins
    the registry's wording and its pointer to {doc}`subsystems/busybox-support`.

    THE TWO PAGE-LEVEL CLAIMS ARE NOT ABOUT ANY CELL, which is why they stay. They are
    about the section that says WHOSE NEWS a red cell is, and the note that keeps this
    page and the gap registry's page from restating each other -- and a page that
    stopped saying either the day everything passed is a page that has quietly dropped
    the frame its next red cell will be read in.

    THE RENDERER WAS ADJUSTED RATHER THAN THE ASSERTS WEAKENED (the choice this
    docstring is asked to record). `_registered_gaps_section` is called unconditionally
    from the page builder, so at zero broken cells it still rendered -- but its opening
    counted: *"0 of these cells read `measured-broken`, and 0 of them failed in a way
    the suite predicted"*, then *"So this page did not discover them"* about nothing. It
    now has an honest zero-state that keeps both claims and states the rule in the
    future tense, so these two asserts read the same page a reader does instead of being
    trimmed to whatever survived.

    AND THE OPENING IS HELD TO THE CENSUS, as a rule read in BOTH worlds rather than as
    one artifact's wording: the zero branch where no cell is red and the counted one
    where some are, and the injected copy always has a cell to count. Without it a
    zero-state that said nothing at all would satisfy everything
    above, because both claims live in the `{note}` below the opening.
    """
    heading = "## Known failures, and whose news they are"
    none_broken = _with_no_broken_cell(committed)
    assert not [c for _, _, c, _ in _cells(none_broken) if c["status"] == "measured-broken"]
    for matrix in (committed, _with_the_nc_split(committed), none_broken):
        page = _page(matrix)
        assert "{data}`~otto.host.userland.GAPS`" in page, "the page never names the registry"
        assert "Division of labour with {doc}`subsystems/busybox-support`" in page, (
            "the two pages share `measured-broken` and `untested` with `otto.host.userland`'s "
            "gap registry; without a division-of-labour note they drift into restating each other"
        )
        assert heading in page, (
            "the section carrying both claims is gone from the page, and with zero broken "
            "cells the two asserts above could yet be satisfied by prose somewhere else"
        )
        section = page[page.index(heading) : page.index("## Conformance table")]
        broken = [cell for _, _, cell, _ in _cells(matrix) if cell["status"] == "measured-broken"]
        if broken:
            assert f"{len(broken)} of these cells read `measured-broken`" in section, section
        else:
            assert "None of these cells reads `measured-broken`" in section, section
            assert "failed in a way the suite predicted**" not in section, (
                "the zero-state still counts, so the page announces how many of no cells "
                f"failed as predicted: {section}"
            )


def _with_no_broken_cell(matrix: dict) -> dict:
    """*matrix* with every ``measured-broken`` cell re-measured as passing: the zero state of
    the known-broken section, whatever the committed artifact holds."""
    out = copy.deepcopy(matrix)
    for row in out["cells"].values():
        for cell in row.values():
            if cell.get("status") != "measured-broken":
                continue
            cell["status"] = "measured-ok"
            cell.pop("failure_summary", None)
            for entry in cell.get("observed_cells", []):
                entry["outcome"] = "passed"
    return out


def test_the_page_dates_everything_in_utc_and_says_so_before_the_first_verdict():
    """★ STALENESS IS THIS PAGE'S MOST LOAD-BEARING FEATURE (ruling, 2026-08-24).

    Nothing refreshes the matrix: CI has no lab, so every row's currency depends on
    somebody running `make conformance-bed` by hand. A confidently rendered
    three-month-old verdict is worse than a blank, so the dates and the reason they can
    rot come BEFORE the grid rather than in a footnote after it.

    And they are UTC. The artifact committed on the evening of 2026-08-24 local time is
    dated 2026-08-25; a page that did not say so tells a reader a run happened tomorrow.
    """
    matrix = json.loads(MATRIX_PATH.read_text())
    page = _page(matrix)
    first_verdict = page.index("## Conformance table")
    preamble = page[:first_verdict]

    assert "UTC" in preamble, "the page reaches its first verdict without saying dates are UTC"
    assert "conformance-bed" in preamble, "nothing tells a reader what would refresh a row"
    assert "no lab" in preamble, "nothing says CI cannot re-measure a row"
    dates = sorted({cell["as_of"] for _, _, cell, _ in _cells(matrix) if "as_of" in cell})
    assert dates, "no cell carries a date; this guard is vacuous"
    for date in (dates[0], dates[-1]):
        assert date in preamble, f"{date} is a measurement date the preamble never shows"
    assert _RENDERED_ON.isoformat() in preamble, (
        "the page does not say when it was rendered, so a reader cannot age a row"
    )


def test_the_page_states_the_spec_requirement_it_does_not_meet():
    """§5's CI path is deliberately unimplemented, and a reader must not have to guess.

    "The collate step also accepts observation artifacts downloaded from the nightly
    `conformance-hermetic` job, recording `venue: ci-hermetic`" is a spec requirement
    this item consciously does not meet: a hermetic cell has no profile to land in. A
    reader comparing the spec to the artifact must be able to tell a decision from an
    oversight, so the page says which it is and why.
    """
    page = _page(json.loads(MATRIX_PATH.read_text()))
    assert "ci-hermetic" in page
    assert "decision rather than an oversight" in page
    assert "no code path" in page or "produced by no" in page


def test_the_page_admits_the_limits_of_its_own_guarantee():
    """A reference that overstates its own strength is the thing it was built to prevent.

    A `measured-ok` cell names a control proving its observable can go red -- and that
    guarantee is only as strong as the vacuity catcher, which is itself a construction
    that could be wrong. "Nothing survived being made vacuous" is a BUILT result, not a
    found one, and the reproducibility check that would catch a hand-edited verdict is
    live on one dev machine and INERT in CI. All three belong on the page.
    """
    page = _page(json.loads(MATRIX_PATH.read_text()))
    assert "built" in page.lower(), "the page presents a built result as a found one"
    assert "vacuous" in page, "the page never names what the controls are protected from"
    assert "inert" in page.lower(), "the page never admits the fabrication check is conditional"
    assert "positive control" in page.lower()


_PROGRESS_PROMISES_HEADING = "## Transfer progress: what each backend promises"


def _progress_promise_rows(page: str) -> "dict[str, list[str]]":
    """The rendered promise table, one entry per backend row, cells already split.

    POSITIONAL and not a substring search over the whole row. ``16,384 bytes``
    appearing *somewhere* in scp's line is true of a renderer that swapped the
    two arms, or that printed the put stride into the get column -- the exact
    drift a table derived from a per-direction dataclass exists to prevent. A
    note carrying a literal ``|`` would break the table it is rendered into, so
    a split on ``|`` failing here is the correct failure and not a false one.
    """
    parts = page.split(_PROGRESS_PROMISES_HEADING, 1)
    assert len(parts) == 2, "the page carries no transfer-progress promises section"
    body = parts[1].split("\n## ", 1)[0]
    return {
        cells[0].strip("`"): cells
        for line in body.splitlines()
        if line.startswith("| `")
        for cells in [[cell.strip() for cell in line.strip().strip("|").split("|")]]
    }


def test_the_page_renders_every_backends_progress_promise_from_the_registry(committed):
    """The "what each backend promises" table is DERIVED, not typed.

    One row per REGISTERED backend and no row for anything else, each cell equal to
    that backend's own :class:`~otto.host.transfer.base.ProgressGranularity` declaration,
    and every ``None`` arm's note carried through to the reader -- because a ``None``
    arm without its note is the one shape the dataclass refuses to be constructed in,
    and publishing it unexplained would undo that refusal on the page.

    THE CLASS DECLARATION, deliberately, and the page says so in prose beside the
    table. The registry resolves to the class; ``effective_progress_
    granularity()`` needs an instance, which needs a host's options, which a page
    rendered at documentation-build time does not have. So the published number is
    the DEFAULT promise, and the one backend whose configuration replaces it (``scp``,
    via the ``block_size`` its options hand ``asyncssh``) is named in that prose.

    WHAT THIS DOES NOT PIN, stated because a derived guard is easy to over-read:
    it is not a pin on the NUMBERS. Both sides read the same declarations, so
    editing ``_SFTP_BLOCK_SIZE`` moves the page with the class and this stays green
    (MEASURED: 16384 -> 32768, still passes). What it refuses is the page ceasing to
    be derived -- a hand-typed row that DISAGREES with the declarations, a dropped or
    invented backend, the two arms rendered into each other's column, a note left off.
    A hand-typed row that happens to match today's values passes, which is the same
    sentence as "not a pin on the NUMBERS" read from the other side: what is asserted
    is the page's AGREEMENT with the registry, never the provenance of its characters.
    Each of those was driven red before this was committed. The NUMBERS are pinned
    where they are true: ``scp`` against ``ScpOptions().block_size`` and ``ftp``
    against ``aioftp.DEFAULT_BLOCK_SIZE``, both in
    ``tests/unit/host/test_transfer_registry.py``.
    """
    rows = _progress_promise_rows(_page(committed))
    assert set(rows) == set(TRANSFER_BACKENDS.names()), (
        f"the promise table and the registry disagree about which backends exist: "
        f"page {sorted(rows)} vs registry {sorted(TRANSFER_BACKENDS.names())}"
    )
    for name in sorted(TRANSFER_BACKENDS.names()):
        granularity = TRANSFER_BACKENDS.get(name).cls.progress_granularity
        expected = [
            "one event at completion" if arm is None else f"{arm:,} bytes"
            for arm in (granularity.put, granularity.get)
        ]
        assert rows[name][1:] == [*expected, granularity.note], (
            f"{name}'s row is not what it declares: {rows[name]}"
        )


def test_the_page_says_its_hand_written_reasons_are_checked_and_how_far(committed):
    """The narrowing reasons are the only hand-written claim on the page; it must say so.

    A reader meeting "could not be measured: otto reports nowhere to put a file on
    them" cannot tell a machine-derived statement from a sentence somebody typed two
    releases ago. The build now checks that sentence against the contract's own domain
    rule -- and that is worth stating, together with what it does NOT check, because a
    reference that overstates its own strength is the thing this one exists to prevent.
    """
    page = _page(committed)
    section = page[page.index("## How this page is produced") :]
    assert "written by hand is checked too" in section, (
        "the page does not say that its one hand-written claim is checked at all"
    )
    assert "domain rule" in section, "it does not say what the reason is checked against"
    assert "not** checked is the wording" in section, "it claims a check on prose it does not make"


def test_the_renderer_refuses_a_surface_the_tree_no_longer_declares(committed):
    """★ SPEC §5's FAIL-ON-UNDECLARED, in both directions, as a build FAILURE.

    Injected into the artifact rather than into the tree, because the tree's answer is
    what the renderer is checking AGAINST -- a mutation of the tree would move the
    reference, not the thing referred to.
    """
    extra = copy.deepcopy(committed)
    extra["surfaces"].append(
        {"id": "ghost", "title": "a surface nobody declares", "contract": "tests/x.py::test_x"}
    )
    extra["cells"]["ghost"] = {
        profile["id"]: {"status": "untested"} for profile in extra["profiles"]
    }
    assert any("ghost" in problem for problem in axes_mismatch(extra))
    with pytest.raises(ValueError, match="ghost"):
        _page(extra)

    dropped = copy.deepcopy(committed)
    gone = dropped["surfaces"].pop()["id"]
    del dropped["cells"][gone]
    assert any(gone in problem for problem in axes_mismatch(dropped))
    with pytest.raises(ValueError, match=gone):
        _page(dropped)

    renamed = copy.deepcopy(committed)
    renamed["surfaces"][0]["title"] = "a title the tree does not use"
    assert any("title" in problem for problem in axes_mismatch(renamed))
    with pytest.raises(ValueError, match="title"):
        _page(renamed)


def test_the_renderer_refuses_a_profile_the_tree_no_longer_declares(committed):
    """The other axis, and the devices inside it.

    A profile whose device list has drifted is the subtler half: the column still
    exists, the page still renders, and every count on it is about a lab that changed.
    """
    extra = copy.deepcopy(committed)
    extra["profiles"].append({"id": "ghost-userland", "elements": ["nothing"]})
    for row in extra["cells"].values():
        row["ghost-userland"] = {"status": "untested"}
    assert any("ghost-userland" in problem for problem in axes_mismatch(extra))
    with pytest.raises(ValueError, match="ghost-userland"):
        _page(extra)

    dropped = copy.deepcopy(committed)
    gone = dropped["profiles"].pop()["id"]
    for row in dropped["cells"].values():
        del row[gone]
    assert any(gone in problem for problem in axes_mismatch(dropped))

    drifted = copy.deepcopy(committed)
    drifted["profiles"][0]["elements"] = ["a-device-the-lab-does-not-have"]
    assert any("devices are" in problem for problem in axes_mismatch(drifted))
    with pytest.raises(ValueError, match="devices are"):
        _page(drifted)


def test_the_renderer_refuses_a_surface_or_profile_it_has_no_words_for(committed, monkeypatch):
    """A blank column is the same defect one level down.

    `VOICE` and `FAMILY_BLURB` are the only prose in this pipeline, and a surface or a
    userland family with no entry would render as a heading with nothing under it --
    which reads to a stranger as "otto has nothing to say about this", not as "somebody
    forgot to write a sentence". So it fails the docs build instead.
    """
    without_voice = dict(VOICE)
    del without_voice["timeout"]
    monkeypatch.setattr("scripts.render_support_matrix.VOICE", without_voice)
    assert any("VOICE" in problem for problem in axes_mismatch(committed))

    monkeypatch.setattr("scripts.render_support_matrix.VOICE", VOICE)
    without_family = {key: value for key, value in FAMILY_BLURB.items() if key != "zephyr-"}
    monkeypatch.setattr("scripts.render_support_matrix.FAMILY_BLURB", without_family)
    problems = axes_mismatch(committed)
    assert any("FAMILY_BLURB" in problem and "zephyr" in problem for problem in problems)


def test_rendering_never_writes_to_the_artifact(tmp_path, committed):
    """The renderer READS a verdict; only the collate step may write one.

    This is what stops the by-name exemption in
    `test_only_the_collator_ever_writes_a_measured_verdict` from being a hole: that one
    is a scan for literals, and a renderer has to name all four states to render them.
    This one is behavioural -- run the real `main` and require the artifact it read to
    come back byte-identical.
    """
    matrix = tmp_path / "support_matrix.json"
    matrix.write_text(json.dumps(committed, indent=2) + "\n", encoding="utf-8")
    before = matrix.read_bytes()
    page = tmp_path / "support-matrix.md"
    families = tmp_path / "families.md"
    assert (
        render_main(
            [
                "--matrix",
                str(matrix),
                "--page",
                str(page),
                "--families-page",
                str(families),
                "--contracts-dir",
                str(tmp_path / "command-contracts"),
            ]
        )
        == 0
    )
    assert matrix.read_bytes() == before, "the RENDERER wrote to the artifact"
    assert page.read_text(encoding="utf-8").startswith("<!-- GENERATED FILE")
    assert families.read_text(encoding="utf-8").startswith("<!-- GENERATED FILE")


def test_the_renderer_recovers_no_field_by_parsing_prose():
    """The per-transport evidence is STRUCTURAL, and this keeps it that way.

    Task 4b moved the transport split out of a pipe-joined `observable` and an English
    `failure_summary` into `observed_cells`' own `element`/`term`/`transfer` keys,
    precisely so a renderer would not have to do string surgery on an id whose spelling
    belongs to `tests/conformance/_sample.py::cell_label`. A renderer that recovered
    structure by parsing English would keep parsing successfully, against the wrong
    fields, the day that spelling changed.

    THE BAN IS ON RECOVERING A FIELD. `code_spans` splits a `VOICE` clause on backticks,
    which is this file's own hand-written prose rather than anything the artifact
    stores, and it does so to CHECK that clause against the rule it describes -- see
    `narrowing_mismatch`. Every assertion below is unchanged by it: `re` stays banned
    outright, because the day one appears here it will be pointed at a cell.
    """
    source = RENDERER_PATH.read_text(encoding="utf-8")
    body = "\n".join(
        line for line in source.splitlines() if not line.lstrip().startswith(("#", '"', "*"))
    )
    for forbidden in ('.split("["', ".split('['", '.split(" | "', "re.compile"):
        assert forbidden not in body, (
            f"{RENDERER_PATH.name} reaches for {forbidden!r}; every field it renders is "
            f"read from a key, not recovered from a sentence"
        )
    assert not _imports_re(source), (
        f"{RENDERER_PATH.name} imports `re`; every field it renders is read from a key, "
        f"not recovered from a sentence"
    )


def _imports_re(source: str) -> bool:
    """Whether *source* imports the ``re`` module, by any spelling, anywhere."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import) and any(
            alias.name == "re" or alias.name.startswith("re.") for alias in node.names
        ):
            return True
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module == "re":
            return True
    return False


def test_the_re_import_guard_tells_re_from_registry():
    for caught in [
        "import re",
        "import re as _r",
        "from re import compile",
        "def f():\n import re",
    ]:
        assert _imports_re(caught), caught
    for allowed in [
        "import registry",
        "from otto import registry",
        "from otto.registry import resolved",
    ]:
        assert not _imports_re(allowed), allowed


def test_the_docs_build_renders_the_page_and_fails_when_the_renderer_does():
    """The page reaches a reader only because `docs/conf.py` runs the renderer.

    Hooked on `builder-inited` beside `_generate_docs_media`, for EVERY builder rather
    than html-only -- the toctree names the page, so the doctest builder `make docs`
    also runs has to find it on disk too. A non-zero exit RAISES, which is what makes
    §5's fail-on-undeclared a build failure and not a warning.
    """
    assert_conf_renders("scripts.render_support_matrix", "architecture/support-matrix.md")


def test_the_page_is_reachable_from_the_architecture_index():
    """A page no index names is built, warned about under `-W`, and reachable by URL only.

    In the OVERVIEW toctree beside `testing` and `quality-gates`, and deliberately NOT
    under `subsystems/`: the spec says "alongside the busybox-support page", but this
    matrix is cross-cutting -- nine surfaces spanning execution, transfer and timeouts
    over nine profiles -- and filing a cross-cutting reference under one area makes it less
    findable than it deserves.
    """
    index = (CHECKOUT_ROOT / "docs" / "architecture" / "index.rst").read_text(encoding="utf-8")
    entries = [line.strip() for line in index.splitlines()]
    assert "support-matrix" in entries, "no toctree entry, so the page is an orphan"
    overview = entries[
        entries.index(":caption: Overview") : entries.index(":caption: Design by area")
    ]
    assert "support-matrix" in overview, (
        "the page belongs in the Overview toctree beside testing and quality-gates, "
        "not among the per-area subsystem pages"
    )
    assert "subsystems/support-matrix" not in entries


def test_the_rendered_page_is_build_output_and_not_a_second_committed_copy():
    """Two copies of 54 verdicts, and the one that goes stale is the one nothing runs."""
    ignored = (CHECKOUT_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "docs/architecture/support-matrix.md" in [line.strip() for line in ignored]
    assert PAGE_PATH.relative_to(CHECKOUT_ROOT).as_posix() == "docs/architecture/support-matrix.md"


# --------------------------------------------------------------------------
# The narrowing prose, PINNED TO THE RULE IT DESCRIBES
# --------------------------------------------------------------------------
#
# A `not-observable` cell renders a hand-written clause from `VOICE` saying WHY a
# contract put those devices outside its own domain. Task 5 shipped those six
# clauses and recorded that nothing tied them to anything: if a contract's DOMAIN
# RULE changed, the page would keep publishing the old reason, and a reader could
# not tell -- the verdict, the device list and the probe beside it would all still
# be right.
#
# WHAT IS PINNED IS THE MECHANISM, NOT THE PROSE, and `tests/unit/test_docs_gap_sync.py`
# is the precedent rather than the model to copy: that file says in its own docstring
# that pinning paragraphs verbatim "would buy a copying ritual rather than a check --
# it would redden on a typo fix and stay green on a lie", and pins STRUCTURE instead.
# The equivalent here is that a clause may name only mechanisms its contract's
# `applicable_cell` mentions, and must name at least one identifier that predicate's
# BODY reads. Wording stays review's job.


def test_the_narrowing_prose_is_pinned_to_the_rule_it_describes(committed):
    """The control for every refusal below: today's clauses and rules DO agree.

    Without it a `narrowing_mismatch` that reported a problem unconditionally would
    satisfy all five refusals and prove nothing -- the same shape
    `test_the_renderer_agrees_with_the_committed_artifact` holds for `axes_mismatch`.
    """
    assert narrowing_mismatch(committed) == []


def test_the_narrowing_pin_examines_a_real_mechanism_on_every_narrowing_surface():
    """★ THE VACUITY CONTROL, because a pin over empty sets passes on any prose.

    Both checks in `narrowing_mismatch` are satisfied by a clause that names NOTHING
    if the surface has no domain rule, so a tree where nothing narrows would report
    green while pinning nothing at all. This asserts the inputs are real: the surfaces
    whose contract declares an `applicable_cell` each contribute at least one code span
    AND at least one identifier that predicate's body reads.
    """
    with_rules = {}
    for surface in SURFACES:
        rule = _domain_rule(CHECKOUT_ROOT / surface.contract.split("::")[0])
        if rule is not None:
            with_rules[surface.id] = rule
    narrowing = {
        "exec-signal-exit",
        "exec-isolated",
        "run-after-exec",
        "run-keeps-state",
        "exec-stdin",
        "exec-cancel",
        "exec-dry-run",
        "typed-input",
        "typed-input-bel",
        "transfer-roundtrip",
        "transfer-mode",
        "transfer-progress",
        "transfer-recursive",
        "transfer-concurrent",
        "transfer-missing-dir",
        "transfer-path-checksum",
        "transfer-path-space",
        "transfer-path-duplicate",
        "transfer-path-relative",
        "transfer-path-relative-user",
        "transfer-path-tilde",
        "transfer-path-named-home",
        "transfer-path-semicolon",
        "timeout",
        "frame-session",
        "frame-identity",
        "frame-app-shell",
        "frame-app-shell-borrowed",
        "login-frame",
        "answer-follow-up",
        "answer-traced-prior",
        "answer-traced-at-open",
        "answer-first-expect",
        "answer-backreference",
        "failure-long-exec",
        "failure-container-stop",
        "identity-command",
        "identity-command-root-refused",
        "identity-login",
        "identity-login-library",
        "identity-login-library-as-user",
        "identity-transfer",
        "identity-transfer-console-refused",
        "transfer-path-relative-user-console-refused",
        "put-placement",
    }
    assert set(with_rules) == narrowing, (
        f"the set of narrowing surfaces moved: {sorted(with_rules)}. That is not a "
        f"failure by itself, but every clause below has to be re-read against its new "
        f"rule rather than inherited"
    )
    for surface_id, rule in sorted(with_rules.items()):
        voice = VOICE[surface_id]
        spans = code_spans(voice.narrowed)
        assert spans, f"{surface_id}: its narrowing clause names no mechanism to pin"
        named = code_spans(f"{voice.narrowed} {voice.narrowed_detail}")
        assert named & rule.reads, (
            f"{surface_id}: nothing its prose names is read by the predicate's body"
        )


def test_a_rule_with_a_draw_is_read_from_both_its_functions():
    """A clause may name what ``applies`` reads or the draw ``applicable_cell`` adds, no more."""
    rule = _domain_rule(CHECKOUT_ROOT / "tests/conformance/test_answer_traced_contract.py")
    assert rule is not None
    assert {"trace_on_command", "in_answer_domain"} <= rule.reads
    assert all(name in rule.source for name in ("trace_on_command", "in_answer_domain"))
    assert "expects_read_twice_command" not in rule.source
    assert "resolved" not in rule.reads


@pytest.mark.parametrize(
    ("body", "read"),
    [
        ("applies(r) and in_answer_domain(r)", {"trace_on_command"}),
        ("in_answer_domain(r, drawn)", {"MEASURED_TOO"}),
        ("in_answer_domain(r)", set()),
    ],
)
def test_a_half_the_predicate_does_not_use_says_nothing_of_the_rule(tmp_path, body, read):
    """A check left behind in ``applies`` decides nothing once nothing calls it."""
    module = tmp_path / "test_x_contract.py"
    module.write_text(
        "def applies(r):\n    return r.trace_on_command\n\n"
        "def drawn(space, venue):\n    return MEASURED_TOO\n\n"
        f"def applicable_cell(r):\n    return {body}\n"
    )
    rule = _domain_rule(module)
    assert rule is not None
    assert rule.reads & {"trace_on_command", "MEASURED_TOO"} == read
    assert {name for name in ("trace_on_command", "MEASURED_TOO") if name in rule.source} == read


def test_a_clause_naming_a_mechanism_its_rule_does_not_is_refused(committed, monkeypatch):
    """★ THE DRIFT ITSELF: the page gives a reason the rule no longer gives.

    Injected on the PROSE side and not on the rule's, because a mutation of the
    contract would move the reference rather than the thing referred to -- the same
    reason `test_the_renderer_refuses_a_surface_the_tree_no_longer_declares` injects
    into the artifact.
    """
    drifted = dict(VOICE)
    drifted["transfer-mode"] = dataclasses.replace(
        VOICE["transfer-mode"],
        narrowed="otto's backend answers `supports_mode` False, so there is no mode to read",
    )
    monkeypatch.setattr("scripts.render_support_matrix.VOICE", drifted)
    problems = narrowing_mismatch(committed)
    assert any("transfer-mode" in problem and "supports_mode" in problem for problem in problems), (
        f"a clause naming a mechanism the rule never mentions was accepted: {problems}"
    )
    assert not any("timeout" in problem for problem in problems), (
        "the refusal is not scoped to the clause that drifted"
    )


def test_a_clause_that_names_no_mechanism_at_all_is_refused(committed, monkeypatch):
    """The vacuous clause, which check 1 alone accepts and this item exists to catch.

    "Every code span must appear in the rule" is trivially true of a clause with no
    code spans, so a reason rewritten into pure English would satisfy it while tying
    the page to nothing.
    """
    wordy = dict(VOICE)
    wordy["timeout"] = dataclasses.replace(
        VOICE["timeout"],
        narrowed="nothing on them can be made to take long enough to matter",
        narrowed_detail="",
    )
    monkeypatch.setattr("scripts.render_support_matrix.VOICE", wordy)
    problems = narrowing_mismatch(committed)
    assert any("timeout" in problem and "identifiers" in problem for problem in problems), (
        f"a clause tied to no identifier at all was accepted: {problems}"
    )


def test_a_clause_naming_only_the_predicates_own_argument_is_refused(committed, monkeypatch):
    """★ CAUGHT AS A GREEN MUTATION IN THIS TASK'S OWN GUARD, and repaired rather than shipped.

    `_domain_rule` subtracts the predicate's parameter names from what it reports the
    rule as READING. Removing that subtraction (mutation N8) left the whole suite
    green, because no clause happens to name `resolved` -- the narrowing was defensive
    and nothing could see it. So a clause that names ONLY the argument must be refused
    here: `resolved` really is in the predicate's source, so check 1 accepts it, and
    only the subtraction makes check 2 reject it.
    """
    argument_only = dict(VOICE)
    argument_only["timeout"] = dataclasses.replace(
        VOICE["timeout"],
        narrowed="the `resolved` cell offers nothing that can outlive a budget",
        narrowed_detail="",
    )
    monkeypatch.setattr("scripts.render_support_matrix.VOICE", argument_only)
    problems = narrowing_mismatch(committed)
    assert any("timeout" in problem and "identifiers" in problem for problem in problems), (
        f"a clause tied only to the predicate's own parameter was accepted: {problems}"
    )


def test_a_surface_whose_contract_narrows_nothing_may_not_give_a_reason(committed, monkeypatch):
    """MEASURED: `test_exec_contract.py` declares NO `applicable_cell` -- exec narrows nothing.

    So the three exec clauses can never be rendered, and a surface-specific reason
    there would describe an exclusion no run can produce. Task 5 shipped the generic
    sentence for all three; this is what keeps it generic.
    """
    invented = dict(VOICE)
    invented["exec-framing"] = dataclasses.replace(
        VOICE["exec-framing"],
        narrowed="their `remote_scratch` is `None`, so there is no output to frame",
    )
    monkeypatch.setattr("scripts.render_support_matrix.VOICE", invented)
    problems = narrowing_mismatch(committed)
    assert any(
        "exec-framing" in problem and "narrows nothing" in problem for problem in problems
    ), f"a reason was accepted from a contract with no domain rule: {problems}"


def test_a_not_observable_entry_under_a_contract_with_no_domain_rule_is_refused(committed):
    """The other direction, and it is a claim about the ARTIFACT rather than the prose.

    A `not_observable` entry says a contract excluded a device. `test_exec_contract.py`
    declares no `applicable_cell`, so nothing there can exclude anything -- an exec cell
    carrying one is a verdict no run could have produced, and the page would render a
    reason to go with it.
    """
    poisoned = copy.deepcopy(committed)
    cell = poisoned["cells"]["exec-exit-code"]["gnu"]
    cell["not_observable"] = [
        {
            "element": cell["observed_on"][0],
            "probed": "tests/conformance/test_exec_contract.py::applicable_cell(x)",
            "probe_result": "False",
            "venue": "bed",
            "as_of": cell["as_of"],
        }
    ]
    problems = narrowing_mismatch(poisoned)
    assert any("exec-exit-code" in problem and "gnu" in problem for problem in problems), (
        f"an exclusion under a contract that cannot exclude was accepted: {problems}"
    )
    assert not any(
        "exec-exit-code" in problem and "gnu" in problem
        for problem in narrowing_mismatch(committed)
    ), "the poison leaked into the real artifact"


def test_the_renderer_refuses_to_write_when_the_narrowing_came_loose(
    tmp_path, committed, monkeypatch
):
    """`main` must CALL the check, and Task 4b measured what an unguarded call is worth.

    Dropping `element_accounting_errors` from the collate step's `main` left the whole
    suite green (mutation M19), because the function was exercised directly everywhere
    and nothing asserted it was still wired. So this poisons ONLY the narrowing --
    `axes_mismatch` is asserted empty first -- and requires the real `main` to exit
    non-zero and write no page.
    """
    drifted = dict(VOICE)
    drifted["transfer-roundtrip"] = dataclasses.replace(
        VOICE["transfer-roundtrip"],
        narrowed="their `supports_mode` answer is False, so there is no roundtrip",
    )
    monkeypatch.setattr("scripts.render_support_matrix.VOICE", drifted)
    assert axes_mismatch(committed) == [], "the poison must violate ONLY the narrowing check"
    assert narrowing_mismatch(committed) != []

    matrix = tmp_path / "support_matrix.json"
    matrix.write_text(json.dumps(committed, indent=2) + "\n", encoding="utf-8")
    page = tmp_path / "support-matrix.md"
    assert render_main(["--matrix", str(matrix), "--page", str(page)]) == 1
    assert not page.exists(), "the page was written from prose that no longer matches its rule"


# --------------------------------------------------------------------------
# The promise follows the CELL'S OWN observable, never a per-surface constant
# --------------------------------------------------------------------------


def test_the_zephyr_mode_rows_do_not_promise_the_mode_they_refuse(committed):
    """★ THE DEFECT AS IT SHIPPED, pinned on the artifact that produced it.

    All three Zephyr `transfer-mode` cells are `measured-ok`, and every one stores an
    `observable` reading *"the pre-flight refusal `ConsoleFileTransfer` returns for a
    non-None mode -- aggregate and per file -- because it declares no permission
    model"*. MEASURED 2026-08-25, the page published *"**Yes.** You can put a file and
    have the permission mode you asked for land on it"* for all three: the answer
    column promising the exact opposite of what the cell one column over had stored,
    corrected only by an evidence bullet further down that a reader in a hurry never
    reaches.

    `Voice.capability` was a per-surface CONSTANT and `meaning()` composed the sentence
    from it, so **nothing in the 192 guards could relate the two**. Its injecting twin
    below keeps this alive if the bed ever stops drawing a Zephyr cell.
    """
    page = _page(committed)
    promise = "have the permission mode you asked for land on it"
    refusal = next(branch for branch in VOICE["transfer-mode"].branches if not branch.capability)
    zephyr = [profile["id"] for profile in committed["profiles"] if profile["id"].startswith("z")]
    assert zephyr, "no Zephyr profile in the artifact; this guard is vacuous"
    for profile_id in zephyr:
        cell = committed["cells"]["transfer-mode"][profile_id]
        assert "permission model" in cell["observable"], (
            f"transfer-mode x {profile_id} no longer stores the refusal observable; "
            f"this guard is describing a cell that has changed underneath it"
        )
        row = _row(page, "transfer-mode", profile_id)
        assert promise not in row, f"the row still promises a mode otto refuses: {row}"
        # ★ THE HEADLINE AND THE CLAUSE ARE READ OUT OF THE DECLARATION, not copied.
        # MEASURED as a GREEN mutation in this task's own new code: deleting
        # `promise.headline` from the sentence -- the bolded first thing a reader sees,
        # and the word that answers their question -- left every guard passing.
        assert refusal.headline, "the arm declares no headline; the assertion below is vacuous"
        assert refusal.instead, "the arm declares no clause; the assertion below is vacuous"
        assert f"| **{refusal.headline}** " in row, (
            f"the row loses the answer a reader came for: {row}"
        )
        assert refusal.instead[1:] in row, f"the row does not say what was watched instead: {row}"
        assert _grid_token(page, "transfer-mode", profile_id).startswith("refused"), (
            f"the grid publishes {_grid_token(page, 'transfer-mode', profile_id)!r} under "
            f"a column headed 'file mode' for a device on which otto refuses one"
        )


def test_a_cell_whose_contract_watched_a_refusal_never_renders_as_a_capability(committed):
    """The guard above reads the cells that HAVE a refusal; this one MAKES one.

    `transfer-mode` x `gnu` watches the mode `stat -c %a` reads back and legitimately
    promises it, so replacing its observable with the refusal the SAME contract writes
    on its other arm is a hostile condition INJECTED rather than inherited -- and the
    promise must vanish from the row and from the grid together. The `observable`
    itself must still be reproduced verbatim in the evidence, because it is evidence.
    """
    promise = VOICE["transfer-mode"].capability
    assert promise in _row(_page(committed), "transfer-mode", "gnu"), (
        "the control: the mode-reading arm really does promise the capability today"
    )
    refusal = committed["cells"]["transfer-mode"]["zephyr-2.7"]["observable"]

    injected = copy.deepcopy(committed)
    _watch(injected["cells"]["transfer-mode"]["gnu"], refusal)
    page = _page(injected)
    row = _row(page, "transfer-mode", "gnu")
    arm = next(branch for branch in VOICE["transfer-mode"].branches if not branch.capability)
    assert arm.headline, "the arm declares no headline; the assertions below are vacuous"
    assert arm.instead, "the arm declares no clause; the assertions below are vacuous"
    assert promise not in row, f"a refusal was published as the capability: {row}"
    assert "You can" not in row, f"a refusal was published as some other promise: {row}"
    assert f"| **{arm.headline}** " in row, f"the row loses its answer: {row}"
    assert arm.instead[1:] in row, f"the row loses what was watched instead: {row}"
    assert _grid_token(page, "transfer-mode", "gnu") == "refused", (
        f"the grid still says {_grid_token(page, 'transfer-mode', 'gnu')!r}"
    )
    assert refusal in _evidence_block(page, "transfer-mode", "gnu"), (
        "the observable is evidence and must still be reproduced verbatim"
    )


def test_a_recursive_cell_that_watched_the_refusal_never_renders_as_a_capability(committed):
    """The same pin for the OTHER branching surface, whose defect is still ahead of it.

    `transfer-recursive` landed with every cell `untested` -- the bed measures it later --
    so there is no row to read the way the Zephyr mode pin above reads a measured one,
    and a guard that waited for the measurement would be a guard
    that arrives after the defect it describes. The first bed run to draw an embedded
    cell stores the refusal arm's observable, and a page composing the promise from a
    per-surface constant would then publish *you can put a whole directory tree on the
    device* about a device otto refuses to walk a tree for -- `transfer-mode`'s shipped
    defect, one surface over.

    So the measured cell is BUILT rather than waited for, out of the same profile's real
    `transfer-roundtrip` cell -- a shape a run produced, not one this test invented --
    with only its nodeid, its control citations and its observable moved to this surface.
    Driven BOTH WAYS, because a page that promised nothing at all would satisfy the
    refusal half on its own.

    ★ WHAT THIS PIN DOES NOT PROVE, declared because the reader will otherwise assume it:
    that the contract EVER WRITES the refusal observable. That arm is selected by
    `isinstance(host, EmbeddedHost)`, and no hermetic cell is one -- `_FakeHost` above
    cannot become one -- so the refusal arm first executes on the maintainer's bed run.
    This guard pins the PAGE's half of the branch (an observable naming that arm may not
    render as the promise) and `promise_mismatch` pins the marker to the contract's own
    source, so a reworded arm reddens; what stays unexercised until the bed is the
    contract writing it. `transfer-mode` has no such gap: its arms turn on
    `supports_mode`, a capability answer a fake backend can give, so its refusal is driven
    hermetically. Closing this one means a fakeable capability answer for recursion in
    `src/`, which is a product change rather than a test one.
    """
    voice = VOICE["transfer-recursive"]
    promising = next(branch for branch in voice.branches if branch.capability)
    arm = next(branch for branch in voice.branches if not branch.capability)
    assert arm.headline, "the arm declares no headline; the assertions below are vacuous"
    assert arm.instead, "the arm declares no clause; the assertions below are vacuous"

    control = positive_control_for("transfer-recursive")
    donor = copy.deepcopy(committed["cells"]["transfer-roundtrip"]["zephyr-3.7"])
    assert donor["status"] == "measured-ok", (
        "the donor cell is no longer a measured pass; this guard is describing a cell "
        "that has changed underneath it"
    )
    donor["nodeid"] = next(s.contract for s in SURFACES if s.id == "transfer-recursive")
    for entry in donor["observed_cells"]:
        if "positive_control" in entry:
            entry["positive_control"] = f"{control}[{entry['cell_label']}]"

    for observable, promised in (
        (f"the NotImplementedError EmbeddedHost {arm.marker}", False),
        (f"the bytes, nesting and empty directory {promising.marker} over `console`", True),
    ):
        injected = copy.deepcopy(committed)
        cell = copy.deepcopy(donor)
        _watch(cell, observable)
        injected["cells"]["transfer-recursive"]["zephyr-3.7"] = cell
        page = _page(injected)
        row = _row(page, "transfer-recursive", "zephyr-3.7")
        assert (promising.capability in row) is promised, (
            f"an observable naming {observable!r} renders "
            f"{'without' if promised else 'as'} the capability: {row}"
        )
        assert observable in _evidence_block(page, "transfer-recursive", "zephyr-3.7"), (
            "the observable is evidence and must still be reproduced verbatim"
        )
        if promised:
            continue
        assert "You can" not in row, f"a refusal was published as some other promise: {row}"
        assert f"| **{arm.headline}** " in row, f"the row loses its answer: {row}"
        assert arm.instead[1:] in row, f"the row loses what was watched instead: {row}"
        # `startswith`, like the Zephyr mode pin's: the donor is a two-of-four profile,
        # so the grid rightly qualifies the word with the devices it rests on.
        assert _grid_token(page, "transfer-recursive", "zephyr-3.7").startswith("refused"), (
            f"the grid still says "
            f"{_grid_token(page, 'transfer-recursive', 'zephyr-3.7')!r} for a cell "
            f"whose row says otto refused"
        )


def test_a_cell_whose_observable_matches_no_declared_arm_promises_nothing(committed):
    """FAIL CLOSED. An observable this page cannot place must not fall back to the promise.

    That fallback is the defect itself: a sentence published about a cell nobody had
    checked. `promise_mismatch` reports the same cell so `make docs` fails on it, and
    this asserts what the page says if one reaches it anyway -- which it can, because
    the renderer runs over whatever the artifact holds and validates nothing.

    ★★★ BOTH SIDES OF `!= 1`, because the rule is "zero arms, OR TWO" and the two
    halves are not the same code. `promise_mismatch` has a guard for each
    (`...matches_no_arm_fails_the_build` / `...matches_two_arms_fails_the_build`);
    `promise_of` had one only for zero. MEASURED 2026-08-25: relaxing `len(matched)
    != 1` to `len(matched) < 1` left all 215 guards passing, and a cell matching BOTH
    arms was then published under `matched[0]` -- the CAPABILITY arm, so a cell the
    page has just admitted it cannot place promises the thing. Markers that stop
    discriminating is precisely the drift the arm design is exposed to, so the state
    it lands in is the one that must not promise.
    """
    unplaceable = {
        "none": "something nobody described",
        "both": " ".join(branch.marker for branch in VOICE["transfer-mode"].branches),
    }
    for shape, observable in unplaceable.items():
        matched = [b for b in VOICE["transfer-mode"].branches if b.marker in observable]
        assert len(matched) == (0 if shape == "none" else 2), (
            f"the {shape!r} observable matches {len(matched)} arms; this case is vacuous"
        )
        injected = copy.deepcopy(committed)
        _watch(injected["cells"]["transfer-mode"]["gnu"], observable)
        page = _page(injected)
        row = _row(page, "transfer-mode", "gnu")
        assert VOICE["transfer-mode"].capability not in row, (
            f"an observable matching {shape} of the arms fell back to the promise: {row}"
        )
        assert "You can" not in row, f"promised something anyway ({shape}): {row}"
        # ★ THE EXPECTATION IS READ FROM THE THING UNDER TEST, so its emptiness is
        # asserted separately. MEASURED as a GREEN mutation: blanking `_UNINTERPRETED`'s
        # headline satisfied `f"| **{_UNINTERPRETED.headline}** " in row` on both sides
        # at once, and the page published a bold nothing. VOICE's own arms are covered
        # by `promise_mismatch`'s completeness check; this constant is covered by
        # nothing else.
        blank = "the fallback says nothing, so a cell this page cannot place publishes a blank row"
        assert _UNINTERPRETED.headline, blank
        assert _UNINTERPRETED.instead, blank
        assert _UNINTERPRETED.grid_word, blank
        assert _grid_token(page, "transfer-mode", "gnu") == _UNINTERPRETED.grid_word
        # Read out of the declaration, for the reason the refusal arm's twin records: a
        # replacement sentence that can be deleted without a guard noticing is not a
        # replacement, and MEASURED this happened twice in this task's own new code.
        assert f"| **{_UNINTERPRETED.headline}** " in row, f"the row says nothing at all: {row}"
        assert _UNINTERPRETED.instead[1:] in row, f"the row does not say why: {row}"


def test_a_measured_cell_that_declares_no_observable_promises_nothing(committed):
    """★★★ THE FAIL-OPEN ARM, AND IT RESURRECTED THE ORIGINAL BLOCKING DEFECT.

    `promise_of`'s no-observable arm was recorded as "unreachable for a measured cell,
    so harmless": the schema requires `observable` on both `measured-*` states, so a
    collated artifact cannot hold one. But the renderer runs from `docs/conf.py` over
    whatever `schemas/support_matrix.json` holds and VALIDATES NOTHING, so the field is
    exactly one hand-edit away from absent -- and MEASURED 2026-08-25 on the untouched
    tree, deleting it from `transfer-mode` x `zephyr-2.7` published *"**Yes.** You can
    put a file and have the permission mode you asked for land on it"* about the device
    whose contract watched otto REFUSE one, with a `works` in the grid. That is blocker
    1 verbatim, restored by removing a key, and `promise_mismatch` answered `[]`.

    "Unreachable, therefore harmless" was the wrong reading twice over: unreachable
    from the COLLATOR is not unreachable from the RENDERER, and an arm reached only by
    a hand-edit is reached exactly when someone is editing by hand.
    """
    injected = copy.deepcopy(committed)
    cell = injected["cells"]["transfer-mode"]["zephyr-2.7"]
    assert cell["status"] == "measured-ok", (
        f"zephyr-2.7 is {cell['status']!r}; this guard needs a MEASURED cell to strip"
    )
    assert cell.pop("observable", None), "the cell declares no observable; this guard is vacuous"
    page = _page(injected)
    row = _row(page, "transfer-mode", "zephyr-2.7")
    assert VOICE["transfer-mode"].capability not in row, (
        f"a cell that says nothing about what it watched published the promise: {row}"
    )
    assert "You can" not in row, f"it promised something anyway: {row}"
    assert f"| **{_UNINTERPRETED.headline}** " in row, f"the row says nothing at all: {row}"
    assert _grid_token(page, "transfer-mode", "zephyr-2.7") == _UNINTERPRETED.grid_word


def test_a_measured_cell_that_declares_no_observable_fails_the_build(committed):
    """The other half, and the half that stops `make docs` rather than degrading a row.

    `promise_mismatch`'s per-cell check walked PAST a cell with no observable, which is
    what made the missing field the one way past both defences at once. MEASURED as the
    green pair above: the row promised, and the checker reported nothing.
    """
    injected = copy.deepcopy(committed)
    assert injected["cells"]["transfer-mode"]["zephyr-2.7"].pop("observable", None), "vacuous"
    problems = promise_mismatch(injected)
    assert any(
        "declares no observable" in problem and "zephyr-2.7" in problem for problem in problems
    ), problems


def test_a_cell_nothing_has_watched_yet_still_describes_the_promise(committed):
    """THE ACCEPT-CONTROL for both guards above: the fail-closed discriminates by STATE.

    Without it, a `promise_of` that answered `_UNINTERPRETED` for every missing
    observable would satisfy both, and every `untested` row on a branched surface would
    lose the sentence that is its whole point -- *"no run has yet asked whether you can
    ..."*, which is true of the surface whichever arm a future run would take. The
    branched surface has no such cell in today's artifact, so this makes one.
    """
    assert VOICE["transfer-mode"].branches, "transfer-mode is unbranched; this guard is vacuous"
    for status in sorted(_UNWATCHED_STATES):
        injected = copy.deepcopy(committed)
        injected["cells"]["transfer-mode"]["zephyr-2.7"] = {"status": status}
        assert promise_of("transfer-mode", injected["cells"]["transfer-mode"]["zephyr-2.7"]) == (
            Promise(capability=VOICE["transfer-mode"].capability)
        ), f"a {status!r} cell lost the promise it is waiting on"
        assert promise_mismatch(injected) == [], (
            f"a {status!r} cell declares no observable BY DESIGN and must not fail the build"
        )


def test_a_surface_with_one_observable_still_promises_it(committed):
    """The accept-control for all of the above: most surfaces are unbranched (the count is
    pinned below).

    Without it, a `promise_of` that answered "no promise" for everything would satisfy
    every refusal above and publish a page that promises nothing at all.
    """
    page = _page(committed)
    unbranched = [surface.id for surface in SURFACES if not VOICE[surface.id].branches]
    assert len(unbranched) == 46, f"the tree's branching surfaces have changed: {unbranched}"
    for surface_id in unbranched:
        cell = committed["cells"][surface_id]["gnu"]
        assert promise_of(surface_id, cell).capability == VOICE[surface_id].capability
    row = _row(page, "exec-exit-code", "gnu")
    assert "**Yes.** You can run a command and trust the exit code" in row, row


# --------------------------------------------------------------------------
# ... and the arms are pinned to the contracts that write them
# --------------------------------------------------------------------------


def test_the_promise_arms_agree_with_the_contracts_today(committed):
    """The control for every refusal below: today's VOICE and artifact DO agree."""
    assert promise_mismatch(committed) == []


def test_an_arm_the_contract_no_longer_writes_is_refused(committed, monkeypatch):
    """The marker is the ONE question this file asks of an observable, so it is pinned.

    Reword the contract's refusal arm without rewording this file and every Zephyr cell
    silently returns to the promise otto refuses -- the exact defect, restored by a
    typo. It must fail the build instead.

    ★ POKED ON EVERY ARM, NOT JUST THE REFUSAL. MEASURED 2026-08-25: narrowing the
    check to `if not branch.capability and branch.marker not in source:` left all 212
    guards passing, because this guard drifted only `branches[1]`. The CAPABILITY arm's
    marker is pinned for the same reason and the drift is symmetric -- a reworded
    `put(mode=` clause sends every `gnu` cell to whichever arm still matches, which is
    the refusal, and the page tells four working devices they are refused. Check 4
    catches it once the bed regenerates the artifact; the pin is what catches it at the
    edit. So the loop below poisons each arm in turn and requires a report for each.
    """
    voice = VOICE["transfer-mode"]
    assert len(voice.branches) == 2, "the arms have changed; the loop below is describing two"
    rewordings = ("no longer written by the contract", "because it has no permissions")
    for index, replacement in enumerate(rewordings):
        drifted = dict(VOICE)
        branches = list(voice.branches)
        branches[index] = dataclasses.replace(branches[index], marker=replacement)
        drifted["transfer-mode"] = dataclasses.replace(voice, branches=tuple(branches))
        monkeypatch.setattr("scripts.render_support_matrix.VOICE", drifted)
        assert axes_mismatch(committed) == [], "the poison must violate ONLY the promise check"
        assert narrowing_mismatch(committed) == [], "the poison must violate ONLY the promise check"
        problems = promise_mismatch(committed)
        pinned = [p for p in problems if "no longer writes" in p and replacement in p]
        assert pinned, (
            f"arm {index} was reworded to {replacement!r} and the pin said nothing: {problems}"
        )


def test_an_arm_that_declares_both_a_capability_and_a_refusal_is_refused(committed, monkeypatch):
    """A cell licenses one or the other, and an arm claiming both means neither is checked."""
    voice = VOICE["transfer-mode"]
    drifted = dict(VOICE)
    drifted["transfer-mode"] = dataclasses.replace(
        voice,
        branches=(
            dataclasses.replace(voice.branches[0], grid_word="works", instead="and also refuses"),
            voice.branches[1],
        ),
    )
    monkeypatch.setattr("scripts.render_support_matrix.VOICE", drifted)
    problems = promise_mismatch(committed)
    assert any("capability AND a refusal" in problem for problem in problems), problems


def test_a_refusal_arm_missing_its_grid_word_is_refused(committed, monkeypatch):
    """Half a refusal arm renders an empty bold lead or a blank grid cell.

    That is this item's signature defect one level down -- a missing entry that looks
    like a passing one -- so the incompleteness is reported rather than rendered.
    """
    voice = VOICE["transfer-mode"]
    drifted = dict(VOICE)
    drifted["transfer-mode"] = dataclasses.replace(
        voice,
        branches=(voice.branches[0], dataclasses.replace(voice.branches[1], grid_word="")),
    )
    monkeypatch.setattr("scripts.render_support_matrix.VOICE", drifted)
    problems = promise_mismatch(committed)
    assert any("incomplete" in problem for problem in problems), problems


def test_an_arms_prose_naming_a_mechanism_the_contract_does_not_is_refused(committed, monkeypatch):
    """`narrowing_mismatch`'s rule, applied to the other piece of hand-written prose.

    The page may not tell a reader about a mechanism the contract does not mention.
    """
    voice = VOICE["transfer-mode"]
    drifted = dict(VOICE)
    drifted["transfer-mode"] = dataclasses.replace(
        voice,
        branches=(
            voice.branches[0],
            dataclasses.replace(
                voice.branches[1],
                instead="its backend answers `supports_permissions` False, so `put` refuses",
            ),
        ),
    )
    monkeypatch.setattr("scripts.render_support_matrix.VOICE", drifted)
    problems = promise_mismatch(committed)
    assert any("supports_permissions" in problem for problem in problems), problems


def test_a_cell_whose_observable_matches_no_arm_fails_the_build(committed):
    """A contract that grew an arm nobody described must stop the docs build.

    Not be published under whichever promise happened to match first, and not be
    published under none of them silently either: the page degrading and the build
    failing are two different obligations and this item has been bitten by having only
    the first.
    """
    injected = copy.deepcopy(committed)
    _watch(injected["cells"]["transfer-mode"]["gnu"], "an arm nobody described")
    problems = promise_mismatch(injected)
    assert any("matches 0 of the 2 observables" in problem for problem in problems), problems


def test_a_cell_whose_observable_matches_two_arms_fails_the_build(committed):
    """Markers that do not discriminate are as bad as a marker that matches nothing."""
    injected = copy.deepcopy(committed)
    both = " ".join(branch.marker for branch in VOICE["transfer-mode"].branches)
    _watch(injected["cells"]["transfer-mode"]["gnu"], both)
    problems = promise_mismatch(injected)
    assert any("matches 2 of the 2 observables" in problem for problem in problems), problems


@pytest.mark.parametrize(
    ("observable", "arm"),
    [
        ("terminal unset: a terminal", 0),
        ("terminal unset: no terminal", 1),
        ("terminal unset: answered", 2),
        ("terminal=True: a terminal", 3),
        ("terminal=True: answered", 4),
        ("terminal=True: refused by name", 5),
        ("terminal=False: no terminal", 6),
        ("terminal=False: refused by name", 7),
    ],
)
def test_each_terminal_switch_observable_lands_on_exactly_one_arm(observable, arm):
    """Every observable an item can note lands on one arm, and no arm is left over.

    Through `_arm_matching`, the one placement the page and `promise_mismatch` use, so
    a marker that stopped discriminating (or started naming the unset mode) reddens here
    before a re-measured cell fails the docs build.
    """
    voice = VOICE["terminal-switch"]
    assert observable in _terminal_contract.SEEN
    assert len(_terminal_contract.SEEN) == 8, "an observable was added; place it above"
    assert len(voice.branches) == 8
    matched = [branch for branch in voice.branches if branch.marker in observable]
    assert matched == [voice.branches[arm]], (observable, [b.marker for b in matched])
    assert _arm_matching(voice, observable) is voice.branches[arm]


def test_the_renderer_refuses_to_write_when_a_promise_came_loose(tmp_path, committed, monkeypatch):
    """`main` must CALL the check, and this item has measured three times what that is worth.

    `element_accounting_errors` (Task 4b), `positive_control_errors` (Task 6b) and
    `cell_outcome_errors` all ran in production with nothing asserting they were still
    wired. So this poisons ONLY the promise check -- `axes_mismatch` and
    `narrowing_mismatch` are asserted empty first -- and requires the real `main` to
    exit non-zero and write no page.
    """
    voice = VOICE["transfer-mode"]
    drifted = dict(VOICE)
    drifted["transfer-mode"] = dataclasses.replace(
        voice,
        branches=(
            voice.branches[0],
            dataclasses.replace(voice.branches[1], marker="an arm this contract never writes"),
        ),
    )
    monkeypatch.setattr("scripts.render_support_matrix.VOICE", drifted)
    assert axes_mismatch(committed) == [], "the poison must violate ONLY the promise check"
    assert narrowing_mismatch(committed) == [], "the poison must violate ONLY the promise check"
    assert promise_mismatch(committed) != []

    matrix = tmp_path / "support_matrix.json"
    matrix.write_text(json.dumps(committed, indent=2) + "\n", encoding="utf-8")
    page = tmp_path / "support-matrix.md"
    assert render_main(["--matrix", str(matrix), "--page", str(page)]) == 1
    assert not page.exists(), "the page was written from a promise nothing backs"


# --------------------------------------------------------------------------
# The grid's OTHER axis: how much of the profile a word stands for
# --------------------------------------------------------------------------


def test_a_grid_word_never_covers_a_profile_the_verdict_does_not(committed):
    """★ THE COVERAGE AXIS OF THE GRID, which nothing held.

    `test_a_cell_whose_drawn_cells_disagreed_never_renders_as_one_answer` holds the
    grid token honest on the TRANSPORT axis. Nothing held it on this one: MEASURED
    2026-08-25, replacing `grid_token`'s `partial` with `""` left **all 192 guards
    passing** while the grid published a bare `works` for `zephyr-3.7` x `transfer`
    (which rests on 2 of that profile's 4 devices) and for `zephyr-4.4` x `transfer`
    (1 of 2) -- against a legend on this very page defining `works` as *"every drawn
    cell passed, **on every device in the profile**"*.

    INJECTED on cells that are whole today, and on all three shapes the suffix can
    ride: a green cell, a red one, and one whose routes disagreed. Today's artifact
    happening to contain a partial cell is what let the hole stay open, so this guard
    makes its own.

    ★★★ AND ON BOTH REASONS A CELL CAN BE PARTIAL, which is the THIRD hole and the same
    mistake in its other direction. `partial` fires on `not_observable OR unaccounted`,
    and the injections here produce only the second -- while EVERY partial cell on the
    committed page is the first, with `unaccounted` empty on all four. MEASURED
    2026-08-25: narrowing the predicate to `if not coverage.unaccounted` left all 215
    guards passing AND degraded the shipped page, `zephyr-3.7` x `transfer-mode` falling
    from `refused (2 of 4)` to a bare `refused`. A guard that injects the shape the page
    does not use and skips the one it does is a guard aimed one cell over, so the
    remainder is now an axis too, and the committed tokens are pinned outright below.

    ★★★ AND ON ALL THREE PROMISE ARMS, WHICH IS THE SECOND HOLE AND IT WAS INSIDE THE
    FIX FOR THE FIRST. `grid_token` composes `{word}{partial}` at FIVE returns, and
    they do not share a code path: the `capability` returns are reached only after the
    `not promise.capability` return above them. The first version of this guard injected
    on `exec-exit-code`, an UNBRANCHED surface that can only take a capability arm, so
    the refusal return was covered by nothing here -- MEASURED 2026-08-25, replacing
    just `f"{promise.grid_word}{partial}"` with `promise.grid_word` left **all 212
    guards passing**, and the committed page would then publish a bare `refused` for
    `zephyr-3.7` (2 of 4 devices) beside a `works (2 of 4)` in the next column: a
    profile-wide refusal claimed from two devices out of four. A green subset of the
    very mutation this guard was written for. So the arm is now an axis of the loop,
    driven by injecting the observable that selects it.
    """
    whole = cell_coverage(committed, "exec-exit-code", "gnu")
    assert whole.observed_on == whole.elements, (
        "exec-exit-code x gnu is no longer whole; this guard has nothing to make partial"
    )
    assert _grid_token(_page(committed), "exec-exit-code", "gnu") == "works", (
        "the control: a whole cell publishes the bare word"
    )
    mode = cell_coverage(committed, "transfer-mode", "gnu")
    assert mode.observed_on == mode.elements, (
        "transfer-mode x gnu is no longer whole; the refusal arm has nothing to make partial"
    )

    def _partial(
        surface_id: str,
        shape: str,
        observable: "str | None" = None,
        remainder: str = "unaccounted",
    ) -> dict:
        injected = copy.deepcopy(committed)
        cell = injected["cells"][surface_id]["gnu"]
        if observable is not None:
            _watch(cell, observable)
        dropped = cell["observed_on"][-1]
        cell["observed_on"] = cell["observed_on"][:-1]
        cell["observed_cells"] = [e for e in cell["observed_cells"] if e["element"] != dropped]
        if remainder == "not-observable":
            # The dropped device stops being "nobody has looked" and becomes "there is
            # nothing here to look at" -- the SAME arithmetic, the other disjunct, and
            # the only one the committed page actually exercises.
            module = next(s.contract for s in SURFACES if s.id == surface_id).split("::")[0]
            cell["not_observable"].append(
                {
                    "element": dropped,
                    "probed": f"{module}::applicable_cell(injected, for this guard)",
                    "probe_result": "False -- injected, for this guard",
                }
            )
        if shape != "measured-ok":
            cell["status"] = "measured-broken"
            cell["failure_summary"] = "injected, for this guard"
            cell.pop("positive_control", None)
            failing = cell["observed_cells"] if shape == "broken" else cell["observed_cells"][:1]
            for entry in failing:
                entry["outcome"] = "xfailed"
                entry.pop("positive_control", None)
        return injected

    remainders = ("unaccounted", "not-observable")
    for shape in ("measured-ok", "broken", "mixed"):
        for remainder in remainders:
            injected = _partial("exec-exit-code", shape, remainder=remainder)
            token = _grid_token(_page(injected), "exec-exit-code", "gnu")
            assert token.endswith(" (3 of 4)"), (
                f"the grid publishes {token!r} for a {shape} verdict resting on 3 of the "
                f"profile's 4 devices, the fourth being {remainder!r} -- one word "
                f"standing for a whole profile it does not cover"
            )

    # ★ THE ARM AXIS. `transfer-mode` x `gnu` really is measured against the mode it
    # reads back, so BOTH no-capability arms are hostile conditions INJECTED here and
    # not inherited from an artifact that happens to hold one. The expected word is
    # read from the declaration rather than typed, for the reason the refusal guards
    # upstream record: a word this guard spells itself is a word a rename can silently
    # part from. `_page` renders whatever it is handed, so the uninterpreted arm --
    # which `promise_mismatch` refuses at build time -- is still reachable to assert on.
    refusal = next(branch for branch in VOICE["transfer-mode"].branches if not branch.capability)
    refusing = committed["cells"]["transfer-mode"]["zephyr-2.7"]["observable"]
    assert refusal.marker in refusing, (
        "the injected observable no longer selects the refusal arm; this guard is vacuous"
    )
    arms = {
        refusal.grid_word: refusing,
        _UNINTERPRETED.grid_word: "something nobody described",
    }
    assert len(arms) == 2, "the two no-capability arms print the same word; this guard is vacuous"
    for word, observable in arms.items():
        assert word, "the arm declares no grid word; the assertions below are vacuous"
        for shape in ("measured-ok", "broken", "mixed"):
            for remainder in remainders:
                injected = _partial("transfer-mode", shape, observable, remainder)
                token = _grid_token(_page(injected), "transfer-mode", "gnu")
                assert token == f"{word} (3 of 4)", (
                    f"the grid publishes {token!r} for a {shape} cell whose contract "
                    f"watched {word!r} on 3 of the profile's 4 devices, the fourth being "
                    f"{remainder!r} -- one word standing for a whole profile it does not "
                    f"cover, and it reads WORSE than the `works` case: a refusal claimed "
                    f"profile-wide from a subset tells a reader their device is refused "
                    f"when nothing measured it"
                )

    # ★★★ AND THE FIFTH RETURN, WHICH THE THREE SHAPES ABOVE CANNOT REACH. The
    # per-transport word -- `` `shell` only `` -- is chosen only when `split.varying`
    # holds exactly ONE axis, and every cell wide enough to be made partial by dropping
    # a device varies on the element axis too, so `_partial` above always lands on
    # `partly broken`. MEASURED 2026-08-25: deleting `{partial}` from THAT return alone
    # left all 215 guards passing, including the four cases above.
    #
    # It is the shape every BusyBox row is ONE lab change away from -- today those
    # profiles hold a single device, so the suffix is empty and the hole cannot be seen
    # on the committed page. The day the bed gains a second guest at that version, a
    # bare `` `shell` only `` would tell a reader `shell` carries their file on a
    # device no run has drawn at all. So the guard builds that cell rather than waiting
    # for the lab to: `gnu` x `transfer-roundtrip` is narrowed to ONE device and ONE
    # terminal, which leaves `transfer` the only axis that varies and puts the verdict
    # on 1 of the profile's 4 devices at the same time.
    narrowed = copy.deepcopy(committed)
    cell = narrowed["cells"]["transfer-roundtrip"]["gnu"]
    kept = [e for e in cell["observed_cells"] if e["element"] == "test1" and e["term"] == "ssh"]
    assert len({e["transfer"] for e in kept}) > 1, (
        "test1 over ssh no longer spans two transports; there is no per-transport word to make"
    )
    survivor = min(e["transfer"] for e in kept)
    cell["observed_on"] = ["test1"]
    cell["observed_cells"] = kept
    cell["status"] = "measured-broken"
    cell["failure_summary"] = "injected, for this guard"
    cell.pop("positive_control", None)
    for entry in kept:
        if entry["transfer"] != survivor:
            entry["outcome"] = "xfailed"
            entry.pop("positive_control", None)
    token = _grid_token(_page(narrowed), "transfer-roundtrip", "gnu")
    assert token == f"`{survivor}` only (1 of 4)", (
        f"the grid publishes {token!r} for a per-transport verdict resting on 1 of the "
        f"profile's 4 devices -- the transport word is the most specific thing in the "
        f"grid, and a reader who trusts it reads it as true of their whole profile"
    )

    # ★ AND THE SHIPPED CELLS, PINNED RATHER THAN DESCRIBED. Everything above is
    # injection, which is what keeps the guard alive when the lab changes; this is what
    # keeps it honest about the page that goes out today. Every partial cell the
    # artifact holds is `not_observable`-shaped, and its suffix is derived arithmetic
    # over fields, so pinning the rendered string is a check on the whole chain and not
    # a restatement of it. A cell that stops being partial is a CHANGED grid, so it
    # belongs in a diff rather than in an `if`.
    page = _page(committed)
    for surface_id, profile_id, count in (
        ("transfer-roundtrip", "zephyr-3.7", "(2 of 4)"),
        ("transfer-roundtrip", "zephyr-4.4", "(1 of 2)"),
        ("transfer-mode", "zephyr-3.7", "(2 of 4)"),
        ("transfer-mode", "zephyr-4.4", "(1 of 2)"),
    ):
        shipped = cell_coverage(committed, surface_id, profile_id)
        drifted = (
            f"{surface_id} x {profile_id} is no longer the not-observable-shaped partial "
            f"cell this pin was written for: not_observable={shipped.not_observable}, "
            f"unaccounted={shipped.unaccounted}"
        )
        assert shipped.not_observable, drifted
        assert not shipped.unaccounted, drifted
        token = _grid_token(page, surface_id, profile_id)
        assert token.endswith(f" {count}"), (
            f"the committed page publishes {token!r} for {surface_id} x {profile_id}, a "
            f"verdict that rests on {len(shipped.observed_on)} of the profile's "
            f"{len(shipped.elements)} devices because the rest cannot express the "
            f"observable -- this is the shipped grid, not an injected one"
        )


def test_the_grid_legend_explains_every_word_the_grid_can_print(committed):
    """A token a reader meets with no entry in the key is a word they have to guess at.

    Both new words -- `refused` and the `(k of n)` suffix, which stopped being a
    `works`-only thing when a refusal could carry it -- arrived with this task, and an
    unexplained token in the one table people read first is a worse defect than the
    sentence it replaced.
    """
    page = _page(committed)
    legend = page[page.index("\n`works`\n") : page.index("## The profiles")]
    keys = {
        "works": "`works`",
        "broken": "`broken`",
        "partly broken": "`partly broken`",
        "refused": "`refused`",
        "varies": "`varies`",
        "not interpreted": "`not interpreted`",
        "not observable": "`not observable`",
        "untested": "`untested`",
    }
    seen = set()
    for surface in SURFACES:
        for profile in committed["profiles"]:
            token = _grid_token(page, surface.id, profile["id"])
            word = token.split(" (")[0]
            key = keys.get(word, "`` `x` only ``" if word.endswith(" only") else None)
            assert key is not None, (
                f"the grid prints {word!r}, which this guard has no legend key for -- "
                f"a new token needs an entry in the page's key and a line here"
            )
            assert f"\n{key}\n:" in legend, (
                f"the grid prints {word!r} and the legend never says what it means"
            )
            seen.add(key)
            if token != word:
                assert "\n`(k of n)`\n:" in legend, (
                    f"the grid prints the suffix in {token!r} and the legend does not explain it"
                )
    assert len(seen) > 1, "the grid prints one word only; this guard is vacuous"


# --------------------------------------------------------------------------
# Counting, and the grammar of counting
# --------------------------------------------------------------------------


def test_the_registered_gap_tally_counts_only_the_failures_the_suite_predicted(committed):
    """★ THE ROW IS GUARDED; THE SECTION'S COUNT WAS NOT.

    MEASURED 2026-08-25: replacing `_registered_gaps_section`'s `predicted` with
    `list(broken)` left all 192 guards passing, and the page would then say *"10 of them
    failed in a way the suite predicted"* with a surprise failure among them -- the one
    sentence on the page that tells a reader none of this is news. Cardinality
    blindness: the count can only diverge in a state no guard injected, so this injects
    one.

    THE BROKEN CELLS ARE INJECTED, so the tally holds whatever the committed artifact
    carries; the artifact's own broken cells are counted on both sides below. TWO
    cells are put in rather than one, so the divergence
    this is about (2 against 1) is a real difference between two counts and not the
    difference between one and nothing.
    """
    broken = [_NC_SPLIT_AT, ("transfer-mode", "busybox-1.16.1")]
    base = _with_the_nc_split(committed, *broken)
    # THE ARTIFACT MAY ALREADY HOLD BROKEN CELLS OF ITS OWN. They are
    # counted into both sides rather than assumed away, and each must be predicted, or
    # the control below would be asserting a count this test never set up.
    already = [
        cell for _, _, cell, _ in _cells(committed) if cell.get("status") == "measured-broken"
    ]
    assert all(
        entry["outcome"] != "failed" for cell in already for entry in cell["observed_cells"]
    ), "the artifact holds a failure nothing predicted; this control no longer isolates one"
    total = len(broken) + len(already)

    def _tally(matrix: dict) -> str:
        page = _page(matrix)
        return next(
            line for line in page.splitlines() if "of these cells read `measured-broken`" in line
        )

    assert _tally(base) == (
        f"{total} of these cells read `measured-broken`, and **{total} of them"
    ), "the control: every broken cell here is a strict xfail, so the two counts agree"

    injected = copy.deepcopy(base)
    surprise = injected["cells"][broken[0][0]][broken[0][1]]
    entry = next(e for e in surprise["observed_cells"] if e["outcome"] == "xfailed")
    entry["outcome"] = "failed"
    assert _tally(injected) == (
        f"{total} of these cells read `measured-broken`, and **{total - 1} of them"
    ), "a failure nothing predicted was counted as one the suite did"


def test_no_row_counts_a_single_drawn_cell_in_the_plural(committed):
    """ "every one of the 1 drawn cells passed" -- visible on every single-route row.

    `zephyr-2.7` and `zephyr-4.4` draw one cell per device, so this was not a corner:
    it was a third of the page. Task 6b fixed exactly this class one clause over, in
    the control citation, and left these two. Asserted BOTH ways -- the singular is
    present where it belongs, and the plural-of-one appears nowhere -- because a
    renderer that dropped the count entirely would satisfy only the second.
    """
    page = _page(committed)
    for wrong in (" 1 drawn cells", "all 1 "):
        assert wrong not in page, f"the page counts one thing in the plural: {wrong!r}"
    # THE PLURAL NOUN OVER ONE NAMED CELL, and only that: `the drawn cells` followed by a
    # list (`a`, `b` and `c`) is right, and since 2026-09-24 the artifact prints one, so a
    # bare substring would forbid the correct plural along with the wrong one.
    one_named = re.search(r"the drawn cells `[^`]+`(?!,| and )", page)
    assert one_named is None, f"the page counts one thing in the plural: {one_named[0]!r}"

    single = [
        (surface_id, profile_id)
        for surface_id, profile_id, cell, _ in _cells(committed)
        if len(cell.get("observed_cells", [])) == 1
    ]
    assert single, "no single-route cell in the artifact; this guard is vacuous"
    surface_id, profile_id = single[0]
    assert "its only drawn cell" in _row(page, surface_id, profile_id)
    assert "*Drawn cells:* the only one" in _evidence_block(page, surface_id, profile_id)


def test_a_multi_route_cell_reduced_to_one_route_is_still_counted_in_the_singular(committed):
    """The guard above inherits its single-route cells from the bed; this one makes one."""
    injected = copy.deepcopy(committed)
    cell = injected["cells"]["exec-exit-code"]["busybox-1.16.1"]
    assert len(cell["observed_cells"]) > 1, "nothing to reduce; this guard is vacuous"
    cell["observed_cells"] = cell["observed_cells"][:1]
    cell["positive_control"] = cell["observed_cells"][0]["positive_control"]

    page = _page(injected)
    assert " 1 drawn cells" not in page
    assert "its only drawn cell passed" in _row(page, "exec-exit-code", "busybox-1.16.1")
    assert "*Drawn cells:* the only one passed." in _evidence_block(
        page, "exec-exit-code", "busybox-1.16.1"
    )


def test_a_measured_ok_cell_with_no_control_promises_nothing_either(committed):
    """★ THE NINTH LEVEL OF THIS ITEM'S OWN DEFECT, found by mutating my own new fix.

    Task 6b closed R3 -- the page promising a route directly above *"positive control:
    **none**"* for it -- on a MIXED cell, and left the identical hole on the status that
    makes the STRONGER claim. MEASURED 2026-08-25 by stripping the citations from
    `transfer-roundtrip` x `gnu` and rendering: the row said *"**Yes.** You can put a
    file on the device and get the same bytes back -- watched on all 4 devices"* while
    its own evidence four lines down said *"*Positive control:* **none** ... so the pass
    there is an observation and not a guarantee"*. A contradiction in one section, from
    the page this item exists to keep honest.

    `test_the_evidence_and_the_verdict_never_disagree_about_a_missing_control` asserts
    exactly that equality -- and could not see this, because its injection is on a
    `measured-broken` cell and the collate step refuses to WRITE an uncited
    `measured-ok` one. A guard that inherits which status its hostile condition lands
    on is blind to the other.

    ALSO the only thing on this page that reaches `_where`'s by-label fallback with ONE
    label, so it is what keeps *"on the drawn cell"* from silently going back to the
    plural.
    """
    injected = copy.deepcopy(committed)
    cell = injected["cells"]["transfer-roundtrip"]["zephyr-2.7"]
    assert cell["status"] == "measured-ok", "not a measured-ok cell any more"
    assert len(cell["observed_cells"]) == 1, "not a single-route cell any more"
    label = cell["observed_cells"][0]["cell_label"]
    assert cell["observed_cells"][0].pop("positive_control", None), "nothing was taken away"
    cell.pop("positive_control", None)

    page = _page(injected)
    row = _row(page, "transfer-roundtrip", "zephyr-2.7")
    block = _evidence_block(page, "transfer-roundtrip", "zephyr-2.7")
    assert VOICE["transfer-roundtrip"].capability not in row, (
        f"an uncited `measured-ok` cell still makes the promise: {row}"
    )
    assert "nothing proved it could fail there" in row, f"the row was not downgraded: {row}"
    assert "*Positive control:* **none**" in block, block
    assert f"on the drawn cell `{label}`" in row, f"one drawn cell, named in the plural: {row}"
    # THE ROW AND NOT THE PAGE: a real multi-cell row elsewhere may say "on the drawn
    # cells" correctly, and since 2026-09-24 one does.
    assert "on the drawn cells `" not in row, row


def test_a_refusal_cell_that_broke_still_reports_where_it_broke(committed):
    """The refusal row's OTHER two outcome shapes, neither of which the bed has drawn.

    A cell can watch a refusal and still have that refusal fail somewhere -- and
    `meaning`'s no-promise return has one arm per shape. MEASURED as a GREEN mutation:
    collapsing the two into a constant *"it was measured"* left every guard passing,
    because the only refusal cells on today's page are whole. The collate step cannot
    write these, and this page renders whatever the artifact holds, which is the same
    argument Task 6b made for its own degraded branch.

    `busybox-1.16.1` x `transfer-mode` is the base because its drawn cells differ along
    ONE axis, so the row names transports rather than falling back to a list of labels.
    The mix used to be the bed's own; since the 2026-08-26 re-measure it comes from
    :func:`_with_the_nc_split`, which is the same split one commit earlier. Only the
    provenance of the base changed -- the two shapes this is about were always injected,
    because the collate step cannot write either.
    """
    refusal = committed["cells"]["transfer-mode"]["zephyr-2.7"]["observable"]

    # The `{passed, xfailed}` mix is what `_with_the_nc_split` builds, so it is not
    # asserted here: the old check read it off the artifact, where it could stop being
    # true, and now it would only be reading the helper back to itself.
    mixed = _with_the_nc_split(committed, ("transfer-mode", "busybox-1.16.1"))
    cell = mixed["cells"]["transfer-mode"]["busybox-1.16.1"]
    _watch(cell, refusal)
    row = _row(_page(mixed), "transfer-mode", "busybox-1.16.1")
    assert "it held over `shell`" in row, f"the row does not say where the refusal held: {row}"
    assert "failed over `nc`" in row, f"the row does not say where it broke: {row}"
    assert "the suite predicted" in row, f"the row does not say whose news it is: {row}"

    dead = copy.deepcopy(mixed)
    cell = dead["cells"]["transfer-mode"]["busybox-1.16.1"]
    for entry in cell["observed_cells"]:
        entry["outcome"] = "xfailed"
        entry.pop("positive_control", None)
    row = _row(_page(dead), "transfer-mode", "busybox-1.16.1")
    assert "every drawn cell failed" in row, f"a wholly broken refusal reads as intact: {row}"
    assert "the suite predicted" in row, row


def test_a_narrowing_clause_is_written_for_one_device_or_for_four(committed):
    """A clause appended to a list of unknown length may not commit to a number.

    `_remainder_sentences` joins the devices that could not be measured and then appends
    `VOICE`'s hand-written clause, and that list holds ONE element on `zephyr-4.4` and
    two on `zephyr-3.7`. MEASURED 2026-08-25 by reading the rendered page: *"`zephyr44_llext`
    could not be measured: otto reports nowhere to put a file on **them** -- **their**
    filesystem backend answers `supports_transfer` False"*, about a single device. The
    same clause is also spliced into the `not-observable` sentence, so one plural
    pronoun was wrong in two places.

    The rule, rather than the wording: the clause is number-agnostic. Guarded here
    rather than in `narrowing_mismatch` because it is about English and not about the
    domain rule, and because `tests/unit/test_docs_gap_sync.py`'s precedent is that
    prose gets a RULE and not a copy.
    """
    plural = (" them", " they ", " their ", "these devices", "those devices")
    for surface in SURFACES:
        clause = VOICE[surface.id].narrowed
        for word in plural:
            assert word not in clause, (
                f"surface {surface.id!r}: its narrowing clause says {word!r}, and the "
                f"list it is appended to can hold one device -- {clause!r}"
            )
    page = _page(committed)
    single = [
        (surface_id, profile_id)
        for surface_id, profile_id, _cell, coverage in _cells(committed)
        if len(coverage.not_observable) == 1
    ]
    assert single, "no cell excludes exactly one device; this guard is vacuous"
    read = 0
    for surface_id, profile_id in single:
        row = _row(page, surface_id, profile_id)
        # A `not-observable` row splices the clause into a DIFFERENT sentence -- that
        # half of the remainder IS the cell there, so it is never repeated as an
        # exclusion -- and its lead ("has nothing on ... to be watched against") is
        # itself about the excluded devices. MEASURED as a GREEN mutation: anchoring on
        # the colon read past the very phrase that was wrong. So the segment starts at
        # whichever lead comes first and runs to the never-drawn sentence, which is the
        # only other prose in the row and is about a different set of devices.
        # A family the surface has its own `not-observable` sentence for says the
        # exclusion in that sentence instead (`Voice.not_observable_here`).
        own = VOICE[surface_id].not_observable_here.get(profile_family(profile_id) or "")
        leads = [lead for lead in ("could not be measured:", "The promise --") if lead in row]
        if own:
            assert own in row, f"{surface_id} x {profile_id} drops its own sentence: {row}"
            segment = own
        else:
            assert leads, f"{surface_id} x {profile_id} excludes a device and never says so: {row}"
            segment = row[min(row.index(lead) for lead in leads) :]
            segment = segment.split(" never been drawn")[0]
        read += 1
        for word in plural:
            assert word not in segment, (
                f"{surface_id} x {profile_id} excludes one device and the row says "
                f"{word!r}: {segment}"
            )
    assert read, "no clause was read; this guard is vacuous"


# --------------------------------------------------------------------------
# The arm is chosen per DRAWN CELL, and the command contract page is generated
# --------------------------------------------------------------------------


def _by_entry(committed: dict, observables: "dict[str, str]") -> dict:
    """``transfer-mode`` x ``gnu`` cut to ONE route, drawn once per entry in *observables*.

    Only the entry varies, so the page must name the entry ("through `exec`")
    and not fall back to a list of labels.
    """
    injected = copy.deepcopy(committed)
    cell = injected["cells"]["transfer-mode"]["gnu"]
    donor = cell["observed_cells"][0]
    cell["observed_on"] = [donor["element"]]
    cell["observed_cells"] = [
        donor
        | {
            "cell_label": donor["cell_label"][:-1] + f":{entry}]",
            "entry": entry,
            "observable": observable,
        }
        for entry, observable in observables.items()
    ]
    cell["observable"] = " | ".join(observables.values())
    return injected


def test_two_arms_inside_one_profile_render_per_cell(committed):
    """A limitation on ONE entry of a device is published for that entry, not the profile."""
    voice = VOICE["transfer-mode"]
    promising = next(branch for branch in voice.branches if branch.capability)
    refusing = next(branch for branch in voice.branches if not branch.capability)
    injected = _by_entry(
        committed,
        {
            "run": f"the mode that {promising.marker}",
            "exec": f"the refusal ConsoleFileTransfer returns {refusing.marker}",
        },
    )
    assert promise_mismatch(injected) == [], "each drawn cell matches exactly one arm"
    page = _page(injected)
    row = _row(page, "transfer-mode", "gnu")
    assert f"Through `run`: you can {promising.capability}" in row, row
    assert f"Through `exec`: {refusing.headline}" in row, row
    assert row.count("Through `") == 2, f"one line per arm, no more: {row}"
    assert _grid_token(page, "transfer-mode", "gnu").startswith("varies"), _grid_token(
        page, "transfer-mode", "gnu"
    )


def test_one_observed_cell_matching_two_arms_still_fails_the_build(committed):
    """The two-arm rejection, now asked of each drawn cell rather than the cell-level join."""
    voice = VOICE["transfer-mode"]
    promising = next(branch for branch in voice.branches if branch.capability)
    both = " ".join(branch.marker for branch in voice.branches)
    injected = _by_entry(committed, {"run": f"the mode that {promising.marker}", "exec": both})
    problems = promise_mismatch(injected)
    assert any(
        "matches 2 of the 2 observables" in problem and ":exec]" in problem for problem in problems
    ), problems
    assert not any(":run]" in problem for problem in problems), problems
    row = _row(_page(injected), "transfer-mode", "gnu")
    assert "you can" not in row.lower(), f"an unplaceable cell promised: {row}"


def test_a_transfer_cell_without_entries_renders_as_before(committed):
    """`entry` is an axis only when EVERY drawn cell carries one; a transfer cell has none."""
    cell = committed["cells"]["transfer-mode"]["busybox-1.16.1"]
    assert cell["observed_cells"], "no drawn cells; this guard is vacuous"
    assert "entry" not in split_of(cell).varying
    partly = copy.deepcopy(cell)
    partly["observed_cells"][0]["entry"] = "run"
    assert split_of(partly).varying == split_of(cell).varying, (
        "one drawn cell carrying an entry made the entry an axis"
    )
    row = _row(_page(committed), "transfer-mode", "gnu")
    assert "**Yes.** You can" in row, row
    assert "Through `" not in row, row


def test_a_branch_naming_a_declaration_that_does_not_resolve_is_reported(committed, monkeypatch):
    voice = VOICE["transfer-mode"]
    for declared_by, resolves in (
        ("otto.host.command_frame:ZephyrFrame.no_such_limitation", False),
        ("otto.host.command_frame:ZephyrFrame.type_name", False),
        ("otto.no_such_module:THING", False),
        ("otto.host.session:LINE_BUDGET_LIMITATION", True),
    ):
        drifted = dict(VOICE)
        drifted["transfer-mode"] = dataclasses.replace(
            voice,
            branches=(
                voice.branches[0],
                dataclasses.replace(voice.branches[1], declared_by=declared_by),
            ),
        )
        monkeypatch.setattr("scripts.render_support_matrix.VOICE", drifted)
        reported = [p for p in promise_mismatch(committed) if declared_by in p]
        assert bool(reported) is not resolves, (declared_by, reported)


def _overview(**sources) -> str:
    """The command contracts overview, ``docs/command-contracts/index.md``, as rendered."""
    return render_command_contracts(**sources)["index.md"]


def _command_page(entry: str, **sources) -> str:
    """The page *entry*'s promises are on (:data:`ENTRY_VOICE`), as rendered."""
    return render_command_contracts(**sources)[f"{ENTRY_VOICE[entry].page}.md"]


def test_the_committed_command_contract_pages_are_the_generated_ones():
    pages = render_command_contracts()
    assert sorted(path.name for path in COMMAND_CONTRACTS_DIR.glob("*.md")) == sorted(pages)
    for name, text in pages.items():
        path = COMMAND_CONTRACTS_DIR / name
        assert path.read_text(encoding="utf-8") == text, (
            f"{path} is stale; re-run "
            f"`uv run python -m scripts.render_support_matrix` and commit the pages"
        )


def test_every_entry_has_a_command_page_and_every_page_an_entry(monkeypatch):
    """The entry -> page mapping covers the suite's entry vocabulary, and is refused when not."""
    pages = render_command_contracts()
    assert sorted(pages) == sorted(["index.md", *(f"{command}.md" for command in COMMAND_PAGES)])
    for entry in _entry.ALL_ENTRIES:
        assert ENTRY_VOICE[entry].page in COMMAND_PAGES, entry
    for command in COMMAND_PAGES:
        page = pages[f"{command}.md"]
        # Each command page links up to the overview for the general rules.
        assert "{ref}`Command contracts <command-contracts>`" in page.split("\n## ", 1)[0], command
    dropped = {entry: voice for entry, voice in ENTRY_VOICE.items() if entry != "exec"}
    monkeypatch.setattr("scripts.render_support_matrix.ENTRY_VOICE", dropped)
    with pytest.raises(ValueError, match="'exec' has no line in ENTRY_VOICE"):
        render_command_contracts()


def test_every_contract_that_declares_entries_has_a_row_on_its_command_pages(monkeypatch):
    overview = _overview()
    for surface in SURFACES:
        if _entry.entries_declared(surface.contract):
            assert f"`{surface.contract}`" in overview, surface.id
    # And with a declaration the tree does not hold yet, through the same reader.
    chosen = SURFACES[0]
    monkeypatch.setattr(
        "scripts.render_support_matrix.entries_declared",
        lambda contract: ["run", "exec"] if contract == chosen.contract else [],
    )
    pages = render_command_contracts()
    overview = pages["index.md"]
    # Each entry's table names the promise once, under that entry's lead-in; the
    # overview's contributors list maps the same promise id to its test, once.
    for entry in ("run", "exec"):
        page = pages[f"{ENTRY_VOICE[entry].page}.md"]
        rows = [line for line in page.splitlines() if VOICE[chosen.id].capability in line]
        assert len(rows) == 1, page
        assert rows[0] in _entry_table_lines(page, entry), (entry, rows[0])
        assert f"`{chosen.id}`" in rows[0], rows[0]
        assert f"`{chosen.contract}`" not in page, entry
    tests = [line for line in overview.splitlines() if f"`{chosen.contract}`" in line]
    assert tests == [f"- `{chosen.id}`: `{chosen.contract}`"], overview
    assert overview.index("## For contributors") < overview.index(tests[0])
    for surface in SURFACES[1:]:
        for page in pages.values():
            assert f"`{surface.contract}`" not in page, surface.id


def _entry_table_lines(page: str, entry: str) -> "list[str]":
    """The body rows of *entry*'s promise table on *page*, found by its lead-in header."""
    lines = page.splitlines()
    header = (
        f"| {ENTRY_VOICE[entry].lead} | Not checked "
        "| {ref}`Promise id <command-contracts-promise-id>` |"
    )
    assert lines.count(header) == 1, (entry, page)
    start = lines.index(header) + 2
    end = next((i for i in range(start, len(lines)) if not lines[i].startswith("|")), len(lines))
    return lines[start:end]


def _contract_row_line(page: str, surface_id: str, entry: str) -> str:
    rows = [
        line for line in _entry_table_lines(page, entry) if line.endswith(f"| `{surface_id}` |")
    ]
    assert len(rows) == 1, page
    return rows[0]


def _paged_entries(row) -> "list[str]":
    """The entries of *row* that have a table on a command page: never ``login``."""
    return [entry for entry in row.entries if entry in ENTRY_VOICE]


def test_login_is_the_one_entry_without_a_command_page_and_the_overview_lists_its_promise():
    """``login`` has no voice in ``ENTRY_VOICE``, so it has no page; its promises are still listed.

    The page tests read only :func:`_paged_entries`; this pins that what they
    leave out is exactly the ``login-frame``, ``identity-login`` and both
    ``identity-login-library`` rows' ``login``, and that the overview still names
    each promise by its id, with each identity row's known gaps under it.
    """
    unpaged = {
        (row.surface_id, entry)
        for row in contract_rows()
        for entry in row.entries
        if entry not in _paged_entries(row)
    }
    assert unpaged == {
        ("login-frame", LOGIN),
        ("identity-login", LOGIN),
        ("identity-login-library", LOGIN),
        ("identity-login-library-as-user", LOGIN),
    }
    assert LOGIN not in ENTRY_VOICE
    overview = render_command_contracts()["index.md"]
    assert "- `login-frame`: `" in overview
    # Where the login promise is and is not checked is published on the overview,
    # since no page carries it: the hosts read from the suite, the rest from its voice.
    login = overview.split("\n### Login\n", 1)[1].split("\n(command-contracts-checked)=", 1)[0]
    assert f"`login-frame`: you can {VOICE['login-frame'].capability}." in login
    assert (
        "Checked on a GNU/Linux machine, a BusyBox device and a Zephyr board over `telnet`, "
        "and on a GNU/Linux machine and a Zephyr board over `console`, and on a GNU/Linux "
        "machine and a BusyBox device over `ssh`."
    ) in login
    assert (
        "A login as another user through a login proxy (`--user`) is checked only on hosts "
        "that declare such a user: a GNU/Linux machine over `ssh` and `telnet`."
    ) in login
    assert (
        "Not checked on a BusyBox device's console served by QEMU's raw telnet bridge, where a "
        "login currently types stray bytes and drops your first keystroke (issue #2037)."
    ) in login
    assert "container" not in login
    assert "0xFF" not in login
    for surface in (
        "identity-login",
        "identity-login-library",
        "identity-login-library-as-user",
    ):
        identity = login.split(f"`{surface}`: you can ", 1)[1]
        assert identity.startswith(f"{VOICE[surface].capability}.")
        gaps = identity.split(f"{KNOWN_GAPS_HEADING}:", 1)[1]
        for defect in VOICE[surface].defects:
            assert f"- `{surface}`: {defect.text} (issue #{defect.issue})." in gaps


def test_the_login_paragraph_names_hosts_only_the_bed_reaches():
    """The login contract is collected on the bed alone, so no hermetic kind is named."""
    login = render_command_contracts()["index.md"].split("\n### Login\n", 1)[1]
    login = login.split("\n(command-contracts-checked)=", 1)[0]
    for kind in ("local", "loopback-ssh", "busybox-artifact"):
        assert HOST_KIND_VOICE[kind] not in login, kind


def test_a_not_observable_row_of_a_family_with_its_own_sentence_says_that_one():
    """``meaning`` takes the surface's sentence for the profile's family, and only there."""
    cell = {"status": "not-observable"}
    coverage = CellCoverage(elements=["z1"], observed_on=[], not_observable=["z1"], unaccounted=[])
    zephyr = meaning("put-placement", cell, coverage, profile_id="zephyr-3.7")
    assert zephyr == VOICE["put-placement"].not_observable_here["zephyr-"]
    other = meaning("put-placement", cell, coverage, profile_id="busybox-1.36")
    assert "otto refuses nothing here" in other


def test_the_timeout_row_says_it_is_not_checked_on_a_zephyr_board():
    """The real domain rule excludes every Zephyr cell, and the row says so, with the reason."""
    assert _domain_of(_timeout_contract_path()) is not None, "timeout declares no domain; re-read"
    row = next(row for row in contract_rows() if row.surface_id == "timeout")
    assert row.not_checked[0].startswith("Not checked on a Zephyr board, so not promised there"), (
        row
    )
    assert reader_narrowed("timeout") in row.not_checked[0]
    _assert_note_in_its_tables(row, row.not_checked[0])


def _assert_note_in_its_tables(row, note: str) -> None:
    """*note* is numbered beside *row* in every entry table that carries it, and every
    entry table that drops it has an "only on" note ruling its hosts out."""
    carried = [entry for entry in row.entries if note in [n.text for n in row.notes_for(entry)]]
    assert carried, (row.surface_id, note)
    for entry in carried:
        page = _command_page(entry)
        number = _contract_note_number(page, note)
        assert str(number) in _contract_row_line(page, row.surface_id, entry).split("|")[2]
    for entry in set(row.entries) - set(carried):
        assert any(n.only for n in row.notes_for(entry)), (row.surface_id, entry)


def _contract_note_number(page: str, note: str) -> int:
    """The number of *note* in the page's "Where a promise is not checked" list."""
    section = page.split("## Where a promise is not checked", 1)[1].split("\n## ", 1)[0]
    numbered = [line for line in section.splitlines() if line.endswith(f". {note}")]
    assert len(numbered) == 1, section
    return int(numbered[0].split(".", 1)[0])


def _timeout_contract_path() -> str:
    return next(surface.contract for surface in SURFACES if surface.id == "timeout")


def test_a_narrowed_contract_cannot_render_without_its_qualifier(monkeypatch):
    """A synthetic domain over a contract that has none reaches the page as a qualifier."""
    chosen = next(surface for surface in SURFACES if surface.id == "exec-exit-code")
    assert _domain_of(chosen.contract) is None, "exec-exit-code declares a domain now; re-read"
    real = _domain_of
    monkeypatch.setattr(
        "scripts.render_support_matrix._domain_of",
        lambda contract: (
            (lambda cell: cell.kind != "local") if contract == chosen.contract else real(contract)
        ),
    )
    note = f"Not checked on the local machine, so not promised there: {reader_narrowed(chosen.id)}."
    row = next(row for row in contract_rows() if row.surface_id == chosen.id)
    _assert_note_in_its_tables(row, note)
    assert reader_narrowed(chosen.id) == VOICE[chosen.id].narrowed


def test_an_entry_or_host_outside_what_is_collected_never_reads_as_checked():
    """Every declared entry a collected cell lacks, and every host a domain drops, is named.

    Driven over the suite's own cells and over a synthetic pair whose second cell
    admits no ``exec``; and the converse, a space where every cell admits
    every entry, carries no qualifier at all.
    """
    from tests.conformance._entry import space_for

    cells = _suite_cells()
    for row in contract_rows(cells):
        applies = _domain_of(row.contract)
        text = " ".join(row.not_checked)
        entry_notes = {note.entry for note in row.notes if note.entry is not None}
        for cell in cells:
            # A domain may read the entry, so it is applied to the cell as each
            # entry reaches it, the way the suite collects it.
            reached = space_for(row.contract, [cell])
            admitted = {one.entry for one in reached if applies is None or applies(one)}
            if not admitted:
                assert "Not checked on" in text, (row.surface_id, cell.kind)
                continue
            for entry in row.entries:
                if entry not in admitted:
                    assert entry in entry_notes, (row.surface_id, entry, cell.kind)
    loopback = next(cell for cell in cells if cell.kind == "loopback-ssh")
    artifact = next(cell for cell in cells if cell.kind == "busybox-artifact")
    exec_contract = next(s.contract for s in SURFACES if s.id == "exec-exit-code")
    notes = not_checked_notes("exec-exit-code", exec_contract, [loopback, artifact], applies=None)
    assert notes, notes
    assert notes[0].text.startswith("Checked only on"), notes
    assert (notes[0].entry, notes[0].only) == ("exec", True), notes
    assert not_checked("exec-exit-code", exec_contract, [loopback], applies=None) == []


def test_a_declared_arm_publishes_its_declarations_own_words(monkeypatch):
    """The per-cell promise of an arm with ``declared_by`` carries the Limitation's text.

    So correcting the declaration corrects the promise: a reworded reason
    reaches the promise with no edit to :data:`VOICE`.
    """
    import dataclasses as _dc

    from otto.host import options
    from scripts.render_support_matrix import _promise_for

    declared = [
        branch for voice in VOICE.values() for branch in voice.branches if branch.declared_by
    ]
    assert declared, "no arm declares a limitation; vacuous"
    for branch in declared:
        assert branch.declared_by == "otto.host.options:UNESCAPED_IAC", branch
        promise = _promise_for(branch).capability
        assert options.UNESCAPED_IAC.reason in promise, promise
        assert options.UNESCAPED_IAC.affects in promise, promise
        assert branch_capability(branch) == promise
    corrected = _dc.replace(options.UNESCAPED_IAC, reason="A corrected reason.")
    monkeypatch.setattr(options, "UNESCAPED_IAC", corrected)
    assert "A corrected reason." in _promise_for(declared[0]).capability


def test_a_declared_arm_on_the_contract_page_links_its_declaration(monkeypatch):
    """The contract page's narrower promise points at the Limitation's own section.

    The link is read off the Limitation's ``affects`` and lands on the label its
    section carries, and the reason is printed in that section, not inline; so
    correcting the declaration corrects both the link and what it lands on.
    """
    import dataclasses as _dc

    from otto.host import options
    from scripts.render_support_matrix import exception_label

    def label_of(limitation: Limitation) -> str:
        item = next(i for i in declared_limitations() if i.limitation is limitation)
        return exception_label(item)

    pages = render_command_contracts()
    page = pages["index.md"]
    label = label_of(options.UNESCAPED_IAC)
    bullets = [
        line
        for line in page.splitlines()
        if f"<{label}>`" in line and line.lstrip().startswith("- What is lost: ")
    ]
    assert len(bullets) == 1, page
    assert options.UNESCAPED_IAC.reason not in bullets[0]
    assert f"{{ref}}`{options.UNESCAPED_IAC.affects[0].upper()}" in bullets[0], bullets[0]
    section = page.split(f"({label})=", 1)[1].split("\n### ", 2)
    assert section[1].startswith(options.UNESCAPED_IAC.affects[0].upper()), section[1]
    for measurement in options.UNESCAPED_IAC.measured_on:
        assert f"- {measurement}\n" in section[1], measurement
    # Each command page links the same section, by its bare label, and restates nothing.
    for command in COMMAND_PAGES:
        child = pages[f"{command}.md"]
        links = [line for line in child.splitlines() if line.endswith(f"<{label}>`")]
        assert len(links) == 1, command
        # The link has readable text, not the bare anchor id.
        assert links[0].startswith("- {ref}`A 0xFF byte in a command's output, on "), links[0]
        assert options.UNESCAPED_IAC.reason not in child, command
    corrected = _dc.replace(options.UNESCAPED_IAC, affects="a corrected promise")
    monkeypatch.setattr(options, "UNESCAPED_IAC", corrected)
    monkeypatch.setitem(options.ConsoleOptions.declared_limitations, "escapes_iac", corrected)
    label = label_of(corrected)
    assert label.startswith("exception-a-corrected-promise-on-"), label
    page = _overview()
    assert f"{{ref}}`A corrected promise <{label}>`" in page, page
    assert f"({label})=" in page, page


def test_every_declared_limitation_is_on_the_contract_page():
    page = _overview()
    real = declared_limitations()
    assert real, "no limitation declared; vacuous"
    for item in real:
        assert _escaped(item.limitation.reason) in page, item.where
        for measurement in item.limitation.measured_on:
            assert f"- {measurement}\n" in page, measurement
    # And a declaration the tree does not hold, through the same collector.
    fake = Limitation(
        affects="a library promise",
        kind="library",
        reason="a reason nobody wrote",
        measured_on=["m1"],
    )

    class _FakeFrame(BashFrame):
        type_name = "fake-frame"
        exact_output = Limitation(
            affects="exact output", kind="device", reason="a frame reason", measured_on=["m2"]
        )

    collected = declared_limitations(frames=[_FakeFrame], sessions={"x": fake})
    page = _overview(limitations=collected)
    for text in ("a reason nobody wrote", "a frame reason", "- m1\n", "- m2\n"):
        assert text in page, page
    assert "None declared." not in page
    none = render_command_contracts(limitations=[])
    assert "None declared." in none["index.md"]
    for command in COMMAND_PAGES:
        assert "- None declared.\n" in none[f"{command}.md"], command


def test_every_declared_exception_is_linked_from_every_command_page():
    from scripts.render_support_matrix import exception_label

    pages = render_command_contracts()
    for item in declared_limitations():
        link = f"<{exception_label(item)}>`\n"
        for command in COMMAND_PAGES:
            assert link in pages[f"{command}.md"], (command, item.where)


def test_the_generator_reads_a_session_limitation_from_its_one_home():
    from otto.host.session import LINE_BUDGET_LIMITATION

    lim = Limitation(affects="a promise", kind="device", reason="r", measured_on=["m"])
    (item,) = declared_limitations(frames=[], sessions={"k": lim}, consoles={}, families=[])
    assert item.sessions == ["k"]
    assert item.limitation is lim
    assert item.where == "a session with a terminal"
    # With otto's own declarations, the line-budget record is the one declared object.
    (budget,) = [item for item in declared_limitations() if item.sessions]
    assert budget.sessions == ["line_budget"]
    assert budget.limitation is LINE_BUDGET_LIMITATION


def test_a_limitation_declared_twice_is_one_row():
    shared = Limitation(affects="a promise", kind="device", reason="shared", measured_on=["m"])
    other = Limitation(affects="a promise", kind="device", reason="shared", measured_on=["m"])
    sessions = {"a": shared, "b": shared, "c": other}
    collected = declared_limitations(frames=[], sessions=sessions, consoles={}, families=[])
    # By identity: an equal object declared elsewhere is its own record.
    assert [item.sessions for item in collected] == [["a", "b"], ["c"]]
    # Two distinct objects that title alike would share a section label: refused.
    with pytest.raises(ValueError, match="two declared limitations share a section label"):
        _overview(limitations=collected)
    # One object declared twice renders one row.
    once = declared_limitations(
        frames=[], sessions={"a": shared, "b": shared}, consoles={}, families=[]
    )
    page = _overview(limitations=once)
    rows = [line for line in page.splitlines() if line.startswith("| {ref}`")]
    assert len(rows) == 1, rows
    # And the real tree's one line-budget limitation is one row.
    real = _overview()
    table = [line for line in real.splitlines() if line.startswith("| {ref}`")]
    assert sum("on a session with a terminal <" in line for line in table) == 1
    assert real.count("Where: a session with a terminal.") == 1, real


def test_the_contract_page_reads_its_frames_from_the_one_builtin_list():
    from otto.host import command_frame
    from scripts.render_support_matrix import _builtin_frames

    assert [frame.type_name for frame in _builtin_frames()] == [
        frame.name for frame in command_frame.BUILTIN_FRAMES
    ]

    class _Overwritten(BashFrame):
        type_name = "bash"
        exact_output = Limitation(
            affects="exact output", kind="device", reason="a user frame", measured_on=["m"]
        )

    # A caller's frame in the registry, even one replacing a built-in, is not otto's.
    command_frame.register_command_frame("bash", _Overwritten, overwrite=True)
    assert command_frame.build_command_frame(type_name="bash").exact_output is not None
    for page in render_command_contracts().values():
        assert "a user frame" not in page


def test_a_malformed_declaration_is_reported_not_raised(committed, monkeypatch):
    voice = VOICE["transfer-mode"]
    for declared_by in [":X", "a..b", "otto:a..b", "otto.host:", ".relative:X", "otto.:X", ":"]:
        drifted = dict(VOICE)
        drifted["transfer-mode"] = dataclasses.replace(
            voice,
            branches=(
                voice.branches[0],
                dataclasses.replace(voice.branches[1], declared_by=declared_by),
            ),
        )
        monkeypatch.setattr("scripts.render_support_matrix.VOICE", drifted)
        reported = [p for p in promise_mismatch(committed) if repr(declared_by) in p]
        assert reported, declared_by


def _escaped(text: str) -> str:
    return text.replace("|", r"\|")


# --------------------------------------------------------------------------
# The contract page says each narrowing where the reader looks
# --------------------------------------------------------------------------


def test_a_cell_a_draw_leaves_out_is_no_gap_of_the_page():
    """The answer contracts keep one transfer per host and term; the page asks for a host."""
    (row,) = [row for row in contract_rows() if row.surface_id == "answer-backreference"]
    (note,) = [note for note in row.notes if note.entry is None]
    assert {kind for kind, _term in note.hosts} == {"bed-zephyr"}


_ROAD_WORDS = {
    "`user=`": _options.USER_ROAD,
    "`as_user()`": _options.AS_USER_ROAD,
    "`sudo=True`": _identity_command_contract.SUDO,
    "`sudo=`": _identity_command_contract.SUDO,
    "`switch_user`": _identity_command_contract.HANDLE,
    '`user="root"`': _options.USER_ROAD,
}
"""How a page's sentence names each way to be another user: the words, and the road."""


def _roads_of_identity_command(cell: ResolvedCell) -> "set[str]":
    names = _identity_command_contract.asked_parts(cell, "")
    return {name.split("/")[1] for name in names} & set(_ROAD_WORDS.values())


def _roads_of_the_options_table(cell: ResolvedCell) -> "set[str]":
    """The roads of an item that takes them from ``_options``' tables, a session's its handle."""
    if cell.entry == _entry.SESSION:
        return {_identity_command_contract.HANDLE}
    host = SimpleNamespace(capabilities=UnixHost.capabilities)
    return {
        _identity_command_contract.SUDO if arm.kwargs.get("sudo") else arm.name.partition("=")[0]
        for arm in _options.identity_roads(cell, cast("BaseHost", host))
    }


_ROADS_ASKED = {
    "identity-command": _roads_of_identity_command,
    "identity-command-root-refused": lambda _cell: {_options.USER_ROAD},
    "identity-login-library-as-user": lambda _cell: {_options.AS_USER_ROAD},
    "frame-identity": _roads_of_the_options_table,
    "exec-options": _roads_of_the_options_table,
}
"""What each command row that names a way to be another user asks, by its items."""


def test_a_page_names_through_an_entry_only_the_ways_its_items_ask():
    """One row has a sentence per entry: what a ``run`` item asks is not promised of a session.

    Both ways round: each way the sentence names is asked by an item of that entry on the bed's
    GNU hosts, and each way they ask is named. A row that starts to name one says here how its
    items are read.
    """
    seen: "set[tuple[str, str]]" = set()
    for row in contract_rows():
        for entry, sentence in row.capabilities.items():
            named = {road for words, road in _ROAD_WORDS.items() if words in sentence}
            if not named and row.surface_id not in _ROADS_ASKED:
                continue
            surface = row_of(row.surface_id)
            asked = {
                road
                for cell in items_of(surface, space_of(BED, surface.domain.spaces))
                if cell.entry == entry and cell.kind == "bed-unix"
                for road in _ROADS_ASKED[row.surface_id](cell)
            }
            assert named == asked, (row.surface_id, entry)
            seen.add((row.surface_id, entry))
    assert seen >= {
        (row, entry)
        for row in ("identity-command", "frame-identity")
        for entry in ("run", "exec", "session")
    }


def test_a_note_on_one_entrys_words_is_on_no_other_entrys_page():
    """A note excuses words of the promise, so it goes where the page has them."""
    (row,) = [row for row in contract_rows() if row.surface_id == "identity-command"]
    texts = {entry: " ".join(n.text for n in row.notes_for(entry)) for entry in row.entries}
    for words, at in (("no `SUDO_USER`", "run exec session"), ("declare none", "run exec")):
        assert {entry for entry, text in texts.items() if words in text} == set(at.split()), words
    assert "ssh key or agent" in texts["session"]
    assert "ssh key or agent" not in texts["run"] + texts["exec"]


def test_an_entrys_note_gives_the_reason_of_that_entry():
    """A named session is left out for its own reason, not for that of the hosts no entry asks."""
    rows = {row.surface_id: row for row in contract_rows()}
    for surface_id in ("frame-identity", "identity-command", "answer-traced-prior"):
        own = [note for note in rows[surface_id].notes if note.entry == "session" and note.hosts]
        assert own, surface_id
        for note in own:
            assert "a console that serves one client" in note.text, note.text
            assert reader_narrowed(surface_id) not in note.text, note.text


def test_a_row_asked_only_in_the_lab_says_so_of_every_host_beside_it():
    """A kind of host that needs no lab is in no item of a bed-only row, so its page names it,
    whether the row's own rule leaves it out or only the venue does."""
    beside = {kind for kind, (_words, needs_lab) in HOST_KIND_GLOSS.items() if not needs_lab}
    rows = {
        row.surface_id: {kind for note in row.notes if not note.only for kind, _term in note.hosts}
        for row in contract_rows()
        if row.contract.partition("::")[0].rpartition("/")[2] in BED_ONLY_MODULES
    }
    assert {"identity-command-root-refused", "identity-login"} <= set(rows)
    for surface_id, named in rows.items():
        assert beside <= named, surface_id
    (login,) = [row for row in contract_rows() if row.surface_id == "identity-login"]
    (venue,) = [note for note in login.notes if "the lab's test bed" in note.text]
    assert {kind for kind, _term in venue.hosts} == {"loopback-ssh"}


def test_the_overview_names_the_promises_checked_through_a_proxy_and_in_a_container():
    """Both lists are the declared ones: a row with a proxied leg, and one with the containers."""
    page = _overview().partition("## What is not covered at all")[2]
    proxied, containers = page.partition("## Declared exceptions")[0].split("A docker container's")
    for text, ids, not_ids in (
        (proxied, ("frame-output", "identity-command", "identity-login"), ("exec-exit-code",)),
        (containers, ("frame-output", "failure-container-stop"), ("identity-command", "timeout")),
    ):
        assert all(f"`{one}`" in text for one in ids), text
        assert not any(f"`{one}`" in text for one in not_ids), text


def test_a_row_asked_through_a_chain_alone_is_named_among_the_proxied(monkeypatch):
    """A chained login walks through a proxy too, so its row is in the overview's list."""
    chained = SimpleNamespace(legs=(_entry.CHAINED,), logins=())
    direct = SimpleNamespace(legs=(_entry.OWN_CREDENTIAL,), logins=("unnamed",))
    monkeypatch.setattr(
        _obligations, "selection_for", lambda row: chained if row.id == "timeout" else direct
    )
    assert _through_a_proxied_login(contract_rows()) == ["timeout"]


def test_the_overview_says_which_login_a_container_is_checked_with():
    """``login-frame`` promises the command line's login; a container is asked the library's."""
    text = " ".join(_overview().partition("A docker container's")[2].split())
    assert "`login-frame` is checked for a login from Python" in text
    assert "and not for `otto host <id> login`" in text


def test_the_not_checked_cell_says_each_place_in_words_beside_its_note():
    """The table's **Not checked** cell names each place, then points at its note.

    Read off the same notes as the numbered list: every short form sits in the
    row's cell beside the number of the note that explains it.
    """
    pages = render_command_contracts()
    rows = contract_rows()
    assert any(row.not_checked for row in rows), "no row is narrowed; vacuous"
    for row in rows:
        assert len(row.not_checked_short) == len(row.not_checked), row
        # Every note of the row reaches the table of some entry it is about.
        placed = [note for entry in row.entries for note in row.notes_for(entry)]
        # A note no table carries is one an "only on" note of its entry rules out.
        for note in row.notes:
            if note not in placed:
                ruling = [
                    other
                    for other in row.notes
                    if other.only
                    and other.entry in (note.entry, *row.entries)
                    and not (other.hosts & note.hosts)
                ]
                assert ruling, (row.surface_id, note)
        for entry in _paged_entries(row):
            page = pages[f"{ENTRY_VOICE[entry].page}.md"]
            cell = _contract_row_line(page, row.surface_id, entry).split("|")[2].strip()
            own = row.notes_for(entry)
            if not own:
                assert cell == "--", (row.surface_id, entry, cell)
                continue
            for note in own:
                number = _contract_note_number(page, note.text)
                assert f"{note.short} (note {number})" in cell, (row.surface_id, entry, cell)
            # A note about two entries is one note of each, in the same words.
            for note in row.notes:
                if note.text not in {one.text for one in own}:
                    assert note.short not in cell, (row.surface_id, entry, cell)


def test_a_narrower_promise_names_the_device_it_applies_to():
    """Every bullet under the narrower-promise heading starts with where it holds."""
    page = _overview()
    section = page.split("## Where a device gets a narrower promise", 1)[1].split("\n## ", 1)[0]
    bullets = [line for line in section.splitlines() if line.startswith("- ")]
    assert bullets, section
    assert len(bullets) == len(set(bullets)), "one device and promise, two bullets"
    for bullet in bullets:
        assert bullet.startswith("- On "), bullet
    assert any(bullet.startswith("- On a Zephyr board, ") for bullet in bullets), bullets
    assert any(
        bullet.startswith("- On a console whose host record sets `console_options.")
        for bullet in bullets
    ), bullets


def test_an_arms_kinds_are_the_kinds_its_marker_was_watched_on(committed):
    """``Branch.kinds`` names the device on the contract page; the matrix says where it ran.

    Every drawn cell whose observable carries the arm's marker is of one of the
    arm's kinds, and every kind the arm names was drawn so -- a reworded marker or
    a new device kind on that arm fails here instead of misnaming the device. A row with
    an ``untested`` cell waits for a measurement, so a kind of it may not be drawn yet.
    """
    checked = 0
    for surface_id, voice in VOICE.items():
        waits = any(
            cell["status"] == "untested" for cell in committed["cells"][surface_id].values()
        )
        for branch in voice.branches:
            if not branch.kinds:
                continue
            seen = {
                kind_of_label(entry["cell_label"])
                for cell in committed["cells"][surface_id].values()
                for entry in cell.get("observed_cells") or []
                if branch.marker in (entry.get("observable") or cell.get("observable") or "")
            }
            named = set(branch.kinds)
            assert seen <= named, (surface_id, branch.marker, seen)
            assert waits or seen == named, (surface_id, branch.marker, seen)
            checked += 1
    assert checked, "no arm declares kinds; vacuous"


def test_the_zephyr_colour_removal_is_with_the_zephyr_promise_not_with_the_unmeasured():
    from otto.host.command_frame import ZEPHYR_LEVEL_SEQUENCES

    page = _overview()
    narrower = page.split("## Where a device gets a narrower promise", 1)[1].split("\n## ", 1)[0]
    undefined = page.split("## Undefined: never measured", 1)[1].split("\n## ", 1)[0]
    for sequence in ZEPHYR_LEVEL_SEQUENCES:
        spelled = f"`{sequence.encode('unicode_escape').decode('ascii')}`"
        assert spelled in narrower, spelled
        assert spelled not in undefined, spelled
    for command in COMMAND_PAGES:
        child = render_command_contracts()[f"{command}.md"]
        assert "{ref}`Where a device gets a narrower promise <command-contracts-narrower>`" in child
        for sequence in ZEPHYR_LEVEL_SEQUENCES:
            assert sequence.encode("unicode_escape").decode("ascii") not in child, command


def test_the_zephyr_recordings_say_what_the_undefined_bullet_relies_on():
    """The recorded facts the page's Zephyr bullet is derived from, pinned.

    README caveats 2 and 4: empty output was recorded on 2.7 only (``devmem``),
    leading spaces are recorded (``help``), trailing spaces never are.
    """
    from scripts.render_support_matrix import zephyr_recorded

    recorded = zephyr_recorded()
    assert recorded.releases == ["zephyr-2.7", "zephyr-3.7", "zephyr-4.4"], recorded
    assert recorded.empty_on == ["zephyr-2.7"], recorded
    assert recorded.leading_spaces is True
    assert recorded.trailing_spaces is False
    page = _overview()
    assert "empty output on Zephyr 3.7 and 4.4 (on Zephyr 2.7 a command" in page
    assert "spaces at the end of a line (spaces at the start of a line" in page


def test_the_zephyr_undefined_bullet_follows_the_recordings():
    """A recording that showed trailing spaces and empty output everywhere drops both clauses."""
    from scripts.render_support_matrix import ZephyrRecorded, _zephyr_unrecorded

    releases = ["zephyr-2.7", "zephyr-3.7"]
    full = ZephyrRecorded(
        releases=releases, empty_on=releases, leading_spaces=True, trailing_spaces=True
    )
    bullet = _zephyr_unrecorded(full)
    assert "empty output" not in bullet, bullet
    assert "spaces at the" not in bullet, bullet
    bare = ZephyrRecorded(
        releases=releases, empty_on=[], leading_spaces=False, trailing_spaces=False
    )
    bullet = _zephyr_unrecorded(bare)
    assert "empty output on Zephyr 2.7 and 3.7;" in bullet, bullet
    assert "spaces at the start of a line" in bullet, bullet


def test_the_timeout_promise_is_said_where_it_is_checked_and_nowhere_narrower():
    """`applicable_cell` drops only Zephyr cells: every other kind, console-served
    BusyBox and the no-lab kinds included, is collected, and the pages say exactly that.

    The overview states no host list for the timeout (it is not common to every
    command); each command's timeout row names only the Zephyr board.
    """
    row = next(row for row in contract_rows() if row.surface_id == "timeout")
    collected = collected_cells(row.contract, _suite_cells(), applies=_domain_of(row.contract))
    kinds = {cell.kind for cell in collected}
    assert kinds == set(HOST_KIND_VOICE) - {"bed-zephyr"}, kinds
    assert any(c.kind == "bed-busybox" and c.cell.term == "console" for c in collected)
    assert "The timeout promise is checked on" not in _overview()
    domain = [note for note in row.notes if note.entry is None]
    assert [note.short for note in domain] == ["not on a Zephyr board"], domain
    pages = render_command_contracts()
    run_cell = _contract_row_line(pages["run.md"], "timeout", "run").split("|")[2]
    assert run_cell.strip().startswith("not on a Zephyr board (note "), run_cell
    assert ";" not in run_cell, "run's timeout is checked on every other kind of host"


def test_the_contract_page_says_what_a_promise_id_is_and_how_zephyr_exit_codes_read():
    pages = render_command_contracts()
    page = pages["index.md"]
    assert (
        "Each promise has a **Promise id**: a fixed name, shared by every command's\n"
        "page and by the support matrix. The `exec-` at the start of most ids is\n"
        "historical; it does not mean the `exec` command." in page
    )
    for command in COMMAND_PAGES:
        assert "{ref}`Promise id <command-contracts-promise-id>`" in pages[f"{command}.md"]
    assert "(command-contracts-promise-id)=" in page
    assert "`-8` for an unknown command" in page
    assert "```{doctest}\n>>> from otto.result import CommandResult" in page
    for word in ("**term**", "**session**", "**entry**", "**kind of host**", "**test bed**"):
        assert word in page, word
    assert "lab entry" not in page, "entry means only the call you made"
    assert "`expects` (patterns otto answers while" in pages["exec.md"]
    assert "**proxied** (otto logs in as one account" in pages["exec.md"]
    for text in pages.values():
        assert "draws a sample" not in text


def test_a_per_entry_table_names_no_entry_and_drops_a_note_its_only_list_rules_out():
    """An entry's table does not repeat its entry, nor a note its "only on" note covers.

    No entry is checked only on some hosts today, so the ruling-out is driven
    over a row built here: an entry checked only on SSH hosts does not carry
    the Zephyr note, true but already implied, that the other entry does.
    """
    pages = render_command_contracts()
    rows = contract_rows()
    for row in rows:
        for entry in _paged_entries(row):
            page = pages[f"{ENTRY_VOICE[entry].page}.md"]
            cell = _contract_row_line(page, row.surface_id, entry).split("|")[2]
            for other in _entry.ALL_ENTRIES:
                assert f"`{other}`" not in cell, (row.surface_id, entry, cell)
    timeout = next(row for row in rows if row.surface_id == "timeout")
    zephyr = next(note for note in timeout.notes if note.entry is None)
    assert zephyr.text.startswith("Not checked on a Zephyr board"), zephyr
    assert zephyr in timeout.notes_for("run")
    assert zephyr in timeout.notes_for("exec")
    only_ssh = NotChecked(
        short="only on some hosts",
        text="Checked only on SSH hosts.",
        entry="exec",
        hosts=frozenset({("bed-unix", "ssh")}),
        only=True,
    )
    built = dataclasses.replace(timeout, notes=[zephyr, only_ssh])
    assert built.notes_for("exec") == [only_ssh]
    assert built.notes_for("run") == [zephyr]


def test_every_exception_link_on_a_command_page_has_readable_text():
    from scripts.render_support_matrix import exception_label

    pages = render_command_contracts()
    for command in COMMAND_PAGES:
        section = pages[f"{command}.md"].split("## Declared exceptions and undefined", 1)[1]
        links = [line for line in section.splitlines() if line.startswith("- {ref}`")]
        assert links, command
        for item in declared_limitations():
            assert f"- {{ref}}`{exception_label(item)}`" not in section, (command, item.where)
        for link in links:
            text = link.removeprefix("- {ref}`").split(" <", 1)[0]
            assert text[0].isupper(), link
            assert " " in text, link
            assert "`" not in text, link


def test_the_timed_out_fields_on_the_overview_come_from_the_one_builder(monkeypatch):
    """The overview prints what ``timed_out_result`` builds, so changing it changes the page."""
    import dataclasses as _dc

    from otto.host import session

    page = _overview()
    real = session.timed_out_result
    example = real(cmd="x", timeout=5.0, output=session.ExecOutput())
    assert f"`Status.{example.status.name}`, `retcode` `{example.retcode}`" in page
    assert f"`{example.output.splitlines()[0]}`" in page
    monkeypatch.setattr(
        session, "timed_out_result", lambda **kw: _dc.replace(real(**kw), retcode=-7)
    )
    assert "`retcode` `-7`" in _overview()


def test_the_overview_names_the_containers_it_covers_and_their_break():
    """The page names each container the suite starts, and the known break checked there.

    The sentence is written by hand (``scripts/render_support_matrix.py``), so
    this holds it to the containers the suite declares
    (``tests/conformance/_container_cells.py``): one added or dropped reddens
    here until the sentence is reworded.
    """
    text = " ".join(_overview().split())
    for cell in CONTAINER_CELLS:
        distro = cell.image.partition(":")[0]
        assert distro in text.lower(), f"the overview does not name the {cell.image} container"
    assert "reach two containers" in text
    assert len(CONTAINER_CELLS) == 2
    assert "leaves its command running inside the container today (issue #1200)" in text


def test_an_exception_section_does_not_repeat_its_table_summary():
    page = _overview()
    for item in declared_limitations():
        if not item.limitation.summary:
            continue
        assert page.count(_escaped(item.limitation.summary)) == 1, item.where


def test_the_overview_names_every_term_each_kind_is_reached_over_and_glosses_its_words():
    from scripts.render_support_matrix import GLOSSARY

    page = _overview()
    for cell in _suite_cells():
        if cell.cell.term == "local" or cell.kind == "loopback-ssh":
            continue
        line = next(
            line
            for line in page.splitlines()
            if line.startswith(
                f"- **{HOST_KIND_VOICE[cell.kind][0].upper()}{HOST_KIND_VOICE[cell.kind][1:]}**"
            )
        )
        assert f"`{cell.cell.term}`" in line, (cell.kind, line)
    for word in GLOSSARY:
        assert f"- **{word}**: " in page, word


def test_a_known_gap_is_published_on_its_command_page_only():
    from scripts.render_support_matrix import KNOWN_GAPS, known_gaps_label

    pages = render_command_contracts()
    # A page carries the section only when it has a gap to list: `exec`'s is the
    # line-length record its long-command row is checked against.
    assert "### Known gaps" in pages["exec.md"]
    assert "run-command-line-length" in pages["exec.md"].split("### Known gaps", 1)[1]
    for command in KNOWN_GAPS:
        tail = pages[f"{command}.md"].split("## Declared exceptions and undefined", 1)[1]
        assert f"({known_gaps_label(command)})=" in tail
        assert "### Known gaps (not device limitations)" in tail
        for gap in KNOWN_GAPS.get(command, []):
            assert f"- {gap}" in tail
        # Only its own page carries a command's gaps.
        other = pages["exec.md" if command == "run" else "run.md"]
        assert not any(gap in other for gap in KNOWN_GAPS.get(command, [])), command


def test_the_sudo_forms_are_declared_on_the_exec_page_only_and_are_not_a_gap():
    from scripts.render_support_matrix import HOST_OPTION_FORMS, host_option_forms_label

    pages = render_command_contracts()
    tail = pages["exec.md"].split("## Declared exceptions and undefined", 1)[1]
    forms = tail.split("### Per-host forms", 1)
    assert f"({host_option_forms_label('exec')})=" in tail
    for form in HOST_OPTION_FORMS["exec"]:
        assert f"- {form}" in forms[1]
        assert form not in forms[0]
        assert form not in pages["run.md"]
    declared = "\n".join(HOST_OPTION_FORMS["exec"])
    for need in ("sudo_form", "`shell`", "`validate`", "login's shell", "timestamp_timeout=0"):
        assert need in declared, need


def test_per_host_forms_keyed_to_a_command_with_no_page_are_refused(monkeypatch):
    import scripts.render_support_matrix as rsm

    monkeypatch.setitem(rsm.HOST_OPTION_FORMS, "nonesuch", ["a form"])
    with pytest.raises(ValueError, match="per-host forms keyed to 'nonesuch'"):
        rsm._check_page_mapping()


def test_a_known_gap_keyed_to_a_command_with_no_page_is_refused(monkeypatch):
    import scripts.render_support_matrix as rsm

    monkeypatch.setitem(rsm.KNOWN_GAPS, "nonesuch", ["a gap"])
    with pytest.raises(ValueError, match="known gap keyed to 'nonesuch'"):
        rsm._check_page_mapping()


def test_a_host_every_entry_withholds_is_not_merged_into_the_domain_note():
    """An exec-only contract's domain note names only hosts an exec entry reaches.

    A BusyBox-artifact cell is ``run`` only, so ``exec-isolated`` (which declares
    exec entries alone) withholds it for the entry's reason, in a note of its
    own, never under the domain's narrowing.
    """
    from tests.conformance._entry import ENTRY_REASON, EXEC

    cells = _suite_cells()
    surface = next(s for s in SURFACES if s.id == "exec-isolated")
    assert "run" not in entries_declared(surface.contract)
    notes = not_checked_notes(
        surface.id, surface.contract, cells, applies=_domain_of(surface.contract)
    )
    artifact = HOST_KIND_VOICE["busybox-artifact"]
    domain_notes = [note for note in notes if note.entry is None]
    assert domain_notes, notes
    for note in domain_notes:
        assert artifact not in note.text, note.text
        assert all(kind != "busybox-artifact" for kind, _ in note.hosts), note.hosts
    assert any(
        note.entry == EXEC and artifact in note.text and ENTRY_REASON[EXEC] in note.text
        for note in notes
    ), notes


def test_the_long_exec_is_not_promised_on_the_bed_hosts_it_does_not_run_on(monkeypatch):
    """The long-``exec`` promise names the bed hosts outside its one bed cell, in either venue.

    Its domain is read off each cell, so the note is the same whether or not
    the bed is the venue of the process that renders the page.
    """
    surface = next(s for s in SURFACES if s.id == "failure-long-exec")
    named = []
    for bed in ("", "1"):
        monkeypatch.setenv("OTTO_CONFORMANCE_BED", bed)
        notes = not_checked_notes(
            surface.id, surface.contract, _suite_cells(), applies=_domain_of(surface.contract)
        )
        named.append({kind for note in notes if note.entry is None for kind, _ in note.hosts})
    assert named[0] == named[1]
    assert {"bed-unix", "bed-zephyr", "bed-busybox"} <= named[0], named[0]


def test_every_part_of_a_promise_no_device_proves_is_a_note_in_every_entry_s_table():
    """``exec-options``' arms that run on no device are qualified on the page, per entry."""
    from scripts.render_support_matrix import VOICE

    row = next(row for row in contract_rows() if row.surface_id == "exec-options")
    unproven = VOICE["exec-options"].unproven
    assert len(unproven) == 2
    everywhere = {u.text for u in unproven if not u.kinds}
    zephyr = next(u.text for u in unproven if u.kinds == ["bed-zephyr"])
    for entry in row.entries:
        assert everywhere <= {note.text for note in row.notes_for(entry)}, entry
    assert zephyr in {note.text for note in row.notes_for("run")}


@pytest.mark.parametrize("page", ["run.md", "exec.md"])
def test_a_not_checked_cell_lists_its_notes_in_page_order(page):
    """The committed pages, which ``render_support_matrix --check`` keeps generated."""
    from tests._fixtures.paths import TESTS_ROOT

    text = (TESTS_ROOT.parent / "docs" / "command-contracts" / page).read_text()
    for line in text.splitlines():
        numbers = [int(n) for n in re.findall(r"\(note (\d+)\)", line)]
        assert numbers == sorted(numbers), line


def test_every_broken_command_cell_is_a_known_gap_on_its_commands_page(committed):
    """A command page may not promise what the committed matrix measured broken.

    The command pages are DECLARED (:func:`render_command_contracts`), never read
    off a verdict, so a broken cell reaches them only through the row's
    :attr:`Voice.gaps`. Every entry that did not pass on a ``measured-broken``
    cell of a command row must find that row's promise id in the known gaps of
    the page its entry is on; else the page's promise is untrue on that device
    and nothing says so. A break that is a filed defect of otto's, and no limit
    of the device's userland, reaches the page through :attr:`Voice.defects`.
    """
    from scripts.render_support_matrix import UNPAGED_ENTRY_VOICE, defect_mark
    from tests._fixtures.paths import TESTS_ROOT

    pages = TESTS_ROOT.parent / "docs" / "command-contracts"
    command_rows = {row.surface_id for row in contract_rows() if row.entries}
    missing = []
    for surface_id, profile_id, cell, _ in _cells(committed):
        if surface_id not in command_rows or cell["status"] != "measured-broken":
            continue
        for entry in cell.get("observed_cells", []):
            if entry["outcome"] == "passed":
                continue
            if entry["entry"] in ENTRY_VOICE:
                page = (pages / f"{ENTRY_VOICE[entry['entry']].page}.md").read_text()
                known = page.partition("### Known gaps")[2].partition("\n### ")[0]
            else:
                # An entry with no page lists its gaps on the overview, under its heading.
                heading = UNPAGED_ENTRY_VOICE[entry["entry"]][0]
                overview = (pages / "index.md").read_text()
                known = overview.partition(f"\n### {heading}\n")[2].partition("\n(")[0]
            # The row's line, linking a registered gap the row declares.
            lines = [line for line in known.splitlines() if f"`{surface_id}`" in line]
            anchors = [f"#{gap})" for gap in VOICE[surface_id].gaps]
            anchors += [defect_mark(defect) for defect in VOICE[surface_id].defects]
            if not any(anchor in line for line in lines for anchor in anchors):
                missing.append(f"{surface_id} x {profile_id} ({entry['cell_label']})")
    assert not missing, (
        "measured-broken command cells no page names as a known gap; declare the "
        "userland.GAPS record on the row's Voice.gaps, or the filed defect on its "
        f"Voice.defects, and re-render: {sorted(set(missing))}"
    )


def test_a_declared_defect_is_a_known_gap_on_every_page_its_row_is_checked_through():
    """A filed defect reaches each command page its row is on, naming its issue once."""
    from scripts.render_support_matrix import Defect, _defect_lines, defect_mark

    declared = [
        (row, defect)
        for row in contract_rows()
        if row.entries
        for defect in VOICE[row.surface_id].defects
    ]
    assert declared, "no row declares a defect; this guard is vacuous"
    for row, defect in declared:
        for entry in row.entries:
            lines = _defect_lines([entry], [row])
            assert [line for line in lines if defect_mark(defect) in line] == [
                f"`{row.surface_id}`: {defect.text} (issue #{defect.issue})."
            ]
        assert _defect_lines(["no-such-entry"], [row]) == []
    assert defect_mark(Defect(issue=7, text="x")) == "(issue #7)"


def _defines(test: str) -> bool:
    """Whether *test* (``path::function``) names a function its file defines at top level."""
    path, _, name = test.partition("::")
    source = CHECKOUT_ROOT / path
    if not source.is_file():
        return False
    tree = ast.parse(source.read_text(encoding="utf-8"))
    return any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
        for node in tree.body
    )


def test_every_double_check_names_a_test_that_exists():
    from scripts.render_support_matrix import DOUBLE_CHECKS

    assert DOUBLE_CHECKS
    for check in DOUBLE_CHECKS:
        assert _defines(check.test), check.test


def test_control_a_double_check_naming_no_test_is_refused():
    assert not _defines("tests/unit/test_support_matrix.py::test_no_such_test")
    assert not _defines("tests/unit/no_such_file.py::test_x")
    assert _defines(
        "tests/unit/test_support_matrix.py::test_control_a_double_check_naming_no_test_is_refused"
    )


def _double_check_rows(page: str) -> "dict[tuple[str, str], str]":
    """The double-check table on *page*: (promise, test) -> its issue cell."""
    section = page.split("## Checked on a double, not on a host", 1)[1].split("\n## ", 1)[0]
    rows = {}
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip("|").split(" | ")]
        if len(cells) == 3 and cells[2].startswith("`tests/"):
            rows[(cells[0], cells[2].strip("`"))] = cells[1]
    return rows


def test_the_page_lists_every_double_check(committed):
    from scripts.render_support_matrix import DOUBLE_CHECKS, _esc, render

    rows = _double_check_rows(render(committed))
    assert len(rows) == len(DOUBLE_CHECKS)
    for check in DOUBLE_CHECKS:
        cell = rows[(_esc(check.what), check.checked_by)]
        when = f" ({check.only_on} only)" if check.only_on else ""
        assert cell == (f"#{check.issue}{when}" if check.issue else "holds"), check.test


def _param_id(param: object) -> str:
    return param.id if param.id is not None else str(param.values[0])


def _xfail_marks(test: str, params: "tuple[str, ...]" = ()) -> "list[pytest.Mark]":
    """The expected-failure marks *test* carries: on itself, and on each parameter whose id
    is in *params* (every parameter where *params* is empty). A named parameter the test
    does not have fails."""
    import importlib

    path, name = test.split("::")
    module = importlib.import_module(path.removesuffix(".py").replace("/", "."))
    function = getattr(module, name)
    own = list(getattr(function, "pytestmark", []))
    marks = [m for m in own if m.name != "parametrize"]
    found = set()
    for mark in own:
        if mark.name == "parametrize":
            for param in mark.args[1]:
                pid = _param_id(param) if hasattr(param, "values") else str(param)
                if not params or pid in params:
                    found.add(pid)
                    marks += list(getattr(param, "marks", ()))
    missing = set(params) - found
    assert not missing, f"{test} has no parameter {sorted(missing)}"
    return [m for m in marks if m.name == "xfail"]


def double_check_pinned(check, break_issues: "set[int]") -> None:
    """A row with issue N is a strict expected failure naming (#N) on each parameter it
    names, or, where its test carries no expected failure, a break the record's table files
    under N; a row that holds has no expected failure. A row declared for some interpreters
    only is a conditional mark whose reason names them; a row declared for all is an
    unconditional one."""
    marks = _xfail_marks(check.test, check.params)
    reasons = [m.kwargs.get("reason", "") for m in marks]
    if check.issue is None:
        assert not reasons, f"{check.test} holds on the page, yet fails as expected: {reasons}"
        return
    if not marks and check.issue in break_issues:
        return
    for pid in check.params or (None,):
        on = _xfail_marks(check.test, (pid,)) if pid is not None else marks
        assert on, f"{check.checked_by}: {pid or 'the test'} names no (#{check.issue}): {reasons}"
        for mark in on:
            reason = mark.kwargs.get("reason", "")
            assert f"(#{check.issue})" in reason, (
                f"{check.checked_by}: {pid or 'the test'} names no (#{check.issue}): {reason}"
            )
            assert mark.kwargs.get("strict") is True, f"{check.checked_by}: not strict: {mark}"
            assert_scoped_as_declared(check, mark)


def marked_params(test: str) -> "set[str]":
    """The parameter ids of *test* that carry an expected failure."""
    import importlib

    path, name = test.split("::")
    module = importlib.import_module(path.removesuffix(".py").replace("/", "."))
    found = set()
    for mark in getattr(getattr(module, name), "pytestmark", []):
        if mark.name == "parametrize":
            for param in mark.args[1]:
                if any(m.name == "xfail" for m in getattr(param, "marks", ())):
                    found.add(_param_id(param))
    return found


def assert_rows_cover_marks(checks) -> None:
    """The rows naming one test together name every parameter of it that is marked to fail
    (a row naming none covers them all)."""
    by_test: dict[str, set[str] | None] = {}
    for check in checks:
        if check.issue is None:
            continue
        if not check.params:
            by_test[check.test] = None
        elif by_test.get(check.test, set()) is not None:
            by_test[check.test] = by_test.get(check.test, set()) | set(check.params)
    for test, named in by_test.items():
        missing = set() if named is None else marked_params(test) - named
        assert not missing, f"{test}: no row names the marked parameters {sorted(missing)}"


def test_the_double_check_rows_cover_every_marked_parameter():
    from scripts.render_support_matrix import DOUBLE_CHECKS

    assert_rows_cover_marks(DOUBLE_CHECKS)


def test_control_a_marked_parameter_no_row_names_is_refused():
    from scripts.render_support_matrix import DoubleCheck

    fails = "tests/unit/host_record/test_failure_lost_connection.py::"
    fails += "test_every_drop_is_told_one_way_on_the_route"
    with pytest.raises(AssertionError, match="command-line"):
        assert_rows_cover_marks([DoubleCheck("x", fails, 1284, params=("run", "exec"))])
    assert_rows_cover_marks(
        [
            DoubleCheck("x", fails, 1284, params=("run", "exec")),
            DoubleCheck("x", fails, 1285, params=("exec-or-unreachable", "command-line")),
        ]
    )


def test_control_a_second_mark_with_another_issue_is_refused(monkeypatch):
    from scripts.render_support_matrix import DoubleCheck

    marks = [
        pytest.mark.xfail(strict=True, reason="it fails (#9)").mark,
        pytest.mark.xfail(strict=True, reason="it fails (#8)").mark,
    ]
    monkeypatch.setattr(sys.modules[__name__], "_xfail_marks", lambda test, params=(): marks)
    with pytest.raises(AssertionError, match="names no"):
        double_check_pinned(DoubleCheck("x", "t::f", 9), set())


def assert_scoped_as_declared(check, mark: "pytest.Mark") -> None:
    """*mark* is conditional exactly where *check* is declared for some interpreters only,
    and then its reason names them."""
    if check.only_on is None:
        assert not mark.args, f"{check.test}: (#{check.issue}) is conditional: {mark}"
        return
    refused = f"{check.test}: (#{check.issue}) is not conditional on {check.only_on}"
    assert mark.args, f"{refused}: {mark}"
    assert check.only_on in mark.kwargs["reason"], f"{refused}: {mark}"


def _break_issues() -> "set[int]":
    from tests.unit.host_record._breaks import BREAKS

    return {b.issue for b in BREAKS.values() if b.issue is not None}


def test_every_double_check_issue_is_the_one_its_test_names():
    from scripts.render_support_matrix import DOUBLE_CHECKS

    for check in DOUBLE_CHECKS:
        double_check_pinned(check, _break_issues())


def test_control_a_double_check_with_the_wrong_issue_or_a_false_hold_is_refused():
    from scripts.render_support_matrix import DoubleCheck

    lost = "tests/unit/host_record/test_failure_lost_connection.py::"
    fails = lost + "test_every_drop_is_told_one_way_on_the_route"
    holds = lost + "test_each_drop_is_told_alike_by_run_and_exec"
    told = lost + "test_a_drop_is_never_told_as_the_commands_timeout"
    with pytest.raises(AssertionError, match="names no"):
        double_check_pinned(DoubleCheck("x", fails, 9, params=("run",)), set())
    with pytest.raises(AssertionError, match="names no"):
        double_check_pinned(DoubleCheck("x", fails, 1285, params=("run",)), set())
    with pytest.raises(AssertionError, match="names no"):
        double_check_pinned(DoubleCheck("x", fails, 1284, params=("run", "command-line")), set())
    with pytest.raises(AssertionError, match="has no parameter"):
        double_check_pinned(DoubleCheck("x", fails, 1284, params=("nowhere",)), set())
    with pytest.raises(AssertionError, match="holds on the page"):
        double_check_pinned(DoubleCheck("x", fails), set())
    with pytest.raises(AssertionError, match="names no"):
        double_check_pinned(DoubleCheck("x", fails, 9, params=("run",)), {9})
    double_check_pinned(DoubleCheck("x", holds), set())
    double_check_pinned(DoubleCheck("x", holds, 9), {9})
    double_check_pinned(DoubleCheck("x", fails, 1285, params=("command-line",)), set())
    with pytest.raises(AssertionError, match="is conditional"):
        double_check_pinned(DoubleCheck("x", told, 2190, params=("timed-out",)), set())
    with pytest.raises(AssertionError, match=r"not conditional on Python 3\.10"):
        double_check_pinned(DoubleCheck("x", told, 2190, "Python 3.10", ("timed-out",)), set())
    with pytest.raises(AssertionError, match="not conditional"):
        double_check_pinned(DoubleCheck("x", fails, 1284, "Python 3.11 and later", ("run",)), set())
    double_check_pinned(
        DoubleCheck("x", told, 2190, "Python 3.11 and later", ("timed-out",)), set()
    )
    unconditional = pytest.mark.xfail(reason="on Python 3.11 and later it fails (#9)").mark
    with pytest.raises(AssertionError, match="not conditional"):
        assert_scoped_as_declared(DoubleCheck("x", told, 9, "Python 3.11 and later"), unconditional)


def test_control_a_mark_that_is_not_strict_is_refused(monkeypatch):
    from scripts.render_support_matrix import DoubleCheck

    lenient = pytest.mark.xfail(strict=False, reason="it fails (#9)").mark
    monkeypatch.setattr(sys.modules[__name__], "_xfail_marks", lambda test, params=(): [lenient])
    with pytest.raises(AssertionError, match="not strict"):
        double_check_pinned(DoubleCheck("x", "t::f", 9), set())


def test_the_identity_defect_names_the_issue_its_expected_failure_names():
    """Each contract's strict expected failure names the command pages' filed defects: both
    read one constant for each, and the reason carries each defect's issue mark."""
    for surface_id, module in (
        ("identity-command", _identity_command_contract),
        ("identity-command-root-refused", _identity_root_refused_contract),
    ):
        known = [
            module.expected_item_failure(cell, module._ITEM)
            for cell in (with_entry(rc, "run") for rc in bed_space() if rc.kind == "bed-unix")
            if module.applicable_cell(cell)
        ]
        said = {
            issue
            for one in known
            if one is not None
            for issue in re.findall(r"#(\d+)\)", one.reason)
        }
        assert said, surface_id
        assert said == {str(one.issue) for one in VOICE[surface_id].defects}, surface_id


def test_a_predicted_failure_is_attributed_to_what_the_surface_really_carries():
    """Three wordings, each on a real surface of its kind: a filed defect by its issue mark,
    a registered userland gap, and, for a surface carrying neither, words claiming neither."""
    identity = VOICE["identity-command"]
    assert identity.defects
    words = _predicted_words(identity)
    for defect in identity.defects:
        assert defect_mark(defect) in words, words
    assert "filed defect of otto's" in words
    assert "registered gap" not in words

    long_exec = VOICE["failure-long-exec"]
    assert long_exec.gaps
    assert not long_exec.defects
    gap = _predicted_words(long_exec)
    assert "registered gap ({doc}`subsystems/busybox-support`)" in gap
    assert "filed defect" not in gap

    first = VOICE["answer-first-expect"]
    assert not first.gaps
    assert not first.defects
    neither = _predicted_words(first)
    assert "registered gap" not in neither
    assert "filed defect" not in neither
    assert "expected failure" in neither


def test_a_surface_with_no_command_page_lists_its_defect_beside_the_predicted_failure():
    """An entry-less surface's filed defect is named on this page, in its own words and by
    its issue, because no command page would list it."""
    transfer = VOICE["identity-transfer"]
    assert not has_command_pages(transfer)
    assert transfer.defects
    expected = {"outcome": "xfailed", "transfer": "scp", "cell_label": "a"}
    words = _failure_words(transfer, [expected], ["transfer"])
    for defect in transfer.defects:
        assert f"{defect.text} {defect_mark(defect)}" in words, words
    assert "named on the command pages" not in words
    assert "listed here because no command page lists them:" in words


def test_the_transfer_rows_of_a_board_or_a_busybox_device_say_what_is_true_there():
    """A Zephyr row quotes the refusal otto raises for ``user=`` on a put or get; a BusyBox
    row says the device logs in as root with no other user. Neither says otto refuses
    nothing."""
    voice = VOICE["identity-transfer"]
    source = (CHECKOUT_ROOT / "src" / "otto" / "host" / "embedded_host.py").read_text()
    zephyr = voice.not_observable_here["zephyr-"]
    quoted = zephyr.split('"')[1]
    assert quoted in source, quoted
    assert "NotImplementedError" in zephyr
    busybox = voice.not_observable_here["busybox-"]
    assert "logs in as root and declares no other user" in busybox
    for sentence in (zephyr, busybox):
        assert "refuses nothing" not in sentence
    cell = {"status": "not-observable"}
    coverage = CellCoverage(elements=["z1"], observed_on=[], not_observable=["z1"], unaccounted=[])
    for profile_id, sentence in (("zephyr-3.7", zephyr), ("busybox-1.35.0", busybox)):
        assert meaning("identity-transfer", cell, coverage, profile_id=profile_id) == sentence


def test_an_entry_less_surface_s_defects_read_as_a_plural_and_one_as_a_singular(monkeypatch):
    """The transfer surface's two defects: "because of these filed defects ... lists them",
    never "it is filed defects"; a copy with one defect: "it is a filed defect ... lists
    it"."""
    transfer = VOICE["identity-transfer"]
    assert len(transfer.defects) > 1
    words = _predicted_words(transfer)
    assert "predicted because of these filed defects of otto's" in words, words
    assert "because no command page lists them:" in words, words
    assert "it is filed defects" not in words
    one = dataclasses.replace(transfer, defects=transfer.defects[:1])
    monkeypatch.setitem(VOICE, "identity-transfer", one)
    single = _predicted_words(one)
    assert "because it is a filed defect of otto's" in single, single
    assert "because no command page lists it:" in single, single


def test_only_a_surface_with_command_pages_points_to_them_for_its_defect():
    """The command-pages clause is true only of a surface checked through entries."""
    command = VOICE["identity-command"]
    assert has_command_pages(command)
    assert "named on the command pages" in _predicted_words(command)
    for defect in command.defects:
        assert defect.text not in _predicted_words(command)


def test_the_transfer_defect_is_the_one_its_contract_declares():
    """The page's issues for the transfer are the contract's expected failure's: the proxied
    transfer naming no user, a named user the leg reaches by elevation, the transfer naming
    no user where ftp has a credential of another account, any user named over ftp, and
    several files in one call inside ``as_user()``."""
    from tests.conformance._known_failure import (
        AS_USER_HOME_ISSUE,
        NAMED_USER_TRANSFER_ISSUE,
        OWN_CREDENTIAL_TRANSFER_ISSUE,
        OWN_SIGN_IN_USER_ISSUE,
        PROXIED_TRANSFER_ISSUE,
    )

    defects = VOICE["identity-transfer"].defects
    assert [d.issue for d in defects] == [
        PROXIED_TRANSFER_ISSUE,
        NAMED_USER_TRANSFER_ISSUE,
        OWN_CREDENTIAL_TRANSFER_ISSUE,
        OWN_SIGN_IN_USER_ISSUE,
        AS_USER_HOME_ISSUE,
    ]
    naming_none, naming_one, own_credential, own_sign_in, in_a_block = defects
    assert "(`scp`, `sftp`, `ftp`) moves every file as the login" in in_a_block.text
    assert "the account you connected as" in naming_none.text
    assert "(`scp`, `sftp`, `ftp`)" in naming_none.text
    assert "is refused" in naming_one.text
    assert "naming no user runs as that account" in own_credential.text
    assert "`NotImplementedError`" in own_sign_in.text
    assert "types `su` instead of being denied" in naming_one.text
    assert "the account you connected as" in VOICE["identity-transfer"].capability


def test_no_surface_carries_both_a_filed_defect_and_a_registry_gap():
    """A predicted failure is attributed by surface, so a surface with both would misattribute
    every predicted cell to its defect (`_predicted_words`)."""
    both = [sid for sid, voice in VOICE.items() if voice.defects and voice.gaps]
    assert both == [], both


@pytest.mark.parametrize("surface_id", ["identity-command", "frame-identity"])
def test_an_embedded_board_s_user_rows_quote_the_limitations_otto_declares(surface_id):
    """A Zephyr row of a surface about other users quotes otto's own refusal of `user=` and
    `sudo=`, and never says otto refuses nothing there."""
    source = (CHECKOUT_ROOT / "src" / "otto" / "host" / "embedded_host.py").read_text()
    sentence = VOICE[surface_id].not_observable_here["zephyr-"]
    quoted = sentence.split('"')[1::2]
    assert len(quoted) == 2, sentence
    for words in quoted:
        assert f'summary="{words}"' in source, words
    assert "refuses nothing" not in sentence
    assert "UnsupportedOptionError" in sentence


@pytest.mark.asyncio
@pytest.mark.parametrize("surface_id", ["identity-command", "frame-identity"])
async def test_an_embedded_board_s_user_rows_name_the_exception_as_user_raises(surface_id):
    """The Zephyr row names the exception entering ``as_user()`` raises on an embedded host,
    read off the product: the class's resolved ``as_user``, entered."""
    assert EmbeddedHost.as_user is BaseHost.as_user, "EmbeddedHost now has its own as_user"
    with pytest.raises(Exception) as raised:  # noqa: PT011 - the class is what is read
        async with EmbeddedHost.as_user(object(), user="someone"):
            pass
    name = type(raised.value).__name__
    sentence = VOICE[surface_id].not_observable_here["zephyr-"]
    assert f"`as_user()` on it raises `{name}`" in sentence, (name, sentence)
    assert "`user=`, `as_user()`" not in sentence


def test_a_failing_group_names_each_outcome_where_it_was_seen():
    """One surprise beside a predicted failure relabels neither: each group is worded apart."""
    voice = VOICE["identity-command"]
    surprise = {"outcome": "failed", "transfer": "nc", "cell_label": "a"}
    expected = {"outcome": "xfailed", "transfer": "shell", "cell_label": "b"}
    both = _failure_words(voice, [surprise, expected], ["transfer"])
    assert "nothing predicted: no contract declares it expected over `nc`" in both.replace("**", "")
    assert f"over `shell`, {_predicted_words(voice)}" in both
    assert _failure_words(voice, [expected], ["transfer"]) == _predicted_words(voice)
    assert "nothing predicted" in _failure_words(voice, [surprise], ["transfer"])


def test_routes_the_varying_axis_cannot_tell_apart_are_named_by_their_cell_labels():
    """A predicted and a surprising failure both through `run` are not worded alike: where the
    entry axis does not separate the outcomes, each route is named by its cell label."""

    def drawn(label: str, entry: str, outcome: str) -> dict:
        return {
            "cell_label": label,
            "element": "test1",
            "term": "ssh",
            "transfer": "scp",
            "entry": entry,
            "outcome": outcome,
        }

    cell = {
        "status": "measured-broken",
        "observable": "x",
        "observed_cells": [
            drawn("bed-unix[test1:ssh:scp:run]", "run", "xfailed"),
            drawn("bed-unix+proxied[test1:ssh:scp:run]", "run", "failed"),
            drawn("bed-unix[test1:ssh:scp:exec]", "exec", "passed"),
        ],
    }
    coverage = CellCoverage(
        elements=["test1"], observed_on=["test1"], not_observable=[], unaccounted=[]
    )
    text = meaning("exec-exit-code", cell, coverage, profile_id="gnu")
    assert "`bed-unix+proxied[test1:ssh:scp:run]`" in text, text
    assert "`bed-unix[test1:ssh:scp:run]`" in text, text


# --------------------------------------------------------------------------
# A PART of the bed run, and the evidence it is judged on (#1047)
# --------------------------------------------------------------------------
#
# `make conformance-bed-unix` and `-guests` each run the items of the hosts they own and are
# judged on their own records against the committed matrix
# (`scripts/collate_support_matrix.py`, "A PART OF A RUN"). Two things are asserted: that
# the directory a part is judged on is the whole record of ITS run (a record deleted, planted,
# repeated or left from another run is refused before anything is folded), and that a part
# blocks whenever the fold of both parts would.

_RUN = "run-1"
_ROUNDTRIP = "transfer-roundtrip"
_GNU = "gnu"
_GNU_ELEMENTS = ("test1", "test2", "test3", "test4")


@pytest.fixture
def exhaustive(monkeypatch):
    """The part targets' own budget, which the run's list records."""
    monkeypatch.setenv("OTTO_CONFORMANCE_CELLS", "all")


def _stamped(record: dict, run: str = _RUN) -> dict:
    return {**record, "run": run}


def _write_run(
    directory: Path,
    records: "list[dict]",
    *,
    part: "str | None" = "unix",
    run: str = _RUN,
    planned: "list[dict] | None" = None,
    venue: str = "bed",
) -> None:
    """Write *directory* as a run leaves it: its list first, then each record stamped with *run*.

    *planned* is what the list names, the records themselves by default.
    """
    stamped = [_stamped(record, run) for record in records]
    write_manifest(
        directory,
        manifest_header(run=run, part=part, venue=venue),
        [planned_entry(record) for record in planned or stamped],
    )
    for record in stamped:
        write_record(directory, record)


def _ssh(element: str) -> str:
    """The label of *element*'s ssh/scp cell: one the bed draws for a GNU host.

    The default `telnet:console` is not one, and `collate --part` resolves every cell of the
    matrix it folded, so a record at a cell the bed never draws ends in exit 2.
    """
    return _bed_label(element, "ssh", "scp")


def _seen(element: str, *, outcome: str = PASSED) -> dict:
    """The roundtrip contract's observation of *element* at its ssh/scp cell."""
    return _observation(element, label=_ssh(element), outcome=outcome)


def _backed(element: str) -> dict:
    """The positive control of *element*'s ssh/scp cell, which backs a pass there."""
    return _control(element, label=_ssh(element))


def _unix_records(elements: "tuple[str, ...]" = ("test1", "test2", "test3")) -> "list[dict]":
    """What the unix part leaves for the roundtrip contract when every element passes."""
    return [r for element in elements for r in (_seen(element), _backed(element))]


@pytest.fixture
def run_dir(tmp_path, exhaustive) -> Path:
    directory = tmp_path / "run"
    _write_run(directory, _unix_records())
    return directory


def test_a_complete_directory_is_the_whole_record_of_its_run(run_dir):
    assert evidence_errors(run_dir, run=_RUN, part="unix") == []


def test_a_record_deleted_from_a_green_run_is_refused_naming_the_cell_element_contract_and_run(
    run_dir,
):
    """The run listed the record, so its absence is not a cell nobody drew."""
    victim = _stamped(_seen("test2"))
    (run_dir / record_filename(victim)).unlink()
    errors = evidence_errors(run_dir, run=_RUN, part="unix")
    assert len(errors) == 2, errors
    [line, summary] = errors
    for needle in (
        _RUN,
        victim["cell_label"],
        "element test2",
        victim["contract"],
        record_filename(victim),
    ):
        assert needle in line, (needle, line)
    assert "make conformance-bed-unix" in summary, "it says what to do"
    assert "nothing was judged" in summary


def test_an_older_record_planted_in_place_of_a_deleted_one_is_refused(run_dir):
    """Same file name, same cell, another run: the run id says it is not this run's."""
    victim = _seen("test2")
    (run_dir / record_filename(victim)).unlink()
    write_record(run_dir, _stamped(victim, "run-0"))
    errors = evidence_errors(run_dir, run=_RUN, part="unix")
    assert any("carries run id 'run-0'" in line and victim["cell_label"] in line for line in errors)


def test_a_record_with_no_run_id_is_refused(run_dir):
    victim = _stamped(_backed("test3"))
    path = run_dir / record_filename(victim)
    path.write_text(json.dumps({k: v for k, v in victim.items() if k != "run"}), encoding="utf-8")
    errors = evidence_errors(run_dir, run=_RUN, part="unix")
    assert any("carries run id None" in line for line in errors), errors


def test_a_record_the_run_did_not_plan_is_refused(run_dir):
    extra = _stamped(_seen("test4"))
    write_record(run_dir, extra)
    errors = evidence_errors(run_dir, run=_RUN, part="unix")
    assert any(
        "is not a record this run planned" in line and "element test4" in line for line in errors
    )


def test_a_record_held_by_two_files_is_refused(run_dir):
    twin = _stamped(_seen("test1"))
    (run_dir / "copy-of-a-record.json").write_text(json.dumps(twin), encoding="utf-8")
    errors = evidence_errors(run_dir, run=_RUN, part="unix")
    assert any("held by 2 file(s)" in line and "copy-of-a-record.json" in line for line in errors)


def test_a_renamed_record_is_refused_though_it_is_the_only_file(run_dir):
    victim = _stamped(_seen("test1"))
    (run_dir / record_filename(victim)).rename(run_dir / "renamed.json")
    errors = evidence_errors(run_dir, run=_RUN, part="unix")
    assert any("renamed.json" in line for line in errors), errors


def test_an_unreadable_record_is_refused(run_dir):
    (run_dir / "broken.json").write_text("{", encoding="utf-8")
    errors = evidence_errors(run_dir, run=_RUN, part="unix")
    assert any("broken.json is not a readable record" in line for line in errors), errors


def test_a_directory_with_no_list_is_refused(tmp_path):
    for record in _unix_records():
        write_record(tmp_path, _stamped(record))
    [line, summary] = evidence_errors(tmp_path, run=_RUN, part="unix")
    assert "holds no expected.jsonl" in line
    assert "make conformance-bed-unix" in summary


@pytest.mark.parametrize(
    ("asked", "needle"),
    [
        ({"run": "run-2"}, "its list says run 'run-1', not 'run-2'"),
        ({"part": "guests"}, "its list says part 'unix', not 'guests'"),
    ],
)
def test_a_list_written_for_another_run_or_part_is_refused(run_dir, asked, needle):
    [line, _summary] = evidence_errors(run_dir, **{"run": _RUN, "part": "unix", **asked})
    assert needle in line


def test_a_run_of_a_sample_of_cells_is_refused(tmp_path, monkeypatch):
    """A part draws every cell or is not judged: a cell it did not draw would read as lost."""
    monkeypatch.setenv("OTTO_CONFORMANCE_CELLS", "3")
    _write_run(tmp_path, _unix_records())
    [line, _summary] = evidence_errors(tmp_path, run=_RUN, part="unix")
    assert "its list says cells '3', not 'all'" in line


def test_a_hermetic_runs_directory_is_refused_as_a_parts(tmp_path, exhaustive):
    _write_run(tmp_path, _unix_records(), venue="hermetic")
    [line, _summary] = evidence_errors(tmp_path, run=_RUN, part="unix")
    assert "its list says venue 'hermetic', not 'bed'" in line


def test_the_header_and_the_records_are_checked_apart(run_dir):
    """The list's own claims are one check and the records against its entries another."""
    header, entries = read_manifest(run_dir)
    assert header_errors(header, run=_RUN, part="unix") == []
    assert record_errors(run_dir, entries, run=_RUN) == []
    assert header_errors({**header, "venue": "hermetic"}, run=_RUN, part="unix")
    (run_dir / record_filename(_stamped(_seen("test2")))).unlink()
    assert header_errors(header, run=_RUN, part="unix") == [], "records are not its business"
    [line] = record_errors(run_dir, entries, run=_RUN)
    assert "was planned" in line


@pytest.mark.parametrize(
    ("content", "needle"),
    [
        pytest.param("", "is empty", id="an-empty-list"),
        pytest.param("{\n", "is not readable", id="a-torn-line"),
        pytest.param("[1, 2]\n", "is not the run's header", id="a-header-that-is-no-object"),
        pytest.param(
            '{"run": "run-1"}\n{"file": 3}\n', "line 2 is not a planned record", id="a-bad-entry"
        ),
    ],
)
def test_a_malformed_list_is_a_refusal_naming_the_file_and_not_a_traceback(
    tmp_path, content, needle
):
    (tmp_path / "expected.jsonl").write_text(content, encoding="utf-8")
    [line, summary] = evidence_errors(tmp_path, run=_RUN, part="unix")
    assert "expected.jsonl" in line
    assert needle in line
    assert "nothing was judged" in summary


def test_a_record_that_is_not_an_object_is_a_refusal_naming_the_file(run_dir):
    (run_dir / "list.json").write_text("[1]", encoding="utf-8")
    errors = evidence_errors(run_dir, run=_RUN, part="unix")
    assert any("list.json" in line and "not a record" in line for line in errors), errors


# --- the fold stays the one fold: collate --part -------------------------------------------


def _part_matrix(tmp_path: Path, committed: dict) -> Path:
    path = tmp_path / "committed.json"
    path.write_text(json.dumps(committed, indent=2) + "\n", encoding="utf-8")
    return path


def _collate_part(
    tmp_path,
    committed,
    directory,
    part="unix",
    run=_RUN,
    *more: str,
    full: bool = False,
    baseline: "dict | None" = None,
):
    """Judge *directory* as *part*: its exit code, and the matrix file it judged against.

    The baseline is `_small_matrix`'s one measured-ok cell, so a test is red only for the
    reason it names; `full=True` judges against the whole committed matrix.
    """
    if baseline is None:
        baseline = committed if full else _small_matrix(committed, "measured-ok")
    matrix = _part_matrix(tmp_path, baseline)
    code = collate_main(
        [
            "--matrix",
            str(matrix),
            "--records",
            str(directory),
            "--part",
            part,
            "--run-id",
            run,
            *more,
        ]
    )
    return code, matrix


def test_a_part_run_that_is_complete_and_green_passes_and_writes_nothing(
    tmp_path, committed, run_dir, capsys
):
    code, matrix = _collate_part(tmp_path, committed, run_dir)
    out = capsys.readouterr().out
    assert code == 0, out
    assert "BLOCKS" not in out
    assert "judged read-only" in out
    assert json.loads(matrix.read_text()) == _small_matrix(committed, "measured-ok"), "only reports"


def test_a_part_does_not_take_write(tmp_path, committed, run_dir):
    with pytest.raises(SystemExit):
        _collate_part(tmp_path, committed, run_dir, "unix", _RUN, "--write")


def test_a_part_refuses_a_directory_a_crashed_worker_left_incomplete_before_folding_anything(
    tmp_path, committed, run_dir, capsys
):
    (run_dir / record_filename(_stamped(_seen("test2")))).unlink()
    code, matrix = _collate_part(tmp_path, committed, run_dir)
    out = capsys.readouterr().out
    assert code == 1
    assert "REFUSED" in out
    assert "nothing folded" in out
    assert "element test2" in out
    assert _RUN in out
    baseline = _small_matrix(committed, "measured-ok")
    assert json.loads(matrix.read_text()) == baseline, "a refused directory moved a verdict"


def test_a_contract_the_run_never_observed_blocks_against_the_whole_matrix(
    tmp_path, committed, run_dir, capsys
):
    """The full baseline: the committed matrix has measured-ok cells of other contracts, and a
    run that observed only the roundtrip contract has lost every element of those it owns."""
    code, _ = _collate_part(tmp_path, committed, run_dir, full=True)
    out = capsys.readouterr().out
    assert code == 1, out
    lost = [ln for ln in out.splitlines() if "has no observation of" in ln]
    assert any(f"{_ROUNDTRIP} x" not in ln for ln in lost), lost


def test_a_part_needs_a_run_id_and_a_directory(tmp_path, committed):
    matrix = _part_matrix(tmp_path, committed)
    for argv in (["--part", "unix"], ["--part", "unix", "--run-id", "r"]):
        with pytest.raises(SystemExit):
            collate_main(["--matrix", str(matrix), *argv])


def _split_landing(committed: dict, before: str) -> "tuple[dict, str]":
    """A matrix in which the roundtrip row is new and untested, split from a row whose ``gnu``
    cell is a committed one at *before*, or is untested too; and that row."""
    real = "measured-ok" if before == "untested" else before
    old = next(
        row
        for row, cells in committed["cells"].items()
        if row != _ROUNDTRIP and cells[_GNU]["status"] == real
    )
    matrix = _small_matrix(committed, "untested")
    matrix["surfaces"] += [s for s in committed["surfaces"] if s["id"] == old]
    was = {"status": before} if before == "untested" else committed["cells"][old][_GNU]
    matrix["cells"][old] = {_GNU: was}
    return matrix, old


@pytest.mark.parametrize(
    ("before", "blocks"),
    [("measured-broken", False), ("measured-ok", True), ("untested", True)],
)
def test_a_part_compares_a_split_row_with_the_row_it_came_from(
    tmp_path, committed, exhaustive, capsys, monkeypatch, before, blocks
):
    """A failure the old row had is no new one, and a pass it had is lost. The judge reads the
    committed matrix alone, so where a landing reset the old row too it cannot tell, and blocks
    until the landing commits what a whole run measured."""
    baseline, old = _split_landing(committed, before)
    changes = tmp_path / "changes.json"
    changes.write_text(
        json.dumps({"splits": [{"row": old, "into": [old, _ROUNDTRIP]}]}), encoding="utf-8"
    )
    monkeypatch.setattr(_collator, "CHANGES_PATH", changes)
    directory = tmp_path / "run"
    records = [
        *_unix_records(("test1", "test3")),
        _seen("test2", outcome=FAILED),
        _backed("test2"),
    ]
    _write_run(directory, records)
    code, _ = _collate_part(tmp_path, committed, directory, baseline=baseline)
    out = capsys.readouterr().out
    line = f"{_ROUNDTRIP} x {_GNU}: run {_RUN} makes it measured-broken (was {before})"
    assert (line in out) is blocks, out
    assert (code != 0) is blocks, out

    refreshed = collate(baseline, [_stamped(record) for record in records]).matrix
    # The row's own verdict is the one compared now, whatever the old row says.
    refreshed["cells"][old] = {_GNU: {"status": "not-observable"}}
    code, _ = _collate_part(tmp_path, committed, directory, baseline=refreshed)
    assert code == 0, capsys.readouterr().out


def test_a_part_blocks_when_its_own_fold_makes_a_cell_broken(
    tmp_path, committed, exhaustive, capsys
):
    """Rule 1: the part holds the failing record, so its fold says measured-broken."""
    directory = tmp_path / "run"
    failing = _seen("test2", outcome=FAILED)
    _write_run(directory, [*_unix_records(("test1", "test3")), failing, _backed("test2")])
    code, _ = _collate_part(tmp_path, committed, directory)
    out = capsys.readouterr().out
    assert code == 1, out
    assert "the unix part BLOCKS" in out
    assert f"{_ROUNDTRIP} x {_GNU}: run {_RUN} makes it measured-broken" in out
    assert failing["cell_label"] in out


def test_a_part_blocks_on_an_element_it_owns_that_the_run_never_observed(
    tmp_path, committed, exhaustive, capsys
):
    """Rule 2, from the run's own list: test3 left the contract's domain, so nothing was planned.

    The directory is complete (nothing planned is missing) and the fold is green, so only
    the committed matrix's `observed_on` says test3 was measured before.
    """
    directory = tmp_path / "run"
    _write_run(directory, _unix_records(("test1", "test2")))
    code, _ = _collate_part(tmp_path, committed, directory)
    out = capsys.readouterr().out
    assert code == 1, out
    assert "the unix part BLOCKS" in out
    assert "measured-ok on test3" in out
    assert f"run {_RUN} has no observation of test3" in out
    assert "docs/contributing.md" in out, "it points to the one statement of what to do"


def test_a_part_does_not_block_on_an_element_the_other_part_owns(
    tmp_path, committed, exhaustive, capsys
):
    """test4 is in the committed `observed_on` and is the guests part's: not this run's to lose."""
    cell = committed["cells"][_ROUNDTRIP][_GNU]
    assert cell["status"] == "measured-ok"
    assert set(cell["observed_on"]) == set(_GNU_ELEMENTS), "premise: test4 is in observed_on"
    directory = tmp_path / "run"
    _write_run(directory, _unix_records())
    code, _ = _collate_part(tmp_path, committed, directory)
    assert code == 0, capsys.readouterr().out


# --- a record the fold drops is a blocker unless it is a skip or has no published profile ---


def _other_route(element: str, **extra) -> dict:
    """An observation of *element* at its ssh/sftp cell, beside the ssh/scp one."""
    return _observation(element, label=_bed_label(element, "ssh", "sftp"), **extra)


def test_a_malformed_xfail_beside_a_passing_observation_of_the_element_blocks(
    tmp_path, committed, exhaustive, capsys
):
    """The element is still observed by its passing route, so no element rule fires.

    The xfail that should turn the cell broken lost its outcome, so the fold drops it; the
    judge names the file and the reason instead of reading the run as green.
    """
    broken = {k: v for k, v in _other_route("test2", outcome=XFAILED).items() if k != "outcome"}
    code, out = _judged(tmp_path, committed, [*_unix_records(), broken], capsys)
    assert code == 1, out
    assert "the unix part BLOCKS" in out
    assert record_filename(broken) in out
    assert "carries no legal outcome" in out


def test_a_record_the_fold_cannot_read_is_named_with_its_file(
    tmp_path, committed, exhaustive, capsys
):
    old = {**_other_route("test2"), "format": 1}
    code, out = _judged(tmp_path, committed, [*_unix_records(), old], capsys)
    assert code == 1, out
    assert f"{record_filename(old)}: dropped by the fold" in out
    assert "not format" in out


def test_a_skip_and_a_container_record_with_no_published_profile_stay_allowed(
    tmp_path, committed, exhaustive, capsys
):
    """A skip is a statement about the run, and a container's element is in no profile."""
    skipped = _other_route("test2", outcome=SKIPPED)
    label = "bed-container[centos7-on-test1:ssh:scp]"
    container = {
        **_other_route("test1"),
        "element": "centos7-on-test1",
        "cell_label": label,
        "nodeid": f"{_observation('test1')['contract']}[{label}]",
        "profile": None,
    }
    assert profile_for("centos7-on-test1") is None, "premise: no profile publishes it"
    code, out = _judged(tmp_path, committed, [*_unix_records(), skipped, container], capsys)
    assert code == 0, out
    assert "DISCARDED 2 record(s)" in out


@pytest.mark.parametrize(
    "how", ["unknown-kind", "no-profile-and-no-element"], ids=["unknown-kind", "no-element"]
)
def test_a_part_blocks_on_a_record_of_an_unknown_kind_or_with_no_element(
    tmp_path, committed, exhaustive, capsys, how
):
    bad = _MALFORMED_XFAILS[how](_other_route("test2", outcome=XFAILED))
    code, out = _judged(tmp_path, committed, [*_unix_records(), bad], capsys)
    assert code == 1, out
    assert f"{record_filename(bad)}: dropped by the fold" in out


def test_a_real_hosts_record_that_lost_its_profile_blocks(tmp_path, committed, exhaustive, capsys):
    """Only an element in no profile may have none: test1's xfail without one is a lost failure."""
    lost = {**_other_route("test1", outcome=XFAILED), "profile": None}
    code, out = _judged(tmp_path, committed, [*_unix_records(), lost], capsys)
    assert code == 1, out
    assert f"{record_filename(lost)}: dropped by the fold" in out
    assert "names no profile column" in out


def test_two_equal_planned_identities_are_a_refusal(tmp_path, exhaustive):
    records = [_stamped(r) for r in _unix_records()]
    _write_run(tmp_path, [], planned=[*records, records[0]])
    for record in records:
        write_record(tmp_path, record)
    [line, _summary] = evidence_errors(tmp_path, run=_RUN, part="unix")
    assert "is planned twice" in line
    assert "expected.jsonl" in line


# --- the whole fold refuses malformed bed evidence too (release certification) ----------------


def _whole_fold(tmp_path, baseline: dict, records: "list[dict]", capsys, *more: str):
    """Fold *records* into a copy of *baseline* with `--write`, as `make support-matrix` does.

    Answers the exit code, the output, and whether the matrix file is byte-identical.
    """
    directory = tmp_path / "whole"
    for record in records:
        if "kind" in record:
            write_record(directory, record)
        else:
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "no-kind.json").write_text(json.dumps(record), encoding="utf-8")
    matrix = _part_matrix(tmp_path, baseline)
    before = matrix.read_bytes()
    code = collate_main(["--matrix", str(matrix), "--records", str(directory), "--write", *more])
    return code, capsys.readouterr().out, matrix.read_bytes() == before


def _with_profile(small: dict, committed: dict, profile: str) -> dict:
    """*small* with one more profile column of the committed matrix, so a record may name it."""
    column = next(p for p in committed["profiles"] if p["id"] == profile)
    cells = {
        _ROUNDTRIP: {**small["cells"][_ROUNDTRIP], profile: committed["cells"][_ROUNDTRIP][profile]}
    }
    return {**small, "profiles": [*small["profiles"], column], "cells": cells}


def _without(record: dict, *names: str) -> dict:
    return {key: value for key, value in record.items() if key not in names}


_MALFORMED_XFAILS = {
    "no-nodeid": lambda r: _without(r, "nodeid"),
    "no-outcome": lambda r: _without(r, "outcome"),
    "no-cell-label": lambda r: _without(r, "cell_label"),
    "real-host-lost-its-profile": lambda r: {**r, "profile": None},
    "another-existing-profile": lambda r: {**r, "profile": "zephyr-2.7"},
    "unknown-kind": lambda r: {**r, "kind": "mystery"},
    "no-kind": lambda r: _without(r, "kind"),
    "no-profile-and-no-element": lambda r: {**r, "profile": None, "element": ""},
}


@pytest.mark.parametrize("how", _MALFORMED_XFAILS)
def test_the_whole_fold_refuses_a_malformed_expected_failure_beside_a_passing_route(
    tmp_path, committed, capsys, how
):
    """The release's fold must not read a failure it cannot parse as a pass.

    The expected failure of test2's sftp route, malformed, beside the passing scp route of the
    same element: the cell would be `measured-ok` without it. The fold exits non-zero, names
    the file and the reason, and writes nothing.
    """
    bad = _MALFORMED_XFAILS[how](_other_route("test2", outcome=XFAILED))
    baseline = _with_profile(_small_matrix(committed, "measured-ok"), committed, "zephyr-2.7")
    code, out, unchanged = _whole_fold(tmp_path, baseline, [*_unix_records(), bad], capsys)
    assert code != 0, out
    assert (record_filename(bad) if "kind" in bad else "a record with no kind") in out, out
    assert unchanged, "a refused fold wrote the matrix"


_FRAME = "frame-session"


def _frame_session_scenario(committed: dict) -> "tuple[dict, list[dict], dict]":
    """Test4's `frame-session` routes beside a profile with exclusions of the same contract.

    The baseline holds the GNU column and Zephyr 2.7's, as committed (the second is
    `not-observable`, by exclusions). The records are test4's two passing routes with their
    controls, the Zephyr element's exclusion, and an expected failure of a third test4 route
    filed under `zephyr-2.7`: the Zephyr fold sees no observation of a Zephyr element and keeps
    its verdict, and the GNU fold still observes test4 through the passing routes.
    """
    baseline = {
        "format": committed["format"],
        "surfaces": [s for s in committed["surfaces"] if s["id"] == _FRAME],
        "profiles": [p for p in committed["profiles"] if p["id"] in (_GNU, "zephyr-2.7")],
        "cells": {
            _FRAME: {p: committed["cells"][_FRAME][p] for p in (_GNU, "zephyr-2.7")},
        },
    }
    routes = (
        "bed-unix+proxied[test4:ssh:scp:session]",
        "bed-unix+proxied[test4:telnet:scp:session]",
    )
    records = [
        record
        for label in routes
        for record in (
            _observation("test4", surface=_FRAME, label=label),
            _control("test4", surface=_FRAME, label=label),
        )
    ]
    records.append(
        _exclusion(
            "zephyr27_fat",
            surface=_FRAME,
            label="bed-zephyr[zephyr27_fat:telnet:console:session]",
        )
    )
    wrong = {
        **_observation(
            "test4",
            surface=_FRAME,
            label="bed-unix+proxied[test4:ssh:sftp:session]",
            outcome=XFAILED,
        ),
        "profile": "zephyr-2.7",
    }
    return baseline, records, wrong


def test_an_expected_failure_filed_under_another_existing_profile_blocks_the_whole_fold(
    tmp_path, committed, capsys
):
    baseline, records, wrong = _frame_session_scenario(committed)
    code, out, unchanged = _whole_fold(tmp_path, baseline, [*records, wrong], capsys)
    assert code != 0, out
    assert record_filename(wrong) in out
    assert "not the element's" in out
    assert unchanged


def test_an_expected_failure_filed_under_another_existing_profile_blocks_the_guests_part(
    tmp_path, committed, exhaustive, capsys
):
    baseline, records, wrong = _frame_session_scenario(committed)
    directory = tmp_path / "run"
    _write_run(directory, [*records, wrong], part="guests")
    code, _ = _collate_part(tmp_path, committed, directory, "guests", baseline=baseline)
    out = capsys.readouterr().out
    assert code == 1, out
    assert "the guests part BLOCKS" in out
    assert record_filename(wrong) in out


def test_the_same_scenario_without_the_wrong_profile_is_green(
    tmp_path, committed, exhaustive, capsys
):
    """The control: the routes and the exclusion alone pass the guests part."""
    baseline, records, _wrong = _frame_session_scenario(committed)
    directory = tmp_path / "run"
    _write_run(directory, records, part="guests")
    code, _ = _collate_part(tmp_path, committed, directory, "guests", baseline=baseline)
    assert code == 0, capsys.readouterr().out


def test_the_whole_fold_leaves_other_venues_and_skips_to_a_report(tmp_path, committed, capsys):
    """The default directory may hold `make conformance`'s records: those stay report-only."""
    hermetic = {**_other_route("test2"), "venue": "hermetic", "profile": None}
    skipped = _other_route("test1", outcome=SKIPPED)
    baseline = _small_matrix(committed, "measured-ok")
    code, out, _unchanged = _whole_fold(
        tmp_path, baseline, [*_unix_records(), hermetic, skipped], capsys
    )
    assert code == 0, out
    assert "DISCARDED 2 record(s)" in out


# --- what the part's judge says of the outcomes a run can have ------------------------------


def _judged(tmp_path, committed, records, capsys) -> "tuple[int, str]":
    """Write a run of *records* as the unix part and judge it: the exit code and its output."""
    directory = tmp_path / "run"
    _write_run(directory, records)
    code, _ = _collate_part(tmp_path, committed, directory)
    return code, capsys.readouterr().out


def test_a_skipped_item_is_an_element_the_run_lost(tmp_path, committed, exhaustive, capsys):
    """A skip says something about the run, not the contract: its record is not an observation.

    The run planned the record and wrote it, so the directory is complete; the committed
    matrix says test3 was measured, so the part blocks and names it.
    """
    records = [
        *_unix_records(("test1", "test2")),
        _seen("test3", outcome=SKIPPED),
        _backed("test3"),
    ]
    code, out = _judged(tmp_path, committed, records, capsys)
    assert code == 1, out
    assert f"run {_RUN} has no observation of test3" in out


def test_a_known_failure_of_a_measured_ok_cell_is_a_new_broken_cell(
    tmp_path, committed, exhaustive, capsys
):
    """An xfail is evidence the contract fails there: the cell goes `measured-broken`."""
    known = [
        _seen("test2", outcome=XFAILED),
        _control("test2", label=_ssh("test2"), outcome=XFAILED),
    ]
    code, out = _judged(tmp_path, committed, [*_unix_records(("test1", "test3")), *known], capsys)
    assert code == 1, out
    assert f"{_ROUNDTRIP} x {_GNU}: run {_RUN} makes it measured-broken" in out
    assert _ssh("test2") in out


def test_a_fold_that_refuses_a_cell_blocks_the_part(tmp_path, committed, exhaustive, capsys):
    """A pass that no control backs is refused by the fold, which is a block, not a green."""
    records = [*_unix_records(("test1", "test2")), _seen("test3")]
    code, out = _judged(tmp_path, committed, records, capsys)
    assert code == 1, out
    assert "REFUSED 1 cell(s)" in out
    assert "no positive control PASSED on" in out


# --- a part blocks whenever the fold of both would -----------------------------------------


def _small_matrix(committed: dict, status: str) -> dict:
    """The committed matrix cut to one surface and one profile, its cell at *status*.

    Small so that the many folds below are cheap; the cell is the real one's shape, ``gnu``
    with its four elements, or the bare ``untested`` a profile starts as.
    """
    cell = committed["cells"][_ROUNDTRIP][_GNU] if status == "measured-ok" else {"status": status}
    return {
        "format": committed["format"],
        "surfaces": [s for s in committed["surfaces"] if s["id"] == _ROUNDTRIP],
        "profiles": [p for p in committed["profiles"] if p["id"] == _GNU],
        "cells": {_ROUNDTRIP: {_GNU: cell}},
    }


_STATES = ("passes", "fails", "excluded", "absent", "unbacked")
"""What one element's records can say in a run: its observation passed (with its control), failed,
was a domain exclusion, there is no record of it at all, or it passed with no control to back
the pass, which the fold REFUSES."""


def _records_for(states: "dict[str, str]") -> "list[dict]":
    records: "list[dict]" = []
    for element, state in states.items():
        if state == "passes":
            records += [_observation(element), _control(element)]
        elif state == "fails":
            records.append(_observation(element, outcome=FAILED))
        elif state == "excluded":
            records.append(_exclusion(element))
        elif state == "unbacked":
            records.append(_observation(element))
    return records


def _combined_blocks(small: dict, records: "list[dict]") -> bool:
    """Whether the fold of ALL records blocks: a downgrade `make release-matrix` refuses, or a
    cell the fold refuses (`main` exits non-zero for either)."""
    result = collate(small, records)
    return not result.ok or any(t.kind == BLOCKING for t in transitions(small, result.matrix))


def _part_blocks(small: dict, records: "list[dict]", owns) -> bool:
    """Whether the part that owns *owns* blocks on its own records: a refusal, or a rule."""
    result = collate(small, [r for r in records if owns(r["element"])])
    return not result.ok or bool(part_blockers(small, result, owns, run=_RUN))


def _owners() -> "list[tuple[str, ...]]":
    """Every set of the cell's other elements the first part owns beside test1: 8 divisions."""
    rest = _GNU_ELEMENTS[1:]
    return [mine for size in range(len(rest) + 1) for mine in itertools.combinations(rest, size)]


@pytest.mark.parametrize("baseline", ["measured-ok", "untested"])
@pytest.mark.parametrize("extra", _owners(), ids=["+".join(m) or "test1-alone" for m in _owners()])
def test_whenever_the_fold_of_both_parts_blocks_one_of_the_parts_does(committed, baseline, extra):
    """Over every pair of parts of one cell and every run its four elements can have.

    The first part owns test1 and *extra*, the second owns the rest, so every unordered
    division of the cell's elements is here. Each element's run is one of :data:`_STATES`,
    which is 625 runs, from a baseline that was measured-ok on all four or untested. Whenever
    the fold of all the records blocks, at least one part, judged on its own records alone,
    does: a new broken cell is in the part that holds the record, and a lost measured-ok is
    every element of `observed_on` lost, each in its owner.
    """
    small = _small_matrix(committed, baseline)
    first = frozenset({"test1", *extra})
    second = frozenset(_GNU_ELEMENTS) - first
    blocked = 0
    for states in itertools.product(_STATES, repeat=len(_GNU_ELEMENTS)):
        records = _records_for(dict(zip(_GNU_ELEMENTS, states, strict=True)))
        if not records or not _combined_blocks(small, records):
            continue
        blocked += 1
        judged = (first.__contains__, second.__contains__)
        assert any(_part_blocks(small, records, owns) for owns in judged), (
            f"the fold of both blocks for {states} but neither part did "
            f"(the first owns {sorted(first)})"
        )
    assert blocked, "the combined fold never blocked, so this compared nothing"


def test_a_part_that_loses_one_element_blocks_where_the_fold_of_both_would_not(committed):
    """The stricter case, wanted: test3 is lost, test1, test2 and test4 remain, and so the
    combined cell stays measured-ok while the part that owns test3 refuses."""
    small = _small_matrix(committed, "measured-ok")
    records = _records_for(
        {"test1": "passes", "test2": "passes", "test3": "absent", "test4": "passes"}
    )
    assert not _combined_blocks(small, records)
    assert _part_blocks(small, records, frozenset({"test1", "test2", "test3"}).__contains__)
    assert not _part_blocks(small, records, frozenset({"test4"}).__contains__)


def test_every_element_of_a_measured_ok_cell_excluded_in_two_steps_blocks_at_each(committed):
    """First test4 (the guests part's) is excluded, then test1 to test3 (the unix part's).

    Step one: the cell stays measured-ok on three elements, so the fold of both does not
    block, and the guests part does (it lost test4). Step two runs against the matrix step one
    committed (whole `make conformance-bed` runs commit it): every element is now excluded,
    the cell would lose its verdict, and the unix part blocks for the three it lost while the
    guests part owns nothing in `observed_on`.
    """
    unix = frozenset({"test1", "test2", "test3"}).__contains__
    guests = frozenset({"test4"}).__contains__
    small = _small_matrix(committed, "measured-ok")

    first = _records_for(
        {"test1": "passes", "test2": "passes", "test3": "passes", "test4": "excluded"}
    )
    assert not _combined_blocks(small, first)
    assert _part_blocks(small, first, guests)
    assert not _part_blocks(small, first, unix)
    committed_after = collate(small, first).matrix
    assert committed_after["cells"][_ROUNDTRIP][_GNU]["observed_on"] == ["test1", "test2", "test3"]

    second = _records_for(dict.fromkeys(_GNU_ELEMENTS, "excluded"))
    assert _combined_blocks(committed_after, second)
    assert _part_blocks(committed_after, second, unix)
    assert not _part_blocks(committed_after, second, guests)


def test_the_lost_elements_of_a_run_are_those_it_owns_and_never_observed():
    """The pure rule: measured-ok cells only, the part's elements only, observation only."""
    baseline = {
        "cells": {
            "s": {
                "p": {"status": "measured-ok", "observed_on": ["a", "b", "c"]},
                "q": {"status": "measured-broken", "observed_on": ["a"]},
            }
        }
    }
    seen = {("s", "p", "a"), ("s", "q", "a")}
    assert lost_elements(baseline, seen, {"a", "b"}.__contains__) == [("s", "p", "b")]
    assert lost_elements(baseline, seen, lambda _e: True) == [("s", "p", "b"), ("s", "p", "c")]
    assert lost_elements(baseline, seen, lambda _e: False) == []


def test_only_a_new_broken_cell_is_a_part_fold_blocker():
    """A part's fold holds only its elements, so a lost measured-ok is no blocker by status."""
    ok = {"cells": {"s": {"p": {"status": "measured-ok"}}}}
    broken = {"cells": {"s": {"p": {"status": "measured-broken"}}}}
    lost = {"cells": {"s": {"p": {"status": "not-observable"}}}}
    assert [t.new for t in new_broken(ok, broken)] == ["measured-broken"]
    assert new_broken(broken, broken) == []
    assert new_broken(ok, lost) == []


# --- a real session writes what it listed -----------------------------------------------------


def _files(directory: Path) -> "set[str]":
    return {path.name for path in directory.glob("*.json")}


@pytest.mark.parametrize(
    ("contract", "also", "plugin", "workers"),
    [
        pytest.param(_EXEC_CONTRACT, (_EXEC_CONTROL,), "", 0, id="a-contract-and-its-control"),
        pytest.param(
            _TRANSFER_CONTRACT, (), _INJECT_DOMAIN_NARROWING, 0, id="a-contract-with-exclusions"
        ),
        pytest.param(
            _TRANSFER_CONTRACT,
            (),
            _INJECT_DOMAIN_NARROWING,
            2,
            id="two-workers-write-one-whole-list-and-each-exclusion-once",
        ),
    ],
)
def test_a_real_run_leaves_exactly_the_records_it_listed_all_with_its_run_id(
    tmp_path, contract, also, plugin, workers
):
    """The list is built before the first test and the records after each: they are one decision.

    A real hermetic session, so the names the run planned are the names its hooks wrote,
    controls and domain exclusions included, and the records pass the check the judge makes of
    them against the list. (The list's own claims, the part and the venue, are the part targets':
    a hermetic session has neither, and `header_errors` is tested apart.) Under two xdist
    workers every worker collects the whole selection and writes the same list and the same
    exclusions, so what is left is one whole list and one file for each record, none half
    written or doubled.
    """
    selected, records = _run_conformance(
        tmp_path,
        contract,
        plugin,
        also=also,
        env={"OTTO_CONFORMANCE_RUN": "real-1"},
        workers=workers,
    )
    directory = tmp_path / "observations"
    header, entries = read_manifest(directory)
    assert header["run"] == "real-1"
    assert header["part"] is None
    assert header["cells"] == "all"
    assert {r["run"] for r in records} == {"real-1"}
    assert {e["file"] for e in entries} == _files(directory)
    assert len(entries) == len(records), "no record is planned twice"
    assert {e["kind"] for e in entries} >= {"observation"}
    if also:
        assert {e["kind"] for e in entries} >= {CONTROL}
    if plugin:
        assert {e["kind"] for e in entries} >= {DOMAIN_EXCLUSION}, "premise: the narrowing excludes"
    assert record_errors(directory, entries, run="real-1") == []
    assert len({e["file"] for e in entries}) == len(entries), "the list names no record twice"
    assert selected


def test_a_run_with_no_id_writes_no_list_and_stamps_nothing(tmp_path):
    """A by-hand run of the whole suite is as it was: no list, no run id on its records."""
    _selected, records = _run_conformance(tmp_path, _EXEC_CONTRACT, env={RUN_ENV_VAR: ""})
    assert records
    assert all("run" not in record for record in records)
    assert read_manifest(tmp_path / "observations") is None


# --- day one: no part's first run blocks on the matrix as committed (hostless) ----------------


@pytest.fixture(scope="module")
def planned_by_part(tmp_path_factory) -> "dict[str, list[dict]]":
    """What each part's run plans to leave, read from a real collection of the bed selection."""
    plans = {}
    for part in ("unix", "guests"):
        observations = tmp_path_factory.mktemp(f"plan-{part}")
        collect_conformance_nodeids(bed=True, part=part, observations=observations)
        manifest = read_manifest(observations)
        assert manifest is not None, f"the {part} collection wrote no list of its records"
        plans[part] = manifest[1]
    return plans


@pytest.mark.parametrize("part", ["unix", "guests"])
def test_a_part_plans_every_element_the_committed_matrix_says_it_owns_and_measured(
    committed, planned_by_part, part
):
    """The (surface, element) pairs a part plans an observation of, through the judge's rule.

    `lost_elements` over the committed matrix must be empty, or the part's first run blocks.
    A pair the matrix names and no part plans is an element a run no longer observes.
    """
    observed = set()
    for entry in planned_by_part[part]:
        surface = surface_for(entry["contract"])
        if entry["kind"] == "observation" and surface is not None:
            observed.add((surface.id, profile_for(entry["element"]), entry["element"]))
    lost = lost_elements(committed, observed, lambda element: part_of_element(element) == part)
    assert not lost, (
        f"the {part} part plans no observation of {lost}, which the committed matrix says "
        f"were measured: a domain was narrowed, or a host left the lab. Accept it from a "
        f"whole run: run "
        f"`make conformance-bed CONFORMANCE_CELLS=all PYTEST_ADDOPTS=`, "
        f"run `make support-matrix`, commit the matrix "
        f'(docs/contributing.md, "The parts of `conformance-bed`")'
    )
