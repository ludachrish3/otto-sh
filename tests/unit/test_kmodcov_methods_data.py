"""The demo's kernel-method build, the kernel product and the method comparison, synthetically.

Nothing here builds a module or boots a guest: the build mode is read off make's
own evaluation of the demo's Kbuild and Makefile and a preprocessor run against
stub kernel headers; the products are matched and built from their declared
entries; the comparison runs on stores made in memory.
"""

import dataclasses
import importlib.util
import os
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import tomli

from otto.coverage.store.model import BranchHits, CoverageStore, LineHits, LineRecord
from otto.declared import host_matches
from otto.host.kmod_kind import KERNEL_GCOV_DEBUGFS, MODULE_VERBS, KmodProduct
from otto.models.settings import DeclaredEntrySpec, DevToolEntrySpec
from tests.e2e.cov import _kmodcov_cells as cells
from tests.e2e.cov import _kmodcov_methods as methods
from tests.e2e.cov._project5_build import (
    DEMO2_SRC,
    DEMO_SRC,
    KERNEL_PRODUCT,
    PROJECT5,
    kernel_overlay_project,
)

STUB = Path(__file__).parent / "data" / "kmod_stub"
KMODCOV_INCLUDE = PROJECT5 / "third_party" / "otto_kmodcov"
KERNEL = "OTTO_KMOD_COVERAGE=kernel"


