"""The coverage-method comparison: what one workload counts, and how two stores are compared.

A kernel-gcov twin (``kg54-64-gcov``) is its base guest's kernel built with the
kernel's own gcov. The demo runs the same workload twice: built against
otto_kmodcov on the base guest (the ``module`` method, counters dumped into the
product's ``cov_dir``), and built with ``GCOV_PROFILE := y`` on the twin (the
``kernel`` method, counters read from ``/sys/kernel/debug/gcov``). Both stores
come from the same sources and the same gcc, so every line and branch counter
of the demo's own units (:data:`DEMO_UNITS`) must agree, absent from absent and
zero from zero, unless an entry of :data:`EXCEPTIONS` names the difference and
why.
"""

import copy
import dataclasses
from pathlib import Path

from otto.coverage.store.model import CoverageStore
from tests.e2e.cov._project5_build import DEMO_SRC

METHOD_NAMES = ("module", "kernel")

DEMO_UNITS = tuple(
    sorted(
        p.name
        for p in DEMO_SRC.glob("*.c")
        if not p.name.startswith("kmodcov_") and not p.name.endswith(".mod.c")
    )
)
"""The units the comparison reads: the demo's own sources, the ones both builds compile.
``fault_injection/demo_fail.c`` is not one: it is never instrumented, and only a
kernel with the fault injector links it.

A build leaves kbuild's generated ``*.mod.c`` beside them; ``kmodcov_begin.c``
and ``kmodcov_end.c`` bracket the library's constructor table and are built
only for the module method. The module method's store also holds the second
consumer (``otto_kmod_demo2``), which project5's test loads to prove the
library serves two consumers at once; the kernel method has no library and no
second consumer, so neither belongs in the comparison.
"""

MIX = [
    "limit 3",
    "enqueue 1",
    "enqueue 2",
    "enqueue 3",
    "enqueue 4",
    "enqueue 5",
    "enqueue 6",
    "drain",
]
"""Six enqueues into a queue of three (three refused full), then one drain."""

SECOND = ["limit 2", "enqueue 7", "drain"]
"""After the first fetch: one enqueue into the emptied queue, then one drain."""

WORKLOAD = [*MIX, *SECOND, "unload"]
"""The commands in order; ``unload`` is the product's, the rest the demo's."""

PHASES = ("first", "after_reset", "final")
"""Where the counters are read, one ``otto test --cov`` run and report each: after MIX
with the module loaded; after the second sequence, still loaded; after the unload.

``otto test --cov`` always cleans after its fetch (``clean_after_fetch``), through
the product's own reset, so each phase's store holds only what ran since the
previous phase's fetch: ``after_reset`` holds the second sequence, ``final`` the
exit routine alone. That clean is the reset under test: the workload has no reset
step of its own, which would repeat the same call on the same loaded module.
"""


def _line(unit: str, needle: str, *, after: int = 0, whole: bool = False) -> "tuple[str, int]":
    """``(unit, line)`` of the first line of *unit* past line *after* that holds *needle*.

    *whole* asks for a line that is *needle* alone, less its indentation.
    """
    lines = (DEMO_SRC / unit).read_text().splitlines()
    for i, text in enumerate(lines[after:], start=after + 1):
        if (text.strip() == needle) if whole else (needle in text):
            return (unit, i)
    raise AssertionError(f"{needle!r} not found in {unit} past line {after}")


ENQUEUED = _line("demo_policy.c", "q->enqueued++;")
DRAINED = _line("demo_policy.c", "q->drained += n;")
ENQUEUE_CALLS = _line("demo_main.c", "err = demo_enqueue(&queue, (int)req.arg);")
INIT_LINE = _line("demo_main.c", 'pr_info("loaded, queue capacity')
EXIT_LINE = _line("demo_main.c", 'pr_info("unloaded after')
"""The exit routine's last statement before ``KMODCOV_EXIT()``: both methods count the exit here.

The module method dumps inside ``KMODCOV_EXIT()``, so this line, and the
``KMODCOV_EXIT()`` line itself, are counted before the dump; the closing brace
after it runs after the dump and stays 0 in that store (see :data:`EXCEPTIONS`).
"""
FULL_CHECK = _line("demo_policy.c", "if (q->len == q->cap) {")
"""The full-queue test every enqueue makes: a two-armed branch."""

