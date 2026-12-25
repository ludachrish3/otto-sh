"""The library copy whose allocations fail on request covers every allocation the library makes."""

import re

import pytest

from tests._fixtures.paths import CHECKOUT_ROOT
from tests.e2e.cov import _kmodcov_override as override

LIBRARY = CHECKOUT_ROOT / "tests" / "project5" / "third_party" / "otto_kmodcov"
PRODUCT = CHECKOUT_ROOT / "src" / "otto" / "kmodcov"
HEADER = override.OVERRIDE_HEADER.read_text()


@pytest.mark.parametrize("library", [LIBRARY, PRODUCT], ids=["vendored", "product"])
def test_the_expected_sites_are_exactly_the_librarys_allocation_calls(library):
    expected = [*override.REGISTRATION_SITES, *override.DUMP_SITES]
    assert len(expected) == len(set(expected)) == 12
    assert set(override.site_lines(library)) == set(expected)


def test_no_library_source_allocates_past_the_names():
    raw = re.compile(r"\b(k[mzc]alloc|k?vmalloc|kstrdup|kmemdup|kasprintf)\w*\(")
    for name in override.SOURCES:
        assert not raw.findall((LIBRARY / name).read_text()), name


def test_the_named_buffers_are_the_seed_and_the_output():
    lines = (LIBRARY / "kmodcov.c").read_text().splitlines()
    sites = override.site_lines(LIBRARY)
    assert "(cap)" in lines[sites[override.SEED_BUFFER][0] - 1]
    assert "(size)" in lines[sites[override.OUTPUT_BUFFER][0] - 1]


def test_a_call_over_several_lines_is_selected_by_its_range():
    sites = override.site_lines(LIBRARY)
    spread = {site for site, (first, last) in sites.items() if last > first}
    assert override.Site("kmodcov.c", "ASPRINTF", 1) in spread
    site = override.SEED_BUFFER
    first, last = sites[site]
    assert first == last
    assert override.fail_at("$$", site, sites) == f"$$:{first}-{first}:kmodcov.c"


def test_no_two_sites_of_a_file_share_a_line():
    sites = override.site_lines(LIBRARY)
    used = [(site.file, line) for site, (a, b) in sites.items() for line in range(a, b + 1)]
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