def _make(*argv: str, cwd: Path) -> str:
    env = {k: v for k, v in os.environ.items() if k not in {"CC", "KMAKEFLAGS", "MAKEFLAGS"}}
    done = subprocess.run(
        ["make", "--no-print-directory", "-s", *argv],
        cwd=cwd,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout


def _kbuild(tmp_path: Path, *mode: str) -> "dict[str, str]":
    """The demo Kbuild's variables as make evaluates them, beside a stub consumer.mk."""
    lib = tmp_path / "lib"
    lib.mkdir(exist_ok=True)
    (lib / "consumer.mk").write_text("KMODCOV_CFLAGS := -DSTUB_CONSUMER\n")
    wrap = tmp_path / "wrap.mk"
    wrap.write_text(
        f"include {DEMO_SRC / 'Kbuild'}\n"
        "show:\n"
        "\t@echo 'obj-m=$(obj-m)'\n"
        "\t@echo 'objs=$(otto_kmod_demo-y)'\n"
        "\t@echo 'gcov=$(GCOV_PROFILE)'\n"
        "\t@echo 'ccflags=$(strip $(ccflags-y))'\n"
        "\t@echo 'cflags=$(CFLAGS_demo_main.o)|$(CFLAGS_demo_parse.o)|$(CFLAGS_demo_policy.o)'\n"
        "\t@echo 'consumer=$(filter %consumer.mk,$(MAKEFILE_LIST))'\n"
    )
    out = _make("-f", str(wrap), "show", f"KMODCOV={lib}", *mode, cwd=tmp_path)
    return dict(line.split("=", 1) for line in out.splitlines())


def test_the_default_kbuild_is_todays(tmp_path):
    got = _kbuild(tmp_path)
    assert got == {
        "obj-m": "otto_kmod_demo.o",
        "objs": "kmodcov_begin.o demo_main.o demo_parse.o demo_policy.o kmodcov_end.o",
        "gcov": "",
        "ccflags": "",
        "cflags": "-DSTUB_CONSUMER|-DSTUB_CONSUMER|-DSTUB_CONSUMER",
        "consumer": f"{tmp_path / 'lib' / 'consumer.mk'}",
    }


def test_a_kernel_with_the_fault_injector_registers_through_demo_fail(tmp_path):
    plain = _kbuild(tmp_path)
    got = _kbuild(tmp_path, "CONFIG_FAULT_INJECTION=y")
    assert got == {
        **plain,
        "objs": (
            "kmodcov_begin.o demo_main.o demo_parse.o demo_policy.o "
            "fault_injection/demo_fail.o kmodcov_end.o"
        ),
        "cflags": (
            "-DSTUB_CONSUMER -Dkmodcov_register=demo_kmodcov_register"
            "|-DSTUB_CONSUMER|-DSTUB_CONSUMER"
        ),
    }


def _configured(tree: Path, text: str) -> Path:
    tree.mkdir(exist_ok=True)
    (tree / ".config").write_text(text)
    return tree


def test_the_build_without_kbuild_adds_what_the_kbuild_file_adds(tmp_path):
    """The same source, uncovered, and the same flag on the same unit: read from that file."""
    plain, faulty = _kbuild(tmp_path), _kbuild(tmp_path, "CONFIG_FAULT_INJECTION=y")
    (added,) = set(faulty["objs"].split()) - set(plain["objs"].split())
    flag = faulty["cflags"].split("|")[0].removeprefix(plain["cflags"].split("|")[0]).strip()
    tree = _configured(tmp_path / "linux", "CONFIG_FAULT_INJECTION=y\n")
    assert cells.fault_injection_options(tree, DEMO_SRC) == [
        "--no-coverage",
        str(DEMO_SRC / added.replace(".o", ".c")),
        "--cflag",
        f"demo_main.c:{flag}",
    ]
    assert cells.fault_injection_options(tree, DEMO2_SRC) == []
    _configured(tree, "# CONFIG_FAULT_INJECTION is not set\n")
    assert cells.fault_injection_options(tree, DEMO_SRC) == []


@pytest.mark.parametrize(
    "kbuild",
    [
        # Another spelling of the condition, no object from elsewhere, and no flag.
        "ifdef CONFIG_FAULT_INJECTION\nx-y := a.o aside/fail.o\nCFLAGS_a.o += -DX\nendif\n",
        "ifeq ($(CONFIG_FAULT_INJECTION),y)\nCFLAGS_a.o += -DX\nendif\n",
        "ifeq ($(CONFIG_FAULT_INJECTION),y)\nx-y := a.o aside/fail.o\nendif\n",
    ],
)
@pytest.mark.parametrize("config", ["CONFIG_FAULT_INJECTION=y\n", ""])
def test_a_kbuild_file_whose_fault_injection_cannot_be_read_is_refused(tmp_path, kbuild, config):
    """A demo built without it would be found out only on a guest, or not at all."""
    (tmp_path / "Kbuild").write_text(kbuild)
    tree = _configured(tmp_path / "linux", config)
    with pytest.raises(ValueError, match="CONFIG_FAULT_INJECTION"):
        cells.fault_injection_options(tree, tmp_path)


def test_every_source_beside_the_units_is_built_on_every_kernel(tmp_path):
    """The script that builds a consumer without kbuild compiles every ``.c`` it finds there."""
    beside = {p.stem + ".o" for p in DEMO_SRC.glob("*.c") if not p.name.endswith(".mod.c")}
    assert beside == set(_kbuild(tmp_path)["objs"].split())


def test_the_fault_injector_changes_nothing_in_a_kernel_gcov_build(tmp_path):
    assert _kbuild(tmp_path, KERNEL, "CONFIG_FAULT_INJECTION=y") == _kbuild(tmp_path, KERNEL)


def test_the_kernel_kbuild_uses_kernel_gcov_and_no_library(tmp_path):
    got = _kbuild(tmp_path, KERNEL)
    assert got == {
        "obj-m": "otto_kmod_demo.o",
        "objs": "demo_main.o demo_parse.o demo_policy.o",
        "gcov": "y",
        "ccflags": "-DOTTO_KMOD_KERNEL_GCOV",
        "cflags": "||",
        "consumer": "",
    }


def _makefile(*mode: str) -> "list[str]":
    """The demo Makefile's recursive make lines for ``all`` and ``clean``, as text."""
    out = _make(
        "-n", "MAKE=true", "KDIR=/kdir", "KMODCOV=/lib", *mode, "all", "clean", cwd=DEMO_SRC
    )
    return out.splitlines()


def test_the_default_makefile_is_byte_equal_to_todays():
    assert _makefile() == [
        (
            f"true -C /kdir M={DEMO_SRC} KMODCOV=/lib"
            " KBUILD_EXTRA_SYMBOLS=/lib/Module.symvers  modules"
        ),
        f"true -C /kdir M={DEMO_SRC} KMODCOV=/lib  clean",
    ]


def test_the_kernel_makefile_names_no_library():
    lines = _makefile(KERNEL)
    assert len(lines) == 2
    for line in lines:
        assert "KMODCOV=" not in line
        assert "KBUILD_EXTRA_SYMBOLS" not in line
        assert f"M={DEMO_SRC}" in line
    assert lines[0].split()[-1] == "modules"
    assert lines[1].split()[-1] == "clean"


def test_demo_main_guards_the_library_include_and_declare_only():
    lines = (DEMO_SRC / "demo_main.c").read_text().splitlines()
    i = lines.index('#include "kmodcov.h"')
    assert lines[i - 1] == "#ifndef OTTO_KMOD_KERNEL_GCOV"
    assert lines[i + 1] == "KMODCOV_DECLARE();"
    assert lines[i + 2] == "#endif"


def test_the_counted_statements_keep_their_lines():
    """The five lines the comparison reads stand where the conformance suite reads them."""
    assert {
        "ENQUEUED": methods.ENQUEUED,
        "DRAINED": methods.DRAINED,
        "ENQUEUE_CALLS": methods.ENQUEUE_CALLS,
        "INIT_LINE": methods.INIT_LINE,
        "EXIT_LINE": methods.EXIT_LINE,
    } == {
        "ENQUEUED": ("demo_policy.c", 51),
        "DRAINED": ("demo_policy.c", 75),
        "ENQUEUE_CALLS": ("demo_main.c", 55),
        "INIT_LINE": ("demo_main.c", 148),
        "EXIT_LINE": ("demo_main.c", 165),
    }


def _preprocess(*defines: str) -> str:
    done = subprocess.run(
        [
            "gcc",
            "-E",
            *defines,
            "-I",
            str(STUB),
            "-I",
            str(KMODCOV_INCLUDE),
            str(DEMO_SRC / "demo_main.c"),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout


def test_the_kernel_build_preprocesses_to_no_library_name():
    kernel = _preprocess("-DOTTO_KMOD_KERNEL_GCOV")
    assert re.findall(r"\bkmodcov_\w*", kernel) == []
    assert "demo_init" in kernel
    # The same stubs without the define do reach the library: the check has teeth.
    assert re.search(r"\bkmodcov_register\b", _preprocess())


class _Host(SimpleNamespace):
    """A host as products match it: its id, its lab, and the module verbs the kmod kind asks for."""

    def __init__(self, host_id: str, source_lab: str = "unix") -> None:
        super().__init__(
            id=host_id,
            source_lab=source_lab,
            **{verb: lambda *a, **k: None for verb in MODULE_VERBS},
        )


def _entries(project: Path) -> "list":
    data = tomli.loads((project / ".otto" / "settings.toml").read_text())
    entries = [
        DevToolEntrySpec.model_validate(e).to_runtime(
            owner=data["name"], base_dir=project, seam="dev_tools"
        )
        for e in data.get("dev_tools", [])
    ]
    entries += [
        DeclaredEntrySpec.model_validate(e).to_runtime(
            owner=data["name"], base_dir=project, seam="products"
        )
        for e in data.get("products", [])
    ]
    return entries


@pytest.fixture(scope="module")
def assembled(tmp_path_factory) -> "list":
    """project5's entries, then the kernel-method overlay's."""
    overlay = kernel_overlay_project(tmp_path_factory.mktemp("overlay"))
    return [*_entries(PROJECT5), *_entries(overlay)]


def _matched(entries, host_id: str) -> "set[str]":
    return {e.name for e in entries if host_matches(e.match, _Host(host_id))}


def test_each_host_matches_its_own_method(assembled):
    assert _matched(assembled, "kg54-64-qemu") == {
        "otto_kmodcov",
        "otto_kmod_demo",
        "otto_kmod_demo2",
    }
    assert _matched(assembled, "kg54-64-gcov-qemu") == {KERNEL_PRODUCT}
    for guest in ("ubumod1-qemu", "ubumod2-qemu"):
        assert _matched(assembled, guest) == {"otto_kmodcov", "otto_kmod_demo", "otto_kmod_demo2"}
    for bed_host in ("test1", "test2", "test4"):
        assert _matched(assembled, bed_host) == set(), bed_host
    assert _matched(assembled, "test3") == {"cov_container", "cov_container_ref"}


def test_the_kernel_product_builds_with_the_resolved_gcov_path(assembled):
    (entry,) = [e for e in assembled if e.name == KERNEL_PRODUCT]
    assert entry.kind == "kmod"
    product = KmodProduct.from_entry(entry, _Host("kg54-64-gcov-qemu"))
    assert product.coverage == "kernel"
    assert product.module_name == "otto_kmod_demo"
    assert product.artifact == DEMO_SRC / "otto_kmod_demo.ko"
    assert product.gcov_path is not None
    assert product.gcov_path.startswith(KERNEL_GCOV_DEBUGFS + "/")
    assert product.gcov_path == KERNEL_GCOV_DEBUGFS + str(DEMO_SRC)
    assert product.gcov_path.endswith("tests/project5/kmod/demo")


def test_the_coverage_hosts_take_in_the_twins():
    data = tomli.loads((PROJECT5 / ".otto" / "settings.toml").read_text())
    hosts = re.compile(data["coverage"]["hosts"])
    for host_id in ("test3", "ubumod1-qemu", "ubumod2-qemu", "kg54-64-qemu", "kg54-64-gcov-qemu"):
        assert hosts.fullmatch(host_id), host_id
    for host_id in ("test1", "test2", "test4"):
        assert not hosts.fullmatch(host_id), host_id


# ---- the comparison ---------------------------------------------------------


def _store(lines: "dict[str, dict[int, int]]", branches=None) -> CoverageStore:
    """A store of *lines* (file -> line -> hits) and *branches* (file -> line -> arm hits)."""
    store = CoverageStore()
    for name, counts in lines.items():
        record = store.get_or_create_file(path=Path(name))
        for lineno, hits in counts.items():
            record.lines[lineno] = LineRecord(lineno, hits=LineHits({"system": hits}))
        for lineno, arms in (branches or {}).get(name, {}).items():
            record.lines[lineno].branches = [
                BranchHits(0, i, hits=LineHits({"system": n})) for i, n in enumerate(arms)
            ]
    return store


LINES = {"demo_policy.c": {33: 6, 51: 3}, "demo_main.c": {55: 6}, "demo_parse.c": {20: 6}}
BRANCHES = {"demo_policy.c": {33: [3, 3]}}


def _pair(**kernel_edits):
    module = _store(LINES, BRANCHES)
    lines = {f: dict(c) for f, c in LINES.items()}
    branches = {f: {n: list(a) for n, a in c.items()} for f, c in BRANCHES.items()}
    for edit in kernel_edits.values():
        edit(lines, branches)
    return module, _store(lines, branches)


def test_equal_stores_give_no_findings():
    module, kernel = _pair()
    assert methods.compare("first", module, kernel, []) == []


def test_a_line_missing_on_either_side_is_a_finding():
    module, kernel = _pair(drop=lambda lines, _b: lines["demo_main.c"].pop(55))
    (finding,) = methods.compare("first", module, kernel, [])
    assert "demo_main.c:55" in finding
    assert "absent from kernel" in finding
    (finding,) = methods.compare("first", kernel, module, [])
    assert "absent from module" in finding


def test_zero_is_told_from_absent():
    module, kernel = _pair(zero=lambda lines, _b: lines["demo_main.c"].update({55: 0}))
    (finding,) = methods.compare("first", module, kernel, [])
    assert "demo_main.c:55" in finding
    assert "module 6, kernel 0" in finding
    assert "absent" not in finding


def test_a_branch_count_that_differs_is_a_finding():
    module, kernel = _pair(arm=lambda _l, branches: branches["demo_policy.c"][33].__setitem__(1, 2))
    (finding,) = methods.compare("first", module, kernel, [])
    assert "demo_policy.c:33" in finding
    assert "branch 0.1" in finding


def test_an_empty_store_is_a_finding():
    module, _ = _pair()
    findings = methods.compare("first", module, CoverageStore(), [])
    assert any("kernel store holds no file" in f for f in findings)
    no_branches = _store(LINES)
    assert any(
        "kernel store holds no branch" in f
        for f in methods.compare("first", module, no_branches, [])
    )


def test_an_exception_excuses_exactly_its_finding_and_an_unused_one_is_a_finding():
    module, kernel = _pair(zero=lambda lines, _b: lines["demo_main.c"].update({55: 0}))
    excuse = methods.MethodException(
        phase="first",
        file="demo_main.c",
        line=55,
        counter="line",
        versions=("5.4",),
        expected_module=6,
        expected_kernel=0,
        reason="synthetic",
    )
    assert methods.compare("first", module, kernel, [excuse]) == []
    equal_module, equal_kernel = _pair()
    (finding,) = methods.compare("first", equal_module, equal_kernel, [excuse])
    assert "unused exception" in finding
    assert "demo_main.c:55" in finding


def test_an_exception_excuses_only_at_its_own_phase():
    module, kernel = _pair(zero=lambda lines, _b: lines["demo_main.c"].update({55: 0}))
    excuse = methods.MethodException("final", "demo_main.c", 55, "line", ("5.4",), 6, 0, "x")
    (finding,) = methods.compare("first", module, kernel, [excuse])
    assert "module 6, kernel 0" in finding
    assert methods.compare("final", module, kernel, [excuse]) == []


def test_the_compared_units_are_the_demos_own_sources():
    assert methods.DEMO_UNITS == ("demo_main.c", "demo_parse.c", "demo_policy.c")


def test_the_second_consumer_and_other_units_are_not_compared():
    module, kernel = _pair()
    module.get_or_create_file(path=Path("/p/kmod/demo2/demo2_main.c")).lines[9] = LineRecord(
        9, hits=LineHits({"system": 4})
    )
    assert methods.compare("first", module, kernel, []) == []


def test_a_demo_unit_missing_from_a_store_is_a_finding():
    module = _store(LINES, BRANCHES)
    kernel = _store({f: c for f, c in LINES.items() if f != "demo_parse.c"}, BRANCHES)
    findings = methods.compare("first", module, kernel, [])
    assert "kernel store holds no demo_parse.c" in findings


def test_every_exception_names_a_phase_a_demo_unit_and_a_measured_series():
    assert methods.EXCEPTIONS
    for e in methods.EXCEPTIONS:
        assert e.phase in methods.PHASES
        assert e.file in methods.DEMO_UNITS
        assert e.versions
        assert e.reason
        assert (e.expected_module, e.expected_kernel) != (None, None)


def test_the_library_lines_are_found_by_their_statements():
    src = (DEMO_SRC / "demo_main.c").read_text().splitlines()

    def text(where):
        return src[where[1] - 1].strip()

    assert text(methods.INIT_CALL) == "int err = KMODCOV_INIT();"
    assert text(methods.INIT_CHECK) == "if (err)"
    assert text(methods.QUEUE_CHECK) == "if (err) {"
    assert text(methods.INIT_EXIT) == "KMODCOV_EXIT();"
    assert text(methods.INIT_RETURN) == "return err;"
    assert text(methods.EXIT_CALL) == "KMODCOV_EXIT();"
    assert text(methods.EXIT_END) == "}"
    assert methods.EXIT_LINE[1] < methods.EXIT_CALL[1] < methods.EXIT_END[1]
    assert text(methods.QUEUE_INIT).startswith("err = demo_queue_init(&queue")
    assert methods.INIT_CHECK != methods.QUEUE_CHECK
    assert (
        methods.INIT_CALL[1]
        < methods.INIT_CHECK[1]
        < methods.QUEUE_INIT[1]
        < methods.QUEUE_CHECK[1]
        < methods.INIT_EXIT[1]
    )
    assert (methods.INIT_CHECK[1], methods.QUEUE_CHECK[1]) == (134, 137)


def test_the_expected_counts_add_up_over_the_workload():
    for method in ("module", "kernel"):
        phases = methods.EXPECTED_LINES[method]
        assert set(phases) == set(methods.PHASES) == {"first", "after_reset", "final"}
        assert set(methods.EXPECTED_BRANCHES[method]) == set(methods.PHASES)

        def split(where, phases=phases):
            return phases["first"][where], phases["final"][where]

        # The init routine's count survives into the first fetch under both methods.
        assert phases["first"][methods.INIT_LINE] == 1
        # Every run cleans after its fetch: the final store holds the exit alone.
        assert split(methods.ENQUEUED) == (3, 0)
        assert split(methods.DRAINED) == (1, 0)
        assert split(methods.ENQUEUE_CALLS) == (6, 0)
        assert split(methods.INIT_LINE) == (1, 0)
        assert split(methods.EXIT_LINE) == (0, 1)
        assert phases["after_reset"] == {
            methods.ENQUEUED: 1,
            methods.DRAINED: 1,
            methods.ENQUEUE_CALLS: 1,
            methods.INIT_LINE: 0,
            methods.EXIT_LINE: 0,
        }
        branches = methods.EXPECTED_BRANCHES[method]
        assert branches["first"][methods.FULL_CHECK] == (3, 3)
        assert branches["after_reset"][methods.FULL_CHECK] == (0, 1)
        assert branches["final"][methods.FULL_CHECK] == (0, 0)
    assert [*methods.MIX, "limit 2", "enqueue 7", "drain", "unload"] == methods.WORKLOAD


@pytest.mark.parametrize(
    ("version", "first"),
    [("4.8.4", (3, 3)), ("4.9.0", (1, 1)), ("5.4.0", (1, 1)), ("8.5.0", (1, 1)), ("9.4.0", (3, 3))],
)
def test_branch_arms_are_capped_at_one_from_gcov_4_9_to_8(version, first):
    gcov = methods.gcov_release(version)
    full = methods.FULL_CHECK
    for method in methods.METHOD_NAMES:
        assert methods.expected_branches(method, "first", gcov)[full] == first
        assert methods.expected_branches(method, "after_reset", gcov)[full] == (0, 1)
        assert methods.expected_branches(method, "final", gcov)[full] == (0, 0)


def _phase_store(phase: str) -> CoverageStore:
    """A store holding exactly what *phase* expects."""
    lines: "dict[str, dict[int, int]]" = {}
    for (name, lineno), n in methods.EXPECTED_LINES["module"][phase].items():
        lines.setdefault(name, {})[lineno] = n
    branches: "dict[str, dict[int, list[int]]]" = {}
    for (name, lineno), arms in methods.EXPECTED_BRANCHES["module"][phase].items():
        lines.setdefault(name, {}).setdefault(lineno, sum(arms))
        branches.setdefault(name, {})[lineno] = list(arms)
    return _store(lines, branches)


def test_a_store_is_checked_against_its_phase_exactly():
    for phase in methods.PHASES:
        assert methods.expectation_findings("kernel", phase, _phase_store(phase), (15, 2)) == []
    findings = methods.expectation_findings("module", "final", _phase_store("first"), (15, 2))
    assert any("demo_policy.c:51 line is 3, not 0" in f for f in findings)
    assert any("arms are (3, 3), not (0, 0)" in f for f in findings)
    old = methods.expectation_findings("module", "first", _phase_store("first"), (5, 4))
    assert old == [
        f"module first: demo_policy.c:{methods.FULL_CHECK[1]} arms are (3, 3), not (1, 1)"
    ]
    empty = methods.expectation_findings("module", "first", CoverageStore(), (15, 2))
    assert any("line is absent, not 3" in f for f in empty)


def _kmod_guest():
    path = PROJECT5 / "tests" / "test_kmod_guest.py"
    spec = importlib.util.spec_from_file_location("project5_test_kmod_guest", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_project5_test_runs_each_phase_of_the_workload():
    guest = _kmod_guest()
    assert guest.phase_steps("") == (True, methods.MIX, True)
    assert guest.phase_steps("first") == (True, methods.MIX, False)
    assert guest.phase_steps("after_reset") == (False, methods.SECOND, False)
    assert guest.phase_steps("final") == (False, [], True)
    assert guest.PHASES == methods.PHASES
    steps = [step for p in guest.PHASES for step in guest.phase_steps(p)[1]]
    assert [*steps, "unload"] == methods.WORKLOAD
    with pytest.raises(ValueError, match="first, after_reset, final"):
        guest.phase_steps("reset")


def test_no_debugfs_symbol_reads_nm_u():
    assert cells.debugfs_symbols(["printk", "debugfs_create_dir", "kfree"]) == [
        "debugfs_create_dir"
    ]
    assert cells.debugfs_symbols(["printk"]) == []


def test_a_twin_clears_kernel_gcov_before_the_install_and_never_after_the_load():
    guest = _kmod_guest()
    assert guest.install_steps(True) == ["mount debugfs", "clear kernel gcov", "install"]
    assert guest.install_steps(False) == ["install"]
    assert guest.GCOV_RESET == "/sys/kernel/debug/gcov/reset"


def test_each_method_has_its_own_expected_tables():
    assert methods.EXPECTED_LINES["module"] == methods.EXPECTED_LINES["kernel"]
    assert methods.EXPECTED_LINES["module"] is not methods.EXPECTED_LINES["kernel"]
    assert methods.EXPECTED_BRANCHES["module"] is not methods.EXPECTED_BRANCHES["kernel"]


def test_two_exceptions_naming_one_counter_are_refused():
    twice = [
        methods.MethodException("first", "demo_main.c", 55, "line", ("5.4",), 6, 0, "a"),
        methods.MethodException("first", "demo_main.c", 55, "line", ("5.4",), 6, 1, "b"),
    ]
    with pytest.raises(ValueError, match=r"first demo_main\.c:55 line"):
        methods.exception_keys(twice)
    module, kernel = _pair()
    with pytest.raises(ValueError, match="two method exceptions"):
        methods.compare("first", module, kernel, twice)
    other_phase = [twice[0], dataclasses.replace(twice[1], phase="final")]
    assert len(methods.exception_keys(other_phase)) == 2