# The lines KMODCOV_INIT() and KMODCOV_EXIT() expand to code in the module build only.
INIT_CALL = _line("demo_main.c", "int err = KMODCOV_INIT();")
INIT_CHECK = _line("demo_main.c", "if (err)", after=INIT_CALL[1], whole=True)
QUEUE_INIT = _line("demo_main.c", "err = demo_queue_init(&queue", after=INIT_CALL[1])
QUEUE_CHECK = _line("demo_main.c", "if (err) {", after=QUEUE_INIT[1], whole=True)
INIT_EXIT = _line("demo_main.c", "KMODCOV_EXIT();", after=INIT_CALL[1])
INIT_RETURN = _line("demo_main.c", "return err;", after=INIT_EXIT[1])
EXIT_CALL = _line("demo_main.c", "KMODCOV_EXIT();", after=EXIT_LINE[1])
EXIT_END = _line("demo_main.c", "}", after=EXIT_CALL[1])

_LINES = {
    "first": {ENQUEUED: 3, DRAINED: 1, ENQUEUE_CALLS: 6, INIT_LINE: 1, EXIT_LINE: 0},
    "after_reset": {ENQUEUED: 1, DRAINED: 1, ENQUEUE_CALLS: 1, INIT_LINE: 0, EXIT_LINE: 0},
    # The first two phases' counts were cleaned after their fetches: the exit alone.
    "final": {ENQUEUED: 0, DRAINED: 0, ENQUEUE_CALLS: 0, INIT_LINE: 0, EXIT_LINE: 1},
}
_BRANCHES = {
    # The arms' counts, sorted: MIX finds the queue full three times of six.
    "first": {FULL_CHECK: (3, 3)},
    # The one enqueue of the second sequence finds the queue empty.
    "after_reset": {FULL_CHECK: (0, 1)},
    # No enqueue since the last fetch's clean.
    "final": {FULL_CHECK: (0, 0)},
}

Where = "tuple[str, int]"
EXPECTED_LINES: "dict[str, dict[str, dict[Where, int]]]" = {
    m: copy.deepcopy(_LINES) for m in METHOD_NAMES
}
"""Per method and phase, the exact hits of each named line; both methods count alike."""

EXPECTED_BRANCHES: "dict[str, dict[str, dict[Where, tuple[int, ...]]]]" = {
    m: copy.deepcopy(_BRANCHES) for m in METHOD_NAMES
}
"""Per method and phase, each named branch line's arm counts, sorted, as gcov 9 on reads them."""

ARMS_AS_TAKEN_GCOV = ((4, 9), (9, 0))
"""The gcov releases, first included and first excluded, whose output says only whether an arm ran.

gcov 4.9 to 8 write the text intermediate format (``-i``), whose branch rows say
only taken or not taken, and otto reads those as 1 and 0
(``otto.coverage.capture.gcov_intermediate``). gcov 9 on writes JSON and gcov 4.8
and older the classic ``.gcov`` text, both with each arm's count. Line counts are
exact on every gcov.
"""


def gcov_release(version: str) -> "tuple[int, int]":
    """``(major, minor)`` of a gcc version string such as ``5.4.0``."""
    major, minor = version.split(".")[:2]
    return (int(major), int(minor))


def expected_branches(
    method: str, phase: str, gcov: "tuple[int, int]"
) -> "dict[Where, tuple[int, ...]]":
    """:data:`EXPECTED_BRANCHES` as a guest whose gcov release is *gcov* reports them.

    Within :data:`ARMS_AS_TAKEN_GCOV` an arm reads 1 when it was taken at all.
    """
    want = EXPECTED_BRANCHES[method][phase]
    first, after = ARMS_AS_TAKEN_GCOV
    if not first <= gcov < after:
        return dict(want)
    return {where: tuple(sorted(min(n, 1) for n in arms)) for where, arms in want.items()}


