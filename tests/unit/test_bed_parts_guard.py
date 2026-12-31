"""The guard that keeps each bed test in its part of `coverage-bed` (#1769).

`tests/_fixtures/bed_parts.py` reads what an item names and uses; these drive it through a
real collection of small modules written into a scratch directory, so the fixtures, helpers,
marks and xdist groups it reads are pytest's own, with no bed. The live tree is pinned by
`tests/unit/test_lane_invariants.py::test_the_coverage_bed_parts_partition_the_bed_half`
and by `make collect-check`, which collects the whole tree through the guard.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from tests._fixtures import bed_parts
from tests._fixtures.module_hosts import MODULE_TEST_TIMEOUT_S
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.root_conftest_pytester import INNER_ARGS, root_conftest_session
from tests.conftest import GUEST_XDIST_GROUPS

# Its subject is how the test lanes select, bound and collect their tests.
pytestmark = pytest.mark.interpreter_agnostic

pytest_plugins = ["pytester"]

GROUPS = frozenset({"busybox_bed"})
INI = """\
[pytest]
asyncio_default_fixture_loop_scope = function
markers =
    integration
    embedded
    hostless
    stability
    bed_guests
    bed_modules
    kmodcov
    xdist_group(name)
"""


class _Guard:
    """Run the guard over a collection, as the root conftest's hook does."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.problems: list[str] = []

    def pytest_collection_modifyitems(self, items) -> None:
        found = bed_parts.guard_items(
            items, extra_tokens={"busybox_1161"}, guest_groups=GROUPS, root=self.root
        )
        self.problems += [line for _item, line in found]


def _problems(pytester: pytest.Pytester, *, root: Path | None = None, **modules: str) -> list[str]:
    pytester.makeini(INI)
    for name, source in modules.items():
        pytester.makepyfile(**{name: textwrap.dedent(source)})
    guard = _Guard(root or pytester.path)
    pytester.inline_run("--collect-only", "-p", "no:cacheprovider", plugins=[guard])
    return guard.problems


def _lone(problems: list[str], *needles: str) -> None:
    assert len(problems) == 1, problems
    assert all(needle in problems[0] for needle in needles), problems


def test_a_unix_item_passes(pytester: pytest.Pytester) -> None:
    assert not _problems(
        pytester,
        test_unix="""
        import pytest
        pytestmark = pytest.mark.integration

        def test_x():
            host = "test1"
            assert host
        """,
    )


def test_the_lab_file_s_guests_are_the_hosts_outside_the_unix_lab() -> None:
    tokens = bed_parts.lab_guest_tokens()
    assert {"test4", "ubu2404", "bb1161", "zephyr37_llext", "10.10.200.14"} <= tokens
    assert {"zephyr37-llext", "bb1161", "test4"} <= tokens, "the host ids the loader makes"
    assert not {"test1", "test2", "test3", "10.10.200.11"} & tokens


@pytest.mark.parametrize(
    ("body", "why"),
    [
        (
            """
            @pytest.mark.parametrize("ne", ["bb1161"])
            def test_x(ne): pass
            """,
            "parameter id names bb1161",
        ),
        (
            """
            @pytest.mark.parametrize("ne", [pytest.param("a", id="busybox_1161")])
            def test_x(ne): pass
            """,
            "parameter id names busybox_1161",
        ),
        (
            """
            @pytest.mark.xdist_group("busybox_bed")
            def test_x(): pass
            """,
            "guest xdist group busybox_bed",
        ),
        (
            """
            def test_x():
                return "test4"
            """,
            "spells 'test4'",
        ),
    ],
)
def test_an_unmarked_item_naming_a_guest_is_refused(
    pytester: pytest.Pytester, body: str, why: str
) -> None:
    source = "import pytest\npytestmark = pytest.mark.integration\n" + textwrap.dedent(body)
    problems = _problems(pytester, test_named=source)
    _lone(problems, "test_named.py::test_x", why, "neither guest mark")


