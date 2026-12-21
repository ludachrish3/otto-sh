"""What each versioned guest kernel's loader does with each version control, as measured.

Each row below is a measurement on the plain images, one fresh boot per case: 2.6.16
(both word sizes), 2.6.25 and 2.6.32 by hand, 3.13 to 6.17 on the probe images. The
table the version controls assert from (``LOADER_ON_VERSIONED``) must say exactly this.
"""

import pytest

from tests._fixtures.kmodcov_loader import (
    CONTROLS,
    INSMOD_REFUSAL_WORDING,
    LIBRARY_WITHOUT_EXPORT_CRCS,
    LOADER_ON_VERSIONED,
    NO_TABLE,
    ONE_ENTRY_MISSING,
    WRONG_CRC,
    expected_loads,
    insmod_attempts,
    insmod_refusal_reason,
    insmod_refusal_wording,
    insmod_refused_with,
    load_plan,
    loader_outcome,
    positive_loads,
    refusal_errno,
    series_of,
)

pytestmark = pytest.mark.interpreter_agnostic

M, S, L, LIB = "otto_kmod_demo", "kmodcov_register", "struct_module", "otto_kmodcov"
TAKEN = ("__gcov_init", "__gcov_merge_add", "kmodcov_register", "kmodcov_unregister")
OLD = ("2.6.16", "2.6.25")
STRICT = ("2.6.32", "3.13", "4.4")
LENIENT = ("5.4", "5.15", "6.17")


def _loads(series: str, control: str, layout: str = L):
    return expected_loads(
        LOADER_ON_VERSIONED[series][control],
        module=M,
        symbol=S,
        layout=layout,
        library=LIB,
        taken=TAKEN,
    )


def test_the_table_covers_every_measured_kernel_and_control():
    assert sorted(LOADER_ON_VERSIONED) == sorted([*OLD, *STRICT, *LENIENT])
    assert CONTROLS == (NO_TABLE, ONE_ENTRY_MISSING, WRONG_CRC, LIBRARY_WITHOUT_EXPORT_CRCS)
    for row in LOADER_ON_VERSIONED.values():
        assert tuple(row) == CONTROLS


@pytest.mark.parametrize("series", OLD)
def test_an_old_loader_takes_an_unversioned_module_and_taints(series):
    outcome = LOADER_ON_VERSIONED[series][NO_TABLE]
    assert outcome.forced
    assert _loads(series, NO_TABLE) == [
        (M, True, [f'{M}: no version for "{L}" found: kernel tainted.'])
    ]


@pytest.mark.parametrize("series", [*STRICT, *LENIENT])
def test_a_later_loader_refuses_an_unversioned_module_without_a_line(series):
    assert not LOADER_ON_VERSIONED[series][NO_TABLE].forced
    assert _loads(series, NO_TABLE, "module_layout") == [(M, False, [])]


@pytest.mark.parametrize("series", OLD)
def test_an_old_loader_takes_a_module_missing_an_entry_and_taints(series):
    assert LOADER_ON_VERSIONED[series][ONE_ENTRY_MISSING].forced
    assert _loads(series, ONE_ENTRY_MISSING) == [
        (M, True, [f'{M}: no version for "{S}" found: kernel tainted.'])
    ]


@pytest.mark.parametrize("series", STRICT)
def test_2_6_32_to_4_4_refuse_a_module_missing_an_entry(series):
    assert not LOADER_ON_VERSIONED[series][ONE_ENTRY_MISSING].forced
    assert _loads(series, ONE_ENTRY_MISSING) == [
        (M, False, [f"{M}: no symbol version for {S}", f"{M}: Unknown symbol {S}"])
    ]


@pytest.mark.parametrize("series", LENIENT)
def test_5_4_on_warn_once_and_take_a_module_missing_an_entry(series):
    assert not LOADER_ON_VERSIONED[series][ONE_ENTRY_MISSING].forced
    assert _loads(series, ONE_ENTRY_MISSING) == [(M, True, [f"{M}: no symbol version for {S}"])]


@pytest.mark.parametrize("series", [*OLD, *STRICT, *LENIENT])
def test_every_loader_refuses_a_wrong_crc(series):
    assert not LOADER_ON_VERSIONED[series][WRONG_CRC].forced
    assert _loads(series, WRONG_CRC) == [
        (M, False, [f"{M}: disagrees about version of symbol {S}", f"{M}: Unknown symbol {S}"])
    ]


