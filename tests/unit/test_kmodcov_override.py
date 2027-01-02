"""The library copy whose allocations fail on request covers every allocation the library makes."""

import re
import subprocess

import pytest

from tests._fixtures.kmodcov_routes import ROUTES
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.e2e.cov import _kmodcov_override as override

LIBRARY = CHECKOUT_ROOT / "tests" / "project5" / "third_party" / "otto_kmodcov"
PRODUCT = CHECKOUT_ROOT / "src" / "otto" / "kmodcov"
HEADER = override.OVERRIDE_HEADER.read_text()

ANY_CALL = re.compile(r"\bKMODCOV_(\w*ALLOC\w*|\w*DUP|ASPRINTF)\(")
"""An allocation by any name of that form, one nobody has listed yet among them."""

RAW_CALL = re.compile(
    r"\b(kv?[mzc]alloc|v[mz]alloc|kstrn?dup|kmemdup|kv?asprintf|krealloc"
    r"|kmem_cache_\w*alloc|__get_free_page)\w*\("
)
"""An allocation from the kernel itself, which the override cannot make fail."""

OUT_OF_REACH = {"kmodcov_compat_sysfs_dir"}
"""The one function of the library whose allocation no list has and the override does not fail.

It is what kmodcov_compat.h has for ``kobject_create_and_add()`` on kernels before 2.6.25. That
allocates inside the kernel elsewhere, where the override does not reach either, and its callers
cannot tell the two apart. So on 2.6.16, which has no fault injector, nothing makes it fail."""

every_compiler = pytest.mark.parametrize("compiler", ROUTES)