def test_a_guest_named_in_a_function_called_by_name_is_refused(pytester: pytest.Pytester) -> None:
    problems = _problems(
        pytester,
        helper="""
        def reach():
            return "ubu2404"
        """,
        test_via="""
        import pytest
        import helper
        from helper import reach
        pytestmark = pytest.mark.integration

        def test_by_name(): reach()
        def test_by_module_attr(): helper.reach()
        """,
    )
    _lone(problems, "test_via.py::test_by_name", "'ubu2404'")


def test_a_guest_named_through_a_fixture_is_refused_unless_the_fixture_is_autouse(
    pytester: pytest.Pytester,
) -> None:
    problems = _problems(
        pytester,
        test_fix="""
        import pytest
        pytestmark = pytest.mark.integration

        @pytest.fixture
        def hop():
            return "test4"

        @pytest.fixture(autouse=True)
        def lab_loader():
            return "test4"

        def test_asks_for_it(hop): pass
        def test_only_the_loader_runs(): pass
        """,
    )
    _lone(problems, "test_fix.py::test_asks_for_it", "spells 'test4'")


def test_a_parametrized_fixture_whose_body_names_a_guest_is_refused(
    pytester: pytest.Pytester,
) -> None:
    problems = _problems(
        pytester,
        test_param_fix="""
        import pytest
        pytestmark = pytest.mark.integration

        @pytest.fixture(params=["a"])
        def hop(request):
            return "test4"

        def test_x(hop): pass
        """,
    )
    _lone(problems, "test_param_fix.py::test_x", "spells 'test4'")


def test_a_dispatch_through_a_mapping_in_a_shared_conftest_is_judged_by_its_row(
    pytester: pytest.Pytester,
) -> None:
    pytester.makeconftest(
        """
        import pytest

        HOSTS = {"unix": "test1", "guest": "ubu2404"}

        @pytest.fixture
        def host(request):
            return HOSTS[request.param]
        """
    )
    problems = _problems(
        pytester,
        test_indirect="""
        import pytest
        pytestmark = pytest.mark.integration

        @pytest.mark.parametrize("host", ["unix", pytest.param("ubu2404", id="g")], indirect=True)
        def test_rows(host): pass
        """,
    )
    _lone(problems, "test_rows[g]", "a parameter value names ubu2404")


def test_a_guest_in_a_parameter_tuple_is_read_at_any_nesting(pytester: pytest.Pytester) -> None:
    problems = _problems(
        pytester,
        test_nested="""
        import pytest
        pytestmark = pytest.mark.integration

        ROWS = [("shell", "test1"), pytest.param(("shell", "bb1161"), id="x")]

        @pytest.mark.parametrize("pair", ROWS)
        def test_rows(pair): pass
        """,
    )
    _lone(problems, "test_rows[x]", "a parameter value names bb1161")


def test_a_host_id_the_loader_makes_is_a_guest(pytester: pytest.Pytester) -> None:
    problems = _problems(
        pytester,
        test_id="""
        import pytest
        pytestmark = pytest.mark.integration

        def test_x():
            return "zephyr37-llext"
        """,
    )
    _lone(problems, "test_id.py::test_x", "'zephyr37-llext'")


@pytest.mark.parametrize("mark", ["bed_guests", "embedded"])
def test_either_guest_mark_accepts_it(pytester: pytest.Pytester, mark: str) -> None:
    assert not _problems(
        pytester,
        test_marked=f"""
        import pytest
        pytestmark = [pytest.mark.integration, pytest.mark.{mark}]

        def test_x():
            return "test4"
        """,
    )


def test_a_docstring_is_not_a_reach(pytester: pytest.Pytester) -> None:
    assert not _problems(
        pytester,
        test_doc='''
        import pytest
        pytestmark = pytest.mark.integration

        def test_x():
            """Unlike test4, this one stays on test1, and never calls rmmod."""
        ''',
    )


@pytest.mark.parametrize("guest_mark", ["bed_guests", "embedded"])
def test_two_parts_marks_on_one_item_are_refused(
    pytester: pytest.Pytester, guest_mark: str
) -> None:
    problems = _problems(
        pytester,
        test_both=f"""
        import pytest
        pytestmark = [pytest.mark.integration, pytest.mark.{guest_mark}, pytest.mark.bed_modules]

        def test_x(): pass
        """,
    )
    _lone(problems, "test_both.py::test_x", "two parts", "guests and modules")