@dataclasses.dataclass(frozen=True)
class MethodException:
    """One counter the two methods are known to count differently at one phase, and why."""

    phase: str
    file: str
    line: int
    counter: str
    """``line``, or ``branch <block>.<arm>``."""
    versions: "tuple[str, ...]"
    """The kernel series it was measured on; the caller passes only those that apply."""
    expected_module: "int | None"
    """The module method's count; None when it holds no such counter."""
    expected_kernel: "int | None"
    reason: str


Key = "tuple[str, str, int, str]"


def exception_keys(exceptions: "list[MethodException]") -> "dict[Key, MethodException]":
    """*exceptions* by ``(phase, file, line, counter)``; a key named twice is a ValueError."""
    keyed: "dict[Key, MethodException]" = {}
    for e in exceptions:
        key = (e.phase, e.file, e.line, e.counter)
        if key in keyed:
            raise ValueError(f"two method exceptions name {e.phase} {e.file}:{e.line} {e.counter}")
        keyed[key] = e
    return keyed


_MODULE_ONLY = (
    "KMODCOV_INIT() and KMODCOV_EXIT() expand to code only in the module method's build; "
    "the kernel method's build has no such statement"
)
_AFTER_DUMP = (
    "the module method dumps inside KMODCOV_EXIT(), before the closing brace's block runs; "
    "the kernel keeps counting to the routine's end"
)


def _measured(
    versions: "tuple[str, ...]",
    rows: "list[tuple[str, Where, str, int | None, int | None, str]]",
) -> "list[MethodException]":
    return [
        MethodException(phase, file, line, counter, versions, m, k, reason)
        for phase, (file, line), counter, m, k, reason in rows
    ]


def _module_only_rows(phase: str, init: int, exit_call: int) -> "list":
    """The module-build-only counters of *phase*: the init routine's library calls, the exit's."""
    return [
        (phase, INIT_CALL, "line", init, None, _MODULE_ONLY),
        (phase, INIT_CHECK, "line", init, None, _MODULE_ONLY),
        (phase, INIT_CHECK, "branch 0.0", init, None, _MODULE_ONLY),
        (phase, INIT_CHECK, "branch 0.1", 0, None, _MODULE_ONLY),
        (phase, INIT_EXIT, "line", 0, None, _MODULE_ONLY),
        (phase, INIT_RETURN, "line", 0, None, _MODULE_ONLY),
        (phase, EXIT_CALL, "line", exit_call, None, _MODULE_ONLY),
    ]


_ARMS_ORDER = (
    "the init routine's code before this test differs between the builds, and gcc numbers "
    "this test's two arms the other way round; each method counts the not-taken arm once"
)

EXCEPTIONS: "list[MethodException]" = _measured(
    # Measured on the bed, the same counts on each: kg313-64 / kg313-64-gcov (gcc 4.8),
    # kg44-64 / kg44-64-gcov (gcc 5.4), kg54-64 / kg54-64-gcov (gcc 9.4),
    # kg515-64 / kg515-64-gcov and kg515-32 / kg515-32-gcov (gcc 11.4),
    # kg617-64 / kg617-64-gcov (gcc 15.2).
    ("3.13", "4.4", "5.4", "5.15", "6.17"),
    [
        *_module_only_rows("first", 1, 0),
        ("first", QUEUE_CHECK, "branch 0.0", 0, 1, _ARMS_ORDER),
        ("first", QUEUE_CHECK, "branch 0.1", 1, 0, _ARMS_ORDER),
        *_module_only_rows("after_reset", 0, 0),
        *_module_only_rows("final", 0, 1),
        ("final", EXIT_END, "line", 0, 1, _AFTER_DUMP),
    ],
)
"""The known differences, per series. An entry no comparison uses is itself a finding."""
exception_keys(EXCEPTIONS)


@dataclasses.dataclass(frozen=True)
class MethodsPair:
    """Both methods' results for one twin, saved where the run's results go."""

    base: str
    twin: str
    module_dir: Path
    kernel_dir: Path
    module: "dict[str, CoverageStore]"
    """Each phase's store, by :data:`PHASES` name."""
    kernel: "dict[str, CoverageStore]"
    base_release: str
    twin_release: str
    base_image: str
    """The digest of the kernel image the module method's boot was checked against."""
    twin_image: str