def _kbuild(library, compiler, tmp_path) -> "dict[str, list[str]]":
    """What make reads in *library*'s Kbuild when *compiler* builds it: objects, and flags of each.

    The flags for every object are under ``all``.
    """
    banner = {"gcc": "gcc (GCC) 4.7.3", "clang21": "clang version 21.1.8"}[compiler]
    cc = tmp_path / "cc"
    cc.write_text(f"#!/bin/sh\necho '{banner}'\n")
    cc.chmod(0o755)
    wrap = tmp_path / "wrap.mk"
    wrap.write_text(
        f"include {library / 'Kbuild'}\n"
        "show:\n"
        "\t@echo 'objects $(otto_kmodcov-y)'\n"
        "\t@echo 'all $(ccflags-y) $(EXTRA_CFLAGS)'\n"
        "\t@:; $(foreach o,$(otto_kmodcov-y),echo '$(o) $(CFLAGS_$(o))';)\n"
    )
    done = subprocess.run(
        ["make", "--no-print-directory", "-sf", str(wrap), "show", f"CC={cc}", f"src={library}"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    )
    return {line.split()[0]: line.split()[1:] for line in done.stdout.splitlines()}


def _function_at(text: str, line: int) -> str:
    """The function of a source in the kernel's style that holds *line* (from 1)."""
    before = "\n".join(text.splitlines()[:line])
    return re.findall(r"^[a-zA-Z_].*?(\w+)\(", before, re.MULTILINE)[-1]


@every_compiler
@pytest.mark.parametrize("library", [LIBRARY, PRODUCT], ids=["vendored", "product"])
def test_the_lists_hold_every_allocation_call_of_the_sources_that_compiler_builds(
    library, compiler, tmp_path
):
    """Counted in the files the library's own build names, not in those of the lists."""
    objects = _kbuild(library, compiler, tmp_path)["objects"]
    built = [name.replace(".o", ".c") for name in objects]
    sites = override.sites(compiler)
    assert sorted(sites.sources) == sorted(built)
    calls = {}
    for name in built:
        text = (library / name).read_text()
        for match in ANY_CALL.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            calls[name, line] = match[1]
    listed = [*sites.registration, *sites.dump]
    assert len(listed) == len(set(listed)) == len(calls)
    lines = override.site_lines(library, sites)
    assert {(s.file, lines[s][0]): s.operation for s in listed} == calls


@pytest.mark.parametrize("name", ["kmodcov.h", "kmodcov_gcov.h"])
def test_the_headers_with_the_interfaces_make_no_allocation(name):
    text = (LIBRARY / name).read_text()
    assert not ANY_CALL.findall(text)
    assert not RAW_CALL.findall(text)


def test_the_compat_header_allocates_in_one_function_the_override_leaves_in():
    """Its other two stand in for a name on an old kernel, and are gone once that is replaced."""
    text = (LIBRARY / "kmodcov_compat.h").read_text()
    replaced = {"kmodcov_compat_memdup": "MEMDUP", "kmodcov_compat_asprintf": "ASPRINTF"}
    found = {
        _function_at(text, number)
        for number, line in enumerate(text.splitlines(), 1)
        if RAW_CALL.search(line) and not line.startswith(("#define", " *"))
    }
    assert found == OUT_OF_REACH | set(replaced)
    for function, name in replaced.items():
        gone = text.rindex("#if !KMODCOV_HAVE_", 0, text.index(f"{function}("))
        assert f"&& !defined(KMODCOV_{name})\n" in text[gone:].partition("static")[0]


@every_compiler
def test_a_list_names_only_what_its_compiler_builds(compiler):
    others = {
        f for c in ROUTES if c != compiler for f in override.sites(c).sources if f != "kmodcov.c"
    }
    sites = override.sites(compiler)
    named = {s.file for s in (*sites.registration, *sites.dump)}
    assert named <= set(sites.sources)
    assert not named & others


@every_compiler
def test_each_list_holds_what_its_operation_calls(compiler):
    """A site in the wrong list is never reached, and the operation that has it goes untested."""
    sites = override.sites(compiler)
    lines = override.site_lines(LIBRARY, sites)

    def functions(listed, file):
        text = (LIBRARY / file).read_text()
        return [_function_at(text, lines[s][0]) for s in listed if s.file == file]

    assert functions(sites.registration, "kmodcov.c") == ["kmodcov_register"] * 3
    assert functions(sites.dump, "kmodcov.c") == [
        "kmodcov_mkdir_parents",
        "kmodcov_seed_object",
        "kmodcov_dump_object",
        "kmodcov_dump_object",
    ]


def test_both_records_a_clang_registration_allocates_are_in_its_list():
    """One of each unit, one of each function: LLVM's own calls make them, inside the load."""
    sites = override.sites("clang21")
    lines = override.site_lines(LIBRARY, sites)
    text = (LIBRARY / "kmodcov_clang.c").read_text()
    places = {(_function_at(text, lines[s][0]), s.operation) for s in sites.registration[3:]}
    assert {("llvm_gcov_init", "ALLOC"), ("llvm_gcda_emit_function", "ALLOC")} <= places


def test_an_unknown_compiler_has_no_list():
    with pytest.raises(KeyError):
        override.sites("clang99")


@pytest.mark.parametrize(
    "call",
    ["kmalloc", "kmalloc_array", "kzalloc_node", "kcalloc", "kvmalloc", "kvzalloc", "kvcalloc",
     "vmalloc", "vzalloc", "kstrdup", "kstrndup", "kmemdup", "kasprintf", "kvasprintf", "krealloc",
     "kmem_cache_alloc", "kmem_cache_zalloc", "__get_free_page", "__get_free_pages"],
)  # fmt: skip
def test_an_allocation_past_the_names_is_seen_by_any_of_the_kernels(call):
    assert RAW_CALL.search(f"\tp = {call}(n, GFP_KERNEL);")


@every_compiler
def test_no_library_source_allocates_past_the_names(compiler):
    for name in override.sites(compiler).sources:
        assert not RAW_CALL.findall((LIBRARY / name).read_text()), name


@every_compiler
def test_the_named_buffers_are_the_ones_their_names_say(compiler):
    sites = override.sites(compiler)
    lines = override.site_lines(LIBRARY, sites)

    def call(site):
        return (LIBRARY / site.file).read_text().splitlines()[lines[site][0] - 1]

    assert "(cap)" in call(sites.seed_buffer)
    assert "(size)" in call(sites.output_buffer)
    assert "(cv_size)" in call(sites.counter_storage)
    assert {sites.seed_buffer, sites.output_buffer} <= set(sites.dump)
    assert sites.counter_storage in sites.registration


@every_compiler
def test_a_call_over_several_lines_is_selected_by_its_range(compiler):
    sites = override.sites(compiler)
    lines = override.site_lines(LIBRARY, sites)
    spread = {site for site, (first, last) in lines.items() if last > first}
    assert override.Site("kmodcov.c", "ASPRINTF", 1) in spread
    first, last = lines[sites.seed_buffer]
    assert first == last
    assert override.fail_at("$$", sites.seed_buffer, lines) == f"$$:{first}-{first}:kmodcov.c"


@every_compiler
def test_no_two_sites_of_a_file_share_a_line(compiler):
    lines = override.site_lines(LIBRARY, override.sites(compiler))
    used = [(site.file, line) for site, (a, b) in lines.items() for line in range(a, b + 1)]
    assert len(used) == len(set(used))


def test_the_header_replaces_every_allocation_name_of_the_compat_header():
    compat = (LIBRARY / "kmodcov_compat.h").read_text()
    names = set(re.findall(r"#ifndef (KMODCOV_(?!HAVE_)(?:\w*ALLOC\w*|\w*DUP|ASPRINTF))\n", compat))
    assert names == set(
        re.findall(r"^#define (KMODCOV_(?!OVERRIDE|FAIL)\w+)\(", HEADER, re.MULTILINE)
    )


def test_staging_leaves_the_library_alone_and_adds_two_things(tmp_path):
    before = {p.name: p.read_bytes() for p in LIBRARY.iterdir() if p.is_file()}
    out = override.stage_override_library(LIBRARY, tmp_path / "lib")
    assert {p.name: p.read_bytes() for p in LIBRARY.iterdir() if p.is_file()} == before
    staged = {p.name: p.read_bytes() for p in out.iterdir() if p.is_file()}
    assert staged.pop("kmodcov_local.h").decode() == HEADER
    kbuild = staged.pop("Kbuild").decode()
    assert kbuild == before["Kbuild"].decode() + "CFLAGS_kmodcov.o += -DKMODCOV_OVERRIDE_HOME\n"
    assert staged == {k: v for k, v in before.items() if k in staged}


@every_compiler
def test_one_object_of_the_staged_library_defines_the_selector(tmp_path, compiler):
    """With kbuild; without it, the script's own test has the same demand."""
    out = override.stage_override_library(LIBRARY, tmp_path / "lib")
    flags = _kbuild(out, compiler, tmp_path)
    assert f"{out}/kmodcov_local.h" in flags.pop("all")
    assert [name for name, own in flags.items() if "-DKMODCOV_OVERRIDE_HOME" in own] == [
        "kmodcov.o"
    ]