@pytest.mark.parametrize(
    "line",
    [
        "insmod /tmp/x.ko",
        "rmmod x",
        "sudo rmmod -f x",
        "modprobe x",
        "kind = 'kmod'",
        'kind = "kmod"',
    ],
)
def test_an_unmarked_item_that_loads_a_module_is_refused(
    pytester: pytest.Pytester, line: str
) -> None:
    source = f"""
        import pytest
        pytestmark = pytest.mark.integration

        def test_x():
            return {line!r}
        """
    _lone(_problems(pytester, test_own=source), "test_own.py::test_x", "not `bed_modules`")


@pytest.mark.parametrize(
    "call",
    [
        "host.load(ko)",
        "await self.host.insmod(ko)",
        "lab_host.load(ko)",
        "box.load(ko)",
        "hosts['test1'].load(ko)",
        "hosts[0].load(ko)",
        "get_host('test1').load(ko)",
        "(await up('test1')).load(ko)",
        "run_otto(['host', hid, 'load', 'x.ko'])",
        "declare(kind='kmodcov', name='x')",
    ],
    ids=[
        "load",
        "insmod",
        "load-on-a-host-name",
        "any-receiver",
        "subscript-name",
        "subscript-number",
        "call-result",
        "awaited-result",
        "argv-form",
        "kmodcov-declaration",
    ],
)
def test_an_unmarked_item_that_calls_a_hosts_module_verb_is_refused(
    pytester: pytest.Pytester, call: str
) -> None:
    source = f"""
        import pytest
        pytestmark = pytest.mark.integration

        async def test_x(host, ko):
            {call}
        """
    _lone(
        _problems(pytester, test_own=source),
        "test_own.py::test_x",
        "not `bed_modules`",
        "NOT_A_HOST_READER",
    )


def test_a_binary_load_on_an_embedded_board_is_no_module_load(pytester: pytest.Pytester) -> None:
    assert not _problems(
        pytester,
        test_board="""
        import pytest
        pytestmark = pytest.mark.embedded

        async def test_x(board, binary):
            await board.load(binary, name="demo")
        """,
    )


def test_the_argv_form_of_a_host_load_is_a_module_load_in_an_embedded_item_too(
    pytester: pytest.Pytester,
) -> None:
    source = """
        import pytest
        pytestmark = pytest.mark.embedded

        async def test_x(run):
            await run(["host", "test1", "load", "x.ko"])
        """
    _lone(_problems(pytester, test_own=source), "test_own.py::test_x", "load", "not `bed_modules`")


def test_an_embedded_item_that_writes_insmod_still_needs_bed_modules(
    pytester: pytest.Pytester,
) -> None:
    source = """
        import pytest
        pytestmark = pytest.mark.embedded

        async def test_x(board, binary):
            await board.load(binary, name="demo")
            await board.run("insmod x.ko")
        """
    _lone(_problems(pytester, test_own=source), "test_own.py", "'insmod'", "bed_modules")


@pytest.mark.parametrize("reader", ["json", "tomllib", "tomli", "yaml", "pickle"])
def test_a_load_that_is_no_hosts_is_not_a_module_load(
    pytester: pytest.Pytester, reader: str
) -> None:
    source = f"""
        import {reader}
        import pytest
        pytestmark = pytest.mark.integration

        def test_x(fh):
            {reader}.load(fh)
        """
    assert _problems(pytester, test_own=source) == []


def test_a_module_loaded_through_a_real_fixture_is_refused(pytester: pytest.Pytester) -> None:
    problems = _problems(
        pytester,
        test_fixture="""
        import pytest
        pytestmark = pytest.mark.integration

        @pytest.fixture
        def swept():
            yield
            _ = ["rmmod otto_kmod_demo", "rm -rf /tmp/x"]

        def test_uses_it(swept): pass
        def test_does_not(): pass
        """,
    )
    _lone(problems, "test_fixture.py::test_uses_it", "'rmmod'")