@pytest.mark.parametrize("series", OLD)
def test_an_old_loader_takes_a_library_without_export_crcs_and_its_consumer(series):
    assert LOADER_ON_VERSIONED[series][LIBRARY_WITHOUT_EXPORT_CRCS].forced
    assert _loads(series, LIBRARY_WITHOUT_EXPORT_CRCS) == [
        (LIB, True, [f"{LIB}: No versions for exported symbols. Tainting kernel."]),
        (M, True, []),
    ]


@pytest.mark.parametrize("series", [*STRICT, *LENIENT])
def test_a_later_loader_refuses_the_library_silently_and_its_consumer_by_symbol(series):
    assert not LOADER_ON_VERSIONED[series][LIBRARY_WITHOUT_EXPORT_CRCS].forced
    assert _loads(series, LIBRARY_WITHOUT_EXPORT_CRCS) == [
        (LIB, False, []),
        (M, False, [f"{M}: Unknown symbol {t}" for t in TAKEN]),
    ]


@pytest.mark.parametrize(
    ("release", "series"),
    [
        ("2.6.16.62", "2.6.16"),
        ("2.6.25.20", "2.6.25"),
        ("2.6.32.71", "2.6.32"),
        ("3.13.11", "3.13"),
        ("4.4.302", "4.4"),
        ("5.4.288", "5.4"),
        ("5.15.170", "5.15"),
        ("6.17.13", "6.17"),
    ],
)
def test_a_release_reads_as_its_series(release, series):
    assert series_of(release) == series
    assert loader_outcome(release, WRONG_CRC) is LOADER_ON_VERSIONED[series][WRONG_CRC]


def test_an_unmeasured_kernel_is_refused_by_name():
    with pytest.raises(KeyError, match=r"3\.2\.0"):
        loader_outcome("3.2.0", NO_TABLE)


@pytest.mark.parametrize(
    ("busybox", "release", "attempts"),
    [
        ("1.35.0", "6.17.13", 2),
        ("1.35.0", "3.13.11", 2),
        ("1.35.0", "2.6.32.71", 1),
        ("1.35.0", "2.6.16.62", 1),
        ("1.21.1", "5.15.170", 1),
        ("1.21.1", "2.6.16.62", 1),
    ],
)
def test_a_refused_insmod_tries_the_kernel_once_or_twice(busybox, release, attempts):
    assert insmod_attempts(busybox, release) == attempts


def test_an_unknown_busybox_is_refused_by_name():
    with pytest.raises(KeyError, match=r"1\.99\.0"):
        insmod_attempts("1.99.0", "6.17.13")


def test_a_refused_load_prints_its_lines_once_per_attempt_and_the_library_loads_first():
    loads = expected_loads(
        LOADER_ON_VERSIONED["6.17"][WRONG_CRC],
        module=M,
        symbol=S,
        layout="module_layout",
        library=LIB,
        taken=TAKEN,
    )
    plan = load_plan(loads, library=LIB, attempts=2)
    block = [f"{M}: disagrees about version of symbol {S}", f"{M}: Unknown symbol {S}"]
    assert plan == [(LIB, True, []), (M, False, block * 2)]


def test_a_load_that_succeeds_prints_once_and_a_library_control_is_not_preceded():
    loads = expected_loads(
        LOADER_ON_VERSIONED["5.4"][LIBRARY_WITHOUT_EXPORT_CRCS],
        module=M,
        symbol=S,
        layout="module_layout",
        library=LIB,
        taken=TAKEN,
    )
    plan = load_plan(loads, library=LIB, attempts=2)
    assert plan[0] == (LIB, False, [])
    assert plan[1] == (M, False, [f"{M}: Unknown symbol {t}" for t in TAKEN] * 2)
    warned = expected_loads(
        LOADER_ON_VERSIONED["5.4"][ONE_ENTRY_MISSING],
        module=M,
        symbol=S,
        layout="module_layout",
        library=LIB,
        taken=TAKEN,
    )
    assert load_plan(warned, library=LIB, attempts=2) == [
        (LIB, True, []),
        (M, True, [f"{M}: no symbol version for {S}"]),
    ]


@pytest.mark.parametrize(
    ("busybox", "errno", "wording"),
    [
        ("1.35.0", "ENOEXEC", "invalid module format"),
        ("1.35.0", "ENOENT", "unknown symbol in module, or unknown parameter"),
        ("1.35.0", "EINVAL", "Invalid argument"),
        ("1.21.1", "ENOEXEC", "invalid module format"),
        ("1.21.1", "ENOENT", "unknown symbol in module or invalid parameter"),
        ("1.21.1", "EINVAL", "invalid parameter"),
    ],
)
def test_insmod_names_each_measured_refusal_in_its_own_words(busybox, errno, wording):
    assert insmod_refusal_wording(busybox, errno) == wording