def expectation_findings(
    method: str, phase: str, store: CoverageStore, gcov: "tuple[int, int]"
) -> "list[str]":
    """Where *store* is not exactly what *method* counts at *phase*, read by gcov release *gcov*."""
    found = _counters(store)
    findings = []
    for (name, lineno), want in EXPECTED_LINES[method][phase].items():
        got = found.get((name, lineno, "line"))
        if got != want:
            findings.append(f"{method} {phase}: {name}:{lineno} line is {_show(got)}, not {want}")
    for (name, lineno), want_arms in expected_branches(method, phase, gcov).items():
        arms = tuple(
            sorted(
                n for (f, ln, c), n in found.items() if (f, ln) == (name, lineno) and c != "line"
            )
        )
        if arms != want_arms:
            findings.append(f"{method} {phase}: {name}:{lineno} arms are {arms}, not {want_arms}")
    return findings


def _counters(store: CoverageStore) -> "dict[tuple[str, int, str], int]":
    """Every line and branch counter of :data:`DEMO_UNITS` in *store*.

    Keyed ``(file, line, counter)``.
    """
    found: "dict[tuple[str, int, str], int]" = {}
    for record in store.files():
        name = Path(record.path).name
        if name not in DEMO_UNITS:
            continue
        for lineno, line in record.lines.items():
            found[(name, lineno, "line")] = line.hits.total()
            for b in line.branches:
                found[(name, lineno, f"branch {b.block}.{b.branch}")] = b.hits.total()
    return found


def _emptiness(method: str, store: CoverageStore) -> "list[str]":
    files = [r for r in store.files() if Path(r.path).name in DEMO_UNITS]
    if not files:
        return [f"{method} store holds no file"]
    held = {Path(r.path).name for r in files}
    findings = [f"{method} store holds no {unit}" for unit in DEMO_UNITS if unit not in held]
    if not any(r.lines for r in files):
        findings.append(f"{method} store holds no line")
    if not any(line.branches for r in files for line in r.lines.values()):
        findings.append(f"{method} store holds no branch")
    return findings


def _show(value: "int | None") -> str:
    return "absent" if value is None else str(value)


def compare(
    phase: str,
    module: CoverageStore,
    kernel: CoverageStore,
    exceptions: "list[MethodException]",
) -> "list[str]":
    """Every way *module* and *kernel* disagree at *phase*, less what *exceptions* excuse.

    Only :data:`DEMO_UNITS` are compared, and one missing from either store is a
    finding. A counter one store holds and the other does not is reported as
    absent, not as a zero; an exception of *phase* excuses one counter only when
    both counts are the ones it names, and one that excuses nothing is a finding
    of its own.
    """
    findings = [*_emptiness("module", module), *_emptiness("kernel", kernel)]
    mine, theirs = _counters(module), _counters(kernel)
    excuses = {key[1:]: e for key, e in exception_keys(exceptions).items() if key[0] == phase}
    used: "set[tuple[str, int, str]]" = set()
    for key in sorted(mine.keys() | theirs.keys()):
        m, k = mine.get(key), theirs.get(key)
        if m == k:
            continue
        excuse = excuses.get(key)
        if excuse is not None and (excuse.expected_module, excuse.expected_kernel) == (m, k):
            used.add(key)
            continue
        name, lineno, counter = key
        where = f"{name}:{lineno} {counter}"
        if k is None:
            findings.append(f"{where}: absent from kernel (module {m})")
        elif m is None:
            findings.append(f"{where}: absent from module (kernel {k})")
        else:
            findings.append(f"{where}: module {m}, kernel {k}")
    for key, excuse in excuses.items():
        if key not in used:
            name, lineno, counter = key
            findings.append(
                f"unused exception {name}:{lineno} {counter} "
                f"(module {_show(excuse.expected_module)}, "
                f"kernel {_show(excuse.expected_kernel)}): {excuse.reason}"
            )
    return findings