def test_a_module_loaded_through_a_fixture_in_a_conftest_is_refused(
    pytester: pytest.Pytester,
) -> None:
    pytester.makeconftest(
        """
        import pytest

        @pytest.fixture
        def loaded():
            return "insmod /x.ko"
        """
    )
    problems = _problems(
        pytester,
        test_conf="""
        import pytest
        pytestmark = pytest.mark.integration

        def test_x(loaded): pass
        """,
    )
    _lone(problems, "test_conf.py::test_x", "'insmod'")


def test_a_module_loaded_through_a_real_helper_is_refused(pytester: pytest.Pytester) -> None:
    problems = _problems(
        pytester,
        helper_mod="""
        def install():
            return 'kind = "kmod"'

        def deep():
            return install()
        """,
        test_helper="""
        import pytest
        from helper_mod import deep
        pytestmark = pytest.mark.integration

        def test_through_two_calls(): deep()
        def test_plain(): pass
        """,
    )
    _lone(problems, "test_helper.py::test_through_two_calls", "'kind = \"kmod\"'")


def test_a_helper_outside_the_tests_tree_is_not_read(
    pytester: pytest.Pytester, tmp_path_factory: pytest.TempPathFactory
) -> None:
    modules = {
        "helper_out": 'def load():\n    return "rmmod x"\n',
        "test_outside": (
            "import pytest\nfrom helper_out import load\n"
            "pytestmark = pytest.mark.integration\n\ndef test_x():\n    load()\n"
        ),
    }
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    assert not _problems(pytester, root=elsewhere, **modules)
    _lone(_problems(pytester, **modules), "test_outside.py::test_x", "'rmmod'")


def test_a_guest_written_anywhere_in_a_file_with_no_guest_mark_refuses_the_file(
    pytester: pytest.Pytester,
) -> None:
    problems = _problems(
        pytester,
        test_mapping="""
        import pytest
        pytestmark = pytest.mark.integration
        TABLE = {"guest": "ubu2404"}

        def test_x(): pass
        """,
        test_fstring="""
        import pytest
        pytestmark = pytest.mark.integration
        X = 1
        COMMAND = f"ssh {X} ubu2404"

        def test_x(): pass
        """,
        test_attr="""
        import pytest
        pytestmark = pytest.mark.integration

        class TestA:
            HOST = "ubu2404"
            def test_x(self): pass
        """,
        test_method="""
        import pytest
        pytestmark = pytest.mark.integration

        class TestA:
            def helper(self):
                return "ubu2404"
            def test_x(self):
                self.helper()
        """,
    )
    assert len(problems) == 4, problems
    assert all("ubu2404" in p and "at line" in p for p in problems), problems


def test_a_file_with_one_marked_guest_test_is_accepted(pytester: pytest.Pytester) -> None:
    assert not _problems(
        pytester,
        test_marked="""
        import pytest
        pytestmark = pytest.mark.integration

        @pytest.mark.bed_guests
        def test_guest():
            return "ubu2404"

        def test_unix(): pass
        """,
    )


def test_a_module_command_written_in_an_f_string_needs_bed_modules(
    pytester: pytest.Pytester,
) -> None:
    problems = _problems(
        pytester,
        test_fmod="""
        import pytest
        pytestmark = pytest.mark.integration
        X = "m"

        def test_x(): pass
        def helper(): return f"rmmod {X}"
        """,
    )
    _lone(problems, "test_fmod.py", "'rmmod'", "bed_modules")


def test_a_docstring_is_not_a_file_reach(pytester: pytest.Pytester) -> None:
    assert not _problems(
        pytester,
        test_doc="""
        \"\"\"Talks about ubu2404 and insmod.\"\"\"
        import pytest
        pytestmark = pytest.mark.integration

        def test_x(): pass
        """,
    )


def test_bed_modules_accepts_a_module_loader(pytester: pytest.Pytester) -> None:
    assert not _problems(
        pytester,
        test_loader="""
        import pytest
        pytestmark = [pytest.mark.integration, pytest.mark.bed_modules]

        def test_x():
            return "insmod /x.ko"
        """,
    )


def test_an_item_outside_the_bed_half_is_not_checked(pytester: pytest.Pytester) -> None:
    assert not _problems(
        pytester,
        test_hostless="""
        import pytest

        @pytest.mark.hostless
        def test_a(): return "test4 insmod"

        @pytest.mark.integration
        @pytest.mark.stability
        def test_b(): return "test4 insmod"
        """,
    )