def test_an_unmeasured_busybox_or_refusal_is_refused_by_name():
    with pytest.raises(KeyError, match=r"1\.99\.0"):
        insmod_refusal_wording("1.99.0", "ENOEXEC")
    with pytest.raises(KeyError, match="EPERM"):
        insmod_refusal_wording("1.35.0", "EPERM")


@pytest.mark.parametrize(
    ("release", "lines", "errno"),
    [
        # A refusal with no line of its own: the module's format (no table, no CRCs).
        ("6.17.13", [], "ENOEXEC"),
        ("2.6.32.71", [], "ENOEXEC"),
        # Up to 2.6.32 every unresolved symbol is ENOENT, version faults included.
        ("2.6.32.71", [f"{M}: disagrees about version of symbol {S}"], "ENOENT"),
        ("2.6.16.62", [f"{M}: Unknown symbol {S}"], "ENOENT"),
        # From 3.13 a version fault is EINVAL, a symbol not exported ENOENT.
        ("3.13.11", [f"{M}: no symbol version for {S}", f"{M}: Unknown symbol {S}"], "EINVAL"),
        ("6.17.13", [f"{M}: disagrees about version of symbol {S}"], "EINVAL"),
        ("5.4.288", [f"{M}: Unknown symbol {S}"], "ENOENT"),
    ],
)
def test_a_refusal_s_errno_follows_from_the_kernel_and_its_lines(release, lines, errno):
    assert refusal_errno(release, lines) == errno


def _plan(series: str, control: str):
    loads = expected_loads(
        LOADER_ON_VERSIONED[series][control],
        module=M,
        symbol=S,
        layout="module_layout",
        library=LIB,
        taken=TAKEN,
    )
    return load_plan(loads, library=LIB, attempts=1)


@pytest.mark.parametrize(
    ("series", "control", "loads"),
    [
        # Refused, the library resident and the boot untainted: the good demo must load.
        ("6.17", WRONG_CRC, (M,)),
        ("2.6.16", WRONG_CRC, (M,)),
        ("3.13", NO_TABLE, (M,)),
        ("3.13", ONE_ENTRY_MISSING, (M,)),
        ("5.4", NO_TABLE, (M,)),
        # The bare library refused cleanly, its consumer too: the good library and demo.
        ("2.6.32", LIBRARY_WITHOUT_EXPORT_CRCS, (LIB, M)),
        ("6.17", LIBRARY_WITHOUT_EXPORT_CRCS, (LIB, M)),
        # The defective module loaded, or the kernel is tainted: nothing to prove.
        ("2.6.16", NO_TABLE, ()),
        ("5.4", ONE_ENTRY_MISSING, ()),
        ("2.6.16", LIBRARY_WITHOUT_EXPORT_CRCS, ()),
        ("2.6.25", LIBRARY_WITHOUT_EXPORT_CRCS, ()),
    ],
)
def test_the_positive_control_loads_what_a_refusal_left_out_on_a_clean_boot(series, control, loads):
    outcome = LOADER_ON_VERSIONED[series][control]
    plan = _plan(series, control)
    assert positive_loads(plan, library=LIB, consumer=M, forced=outcome.forced) == loads


@pytest.mark.parametrize("busybox", sorted(INSMOD_REFUSAL_WORDING))
def test_each_refusal_is_told_from_every_other_by_its_whole_reason(busybox):
    wordings = INSMOD_REFUSAL_WORDING[busybox]
    for errno in wordings:
        for other, said in wordings.items():
            out = f"insmod: can't insert '/tmp/kmodcov/otto_kmod_demo.ko': {said}"
            assert insmod_refused_with(out, busybox, errno) is (other == errno), (errno, said)


def test_the_refusal_reason_is_the_whole_rest_of_insmods_line():
    out = "insmod: can't insert '/tmp/kmodcov/otto_kmodcov.ko': invalid module format"
    assert insmod_refusal_reason(out) == "invalid module format"
    assert not insmod_refused_with(out + " (extra)", "1.35.0", "ENOEXEC")


def test_an_output_without_insmods_refusal_line_is_refused():
    with pytest.raises(AssertionError, match="can't insert"):
        insmod_refusal_reason("Segmentation fault")