def test_the_report_names_the_fixes() -> None:
    text = bed_parts.report(["a.py::t: why"])
    assert "a.py::t: why" in text
    assert "@pytest.mark.bed_guests" in text
    assert "@pytest.mark.bed_modules" in text


@pytest.mark.parametrize(
    "declaration",
    ['declare(kind="kmod", name="x")', '{"kind": "kmod", "name": "x"}'],
    ids=["keyword", "dict-entry"],
)
def test_a_kmod_product_written_as_python_is_a_module_declaration(
    pytester: pytest.Pytester, declaration: str
) -> None:
    source = f"""
        import pytest
        pytestmark = pytest.mark.integration

        def declare(**kwargs):
            return kwargs

        @pytest.fixture
        def product():
            return {declaration}

        def test_installs_it(product): pass
        """
    _lone(
        _problems(pytester, test_kmod_declared=source),
        "test_kmod_declared.py::test_installs_it",
        "kmod",
    )


def test_a_function_many_items_share_is_read_once(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every collection pays for the guard: parsing per item, not per function, doubled its time."""
    read: list[str] = []
    parse = bed_parts._function_tree

    def counted(function, root):
        read.append(function.__name__)
        return parse(function, root)

    monkeypatch.setattr(bed_parts, "_function_tree", counted)
    source = """
        import pytest
        pytestmark = pytest.mark.integration

        def helper():
            return "test1"

        @pytest.fixture
        def shared_host():
            return helper()

        @pytest.mark.parametrize("n", range(25))
        def test_many_rows(shared_host, n):
            helper()
        """
    assert not _problems(pytester, test_shared_rows=source)
    for name in ("test_many_rows", "shared_host", "helper"):
        assert read.count(name) == 1, (name, read.count(name))


def test_a_guest_only_a_conftest_s_autouse_fixture_reaches_is_not_read(
    pytester: pytest.Pytester,
) -> None:
    """Named in the guard's docs as missed: a lab loader names test4 without dialling it."""
    assert not _problems(
        pytester,
        conftest="""
        import pytest

        @pytest.fixture(autouse=True)
        def loader():
            return "test4"
        """,
        test_autouse="""
        import pytest
        pytestmark = pytest.mark.integration

        def test_x(): pass
        """,
    )


def test_the_file_rule_is_judged_only_when_the_caller_says_whole_files(
    pytester: pytest.Pytester,
) -> None:
    class Grab:
        def pytest_collection_modifyitems(self, items) -> None:
            self.items = list(items)

    pytester.makeini(INI)
    pytester.makepyfile(
        test_partial=textwrap.dedent(
            """
            import pytest
            pytestmark = pytest.mark.integration
            TABLE = {"guest": "ubu2404"}

            def test_x(): pass
            """
        )
    )
    grab = Grab()
    pytester.inline_run("--collect-only", "-p", "no:cacheprovider", plugins=[grab])
    kwargs = {"extra_tokens": set(), "guest_groups": GROUPS, "root": pytester.path}
    assert bed_parts.guard_items(grab.items, whole_files=False, **kwargs) == []
    assert len(bed_parts.guard_items(grab.items, whole_files=True, **kwargs)) == 1


def test_the_real_root_conftest_refuses_a_member_of_every_guest_group(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One probe test per group, `zephyr_fanout` included, none unmarked: each is named."""
    root_conftest_session(pytester, monkeypatch)
    groups = sorted(GUEST_XDIST_GROUPS)
    body = "\n".join(
        f"@pytest.mark.xdist_group({group!r})\ndef test_member_{number}(): pass\n"
        for number, group in enumerate(groups)
    )
    pytester.makepyfile(
        test_group="import pytest\n\npytestmark = pytest.mark.integration\n\n" + body
    )
    result = pytester.runpytest_subprocess("--collect-only", *INNER_ARGS, timeout=180)
    combined = str(result.stdout) + str(result.stderr)
    assert result.ret == pytest.ExitCode.USAGE_ERROR, combined
    assert "zephyr_fanout" in groups
    for number, group in enumerate(groups):
        assert f"test_member_{number}: it joins the guest xdist group {group}" in combined, group


_KMODCOV_BODIES = {
    "a parameter": """
        @pytest.mark.parametrize("ne", ["kg515-64"])
        def test_x(ne): pass
        """,
    "a string": """
        def test_x():
            return "kg515-64"
        """,
}


@pytest.mark.parametrize("how", list(_KMODCOV_BODIES))
@pytest.mark.parametrize("marks", ["", "pytest.mark.bed_guests"])
def test_an_item_naming_a_guest_no_coverage_lane_reserves_is_refused_whatever_its_marks(
    pytester: pytest.Pytester, how: str, marks: str
) -> None:
    extra = f", {marks}" if marks else ""
    source = f"import pytest\npytestmark = [pytest.mark.integration{extra}]\n" + textwrap.dedent(
        _KMODCOV_BODIES[how]
    )
    problems = _problems(pytester, test_old_kernel=source)
    _lone(problems, "test_old_kernel.py::test_x", "kg515-64", "does not reserve")
    assert "`kmodcov`" in problems[0]
    assert "GUESTS_LABS" in problems[0]


def test_an_item_naming_a_guest_no_coverage_lane_reserves_through_a_helper_is_refused(
    pytester: pytest.Pytester,
) -> None:
    problems = _problems(
        pytester,
        helper="""
        def reach():
            return "kg515-64"
        """,
        test_via="""
        import pytest
        from helper import reach
        pytestmark = [pytest.mark.integration, pytest.mark.bed_guests]

        def test_x():
            reach()
        """,
    )
    _lone(problems, "test_via.py::test_x", "kg515-64", "does not reserve")


def test_the_same_item_marked_with_its_own_tier_is_not_refused(pytester: pytest.Pytester) -> None:
    assert not _problems(
        pytester,
        test_old_kernel="""
        import pytest
        pytestmark = [pytest.mark.integration, pytest.mark.kmodcov]

        def test_x():
            return "kg515-64"
        """,
    )


@pytest.mark.parametrize("host", ["bb1161", "zephyr37_llext", "test4", "ubu2404"])
def test_a_guest_a_coverage_lane_reserves_is_not_refused_for_its_lab(
    pytester: pytest.Pytester, host: str
) -> None:
    assert not _problems(
        pytester,
        test_reserved=f"""
        import pytest
        pytestmark = [pytest.mark.integration, pytest.mark.bed_guests]

        def test_x():
            return "{host}"
        """,
    )


def test_a_bed_file_that_writes_an_unreserved_guest_is_refused_even_with_every_mark(
    pytester: pytest.Pytester,
) -> None:
    """Only the file rule can see a name held by a class attribute, whatever the marks say."""
    problems = _problems(
        pytester,
        test_attr="""
        import pytest
        pytestmark = [pytest.mark.integration, pytest.mark.bed_guests]

        class Kernels:
            GUEST = "kg515-64"

        def test_x():
            assert Kernels
        """,
    )
    _lone(problems, "test_attr.py", "writes 'kg515-64' at line 5", "does not reserve")


def test_the_lab_file_s_unreserved_guests_are_the_kmodcov_ones() -> None:
    tokens = bed_parts.unreserved_guest_tokens()
    assert {"kg515-64", "kg2616-32"} <= tokens
    assert not {"test1", "test4", "bb1161", "ubu2404", "zephyr37_fat"} & tokens


def test_the_module_guests_are_the_modules_part_s_and_no_guest_of_the_guests_part() -> None:
    modules = bed_parts.module_guest_tokens()
    assert {"ubumod1", "ubumod2", "ubumod1-qemu", "ubumod2-qemu", "203.0.113.9"} <= modules
    assert not {"test1", "test2", "kg515-64", "ubu2404", "bb1161"} & modules
    assert not modules & bed_parts.lab_guest_tokens(), "no guest mark would make them reachable"
    assert not modules & bed_parts.unreserved_guest_tokens(), "they are not refused as unreserved"


@pytest.mark.parametrize(
    "text",
    [
        "make modules",
        "/proc/modules",
        "/lib/modules/6.8.0",
        "make -C /lib/modules/x/build modules",
        "modules.dep",
        "BED_LABS=modules_extra make vm-health",
    ],
)
def test_the_modules_lab_is_not_read_in_the_words_that_only_look_like_it(text: str) -> None:
    assert not bed_parts.module_guest_pattern().search(text)


@pytest.mark.parametrize(
    "text",
    ["BED_LABS=modules make vm-health", "BED_LABS=modules", "unix,modules", "modules,unix"],
)
def test_the_modules_lab_is_read_where_a_lab_list_names_it(text: str) -> None:
    assert bed_parts.module_guest_pattern().search(text)


@pytest.mark.parametrize(
    "body",
    [
        "return 'ubumod1'",
        "return 'ubumod2-qemu'",
        "return 'a,modules'",
        "return 'BED_LABS=modules make vm-health'",
        "return 'BED_LABS=unix,modules make vm-health'",
    ],
)
def test_an_unmarked_item_naming_a_module_guest_is_refused(
    pytester: pytest.Pytester, body: str
) -> None:
    source = f"""
        import pytest
        pytestmark = pytest.mark.integration

        def test_x():
            {body}
        """
    _lone(_problems(pytester, test_own=source), "test_own.py::test_x", "not `bed_modules`")


def test_a_guest_marked_item_naming_a_module_guest_is_refused(pytester: pytest.Pytester) -> None:
    problems = _problems(
        pytester,
        test_own="""
        import pytest
        pytestmark = [pytest.mark.integration, pytest.mark.bed_guests]

        def test_x():
            return "ubumod1"
        """,
    )
    _lone(problems, "test_own.py::test_x", "'ubumod1'", "not `bed_modules`")


def test_a_modules_item_naming_a_module_guest_and_the_lab_is_accepted(
    pytester: pytest.Pytester,
) -> None:
    assert not _problems(
        pytester,
        test_loader="""
        import pytest
        pytestmark = [pytest.mark.integration, pytest.mark.bed_modules]

        def test_x():
            return ("ubumod1", "BED_LABS=modules")
        """,
    )


def test_the_bare_word_modules_is_not_the_lab(pytester: pytest.Pytester) -> None:
    """A kbuild target, `/proc/modules` and `/lib/modules` are not a view naming the lab."""
    assert not _problems(
        pytester,
        test_prose="""
        import pytest
        pytestmark = pytest.mark.integration

        def test_x():
            return ["make", "modules", "cat /proc/modules", "/lib/modules/x", "kernel modules"]
        """,
    )


def test_a_file_naming_a_module_guest_needs_one_of_its_tests_to_be_bed_modules(
    pytester: pytest.Pytester,
) -> None:
    problems = _problems(
        pytester,
        test_file="""
        import pytest
        pytestmark = pytest.mark.integration
        TABLE = {"guest": "ubumod2"}

        def test_x(): pass
        """,
    )
    _lone(problems, "test_file.py", "'ubumod2'", "`bed_modules`")


def test_every_module_test_has_the_one_limit_for_the_module_guests(
    pytester: pytest.Pytester,
) -> None:
    """A module test makes about 13 otto commands, each a login into a guest: the default limit
    of the suite is too short for a guest without KVM. The limit is one constant."""

    class Grab:
        def pytest_collection_modifyitems(self, items) -> None:
            self.items = list(items)

    files = sorted(
        str(path)
        for path in (CHECKOUT_ROOT / "tests" / "e2e").rglob("test_*.py")
        if "bed_modules" in path.read_text()
    )
    assert files, "premise: some e2e file marks module tests"
    grab = Grab()
    pytester.inline_run(
        "--collect-only",
        "-p",
        "no:cacheprovider",
        "--rootdir",
        str(CHECKOUT_ROOT),
        "-c",
        str(CHECKOUT_ROOT / "pyproject.toml"),
        "-m",
        "bed_modules",
        *files,
        plugins=[grab],
    )
    modules = [item for item in grab.items if item.get_closest_marker("bed_modules")]
    assert modules, "premise: the collection holds module tests"
    unbounded = [
        item.nodeid
        for item in modules
        if (mark := item.get_closest_marker("timeout")) is None
        or mark.args != (MODULE_TEST_TIMEOUT_S,)
    ]
    assert unbounded == []
